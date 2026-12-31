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
    condition = alltrue([
      for text in [
        "widen the time range to the last 7 days",
        "httpRequest.requestUrl:\"/internal/pubsub/price-collected\" AND httpRequest.status>=400",
        "jsonPayload.reason",
        "unknown_listing",
        "Bash or Cloud Shell",
      ] : strcontains(google_monitoring_alert_policy.dlq_messages.documentation[0].content, text)
    ])
    error_message = "The DLQ runbook must work with the 5-minute default of Logs Explorer, cover requests rejected before the event is read, permanent rejections and shells that strip JSON quotes."
  }

  assert {
    condition = can(regex(
      "(?s)gcloud pubsub topics publish.*jsonPayload\\.event=\"pubsub_message_processed\".*gcloud pubsub subscriptions ack",
      google_monitoring_alert_policy.dlq_messages.documentation[0].content,
    ))
    error_message = "The original message is the only intact copy: confirm that the replay was processed before the ack."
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
    condition = alltrue([
      for text in [
        "widen the time range to the last 24 hours",
        "Upgrading n8n",
        "--to-latest",
        "no new email",
      ] : strcontains(google_monitoring_alert_policy.cloud_run_5xx.documentation[0].content, text)
    ])
    error_message = "The 5xx runbook must cover the Logs Explorer default, the n8n rollback exception, the pinned traffic and the email behavior."
  }

  assert {
    condition     = !can(regex("update-traffic \\$\\{", google_monitoring_alert_policy.cloud_run_5xx.documentation[0].content))
    error_message = "The rollback command must not be filled in with the failing service: it would be unsafe for n8n, whose old revision cannot run on a migrated database."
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

# Cloud Run keeps sending 5xx points with value 0 while the instance is alive, so the incident of
# 2026-12-29 closed 9 minutes after the error. auto_close matters only when the data stops.
run "cloud_run_runbook_states_both_closing_times" {
  command = plan

  variables {
    cloud_run_5xx_alignment_period_seconds = 600
  }

  assert {
    condition = alltrue([
      for text in [
        "once a 10-minute window has no 5xx",
        "stops sending data",
        "45 minutes or more after the last error",
      ] : strcontains(google_monitoring_alert_policy.cloud_run_5xx.documentation[0].content, text)
    ])
    error_message = "The 5xx runbook must say that the incident closes when the counting window is clean, and only takes 45 minutes or more when the data stops."
  }

  assert {
    condition     = !strcontains(google_monitoring_alert_policy.cloud_run_5xx.documentation[0].content, "a few minutes")
    error_message = "The 5xx runbook must not promise a fixed delay: the counting window can be set to up to 60 minutes."
  }
}

# --- Policy C: Cloud Scheduler failed executions (US3) ---

run "scheduler_alert_fires_on_the_first_error_entry_of_any_job" {
  command = plan

  assert {
    condition = (
      google_monitoring_alert_policy.scheduler_failures.project == "spawnops-test" &&
      google_monitoring_alert_policy.scheduler_failures.display_name == "SpawnOps — Cloud Scheduler Failed Execution" &&
      google_monitoring_alert_policy.scheduler_failures.combiner == "OR" &&
      google_monitoring_alert_policy.scheduler_failures.enabled == true &&
      google_monitoring_alert_policy.scheduler_failures.user_labels == tomap({
        app        = "spawnops"
        component  = "monitoring"
        managed-by = "terraform"
      })
    )
    error_message = "The Scheduler policy must be enabled and carry the contract name, combiner and labels."
  }

  assert {
    condition = google_monitoring_alert_policy.scheduler_failures.conditions[0].condition_threshold[0].filter == join(" AND ", [
      "metric.type = \"logging.googleapis.com/log_entry_count\"",
      "resource.type = \"cloud_scheduler_job\"",
      "(resource.labels.job_id = \"test-collect\" OR resource.labels.job_id = \"test-dispatch\")",
      "metric.labels.severity = \"ERROR\"",
    ])
    error_message = "The filter must count only the ERROR entries of every wired job, so idle or paused jobs never match."
  }

  assert {
    condition = (
      length(google_monitoring_alert_policy.scheduler_failures.conditions) == 1 &&
      google_monitoring_alert_policy.scheduler_failures.conditions[0].condition_threshold[0].comparison == "COMPARISON_GT" &&
      google_monitoring_alert_policy.scheduler_failures.conditions[0].condition_threshold[0].threshold_value == 0 &&
      google_monitoring_alert_policy.scheduler_failures.conditions[0].condition_threshold[0].duration == "0s" &&
      google_monitoring_alert_policy.scheduler_failures.conditions[0].condition_threshold[0].trigger[0].count == 1
    )
    error_message = "A single failed execution must open the incident: the jobs never retry."
  }

  assert {
    condition = (
      google_monitoring_alert_policy.scheduler_failures.conditions[0].condition_threshold[0].aggregations[0].alignment_period == "300s" &&
      google_monitoring_alert_policy.scheduler_failures.conditions[0].condition_threshold[0].aggregations[0].per_series_aligner == "ALIGN_SUM" &&
      google_monitoring_alert_policy.scheduler_failures.conditions[0].condition_threshold[0].aggregations[0].cross_series_reducer == "REDUCE_SUM" &&
      google_monitoring_alert_policy.scheduler_failures.conditions[0].condition_threshold[0].aggregations[0].group_by_fields == tolist(["resource.label.job_id"])
    )
    error_message = "Failures must be summed per job, so each failing job opens its own incident."
  }
}

run "scheduler_incident_closes_soon_after_the_failure" {
  command = plan

  assert {
    condition     = google_monitoring_alert_policy.scheduler_failures.alert_strategy[0].auto_close == "1800s"
    error_message = "A single ERROR entry must auto-close after 30 minutes without data."
  }

  assert {
    condition     = length(google_monitoring_alert_policy.scheduler_failures.alert_strategy[0].notification_rate_limit) == 0
    error_message = "notification_rate_limit only works on LogMatch policies and must be omitted."
  }

  assert {
    condition     = google_monitoring_alert_policy.scheduler_failures.notification_channels == tolist(["projects/spawnops-test/notificationChannels/123"])
    error_message = "The Scheduler policy must notify the effective channels."
  }
}

# On 2026-12-18 Cloud Scheduler logged a 502 while n8n completed the same request with a 200.
run "scheduler_runbook_checks_cloud_run_before_anything_else" {
  command = plan

  assert {
    condition = (
      google_monitoring_alert_policy.scheduler_failures.documentation[0].mime_type == "text/markdown" &&
      google_monitoring_alert_policy.scheduler_failures.documentation[0].subject == "[SpawnOps] Cloud Scheduler failure on $${resource.label.job_id}"
    )
    error_message = "The subject must keep the literal Cloud Monitoring variable."
  }

  assert {
    condition = alltrue([
      for text in [
        "2026-12-18",
        "502",
        "200",
        "114 s",
        "resource.labels.service_name=(\"collector-go\" OR \"n8n\")",
        "httpRequest.status",
        "jsonPayload.debugInfo",
        "trace_id",
        "6 hours",
        "gcloud scheduler jobs run $${resource.label.job_id}",
      ] : strcontains(google_monitoring_alert_policy.scheduler_failures.documentation[0].content, text)
    ])
    error_message = "The Scheduler runbook must cover the Cloud Run check, the 2026-12-18 precedent, the failure details and the manual run."
  }

  assert {
    condition = alltrue([
      for text in [
        "widen the time range to the last 24 hours",
        "(httpRequest.requestUrl:\"/internal/collect\" OR httpRequest.requestUrl:\"/webhook/spawnops-dispatch-alerts\")",
        "45 minutes or more",
        "no new email",
      ] : strcontains(google_monitoring_alert_policy.scheduler_failures.documentation[0].content, text)
    ])
    error_message = "The Cloud Run check must match only the requests of the jobs: a 200 of a search or of the Telegram bot would hide a real failure."
  }

  assert {
    condition = length(regexall(
      "(?s)jobs run.*First check what Cloud Run answered",
      google_monitoring_alert_policy.scheduler_failures.documentation[0].content,
    )) == 0
    error_message = "No command that runs the job again may appear before step 1."
  }

  assert {
    condition = can(regex(
      "(?s)1\\. \\*\\*First check what Cloud Run answered.*gcloud scheduler jobs run",
      google_monitoring_alert_policy.scheduler_failures.documentation[0].content,
    ))
    error_message = "Checking Cloud Run must be step 1, before the command that runs the job again."
  }

  assert {
    condition     = !strcontains(google_monitoring_alert_policy.scheduler_failures.documentation[0].content, "\r")
    error_message = "The runbook must not depend on the checkout's line endings."
  }

  assert {
    condition     = contains(keys(output.alert_policy_names), "scheduler_failures")
    error_message = "The Scheduler policy name must be exported."
  }
}

# --- Policy D: no price event published (US4) ---

run "absence_alert_fires_after_seven_hours_without_a_publish" {
  command = plan

  assert {
    condition = (
      google_monitoring_alert_policy.collection_publish_absence.project == "spawnops-test" &&
      google_monitoring_alert_policy.collection_publish_absence.display_name == "SpawnOps — No Price Events Published (test-prices)" &&
      google_monitoring_alert_policy.collection_publish_absence.combiner == "OR" &&
      google_monitoring_alert_policy.collection_publish_absence.enabled == true &&
      google_monitoring_alert_policy.collection_publish_absence.user_labels == tomap({
        app        = "spawnops"
        component  = "monitoring"
        managed-by = "terraform"
      })
    )
    error_message = "The absence policy must be enabled and carry the contract name, combiner and labels."
  }

  assert {
    condition = google_monitoring_alert_policy.collection_publish_absence.conditions[0].condition_absent[0].filter == join(" AND ", [
      "metric.type = \"pubsub.googleapis.com/topic/send_request_count\"",
      "resource.type = \"pubsub_topic\"",
      "resource.labels.topic_id = \"test-prices\"",
      "metric.labels.response_class = \"success\"",
    ])
    error_message = "The filter must watch the successful publishes to the wired price topic."
  }

  assert {
    condition = (
      length(google_monitoring_alert_policy.collection_publish_absence.conditions) == 1 &&
      length(google_monitoring_alert_policy.collection_publish_absence.conditions[0].condition_threshold) == 0 &&
      google_monitoring_alert_policy.collection_publish_absence.conditions[0].condition_absent[0].duration == "25200s" &&
      google_monitoring_alert_policy.collection_publish_absence.conditions[0].condition_absent[0].trigger[0].count == 1
    )
    error_message = "The condition must be an absence of 7 hours, longer than the 6-hour collection interval."
  }

  assert {
    condition = (
      google_monitoring_alert_policy.collection_publish_absence.conditions[0].condition_absent[0].aggregations[0].alignment_period == "300s" &&
      google_monitoring_alert_policy.collection_publish_absence.conditions[0].condition_absent[0].aggregations[0].per_series_aligner == "ALIGN_SUM" &&
      google_monitoring_alert_policy.collection_publish_absence.conditions[0].condition_absent[0].aggregations[0].cross_series_reducer == "REDUCE_SUM" &&
      google_monitoring_alert_policy.collection_publish_absence.conditions[0].condition_absent[0].aggregations[0].group_by_fields == tolist(["resource.label.topic_id"])
    )
    error_message = "The absence aggregation must match the contract."
  }
}

run "absence_window_is_tunable" {
  command = plan

  variables {
    publish_absence_duration_seconds = 46800
  }

  assert {
    condition     = google_monitoring_alert_policy.collection_publish_absence.conditions[0].condition_absent[0].duration == "46800s"
    error_message = "The absence window must follow publish_absence_duration_seconds."
  }

  assert {
    condition = (
      endswith(google_monitoring_alert_policy.collection_publish_absence.documentation[0].subject, "for ~13h") &&
      strcontains(google_monitoring_alert_policy.collection_publish_absence.documentation[0].content, "13 hours")
    )
    error_message = "The notification must state the configured window, not a fixed one."
  }
}

# While the collection is down no data arrives: a short auto_close would hide a live outage.
run "absence_incident_stays_open_during_a_long_outage" {
  command = plan

  assert {
    condition     = google_monitoring_alert_policy.collection_publish_absence.alert_strategy[0].auto_close == "604800s"
    error_message = "The absence incident must stay open for days, not minutes."
  }

  assert {
    condition     = length(google_monitoring_alert_policy.collection_publish_absence.alert_strategy[0].notification_rate_limit) == 0
    error_message = "notification_rate_limit only works on LogMatch policies and must be omitted."
  }

  assert {
    condition     = google_monitoring_alert_policy.collection_publish_absence.notification_channels == tolist(["projects/spawnops-test/notificationChannels/123"])
    error_message = "The absence policy must notify the effective channels."
  }
}

run "absence_runbook_covers_silent_and_missed_collections" {
  command = plan

  assert {
    condition = (
      google_monitoring_alert_policy.collection_publish_absence.documentation[0].mime_type == "text/markdown" &&
      google_monitoring_alert_policy.collection_publish_absence.documentation[0].subject == "[SpawnOps] Collection silence: no publishes on $${resource.label.topic_id} for ~7h"
    )
    error_message = "The subject must keep the literal Cloud Monitoring variable."
  }

  assert {
    condition = alltrue([
      for text in [
        "7 hours",
        "HTTP 200",
        "collection_cycle_completed",
        "listing_collection_failed",
        "trace_id",
        "active-listings.json",
        "collector-go-collect",
        "gcloud scheduler jobs describe collector-go-collect",
        "snooze",
      ] : strcontains(google_monitoring_alert_policy.collection_publish_absence.documentation[0].content, text)
    ])
    error_message = "The absence runbook must cover the collector logs, the GCS manifest, the Scheduler job and planned pauses."
  }

  assert {
    condition = alltrue([
      for text in [
        "widen the time range to the last 24 hours",
        "jsonPayload.message=~\"^collection_cycle_\"",
        "collection_cycle_failed",
        "jsonPayload.error",
      ] : strcontains(google_monitoring_alert_policy.collection_publish_absence.documentation[0].content, text)
    ])
    error_message = "The absence runbook must work with the 5-minute default of Logs Explorer and tell a failed cycle from one that never ran."
  }

  assert {
    condition     = !strcontains(google_monitoring_alert_policy.collection_publish_absence.documentation[0].content, "\r")
    error_message = "The runbook must not depend on the checkout's line endings."
  }
}

# --- All policies ---

run "every_policy_notifies_the_operator_email" {
  command = apply

  variables {
    alert_email                      = "alerts@example.com"
    additional_notification_channels = []
  }

  assert {
    condition = alltrue([
      for channels in [
        google_monitoring_alert_policy.dlq_messages.notification_channels,
        google_monitoring_alert_policy.cloud_run_5xx.notification_channels,
        google_monitoring_alert_policy.scheduler_failures.notification_channels,
        google_monitoring_alert_policy.collection_publish_absence.notification_channels,
      ] : channels == tolist([google_monitoring_notification_channel.email[0].name])
    ])
    error_message = "All four policies must notify the operator email channel."
  }

  assert {
    condition = output.alert_policy_names == {
      dlq_messages               = google_monitoring_alert_policy.dlq_messages.name
      cloud_run_5xx              = google_monitoring_alert_policy.cloud_run_5xx.name
      scheduler_failures         = google_monitoring_alert_policy.scheduler_failures.name
      collection_publish_absence = google_monitoring_alert_policy.collection_publish_absence.name
    }
    error_message = "alert_policy_names must map every policy key to its resource name."
  }
}
