# Offline checks of the n8n runtime environment (003 research.md R-005).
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

# One production execution at a time: two dispatch runs must never overlap.
run "limits_production_executions_to_one" {
  command = plan

  assert {
    condition = length([
      for e in google_cloud_run_v2_service.n8n.template[0].containers[0].env : e
      if e.name == "N8N_CONCURRENCY_PRODUCTION_LIMIT" && e.value == "1"
    ]) == 1
    error_message = "n8n must set N8N_CONCURRENCY_PRODUCTION_LIMIT=1 exactly once."
  }
}
