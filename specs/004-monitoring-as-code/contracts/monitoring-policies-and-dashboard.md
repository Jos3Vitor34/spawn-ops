# Contract: Cloud Monitoring Alert Policies & Operations Dashboard

**Feature**: `004-monitoring-as-code` | **Date**: 2026-12-28

This contract defines the exact metric filters, aggregations, thresholds, absence windows, `auto_close` durations, embedded runbook requirements, and dashboard layout that `infra/terraform/modules/monitoring/` MUST implement and verify in `tests/*.tftest.hcl`.

---

## 1. Notification Channel Contract

- **Resource**: `google_monitoring_notification_channel.email` (`count = var.alert_email != null ? 1 : 0`)
- **Fields**:
  - `project = var.project_id`
  - `display_name = "SpawnOps Operator Email"`
  - `type = "email"`
  - `labels = { email_address = var.alert_email }`
  - `user_labels = local.common_user_labels` (`{ app = "spawnops", component = "monitoring", managed-by = "terraform" }`)
  - `force_delete = false`
- **Combined Channel List**: `local.notification_channels = concat(google_monitoring_notification_channel.email[*].name, var.additional_notification_channels)`
- **Privacy Invariant**: `alert_email` defaults to `null`, is supplied only via gitignored `monitoring.auto.tfvars`, resides in the private GCS Terraform state bucket, and MUST NEVER appear in committed files, defaults, docs, or CI logs.

---

## 2. Alert Policies Contract (`google_monitoring_alert_policy`)

All four policies share:
- `project = var.project_id`
- `combiner = "OR"`
- `enabled = true`
- `notification_channels = local.notification_channels`
- `documentation.mime_type = "text/markdown"`
- `user_labels = { app = "spawnops", component = "monitoring", managed-by = "terraform" }` (Note: `google_monitoring_alert_policy` uses `user_labels`, not provider `default_labels`—setting `user_labels` explicitly keeps resource attribution consistent.)
- **NO `notification_rate_limit`** block on any of the four policies (GCP supports `notification_rate_limit` only on `LogMatch` policies).
- **`COMPARISON_GT` only** on all `condition_threshold` blocks (Cloud Monitoring API rejects `COMPARISON_GE`).
- **HCL `$$` Escaping for GCP Notification Variables**: Any Cloud Monitoring notification template variable in `documentation.subject` or `documentation.content` MUST be written with a doubled dollar sign in Terraform HCL—e.g., `$${resource.label.service_name}`, `$${resource.label.subscription_id}`, `$${resource.label.job_id}`, `$${resource.label.topic_id}`—so Terraform emits literal `${...}` to the Cloud Monitoring API instead of failing while attempting HCL interpolation.

### Policy A — Pub/Sub DLQ Backlog (`dlq_messages`)

| Field | Exact Contract Value |
| --- | --- |
| `display_name` | `"SpawnOps — Pub/Sub DLQ Messages Present"` |
| Condition Type | `condition_threshold` |
| `filter` | `metric.type = "pubsub.googleapis.com/subscription/num_undelivered_messages" AND resource.type = "pubsub_subscription" AND resource.labels.subscription_id = "${var.dlq_subscription_id}"` |
| `comparison` | `"COMPARISON_GT"` |
| `threshold_value` | `0` (fires when unacknowledged DLQ messages `>= 1`) |
| `duration` | `"0s"` |
| `aggregations` | `alignment_period = "60s"`, `per_series_aligner = "ALIGN_MAX"`, `cross_series_reducer = "REDUCE_MAX"`, `group_by_fields = ["resource.label.subscription_id"]` |
| `trigger` | `count = 1` |
| `alert_strategy.auto_close` | `"604800s"` (7 days — matches `raw-game-prices-dlq-pull` retention; closes immediately once drained to `0`) |
| `documentation.subject` | `"[SpawnOps] DLQ backlog detected on ${resource.label.subscription_id}"` |
| `documentation.content` | Must cover: (1) meaning (price event failed 5 push delivery attempts to `analytics-py`), (2) inspect command (`gcloud pubsub subscriptions pull ${var.dlq_subscription_id} --limit=5 --format=json` without `--auto-ack`), (3) Cloud Logging correlation by `event_id` and `trace_id` on `analytics-py`, (4) replay/ack guidance after root cause fix. |

### Policy B — Cloud Run `5xx` Server Errors (`cloud_run_5xx`)

