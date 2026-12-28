# Cloud Monitoring as code (004): one optional email channel, four alert policies and one operations
# dashboard. Only free GCP system metrics are used: no custom metrics, no user-defined log-based
# metrics (Constitution Principle III, research.md R-006). Applied with the operator's own
# credentials; no service account gets a monitoring role (R-004).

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
  # Alert policies and channels take user_labels, not the provider's default_labels.
  common_user_labels = {
    app        = "spawnops"
    component  = "monitoring"
    managed-by = "terraform"
  }

  notification_channels = concat(
    google_monitoring_notification_channel.email[*].name,
    var.additional_notification_channels,
  )
}

# Email works even when n8n, Discord or Telegram is the failing part. The address is personal data:
# it comes from a gitignored *.auto.tfvars file and is stored only in the private state bucket.
resource "google_monitoring_notification_channel" "email" {
  count = var.alert_email != null ? 1 : 0

  project      = var.project_id
  display_name = "SpawnOps Operator Email"
  type         = "email"
  labels       = { email_address = var.alert_email }
  user_labels  = local.common_user_labels
  force_delete = false
}

# ---------------------------------------------------------------------------
# Alert policies (contracts/monitoring-policies-and-dashboard.md §2)
#
# - The API accepts only COMPARISON_GT and COMPARISON_LT, so ">= n" is written as "> n - 1".
# - notification_rate_limit works only with LogMatch conditions, so no policy sets it: each failing
#   resource opens one incident, and auto_close bounds how long it stays open without data.
# - `$${...}` reaches Cloud Monitoring as a literal ${...} variable, expanded in the notification.
# - Runbooks are joined with "\n" instead of heredocs, so a CRLF checkout cannot change them.
# ---------------------------------------------------------------------------

# US1: a price event that failed all 5 push deliveries is lost unless someone replays it within the
# 7-day retention. Draining the subscription closes the incident.
resource "google_monitoring_alert_policy" "dlq_messages" {
  project               = var.project_id
  display_name          = "SpawnOps — Pub/Sub DLQ Messages Present"
  combiner              = "OR"
  enabled               = true
  notification_channels = local.notification_channels
  user_labels           = local.common_user_labels

  conditions {
    display_name = "Undelivered messages in the dead-letter subscription"

    condition_threshold {
      filter = join(" AND ", [
        "metric.type = \"pubsub.googleapis.com/subscription/num_undelivered_messages\"",
        "resource.type = \"pubsub_subscription\"",
        "resource.labels.subscription_id = \"${var.dlq_subscription_id}\"",
      ])
      comparison      = "COMPARISON_GT"
      threshold_value = 0
      duration        = "0s"

      aggregations {
        alignment_period     = "60s"
        per_series_aligner   = "ALIGN_MAX"
        cross_series_reducer = "REDUCE_MAX"
        group_by_fields      = ["resource.label.subscription_id"]
      }

      trigger {
        count = 1
      }
    }
  }

  alert_strategy {
    auto_close = "604800s"
  }

  documentation {
    mime_type = "text/markdown"
    subject   = "[SpawnOps] DLQ backlog detected on $${resource.label.subscription_id}"
    content = join("\n", [
      "## What happened",
      "At least one price event failed 5 push deliveries to `analytics-py` and waits in `$${resource.label.subscription_id}`. Messages are deleted after 7 days.",
      "",
      "## Triage",
      "1. Inspect without acknowledging. Never add `--auto-ack`: it deletes the messages.",
      "   `gcloud pubsub subscriptions pull ${var.dlq_subscription_id} --limit=5 --format=json`",
      "2. Copy `event_id` and `trace_id` from the message attributes and find the failed deliveries in Cloud Logging:",
      "   `resource.type=\"cloud_run_revision\" AND resource.labels.service_name=\"analytics-py\" AND (jsonPayload.event_id=\"<event_id>\" OR jsonPayload.trace_id=\"<trace_id>\")`",
      "3. Common causes: Neon unavailable, a failed deploy or migration, an event that breaks the schema.",
      "",
      "## Fix",
      "1. Fix the root cause first, or the message comes back here.",
      "2. Replay the event with its original body (`message.data` is base64) and attributes. Ingestion is idempotent by `event_id`, so a replay is safe:",
      "   `gcloud pubsub topics publish ${var.pubsub_topic_id} --message='<decoded body>' --attribute='event_id=<event_id>,trace_id=<trace_id>'`",
      "3. Pull again and acknowledge within 60 seconds, while the `ackId` is valid:",
      "   `gcloud pubsub subscriptions ack ${var.dlq_subscription_id} --ack-ids='<ackId>'`",
      "",
      "The incident closes by itself once the backlog returns to 0.",
    ])
  }
}
