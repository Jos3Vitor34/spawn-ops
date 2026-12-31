# Offline validation tests for var.n8n_image (003 research.md R-005, R-006).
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

run "accepts_default_3_x_image" {
  command = plan
}

run "accepts_artifact_registry_mirror_3_x" {
  command = plan

  variables {
    n8n_image = "us-central1-docker.pkg.dev/spawnops-test/spawnops/n8n:3.4.4"
  }
}

run "accepts_3_x_with_suffix" {
  command = plan

  variables {
    n8n_image = "docker.io/n8nio/n8n:3.4.4-debian"
  }
}

run "accepts_major_10_plus" {
  command = plan

  variables {
    n8n_image = "docker.io/n8nio/n8n:10.0.0"
  }
}

run "rejects_floating_latest_tag" {
  command = plan

  variables {
    n8n_image = "docker.io/n8nio/n8n:latest"
  }

  expect_failures = [
    var.n8n_image,
  ]
}

run "rejects_floating_next_tag" {
  command = plan

  variables {
    n8n_image = "docker.io/n8nio/n8n:next"
  }

  expect_failures = [
    var.n8n_image,
  ]
}

run "rejects_untagged_image" {
  command = plan

  variables {
    n8n_image = "docker.io/n8nio/n8n"
  }

  expect_failures = [
    var.n8n_image,
  ]
}

run "rejects_digest_only_without_semver_tag" {
  command = plan

  variables {
    n8n_image = "docker.io/n8nio/n8n@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
  }

  expect_failures = [
    var.n8n_image,
  ]
}

run "rejects_major_1_x" {
  command = plan

  variables {
    n8n_image = "docker.io/n8nio/n8n:1.123.103"
  }

  expect_failures = [
    var.n8n_image,
  ]
}

run "rejects_major_2_x" {
  command = plan

  variables {
    n8n_image = "docker.io/n8nio/n8n:2.9.0"
  }

  expect_failures = [
    var.n8n_image,
  ]
}

run "rejects_major_0_x" {
  command = plan

  variables {
    n8n_image = "docker.io/n8nio/n8n:0.236.0"
  }

  expect_failures = [
    var.n8n_image,
  ]
}

run "rejects_leading_zero_major" {
  command = plan

  variables {
    n8n_image = "docker.io/n8nio/n8n:03.4.4"
  }

  expect_failures = [
    var.n8n_image,
  ]
}

run "rejects_missing_patch_version" {
  command = plan

  variables {
    n8n_image = "docker.io/n8nio/n8n:3.4"
  }

  expect_failures = [
    var.n8n_image,
  ]
}

run "rejects_unqualified_image_without_registry" {
  command = plan

  variables {
    n8n_image = "n8n:3.4.4"
  }

  expect_failures = [
    var.n8n_image,
  ]
}
