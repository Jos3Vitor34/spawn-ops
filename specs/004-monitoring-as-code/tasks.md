# Tasks: Monitoring as Code (Cloud Monitoring Alerts & Dashboard)

**Input**: Design documents from `/specs/004-monitoring-as-code/`

**Prerequisites**: `plan.md`, `spec.md`, `research.md`, `data-model.md`, `contracts/monitoring-policies-and-dashboard.md`, `quickstart.md`

**Tests**: Mandatory TDD per SpawnOps Constitution Principle V — write failing offline Terraform unit tests (`mock_provider "google" {}` under `infra/terraform/modules/monitoring/tests/`) BEFORE implementing each Terraform resource, and run `terraform fmt -check -recursive`, `terraform validate`, `terraform test`, `gitleaks`, and `Trivy` before merge.

**Organization**: Tasks are grouped by user story (`US1`–`US6` in priority order from `spec.md`) so each alert policy, the operations dashboard, and the production wiring/docs can be built and verified independently.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies on incomplete tasks)
- **[Story]**: Maps to User Story in `spec.md` (`US1`–`US6`)
- Every task includes exact repository file paths

---

## Phase 1: Setup & Baseline Verification

**Purpose**: Verify the existing Terraform tree passes cleanly on branch `004-monitoring-as-code` and scaffold the dedicated monitoring module.

- [X] T001 Verify baseline `terraform fmt -check -recursive`, `terraform validate` across `infra/terraform/modules/` and `infra/terraform/environments/prod/`, and existing `terraform -chdir=infra/terraform/modules/cloud-run test` pass cleanly
- [X] T002 Create the module scaffold (`main.tf`, `variables.tf`, `outputs.tf`, and `tests/` directory) in `infra/terraform/modules/monitoring/` with `required_version = ">= 1.9"` and `hashicorp/google ~> 8.12` matching existing modules

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Expose the missing Scheduler job name output for dynamic wiring, declare all validated module variables, and implement the optional operator email notification channel that all four alert policies share.

**⚠️ CRITICAL**: No user story phase can begin until this phase is complete.

- [X] T003 [P] Add `output "n8n_dispatch_job_name"` exporting `google_cloud_scheduler_job.n8n_dispatch_alerts.name` in `infra/terraform/modules/scheduler/outputs.tf` per `data-model.md` §4 and `research.md` R-001
- [X] T004 Declare all module input variables and validation blocks in `infra/terraform/modules/monitoring/variables.tf` citing canonical constraints in `data-model.md` §1 (`Module Inputs.project_id`, `Module Inputs.dlq_subscription_id`, `Module Inputs.pubsub_topic_id`, `Module Inputs.push_subscription_id`, `Module Inputs.cloud_run_service_names`, `Module Inputs.scheduler_job_names`, `Module Inputs.alert_email`, `Module Inputs.additional_notification_channels`, `Module Inputs.cloud_run_5xx_threshold`, `Module Inputs.cloud_run_5xx_alignment_period_seconds`, `Module Inputs.publish_absence_duration_seconds`, and `Module Inputs.dashboard_display_name`)
- [X] T005 Write failing offline Terraform unit tests in `infra/terraform/modules/monitoring/tests/notifications.tftest.hcl` using `mock_provider "google" {}` covering `alert_email = null` (creates `0` email channels cleanly), valid `alert_email = "alerts@example.com"` (creates `1` email channel with `force_delete = false` and `user_labels`), `additional_notification_channels` concatenation asserted via `output.notification_channels`, and `expect_failures` for invalid email, invalid channel resource name, `publish_absence_duration_seconds` outside `23400..84600` or non-multiple of `60`, and invalid `cloud_run_5xx_threshold` / `cloud_run_5xx_alignment_period_seconds`; run `terraform -chdir=infra/terraform/modules/monitoring test` and confirm notification channel tests FAIL
- [X] T006 Implement `google_monitoring_notification_channel.email` (`count = var.alert_email != null ? 1 : 0`, `force_delete = false`, `user_labels = local.common_user_labels`), `local.notification_channels`, and `local.common_user_labels` in `infra/terraform/modules/monitoring/main.tf` per `contracts/monitoring-policies-and-dashboard.md` §1, export `email_notification_channel_name` and `notification_channels` in `infra/terraform/modules/monitoring/outputs.tf` per `data-model.md` §4, and verify `notifications.tftest.hcl` passes

