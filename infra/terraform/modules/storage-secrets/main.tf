# Private catalog manifest bucket (R-001) and Secret Manager secret shells. Secret values are
# added out of band (`gcloud secrets versions add`) and never appear in Terraform state.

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
  secret_ids = toset([
    "NEON_DATABASE_URL",
    "NEON_DIRECT_DATABASE_URL",
    "OPERATOR_API_TOKEN",
    # n8n runtime secrets (003 R-005): the password of its dedicated Neon database and the key
    # that encrypts the credentials n8n stores there.
    "N8N_DB_PASSWORD",
    "N8N_ENCRYPTION_KEY",
    # telegram-bot-go (005 R-003): the bot's token and the secret that Telegram sends with each update.
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_WEBHOOK_SECRET",
  ])
}

resource "google_storage_bucket" "catalog_manifest" {
  project                     = var.project_id
  name                        = var.bucket_name
  location                    = upper(var.region)
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false

  # Keeps the previous manifests for recovery; old versions are pruned to stay in the free tier.
  versioning {
    enabled = true
  }

  lifecycle_rule {
    condition {
      num_newer_versions = 3
      with_state         = "ARCHIVED"
    }
    action {
      type = "Delete"
    }
  }

  lifecycle_rule {
    condition {
      days_since_noncurrent_time = 7
      with_state                 = "ARCHIVED"
    }
    action {
      type = "Delete"
    }
  }
}

# collector-go only reads active-listings.json.
resource "google_storage_bucket_iam_member" "collector_reader" {
  bucket = google_storage_bucket.catalog_manifest.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${var.collector_sa_email}"
}

# analytics-py overwrites active-listings.json after catalog writes.
resource "google_storage_bucket_iam_member" "analytics_writer" {
  bucket = google_storage_bucket.catalog_manifest.name
  role   = "roles/storage.objectUser"
  member = "serviceAccount:${var.analytics_sa_email}"
}

resource "google_secret_manager_secret" "this" {
  for_each = local.secret_ids

  project   = var.project_id
  secret_id = each.key

  replication {
    auto {}
  }
}
