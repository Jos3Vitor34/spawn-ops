# Offline checks of the analytics-py cold-start settings.
# Uses mock_provider so `terraform test` runs with zero GCP credentials or API calls.

mock_provider "google" {}

variables {
  project_id                   = "spawnops-test"
  collector_sa_email           = "sa-collector@spawnops-test.iam.gserviceaccount.com"
  analytics_sa_email           = "sa-analytics@spawnops-test.iam.gserviceaccount.com"
  github_deploy_sa_email       = "sa-github-deploy@spawnops-test.iam.gserviceaccount.com"
  pubsub_topic_id              = "raw-game-prices"
  catalog_bucket_name          = "spawnops-test-catalog"
  neon_database_url_secret_id  = "NEON_DATABASE_URL"
  operator_api_token_secret_id = "OPERATOR_API_TOKEN"
  pubsub_oidc_audience         = "https://analytics-py-test.run.app/internal/pubsub/price-collected"
  pubsub_push_sa_email         = "sa-pubsub-push@spawnops-test.iam.gserviceaccount.com"
  n8n_sa_email                 = "sa-n8n@spawnops-test.iam.gserviceaccount.com"
  n8n_url                      = "https://n8n-test.run.app"
  n8n_host                     = "n8n-test.run.app"
  n8n_db_host                  = "ep-test.us-east-2.aws.neon.tech"
  n8n_db_user                  = "n8n_owner"
  # A Secret Manager secret ID, not a password (false positive of the gitleaks hashicorp-tf-password rule).
  n8n_db_password_secret_id         = "N8N_DB_PASSWORD" # gitleaks:allow
  n8n_encryption_key_secret_id      = "N8N_ENCRYPTION_KEY"
  telegram_bot_sa_email             = "sa-telegram-bot@spawnops-test.iam.gserviceaccount.com"
  telegram_bot_token_secret_id      = "TELEGRAM_BOT_TOKEN"
  telegram_webhook_secret_secret_id = "TELEGRAM_WEBHOOK_SECRET"
  telegram_owner_chat_id            = "123456789"
}

# The public API scales to zero, so its first visitor waits for the container to boot. The boost
# must never come with a warm instance or always-allocated CPU (Constitution Principle III).
run "analytics_boosts_startup_cpu_and_still_scales_to_zero" {
  command = plan

  assert {
    condition     = google_cloud_run_v2_service.analytics.template[0].containers[0].resources[0].startup_cpu_boost == true
    error_message = "analytics-py must enable startup_cpu_boost."
  }

  assert {
    condition = (
      google_cloud_run_v2_service.analytics.template[0].scaling[0].min_instance_count == 0 &&
      google_cloud_run_v2_service.analytics.template[0].containers[0].resources[0].cpu_idle == true
    )
    error_message = "analytics-py must keep min_instance_count = 0 and request-based CPU."
  }
}
