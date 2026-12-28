# Implementation Plan: Monitoring as Code (Cloud Monitoring Alerts & Dashboard)

**Branch**: `004-monitoring-as-code` | **Date**: 2026-12-28 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `/specs/004-monitoring-as-code/spec.md`

## Summary

Implement declarative **Google Cloud Monitoring** observability for SpawnOps in Terraform via a new `infra/terraform/modules/monitoring/` module wired into `infra/terraform/environments/prod/`. The module provisions:

1. **Four zero-custom-metric alert policies** (`google_monitoring_alert_policy`):
   - **Pub/Sub DLQ Backlog** (`pubsub.googleapis.com/subscription/num_undelivered_messages` on `raw-game-prices-dlq-pull`, `> 0`, `auto_close = 604800s`).
   - **Cloud Run `5xx` Server Errors** (`run.googleapis.com/request_count` with `response_code_class = "5xx"` across `collector-go`, `analytics-py`, and `n8n`, grouped by `service_name`, default `>= 1`, `auto_close = 1800s`).
   - **Cloud Scheduler Failed Executions** (`logging.googleapis.com/log_entry_count` on `cloud_scheduler_job` with `severity = "ERROR"` across `collector-go-collect` and `n8n-dispatch-alerts`, grouped by `job_id`, `> 0`, `auto_close = 1800s`, runbook mandating Cloud Run verification before acting).
   - **Silent Collection / Publishing Absence** (`condition_absent` on `pubsub.googleapis.com/topic/send_request_count` filtered by `response_class = "success"` on `raw-game-prices`, default `25200s` = 7 h based on 21-day max normal gap of `5.98 h`, `auto_close = 604800s` = 7 days so sustained outages never auto-close prematurely).
2. **Optional operator email notification channel** (`google_monitoring_notification_channel` of type `email`, gated on `var.alert_email != null` supplied via gitignored `monitoring.auto.tfvars`, plus optional `var.additional_notification_channels`), keeping personal email out of the public repository and CI logs while stored solely in the private GCS Terraform state bucket.
3. **Unified production operations dashboard** (`google_monitoring_dashboard`, 12-column `mosaicLayout` generated via `jsonencode`) covering Pub/Sub & DLQ, Cloud Run requests/`5xx`, Cloud Run latency/scale-to-zero/CPU/memory, and Cloud Scheduler raw `INFO`/`ERROR` log-entry counts by `job_id` and `severity` (explicitly avoiding `INFO / 2` math since a failed run emits `1 INFO` + `1 ERROR`).

Zero application code changes (`services/collector-go/`, `services/analytics-py/`, `workflows/n8n/`) and zero new IAM permissions on `sa-github-deploy` or runtime service accounts are required.

## Technical Context

**Language/Version**: Terraform `>= 1.9` (`hashicorp/google ~> 8.12`)

**Primary Dependencies**: Google Cloud Monitoring API (`monitoring.googleapis.com`), existing Terraform modules (`cloud-run`, `pubsub`, `scheduler`) in `infra/terraform/modules/`

**Storage**: Existing private GCS Terraform remote state bucket (`backend.tf`); zero new databases, buckets, or runtime storage

**Testing**: `terraform fmt -check -recursive`, `terraform validate` across all modules and `environments/prod`, offline `terraform test` (`mock_provider "google" {}`) in `infra/terraform/modules/monitoring/tests/*.tftest.hcl` (auto-discovered by `.github/workflows/ci.yml`), `gitleaks`, and `Trivy` (`fs` misconfig/secret/vuln scan)

**Target Platform**: Google Cloud Platform (`us-central1`, production project managed by `infra/terraform/environments/prod/`)

**Project Type**: Infrastructure as Code + bilingual operational documentation (monorepo extension)

**Performance Goals**: Incident detection within `<= 10 minutes` for DLQ, `5xx`, and Cloud Scheduler `ERROR` alerts; `~7 hours` (`25200s`) detection window for silent collection stoppage; full operations dashboard scannable in `< 30 seconds`

**Constraints**:
- Marginal monitoring cost **US$ 0.00/month** until GCP begins billing for alerting policies (no earlier than **2027-09-01**); thereafter **US$ 0.35/month per referenced metric + US$ 0.50 per million data points** (at most ~US$ 1.70/month across 4 policies and up to ~0.6 million evaluated points/month), keeping total SpawnOps monthly spend strictly below **US$ 10.00/month**.
- Exclusively non-chargeable GCP platform/system metrics (`pubsub.googleapis.com/*`, `run.googleapis.com/*`, `logging.googleapis.com/log_entry_count`); zero billable custom metrics, zero user-defined log-based metrics, zero paid uptime checks, zero always-on compute.
- `notification_rate_limit` omitted on metric-threshold and metric-absence policies (GCP supports it only on `LogMatch` conditions).
- `COMPARISON_GT` only for metric thresholds (Cloud Monitoring API rejects `COMPARISON_GE`).
- Zero static credentials, tokens, or webhook URLs in repo or Terraform state; operator email confined to gitignored `monitoring.auto.tfvars` and private GCS state.

**Scale/Scope**: 1 new Terraform module (`monitoring`), 1 minor output addition (`scheduler/outputs.tf` -> `n8n_dispatch_job_name`), 1 root environment wiring update (`environments/prod/`), offline Terraform test suite, and bilingual EN/PT-BR documentation updates.

## Constitution Check

