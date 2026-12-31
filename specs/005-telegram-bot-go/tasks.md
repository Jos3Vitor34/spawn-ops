# Tasks: Standalone Go Telegram Command Bot

**Input**: Design documents from `/specs/005-telegram-bot-go/`

**Prerequisites**: Constitution `v2.0.0` (`.specify/memory/constitution.md`), `spec.md`, `plan.md`, `research.md`, `contracts/telegram-bot-webhook.md`, `quickstart.md`

**Tests**: Mandatory TDD per SpawnOps Constitution `v2.0.0` Principle V — write failing unit tests BEFORE implementing each package/module, and verify every Go (`go vet`, `golangci-lint`, `go test -race` `>= 85%` statement coverage, `govulncheck`), Python (`ruff`, `mypy --strict`, `pytest --cov-fail-under=85`, `pip-audit`), Terraform (`fmt`, `validate`, `test`), and repo security (`gitleaks`, `Trivy`, `CodeQL`) gate passes with zero errors.

**Organization**: Tasks follow dependency order across service packages, Terraform IaC, CI/CD, legacy n8n retirement, documentation, and live production cutover.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies on incomplete tasks)
- **[Story]**: Maps to User Story in `spec.md` (`US1`–`US4`)
- Every task includes exact repository file paths

---

## Phase 1: Setup & Module Scaffold

**Purpose**: Scaffold the independent Go module `services/telegram-bot-go/` (never adding a root `go.mod`) with matching linter and container security configuration.

- [X] T001 Create `services/telegram-bot-go/go.mod` (`module github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go`, `go 1.26.0`, zero external dependencies) and verify `go mod verify` succeeds in `services/telegram-bot-go/`
- [X] T002 [P] Create `services/telegram-bot-go/.golangci.yml` mirroring `services/collector-go/.golangci.yml` (including `forbidigo` rules forbidding `float32`/`float64`, `strconv.*Float`, `fmt.Print*`, stdlib `log.*`, and `slog.NewTextHandler`, with `goimports.local-prefixes` set to `github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go`)
- [X] T003 [P] Create `services/telegram-bot-go/.dockerignore` and digest-pinned multi-stage `services/telegram-bot-go/Dockerfile` (`golang:1.27@sha256:...` → `gcr.io/distroless/static-debian12@sha256:...`, `CGO_ENABLED=0`, `-trimpath -buildvcs=false -ldflags="-s -w"`, `USER 10001:10001`, `PORT=8080`, `ENTRYPOINT ["/telegram-bot"]`) matching the exact base image digests in `services/collector-go/Dockerfile`

---

## Phase 2: Foundational Domain Packages (TDD — Write Failing Tests First)

**Purpose**: Build and verify the core pure-Go packages (`config`, `dedup`, `command`, `format`) that all user stories rely on.

**⚠️ CRITICAL**: Every implementation task below MUST be preceded by its failing test task.

