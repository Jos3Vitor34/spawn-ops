# raw-game-prices event bus (Constitution Principle I): the only channel between collector-go and
# analytics-py. Push deliveries carry Google-signed OIDC tokens verified by analytics-py (R-004);
# poison messages move to raw-game-prices-dlq after 5 attempts.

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
  # Google-managed Pub/Sub service agent: mints the push OIDC tokens and forwards undeliverable
  # messages to the DLQ.
  pubsub_service_agent = "serviceAccount:service-${var.project_number}@gcp-sa-pubsub.iam.gserviceaccount.com"
}

resource "google_pubsub_topic" "raw_game_prices" {
  project = var.project_id
  name    = "raw-game-prices"
}

resource "google_pubsub_topic" "raw_game_prices_dlq" {
  project = var.project_id
  name    = "raw-game-prices-dlq"
}

# CR-004 (T066): the Pub/Sub service agent must be able to mint OIDC tokens as the push service
# account, otherwise every push delivery to /internal/pubsub/price-collected fails before reaching
# analytics-py (required on projects created before 2021-04-08; explicit everywhere for safety).
resource "google_service_account_iam_member" "service_agent_push_token_creator" {
  service_account_id = var.push_sa_name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = local.pubsub_service_agent
}

resource "google_pubsub_subscription" "analytics_push" {
  project = var.project_id
  name    = "raw-game-prices-analytics-push"
  topic   = google_pubsub_topic.raw_game_prices.id

  ack_deadline_seconds       = 60
  message_retention_duration = "604800s"

  push_config {
    push_endpoint = var.push_endpoint

    oidc_token {
      service_account_email = var.push_sa_email
      audience              = var.push_audience
    }
  }

  retry_policy {
    minimum_backoff = "10s"
    maximum_backoff = "600s"
  }

  dead_letter_policy {
    dead_letter_topic     = google_pubsub_topic.raw_game_prices_dlq.id
    max_delivery_attempts = 5
  }

  expiration_policy {
    ttl = "" # never expire
  }

  # Push deliveries need the token creator binding to authenticate from the first message.
  depends_on = [google_service_account_iam_member.service_agent_push_token_creator]
}

# Without a subscription, messages dead-lettered to the DLQ topic would be dropped.
resource "google_pubsub_subscription" "dlq_pull" {
  project = var.project_id
  name    = "raw-game-prices-dlq-pull"
  topic   = google_pubsub_topic.raw_game_prices_dlq.id

  ack_deadline_seconds       = 60
  message_retention_duration = "604800s"

  expiration_policy {
    ttl = ""
  }
}

resource "google_pubsub_topic_iam_member" "collector_publisher" {
  project = var.project_id
  topic   = google_pubsub_topic.raw_game_prices.name
  role    = "roles/pubsub.publisher"
  member  = "serviceAccount:${var.collector_sa_email}"
}

resource "google_pubsub_topic_iam_member" "service_agent_dlq_publisher" {
  project = var.project_id
  topic   = google_pubsub_topic.raw_game_prices_dlq.name
  role    = "roles/pubsub.publisher"
  member  = local.pubsub_service_agent
}

resource "google_pubsub_subscription_iam_member" "service_agent_subscriber" {
  project      = var.project_id
  subscription = google_pubsub_subscription.analytics_push.name
  role         = "roles/pubsub.subscriber"
  member       = local.pubsub_service_agent
}
