# Offline checks of the four alert policies
# (specs/004-monitoring-as-code/contracts/monitoring-policies-and-dashboard.md §2).
# Uses mock_provider, so `terraform test` needs no GCP credentials and makes no API call.

mock_provider "google" {}

variables {
  project_id                       = "spawnops-test"
  dlq_subscription_id              = "test-dlq-pull"
  pubsub_topic_id                  = "test-prices"
  push_subscription_id             = "test-prices-push"
  cloud_run_service_names          = ["test-collector", "test-analytics", "test-n8n"]
  scheduler_job_names              = ["test-collect", "test-dispatch"]
  additional_notification_channels = ["projects/spawnops-test/notificationChannels/123"]
}

# --- Policy A: dead-letter queue backlog (US1) ---

run "dlq_alert_fires_on_the_first_dead_lettered_message" {
  command = plan

  assert {
    condition = (
      google_monitoring_alert_policy.dlq_messages.project == "spawnops-test" &&
      google_monitoring_alert_policy.dlq_messages.display_name == "SpawnOps — Pub/Sub DLQ Messages Present" &&
      google_monitoring_alert_policy.dlq_messages.combiner == "OR" &&
      google_monitoring_alert_policy.dlq_messages.enabled == true &&
      google_monitoring_alert_policy.dlq_messages.user_labels == tomap({
        app        = "spawnops"
        component  = "monitoring"
        managed-by = "terraform"
      })
    )
    error_message = "The DLQ policy must be enabled and carry the contract name, combiner and labels."
  }

  assert {
    condition = google_monitoring_alert_policy.dlq_messages.conditions[0].condition_threshold[0].filter == join(" AND ", [
      "metric.type = \"pubsub.googleapis.com/subscription/num_undelivered_messages\"",
      "resource.type = \"pubsub_subscription\"",
      "resource.labels.subscription_id = \"test-dlq-pull\"",
    ])
    error_message = "The DLQ filter must watch the undelivered messages of the wired dead-letter subscription."
  }

  assert {
    condition = (
      length(google_monitoring_alert_policy.dlq_messages.conditions) == 1 &&
      google_monitoring_alert_policy.dlq_messages.conditions[0].condition_threshold[0].comparison == "COMPARISON_GT" &&
      google_monitoring_alert_policy.dlq_messages.conditions[0].condition_threshold[0].threshold_value == 0 &&
      google_monitoring_alert_policy.dlq_messages.conditions[0].condition_threshold[0].duration == "0s" &&
      google_monitoring_alert_policy.dlq_messages.conditions[0].condition_threshold[0].trigger[0].count == 1
    )
    error_message = "One dead-lettered message must be enough to open the incident."
  }

  assert {
    condition = (
      google_monitoring_alert_policy.dlq_messages.conditions[0].condition_threshold[0].aggregations[0].alignment_period == "60s" &&
      google_monitoring_alert_policy.dlq_messages.conditions[0].condition_threshold[0].aggregations[0].per_series_aligner == "ALIGN_MAX" &&
      google_monitoring_alert_policy.dlq_messages.conditions[0].condition_threshold[0].aggregations[0].cross_series_reducer == "REDUCE_MAX" &&
      google_monitoring_alert_policy.dlq_messages.conditions[0].condition_threshold[0].aggregations[0].group_by_fields == tolist(["resource.label.subscription_id"])
    )
    error_message = "The DLQ aggregation must match the contract."
  }
}

run "dlq_incident_stays_open_while_messages_wait" {
  command = plan

  assert {
    condition     = google_monitoring_alert_policy.dlq_messages.alert_strategy[0].auto_close == "604800s"
    error_message = "The DLQ incident must not auto-close before the 7-day message retention ends."
  }

  assert {
    condition     = length(google_monitoring_alert_policy.dlq_messages.alert_strategy[0].notification_rate_limit) == 0
    error_message = "notification_rate_limit only works on LogMatch policies and must be omitted."
  }

  assert {
    condition     = google_monitoring_alert_policy.dlq_messages.notification_channels == tolist(["projects/spawnops-test/notificationChannels/123"])
    error_message = "The DLQ policy must notify the effective channels."
  }
}

run "dlq_runbook_explains_how_to_inspect_without_acking" {
  command = plan

  assert {
    condition = (
      google_monitoring_alert_policy.dlq_messages.documentation[0].mime_type == "text/markdown" &&
      google_monitoring_alert_policy.dlq_messages.documentation[0].subject == "[SpawnOps] DLQ backlog detected on $${resource.label.subscription_id}"
    )
    error_message = "The subject must keep the literal Cloud Monitoring variable."
  }

  assert {
    condition = alltrue([
      for text in [
        "gcloud pubsub subscriptions pull test-dlq-pull --limit=5 --format=json",
        "gcloud pubsub topics publish test-prices",
        "gcloud pubsub subscriptions ack test-dlq-pull",
        "event_id",
        "trace_id",
        "analytics-py",
      ] : strcontains(google_monitoring_alert_policy.dlq_messages.documentation[0].content, text)
    ])
    error_message = "The DLQ runbook must cover inspection, log correlation, replay and ack."
  }

  assert {
    condition = (
      !can(regex("subscriptions pull[^\n]*--auto-ack", google_monitoring_alert_policy.dlq_messages.documentation[0].content)) &&
      !strcontains(google_monitoring_alert_policy.dlq_messages.documentation[0].content, "\r")
    )
    error_message = "The pull command must not use --auto-ack (it drops the message), and the text must not depend on the checkout's line endings."
  }

  assert {
    condition     = contains(keys(output.alert_policy_names), "dlq_messages")
    error_message = "The DLQ policy name must be exported."
  }
}

# --- Policy B: Cloud Run 5xx responses (US2) ---

