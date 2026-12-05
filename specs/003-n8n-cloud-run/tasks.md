# Tasks: Serverless n8n Hosting on Cloud Run

**Input**: Design documents from `/specs/003-n8n-cloud-run/`

**Prerequisites**: `plan.md`, `spec.md`, `research.md`, `contracts/n8n-webhooks.md`, `quickstart.md`

**Tests**: Mandatory TDD per SpawnOps Constitution Principle V — write failing unit/contract tests in `services/analytics-py/tests/unit/test_n8n_workflows.py` BEFORE modifying either n8n workflow JSON, and run `terraform fmt -check` + `terraform validate` after every Terraform phase.

**Organization**: Tasks are grouped by user story (`US1`–`US4`) to enable independent implementation and verification.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies on incomplete tasks)
- **[Story]**: Maps to User Story in `spec.md` (`US1`, `US2`, `US3`, `US4`)
- Every task includes exact repository file paths

---

## Phase 1: Setup & Baseline Verification

**Purpose**: Confirm the existing Terraform modules and Python/n8n test suite pass cleanly on branch `003-n8n-cloud-run` before making changes.

- [X] T001 Verify baseline Terraform formatting and validation across all directories under `infra/terraform/modules/` and `infra/terraform/environments/prod/`
- [X] T002 [P] Verify baseline Python linting, type checks, and n8n workflow unit tests pass via `uv run --frozen pytest tests/unit/test_n8n_workflows.py` in `services/analytics-py/`

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Provision the GCP Secret Manager secret shells and least-privilege `sa-n8n` runtime identity required before the n8n Cloud Run service can be declared.

**⚠️ CRITICAL**: Complete this phase before starting User Story 1.

- [X] T003 Add `N8N_DB_PASSWORD` and `N8N_ENCRYPTION_KEY` secret shells to `local.secret_ids` in `infra/terraform/modules/storage-secrets/main.tf` (values added out-of-band, never in Terraform state per Constitution Principle IV)
- [X] T004 Export `n8n_db_password_secret_id` and `n8n_encryption_key_secret_id` outputs in `infra/terraform/modules/storage-secrets/outputs.tf`
- [X] T005 [P] Add `n8n_db_password_secret_id` and `n8n_encryption_key_secret_id` input variables in `infra/terraform/modules/iam-wif/variables.tf`
- [X] T006 Add dedicated `n8n` (`account_id = "sa-n8n"`) service account to `local.service_accounts` and `google_secret_manager_secret_iam_member.n8n_runtime` (`roles/secretmanager.secretAccessor` strictly on `N8N_DB_PASSWORD` and `N8N_ENCRYPTION_KEY`, zero access to other secrets/buckets/Pub/Sub) in `infra/terraform/modules/iam-wif/main.tf`, and export `n8n_sa_email` in `infra/terraform/modules/iam-wif/outputs.tf`

**Checkpoint**: Secret shells and least-privilege `sa-n8n` identity are ready for Cloud Run wiring.

---

## Phase 3: User Story 1 - Scale-to-Zero n8n Cloud Service with Persistent State (Priority: P1) 🎯 MVP

**Goal**: Declare the scale-to-zero `n8n` Cloud Run v2 service backed by Neon PostgreSQL over TLS and Secret Manager, with deterministic public HTTPS `N8N_WEBHOOK_URL` and `/healthz/readiness` startup probe.

**Independent Test**: `terraform fmt -check -recursive` and `terraform validate` pass across all modules and `environments/prod`; after production bootstrap (`quickstart.md` Scenario B), `GET <n8n_uri>/healthz/readiness` responds `200` over HTTPS and persists workflows/credentials across scale-to-zero cycles.