- [X] T004 [P] [US3] Write failing unit tests in `services/telegram-bot-go/internal/config/config_test.go` covering `contracts/telegram-bot-webhook.md` §4: valid config + defaults (`PORT=8080`, `20s`/`15s`/`5s`, `15m`, `1000`), missing/empty/whitespace-padded `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET` (`< 32` chars or invalid charset outside `[A-Za-z0-9_-]`), `OPERATOR_API_TOKEN` (`< 32` chars or whitespace), non-numeric/placeholder `TELEGRAM_OWNER_CHAT_ID`, negative group chat ID acceptance, `http://` `ANALYTICS_BASE_URL` rejected by default and allowed only with `ALLOW_INSECURE_ANALYTICS_URL=true`, trailing `/` stripping, and out-of-range durations/limits; confirm `go test ./internal/config` fails
- [X] T005 [US3] Implement fail-closed config loader and validator in `services/telegram-bot-go/internal/config/config.go` (never including secret values in error messages) and verify `go test -race ./internal/config` passes
- [X] T006 [P] [US3] Write failing unit tests in `services/telegram-bot-go/internal/dedup/dedup_test.go` covering first-seen vs duplicate `update_id`, rejection of `update_id <= 0`, TTL expiration using an injected clock, bounded `maxEntries` eviction (expired entries first, then oldest), and concurrent race safety under `go test -race`; confirm failure before implementation
- [X] T007 [US3] Implement mutex-protected bounded TTL cache in `services/telegram-bot-go/internal/dedup/dedup.go` per `research.md` R-002 and verify `go test -race ./internal/dedup` passes
- [X] T008 [P] [US1] Write failing unit tests in `services/telegram-bot-go/internal/command/parser_test.go` covering `contracts/telegram-bot-webhook.md` §2: `/price`, `/preco`, `/preço` (case-insensitive, `@BotUsername` suffix, whitespace collapse, 120-rune boundary, empty/overlong -> `usage`), `/watch` valid `steam`/`gog`/`epic` IDs, `BRL`/`USD` case normalization, `target_price_cents` (`0`, `7500`, `2147483647`, reject negative, float `75.00`, `2147483648`, wrong arg count, unsupported storefront `nuuvem`, invalid storefront external_id regex), and unrecognized text -> `usage`; confirm failure before implementation
- [X] T009 [US1] Implement command parser in `services/telegram-bot-go/internal/command/parser.go` using pure `int64` parsing (zero floats) and verify `go test -race ./internal/command` passes
- [X] T010 [P] [US1] Write failing unit tests in `services/telegram-bot-go/internal/format/format_test.go` covering `contracts/telegram-bot-webhook.md` §3: `FormatCents` for `BRL`/`USD` (`0`, `5`, `99`, `7500`, `123456`, `100000000`), `/price` formatting (separate `BRL`/`USD` sections never mixed, top 5 cap per currency, invalid offer filtering, discount suffix, `⭐ tracked`, `🏆 beats historical low`, degraded storefront list, `(cached result)`, `No offers found.`, `429` with/without `Retry-After`, timeout, `5xx`/error), `/watch` formatting (`201` Registered, `200` Updated, `401`/`403`, `422`, timeout, `5xx`), HTML escaping (`&`, `<`, `>`, preserving GOG URL underscores intact), and safe truncation under `4096` chars without splitting HTML entities; confirm failure before implementation
- [X] T011 [US1] Implement integer-only reply formatters and HTML escaper in `services/telegram-bot-go/internal/format/format.go` per `contracts/telegram-bot-webhook.md` §3 and verify `go test -race ./internal/format` passes

**Checkpoint**: All foundational domain packages pass `go test -race` with zero floats and exact parity against the retired n8n command bot.

---

## Phase 3: Upstream HTTP Clients — `analytics-py` & Telegram Bot API (TDD)

**Purpose**: Implement hardened, timeout-bounded, redirect-disabled HTTP clients for `analytics-py` and Telegram `sendMessage` with strict token/URL redaction.

- [X] T012 [P] [US1] Write failing unit tests in `services/telegram-bot-go/internal/analytics/client_test.go` using `httptest.NewServer` covering `ComparePrices` (`GET /api/v1/prices/compare?q=...`, `X-Cloud-Trace-Context` forwarding, `200` decode, `429` `Retry-After` header & body fallback, `5xx`, invalid JSON, `1 MiB` response cap, redirect rejection, timeout -> typed timeout error, zero retries) and `RegisterWatch` (`POST /api/v1/catalog/watch`, `Authorization: Bearer <token>`, `201`/`200`/`401`/`422`/`500`, timeout, zero retries); confirm failure before implementation
- [X] T013 [US1] Implement `services/telegram-bot-go/internal/analytics/client.go` per `contracts/telegram-bot-webhook.md` §2 and `research.md` R-004 and verify `go test -race ./internal/analytics` passes
- [X] T014 [P] [US2] Write failing unit tests in `services/telegram-bot-go/internal/telegram/client_test.go` using `httptest.NewServer` covering `SendMessage` (`POST /bot<TOKEN>/sendMessage`, JSON body with `chat_id`, `text`, `parse_mode: "HTML"`, `disable_web_page_preview: true`, `200 {"ok":true}` success, `200 {"ok":false}` error, non-2xx HTTP error, network/timeout error, redirect rejection, and explicit assertion that returned error strings NEVER contain `TELEGRAM_BOT_TOKEN` or `/bot<TOKEN>`); confirm failure before implementation
- [X] T015 [US2] Implement `services/telegram-bot-go/internal/telegram/client.go` with strict URL/token redaction on every error path and verify `go test -race ./internal/telegram` passes

**Checkpoint**: Both upstream clients are verified with `httptest` and zero token-leakage guarantees.

---

## Phase 4: HTTP Webhook Server, Logging & Entrypoint (TDD)

