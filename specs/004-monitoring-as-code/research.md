# Research & Architectural Decisions: Monitoring as Code

**Feature**: `004-monitoring-as-code` | **Date**: 2026-12-28

## R-001: Dedicated `monitoring` Terraform Module & Dynamic Resource Wiring

- **Decision**: Add a dedicated `infra/terraform/modules/monitoring/` module invoked from `infra/terraform/environments/prod/main.tf`, enable `"monitoring.googleapis.com"` in `google_project_service.apis`, and add `output "n8n_dispatch_job_name"` to `infra/terraform/modules/scheduler/outputs.tf` so every monitored target name (`collector-go`, `analytics-py`, `n8n`, `raw-game-prices`, `raw-game-prices-analytics-push`, `raw-game-prices-dlq-pull`, `collector-go-collect`, `n8n-dispatch-alerts`) is passed dynamically from module outputs.
- **Rationale**:
  - Matches the single-responsibility structure of `iam-wif`, `storage-secrets`, `cloud-run`, `pubsub`, and `scheduler`.
  - Enables isolated offline testing via `infra/terraform/modules/monitoring/tests/*.tftest.hcl`, which `.github/workflows/ci.yml` automatically discovers and executes without GCP credentials (`mock_provider "google" {}`).
  - `modules/scheduler/outputs.tf` currently exports `job_name` (`collector-go-collect`) and `n8n_dispatch_attempt_deadline`, but omits `n8n_dispatch_job_name`. Adding that output satisfies `FR-010` cleanly with zero hardcoded resource names.
- **Alternatives Considered**:
  - Placing alert policies and dashboard directly in `environments/prod/monitoring.tf`: Harder to unit-test in isolation because `environments/prod` requires `n8n_db_host`/`n8n_db_user` and depends on all five other modules plus `data.google_project`.
  - Creating a separate Terraform state/workspace for monitoring: Breaks dynamic output wiring to `cloud_run`, `pubsub`, and `scheduler` and adds operational overhead.

## R-002: Verified GCP Metrics, Filters, Aggregations & `COMPARISON_GT` API Constraint

- **Decision**: Use exclusively non-chargeable GCP platform and system metrics across all four alert policies, using `COMPARISON_GT` (never `COMPARISON_GE`) on all metric-threshold conditions and explicit `OR` filter clauses for multi-resource matching:
  1. **Pub/Sub DLQ Backlog (`dlq_messages`)**:
     - Metric: `pubsub.googleapis.com/subscription/num_undelivered_messages` (`GAUGE`, `INT64`) on `resource.type = "pubsub_subscription"`, `resource.labels.subscription_id = var.dlq_subscription_id`.
     - Condition: `condition_threshold`, `comparison = "COMPARISON_GT"`, `threshold_value = 0` (`>= 1`), `duration = "0s"`, `alignment_period = "60s"`, `per_series_aligner = "ALIGN_MAX"`, `cross_series_reducer = "REDUCE_MAX"`, `group_by_fields = ["resource.label.subscription_id"]`.
  2. **Cloud Run `5xx` Server Errors (`cloud_run_5xx`)**:
     - Metric: `run.googleapis.com/request_count` (`DELTA`, `INT64`) on `resource.type = "cloud_run_revision"`, `metric.labels.response_code_class = "5xx"`, filtered to the 3 production `service_name`s via explicit `OR` clauses.
     - Condition: `condition_threshold`, `comparison = "COMPARISON_GT"`, `threshold_value = var.cloud_run_5xx_threshold - 1` (default `threshold = 1` -> `> 0`, i.e., `>= 1`), `duration = "0s"`, `alignment_period = "${var.cloud_run_5xx_alignment_period_seconds}s"` (default `300s`), `per_series_aligner = "ALIGN_SUM"`, `cross_series_reducer = "REDUCE_SUM"`, `group_by_fields = ["resource.label.service_name"]`.
  3. **Cloud Scheduler Failed Executions (`scheduler_failures`)**:
     - Metric: `logging.googleapis.com/log_entry_count` (`DELTA`, `INT64`) — GCP's free built-in system metric — on `resource.type = "cloud_scheduler_job"`, `metric.labels.severity = "ERROR"`, filtered to the 2 production `job_id`s via explicit `OR` clauses.
     - Condition: `condition_threshold`, `comparison = "COMPARISON_GT"`, `threshold_value = 0` (`>= 1`), `duration = "0s"`, `alignment_period = "300s"`, `per_series_aligner = "ALIGN_SUM"`, `cross_series_reducer = "REDUCE_SUM"`, `group_by_fields = ["resource.label.job_id"]`.
  4. **Pub/Sub Publishing Absence (`collection_publish_absence`)**:
     - Metric: `pubsub.googleapis.com/topic/send_request_count` (`DELTA`, `INT64`) on `resource.type = "pubsub_topic"`, `resource.labels.topic_id = var.pubsub_topic_id`, `metric.labels.response_class = "success"`.
     - Condition: `condition_absent`, `duration = "${var.publish_absence_duration_seconds}s"` (default `25200` = 7 h), `alignment_period = "300s"`, `per_series_aligner = "ALIGN_SUM"`, `cross_series_reducer = "REDUCE_SUM"`, `group_by_fields = ["resource.label.topic_id"]`, `trigger.count = 1`.