| Field | Exact Contract Value |
| --- | --- |
| `display_name` | `"SpawnOps — Cloud Run 5xx Server Errors"` |
| Condition Type | `condition_threshold` |
| `filter` | `metric.type = "run.googleapis.com/request_count" AND resource.type = "cloud_run_revision" AND (${join(" OR ", [for s in var.cloud_run_service_names : "resource.labels.service_name = \"${s}\""])}) AND metric.labels.response_code_class = "5xx"` |
| `comparison` | `"COMPARISON_GT"` |
| `threshold_value` | `var.cloud_run_5xx_threshold - 1` (default `0`, i.e., `>= 1` error) |
| `duration` | `"0s"` |
| `aggregations` | `alignment_period = "${var.cloud_run_5xx_alignment_period_seconds}s"` (default `"300s"`), `per_series_aligner = "ALIGN_SUM"`, `cross_series_reducer = "REDUCE_SUM"`, `group_by_fields = ["resource.label.service_name"]` |
| `trigger` | `count = 1` |
| `alert_strategy.auto_close` | `"1800s"` (30 minutes — fallback auto-close if the service scales to zero and stops sending data before a clean alignment window closes the incident) |
| `documentation.subject` | `"[SpawnOps] Cloud Run 5xx on ${resource.label.service_name}"` |
| `documentation.content` | Must cover: (1) check failing service `${resource.label.service_name}` in Cloud Logging filtered by `severity>=ERROR` and correlate by `trace_id`/`event_id`, (2) verify Neon PostgreSQL availability and recent revisions, (3) note that isolated transient `503`s on idle `n8n` instances may self-recover on the next cycle while persistent `5xx`s require rollback or fix, (4) state both closing paths accurately: the incident closes once an alignment window (`cloud_run_5xx_alignment_period_seconds`) passes with zero `5xx` responses while the instance continues emitting data, and falls back to auto-close (`45 minutes or more` after the last error) only if the service stops sending data. |

### Policy C — Cloud Scheduler Failed Executions (`scheduler_failures`)

| Field | Exact Contract Value |
| --- | --- |
| `display_name` | `"SpawnOps — Cloud Scheduler Failed Execution"` |
| Condition Type | `condition_threshold` |
| `filter` | `metric.type = "logging.googleapis.com/log_entry_count" AND resource.type = "cloud_scheduler_job" AND (${join(" OR ", [for j in var.scheduler_job_names : "resource.labels.job_id = \"${j}\""])}) AND metric.labels.severity = "ERROR"` |
| `comparison` | `"COMPARISON_GT"` |
| `threshold_value` | `0` (fires when `ERROR` log entry count `>= 1`) |
| `duration` | `"0s"` |
| `aggregations` | `alignment_period = "300s"`, `per_series_aligner = "ALIGN_SUM"`, `cross_series_reducer = "REDUCE_SUM"`, `group_by_fields = ["resource.label.job_id"]` |
| `trigger` | `count = 1` |
| `alert_strategy.auto_close` | `"1800s"` (30 minutes — short auto-close for sparse `ERROR` log entries) |
| `documentation.subject` | `"[SpawnOps] Cloud Scheduler failure on ${resource.label.job_id}"` |
| `documentation.content` | Must cover: (1) **MANDATORY FIRST STEP**: inspect target Cloud Run service logs (`collector-go` or `n8n`) to verify the actual HTTP completion status **before** re-running the job or taking corrective action—citing the `2026-12-18` precedent where Cloud Scheduler logged HTTP `502` on `n8n-dispatch-alerts` while `n8n` completed the same request with HTTP `200` after `114 s`, (2) check Scheduler `httpStatus`/`debugInfo` and correlate via `trace_id`, (3) note that both jobs run with `retry_count = 0` so a confirmed failure waits 6 hours unless manually re-triggered. |

### Policy D — Silent Collection / Pub/Sub Publishing Absence (`collection_publish_absence`)

