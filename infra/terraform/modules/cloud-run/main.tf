# Scale-to-zero Cloud Run services (Constitution Principle III) and the Artifact Registry
# repository that deploy.yml pushes to.
#
# Terraform-first bootstrap / anti-drift contract with deploy.yml (T007/T062): collector-go,
# analytics-py and telegram-bot-go start on a public placeholder image and Terraform ignores later
# image changes, so `terraform apply` never reverts the revisions that `gcloud run deploy` rolls
# out. n8n is the exception: Terraform owns its pinned upstream image (003 research.md R-006).

terraform {
  required_version = ">= 1.9"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
  }
}

locals {
  # Cloud Run request timeout and Cloud Scheduler attempt_deadline cover the whole cycle (R-003).
  collector_request_timeout = "${var.collection_timeout_seconds + 30}s"
}

resource "google_artifact_registry_repository" "images" {
  project                = var.project_id
  location               = var.region
  repository_id          = var.artifact_repository_id
  description            = "SpawnOps service images pushed by deploy.yml."
  format                 = "DOCKER"
  cleanup_policy_dry_run = false

  # Keep the 3 most recent versions of each image and delete the rest (Free tier: 0.5 GB).
  cleanup_policies {
    id     = "keep-latest-3"
    action = "KEEP"
    most_recent_versions {
      keep_count = 3
    }
  }

  cleanup_policies {
    id     = "delete-older"
    action = "DELETE"
    condition {
      tag_state = "ANY"
    }
  }
}

resource "google_artifact_registry_repository_iam_member" "github_deploy_writer" {
  project    = var.project_id
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${var.github_deploy_sa_email}"
}

resource "google_cloud_run_v2_service" "collector" {
  project             = var.project_id
  name                = "collector-go"
  location            = var.region
  deletion_protection = var.deletion_protection
  # Phase 2 (research.md R-001): analytics-py calls GET /internal/v1/search Cloud Run to Cloud
  # Run without a VPC connector, and that traffic arrives through the public edge, which
  # INGRESS_TRAFFIC_INTERNAL_ONLY rejects. Access stays IAM-enforced at the edge: only the
  # scheduler invoker SA and the analytics-py SA hold roles/run.invoker, never allUsers (the
  # GitHub deploy SA can also invoke through roles/run.developer, which already lets it ship
  # code to this service).
  ingress = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = var.collector_sa_email
    timeout         = local.collector_request_timeout
    # On-demand searches must keep answering while a 6-hourly collection cycle runs, so an
    # instance serves several requests; collector-go's in-process single-flight lock answers 409
    # to an overlapping POST /internal/collect on the same instance.
    max_instance_request_concurrency = var.collector_max_request_concurrency

    scaling {
      min_instance_count = 0
      max_instance_count = var.collector_max_instance_count
    }

    containers {
      image = var.placeholder_image

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "256Mi"
        }
        cpu_idle = true # CPU allocated only while serving a request
      }

      env {
        name  = "GCP_PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "PUBSUB_TOPIC_ID"
        value = var.pubsub_topic_id
      }
      env {
        name  = "CATALOG_MANIFEST_BUCKET"
        value = var.catalog_bucket_name
      }
      env {
        name  = "CATALOG_MANIFEST_OBJECT"
        value = var.catalog_manifest_object
      }
      env {
        name  = "COLLECTION_TIMEOUT"
        value = "${var.collection_timeout_seconds}s"
      }
      env {
        name  = "STEAM_RATE_LIMIT_INTERVAL"
        value = var.steam_rate_limit_interval
      }
      env {
        name  = "GOG_RATE_LIMIT_INTERVAL"
        value = var.gog_rate_limit_interval
      }
      env {
        name  = "EPIC_RATE_LIMIT_INTERVAL"
        value = var.epic_rate_limit_interval
      }
      env {
        name  = "SEARCH_STOREFRONT_TIMEOUT"
        value = var.search_storefront_timeout
      }
    }
  }

  lifecycle {
    # Image and gcloud client metadata are owned by deploy.yml (`gcloud run deploy`).
    ignore_changes = [
      template[0].containers[0].image,
      client,
      client_version,
    ]
  }
}

