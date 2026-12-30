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

  # Explicit OR clauses are valid in both alert policies and dashboard tiles (R-002).
  cloud_run_services_filter = "(${join(" OR ", [for name in var.cloud_run_service_names : "resource.labels.service_name = \"${name}\""])})"
  scheduler_jobs_filter     = "(${join(" OR ", [for name in var.scheduler_job_names : "resource.labels.job_id = \"${name}\""])})"

  # Absence window as text for the notification: 25200 -> 7, 23400 -> 6.5.
  publish_absence_hours = floor(var.publish_absence_duration_seconds / 360) / 10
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
      "Logs Explorer opens on the last 5 minutes: widen the time range to the last 7 days before you run a query.",
      "",
      "1. Inspect without acknowledging. Never add `--auto-ack`: it deletes the messages.",
      "   `gcloud pubsub subscriptions pull ${var.dlq_subscription_id} --limit=5 --format=json`",
      "2. Copy `event_id` and `trace_id` from the message attributes and find the failed deliveries in Cloud Logging:",
      "   `resource.type=\"cloud_run_revision\" AND resource.labels.service_name=\"analytics-py\" AND (jsonPayload.event_id=\"<event_id>\" OR jsonPayload.trace_id=\"<trace_id>\")`",
      "   A `pubsub_message_rejected` entry gives the cause in `jsonPayload.reason`.",
      "3. If nothing matches, the request was refused before the event was read (HTTP 401 or a bad envelope), or never reached the app:",
      "   `resource.type=\"cloud_run_revision\" AND resource.labels.service_name=\"analytics-py\" AND httpRequest.requestUrl:\"/internal/pubsub/price-collected\" AND httpRequest.status>=400`",
      "4. Common causes: Neon unavailable, a failed deploy or migration, an event that breaks the schema.",
      "",
      "## Fix",
      "1. Fix the root cause first, or the message comes back here. An event rejected for good, such as `unknown_listing`, has nothing to replay: go to step 4.",
      "2. Replay the event with its original body (`message.data` is base64) and attributes. Ingestion is idempotent by `event_id`, so a replay is safe. Use Bash or Cloud Shell: Windows PowerShell strips the quotes of the JSON body:",
      "   `gcloud pubsub topics publish ${var.pubsub_topic_id} --message='<decoded body>' --attribute='event_id=<event_id>,trace_id=<trace_id>'`",
      "3. Confirm that the replay was processed. Until then, the message here is the only intact copy:",
      "   `resource.labels.service_name=\"analytics-py\" AND jsonPayload.event=\"pubsub_message_processed\" AND jsonPayload.event_id=\"<event_id>\"`",
      "4. Pull again, check that it is the same `event_id`, and acknowledge it within 60 seconds, while the `ackId` is valid:",
      "   `gcloud pubsub subscriptions ack ${var.dlq_subscription_id} --ack-ids='<ackId>'`",
      "",
      "The incident closes by itself once the backlog returns to 0.",
    ])
  }
}