| Field | Exact Contract Value |
| --- | --- |
| `display_name` | `"SpawnOps — No Price Events Published (${var.pubsub_topic_id})"` |
| Condition Type | `condition_absent` |
| `filter` | `metric.type = "pubsub.googleapis.com/topic/send_request_count" AND resource.type = "pubsub_topic" AND resource.labels.topic_id = "${var.pubsub_topic_id}" AND metric.labels.response_class = "success"` |
| `duration` | `"${var.publish_absence_duration_seconds}s"` (default `"25200s"` = 7 hours; 21-day production max normal gap = `5.98 h`) |
| `aggregations` | `alignment_period = "300s"`, `per_series_aligner = "ALIGN_SUM"`, `cross_series_reducer = "REDUCE_SUM"`, `group_by_fields = ["resource.label.topic_id"]` |
| `trigger` | `count = 1` |
| `alert_strategy.auto_close` | `"604800s"` (7 days — **MUST be days, not minutes**, so sustained collection stoppages with zero incoming data never close prematurely while the problem is still active) |
| `documentation.subject` | `"[SpawnOps] Collection silence: no publishes on ${resource.label.topic_id} for ~7h"` |
| `documentation.content` | Must cover: (1) meaning (zero successful Pub/Sub publishes for ~7 h—catches both all-storefront scraping failures where `collector-go` still returns HTTP `200` and missed/paused `collector-go-collect` runs), (2) check `collector-go` logs for storefront errors or `0` listings published (`trace_id`), (3) inspect GCS `active-listings.json` manifest and Cloud Scheduler `collector-go-collect` state, (4) note that pausing `collector-go-collect` for > 7 h will trigger this alert unless snoozed. |

---

## 3. Unified Operations Dashboard Contract (`google_monitoring_dashboard.operations`)

- **Layout**: `mosaicLayout` with `columns = 12`, serialized via Terraform `jsonencode(...)`.
- **Anti-Drift Zero-Coordinate Rule (`xPos` / `yPos`)**: Omit `xPos` whenever its value is `0`, and omit `yPos` whenever its value is `0` (emit each key only when `> 0`). The Cloud Monitoring API omits protobuf default `0` fields in responses, and the provider's `monitoringDashboardDiffSuppress` does not suppress keys present in Terraform config that are missing from the API response—leaving explicit `0`s causes perpetual false diffs on `terraform plan`. Offline tests MUST normalize missing `xPos`/`yPos` to `0` (`try(tile.xPos, 0)`, `try(tile.yPos, 0)`) and verify that zero-valued `xPos`/`yPos` keys are omitted.
- **Forbidden Metrics**: Zero `custom.googleapis.com/*` and zero `logging.googleapis.com/user/*` metrics anywhere in `dashboard_json`.
- **Forbidden Formula**: NEVER compute Cloud Scheduler successes as `INFO / 2` (a failed execution emits `1 INFO` start + `1 ERROR` finish; a succeeded execution emits `2 INFO` start/finish + `0 ERROR`).

### Tile Layout (12-Column Grid)

*(Note: `0` values in `yPos` / `xPos` below indicate the logical grid coordinate; omit the key in `dashboard_json` whenever the coordinate is `0`.)*