resource "google_cloud_run_v2_service" "analytics" {
  project             = var.project_id
  name                = "analytics-py"
  location            = var.region
  deletion_protection = var.deletion_protection
  # Public read API and Pub/Sub push target; writes are protected in-app (operator bearer token,
  # Google OIDC verification).
  ingress = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = var.analytics_sa_email

    scaling {
      min_instance_count = 0
      max_instance_count = 5
    }

    containers {
      image = var.placeholder_image

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
        cpu_idle          = true
        startup_cpu_boost = true # 2 vCPU while booting: a visitor waits for every cold start
      }

      env {
        name = "DATABASE_URL"
        value_source {
          secret_key_ref {
            secret  = var.neon_database_url_secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "OPERATOR_API_TOKEN"
        value_source {
          secret_key_ref {
            secret  = var.operator_api_token_secret_id
            version = "latest"
          }
        }
      }
      env {
        name  = "PUBSUB_OIDC_VERIFY"
        value = "true"
      }
      env {
        name  = "PUBSUB_OIDC_AUDIENCE"
        value = var.pubsub_oidc_audience
      }
      env {
        name  = "PUBSUB_PUSH_SA_EMAIL"
        value = var.pubsub_push_sa_email
      }
      env {
        name  = "CATALOG_MANIFEST_BUCKET"
        value = var.catalog_bucket_name
      }
      env {
        name  = "CATALOG_MANIFEST_OBJECT"
        value = var.catalog_manifest_object
      }
      # Bounded read-only search path (Constitution v1.2.0 Principle I): the collector-go URL is
      # also the OIDC audience of the ID token analytics-py mints for every cache-miss search.
      env {
        name  = "COLLECTOR_SEARCH_URL"
        value = google_cloud_run_v2_service.collector.uri
      }
      env {
        name  = "COLLECTOR_OIDC_ENABLED"
        value = "true"
      }
      env {
        name  = "COMPARE_RATE_LIMIT_REQUESTS"
        value = tostring(var.compare_rate_limit_requests)
      }
      env {
        name  = "COMPARE_RATE_LIMIT_WINDOW_SECONDS"
        value = tostring(var.compare_rate_limit_window_seconds)
      }
    }
  }

  lifecycle {
    ignore_changes = [
      template[0].containers[0].image,
      client,
      client_version,
    ]
  }
}

# analytics-py is the only caller of collector-go's on-demand search (research.md R-001); the
# scheduler invoker SA's run.invoker binding lives in the scheduler module. Never allUsers.
resource "google_cloud_run_v2_service_iam_member" "collector_analytics_invoker" {
  project  = var.project_id
  location = google_cloud_run_v2_service.collector.location
  name     = google_cloud_run_v2_service.collector.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${var.analytics_sa_email}"
}