**Purpose**: Wire `/healthz`, `/health`, and `/webhook/telegram` with Layer 1/Layer 2 security, synchronous execution under `cpu_idle = true`, Cloud Logging JSON `slog`, dedicated `5s` reply budget, and graceful `SIGTERM` shutdown.

- [X] T016 [US3] Write failing unit tests in `services/telegram-bot-go/internal/httpserver/handler_test.go` covering:
  - `GET /healthz` and `GET /health` -> `200 {"status":"ok"}`
  - Missing or wrong `X-Telegram-Bot-Api-Secret-Token` -> `403 {"error":"forbidden"}` with zero downstream calls
  - Oversized body (`> 1 MiB`) -> `413` and malformed JSON -> `400`
  - Non-owner `chat.id` and update without `message` -> `200 {"ok":true}` with zero dedup writes, zero API calls, zero Telegram calls
  - Duplicate `update_id` and `update_id <= 0` -> `200 {"ok":true}` with zero duplicate API or Telegram calls
  - End-to-end owner `/price`, `/preco`, `/watch`, and usage flows asserting Telegram `sendMessage` completes **before** HTTP `200 {"ok":true}` is written
  - `analytics-py` timeout (`20s`) still delivers sanitized timeout reply using the dedicated `5s` `sendMessage` budget and returns `200 {"ok":true}`
  - Telegram `sendMessage` failure still returns `200 {"ok":true}` and logs a sanitized warning without leaking `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, or `OPERATOR_API_TOKEN`
  - `TestRequestDataCannotForgeLogEntries` (matching `collector-go`) asserting crafted newlines/JSON in message text or headers cannot forge a second JSON log record or leak secrets
  Confirm `go test ./internal/httpserver` fails before implementation
- [X] T017 [US3] Implement `services/telegram-bot-go/internal/httpserver/handler.go` (including `NewLogger` matching `collector-go` Cloud Logging JSON format, `trace_id` extraction/generation, SHA-256 constant-time secret comparison, owner gate, dedup, synchronous command execution, and dedicated `5s` reply context) and verify `go test -race ./internal/httpserver` passes
- [X] T018 [US1] Write failing tests in `services/telegram-bot-go/cmd/telegram-bot/main_test.go` and implement `services/telegram-bot-go/cmd/telegram-bot/main.go` (fail-closed config load, server construction, `ReadHeaderTimeout`, graceful `SIGTERM`/`SIGINT` shutdown)
- [X] T019 [US1] Run full local Go verification in `services/telegram-bot-go/`: `go mod verify`, `go vet ./...`, `golangci-lint run`, `go test -race -count=1 -covermode=atomic -coverprofile=coverage.out ./...` (assert `>= 85%` total statement coverage), and `govulncheck ./...`

**Checkpoint**: `services/telegram-bot-go/` passes all Go quality, coverage, race, lint, and vulnerability gates.

---

## Phase 5: Infrastructure as Code & Cloud Monitoring (Terraform TDD)

**Purpose**: Provision `telegram-bot-go`, its 2 new secrets, least-privilege `sa-telegram-bot`, and Cloud Monitoring coverage across all 4 Cloud Run services declaratively in `infra/terraform/`.

- [X] T020 [P] [US4] Update `infra/terraform/modules/storage-secrets/main.tf` and `outputs.tf` to add `TELEGRAM_BOT_TOKEN` and `TELEGRAM_WEBHOOK_SECRET` secret shells and export `telegram_bot_token_secret_id` and `telegram_webhook_secret_secret_id`
- [X] T021 [P] [US4] Update `infra/terraform/modules/iam-wif/variables.tf`, `main.tf`, and `outputs.tf` to create `sa-telegram-bot`, grant `roles/secretmanager.secretAccessor` strictly on `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, and `OPERATOR_API_TOKEN`, grant `sa-github-deploy` `roles/iam.serviceAccountUser` on `sa-telegram-bot`, and export `telegram_bot_sa_email`
- [X] T022 [US4] Write failing offline Terraform tests in `infra/terraform/modules/cloud-run/tests/telegram_bot.tftest.hcl` (`mock_provider "google" {}`) asserting `telegram-bot-go` has `min_instance_count = 0`, `max_instance_count = 1`, `max_instance_request_concurrency = 8`, `timeout = "35s"`, `cpu_idle = true`, `memory = "256Mi"`, `ingress = "INGRESS_TRAFFIC_ALL"`, `allUsers` invoker, `sa-github-deploy` `roles/run.developer`, `ANALYTICS_BASE_URL` wired to `analytics.uri`, `TELEGRAM_OWNER_CHAT_ID` validation rejecting placeholders/non-numeric strings (`expect_failures`), and all 3 secrets bound via `secret_key_ref`; confirm `terraform -chdir=infra/terraform/modules/cloud-run test` fails
- [X] T023 [US4] Implement `google_cloud_run_v2_service.telegram_bot`, `google_cloud_run_v2_service_iam_member.telegram_bot_public`, `github_deploy_developer` entry for `telegram_bot`, validated variables (`telegram_bot_sa_email`, `telegram_bot_token_secret_id`, `telegram_webhook_secret_secret_id`, `telegram_owner_chat_id`), and outputs (`telegram_bot_uri`, `telegram_bot_service_name`) in `infra/terraform/modules/cloud-run/{variables.tf,main.tf,outputs.tf}`, and verify `terraform -chdir=infra/terraform/modules/cloud-run test` passes
- [X] T024 [US4] Wire `telegram-bot-go` into `infra/terraform/environments/prod/{variables.tf,main.tf,outputs.tf}`: expose validated `telegram_owner_chat_id` (supplied via gitignored `*.auto.tfvars`), pass new secret/SA inputs between modules, add `module.cloud_run.telegram_bot_service_name` to `module.monitoring.cloud_run_service_names` (4 services total), export `telegram_bot_uri` and `telegram_bot_service_name`, and update bootstrap comments in `environments/prod/main.tf`
- [X] T025 [US4] Run `terraform fmt -check -recursive`, `terraform validate` on all modules and `environments/prod`, and `terraform test` on `modules/cloud-run` and `modules/monitoring` (confirming monitoring tests pass with 4 Cloud Run services)