| Row (`yPos`) | `xPos` | `width` | `height` | Widget Title & Type | Exact Metric / Query Contract |
| --- | --- | --- | --- | --- | --- |
| `0` | `0` | `12` | `2` | **Section 1 — Pub/Sub Ingestion & DLQ** (`text` / Markdown) | Concise header summarizing ingestion pipeline (`raw-game-prices` -> `raw-game-prices-analytics-push` -> `raw-game-prices-dlq-pull`). |
| `2` | `0` | `6` | `4` | **DLQ Unacknowledged Messages (`raw-game-prices-dlq-pull`)** (`xyChart`, `LINE`) | `pubsub.googleapis.com/subscription/num_undelivered_messages`, `resource.type = "pubsub_subscription"`, `subscription_id = dlq_subscription_id`, `ALIGN_MAX` (`60s`), `REDUCE_MAX`. |
| `2` | `6` | `6` | `4` | **Successful Price Publishes (`raw-game-prices`)** (`xyChart`, `STACKED_BAR`) | `pubsub.googleapis.com/topic/send_request_count`, `resource.type = "pubsub_topic"`, `topic_id = pubsub_topic_id`, `response_class = "success"`, `ALIGN_SUM` (`300s`), `REDUCE_SUM`. |
| `6` | `0` | `6` | `4` | **Push Delivery Attempts by Response (`raw-game-prices-analytics-push`)** (`xyChart`, `STACKED_BAR`) | `pubsub.googleapis.com/subscription/push_request_count`, `resource.type = "pubsub_subscription"`, `subscription_id = push_subscription_id`, `ALIGN_SUM` (`300s`), `REDUCE_SUM`, `groupByFields = ["metric.label.response_class"]`. |
| `6` | `6` | `6` | `4` | **Push Subscription Unacked Backlog** (`xyChart`, `LINE`) | `pubsub.googleapis.com/subscription/num_undelivered_messages`, `resource.type = "pubsub_subscription"`, `subscription_id = push_subscription_id`, `ALIGN_MAX` (`60s`), `REDUCE_MAX`. |
| `10` | `0` | `12` | `2` | **Section 2 — Cloud Run Requests & 5xx Server Errors** (`text` / Markdown) | Header noting `collector-go`, `analytics-py`, and `n8n` (4xx client/auth/rate-limit rejections excluded from 5xx alert). |
| `12` | `0` | `6` | `4` | **Cloud Run Requests by Service & Response Class** (`xyChart`, `STACKED_BAR`) | `run.googleapis.com/request_count`, `resource.type = "cloud_run_revision"`, 3 services (`OR` filter), `ALIGN_SUM` (`300s`), `REDUCE_SUM`, `groupByFields = ["resource.label.service_name", "metric.label.response_code_class"]`. |
| `12` | `6` | `6` | `4` | **Cloud Run 5xx Server Errors by Service** (`xyChart`, `STACKED_BAR`) | `run.googleapis.com/request_count`, `resource.type = "cloud_run_revision"`, 3 services (`OR` filter), `response_code_class = "5xx"`, `ALIGN_SUM` (`300s`), `REDUCE_SUM`, `groupByFields = ["resource.label.service_name"]`. |
| `16` | `0` | `12` | `2` | **Section 3 — Cloud Run Latency, Scale-to-Zero & Resource Utilization** (`text` / Markdown) | Header highlighting scale-to-zero (`min=0`) FinOps verification and resource headroom. |
| `18` | `0` | `6` | `4` | **Cloud Run Request Latency (p50 & p95)** (`xyChart`, `LINE`) | Two datasets on `run.googleapis.com/request_latencies` (`DISTRIBUTION`), 3 services (`OR` filter): `ALIGN_DELTA` (`300s`) + `REDUCE_PERCENTILE_95` and `REDUCE_PERCENTILE_50`, `groupByFields = ["resource.label.service_name"]`. |
| `18` | `6` | `6` | `4` | **Cloud Run Container Instances (Scale-to-Zero)** (`xyChart`, `LINE`) | `run.googleapis.com/container/instance_count`, `resource.type = "cloud_run_revision"`, 3 services (`OR` filter), `ALIGN_MAX` (`60s`), `REDUCE_SUM`, `groupByFields = ["resource.label.service_name", "metric.label.state"]`. |
| `22` | `0` | `6` | `4` | **Cloud Run CPU Utilization (p95)** (`xyChart`, `LINE`) | `run.googleapis.com/container/cpu/utilizations` (`DISTRIBUTION`), 3 services (`OR` filter), `ALIGN_DELTA` (`300s`), `REDUCE_PERCENTILE_95`, `groupByFields = ["resource.label.service_name"]`. |
| `22` | `6` | `6` | `4` | **Cloud Run Memory Utilization (p95)** (`xyChart`, `LINE`) | `run.googleapis.com/container/memory/utilizations` (`DISTRIBUTION`), 3 services (`OR` filter), `ALIGN_DELTA` (`300s`), `REDUCE_PERCENTILE_95`, `groupByFields = ["resource.label.service_name"]`. |
| `26` | `0` | `12` | `2` | **Section 4 — Cloud Scheduler Execution Log Entries** (`text` / Markdown) | Explicit operator guide: uses free system metric `logging.googleapis.com/log_entry_count` (`cloud_scheduler_job`). **Succeeded run = `2 INFO` (start + finish), `0 ERROR`; Failed run = `1 INFO` (start) + `1 ERROR` (finish)** — do NOT compute successes as `INFO / 2`. On any `ERROR`, verify actual HTTP status in Cloud Run before acting (`2026-12-18` `502`/`200` precedent). |
| `28` | `0` | `12` | `4` | **Cloud Scheduler Log Entries by Job & Severity** (`xyChart`, `STACKED_BAR`) | `logging.googleapis.com/log_entry_count`, `resource.type = "cloud_scheduler_job"`, 2 jobs (`OR` filter on `resource.labels.job_id`), `ALIGN_SUM` (`300s`), `REDUCE_SUM`, `groupByFields = ["resource.label.job_id", "metric.label.severity"]`. |

Every tile's horizontal span (`try(tile.xPos, 0) + tile.width <= 12`) and vertical coordinates (`try(tile.yPos, 0)`, `height`) are non-overlapping and verifiable programmatically in `dashboard.tftest.hcl`.