# US2: any 5xx of a production service. 4xx answers (bad tokens, unknown paths, rate limits) are
# expected on public services and never counted. Grouping by service merges revisions and codes.
resource "google_monitoring_alert_policy" "cloud_run_5xx" {
  project               = var.project_id
  display_name          = "SpawnOps — Cloud Run 5xx Server Errors"
  combiner              = "OR"
  enabled               = true
  notification_channels = local.notification_channels
  user_labels           = local.common_user_labels

  conditions {
    display_name = "5xx responses of one Cloud Run service"

    condition_threshold {
      filter = join(" AND ", [
        "metric.type = \"run.googleapis.com/request_count\"",
        "resource.type = \"cloud_run_revision\"",
        local.cloud_run_services_filter,
        "metric.labels.response_code_class = \"5xx\"",
      ])
      comparison      = "COMPARISON_GT"
      threshold_value = var.cloud_run_5xx_threshold - 1
      duration        = "0s"

      aggregations {
        alignment_period     = "${var.cloud_run_5xx_alignment_period_seconds}s"
        per_series_aligner   = "ALIGN_SUM"
        cross_series_reducer = "REDUCE_SUM"
        group_by_fields      = ["resource.label.service_name"]
      }

      trigger {
        count = 1
      }
    }
  }

  # While the instance is alive, Cloud Run keeps sending points with value 0 after an error, so a clean
  # window ends the incident. auto_close covers an instance that stops before that.
  alert_strategy {
    auto_close = "1800s"
  }

  documentation {
    mime_type = "text/markdown"
    subject   = "[SpawnOps] Cloud Run 5xx on $${resource.label.service_name}"
    content = join("\n", [
      "## What happened",
      "`$${resource.label.service_name}` answered at least ${var.cloud_run_5xx_threshold} request(s) with HTTP 5xx.",
      "",
      "## Triage",
      "Logs Explorer opens on the last 5 minutes: widen the time range to the last 24 hours before you run a query.",
      "",
      "1. Find the failed requests and errors in Cloud Logging:",
      "   `resource.type=\"cloud_run_revision\" AND resource.labels.service_name=\"$${resource.label.service_name}\" AND severity>=ERROR`",
      "2. For `collector-go` and `analytics-py`, follow the request with `jsonPayload.trace_id` and the price event with `jsonPayload.event_id`.",
      "3. Check that Neon PostgreSQL is available: `analytics-py` and `n8n` depend on it.",
      "4. Check for a recent revision:",
      "   `gcloud run revisions list --service=$${resource.label.service_name} --region=<region> --limit=5`",
      "",
      "## Fix",
      "- One isolated 503 of an idle `n8n` instance usually recovers by itself on the next cycle.",
      "- Repeated 5xx responses of `collector-go` or `analytics-py` need a fix, or a rollback to the previous revision:",
      "  `gcloud run services update-traffic <collector-go or analytics-py> --region=<region> --to-revisions=<revision>=100`",
      "  This pins the traffic: once a fixed revision is deployed, run the command again with `--to-latest`.",
      "- Do not move `n8n` traffic back after an upgrade: the old revision cannot run on a migrated database. Follow \"Upgrading n8n\" in `docs/deployment.md`.",
      "",
      "The incident closes by itself once a ${var.cloud_run_5xx_alignment_period_seconds / 60}-minute window has no 5xx. If the service stops sending data before that, it closes 45 minutes or more after the last error. While it is open, new errors of the same service join it and send no new email.",
    ])
  }
}

