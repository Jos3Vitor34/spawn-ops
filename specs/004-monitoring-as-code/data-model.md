# Data Model & Module Interface: Monitoring as Code

**Feature**: `004-monitoring-as-code` | **Date**: 2026-12-28

This feature introduces no PostgreSQL tables, Pub/Sub schemas, or REST API models. Its domain model consists of the declarative Terraform configuration entities, input validation contracts, resource relationships, and outputs for `infra/terraform/modules/monitoring/` and its wiring in `infra/terraform/environments/prod/`.

## 1. Module Inputs (`infra/terraform/modules/monitoring/variables.tf`)

| Variable | Type | Default | Validation / Constraints | Purpose |
| --- | --- | --- | --- | --- |
| `project_id` | `string` | *(required)* | Valid GCP project ID regex `^[a-z][a-z0-9-]{4,28}[a-z0-9]$` | Target GCP project for alerts, channel, and dashboard |
| `dlq_subscription_id` | `string` | *(required)* | Non-empty string (wired from `module.pubsub.dlq_subscription`) | DLQ pull subscription (`raw-game-prices-dlq-pull`) |
| `pubsub_topic_id` | `string` | *(required)* | Non-empty string (wired from `module.pubsub.topic_id`) | Primary price event topic (`raw-game-prices`) |
| `push_subscription_id` | `string` | *(required)* | Non-empty string (wired from `module.pubsub.push_subscription`) | Push subscription (`raw-game-prices-analytics-push`) for dashboard visibility |
| `cloud_run_service_names` | `list(string)` | *(required)* | `length >= 1`; each element matches `^[a-z0-9-]+$` (wired from `module.cloud_run.*_service_name`) | Production Cloud Run services (`collector-go`, `analytics-py`, `n8n`) |
| `scheduler_job_names` | `list(string)` | *(required)* | `length >= 1`; each element matches `^[a-zA-Z0-9_-]+$` (wired from `module.scheduler.job_name` and `module.scheduler.n8n_dispatch_job_name`) | Production Cloud Scheduler jobs (`collector-go-collect`, `n8n-dispatch-alerts`) |
| `alert_email` | `string` | `null` | `null` or valid email format `^[^@\s]+@[^@\s]+\.[^@\s]+$` | Optional operator email for free Cloud Monitoring email channel (supplied only via gitignored `monitoring.auto.tfvars`) |
| `additional_notification_channels` | `list(string)` | `[]` | Each element matches `^projects/[^/]+/notificationChannels/[0-9]+$` | Optional pre-existing Cloud Monitoring notification channel resource names |
| `cloud_run_5xx_threshold` | `number` | `1` | Whole integer `>= 1` and `<= 1000` | Minimum `5xx` count in the alignment window to trigger alert (mapped to `COMPARISON_GT` `threshold - 1`) |
| `cloud_run_5xx_alignment_period_seconds` | `number` | `300` | Whole integer multiple of `60`, between `60` and `3600` | Evaluation alignment window for Cloud Run `5xx` alert (`300s` = 5 min) |
| `publish_absence_duration_seconds` | `number` | `25200` | Whole integer multiple of `60`, between `23400` (6.5 h) and `84600` (23.5 h, GCP's documented `condition_absent.duration` maximum; 6.5 h minimum avoids false positives against the 5.98 h observed normal gap) | Absence window for `raw-game-prices` successful publish events (`25200s` = 7 h; production max normal gap = `5.98 h`) |
| `dashboard_display_name` | `string` | `"SpawnOps Production Operations"` | Non-empty string | Display name of the unified Cloud Monitoring dashboard |

## 2. Root Environment Inputs (`infra/terraform/environments/prod/variables.tf`)

Exposed selectively so production operators can tune alerts and set their personal email in a gitignored `monitoring.auto.tfvars` file:

| Variable | Type | Default | Notes |
| --- | --- | --- | --- |
| `monitoring_alert_email` | `string` | `null` | Passed to `module.monitoring.alert_email`; never committed to git |
| `monitoring_additional_notification_channels` | `list(string)` | `[]` | Passed to `module.monitoring.additional_notification_channels` |
| `monitoring_cloud_run_5xx_threshold` | `number` | `1` | Passed to `module.monitoring.cloud_run_5xx_threshold` |
| `monitoring_cloud_run_5xx_alignment_period_seconds` | `number` | `300` | Passed to `module.monitoring.cloud_run_5xx_alignment_period_seconds` |
| `monitoring_publish_absence_duration_seconds` | `number` | `25200` | Passed to `module.monitoring.publish_absence_duration_seconds` |

## 3. Managed Resources & Relationships

```text
environments/prod/main.tf
├── google_project_service.apis["monitoring.googleapis.com"]
├── module.scheduler (adds output: n8n_dispatch_job_name)
└── module.monitoring (depends_on: [google_project_service.apis])
    ├── google_monitoring_notification_channel.email [count = alert_email != null ? 1 : 0]
    │     └── bound via local.notification_channels (+ additional_notification_channels) to:
    ├── google_monitoring_alert_policy.dlq_messages                  (auto_close = 604800s)
    ├── google_monitoring_alert_policy.cloud_run_5xx                 (auto_close = 1800s)
    ├── google_monitoring_alert_policy.scheduler_failures            (auto_close = 1800s)
    ├── google_monitoring_alert_policy.collection_publish_absence    (auto_close = 604800s)
    └── google_monitoring_dashboard.operations                       (12-col mosaicLayout)
```

### State & Lifecycle Invariants

- **Notification Channel Attachment**: All four `google_monitoring_alert_policy` resources reference `local.notification_channels`. When `alert_email == null` and `additional_notification_channels == []` (e.g., offline CI plan), `notification_channels` is `[]` and policies still validate cleanly.
- **No Premature Incident Closure**: `dlq_messages` and `collection_publish_absence` keep `auto_close = "604800s"` (7 days) so sustained outages or unacknowledged DLQ backlogs remain open until resolved; `cloud_run_5xx` keeps `auto_close = "1800s"` (30 minutes) as a prompt fallback if a service scales to zero and stops sending data before a clean alignment window closes the incident, and `scheduler_failures` keeps `auto_close = "1800s"` (30 minutes) so sparse transient `ERROR` log signals clear promptly.
- **No `notification_rate_limit`**: None of the four policies use a `LogMatch` condition; therefore `notification_rate_limit` is never declared.
- **Zero Static Secrets in State**: Only the operator email address (`labels.email_address`) is stored in Terraform state (inside the private GCS backend bucket). No API tokens, passwords, or webhook URLs exist in any monitoring resource.
- **Zero IAM Drift**: No `google_project_iam_*` or `google_service_account_iam_*` resources are created in `modules/monitoring/`.

## 4. Module & Root Outputs

### `infra/terraform/modules/scheduler/outputs.tf` (addition)
- `n8n_dispatch_job_name`: `google_cloud_scheduler_job.n8n_dispatch_alerts.name`

### `infra/terraform/modules/monitoring/outputs.tf`
- `email_notification_channel_name`: `try(google_monitoring_notification_channel.email[0].name, null)`
- `notification_channels`: `local.notification_channels` (effective list of attached notification channel resource names combining the optional email channel and `var.additional_notification_channels`; enables offline `terraform test` assertions in `notifications.tftest.hcl` without accessing module locals directly)
- `alert_policy_names`: Map of all 4 policy keys (`dlq_messages`, `cloud_run_5xx`, `scheduler_failures`, `collection_publish_absence`) to their GCP resource `name` (`projects/<project>/alertPolicies/<id>`).
- `dashboard_id`: `google_monitoring_dashboard.operations.id`
- `dashboard_url`: Console deep-link `"https://console.cloud.google.com/monitoring/dashboards/builder/${basename(google_monitoring_dashboard.operations.id)}?project=${var.project_id}"`

### `infra/terraform/environments/prod/outputs.tf` (additions)
- `monitoring_email_channel_name`: `module.monitoring.email_notification_channel_name`
- `monitoring_alert_policy_names`: `module.monitoring.alert_policy_names`
- `monitoring_dashboard_url`: `module.monitoring.dashboard_url`