**Checkpoint**: Foundation ready — scheduler job outputs, validated module inputs, and optional email notification channel are verified offline.

---

## Phase 3: User Story 1 - Pub/Sub Dead-Letter Queue Alerting (Priority: P1) 🎯 MVP

**Goal**: Provision the DLQ alert policy on `raw-game-prices-dlq-pull` so any dead-lettered price event (`>= 1` unacknowledged message) opens a single incident with `trace_id`/`event_id` triage instructions and resolves automatically once drained.

**Independent Test**: `terraform -chdir=infra/terraform/modules/monitoring test` passes all DLQ assertions in `alert_policies.tftest.hcl` (verifying metric filter, `COMPARISON_GT` `0`, `auto_close = "604800s"`, omitted `notification_rate_limit`, channel binding, and HCL `$$`-escaped runbook).

### Tests for User Story 1 (TDD — Write First, Confirm Failure) ⚠️

- [X] T007 [US1] Create `infra/terraform/modules/monitoring/tests/alert_policies.tftest.hcl` with `mock_provider "google" {}` testing `google_monitoring_alert_policy.dlq_messages` per `contracts/monitoring-policies-and-dashboard.md` §2 Policy A (filter on `pubsub.googleapis.com/subscription/num_undelivered_messages` and `dlq_subscription_id`, `COMPARISON_GT`, `threshold_value = 0`, `ALIGN_MAX` / `REDUCE_MAX`, `auto_close = "604800s"`, no `notification_rate_limit`, channel attachment, and rendered `documentation` containing `event_id`, `trace_id`, non-`--auto-ack` inspection command, and literal `${resource.label.subscription_id}`); run `terraform -chdir=infra/terraform/modules/monitoring test` and confirm FAIL

### Implementation for User Story 1

- [X] T008 [US1] Implement `google_monitoring_alert_policy.dlq_messages` in `infra/terraform/modules/monitoring/main.tf` per `contracts/monitoring-policies-and-dashboard.md` §2 Policy A (escaping GCP template variables with `$$` in HCL, e.g., `$${resource.label.subscription_id}`), export `dlq_messages` in `alert_policy_names` in `infra/terraform/modules/monitoring/outputs.tf`, and verify `terraform -chdir=infra/terraform/modules/monitoring test` passes

**Checkpoint**: User Story 1 (MVP DLQ alert policy) is complete and verified offline.

---

## Phase 4: User Story 2 - Cloud Run 5xx Server Error Alerting (Priority: P1)

**Goal**: Provision the Cloud Run `5xx` alert policy across `collector-go`, `analytics-py`, and `n8n`, attributing incidents per `service_name`, excluding expected `4xx` responses, and auto-closing promptly after sparse error bursts subside.

**Independent Test**: `terraform -chdir=infra/terraform/modules/monitoring test` passes all Cloud Run `5xx` assertions in `alert_policies.tftest.hcl` (both default `threshold = 1` and custom `threshold > 1`).

### Tests for User Story 2 (TDD — Write First, Confirm Failure) ⚠️

- [X] T009 [US2] Add offline tests for `google_monitoring_alert_policy.cloud_run_5xx` in `infra/terraform/modules/monitoring/tests/alert_policies.tftest.hcl` per `contracts/monitoring-policies-and-dashboard.md` §2 Policy B (filter on `run.googleapis.com/request_count`, explicit `OR` clauses for all `cloud_run_service_names`, `response_code_class = "5xx"`, `COMPARISON_GT` with `threshold_value = var.cloud_run_5xx_threshold - 1`, `ALIGN_SUM` / `REDUCE_SUM` grouped by `resource.label.service_name`, `auto_close = "1800s"`, no `notification_rate_limit`, and rendered `documentation` containing `trace_id`, `event_id`, and literal `${resource.label.service_name}`); run `terraform test` and confirm new tests FAIL

