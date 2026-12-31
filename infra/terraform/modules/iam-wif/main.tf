# Least-privilege service accounts and keyless GitHub Actions authentication (Workload Identity
# Federation). No service account keys are ever created (Constitution Principle IV).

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
  service_accounts = {
    collector = {
      account_id   = "sa-collector"
      display_name = "collector-go runtime"
      description  = "Cloud Run runtime identity of collector-go: reads the catalog manifest and publishes to raw-game-prices."
    }
    analytics = {
      account_id   = "sa-analytics"
      display_name = "analytics-py runtime"
      description  = "Cloud Run runtime identity of analytics-py: reads its runtime secrets and writes the catalog manifest."
    }
    pubsub_push = {
      account_id   = "sa-pubsub-push"
      display_name = "Pub/Sub push OIDC identity"
      description  = "Signs the OIDC tokens of raw-game-prices push deliveries verified by analytics-py."
    }
    scheduler = {
      account_id   = "sa-scheduler"
      display_name = "Cloud Scheduler invoker"
      description  = "Invokes collector-go POST /internal/collect with an OIDC token."
    }
    n8n = {
      account_id   = "sa-n8n"
      display_name = "n8n runtime"
      description  = "Cloud Run runtime identity of n8n: reads only its database password and encryption key."
    }
    telegram_bot = {
      account_id   = "sa-telegram-bot"
      display_name = "telegram-bot-go runtime"
      description  = "Cloud Run runtime identity of telegram-bot-go: reads only its three runtime secrets."
    }
    github_deploy = {
      account_id   = "sa-github-deploy"
      display_name = "GitHub Actions deployer"
      description  = "Impersonated through Workload Identity Federation by deploy.yml on the main branch only."
    }
  }

  # Only the main branch of this repository may exchange GitHub OIDC tokens.
  attribute_condition = "assertion.repository == '${var.github_repository}' && assertion.ref == '${var.github_ref}'"
}

resource "google_service_account" "this" {
  for_each = local.service_accounts

  project      = var.project_id
  account_id   = each.value.account_id
  display_name = each.value.display_name
  description  = each.value.description
}

resource "google_iam_workload_identity_pool" "github" {
  project                   = var.project_id
  workload_identity_pool_id = var.workload_identity_pool_id
  display_name              = "GitHub Actions"
  description               = "Keyless CI/CD identities for ${var.github_repository}."
}

resource "google_iam_workload_identity_pool_provider" "github" {
  project                            = var.project_id
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = var.workload_identity_provider_id
  display_name                       = "GitHub OIDC"
  attribute_condition                = local.attribute_condition

  attribute_mapping = {
    "google.subject"       = "assertion.sub"
    "attribute.repository" = "assertion.repository"
    "attribute.ref"        = "assertion.ref"
    "attribute.actor"      = "assertion.actor"
  }

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

# GitHub Actions (this repository, filtered by the provider's attribute_condition) may impersonate
# the deployer service account.
resource "google_service_account_iam_member" "github_deploy_workload_identity" {
  service_account_id = google_service_account.this["github_deploy"].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository/${var.github_repository}"
}

# `gcloud run deploy` must act as each Cloud Run runtime identity to roll out new revisions.
resource "google_service_account_iam_member" "github_deploy_act_as_runtime" {
  for_each = toset(["collector", "analytics", "telegram_bot"])

  service_account_id = google_service_account.this[each.key].name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.this["github_deploy"].email}"
}

# R-005: the direct (non-pooled) Neon URL is readable only by the deployer, for Alembic migrations.
resource "google_secret_manager_secret_iam_member" "github_deploy_direct_database_url" {
  project   = var.project_id
  secret_id = var.neon_direct_database_url_secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.this["github_deploy"].email}"
}

# analytics-py reads only its two runtime secrets.
resource "google_secret_manager_secret_iam_member" "analytics_runtime" {
  for_each = {
    neon_database_url  = var.neon_database_url_secret_id
    operator_api_token = var.operator_api_token_secret_id
  }

  project   = var.project_id
  secret_id = each.value
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.this["analytics"].email}"
}

# n8n reads only its two runtime secrets: no other secret, bucket or Pub/Sub access.
resource "google_secret_manager_secret_iam_member" "n8n_runtime" {
  # Short keys on purpose: `n8n_encryption_key = var...` trips gitleaks' generic-api-key rule.
  for_each = {
    database   = var.n8n_db_password_secret_id
    encryption = var.n8n_encryption_key_secret_id
  }

  project   = var.project_id
  secret_id = each.value
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.this["n8n"].email}"
}

# telegram-bot-go reads only its three runtime secrets: no database, bucket, Pub/Sub or collector-go
# access (005 R-003).
resource "google_secret_manager_secret_iam_member" "telegram_bot_runtime" {
  for_each = {
    bot      = var.telegram_bot_token_secret_id
    webhook  = var.telegram_webhook_secret_secret_id
    operator = var.operator_api_token_secret_id
  }

  project   = var.project_id
  secret_id = each.value
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.this["telegram_bot"].email}"
}