# Public read endpoints are unauthenticated by design (contracts/analytics-api.openapi.yaml).
resource "google_cloud_run_v2_service_iam_member" "analytics_public" {
  project  = var.project_id
  location = google_cloud_run_v2_service.analytics.location
  name     = google_cloud_run_v2_service.analytics.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# deploy.yml rolls out new revisions of these three services only.
resource "google_cloud_run_v2_service_iam_member" "github_deploy_developer" {
  for_each = {
    collector    = google_cloud_run_v2_service.collector.name
    analytics    = google_cloud_run_v2_service.analytics.name
    telegram_bot = google_cloud_run_v2_service.telegram_bot.name
  }

  project  = var.project_id
  location = var.region
  name     = each.value
  role     = "roles/run.developer"
  member   = "serviceAccount:${var.github_deploy_sa_email}"
}

# n8n orchestration (003, research.md R-001/R-002/R-005/R-006): scale-to-zero with request-based
# CPU, so every workflow runs inside a held-open webhook request (responseMode "responseNode").
# State lives in a dedicated Neon database; the credential encryption key and the database password
# come from Secret Manager. Terraform owns the pinned upstream image (no deploy.yml rollout), and
# sa-github-deploy holds no role on this service.
resource "google_cloud_run_v2_service" "n8n" {
  project             = var.project_id
  name                = "n8n"
  location            = var.region
  deletion_protection = var.deletion_protection
  # The dispatcher webhook authenticates Cloud Scheduler's Google OIDC token in-workflow, and the
  # editor has its own login.
  ingress = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = var.n8n_sa_email
    timeout         = "${var.n8n_request_timeout_seconds}s"

    scaling {
      min_instance_count = 0
      # n8n keeps in-process state without a queue broker, so a single instance avoids split brain.
      max_instance_count = 1
    }

    containers {
      image = var.n8n_image

      ports {
        container_port = 5678
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "1Gi"
        }
        cpu_idle          = true # request-based billing: CPU only while a request is held open
        startup_cpu_boost = true
      }

      # Holds incoming requests until n8n reports the database connected and migrated
      # (/healthz/readiness), covering the Neon wake-up on a cold start and the single-transaction
      # migrations of a major upgrade (R-005). Up to 10s + 46 x 5s = 240s.
      startup_probe {
        initial_delay_seconds = 10
        period_seconds        = 5
        timeout_seconds       = 5
        failure_threshold     = 46

        http_get {
          path = "/healthz/readiness"
          port = 5678
        }
      }

      env {
        name  = "DB_TYPE"
        value = "postgresdb"
      }
      env {
        name  = "DB_POSTGRESDB_HOST"
        value = var.n8n_db_host
      }
      env {
        name  = "DB_POSTGRESDB_PORT"
        value = tostring(var.n8n_db_port)
      }
      env {
        name  = "DB_POSTGRESDB_DATABASE"
        value = var.n8n_db_name
      }
      env {
        name  = "DB_POSTGRESDB_USER"
        value = var.n8n_db_user
      }
      env {
        name = "DB_POSTGRESDB_PASSWORD"
        value_source {
          secret_key_ref {
            secret  = var.n8n_db_password_secret_id
            version = "latest"
          }
        }
      }
      env {
        name  = "DB_POSTGRESDB_SSL_ENABLED"
        value = "true"
      }
      env {
        name  = "DB_POSTGRESDB_SSL_REJECT_UNAUTHORIZED"
        value = "true"
      }
      # Keeps n8n 3.x usable between requests under cpu_idle = true (R-005): enough pooled
      # connections for its background DB tasks, idle TLS connections kept instead of
      # re-handshaking with throttled CPU, and a DB ping that tolerates slow throttled replies.
      env {
        name  = "DB_POSTGRESDB_POOL_SIZE"
        value = "10"
      }
      env {
        name  = "DB_POSTGRESDB_IDLE_CONNECTION_TIMEOUT"
        value = "900000"
      }
      env {
        name  = "DB_PING_TIMEOUT_MS"
        value = "30000"
      }
      # Turns off the durable scheduler (R-005), whose periodic DB cycles still caused 503s in the
      # first minutes of a cold instance. It only runs Schedule/polling triggers and agent tasks,
      # which these webhook-driven workflows do not use; n8n falls back to its legacy in-memory
      # scheduler, and pruning and system tasks keep in-memory timers. n8n 3.4.4 deprecates this
      # variable: remove it before upgrading to a release that drops the in-memory scheduler.
      env {
        name  = "N8N_SCHEDULER_ENABLED"
        value = "false"
      }
      # One production execution at a time (R-005), so two dispatch runs never overlap. Manual runs,
      # the editor and /healthz are not production executions and never wait.
      env {
        name  = "N8N_CONCURRENCY_PRODUCTION_LIMIT"
        value = "1"
      }
      env {
        # Never add a new version to rotate this key: env secrets resolve at instance start, and
        # n8n could no longer decrypt the credentials it already stored in Neon.
        name = "N8N_ENCRYPTION_KEY"
        value_source {
          secret_key_ref {
            secret  = var.n8n_encryption_key_secret_id # gitleaks:allow (a secret ID, not a value)
            version = "latest"
          }
        }
      }
      env {
        name  = "N8N_WEBHOOK_URL"
        value = "${var.n8n_url}/"
      }
      env {
        name  = "N8N_HOST"
        value = var.n8n_host
      }
      env {
        name  = "N8N_PROTOCOL"
        value = "https"
      }
      env {
        # Cloud Run's front end is the single proxy hop in front of n8n.
        name  = "N8N_PROXY_HOPS"
        value = "1"
      }
      env {
        name  = "GENERIC_TIMEZONE"
        value = "Etc/UTC"
      }
      env {
        name  = "N8N_LOG_FORMAT"
        value = "json"
      }
      # Hardening (R-005): Code nodes and expressions cannot read the database password or the
      # encryption key from the environment, and no telemetry or version checks leave on cold start.
      env {
        name  = "N8N_BLOCK_ENV_ACCESS_IN_NODE"
        value = "true"
      }
      env {
        name  = "N8N_DIAGNOSTICS_ENABLED"
        value = "false"
      }
      env {
        name  = "N8N_VERSION_NOTIFICATIONS_ENABLED"
        value = "false"
      }
      # Keep Neon storage in the free tier (R-005): save only failed executions, prune after 7 days.
      env {
        name  = "EXECUTIONS_DATA_PRUNE"
        value = "true"
      }
      env {
        name  = "EXECUTIONS_DATA_MAX_AGE"
        value = "168"
      }
      env {
        name  = "EXECUTIONS_DATA_SAVE_ON_SUCCESS"
        value = "none"
      }
      env {
        name  = "EXECUTIONS_DATA_SAVE_ON_ERROR"
        value = "all"
      }
    }
  }

  lifecycle {
    ignore_changes = [
      client,
      client_version,
    ]
  }
}