### Implementation for User Story 2

- [X] T010 [US2] Implement `google_monitoring_alert_policy.cloud_run_5xx` in `infra/terraform/modules/monitoring/main.tf` per `contracts/monitoring-policies-and-dashboard.md` §2 Policy B (using `$$` escaping for `$${resource.label.service_name}`), add `cloud_run_5xx` to `alert_policy_names` in `infra/terraform/modules/monitoring/outputs.tf`, and verify `terraform -chdir=infra/terraform/modules/monitoring test` passes

**Checkpoint**: User Stories 1 and 2 are independently verified offline.

---

## Phase 5: User Story 3 - Cloud Scheduler Failed Execution Alerting (Priority: P1)

**Goal**: Provision the Cloud Scheduler failure alert policy across `collector-go-collect` and `n8n-dispatch-alerts` using GCP's free system metric `logging.googleapis.com/log_entry_count` (`cloud_scheduler_job`, `severity = "ERROR"`), with short `auto_close` and a runbook mandating Cloud Run verification before acting (`2026-12-18` `502`/`200` precedent).

**Independent Test**: `terraform -chdir=infra/terraform/modules/monitoring test` passes all Scheduler failure assertions in `alert_policies.tftest.hcl`.

### Tests for User Story 3 (TDD — Write First, Confirm Failure) ⚠️

- [X] T011 [US3] Add offline tests for `google_monitoring_alert_policy.scheduler_failures` in `infra/terraform/modules/monitoring/tests/alert_policies.tftest.hcl` per `contracts/monitoring-policies-and-dashboard.md` §2 Policy C (`logging.googleapis.com/log_entry_count`, `resource.type = "cloud_scheduler_job"`, explicit `OR` over `scheduler_job_names`, `metric.labels.severity = "ERROR"`, `COMPARISON_GT` `0`, `ALIGN_SUM` / `REDUCE_SUM` grouped by `resource.label.job_id`, `auto_close = "1800s"`, no `notification_rate_limit`, and rendered `documentation` mandating Cloud Run status verification before acting, referencing the `2026-12-18` `502`/`200` precedent, and literal `${resource.label.job_id}`); run `terraform test` and confirm new tests FAIL

### Implementation for User Story 3

- [X] T012 [US3] Implement `google_monitoring_alert_policy.scheduler_failures` in `infra/terraform/modules/monitoring/main.tf` per `contracts/monitoring-policies-and-dashboard.md` §2 Policy C (using `$$` escaping for `$${resource.label.job_id}`), add `scheduler_failures` to `alert_policy_names` in `infra/terraform/modules/monitoring/outputs.tf`, and verify `terraform -chdir=infra/terraform/modules/monitoring test` passes

**Checkpoint**: User Stories 1, 2, and 3 are independently verified offline.

---

## Phase 6: User Story 4 - Silent Collection / Publishing Absence Alerting (Priority: P1)

**Goal**: Provision the ~7-hour Pub/Sub publishing-absence alert policy on `raw-game-prices` (`pubsub.googleapis.com/topic/send_request_count` filtered by `response_class = "success"`) with a 7-day `auto_close` so silent all-storefront failures (HTTP `200` with `0` events) and missed collection cycles remain open until publishing resumes.

**Independent Test**: `terraform -chdir=infra/terraform/modules/monitoring test` passes all publishing-absence assertions in `alert_policies.tftest.hcl`.

### Tests for User Story 4 (TDD — Write First, Confirm Failure) ⚠️

