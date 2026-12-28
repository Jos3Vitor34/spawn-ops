# Quickstart & Validation Guide: Monitoring as Code

**Feature**: `004-monitoring-as-code` | **Date**: 2026-12-28

Use this guide to validate the Terraform monitoring module offline, roll it out to production via operator ADC, and safely verify the alerts and dashboard end-to-end.

## 1. Prerequisites

- Terraform `>= 1.9` installed locally
- For production apply/verification only: `gcloud` CLI authenticated via operator ADC (`gcloud auth application-default login` + `gcloud auth login`) with permissions to manage Cloud Monitoring in the production GCP project (`sa-github-deploy` intentionally holds zero monitoring write permissions)
- Existing production Terraform state initialized in `infra/terraform/environments/prod/` (`n8n.auto.tfvars` / `budget.auto.tfvars` already present locally and gitignored)

## 2. Offline Validation (Zero GCP Credentials Required)

Run the exact gates executed by `.github/workflows/ci.yml`:

```powershell
# 1. Formatting
terraform -chdir=infra/terraform fmt -check -recursive

# 2. Validate monitoring module, updated scheduler module, and prod root
terraform -chdir=infra/terraform/modules/scheduler init -backend=false -input=false
terraform -chdir=infra/terraform/modules/scheduler validate

terraform -chdir=infra/terraform/modules/monitoring init -backend=false -input=false
terraform -chdir=infra/terraform/modules/monitoring validate

terraform -chdir=infra/terraform/environments/prod init -backend=false -input=false
terraform -chdir=infra/terraform/environments/prod validate

# 3. Run offline Terraform unit tests (mock_provider "google" {})
terraform -chdir=infra/terraform/modules/monitoring test
```

Expected outcome:
- `fmt -check` exits `0` with no diff.
- All `validate` commands report `Success! The configuration is valid.`
- All test runs in `alert_policies.tftest.hcl`, `notifications.tftest.hcl`, and `dashboard.tftest.hcl` pass with `0` failures.
- Repository security gates (`gitleaks` and `trivy fs`) report `0` findings.

## 3. Production Bootstrap & Apply (Operator ADC)

1. Create a **gitignored** `infra/terraform/environments/prod/monitoring.auto.tfvars` file containing the operator notification email (never commit this file—`*.tfvars` is gitignored):

   ```hcl
   monitoring_alert_email = "operator@example.com"
   ```

   *(Optional)* Attach any pre-existing Cloud Monitoring channel IDs via `monitoring_additional_notification_channels = ["projects/<project-id>/notificationChannels/<id>"]`, or tune `monitoring_cloud_run_5xx_threshold` / `monitoring_publish_absence_duration_seconds`.

2. Review the execution plan, apply, and verify zero post-apply drift from `infra/terraform/environments/prod/`:

   ```powershell
   terraform -chdir=infra/terraform/environments/prod init -backend-config="bucket=<state-bucket>"
   terraform -chdir=infra/terraform/environments/prod plan -var="project_id=<project-id>" -out=monitoring.tfplan
   terraform -chdir=infra/terraform/environments/prod apply monitoring.tfplan
   Remove-Item infra/terraform/environments/prod/monitoring.tfplan

   # Idempotency check (confirms no dashboard_json zero-coordinate or API normalization drift)
   terraform -chdir=infra/terraform/environments/prod plan -var="project_id=<project-id>"
   ```

   Expected changes on apply:
   - Enables `monitoring.googleapis.com` (if not already active)
   - Creates `1` email notification channel (`SpawnOps Operator Email`)
   - Creates `4` alert policies (`dlq_messages`, `cloud_run_5xx`, `scheduler_failures`, `collection_publish_absence`)
   - Creates `1` unified dashboard (`SpawnOps Production Operations`)
   - **Zero** changes to IAM roles on `sa-github-deploy` or runtime service accounts, and **zero** replacements of Cloud Run, Pub/Sub, or Cloud Scheduler resources.

   Expected result on the second `terraform plan`:
   - `No changes. Your infrastructure matches the configuration.`

3. Confirm outputs:

   ```powershell
   terraform -chdir=infra/terraform/environments/prod output monitoring_dashboard_url
   terraform -chdir=infra/terraform/environments/prod output monitoring_alert_policy_names
   ```

## 4. Production Verification Checklist

1. **Dashboard Render Check**: Open `monitoring_dashboard_url` in Google Cloud Console and confirm all 4 sections render cleanly:
   - Pub/Sub DLQ (`0` unacked), `raw-game-prices` successful publishes (every 6 hours), and `raw-game-prices-analytics-push` deliveries/backlog
   - Cloud Run requests by service & response class (`2xx`/`4xx`/`5xx`) and dedicated `5xx` chart across `collector-go`, `analytics-py`, and `n8n`
   - Cloud Run latency (p50/p95, confirming `legendTemplate` renders service names), container instances returning to `0` when idle, and CPU/memory utilization (p95)
   - Cloud Scheduler raw `INFO` and `ERROR` log entries grouped by `job_id` and `severity` (no `INFO / 2` math)
2. **Email Notification Delivery Check**: In Cloud Console -> Monitoring -> Alerting -> Notification Channels, verify `SpawnOps Operator Email` is enabled and send a test notification (or run the controlled DLQ test below) to confirm inbox delivery and verify that underscores (`_`) and angle-bracket placeholders (`<...>`) in embedded runbook commands render intact in email clients.
3. **Optional Safe DLQ End-to-End Smoke Test**:
   - First confirm no real dead-lettered price events are waiting (`gcloud pubsub subscriptions pull raw-game-prices-dlq-pull --limit=10` without `--auto-ack` must return `0` items; triage any real events first).
   - Publish one synthetic test message directly to `raw-game-prices-dlq` (does **not** touch `raw-game-prices` or `analytics-py`), wait up to 5 minutes for the DLQ incident email to arrive with runbook instructions, then pull with `--limit=1` (without `--auto-ack`), verify `DATA` matches the synthetic test message, acknowledge only that `ACK_ID` within 60 seconds, and verify the incident auto-resolves cleanly.
4. **Verify No False Positives**: Over the next 24–48 hours of normal 6-hourly cycles (and any expected `401`/`403`/`404`/`429` requests), confirm `0` false-positive incidents across all four policies.
5. **Confirm FinOps Baseline**: Verify no custom metrics (`custom.googleapis.com/*`) or user-defined log-based metrics (`logging.googleapis.com/user/*`) exist under Cloud Monitoring Metrics Explorer (`US$ 0.00/month` marginal cost until GCP alerting billing begins—no earlier than `2027-09-01`—and ~US$ 1–2/month thereafter).