**Checkpoint**: All Terraform modules, tests, and production wiring pass offline validation with zero drift or static credentials.

---

## Phase 6: CI, CodeQL, Dependabot & Deploy Pipeline

**Purpose**: Ensure every GitHub Actions workflow and Dependabot rule covers `services/telegram-bot-go/` at the same security and coverage bar as `services/collector-go/`.

- [X] T026 [P] [US4] Update `.github/workflows/ci.yml` to run `go mod verify`, `go vet`, `golangci-lint`, `go test -race` (`GO_COVERAGE_MIN=85`), and `govulncheck` for both `services/collector-go` and `services/telegram-bot-go` (via matrix or dedicated job) and require both in `ci-success`
- [X] T027 [P] [US4] Update `.github/workflows/codeql.yml` to cache `services/*/go.*` (covering `services/collector-go/go.mod`+`go.sum` and zero-dependency `services/telegram-bot-go/go.mod`, which has no `go.sum`) and add an explicit `Build telegram-bot-go` (`go build ./...` in `services/telegram-bot-go`) step
- [X] T028 [P] [US4] Update `.github/dependabot.yml` to add monthly `gomod` and `docker` entries for `/services/telegram-bot-go` (`commit-message.prefix: "chore(telegram-bot-go)"`)
- [X] T029 [US4] Update `.github/workflows/deploy.yml` to build the 3rd image (`services/telegram-bot-go`), scan it with `trivy image` (`HIGH,CRITICAL`, blocking before push), push to Artifact Registry, deploy `telegram-bot-go` (`--min-instances 0 --max-instances 1 --concurrency 8`) after `analytics-py`, include `telegram-bot-go` in the scale-to-zero guardrail check, and verify Ready + `/health` `{"status":"ok"}` smoke check

**Checkpoint**: CI/CD, CodeQL, Dependabot, and `deploy.yml` enforce all Constitution `v2.0.0` gates across all 3 custom images and both Go modules.

---

## Phase 7: Retire Legacy n8n Command Bot & Update Bilingual Docs

**Purpose**: Remove the superseded n8n bot workflow from git and synchronize all EN/PT-BR documentation, local dev config, and Builder notes.