- [X] T013 [US4] Add offline tests for `google_monitoring_alert_policy.collection_publish_absence` in `infra/terraform/modules/monitoring/tests/alert_policies.tftest.hcl` per `contracts/monitoring-policies-and-dashboard.md` §2 Policy D (`condition_absent` on `pubsub.googleapis.com/topic/send_request_count` with `resource.type = "pubsub_topic"`, `pubsub_topic_id`, and `metric.labels.response_class = "success"`, default `duration = "25200s"`, `alignment_period = "300s"`, `ALIGN_SUM` / `REDUCE_SUM` grouped by `resource.label.topic_id`, `auto_close = "604800s"`, no `notification_rate_limit`, and rendered `documentation` covering `collector-go` logs, GCS manifest, Scheduler job state, and literal `${resource.label.topic_id}`); run `terraform test` and confirm new tests FAIL

### Implementation for User Story 4

- [X] T014 [US4] Implement `google_monitoring_alert_policy.collection_publish_absence` in `infra/terraform/modules/monitoring/main.tf` per `contracts/monitoring-policies-and-dashboard.md` §2 Policy D (using `$$` escaping for `$${resource.label.topic_id}`), add `collection_publish_absence` to `alert_policy_names` in `infra/terraform/modules/monitoring/outputs.tf`, and verify all 4 alert policy suites pass via `terraform -chdir=infra/terraform/modules/monitoring test`

**Checkpoint**: All four P1 alert policies are complete and verified offline.

---

## Phase 7: User Story 5 - Unified Production Operations Dashboard (Priority: P2)

**Goal**: Provision a single 12-column `mosaicLayout` Cloud Monitoring dashboard covering Pub/Sub & DLQ, Cloud Run requests/`5xx`, Cloud Run latency/scale-to-zero/CPU/memory, and Cloud Scheduler raw `INFO`/`ERROR` log-entry counts (without `INFO / 2` math and omitting zero `xPos`/`yPos` keys to prevent post-apply plan drift).

**Independent Test**: `terraform -chdir=infra/terraform/modules/monitoring test` passes all JSON-decoded layout, filter, zero-coordinate omission, and forbidden-metric assertions in `dashboard.tftest.hcl`.

### Tests for User Story 5 (TDD — Write First, Confirm Failure) ⚠️

- [X] T015 [P] [US5] Create `infra/terraform/modules/monitoring/tests/dashboard.tftest.hcl` using `mock_provider "google" {}` decoding `google_monitoring_dashboard.operations.dashboard_json` per `contracts/monitoring-policies-and-dashboard.md` §3 and `research.md` R-005/R-007: assert `mosaicLayout` (`columns == 12`), zero-valued `xPos`/`yPos` keys omitted (treating omitted keys as `0` via `try(tile.xPos, 0)` and `try(tile.yPos, 0)`), valid non-overlapping bounds (`try(tile.xPos, 0) + tile.width <= 12`), dynamic inclusion of all 3 Cloud Run services, 2 Scheduler jobs, Pub/Sub topic & DLQ/push subscriptions, `logging.googleapis.com/log_entry_count` for Cloud Scheduler with no `INFO / 2` formula and explicit `2 INFO` vs `1 INFO + 1 ERROR` guidance, and zero `custom.googleapis.com/` or `logging.googleapis.com/user/` metrics; run `terraform test` and confirm FAIL

### Implementation for User Story 5

- [X] T016 [US5] Implement `google_monitoring_dashboard.operations` via `jsonencode(...)` in `infra/terraform/modules/monitoring/main.tf` per `contracts/monitoring-policies-and-dashboard.md` §3 (conditionally omitting `xPos` when `0` and `yPos` when `0` so post-apply `terraform plan` reports zero diff, implementing all 4 sections and 15 tiles), export `dashboard_id` and `dashboard_url` in `infra/terraform/modules/monitoring/outputs.tf`, and verify `dashboard.tftest.hcl` passes

**Checkpoint**: Unified operations dashboard is complete and verified offline.

---

## Phase 8: User Story 6 - Root Environment Wiring, Cost/IAM Guardrails & Bilingual Docs (Priority: P3)

**Goal**: Wire `module "monitoring"` dynamically into `infra/terraform/environments/prod/` with `monitoring.googleapis.com` enabled, zero new IAM roles on `sa-github-deploy` or runtime SAs, and full EN/PT-BR operational documentation parity.

