# SpawnOps production root module: wires the serverless and monitoring modules (Principle III,
# budget < US$ 10/month, projected US$ 0.06-1.56, up to ~3.30 once Google charges for alerting, not
# before 2027-09-01; see docs/architecture.md).
#
# Bootstrap order (Terraform first, then deploy.yml; see tasks.md "Production Bootstrap Order"):
#   1. terraform init -backend-config="bucket=<state-bucket>"; set n8n_db_host / n8n_db_user /
#      telegram_owner_chat_id (no defaults, needed by every plan) in gitignored *.auto.tfvars files
#   2. terraform apply -target=google_project_service.apis -target=module.storage_secrets \
#        -target=module.iam_wif
#      Cloud Run cannot create a revision whose secret env vars have no version yet, and the
#      secret accessor bindings need time to propagate before the first revisions.
#   3. gcloud secrets versions add NEON_DATABASE_URL / NEON_DIRECT_DATABASE_URL / OPERATOR_API_TOKEN /
#        N8N_DB_PASSWORD / N8N_ENCRYPTION_KEY / TELEGRAM_BOT_TOKEN / TELEGRAM_WEBHOOK_SECRET (create
#        the dedicated n8n database and role in Neon first)
#   4. terraform apply -target=module.cloud_run.google_cloud_run_v2_service.n8n, then create the n8n
#      owner account through `gcloud run services proxy n8n` before the service becomes public
#   5. terraform apply (re-run it if a freshly enabled API or service agent is not ready yet)
#   6. Set GitHub variables GCP_PROJECT_ID, GCP_WORKLOAD_IDENTITY_PROVIDER,
#      GCP_DEPLOY_SERVICE_ACCOUNT and ARTIFACT_REGISTRY_REPOSITORY from the outputs, then run
#      deploy.yml on main.
#   7. Point Telegram at telegram-bot-go with setWebhook (docs/deployment.md).

terraform {
  required_version = ">= 1.9"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region

  default_labels = {
    app         = "spawnops"
    environment = "prod"
    managed-by  = "terraform"
  }
}

# Dedicated provider for the Cloud Billing Budget API: with user ADC it needs a quota project,
# otherwise the API answers 403. Kept separate so the other APIs keep their current behavior.
provider "google" {
  alias                 = "billing"
  project               = var.project_id
  region                = var.region
  user_project_override = true
  billing_project       = var.project_id
}

data "google_project" "this" {
  project_id = var.project_id
}