- **Rationale**:
  - **Cloud Monitoring `comparison` API constraint**: Verified in `hashicorp/terraform-provider-google` docs (`monitoring_alert_policy.html.markdown`) that Cloud Monitoring API only accepts `COMPARISON_GT` and `COMPARISON_LT` for `condition_threshold`; `COMPARISON_GE` is rejected at apply time. Because `ALIGN_SUM` / `ALIGN_MAX` over `INT64` counters/gauges yields exact integers, `value > (threshold - 1)` is mathematically identical to `value >= threshold`.
  - **Cloud Scheduler has no native `cloudscheduler.googleapis.com` metrics**: Production verification confirmed `logging.googleapis.com/log_entry_count` on `cloud_scheduler_job` captures all runs accurately (`2 INFO` for success, `1 INFO` + `1 ERROR` for failure, showing both production `n8n-dispatch-alerts` failures over the past 21 days) at zero custom-metric cost.
  - **Publishing absence metric & 7-hour window**: Production telemetry across 21 days showed a maximum normal gap between successful `send_request_count` (`response_class = "success"`) points on `raw-game-prices` of **5.98 hours**. Setting `duration = "25200s"` (7 h) + `alignment_period = "300s"` (5 min) provides > 1 hour of safety margin over normal 6-hourly cycles. Variable validation bounds `publish_absence_duration_seconds` to `23400..84600` (6.5 h minimum to stay safely above the `5.98 h` normal gap; 23.5 h maximum per GCP Cloud Monitoring's `condition_absent.duration` limit).
  - **Explicit `OR` filter clauses vs. regex**: Avoids regex escaping subtleties and is identically valid in both `google_monitoring_alert_policy` and `google_monitoring_dashboard`.
  - **Per-service / per-job grouping**: Grouping Cloud Run by `resource.label.service_name` collapses multiple revisions and `500`/`502`/`503` status codes into a single incident per service (`${resource.label.service_name}`), and grouping Scheduler by `resource.label.job_id` isolates `collector-go-collect` vs. `n8n-dispatch-alerts` (`${resource.label.job_id}`).
- **Alternatives Considered**:
  - User-defined log-based metric for Cloud Scheduler (`logging.googleapis.com/user/...`): Incurs billable metric ingestion fees and requires extra `google_logging_metric` resources; unnecessary when `logging.googleapis.com/log_entry_count` already provides `job_id` and `severity` for free.
  - `LogMatch` alert policy (`condition_matched_log`) for Cloud Scheduler: Works, but using `logging.googleapis.com/log_entry_count` keeps all 4 alert policies consistently metric-based and reuses the exact same metric powering the Scheduler dashboard widget.
  - `pubsub.googleapis.com/topic/send_message_operation_count` for absence alert: `send_request_count` filtered by `response_class = "success"` directly confirms successful publish RPCs and was explicitly verified in production over 21 days (max gap `5.98 h`).

## R-003: Per-Policy `auto_close` & `notification_rate_limit` Semantics

- **Decision**:
  - Omit `notification_rate_limit` on all 4 alert policies (none use a `LogMatch` condition, and GCP only implements `notification_rate_limit` for log-based `LogMatch` policies).
  - Configure `alert_strategy.auto_close` explicitly per policy according to signal continuity:
    - **`collection_publish_absence`**: `auto_close = "604800s"` (**7 days**, GCP maximum). While collection is stopped, zero data points arrive; a short `auto_close` would prematurely close the open incident while the collection pipeline is still broken.
    - **`dlq_messages`**: `auto_close = "604800s"` (**7 days**, matching `raw-game-prices-dlq-pull`'s `message_retention_duration = "604800s"`). When the operator drains the DLQ, `num_undelivered_messages` returns to `0` and Cloud Monitoring closes the incident immediately on recovery; `604800s` ensures an unacknowledged backlog never silently disappears before retention expiry.
    - **`cloud_run_5xx`**: `auto_close = "1800s"` (**30 minutes**, GCP minimum). While a Cloud Run instance remains alive after a `5xx`, `run.googleapis.com/request_count` (filtered to `response_code_class = "5xx"`) continues emitting zero-valued data points, so Cloud Monitoring closes the incident as soon as a full alignment window (`cloud_run_5xx_alignment_period_seconds`, default `300s` = 5 min) records `0` `5xx` responses—verified live on `2026-12-29 18:48 UTC` when a real `n8n` `503` opened in ~4.5 minutes and closed ~9 minutes after the error. Keeping `auto_close = "1800s"` remains appropriate as the **fallback** path when the service scales to zero and stops sending data before a clean alignment window closes the incident (causing Cloud Monitoring to close the incident `>= 45` minutes after the last error once ingestion/evaluation delays plus `auto_close` elapse).
    - **`scheduler_failures`**: `auto_close = "1800s"` (**30 minutes**, GCP minimum). `logging.googleapis.com/log_entry_count` filtered to `severity = "ERROR"` emits a single point on failure and no points afterward; a 30-minute `auto_close` closes the incident cleanly (`>= 45` minutes after the failure) while the email + Cloud Logging record remain for operator review.
- **Rationale**:
  - Prevents the two classic Cloud Monitoring pitfalls: (1) stale `5xx` (when a service scales to zero and stops emitting data) or sparse Scheduler `ERROR` incidents lingering for 7 days, and (2) premature closure of a genuine multi-day collection outage on an absence condition.
  - Strictly complies with GCP's `alert_strategy` validation rules (no invalid `notification_rate_limit` on metric policies).
- **Production Rollout Verification (`T024`, `2026-12-28` to `2026-12-30 18:50 UTC`)**:
  - 48-hour observation window passed all criteria: Terraform `plan` reported `No changes`, all 4 policies active with email channel, 15-tile dashboard live, 9/9 collections (~60 events each), 18/18 Scheduler runs with HTTP `200`, DLQ empty outside the `2026-12-28` smoke test, `0` billable custom/log-based metrics, and `0` false positives.
  - Only two incidents occurred (both closed): the `2026-12-28` DLQ smoke test and a real `2026-12-29 18:48 UTC` `n8n` `503` that opened in ~4.5 min and closed in ~9 min, revealing the zero-valued point behavior documented above (prompting a follow-up copy fix to the `5xx` email runbook, test, and bilingual docs without changing `auto_close = "1800s"`).
- **Alternatives Considered**:
  - Uniform `auto_close = "1800s"` on all policies: Dangerous for `collection_publish_absence`—it would close the incident 30 minutes after firing while zero prices are still being collected.
  - Uniform `auto_close = "604800s"` on all policies: Leaves transient `5xx` (whenever the service scales to zero and stops sending data) and Scheduler incidents visibly "open" for 7 days after a single error, masking subsequent recurrences during that week.

## R-004: Notification Channel Privacy, State Boundary & Least-Privilege IAM

- **Decision**:
  - Provision `google_monitoring_notification_channel.email` with `count = var.alert_email != null ? 1 : 0`, `type = "email"`, `labels = { email_address = var.alert_email }`, `force_delete = false`.
  - Combine into `local.notification_channels = concat(google_monitoring_notification_channel.email[*].name, var.additional_notification_channels)` and pass to all 4 alert policies.
  - Supply `alert_email` exclusively in a gitignored `infra/terraform/environments/prod/monitoring.auto.tfvars` file (matching `*.tfvars` in root `.gitignore`, just like `budget.auto.tfvars` and `n8n.auto.tfvars`).
  - Grant **zero** new IAM roles to `sa-github-deploy` or any runtime SA (`sa-collector`, `sa-analytics`, `sa-n8n`, `sa-scheduler`, `sa-pubsub-push`); operator applies Terraform via ADC.
- **Rationale**:
  - Keeping `alert_email` default `null` allows `terraform validate`, `terraform test`, and CI plans to succeed with zero PII committed to the public repository or printed in CI logs.
  - The operator email is stored in the private GCS Terraform state bucket (`backend.tf`), never in git. No static credentials, API tokens, or Discord/Telegram webhook URLs ever enter git or Terraform state.
  - Email delivery is completely decoupled from `n8n`, Discord, and Telegram—so alerts still reach the operator even when `n8n` itself is the failing component.
  - `force_delete = false` protects against accidentally deleting a channel while alert policies still reference it; removing `alert_email` requires intentionally detaching/destroying through Terraform's dependency order.
- **Alternatives Considered**:
  - Cloud Monitoring Webhook channel pointing to Discord/Telegram: Would persist secret webhook URLs or bot tokens in Terraform state (violating Constitution Principle IV) and create circular failure risk if routed via `n8n`.
  - Granting `roles/monitoring.editor` to `sa-github-deploy`: Unnecessary because `deploy.yml` only rolls out `collector-go`/`analytics-py` images and runs Alembic migrations; Terraform is operator-applied via ADC (consistent with `budget.tf` and `n8n`).

## R-005: Unified Operations Dashboard (`mosaicLayout` & No `INFO / 2` Scheduler Math)

- **Decision**: Declare a single `google_monitoring_dashboard.operations` using a 12-column `mosaicLayout` serialized via Terraform's `jsonencode(...)` (no raw hand-quoted string interpolation) organized into 4 clean horizontal sections:
  1. **Pub/Sub Ingestion & DLQ**:
     - DLQ Unacknowledged Messages (`raw-game-prices-dlq-pull`, `pubsub.googleapis.com/subscription/num_undelivered_messages`, `ALIGN_MAX` / `REDUCE_MAX`)
     - Primary Topic Successful Publishes (`raw-game-prices`, `pubsub.googleapis.com/topic/send_request_count` with `response_class = "success"`, `ALIGN_SUM` / `REDUCE_SUM`)
     - Push Subscription Delivery Attempts by Response (`raw-game-prices-analytics-push`, `pubsub.googleapis.com/subscription/push_request_count`, `ALIGN_SUM` / `REDUCE_SUM`, grouped by `metric.label.response_class`) + Push Unacked Backlog (`pubsub.googleapis.com/subscription/num_undelivered_messages`)
  2. **Cloud Run Requests & 5xx Errors (`collector-go`, `analytics-py`, `n8n`)**:
     - Request Count by Service & Response Class (`run.googleapis.com/request_count`, `ALIGN_SUM` / `REDUCE_SUM`, grouped by `resource.label.service_name`, `metric.label.response_code_class`)
     - Dedicated `5xx` Server Errors by Service (`run.googleapis.com/request_count` with `response_code_class = "5xx"`, `ALIGN_SUM` / `REDUCE_SUM`, grouped by `resource.label.service_name`)
  3. **Cloud Run Latency, Scale-to-Zero & Resource Utilization**:
     - Request Latency p95 by Service (`run.googleapis.com/request_latencies`, `DISTRIBUTION`, `ALIGN_DELTA` + `REDUCE_PERCENTILE_95`, grouped by `resource.label.service_name`, plus p50 dataset `REDUCE_PERCENTILE_50`)
     - Container Instance Count by Service & State (`run.googleapis.com/container/instance_count`, `GAUGE`, `ALIGN_MAX` + `REDUCE_SUM`, grouped by `resource.label.service_name`, `metric.label.state` — visually verifying `min_instance_count = 0`)
     - CPU Utilization p95 by Service (`run.googleapis.com/container/cpu/utilizations`, `DISTRIBUTION`, `ALIGN_DELTA` + `REDUCE_PERCENTILE_95`, grouped by `resource.label.service_name`)
     - Memory Utilization p95 by Service (`run.googleapis.com/container/memory/utilizations`, `DISTRIBUTION`, `ALIGN_DELTA` + `REDUCE_PERCENTILE_95`, grouped by `resource.label.service_name`)
  4. **Cloud Scheduler Execution Log Entries (`collector-go-collect`, `n8n-dispatch-alerts`)**:
     - Raw Log Entry Count by `job_id` & `severity` (`logging.googleapis.com/log_entry_count`, `resource.type = "cloud_scheduler_job"`, `ALIGN_SUM` + `REDUCE_SUM`, grouped by `resource.label.job_id`, `metric.label.severity`, `plotType = "STACKED_BAR"`)
     - Companion Markdown note tile (`text` widget) explicitly documenting: **Succeeded run = `2 INFO` (start + finish), `0 ERROR`; Failed run = `1 INFO` (start) + `1 ERROR` (finish) — never compute successes as `INFO / 2`**, plus reminder to cross-check Cloud Run status before acting on Scheduler `502`/timeout errors (`2026-12-18` precedent).
- **Rationale**:
  - `jsonencode(...)` guarantees syntactically valid JSON at plan time, eliminates fragile HCL string escaping, automatically embeds dynamic module variable values, and lets `terraform test` run `jsondecode(google_monitoring_dashboard.operations.dashboard_json)` to assert every tile, filter, aligner, and layout coordinate!
  - **Zero-coordinate omission (`xPos`/`yPos`)**: Because protobuf JSON returned by the Cloud Monitoring API omits zero-valued integer fields and the provider's `monitoringDashboardDiffSuppress` does not suppress keys present in config that are absent in the API response, `dashboard_json` MUST omit `xPos` when `0` and omit `yPos` when `0` (emitting them only when `> 0`) so a post-apply `terraform plan` reports zero diff. Tests MUST treat omitted `xPos`/`yPos` as `0` (`try(tile.xPos, 0)` / `try(tile.yPos, 0)`).
  - Showing raw `INFO` and `ERROR` counts per `job_id` avoids distorted success math because a failed job emits `1 INFO` (start) before emitting `1 ERROR` (finish).
  - `ALIGN_DELTA` + `REDUCE_PERCENTILE_95` is the mathematically exact aggregation for Cloud Run `DELTA` `DISTRIBUTION` metrics across revisions of the same `service_name`.
- **Alternatives Considered**:
  - `gridLayout`: Offers less control over combining full-width section headers/notes with 2-column chart pairs.
  - Dividing `INFO` by `2` via MQL/PromQL: Produces fractional/wrong success counts whenever a failure occurs (since each failure emits `1 INFO` + `1 ERROR`).

## R-006: FinOps Cost Model & Post-2027-09-01 GCP Alerting Pricing

- **Decision**: Enforce strictly non-chargeable GCP platform/system metrics and free email notifications across all 4 alert policies and the dashboard, and document the post-2027-09-01 GCP alerting pricing tier transparently in `docs/architecture*.md` and `docs/deployment*.md`:
  - **Until GCP alerting billing activates (no earlier than `2027-09-01`)**: **US$ 0.00/month** marginal monitoring cost (Cloud Monitoring platform metrics, `logging.googleapis.com/log_entry_count`, custom dashboards, alert policies, and email notifications are all free).
  - **Once GCP alerting billing activates (`>= 2027-09-01`)**:
    - Per referenced metric: `4 alert policies × 1 referenced metric × US$ 0.35/month = US$ 1.40/month`.
    - Evaluated data points: Cloud Monitoring evaluates each alerting policy every 30 seconds (`~86,400` evaluations/month per time series) and bills per returned data point. Across at most `7` series (1 DLQ subscription, 3 Cloud Run services, 2 Cloud Scheduler jobs, 1 Pub/Sub topic), the upper bound is `7 × 86,400 ≈ 0.6 million points/month` (`~0.6 million × US$ 0.50 = ~US$ 0.30/month`; sparse series return fewer points in practice).
    - **Projected marginal monitoring cost after 2027-09-01**: **at most ~US$ 1.70/month** (conservative estimate **US$ 1–2/month**).
  - **Combined SpawnOps production total**: Current production spend is `R$ 10.64` gross / `R$ 0.00` net (~US$ 0–2/month) -> total projected spend stays **US$ 0.00–2.00/month** today and **US$ 1.50–3.70/month** (up to ~US$ 3.20/month at steady-state net) after `2027-09-01`, strictly below the **US$ 10.00/month** Constitution Principle III ceiling.
- **Rationale**: Accurately models both current zero-cost operation and GCP's published future alerting pricing without relying on optimistic "free forever" assumptions.
- **Alternatives Considered**:
  - Self-hosted Prometheus/Grafana on Cloud Run/GCE: Always-on compute violates `min_instance_count = 0` and blows the `< US$ 10/month` budget.
  - Consolidating unrelated signals into fewer policies solely to save US$ 0.35/month: Would muddy `auto_close` semantics (absence needs 7 days while `5xx`/Scheduler need 30 minutes) and degrade alert clarity for negligible savings.

## R-007: Offline Terraform Test Strategy (`terraform test` with `mock_provider`)

- **Decision**: Create three focused `.tftest.hcl` suites under `infra/terraform/modules/monitoring/tests/` using `mock_provider "google" {}`, defaulting to `command = plan` and using mocked `command = apply` exclusively for runs that assert computed resource attributes/outputs (`google_monitoring_notification_channel.email[0].name`, `alert_policy_names`, and `dashboard_id`/`dashboard_url`, which remain unknown during `plan`):
  - `alert_policies.tftest.hcl`: Verifies all 4 policies exist, use `COMPARISON_GT` (never `COMPARISON_GE`), reference exact verified metrics (`num_undelivered_messages`, `request_count` + `5xx`, `logging.googleapis.com/log_entry_count` + `cloud_scheduler_job` + `ERROR`, `send_request_count` + `response_class = "success"`), set exact per-policy `auto_close` (`604800s` on DLQ & absence; `1800s` on `5xx` & Scheduler), omit `notification_rate_limit`, embed runbook content (including Cloud Run cross-check & `trace_id`/`event_id`), and reject invalid thresholds/durations via `expect_failures`.
  - `notifications.tftest.hcl`: Verifies `alert_email = null` creates `0` email channels and succeeds cleanly; `alert_email = "alerts@example.com"` creates `1` email channel with `force_delete = false` and binds it to all 4 policies; `additional_notification_channels` appends cleanly; invalid emails and invalid channel resource names fail variable validation (`expect_failures`).
  - `dashboard.tftest.hcl`: Runs `jsondecode(google_monitoring_dashboard.operations.dashboard_json)` to assert `mosaicLayout`, valid non-overlapping tile bounds (`try(tile.xPos, 0) + tile.width <= 12`, treating omitted `xPos`/`yPos` as `0` and asserting zero-valued `xPos`/`yPos` keys are omitted to prevent plan drift), dynamic inclusion of all 3 Cloud Run services, 2 Scheduler jobs, Pub/Sub topic & DLQ/push subscriptions, `logging.googleapis.com/log_entry_count` for Scheduler without any `/ 2` division formula, and zero billable `custom.googleapis.com/` or `logging.googleapis.com/user/` metrics.
- **Rationale**: Mirrors `infra/terraform/modules/cloud-run/tests/*.tftest.hcl`, runs completely offline in milliseconds, is auto-discovered by `.github/workflows/ci.yml`, and enforces TDD (Constitution Principle V) on every contract invariant.
- **Alternatives Considered**:
  - Live GCP integration tests in CI: Requires granting `sa-github-deploy` monitoring write permissions, violating `FR-009` and Constitution Principle IV.