- [X] T030 [US4] Delete `workflows/n8n/telegram-command-bot.json` and prune its bot-specific test cases/constants from `services/analytics-py/tests/unit/test_n8n_workflows.py` while keeping 100% of `deal-alert-dispatcher.json` structural, OIDC, formatting, and ack-check tests intact; run `uv run --frozen ruff check .`, `ruff format --check .`, `mypy --strict .`, and `pytest --cov --cov-fail-under=85` in `services/analytics-py/` to confirm zero regressions
- [X] T031 [P] [US4] Update `.env.example` and `CLAUDE.md` (preserving any existing user edits in `CLAUDE.md` cleanly) to document `services/telegram-bot-go/`, its environment variables, Go module conventions, and Constitution `v2.0.0`
- [X] T032 [P] [US4] Update bilingual documentation in EN/PT-BR parity: `README.md`, `README.pt-BR.md`, `docs/architecture.md`, `docs/architecture.pt-BR.md`, `docs/deployment.md`, `docs/deployment.pt-BR.md`, `docs/n8n.md`, `docs/n8n.pt-BR.md` — reflecting the 4-service Cloud Run architecture (`telegram-bot-go` for interactive commands, `n8n` for `deal-alert-dispatcher` only), `TELEGRAM_BOT_TOKEN` / `TELEGRAM_WEBHOOK_SECRET` bootstrap, `telegram_owner_chat_id` in `*.auto.tfvars`, `setWebhook` cutover & rollback commands, and removal of `spawnops_telegram_dedup`

**Checkpoint**: Repository has a single source of truth for interactive Telegram commands and 100% EN/PT-BR doc parity.

---

## Phase 8: Full Pre-Merge Verification & Live Production Cutover

**Purpose**: Verify all local/CI security gates, deploy to production, execute zero-downtime `setWebhook` cutover, confirm `< 30 s` cold-start SLA (`SC-001`), and retire the legacy n8n workflow in production.

- [X] T033 Run complete local verification across the monorepo: both Go modules (`go vet`, `golangci-lint`, `go test -race` >= 85%, `govulncheck`), Python (`ruff`, `mypy --strict`, `pytest --cov-fail-under=85`, `pip-audit`), Terraform (`fmt`, `validate`, `test`), `docker build` + `trivy image` on `services/telegram-bot-go`, `gitleaks`, and `trivy fs`
- [X] T034 [Operator — Live Prod] Follow `specs/005-telegram-bot-go/quickstart.md` §2–§5 in strict Terraform-first order:
  1. **Before merging the Feature `005` PR**: set `telegram_owner_chat_id` (your private chat ID) in gitignored `*.auto.tfvars`, apply Terraform `-target=module.storage_secrets -target=module.iam_wif`, populate `TELEGRAM_BOT_TOKEN` and `TELEGRAM_WEBHOOK_SECRET` in Secret Manager (destroying any superseded versions if rotating), and run the full `terraform apply` (confirming 4 services in `monitoring` and `No changes` drift; `deploy.yml` will fail if `telegram-bot-go` and `sa-telegram-bot` do not exist yet).
  2. **Merge & deploy**: merge the Feature `005` PR to `main` and wait for CI, CodeQL, and `deploy.yml` to build, scan, deploy `telegram-bot-go`, and pass the `/health` smoke check.
  3. **Cutover, verify & clean up**: switch Telegram's webhook via `setWebhook` to `<telegram_bot_uri>/webhook/telegram`, verify `getWebhookInfo`, test cold-start `/price` (`<= 30 s`), warm `/preco`, `/watch`, invalid command, and `403` without header, then deactivate/delete the legacy n8n bot workflow and `spawnops_telegram_dedup` Data Table in the n8n UI.

---

## Dependencies & Execution Order

- **Constitution Prerequisite**: Merge Constitution `v2.0.0` amendment PR (`5238e34` only) before merging the Feature `005` implementation PR.
- **Phase 1 → Phase 2 → Phase 3 → Phase 4**: Strictly sequential per TDD boundaries (`config`/`dedup`/`command`/`format` tests in Phase 2 can run in parallel `[P]`; `analytics` and `telegram` clients in Phase 3 can run in parallel `[P]`).
- **Phase 5 (Terraform) & Phase 6 (CI/CD)**: Can start once `services/telegram-bot-go/` compiles (after Phase 4), though `storage-secrets` (`T020`) and `iam-wif` (`T021`) are independent `[P]`.
- **Phase 7 (Retire n8n bot & Docs)**: Execute after Phase 4 passes so git never lacks a working Telegram command bot implementation.
- **Phase 8 (Bootstrap, Merge & Cutover)**: Execute `T034` step 1 (Terraform bootstrap + secret versions) **before** merging the Feature `005` PR so `deploy.yml` can deploy `telegram-bot-go`; execute `T034` step 3 (`setWebhook` cutover and n8n cleanup) only after CI, CodeQL, and `deploy.yml` finish green on `main`.