resource "google_project_service" "apis" {
  for_each = toset([
    "artifactregistry.googleapis.com",
    "billingbudgets.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "cloudscheduler.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "monitoring.googleapis.com",
    "pubsub.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
    "storage.googleapis.com",
    "sts.googleapis.com",
  ])

  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

locals {
  catalog_bucket_name = coalesce(var.catalog_bucket_name, "${var.project_id}-catalog-manifest")
  # Deterministic Cloud Run URL of analytics-py, used as the Pub/Sub push OIDC audience. It is known
  # before the service exists, so analytics-py can receive it as PUBSUB_OIDC_AUDIENCE.
  analytics_oidc_audience = "https://analytics-py-${data.google_project.this.number}.${var.region}.run.app"
  # Deterministic Cloud Run URL of n8n (003): its N8N_WEBHOOK_URL base and the audience of the Cloud
  # Scheduler OIDC token that the dispatcher workflow verifies, known before the service exists.
  n8n_host = "n8n-${data.google_project.this.number}.${var.region}.run.app"
  n8n_url  = "https://${local.n8n_host}"
}

module "iam_wif" {
  source = "../../modules/iam-wif"

  project_id                         = var.project_id
  github_repository                  = var.github_repository
  github_ref                         = var.github_ref
  neon_database_url_secret_id        = module.storage_secrets.neon_database_url_secret_id
  neon_direct_database_url_secret_id = module.storage_secrets.neon_direct_database_url_secret_id
  operator_api_token_secret_id       = module.storage_secrets.operator_api_token_secret_id
  n8n_db_password_secret_id          = module.storage_secrets.n8n_db_password_secret_id
  n8n_encryption_key_secret_id       = module.storage_secrets.n8n_encryption_key_secret_id
  telegram_bot_token_secret_id       = module.storage_secrets.telegram_bot_token_secret_id
  telegram_webhook_secret_secret_id  = module.storage_secrets.telegram_webhook_secret_secret_id

  depends_on = [google_project_service.apis]
}

module "storage_secrets" {
  source = "../../modules/storage-secrets"

  project_id         = var.project_id
  region             = var.region
  bucket_name        = local.catalog_bucket_name
  collector_sa_email = module.iam_wif.collector_sa_email
  analytics_sa_email = module.iam_wif.analytics_sa_email

  depends_on = [google_project_service.apis]
}

module "cloud_run" {
  source = "../../modules/cloud-run"

  project_id                 = var.project_id
  region                     = var.region
  deletion_protection        = var.deletion_protection
  collector_sa_email         = module.iam_wif.collector_sa_email
  analytics_sa_email         = module.iam_wif.analytics_sa_email
  github_deploy_sa_email     = module.iam_wif.github_deploy_sa_email
  pubsub_topic_id            = module.pubsub.topic_id
  catalog_bucket_name        = module.storage_secrets.bucket_name
  collection_timeout_seconds = var.collection_timeout_seconds
  steam_rate_limit_interval  = var.steam_rate_limit_interval
  gog_rate_limit_interval    = var.gog_rate_limit_interval
  # Phase 2 (T044): 3 storefronts, bounded on-demand search, compare rate limiting.
  epic_rate_limit_interval          = var.epic_rate_limit_interval
  search_storefront_timeout         = var.search_storefront_timeout
  compare_rate_limit_requests       = var.compare_rate_limit_requests
  compare_rate_limit_window_seconds = var.compare_rate_limit_window_seconds
  neon_database_url_secret_id       = module.storage_secrets.neon_database_url_secret_id
  operator_api_token_secret_id      = module.storage_secrets.operator_api_token_secret_id
  pubsub_oidc_audience              = local.analytics_oidc_audience
  pubsub_push_sa_email              = module.iam_wif.pubsub_push_sa_email
  # 003: scale-to-zero n8n on Neon + Secret Manager.
  n8n_sa_email                 = module.iam_wif.n8n_sa_email
  n8n_image                    = var.n8n_image
  n8n_url                      = local.n8n_url
  n8n_host                     = local.n8n_host
  n8n_db_host                  = var.n8n_db_host
  n8n_db_name                  = var.n8n_db_name
  n8n_db_user                  = var.n8n_db_user
  n8n_db_password_secret_id    = module.storage_secrets.n8n_db_password_secret_id
  n8n_encryption_key_secret_id = module.storage_secrets.n8n_encryption_key_secret_id
  n8n_request_timeout_seconds  = var.n8n_request_timeout_seconds
  # 005: the owner's Telegram commands.
  telegram_bot_sa_email             = module.iam_wif.telegram_bot_sa_email
  telegram_bot_token_secret_id      = module.storage_secrets.telegram_bot_token_secret_id
  telegram_webhook_secret_secret_id = module.storage_secrets.telegram_webhook_secret_secret_id
  telegram_owner_chat_id            = var.telegram_owner_chat_id

  # analytics-py, n8n and telegram-bot-go must be able to read their secrets when their first
  # revisions start.
  depends_on = [google_project_service.apis, module.iam_wif]
}

module "pubsub" {
  source = "../../modules/pubsub"

  project_id         = var.project_id
  project_number     = data.google_project.this.number
  collector_sa_email = module.iam_wif.collector_sa_email
  push_sa_email      = module.iam_wif.pubsub_push_sa_email
  push_sa_name       = module.iam_wif.pubsub_push_sa_name
  push_endpoint      = "${module.cloud_run.analytics_uri}/internal/pubsub/price-collected"
  push_audience      = local.analytics_oidc_audience

  depends_on = [google_project_service.apis]
}

module "scheduler" {
  source = "../../modules/scheduler"

  project_id                 = var.project_id
  region                     = var.region
  collector_service_name     = module.cloud_run.collector_service_name
  collector_uri              = module.cloud_run.collector_uri
  scheduler_sa_email         = module.iam_wif.scheduler_sa_email
  collection_timeout_seconds = var.collection_timeout_seconds
  # 003: the n8n alert dispatch job (OIDC audience = deterministic n8n URL).
  n8n_uri               = module.cloud_run.n8n_uri
  n8n_dispatch_schedule = var.n8n_dispatch_schedule
  n8n_dispatch_paused   = var.n8n_dispatch_paused
  # Cross-checked there: the request timeout must cover the dispatch attempt deadline (R-005).
  n8n_request_timeout_seconds = module.cloud_run.n8n_request_timeout_seconds

  depends_on = [google_project_service.apis]
}

# 004: alert policies, the optional operator email channel and the operations dashboard. Applied with
# the operator's credentials: no service account gets a monitoring role.
module "monitoring" {
  source = "../../modules/monitoring"

  project_id           = var.project_id
  dlq_subscription_id  = module.pubsub.dlq_subscription
  pubsub_topic_id      = module.pubsub.topic_id
  push_subscription_id = module.pubsub.push_subscription
  cloud_run_service_names = [
    module.cloud_run.collector_service_name,
    module.cloud_run.analytics_service_name,
    module.cloud_run.n8n_service_name,
    module.cloud_run.telegram_bot_service_name,
  ]
  scheduler_job_names = [
    module.scheduler.job_name,
    module.scheduler.n8n_dispatch_job_name,
  ]
  alert_email                            = var.monitoring_alert_email
  additional_notification_channels       = var.monitoring_additional_notification_channels
  cloud_run_5xx_threshold                = var.monitoring_cloud_run_5xx_threshold
  cloud_run_5xx_alignment_period_seconds = var.monitoring_cloud_run_5xx_alignment_period_seconds
  publish_absence_duration_seconds       = var.monitoring_publish_absence_duration_seconds

  depends_on = [google_project_service.apis]
}