# US3: Cloud Scheduler has no metrics of its own, so this counts its ERROR log entries through a free
# system metric. A failed run writes 1 INFO (start) and 1 ERROR (finish); a successful one 2 INFO.
# Idle and paused jobs write nothing, so they never match.
resource "google_monitoring_alert_policy" "scheduler_failures" {
  project               = var.project_id
  display_name          = "SpawnOps — Cloud Scheduler Failed Execution"
  combiner              = "OR"
  enabled               = true
  notification_channels = local.notification_channels
  user_labels           = local.common_user_labels

  conditions {
    display_name = "Failed executions of one Cloud Scheduler job"

    condition_threshold {
      filter = join(" AND ", [
        "metric.type = \"logging.googleapis.com/log_entry_count\"",
        "resource.type = \"cloud_scheduler_job\"",
        local.scheduler_jobs_filter,
        "metric.labels.severity = \"ERROR\"",
      ])
      comparison      = "COMPARISON_GT"
      threshold_value = 0
      duration        = "0s"

      aggregations {
        alignment_period     = "300s"
        per_series_aligner   = "ALIGN_SUM"
        cross_series_reducer = "REDUCE_SUM"
        group_by_fields      = ["resource.label.job_id"]
      }

      trigger {
        count = 1
      }
    }
  }

  # A failure writes a single entry and its data stops about a minute later, so auto_close is expected
  # to end the incident (no real one observed yet).
  alert_strategy {
    auto_close = "1800s"
  }

  documentation {
    mime_type = "text/markdown"
    subject   = "[SpawnOps] Cloud Scheduler failure on $${resource.label.job_id}"
    content = join("\n", [
      "## What happened",
      "Cloud Scheduler recorded a failed execution of `$${resource.label.job_id}`.",
      "",
      "## Triage",
      "Logs Explorer opens on the last 5 minutes: widen the time range to the last 24 hours before you run a query.",
      "",
      "1. **First check what Cloud Run answered, before running the job again or changing anything.** The request may have succeeded: on 2026-12-18 Cloud Scheduler logged a 502 for `n8n-dispatch-alerts` while `n8n` completed the same request with a 200 after 114 s. `collector-go-collect` calls `collector-go`, and `n8n-dispatch-alerts` calls `n8n`:",
      "   `resource.type=\"cloud_run_revision\" AND resource.labels.service_name=(\"collector-go\" OR \"n8n\") AND httpRequest.status>=200 AND (httpRequest.requestUrl:\"/internal/collect\" OR httpRequest.requestUrl:\"/webhook/spawnops-dispatch-alerts\")`",
      "2. If Cloud Run answered 2xx to the request of this run (compare the time), the work is done: stop here.",
      "3. Otherwise read `httpRequest.status` and `jsonPayload.debugInfo` of the failed attempt:",
      "   `resource.type=\"cloud_scheduler_job\" AND resource.labels.job_id=\"$${resource.label.job_id}\" AND severity=ERROR`",
      "4. For `collector-go`, follow the collection cycle in its logs with `jsonPayload.trace_id`.",
      "",
      "## Fix",
      "The jobs never retry, so a confirmed failure waits 6 hours for the next run. After fixing the cause, run it now with:",
      "`gcloud scheduler jobs run $${resource.label.job_id} --location=<region>`",
      "",
      "The incident closes by itself 45 minutes or more after the failure. Until then, a new failure of the same job joins it and sends no new email.",
    ])
  }
}

# US4: collector-go answers 200 even when every storefront fails and nothing is published, and a
# collection that never runs leaves no error at all. Both show up as silence on the topic.
resource "google_monitoring_alert_policy" "collection_publish_absence" {
  project               = var.project_id
  display_name          = "SpawnOps — No Price Events Published (${var.pubsub_topic_id})"
  combiner              = "OR"
  enabled               = true
  notification_channels = local.notification_channels
  user_labels           = local.common_user_labels

  conditions {
    display_name = "No successful publish to the price event topic"

    condition_absent {
      filter = join(" AND ", [
        "metric.type = \"pubsub.googleapis.com/topic/send_request_count\"",
        "resource.type = \"pubsub_topic\"",
        "resource.labels.topic_id = \"${var.pubsub_topic_id}\"",
        "metric.labels.response_class = \"success\"",
      ])
      duration = "${var.publish_absence_duration_seconds}s"

      aggregations {
        alignment_period     = "300s"
        per_series_aligner   = "ALIGN_SUM"
        cross_series_reducer = "REDUCE_SUM"
        group_by_fields      = ["resource.label.topic_id"]
      }

      trigger {
        count = 1
      }
    }
  }

  # No data arrives while the collection is down: a short auto_close would end the incident with the
  # problem still there. A new publish closes it right away.
  alert_strategy {
    auto_close = "604800s"
  }

  documentation {
    mime_type = "text/markdown"
    subject   = "[SpawnOps] Collection silence: no publishes on $${resource.label.topic_id} for ~${local.publish_absence_hours}h"
    content = join("\n", [
      "## What happened",
      "No price event was published to `$${resource.label.topic_id}` for about ${local.publish_absence_hours} hours. Collections run every 6 hours, so at least one was missed or collected nothing. `collector-go` answers HTTP 200 even when every storefront fails, so no other alert covers this.",
      "",
      "## Triage",
      "Logs Explorer opens on the last 5 minutes: widen the time range to the last 24 hours before you run a query.",
      "",
      "1. Check whether the collection ran and what it published:",
      "   `resource.type=\"cloud_run_revision\" AND resource.labels.service_name=\"collector-go\" AND jsonPayload.message=~\"^collection_cycle_\"`",
      "   `collection_cycle_failed` means that the cycle stopped, usually because the catalog manifest could not be read: see `jsonPayload.error` and step 3.",
      "2. If `collection_cycle_completed` shows `published_events` at 0, read the storefront errors of that cycle by its `trace_id`:",
      "   `resource.labels.service_name=\"collector-go\" AND jsonPayload.message=\"listing_collection_failed\" AND jsonPayload.trace_id=\"<trace_id>\"`",
      "3. If the cycle failed or `total_listings` is 0, check the catalog manifest (the bucket is `${var.project_id}-catalog-manifest` unless `catalog_bucket_name` is set):",
      "   `gcloud storage cat gs://<catalog-bucket>/active-listings.json`",
      "4. If there is no entry at all, the collection never ran. Check the state and the last attempt of the job:",
      "   `gcloud scheduler jobs describe collector-go-collect --location=<region>`",
      "",
      "## Fix",
      "After fixing the cause, start a collection with `gcloud scheduler jobs run collector-go-collect --location=<region>`. The incident closes by itself on the next successful publish.",
      "",
      "Pausing `collector-go-collect` or emptying the catalog for longer than this window also opens this alert: snooze the policy before planned maintenance.",
    ])
  }
}

