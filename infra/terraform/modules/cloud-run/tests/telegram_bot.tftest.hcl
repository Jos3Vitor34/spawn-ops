# Offline checks of the telegram-bot-go service (005 contracts/telegram-bot-webhook.md, FR-009).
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

run "scales_to_zero_on_one_small_instance" {
  command = plan

  assert {
    condition     = google_cloud_run_v2_service.telegram_bot.name == "telegram-bot-go"
    error_message = "deploy.yml deploys the service by the name telegram-bot-go."
  }

  assert {
    condition = (
      google_cloud_run_v2_service.telegram_bot.template[0].scaling[0].min_instance_count == 0 &&
      google_cloud_run_v2_service.telegram_bot.template[0].containers[0].resources[0].cpu_idle == true
    )
    error_message = "telegram-bot-go must scale to zero with request-based CPU (Constitution Principle III)."
  }

  # The update_id cache lives in memory, so a second instance would answer a redelivery again.
  assert {
    condition     = google_cloud_run_v2_service.telegram_bot.template[0].scaling[0].max_instance_count == 1
    error_message = "telegram-bot-go must run on at most one instance."
  }

  assert {
    condition     = google_cloud_run_v2_service.telegram_bot.template[0].max_instance_request_concurrency == 8
    error_message = "telegram-bot-go must serve up to 8 requests per instance."
  }

  assert {
    condition     = google_cloud_run_v2_service.telegram_bot.template[0].timeout == "35s"
    error_message = "telegram-bot-go must use a 35s request timeout (cold start + 20s API + 5s reply)."
  }

  assert {
    condition = (
      google_cloud_run_v2_service.telegram_bot.template[0].containers[0].resources[0].limits.cpu == "1" &&
      google_cloud_run_v2_service.telegram_bot.template[0].containers[0].resources[0].limits.memory == "256Mi"
    )
    error_message = "telegram-bot-go must use 1 vCPU and 256Mi."
  }
}

run "is_public_and_deployable_with_its_own_identity" {
  command = plan

  assert {
    condition     = google_cloud_run_v2_service.telegram_bot.template[0].service_account == "sa-telegram-bot@spawnops-test.iam.gserviceaccount.com"
    error_message = "telegram-bot-go must run as sa-telegram-bot."
  }

  # Telegram cannot send a Google ID token: the service authenticates the webhook secret itself.
  assert {
    condition = (
      google_cloud_run_v2_service.telegram_bot.ingress == "INGRESS_TRAFFIC_ALL" &&
      google_cloud_run_v2_service_iam_member.telegram_bot_public.name == "telegram-bot-go" &&
      google_cloud_run_v2_service_iam_member.telegram_bot_public.role == "roles/run.invoker" &&
      google_cloud_run_v2_service_iam_member.telegram_bot_public.member == "allUsers"
    )
    error_message = "Telegram must be able to call telegram-bot-go."
  }

  assert {
    condition = (
      google_cloud_run_v2_service_iam_member.github_deploy_developer["telegram_bot"].name == "telegram-bot-go" &&
      google_cloud_run_v2_service_iam_member.github_deploy_developer["telegram_bot"].role == "roles/run.developer" &&
      google_cloud_run_v2_service_iam_member.github_deploy_developer["telegram_bot"].member == "serviceAccount:sa-github-deploy@spawnops-test.iam.gserviceaccount.com"
    )
    error_message = "deploy.yml must be able to roll out telegram-bot-go."
  }
}

run "reads_its_three_secrets_from_secret_manager" {
  command = plan

  assert {
    condition = {
      for e in google_cloud_run_v2_service.telegram_bot.template[0].containers[0].env :
      e.name => "${e.value_source[0].secret_key_ref[0].secret}:${e.value_source[0].secret_key_ref[0].version}"
      if length(e.value_source) > 0
      } == {
      TELEGRAM_BOT_TOKEN      = "TELEGRAM_BOT_TOKEN:latest"
      TELEGRAM_WEBHOOK_SECRET = "TELEGRAM_WEBHOOK_SECRET:latest"
      OPERATOR_API_TOKEN      = "OPERATOR_API_TOKEN:latest"
    }
    error_message = "telegram-bot-go must read exactly its three secrets through secret_key_ref."
  }
}

# apply (on the mock provider) makes the analytics-py URL known.
run "sets_only_the_owner_and_the_analytics_url_as_plain_values" {
  command = apply

  assert {
    condition = {
      for e in google_cloud_run_v2_service.telegram_bot.template[0].containers[0].env :
      e.name => e.value if length(e.value_source) == 0
      } == {
      TELEGRAM_OWNER_CHAT_ID = "123456789"
      ANALYTICS_BASE_URL     = google_cloud_run_v2_service.analytics.uri
    }
    error_message = "Only TELEGRAM_OWNER_CHAT_ID and ANALYTICS_BASE_URL (the analytics-py URL) may be plain values: ALLOW_INSECURE_ANALYTICS_URL is for local development."
  }

  assert {
    condition = (
      output.telegram_bot_uri == google_cloud_run_v2_service.telegram_bot.uri &&
      output.telegram_bot_service_name == "telegram-bot-go"
    )
    error_message = "The module must export the URL and the name of telegram-bot-go."
  }
}

run "accepts_a_group_chat" {
  command = plan

  variables {
    telegram_owner_chat_id = "-1001234567890"
  }
}

run "rejects_a_placeholder_owner" {
  command = plan

  variables {
    telegram_owner_chat_id = "<your_numeric_chat_id>"
  }

  expect_failures = [
    var.telegram_owner_chat_id,
  ]
}

run "rejects_an_empty_owner" {
  command = plan

  variables {
    telegram_owner_chat_id = ""
  }

  expect_failures = [
    var.telegram_owner_chat_id,
  ]
}

# The service refuses to start with 0, so the plan must fail first.
run "rejects_a_zero_owner" {
  command = plan

  variables {
    telegram_owner_chat_id = "0"
  }

  expect_failures = [
    var.telegram_owner_chat_id,
  ]
}

run "rejects_a_username_owner" {
  command = plan

  variables {
    telegram_owner_chat_id = "@owner"
  }

  expect_failures = [
    var.telegram_owner_chat_id,
  ]
}