- [X] T007 [US1] Add `n8n_sa_email`, `n8n_image` (pinned default e.g. `docker.io/n8nio/n8n:1.100.1` with validation rejecting `:latest` or untagged images per `research.md` R-006), `n8n_url`, `n8n_host`, `n8n_db_host`, `n8n_db_port` (default `5432`), `n8n_db_name` (default `"n8n"`), `n8n_db_user`, `n8n_db_password_secret_id`, `n8n_encryption_key_secret_id`, and `n8n_request_timeout_seconds` (default `360`, validated `60..1800`) in `infra/terraform/modules/cloud-run/variables.tf`
- [X] T008 [US1] Declare `google_cloud_run_v2_service.n8n` (`min_instance_count = 0`, `max_instance_count = 1`, `cpu = "1"`, `memory = "1Gi"`, `cpu_idle = true`, `startup_cpu_boost = true`, `container_port = 5678`, `timeout = "${var.n8n_request_timeout_seconds}s"`, `ingress = "INGRESS_TRAFFIC_ALL"`, HTTP `startup_probe` on `/healthz/readiness`, Neon TLS Postgres env vars, Secret Manager refs for `DB_POSTGRESDB_PASSWORD` and `N8N_ENCRYPTION_KEY`, `N8N_WEBHOOK_URL`, `N8N_HOST`, `N8N_PROTOCOL = "https"`, `N8N_PROXY_HOPS = "1"`, `GENERIC_TIMEZONE = "Etc/UTC"`, `N8N_LOG_FORMAT = "json"`, execution pruning env vars per `research.md` R-001/R-005) and `google_cloud_run_v2_service_iam_member.n8n_public` (`allUsers` invoker, without granting `sa-github-deploy` `run.developer` on `n8n`) in `infra/terraform/modules/cloud-run/main.tf`
- [X] T009 [US1] Export `n8n_service_name` and `n8n_uri` outputs in `infra/terraform/modules/cloud-run/outputs.tf`
- [X] T010 [US1] Wire `local.n8n_host` (`n8n-${data.google_project.this.number}.${var.region}.run.app`), `local.n8n_url` (`https://${local.n8n_host}`), n8n secrets, `sa-n8n`, and Cloud Run inputs in `infra/terraform/environments/prod/main.tf`, add `n8n_image`, `n8n_db_host`, `n8n_db_user`, `n8n_db_name`, and `n8n_request_timeout_seconds` variables in `infra/terraform/environments/prod/variables.tf`, and export `n8n_uri` and `n8n_dispatcher_webhook_url` in `infra/terraform/environments/prod/outputs.tf`
- [X] T011 [US1] Run `terraform fmt -check -recursive` and `terraform validate` across all modules and `infra/terraform/environments/prod/` to verify US1 IaC

**Checkpoint**: User Story 1 IaC is complete and validated.

---

## Phase 4: User Story 2 - Cloud-Scheduled Alert Dispatch to Discord and Telegram (Priority: P1)

**Goal**: Replace the internal 30-minute timer in `deal-alert-dispatcher.json` with a synchronous OIDC-authenticated HTTP POST webhook triggered every 30 minutes by GCP Cloud Scheduler, keeping full CPU allocated until all Discord and Telegram deliveries are acknowledged.

**Independent Test**: All dispatcher tests in `services/analytics-py/tests/unit/test_n8n_workflows.py` pass (confirming OIDC claim verification, HTTP 401 fail-closed rejection, empty-batch HTTP 200, post-loop HTTP 200, and intact integer-cent / Telegram `ok === true` / sanitized-error rules) and `terraform validate` passes on the scheduler module.

### Tests for User Story 2 (TDD — Write First, Confirm Failure) ⚠️

- [X] T012 [US2] Update `services/analytics-py/tests/unit/test_n8n_workflows.py` to test the new `deal-alert-dispatcher.json` contract (`contracts/n8n-webhooks.md` §1): `Webhook` trigger (`POST`, path `spawnops-dispatch-alerts`, `responseMode: "responseNode"`), `Workflow configuration` containing `expected_oidc_audience` and `expected_scheduler_sa_email` placeholders (no hardcoded secrets), Node.js JS tests for bearer token extraction (missing/malformed/non-Bearer rejected) and Google `tokeninfo` claim verification (`iss`, `aud`, `email`, `email_verified`, placeholder values rejected, fail-closed HTTP `401` before `Fetch pending alerts`), empty-batch HTTP `200` path, and post-loop `Respond to Webhook` HTTP `200` wiring; run `pytest` and confirm new tests FAIL

### Implementation for User Story 2

- [X] T013 [US2] Update `workflows/n8n/deal-alert-dispatcher.json` per `contracts/n8n-webhooks.md` §1: replace `Every 30 minutes` (`scheduleTrigger`) with `Dispatcher webhook` (`n8n-nodes-base.webhook`, `POST`, path `spawnops-dispatch-alerts`, `responseMode: "responseNode"`), add `expected_oidc_audience` and `expected_scheduler_sa_email` placeholders to `Workflow configuration`, add `Extract bearer token` → `Verify Google OIDC token` (`https://oauth2.googleapis.com/tokeninfo`) → `Validate OIDC claims` → `Authorized scheduler?` (false branch → `Respond 401 Unauthorized` with zero downstream calls; true branch → `Fetch pending alerts`), handle empty pending-alert lists cleanly into `Respond 200 OK`, and wire `Loop over deliveries` done output (`index 0`) to `Respond 200 OK` while preserving all existing delivery, formatting, pacing, and verification nodes
- [X] T014 [P] [US2] Add `n8n_uri` (validated `https://`), `n8n_dispatch_schedule` (default `"*/30 * * * *"`), and `n8n_dispatch_timeout_seconds` (default `300`, validated `60..1770`) variables in `infra/terraform/modules/scheduler/variables.tf`
- [X] T015 [US2] Declare `google_cloud_scheduler_job.n8n_dispatch_alerts` (`POST ${var.n8n_uri}/webhook/spawnops-dispatch-alerts`, `attempt_deadline = "${var.n8n_dispatch_timeout_seconds + 30}s"`, default 0 retries without explicit `retry_config` block, `oidc_token` with `service_account_email = var.scheduler_sa_email` and `audience = var.n8n_uri`) in `infra/terraform/modules/scheduler/main.tf`, export `n8n_dispatch_attempt_deadline` in `infra/terraform/modules/scheduler/outputs.tf`, and wire `n8n_uri` + `n8n_dispatch_schedule` in `infra/terraform/environments/prod/main.tf` and `infra/terraform/environments/prod/variables.tf`
- [X] T016 [US2] Run `uv run --frozen pytest tests/unit/test_n8n_workflows.py` in `services/analytics-py/` and `terraform validate` in `infra/terraform/` to verify US2 passes end-to-end