*GATE: Checked pre-design and re-verified post-design against SpawnOps Constitution v1.2.0.*

| Principle | Compliance | Verification |
| --- | --- | --- |
| **I. Polyglot Architecture & Asynchronous Decoupling** | PASS | Zero changes to `collector-go`, `analytics-py`, `workflows/n8n`, Pub/Sub topology, or sync/async boundaries. Monitoring passively consumes GCP platform/system telemetry. |
| **II. Data Contract & Financial Integrity** | PASS | Zero changes to monetary fields, ISO 4217 currency isolation, or `event_id` idempotency. DLQ and `raw-game-prices` absence alerts directly reinforce detection of event ingestion and collection gaps. |
| **III. FinOps & Cloud-Native Serverless on GCP** | PASS | 100% declarative Terraform under `infra/terraform/`; zero manual click-ops; `min_instance_count = 0` preserved everywhere; exclusively free GCP platform/system metrics + free email notifications. Marginal cost is **US$ 0.00/month** until GCP alerting billing begins (no earlier than `2027-09-01`) and **at most ~US$ 1.70/month** thereafter (`4 × $0.35 + up to ~$0.30` for `~0.6M` evaluated points/month), keeping total spend well below **US$ 10.00/month**. |
| **IV. Security & DevSecOps** | PASS | Zero static credentials, API tokens, or webhook URLs in git, Terraform HCL, state, or CI logs. Operator email is passed via gitignored `monitoring.auto.tfvars` and resides only in the private GCS state bucket. Zero monitoring write roles granted to `sa-github-deploy` or runtime SAs (`sa-collector`, `sa-analytics`, `sa-n8n`, `sa-scheduler`, `sa-pubsub-push`); applied via operator ADC (matching `budget.tf`). |
| **V. Quality, Observability & Maintainability** | PASS | Adds 4 alert policies with embedded `trace_id`/`event_id` Cloud Logging runbooks + unified operations dashboard; TDD via offline `terraform test` (`mock_provider "google" {}`) before/alongside module implementation; enforced by `terraform fmt -check`, `terraform validate`, `terraform test`, `gitleaks`, and `Trivy` in CI; maintains Apache 2.0 and bilingual docs. |
| **VI. Code & Communication Language** | PASS | All specs, plan, research, contracts, Terraform code, tests, comments, alert documentation, and commits strictly in English; root and operations docs updated in EN/PT-BR parity; developer chat in PT-BR. |

No constitutional violations or amendments required.

## Project Structure

### Documentation (this feature)

```text
specs/004-monitoring-as-code/
├── spec.md                                     # Feature specification (US1–US6, FR-001–FR-013, SC-001–SC-006)
├── plan.md                                     # This implementation plan
├── research.md                                 # Platform & FinOps architectural decisions (R-001–R-007)
├── data-model.md                               # Module interface, input validations, resources & outputs
├── quickstart.md                               # Offline validation, prod rollout & safe verification runbook
├── checklists/
│   └── requirements.md                         # Specification quality checklist
├── contracts/
│   └── monitoring-policies-and-dashboard.md    # Exact alert policies, filters, auto_close, runbooks & dashboard layout
└── tasks.md                                    # Dependency-ordered TDD task list (generated by /speckit-tasks)
```

### Source Code (repository root)

```text
infra/terraform/
├── modules/
│   ├── scheduler/
│   │   └── outputs.tf                          # Add output "n8n_dispatch_job_name" for dynamic wiring (FR-010)
│   └── monitoring/
│       ├── main.tf                             # Notification channel + 4 alert policies + unified dashboard
│       ├── variables.tf                        # Validated inputs (targets, thresholds, durations, optional email/channels)
│       ├── outputs.tf                          # Export channel name, alert policy IDs/names, dashboard ID & console URL
│       └── tests/
│           ├── alert_policies.tftest.hcl       # Offline unit tests for all 4 alert policies, filters, auto_close & runbooks
│           ├── notifications.tftest.hcl        # Offline tests for optional email (set vs null), validation & extra channels
│           └── dashboard.tftest.hcl            # Offline tests decoding dashboard_json, verifying 4 sections & no INFO/2 math
└── environments/prod/
    ├── main.tf                                 # Add "monitoring.googleapis.com" to APIs + wire module "monitoring"
    ├── variables.tf                            # Expose monitoring_* variables (alert_email default null, tunable thresholds)
    └── outputs.tf                              # Export monitoring dashboard URL, notification channel & alert policy IDs

docs/
├── architecture.md / architecture.pt-BR.md     # Document Cloud Monitoring alerts, dashboard & post-2027-09-01 FinOps note
├── deployment.md / deployment.pt-BR.md         # Document monitoring.auto.tfvars bootstrap, dashboard access & 4 alert runbooks
└── README.md / README.pt-BR.md (repo root)     # Update observability summary & links in EN/PT-BR parity
```

**Structure Decision**: Create a dedicated `infra/terraform/modules/monitoring/` module (mirroring the single-responsibility boundaries of `iam-wif`, `storage-secrets`, `cloud-run`, `pubsub`, and `scheduler`) wired directly in `infra/terraform/environments/prod/main.tf` using outputs from `cloud_run`, `pubsub`, and `scheduler`. This keeps monitoring cleanly isolated, independently testable via `terraform -chdir=modules/monitoring test` (auto-discovered by CI), and zero-drift against existing resource names.

## Complexity Tracking

No Constitution Check violations; table intentionally omitted.