# ---------------------------------------------------------------------------
# Operations dashboard (US5, contracts/monitoring-policies-and-dashboard.md §3)
#
# Four sections on one page: a Markdown note, then its charts. The API drops zero-valued and empty
# fields, and the provider reports a key that exists only here as a change, so those keys are
# omitted; otherwise every plan would show a false diff.
# ---------------------------------------------------------------------------

locals {
  pubsub_backlog_metric    = "metric.type = \"pubsub.googleapis.com/subscription/num_undelivered_messages\" AND resource.type = \"pubsub_subscription\""
  cloud_run_revision_scope = "resource.type = \"cloud_run_revision\" AND ${local.cloud_run_services_filter}"

  dashboard_sections = [
    {
      y       = 0
      title   = "Section 1 — Pub/Sub Ingestion & DLQ"
      content = "Price events flow from `${var.pubsub_topic_id}` through `${var.push_subscription_id}` to `analytics-py`. After 5 failed deliveries they wait up to 7 days in `${var.dlq_subscription_id}`, which should always be at 0."
    },
    {
      y       = 10
      title   = "Section 2 — Cloud Run Requests & 5xx Server Errors"
      content = "Requests of ${join(", ", [for name in var.cloud_run_service_names : "`${name}`"])}. 4xx answers (bad tokens, unknown paths, rate limits) are expected on public services and never open the 5xx alert."
    },
    {
      y       = 16
      title   = "Section 3 — Cloud Run Latency, Scale-to-Zero & Resource Utilization"
      content = "Every service scales to zero (`min=0`): the instance count must return to 0 when idle. If it never does, check the minimum: idle instances are billed only when it is above 0. The first request after idle includes the container boot."
    },
    {
      y       = 26
      title   = "Section 4 — Cloud Scheduler Execution Log Entries"
      content = "Raw log entries, not runs. **Succeeded run = 2 INFO (start and finish), 0 ERROR. Failed run = 1 INFO (start) + 1 ERROR (finish).** Do not compute successes as INFO / 2. On any ERROR, first check what Cloud Run answered: on 2026-12-18 Cloud Scheduler logged a 502 while `n8n` completed the same request with a 200."
    },
  ]

  dashboard_charts = [
    {
      x     = 0
      y     = 2
      width = 6
      title = "DLQ Unacknowledged Messages (${var.dlq_subscription_id})"
      unit  = "messages"
      data_sets = [{
        plot     = "LINE"
        filter   = "${local.pubsub_backlog_metric} AND resource.labels.subscription_id = \"${var.dlq_subscription_id}\""
        period   = "60s"
        aligner  = "ALIGN_MAX"
        reducer  = "REDUCE_MAX"
        group_by = []
      }]
    },
    {
      x     = 6
      y     = 2
      width = 6
      title = "Successful Price Publishes (${var.pubsub_topic_id})"
      unit  = "publish requests per 5 min"
      data_sets = [{
        plot     = "STACKED_BAR"
        filter   = "metric.type = \"pubsub.googleapis.com/topic/send_request_count\" AND resource.type = \"pubsub_topic\" AND resource.labels.topic_id = \"${var.pubsub_topic_id}\" AND metric.labels.response_class = \"success\""
        period   = "300s"
        aligner  = "ALIGN_SUM"
        reducer  = "REDUCE_SUM"
        group_by = []
      }]
    },
    {
      x     = 0
      y     = 6
      width = 6
      title = "Push Delivery Attempts by Response (${var.push_subscription_id})"
      unit  = "deliveries per 5 min"
      data_sets = [{
        plot     = "STACKED_BAR"
        filter   = "metric.type = \"pubsub.googleapis.com/subscription/push_request_count\" AND resource.type = \"pubsub_subscription\" AND resource.labels.subscription_id = \"${var.push_subscription_id}\""
        period   = "300s"
        aligner  = "ALIGN_SUM"
        reducer  = "REDUCE_SUM"
        group_by = ["metric.label.response_class"]
      }]
    },
    {
      x     = 6
      y     = 6
      width = 6
      title = "Push Subscription Unacked Backlog"
      unit  = "messages"
      data_sets = [{
        plot     = "LINE"
        filter   = "${local.pubsub_backlog_metric} AND resource.labels.subscription_id = \"${var.push_subscription_id}\""
        period   = "60s"
        aligner  = "ALIGN_MAX"
        reducer  = "REDUCE_MAX"
        group_by = []
      }]
    },
    {
      x     = 0
      y     = 12
      width = 6
      title = "Cloud Run Requests by Service & Response Class"
      unit  = "requests per 5 min"
      data_sets = [{
        plot     = "STACKED_BAR"
        filter   = "metric.type = \"run.googleapis.com/request_count\" AND ${local.cloud_run_revision_scope}"
        period   = "300s"
        aligner  = "ALIGN_SUM"
        reducer  = "REDUCE_SUM"
        group_by = ["resource.label.service_name", "metric.label.response_code_class"]
      }]
    },
    {
      x     = 6
      y     = 12
      width = 6
      title = "Cloud Run 5xx Server Errors by Service"
      unit  = "5xx responses per 5 min"
      data_sets = [{
        plot     = "STACKED_BAR"
        filter   = "metric.type = \"run.googleapis.com/request_count\" AND ${local.cloud_run_revision_scope} AND metric.labels.response_code_class = \"5xx\""
        period   = "300s"
        aligner  = "ALIGN_SUM"
        reducer  = "REDUCE_SUM"
        group_by = ["resource.label.service_name"]
      }]
    },
    {
      x     = 0
      y     = 18
      width = 6
      title = "Cloud Run Request Latency (p50 & p95)"
      unit  = "milliseconds"
      data_sets = [for percentile in ["95", "50"] : {
        plot     = "LINE"
        filter   = "metric.type = \"run.googleapis.com/request_latencies\" AND ${local.cloud_run_revision_scope}"
        period   = "300s"
        aligner  = "ALIGN_DELTA"
        reducer  = "REDUCE_PERCENTILE_${percentile}"
        group_by = ["resource.label.service_name"]
        legend   = "p${percentile} $${resource.labels.service_name}"
      }]
    },
    {
      x     = 6
      y     = 18
      width = 6
      title = "Cloud Run Container Instances (Scale-to-Zero)"
      unit  = "instances"
      data_sets = [{
        plot     = "LINE"
        filter   = "metric.type = \"run.googleapis.com/container/instance_count\" AND ${local.cloud_run_revision_scope}"
        period   = "60s"
        aligner  = "ALIGN_MAX"
        reducer  = "REDUCE_SUM"
        group_by = ["resource.label.service_name", "metric.label.state"]
      }]
    },
    {
      x     = 0
      y     = 22
      width = 6
      title = "Cloud Run CPU Utilization (p95)"
      unit  = "share of the CPU limit"
      data_sets = [{
        plot     = "LINE"
        filter   = "metric.type = \"run.googleapis.com/container/cpu/utilizations\" AND ${local.cloud_run_revision_scope}"
        period   = "300s"
        aligner  = "ALIGN_DELTA"
        reducer  = "REDUCE_PERCENTILE_95"
        group_by = ["resource.label.service_name"]
      }]
    },
    {
      x     = 6
      y     = 22
      width = 6
      title = "Cloud Run Memory Utilization (p95)"
      unit  = "share of the memory limit"
      data_sets = [{
        plot     = "LINE"
        filter   = "metric.type = \"run.googleapis.com/container/memory/utilizations\" AND ${local.cloud_run_revision_scope}"
        period   = "300s"
        aligner  = "ALIGN_DELTA"
        reducer  = "REDUCE_PERCENTILE_95"
        group_by = ["resource.label.service_name"]
      }]
    },
    {
      x     = 0
      y     = 28
      width = 12
      title = "Cloud Scheduler Log Entries by Job & Severity"
      unit  = "log entries per 5 min"
      data_sets = [{
        plot     = "STACKED_BAR"
        filter   = "metric.type = \"logging.googleapis.com/log_entry_count\" AND resource.type = \"cloud_scheduler_job\" AND ${local.scheduler_jobs_filter}"
        period   = "300s"
        aligner  = "ALIGN_SUM"
        reducer  = "REDUCE_SUM"
        group_by = ["resource.label.job_id", "metric.label.severity"]
      }]
    },
  ]

  # Keyed by zero-padded row and column, so values() returns the tiles in reading order.
  dashboard_tiles = merge(
    {
      for section in local.dashboard_sections : format("%03d-%03d", section.y, 0) => {
        x      = 0
        y      = section.y
        width  = 12
        height = 2
        widget = {
          title = section.title
          text  = { content = section.content, format = "MARKDOWN" }
        }
      }
    },
    {
      for chart in local.dashboard_charts : format("%03d-%03d", chart.y, chart.x) => {
        x      = chart.x
        y      = chart.y
        width  = chart.width
        height = 4
        widget = {
          title = chart.title
          xyChart = {
            dataSets = [
              for data_set in chart.data_sets : merge(
                {
                  plotType = data_set.plot
                  timeSeriesQuery = {
                    timeSeriesFilter = {
                      filter = data_set.filter
                      aggregation = merge(
                        {
                          alignmentPeriod    = data_set.period
                          perSeriesAligner   = data_set.aligner
                          crossSeriesReducer = data_set.reducer
                        },
                        { for key, fields in { groupByFields = data_set.group_by } : key => fields if length(fields) > 0 },
                      )
                    }
                  }
                },
                { for key, template in { legendTemplate = try(data_set.legend, "") } : key => template if template != "" },
              )
            ]
            yAxis = { label = chart.unit, scale = "LINEAR" }
          }
        }
      }
    },
  )
}

resource "google_monitoring_dashboard" "operations" {
  project = var.project_id

  dashboard_json = jsonencode({
    displayName = var.dashboard_display_name
    mosaicLayout = {
      columns = 12
      tiles = [
        for tile in values(local.dashboard_tiles) : merge(
          { width = tile.width, height = tile.height, widget = tile.widget },
          { for key, position in { xPos = tile.x, yPos = tile.y } : key => position if position > 0 },
        )
      ]
    }
  })
}