**Checkpoint**: User Story 2 (Cloud Scheduler OIDC + synchronous dispatcher webhook) is complete and verified.

---

## Phase 5: User Story 3 - Interactive Telegram Price Lookup & Watch Commands in the Cloud (Priority: P2)

**Goal**: Adapt `telegram-command-bot.json` from `telegramTrigger` to a synchronous `Webhook` node protected by `X-Telegram-Bot-Api-Secret-Token` Header Auth + numeric `owner_chat_id` gate, holding the HTTP response open until `Send reply` completes so Cloud Run `cpu_idle = true` never throttles `/price`, `/preco`, or `/watch`.

**Independent Test**: All Telegram bot tests in `services/analytics-py/tests/unit/test_n8n_workflows.py` pass, verifying `headerAuth` credential wiring (`SpawnOps Telegram webhook secret`), `responseMode: "responseNode"`, `$json.body.message` payload parsing, non-owner immediate HTTP `200` with zero side effects, and owner reply followed by HTTP `200`.

### Tests for User Story 3 (TDD — Write First, Confirm Failure) ⚠️

- [X] T017 [US3] Update `services/analytics-py/tests/unit/test_n8n_workflows.py` to test the new `telegram-command-bot.json` contract (`contracts/n8n-webhooks.md` §2): `Webhook` trigger (`POST`, path `spawnops-telegram-bot`, `authentication: "headerAuth"`, credential `SpawnOps Telegram webhook secret`, `responseMode: "responseNode"`), `Owner chat only` and `Parse command` accepting webhook-wrapped `$json.body.message` payloads, non-owner false branch routing directly to `Respond 200 OK` with zero API/Telegram calls, and `Send reply` routing to `Respond 200 OK`; run `pytest` and confirm new tests FAIL

### Implementation for User Story 3

- [X] T018 [US3] Update `workflows/n8n/telegram-command-bot.json` per `contracts/n8n-webhooks.md` §2: replace `Telegram command trigger` (`telegramTrigger`) with `Telegram webhook` (`n8n-nodes-base.webhook`, `POST`, path `spawnops-telegram-bot`, `authentication: "headerAuth"`, credential `SpawnOps Telegram webhook secret`, `responseMode: "responseNode"`), update `Owner chat only` and `Parse command` to read `($json.body?.message ?? $json.message)`, connect both `Owner chat only` false output and `Send reply` output to `Respond 200 OK` (`n8n-nodes-base.respondToWebhook`, HTTP `200`, `{"ok": true}`), and update `Setup notes` sticky note
- [X] T019 [US3] Run `uv run --frozen pytest tests/unit/test_n8n_workflows.py` in `services/analytics-py/` to confirm all Telegram bot and dispatcher tests pass

**Checkpoint**: User Story 3 is complete and verified.

---

## Phase 6: User Story 4 - Declarative Infrastructure, Automated Verification & Bilingual Operations Docs (Priority: P3)

**Goal**: Keep English and Brazilian Portuguese documentation in full parity, covering Cloud Run n8n bootstrap, Neon `n8n` DB, Secret Manager secrets, Cloud Scheduler OIDC verification, Telegram `setWebhook` registration, and live cold-start smoke tests.

**Independent Test**: All updated EN and PT-BR documentation pairs have full content parity, accurate links, and zero hardcoded secrets.