**Independent Test**: `terraform -chdir=infra/terraform/environments/prod validate` passes with `monitoring_alert_email` defaulting to `null`, zero IAM resources added, and EN/PT-BR documentation pairs are complete and in parity.

- [X] T017 [US6] Enable `"monitoring.googleapis.com"` in `google_project_service.apis` and invoke `module "monitoring"` dynamically wired to `module.cloud_run`, `module.pubsub`, and `module.scheduler` outputs in `infra/terraform/environments/prod/main.tf`; declare `Root Environment Inputs.monitoring_alert_email`, `Root Environment Inputs.monitoring_additional_notification_channels`, `Root Environment Inputs.monitoring_cloud_run_5xx_threshold`, `Root Environment Inputs.monitoring_cloud_run_5xx_alignment_period_seconds`, and `Root Environment Inputs.monitoring_publish_absence_duration_seconds` citing `data-model.md` §2 in `infra/terraform/environments/prod/variables.tf`; export `monitoring_email_channel_name`, `monitoring_alert_policy_names`, and `monitoring_dashboard_url` in `infra/terraform/environments/prod/outputs.tf`
- [X] T018 [P] [US6] Update `docs/architecture.md` and `docs/architecture.pt-BR.md` in EN/PT-BR parity to document the Cloud Monitoring module, all 4 alert policies (`logging.googleapis.com/log_entry_count` for Scheduler, `send_request_count` absence for `raw-game-prices`), unified operations dashboard, and FinOps cost model (`US$ 0.00/month` until `>= 2027-09-01`, `US$ 0.35/metric + US$ 0.50/M points` thereafter, total `< US$ 10/month`)
- [X] T019 [P] [US6] Update `docs/deployment.md` and `docs/deployment.pt-BR.md` in EN/PT-BR parity to document gitignored `monitoring.auto.tfvars` setup (noting operator email resides only in private GCS Terraform state, never git or CI logs), operator ADC apply with `-var="project_id=<project-id>"` plus post-apply zero-diff `terraform plan` verification, dashboard access, and triage runbooks for all 4 alerts (including Cloud Run verification before acting on Scheduler `502`/timeout errors per `2026-12-18`, and Scheduler `2 INFO` vs `1 INFO + 1 ERROR` interpretation without `INFO / 2`)
- [X] T020 [P] [US6] Update `README.md` and `README.pt-BR.md` in EN/PT-BR parity to summarize Terraform Cloud Monitoring alerts, unified operations dashboard, and updated FinOps breakdown

**Checkpoint**: Root environment wiring and bilingual documentation are complete.

---

## Phase 9: Polish & Full Pre-Merge Quality / Security Gates

**Purpose**: Run every repository CI gate locally, audit Constitution v1.2.0 compliance, and record the operator production rollout checklist.

- [X] T021 Run full Terraform CI checks across `infra/terraform/`: `terraform -chdir=infra/terraform fmt -check -recursive`, `terraform init -backend=false -input=false` + `terraform validate` on all directories under `modules/` and `environments/`, and `terraform test` on `modules/monitoring` and `modules/cloud-run`
- [X] T022 [P] Run repository security scanners (`gitleaks detect --source . --redact --verbose` and `trivy fs . --scanners vuln,secret,misconfig --severity HIGH,CRITICAL --ignore-unfixed`) confirming zero secret, PII, vulnerability, or IaC misconfiguration findings
- [X] T023 Audit implementation against `specs/004-monitoring-as-code/contracts/monitoring-policies-and-dashboard.md` and Constitution v1.2.0: verify `COMPARISON_GT` only, `$$` escaping, exact `auto_close` (`604800s` on DLQ & absence; `1800s` on `5xx` & Scheduler), zero `notification_rate_limit`, omitted zero `xPos`/`yPos`, no `INFO / 2` math, zero billable custom/log-based metrics, and zero new IAM permissions on `sa-github-deploy` or runtime SAs
- [ ] T024 *(Operator rollout — post-PR / ADC)* Execute `specs/004-monitoring-as-code/quickstart.md` §3–§4 in `infra/terraform/environments/prod/` (`monitoring.auto.tfvars`, `plan -var="project_id=<project-id>"`, `apply`, second `plan -var="project_id=<project-id>"` confirming `No changes`, dashboard render check, email test, and optional safe DLQ smoke test)