run "cloud_run_alert_fires_on_the_first_5xx_of_any_service" {
  command = plan

  assert {
    condition = (
      google_monitoring_alert_policy.cloud_run_5xx.project == "spawnops-test" &&
      google_monitoring_alert_policy.cloud_run_5xx.display_name == "SpawnOps — Cloud Run 5xx Server Errors" &&
      google_monitoring_alert_policy.cloud_run_5xx.combiner == "OR" &&
      google_monitoring_alert_policy.cloud_run_5xx.enabled == true &&
      google_monitoring_alert_policy.cloud_run_5xx.user_labels == tomap({
        app        = "spawnops"
        component  = "monitoring"
        managed-by = "terraform"
      })
    )
    error_message = "The 5xx policy must be enabled and carry the contract name, combiner and labels."
  }

  assert {
    condition = google_monitoring_alert_policy.cloud_run_5xx.conditions[0].condition_threshold[0].filter == join(" AND ", [
      "metric.type = \"run.googleapis.com/request_count\"",
      "resource.type = \"cloud_run_revision\"",
      "(resource.labels.service_name = \"test-collector\" OR resource.labels.service_name = \"test-analytics\" OR resource.labels.service_name = \"test-n8n\")",
      "metric.labels.response_code_class = \"5xx\"",
    ])
    error_message = "The filter must count only the 5xx responses of every wired service (never 4xx)."
  }

  assert {
    condition = (
      length(google_monitoring_alert_policy.cloud_run_5xx.conditions) == 1 &&
      google_monitoring_alert_policy.cloud_run_5xx.conditions[0].condition_threshold[0].comparison == "COMPARISON_GT" &&
      google_monitoring_alert_policy.cloud_run_5xx.conditions[0].condition_threshold[0].threshold_value == 0 &&
      google_monitoring_alert_policy.cloud_run_5xx.conditions[0].condition_threshold[0].duration == "0s" &&
      google_monitoring_alert_policy.cloud_run_5xx.conditions[0].condition_threshold[0].trigger[0].count == 1
    )
    error_message = "By default a single 5xx response must open the incident."
  }

  assert {
    condition = (
      google_monitoring_alert_policy.cloud_run_5xx.conditions[0].condition_threshold[0].aggregations[0].alignment_period == "300s" &&
      google_monitoring_alert_policy.cloud_run_5xx.conditions[0].condition_threshold[0].aggregations[0].per_series_aligner == "ALIGN_SUM" &&
      google_monitoring_alert_policy.cloud_run_5xx.conditions[0].condition_threshold[0].aggregations[0].cross_series_reducer == "REDUCE_SUM" &&
      google_monitoring_alert_policy.cloud_run_5xx.conditions[0].condition_threshold[0].aggregations[0].group_by_fields == tolist(["resource.label.service_name"])
    )
    error_message = "Errors must be summed per service, so each failing service opens its own incident."
  }
}

run "cloud_run_alert_threshold_and_window_are_tunable" {
  command = plan

  variables {
    cloud_run_5xx_threshold                = 5
    cloud_run_5xx_alignment_period_seconds = 600
  }

  assert {
    condition     = google_monitoring_alert_policy.cloud_run_5xx.conditions[0].condition_threshold[0].threshold_value == 4
    error_message = "A threshold of 5 must be sent as \"greater than 4\"."
  }

  assert {
    condition     = google_monitoring_alert_policy.cloud_run_5xx.conditions[0].condition_threshold[0].aggregations[0].alignment_period == "600s"
    error_message = "The counting window must follow cloud_run_5xx_alignment_period_seconds."
  }
}

run "cloud_run_incident_closes_soon_after_the_errors_stop" {
  command = plan

  assert {
    condition     = google_monitoring_alert_policy.cloud_run_5xx.alert_strategy[0].auto_close == "1800s"
    error_message = "A sparse error series must auto-close after 30 minutes without data."
  }

  assert {
    condition     = length(google_monitoring_alert_policy.cloud_run_5xx.alert_strategy[0].notification_rate_limit) == 0
    error_message = "notification_rate_limit only works on LogMatch policies and must be omitted."
  }

  assert {
    condition     = google_monitoring_alert_policy.cloud_run_5xx.notification_channels == tolist(["projects/spawnops-test/notificationChannels/123"])
    error_message = "The 5xx policy must notify the effective channels."
  }
}

run "cloud_run_runbook_points_to_the_failing_service" {
  command = plan

  assert {
    condition = (
      google_monitoring_alert_policy.cloud_run_5xx.documentation[0].mime_type == "text/markdown" &&
      google_monitoring_alert_policy.cloud_run_5xx.documentation[0].subject == "[SpawnOps] Cloud Run 5xx on $${resource.label.service_name}"
    )
    error_message = "The subject must keep the literal Cloud Monitoring variable."
  }

  assert {
    condition = alltrue([
      for text in [
        "resource.labels.service_name=\"$${resource.label.service_name}\"",
        "severity>=ERROR",
        "trace_id",
        "event_id",
        "Neon",
        "gcloud run revisions list --service=$${resource.label.service_name}",
        "503",
      ] : strcontains(google_monitoring_alert_policy.cloud_run_5xx.documentation[0].content, text)
    ])
    error_message = "The 5xx runbook must cover the service logs, Neon, recent revisions and transient n8n 503s."
  }

  assert {
    condition     = !strcontains(google_monitoring_alert_policy.cloud_run_5xx.documentation[0].content, "\r")
    error_message = "The runbook must not depend on the checkout's line endings."
  }

  assert {
    condition     = contains(keys(output.alert_policy_names), "cloud_run_5xx")
    error_message = "The 5xx policy name must be exported."
  }
}