- [X] T020 [P] [US4] Update `docs/n8n.md` and `docs/n8n.pt-BR.md` in parity to document Cloud Run hosting, `SpawnOps Telegram webhook secret` credential, `expected_oidc_audience` / `expected_scheduler_sa_email` config fields, one-time Telegram `setWebhook` registration, and cold-start / unauthorized smoke tests
- [X] T021 [P] [US4] Update `docs/deployment.md` and `docs/deployment.pt-BR.md` in parity to document creating the dedicated `n8n` database in Neon (direct host, gitignored `n8n.auto.tfvars`), populating `N8N_DB_PASSWORD` and `N8N_ENCRYPTION_KEY` in Secret Manager (warning never to rotate `N8N_ENCRYPTION_KEY`), bootstrapping the owner account privately via `gcloud run services proxy` before enabling `n8n_public`, and verifying `GET <n8n_uri>/healthz/readiness`
- [X] T022 [P] [US4] Update `docs/architecture.md` and `docs/architecture.pt-BR.md` in parity to include the scale-to-zero `n8n` Cloud Run service (`min=0, max=1`, `cpu_idle=true`, Neon `n8n` DB) and the `n8n-dispatch-alerts` OIDC Cloud Scheduler job
- [X] T023 [P] [US4] Update `README.md` and `README.pt-BR.md` in parity to reflect serverless n8n on Cloud Run in the architecture overview and monthly FinOps cost breakdown

**Checkpoint**: Bilingual documentation is complete and synchronized.

---

## Phase 7: Polish & Full Pre-Merge Quality / Security Gates

**Purpose**: Run every repository CI gate locally and verify full Constitution v1.2.0 compliance before handoff/PR.

- [X] T023b [US1] Harden `infra/terraform/modules/cloud-run/main.tf` and `infra/terraform/environments/prod/` per `research.md` R-005: add `N8N_BLOCK_ENV_ACCESS_IN_NODE = "true"`, `N8N_DIAGNOSTICS_ENABLED = "false"`, and `N8N_VERSION_NOTIFICATIONS_ENABLED = "false"` to `google_cloud_run_v2_service.n8n`, and add a Terraform cross-check ensuring the n8n Cloud Run request timeout (`n8n_request_timeout_seconds`, effective default `360`) is `>=` the Cloud Scheduler `n8n-dispatch-alerts` `attempt_deadline` (`330s` / `n8n_dispatch_timeout_seconds + 30`)
- [X] T024 Run full Terraform formatting and validation (`terraform fmt -check -recursive` and `terraform validate` on all modules and `environments/prod`) in `infra/terraform/`
- [X] T025 [P] Run full Python quality and coverage gates (`uv run --frozen ruff check .`, `uv run --frozen ruff format --check .`, `uv run --frozen mypy --strict .`, `uv run --frozen pytest --cov --cov-fail-under=85`) in `services/analytics-py/`
- [X] T026 [P] Run repository security scans (`gitleaks` and `Trivy` filesystem scan for `vuln,secret,misconfig` at `HIGH,CRITICAL`, if installed locally) and verify zero hardcoded secrets or IaC misconfigurations across all modified files
- [X] T027 Review final `git diff` against SpawnOps Constitution v1.2.0 Principles I–VI and `specs/003-n8n-cloud-run/quickstart.md` Scenarios A–D, ensuring no unintended files or Terraform state artifacts are tracked

---

## Dependencies & Execution Order

### Phase Dependencies

- **Phase 1 (Setup)**: Starts immediately.
- **Phase 2 (Foundational)**: Depends on Phase 1 — **BLOCKS** Phase 3 (`US1`).
- **Phase 3 (`US1` — Cloud Run n8n + Neon)**: Depends on Phase 2.
- **Phase 4 (`US2` — Scheduler OIDC + Dispatcher Webhook)**: `T012`–`T013` (workflow TDD + JSON) can start in parallel with Phase 3; `T014`–`T015` (Scheduler Terraform) depend on `T009` (`n8n_uri` output).
- **Phase 5 (`US3` — Telegram Command Bot Webhook)**: `T017`–`T019` can run after `T013` (same test file `test_n8n_workflows.py`) or independently once Phase 1 finishes.
- **Phase 6 (`US4` — Bilingual Docs)**: Depends on Phases 3–5 being finalized so URLs, secret names, and node names match implementation exactly; all 4 doc pairs (`T020`–`T023`) can run in parallel.
- **Phase 7 (Polish & Gates)**: Depends on Phases 2–6 completion.

### Parallel Opportunities

- `T001` and `T002` (baseline checks) can run in parallel.
- `T003`–`T004` (`storage-secrets`) and `T005` (`iam-wif/variables.tf`) can run in parallel.
- `T014` (`scheduler/variables.tf`) can run in parallel with `T013` (`deal-alert-dispatcher.json`).
- `T020`, `T021`, `T022`, and `T023` (bilingual docs) can all run in parallel.
- `T024`, `T025`, and `T026` (final verification gates) can run in parallel.

### Suggested MVP Scope

- **MVP (US1 + US2)**: Completing Phases 1–4 delivers the scale-to-zero Cloud Run n8n service with Neon persistence and 24/7 OIDC-authenticated 30-minute Discord/Telegram alerts.
- **Full Feature (US1–US4)**: Adding Phases 5–7 enables the interactive Telegram `/price` & `/watch` bot on Cloud Run and updates all bilingual runbooks and CI gates.