---

## Dependencies & Execution Order

### Phase Dependencies

- **Phase 1 (Setup)**: No dependencies — start immediately.
- **Phase 2 (Foundational)**: Depends on Phase 1 — **BLOCKS** all user stories (`US1`–`US6`).
- **Phases 3–6 (`US1`, `US2`, `US3`, `US4` — all P1 alerts)**: Depend on Phase 2. Because all four policies live in `infra/terraform/modules/monitoring/main.tf` and `tests/alert_policies.tftest.hcl`, implement sequentially (`US1` -> `US2` -> `US3` -> `US4`) to avoid merge conflicts, running `terraform test` after each story.
- **Phase 7 (`US5` — Operations Dashboard, P2)**: Depends on Phase 2. `dashboard.tftest.hcl` (`T015`) can be authored in parallel with `US1`–`US4` (separate test file); `T016` adds `google_monitoring_dashboard.operations` in `main.tf` and `outputs.tf`.
- **Phase 8 (`US6` — Root Wiring & Bilingual Docs, P3)**: `T017` depends on Phases 3–7 (so all monitoring module outputs exist); `T018`, `T019`, and `T020` touch separate documentation pairs and can run in parallel.
- **Phase 9 (Polish & Gates)**: `T021`–`T023` depend on Phase 8; `T024` is the live operator ADC rollout step.

### Parallel Opportunities

```text
Phase 2:
  - T003 (modules/scheduler/outputs.tf) can run in parallel with T004 (modules/monitoring/variables.tf)

Phase 7 alongside Phases 3–6:
  - T015 (modules/monitoring/tests/dashboard.tftest.hcl) is an independent file and can be written in parallel with alert policy tasks

Phase 8 (after T017 or alongside T017):
  - T018 (docs/architecture*.md)
  - T019 (docs/deployment*.md)
  - T020 (README*.md)

Phase 9:
  - T021 (Terraform fmt/validate/test) and T022 (gitleaks + Trivy) can run in parallel
```

---

## Implementation Strategy

### MVP First (User Story 1 Only)

1. Complete Phase 1 (Setup) + Phase 2 (Foundational: `scheduler` output, validated inputs, optional email channel).
2. Complete Phase 3 (`US1` — DLQ alert policy + TDD tests).
3. **STOP and VALIDATE**: Confirm `terraform -chdir=infra/terraform/modules/monitoring test` passes with zero errors.

### Incremental Delivery

1. Setup + Foundational -> shared inputs & email notification channel verified.
2. Add `US1` (DLQ alert) -> test offline.
3. Add `US2` (Cloud Run `5xx` alert) -> test offline.
4. Add `US3` (Cloud Scheduler `ERROR` log-entry alert) -> test offline.
5. Add `US4` (Pub/Sub `raw-game-prices` ~7h publishing-absence alert) -> test offline.
6. Add `US5` (Unified operations dashboard with omitted zero coordinates & raw Scheduler counts) -> test offline.
7. Add `US6` (Root `environments/prod` wiring + EN/PT-BR docs) -> run full CI/security gates -> operator ADC rollout & post-apply `No changes` check.

---

## Notes

- All Terraform tests use `mock_provider "google" {}` (`command = plan` by default, and mocked `command = apply` for runs asserting computed outputs such as channel/policy names or dashboard URL) so CI runs them with zero GCP credentials.
- Never commit `monitoring.auto.tfvars` or any personal operator email address; use RFC 2606 addresses (`alerts@example.com`) in offline tests.
- All GCP notification template variables in `documentation.subject` / `documentation.content` MUST be escaped with `$$` in Terraform HCL (e.g., `$${resource.label.service_name}`).
- Omit `xPos` when `0` and omit `yPos` when `0` in `dashboard_json` to prevent perpetual false diffs from `monitoringDashboardDiffSuppress`.