# Public: the dispatcher webhook checks the caller itself; see the ingress note on the service.
resource "google_cloud_run_v2_service_iam_member" "n8n_public" {
  project  = var.project_id
  location = google_cloud_run_v2_service.n8n.location
  name     = google_cloud_run_v2_service.n8n.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# telegram-bot-go (005): answers the owner's Telegram commands. Everything happens inside the webhook
# request, because Cloud Run throttles the CPU after the answer (cpu_idle = true).
resource "google_cloud_run_v2_service" "telegram_bot" {
  project             = var.project_id
  name                = "telegram-bot-go"
  location            = var.region
  deletion_protection = var.deletion_protection
  # Telegram cannot send a Google ID token, so the service is public. It checks the webhook secret
  # before it reads a request, and ignores every chat but the owner's.
  ingress = "INGRESS_TRAFFIC_ALL"

  template {
    service_account                  = var.telegram_bot_sa_email
    timeout                          = "35s" # cold start + 20s API call + 5s reply (R-004)
    max_instance_request_concurrency = 8

    scaling {
      min_instance_count = 0
      # The update_id cache lives in memory (R-002): a second instance would answer a redelivery again.
      max_instance_count = 1
    }

    containers {
      image = var.placeholder_image

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "256Mi"
        }
        cpu_idle = true
      }

      env {
        name = "TELEGRAM_BOT_TOKEN"
        value_source {
          secret_key_ref {
            secret  = var.telegram_bot_token_secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "TELEGRAM_WEBHOOK_SECRET"
        value_source {
          secret_key_ref {
            secret  = var.telegram_webhook_secret_secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "OPERATOR_API_TOKEN"
        value_source {
          secret_key_ref {
            secret  = var.operator_api_token_secret_id
            version = "latest"
          }
        }
      }
      env {
        name  = "TELEGRAM_OWNER_CHAT_ID"
        value = var.telegram_owner_chat_id
      }
      env {
        name  = "ANALYTICS_BASE_URL"
        value = google_cloud_run_v2_service.analytics.uri
      }
    }
  }

  lifecycle {
    ignore_changes = [
      template[0].containers[0].image,
      client,
      client_version,
    ]
  }
}

# Public by necessity (Telegram webhooks); see the ingress note on the service.
resource "google_cloud_run_v2_service_iam_member" "telegram_bot_public" {
  project  = var.project_id
  location = google_cloud_run_v2_service.telegram_bot.location
  name     = google_cloud_run_v2_service.telegram_bot.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}
