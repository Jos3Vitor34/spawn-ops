# Feature Specification: Standalone Go Telegram Command Bot

**Feature Branch**: `005-telegram-bot-go`

**Created**: 2026-12-31

**Status**: Draft

**Constitution Version**: `v2.0.0`

**Input**: Replace the n8n-hosted interactive Telegram command bot (`workflows/n8n/telegram-command-bot.json`) with a dedicated, scale-to-zero Go Cloud Run service (`services/telegram-bot-go/`) before `v1.0.0`, so owner `/price`, `/preco`, and `/watch` commands meet the 30-second cold-start SLA (`003 SC-002`) while leaving `n8n` dedicated to the 6-hourly `deal-alert-dispatcher.json` workflow.

## Background & Production Evidence

Production telemetry collected between `2026-12-28` and `2026-12-31` showed that hosting the interactive Telegram bot on n8n Cloud Run structurally breaches Feature `003` `SC-002` (reply within 30 seconds from zero running instances):

- **Production n8n cold-start time** (`2026-12-28`–`2026-12-31`, `n = 25`): median **105.5 s** (range **41.6–127.3 s**).
- **Execution-environment benchmark** (`2026-12-31`, temporary test service subsequently deleted, median time to readiness): `gen1` **74.8 s** (`n = 8`), `gen2` **66.3 s** (`n = 8`, two boots exceeding **160 s**), default/unspecified **81.9 s** (`n = 4`). Changing the Cloud Run execution environment does not solve the latency floor.
- **Go + `analytics-py` production baselines**: `collector-go` boots in median **1.3 s** (max **5.8 s**, `n = 52`); `GET /api/v1/prices/compare` with HTTP `200` since `2026-12-10` completes in median **2.7 s** (max **13.4 s**, `n = 16`).

Moving interactive command handling to a dedicated Go binary (`services/telegram-bot-go/`) delivers estimated cold-start replies in **~5–20 seconds**, well inside both the 30-second SLA and Telegram's ~60-second webhook retry window, while eliminating concurrency contention on `n8n` (`N8N_CONCURRENCY_PRODUCTION_LIMIT=1`).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Fast Cold-Start Interactive Price Lookup (`/price`, `/preco`) (Priority: P1)

As the SpawnOps owner, I want to send `/price <game>` or `/preco <game>` (or `/preço <game>`) to my Telegram bot even when all services are scaled to zero and receive the currency-isolated top-5-per-currency comparison reply within 30 seconds, so that on-demand price checks feel responsive instead of taking ~2 minutes.

**Why this priority**: Restoring the `< 30 s` cold-start SLA (`003 SC-002`) for interactive price comparison is the core driver of this feature.

**Independent Test**: Send a signed `POST /webhook/telegram` update with `/price hades` (both against unit stubs and against a cold Cloud Run revision), verifying `GET /api/v1/prices/compare?q=hades` is called, the reply contains top 5 ranked offers per currency (`BRL` and `USD` never mixed, integer-cent formatting, badges, degraded notices, cache indicator, HTML-escaped text), and HTTP `200 {"ok":true}` is returned only after `sendMessage` completes.

**Acceptance Scenarios**:

1. **Given** `telegram-bot-go` is scaled to zero (`min_instance_count = 0`), **When** the owner sends `/price hades` (or `/preco hades` / `/preço hades` / `/price@MyBot hades`), **Then** the service cold-starts, validates the webhook secret and owner chat ID, calls `GET /api/v1/prices/compare?q=hades`, sends the formatted HTML-escaped reply via Telegram `sendMessage`, and returns HTTP `200 {"ok":true}` within **30 seconds**.
2. **Given** `analytics-py` returns offers in both `BRL` and `USD`, **When** the bot formats the reply, **Then** it lists up to 5 valid offers under `BRL` and up to 5 valid offers under `USD` separately using exact integer-cent string arithmetic (zero floats), including discount percentages, `⭐ tracked`, `🏆 beats historical low`, degraded storefront notices, `(cached result)` when `cache_hit == true`, and direct HTTPS links with `&`, `<`, `>` escaped for `parse_mode: "HTML"`.
3. **Given** `analytics-py` returns HTTP `429` with `Retry-After` (or `retry_after_seconds`), **When** the bot handles the response, **Then** it replies with a sanitized rate-limit notice containing the retry delay and returns HTTP `200 {"ok":true}`.
4. **Given** `analytics-py` times out (`> 20 s`), returns a `5xx`/non-2xx status, or encounters a network error, **When** the bot handles the failure, **Then** it uses its dedicated `5 s` reply budget to send a sanitized unavailability/timeout message (never echoing raw error bodies, internal URLs, or credentials) and returns HTTP `200 {"ok":true}`.

---

### User Story 2 - Interactive Watchlist Registration (`/watch`) & Usage Guidance (Priority: P1)

As the SpawnOps owner, I want to register or update monitored storefront listings via `/watch <storefront> <external_id> <BRL|USD> <target_price_cents>` and receive clear usage guidance on invalid commands without triggering unnecessary API calls.

**Why this priority**: Feature parity with the retired n8n bot is mandatory before cutover so no existing owner workflow regresses.

**Independent Test**: Send signed webhook updates for valid `/watch` (both `201` created and `200` updated), invalid `/watch` arguments, API `401`/`403`/`422`/`500`/timeout responses, and unrecognized commands, verifying exact request payloads, `Authorization: Bearer <OPERATOR_API_TOKEN>` header, integer-cent formatting, zero API calls on local validation failure, and sanitized replies.

**Acceptance Scenarios**:

1. **Given** the owner sends `/watch epic cyberpunk-2077 BRL 7500`, **When** the bot validates all four positional arguments locally (`storefront` in `steam|gog|epic`, storefront-specific `external_id` regex, `currency` in `BRL|USD`, `target_price_cents` integer `0..2147483647`), **Then** it sends `POST /api/v1/catalog/watch` with `Authorization: Bearer <OPERATOR_API_TOKEN>`, formats the `201` (`✅ Registered:`) or `200` (`✅ Updated:`) confirmation using integer-cent formatting, sends the HTML-escaped reply, and returns HTTP `200 {"ok":true}`.
2. **Given** the owner sends malformed `/watch` arguments (e.g., float price `75.00`, negative cents, unsupported storefront `nuuvem`, invalid Steam/GOG/Epic external ID, unsupported currency `EUR`, wrong argument count) or any unrecognized text, **When** the bot parses the message, **Then** it makes **zero** HTTP calls to `analytics-py`, replies with the concise usage hint, and returns HTTP `200 {"ok":true}`.
3. **Given** `analytics-py` returns `401`/`403`, `422`, `5xx`, or times out (`> 15 s`), **When** the bot formats the reply, **Then** it sends a sanitized error message without leaking the operator token or raw API response body and returns HTTP `200 {"ok":true}`.

---

### User Story 3 - Fail-Closed Security, Owner Isolation & Redelivery Deduplication (Priority: P1)

As the SpawnOps operator, I want the public Telegram webhook to enforce constant-time secret verification, strict numeric owner-chat isolation, fail-closed startup configuration validation, and bounded in-memory `update_id` deduplication without external database dependencies.

**Why this priority**: The Cloud Run endpoint must be publicly reachable (`allUsers`) because Telegram's Bot API cannot mint Google OIDC tokens; defense-in-depth authentication and strict secret hygiene are non-negotiable under Constitution Principle IV.

**Independent Test**: Verify missing/invalid `X-Telegram-Bot-Api-Secret-Token` returns HTTP `403` before body parsing or downstream calls; non-owner chat IDs and non-message updates return HTTP `200 {"ok":true}` with zero API calls and zero Telegram replies; duplicate `update_id` within TTL returns HTTP `200 {"ok":true}` with zero duplicate API calls or replies; startup fails immediately on missing/weak secrets or invalid `TELEGRAM_OWNER_CHAT_ID`; and logs never contain bot tokens, webhook secrets, operator tokens, or raw headers.

**Acceptance Scenarios**:

1. **Given** a request arrives at `POST /webhook/telegram` without `X-Telegram-Bot-Api-Secret-Token` or with an incorrect token, **When** the handler evaluates Layer 1 authentication in constant time, **Then** it returns HTTP `403` (`{"error":"forbidden"}`) and makes zero calls to `analytics-py` or Telegram.
2. **Given** a request carries the valid webhook secret but arrives from any `chat.id` other than `TELEGRAM_OWNER_CHAT_ID` (or contains no `message`), **When** the handler evaluates Layer 2 ownership, **Then** it returns HTTP `200 {"ok":true}` immediately with zero deduplication writes, zero `analytics-py` calls, and zero Telegram replies.
3. **Given** the same positive `update_id` arrives twice from the owner within the 15-minute TTL window on the active instance (`max_instance_count = 1`), **When** the second delivery is received, **Then** the bounded in-memory deduplication store suppresses it and returns HTTP `200 {"ok":true}` with zero duplicate API calls or Telegram replies.
4. **Given** any required runtime setting (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, `OPERATOR_API_TOKEN`, `TELEGRAM_OWNER_CHAT_ID`, `ANALYTICS_BASE_URL`) is missing, has leading/trailing whitespace, or violates format/minimum-length rules, **When** the service starts, **Then** it logs a sanitized startup error and exits non-zero before serving traffic.

---

### User Story 4 - Declarative Infrastructure, CI/CD, Monitoring & Clean Retirement of n8n Bot (Priority: P2)

As a maintainer, I want `telegram-bot-go` fully provisioned by Terraform (scale-to-zero Cloud Run, least-privilege IAM, Secret Manager, Cloud Monitoring `5xx` + dashboard coverage), verified by CI/CodeQL/Dependabot and deployed by `deploy.yml`, with `workflows/n8n/telegram-command-bot.json` retired cleanly from the repository and bilingual docs updated, so that production cutover and rollback are a single `setWebhook` command.

**Why this priority**: Keeps 100% IaC, supply-chain security, observability, and single-source-of-truth governance intact before tagging `v1.0.0`.

**Independent Test**: Run all Go, Python, Terraform, and repository security gates locally and in CI (`go vet`, `golangci-lint`, `go test -race` >= 85% coverage, `govulncheck`, `pytest` >= 85% coverage, `terraform fmt/validate/test`, `gitleaks`, `Trivy`, `CodeQL`), verify `deploy.yml` builds/scans/deploys all 3 images with `min-instances=0` guardrail and `/health` smoke check, and execute live `setWebhook` cutover and cold/warm command verification.

**Acceptance Scenarios**:

1. **Given** Terraform is applied in `infra/terraform/environments/prod/`, **When** `terraform plan` and `terraform test` run, **Then** `telegram-bot-go` is provisioned with `min_instance_count = 0`, `max_instance_count = 1`, `cpu_idle = true`, `timeout = 35s`, dedicated `sa-telegram-bot` (reading only `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, and `OPERATOR_API_TOKEN`), and is included in `module.monitoring.cloud_run_service_names` (4 Cloud Run services covered by the `5xx` alert and operations dashboard).
2. **Given** a commit merges to `main`, **When** CI, CodeQL, and `deploy.yml` execute, **Then** both Go modules (`services/collector-go` and `services/telegram-bot-go`) pass all lint/race/coverage (>= 85%)/`govulncheck`/CodeQL gates, and `deploy.yml` builds, Trivy-scans (`HIGH,CRITICAL`), pushes, and deploys `telegram-bot-go` with `min-instances=0` verification and `/health` smoke check.
3. **Given** `workflows/n8n/telegram-command-bot.json` and its n8n-specific unit tests are removed from the repository, **When** `pytest` runs in `services/analytics-py`, **Then** all remaining `deal-alert-dispatcher.json` workflow tests and Python coverage (>= 85%) pass cleanly, while bilingual docs (`README*.md`, `docs/*.md`) document the new architecture, `setWebhook` cutover, and rollback procedure.

---

### Edge Cases

- **Token leak in Go `http.Client` errors**: Telegram Bot API embeds the bot token directly in the request URL (`https://api.telegram.org/bot<TOKEN>/sendMessage`). Standard Go `*url.Error` strings include the full URL. The Telegram client MUST NEVER log, wrap-and-expose, or return raw `*url.Error` strings; every error log and return value MUST strip/redact the URL and expose only sanitized failure reasons (e.g., `timeout`, `transport_error`, or HTTP status code).
- **Oversized webhook payloads**: Requests larger than `1 MiB` to `POST /webhook/telegram` are rejected cleanly (`413` or `400`) via `http.MaxBytesReader` after secret verification so abusive payloads cannot exhaust container memory.
- **CPU throttling after HTTP response (`cpu_idle = true`)**: All work (parsing, deduplication, `analytics-py` HTTP call, formatting, and Telegram `sendMessage`) MUST complete synchronously **before** writing the HTTP `200 {"ok":true}` response. Zero background goroutines may outlive the HTTP handler.
- **Dedicated reply timeout budget & Cloud Run ceiling**: Cloud Run's request timeout includes container cold start (up to ~5.8 s observed for Go), so `telegram-bot-go` uses a `35 s` Cloud Run request timeout while capping internal timeouts at `max(ANALYTICS_COMPARE_TIMEOUT, ANALYTICS_WATCH_TIMEOUT) + TELEGRAM_SEND_TIMEOUT <= 25 s` (defaults `20 s` + `5 s`). If `GET /api/v1/prices/compare` hits its `20 s` timeout, `sendMessage` still has a fresh `5 s` budget detached from request cancellation (`context.WithoutCancel(r.Context())`) and ~10 s of Cloud Run headroom so the owner reliably receives the sanitized timeout notice without triggering a Cloud Run `504` / `5xx` alert.
- **HTML escaping & Telegram 4096-character limit**: Characters `&`, `<`, and `>` MUST be escaped to `&amp;`, `&lt;`, and `&gt;` before sending with `parse_mode: "HTML"`. Truncation to `4000` runes (and ensuring final escaped text does not exceed `4096` UTF-16 code units/runes without splitting an HTML entity) guarantees Telegram never rejects a reply with HTTP `400` due to unescaped markup or length overflow (preserving the GOG URL underscore fix from PR #44).
- **Instance restart during rare Telegram retry**: Because Go responds in ~5–20 s, Telegram's ~60 s retry window is rarely triggered. If an instance is recycled mid-flight and Telegram retries, `/watch` is idempotent in `analytics-py` (`POST /api/v1/catalog/watch` returns `200` on existing listing) and `/price` is read-only (at worst sending a duplicate comparison message).
- **Shared Cloud Run egress IP & `/prices/compare` rate limit**: `analytics-py` keeps its existing per-caller rate limiter (`10 req / 60 s` per IP) unchanged. Because the bot is strictly owner-only, normal human usage (~1–2 req/min) stays far below the limit, and HTTP `429` responses are surfaced gracefully using `Retry-After`.
- **Non-numeric or placeholder `TELEGRAM_OWNER_CHAT_ID`**: Startup validation requires `^-?[0-9]{1,20}$`; placeholders such as `REPLACE_WITH_OWNER_CHAT_ID` cause immediate fail-closed startup failure.
- **Concurrent owner commands**: `max_instance_count = 1` with `max_instance_request_concurrency = 8` allows overlapping owner commands (or health checks during a slow `/price`) to execute safely while the in-memory `update_id` dedup map is protected by `sync.Mutex`.
- **Graceful shutdown (`SIGTERM`)**: On `SIGTERM`, the HTTP server calls `server.Shutdown` with an `8 s` grace period (below Cloud Run's `10 s` `SIGTERM` window) without canceling in-flight commands. A command that completes within `8 s` sends its Telegram reply and returns HTTP `200 {"ok":true}`; if it outlasts the grace period, the process exits without returning `200`, allowing Telegram to retry cleanly on a fresh instance instead of silently losing the command.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Implement a dedicated Go 1.23+ (toolchain `1.27`, `go 1.26.0` matching `collector-go`) service under `services/telegram-bot-go/` as an independent Go module (`github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go`; never add a root `go.mod`).
- **FR-002**: Expose `GET /healthz` and `GET /health` returning HTTP `200` with `{"status":"ok"}` (`Content-Type: application/json`), unauthenticated.
- **FR-003**: Expose `POST /webhook/telegram` protected by two-layer authentication:
  1. Layer 1: constant-time comparison of `X-Telegram-Bot-Api-Secret-Token` against `TELEGRAM_WEBHOOK_SECRET` (HTTP `403` `{"error":"forbidden"}` on missing or mismatched header before reading the body or calling any downstream service).
  2. Layer 2: strict numeric `chat.id == TELEGRAM_OWNER_CHAT_ID` check on `update.message.chat.id` (non-owner updates and updates without `message` return HTTP `200` `{"ok":true}` immediately with zero dedup writes, zero API calls, and zero Telegram replies).
- **FR-004**: Enforce fail-closed startup configuration validation: refuse to start (non-zero exit) if `TELEGRAM_BOT_TOKEN` (matching `^[0-9]+:[A-Za-z0-9_-]+$`, no whitespace or URL-breaking characters), `TELEGRAM_WEBHOOK_SECRET` (`>= 32` chars, matching `^[A-Za-z0-9_-]+$`, no whitespace), `OPERATOR_API_TOKEN` (`>= 32` printable ASCII chars without whitespace, `^[\x21-\x7E]{32,}$`), `TELEGRAM_OWNER_CHAT_ID` (valid non-zero 64-bit integer matching `^-?[0-9]{1,20}$`), or `ANALYTICS_BASE_URL` (valid `https://` URL, or `http://` only for explicit local/loopback dev override) is missing or invalid, or if `max(ANALYTICS_COMPARE_TIMEOUT, ANALYTICS_WATCH_TIMEOUT) + TELEGRAM_SEND_TIMEOUT > 25s`.
- **FR-005**: Implement a bounded, concurrency-safe (`sync.Mutex`) in-memory `update_id` deduplication cache (default TTL `15m`, max `1,000` entries, pruning expired then oldest entries) invoked strictly after Layer 1 and Layer 2 checks; invalid `update_id <= 0` or already-seen `update_id` returns HTTP `200 {"ok":true}` with zero API calls and zero Telegram replies.
- **FR-006**: Preserve full command parsing parity with `telegram-command-bot.json`:
  - `/price <game>`, `/preco <game>`, `/preço <game>` (case-insensitive, optional `@BotUsername` suffix, whitespace-collapsed query `1..120` UTF-8 runes) → calls `GET {ANALYTICS_BASE_URL}/api/v1/prices/compare?q={encoded}` (timeout `20s`, no redirects, `1 MiB` response cap, zero retries).
  - `/watch <storefront> <external_id> <BRL|USD> <target_price_cents>` (`storefront` in `steam|gog|epic`, storefront-specific `external_id` regexes, `currency` in `BRL|USD`, `target_price_cents` ASCII digits `0..2147483647`) → calls `POST {ANALYTICS_BASE_URL}/api/v1/catalog/watch` with `Authorization: Bearer <OPERATOR_API_TOKEN>` (timeout `15s`, no redirects, `1 MiB` response cap, zero retries).
  - Any other text or invalid arguments from the owner → replies with the exact usage hint without calling `analytics-py`.
- **FR-007**: Preserve exact financial and formatting parity:
  - Integer-only monetary representation (`int64` cents) and string-only currency formatting (`BRL` `R$ 1.234,56`, `USD` `US$ 1,234.56`), with zero floating-point types or functions enforced by `golangci-lint` `forbidigo` rules (Constitution Principle II).
  - Strictly separate `BRL` and `USD` sections (top 5 valid offers per currency, validating `currency`, `0 <= final_price_cents <= base_price_cents`, `0 <= discount_percent <= 100`, `^https://\S+$` `store_url`), showing discount `%`, `⭐ tracked`, `🏆 beats historical low`, degraded storefront notices, `(cached result)`, and `No offers found.` when empty.
  - Escape `&`, `<`, `>` for Telegram `parse_mode: "HTML"` with `disable_web_page_preview: true`, safely truncating to fit Telegram's 4096-character limit without breaking HTML entities.
- **FR-008**: Execute all downstream API calls and Telegram `sendMessage` synchronously before writing HTTP `200 {"ok":true}`, using a dedicated `5 s` `sendMessage` timeout budget (`max(compare, watch) + send <= 25 s`) inside Cloud Run's `35 s` request timeout so sanitized error/timeout replies are delivered even on slow cold starts. Never echo raw API error bodies, internal URLs, or credentials to Telegram or logs.
- **FR-009**: Emit structured JSON logs via `log/slog` (Cloud Logging format: `severity`, `message`, `time`) with `trace_id` extracted from `X-Cloud-Trace-Context` (or generated random 128-bit hex) propagated on every request log line and forwarded to `analytics-py` via `X-Cloud-Trace-Context`. Enforce `forbidigo` log-handler rules and `TestRequestDataCannotForgeLogEntries` matching `collector-go` so CodeQL's `go/log-injection` exclusion remains sound.
- **FR-010**: Package `services/telegram-bot-go/` in a multi-stage, digest-pinned `Dockerfile` (`golang:1.27@sha256:...` → `gcr.io/distroless/static-debian12@sha256:...`, `CGO_ENABLED=0`, non-root `USER 10001:10001`, `PORT=8080`, `.dockerignore`) matching `services/collector-go/Dockerfile`.
- **FR-011**: Provision all GCP resources declaratively in `infra/terraform/`:
  - `storage-secrets`: add `TELEGRAM_BOT_TOKEN` and `TELEGRAM_WEBHOOK_SECRET` secret shells (values populated out-of-band via `gcloud secrets versions add`).
  - `iam-wif`: add dedicated `sa-telegram-bot` with `roles/secretmanager.secretAccessor` strictly on `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, and `OPERATOR_API_TOKEN`; grant `sa-github-deploy` `roles/iam.serviceAccountUser` on `sa-telegram-bot`.
  - `cloud-run`: add `google_cloud_run_v2_service.telegram_bot` (`name = "telegram-bot-go"`, `min_instance_count = 0`, `max_instance_count = 1`, `max_instance_request_concurrency = 8`, `timeout = "35s"`, `cpu = "1"`, `memory = "256Mi"`, `cpu_idle = true`, `ingress = "INGRESS_TRAFFIC_ALL"`, `allUsers` invoker, `ignore_changes` on image/client metadata, `sa-github-deploy` `roles/run.developer`); pass `ANALYTICS_BASE_URL` from `google_cloud_run_v2_service.analytics.uri`, `TELEGRAM_OWNER_CHAT_ID` from validated variable `var.telegram_owner_chat_id` (supplied via gitignored `*.auto.tfvars`), and the 3 secrets via `secret_key_ref` (`version = "latest"`).
  - `environments/prod`: wire `telegram_owner_chat_id`, export `telegram_bot_uri` and `telegram_bot_service_name`, and include `module.cloud_run.telegram_bot_service_name` in `module.monitoring.cloud_run_service_names` so the `5xx` alert policy and operations dashboard automatically monitor all 4 Cloud Run services.
  - Add offline `terraform test` assertions in `infra/terraform/modules/cloud-run/tests/` and verify `monitoring` tests cover 4 services.
- **FR-012**: Update CI/CD and supply-chain automation:
  - `.github/workflows/ci.yml`: run `go mod verify`, `go vet`, `golangci-lint`, `go test -race` (`GO_COVERAGE_MIN=85`), and `govulncheck` for both `services/collector-go` and `services/telegram-bot-go` (wired into `ci-success`).
  - `.github/workflows/codeql.yml`: cache `services/*/go.*` (covering both modules without requiring a non-existent `go.sum` for zero-dependency `telegram-bot-go`) and add an explicit `go build ./...` step for `services/telegram-bot-go`.
  - `.github/dependabot.yml`: add monthly `gomod` and `docker` entries for `/services/telegram-bot-go`.
  - `.github/workflows/deploy.yml`: build, Trivy-scan (`HIGH,CRITICAL`), push, deploy (`--min-instances 0 --max-instances 1 --concurrency 8`), verify scale-to-zero guardrail, and `/health` smoke-check `telegram-bot-go` alongside `collector-go` and `analytics-py`.
- **FR-013**: Retire `workflows/n8n/telegram-command-bot.json` and its n8n-bot-specific tests in `services/analytics-py/tests/unit/test_n8n_workflows.py` (keeping all `deal-alert-dispatcher.json` tests intact), and update bilingual documentation (`README.md`, `README.pt-BR.md`, `docs/architecture.md`, `docs/architecture.pt-BR.md`, `docs/deployment.md`, `docs/deployment.pt-BR.md`, `docs/n8n.md`, `docs/n8n.pt-BR.md`, `CLAUDE.md`, `.env.example`) with EN/PT-BR parity covering bootstrap, `setWebhook` cutover, rollback, and legacy n8n cleanup.

### Key Entities *(include if feature involves data)*

- **Telegram Webhook Update (transient, in-memory)**: `update_id` (`int64`), `message.chat.id` (`int64`), `message.text` (`string`). Never persisted to PostgreSQL or logged verbatim.
- **Parsed Command (transient)**: Discriminated value representing `price(query)` | `watch(storefront, external_id, currency, target_price_cents int64)` | `usage()`.
- **Deduplication Entry (in-memory only)**: Map of `update_id -> expires_at` (`time.Time`) capped at `1,000` entries with `15m` TTL.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Starting from zero running instances (cold start), an owner `/price <game>` command sent in Telegram receives a complete, accurate, HTML-escaped comparison reply within **30 seconds** (target ~5–20 s), and warm commands respond within **5 seconds** (superseding and fulfilling `003 SC-002`).
- **SC-002**: 100% of webhook requests missing or failing `X-Telegram-Bot-Api-Secret-Token` receive HTTP `403` with **0** downstream API calls or Telegram replies; 100% of non-owner updates receive HTTP `200 {"ok":true}` with **0** dedup writes, **0** API calls, and **0** Telegram replies.
- **SC-003**: 100% of monetary formatting and `/watch` price parsing uses integer cents (`int64`) with **0** floating-point types/functions (`forbidigo` verified) and strict `BRL`/`USD` currency isolation.
- **SC-004**: The complete SpawnOps production stack (4 scale-to-zero Cloud Run services, Pub/Sub, Cloud Scheduler, 7 active Secret Manager versions, Neon PG, Cloud Monitoring) remains strictly below **US$ 10.00/month** (marginal cost of `telegram-bot-go` is **~US$ 0.06/month** for 1 active secret version above the 6-version free tier — keeping old rotated versions destroyed — plus **~US$ 0.04–0.05/month** on the post-`2027-09-01` Cloud Monitoring alerting ceiling, lifting total alerting from `~US$ 1.70` to `~US$ 1.75/month`; Cloud Run usage stays within free tier).
- **SC-005**: 100% of CI, CodeQL, security, and IaC gates pass with zero errors, including `>= 85%` statement coverage and `-race` on `services/telegram-bot-go`, `>= 85%` coverage on `services/analytics-py`, `terraform fmt/validate/test`, `gitleaks`, and `Trivy`.
- **SC-006**: Production cutover completes cleanly via `setWebhook` with verified cold-start `/price`, `/preco`, and `/watch` commands, `getWebhookInfo` reporting zero errors, and documented `< 10 s` rollback back to n8n until the legacy workflow and `spawnops_telegram_dedup` table are removed post-verification.

## Constitution Compliance Check (`v2.0.0`)

- **Principle I (Polyglot Architecture & Asynchronous Decoupling)**: PASS — Implements `services/telegram-bot-go/` as an independent Go module authorized under Constitution `v2.0.0` to call only `analytics-py`'s documented REST endpoints (`GET /api/v1/prices/compare`, `POST /api/v1/catalog/watch`), keeping `collector-go -> analytics-py` strictly asynchronous via Pub/Sub and leaving `workflows/n8n/` dedicated to `deal-alert-dispatcher.json`.
- **Principle II (Data Contract & Financial Integrity)**: PASS — Strictly `int64` cents and string arithmetic, zero floats (enforced via `forbidigo`), strict `BRL`/`USD` isolation, and idempotent `/watch` contract.
- **Principle III (FinOps & Cloud-Native Serverless on GCP)**: PASS — 100% scale-to-zero (`min_instance_count = 0`, `cpu_idle = true`), 100% declarative Terraform, ~US$ 0.06/month marginal cost (total well under US$ 10.00/month).
- **Principle IV (Security & DevSecOps)**: PASS — Zero static credentials, WIF deployment, Secret Manager for all 3 runtime secrets, least-privilege `sa-telegram-bot`, constant-time `X-Telegram-Bot-Api-Secret-Token` validation, strict numeric owner gate, fail-closed startup validation, token-redacted error handling, digest-pinned distroless container.
- **Principle V (Quality, Observability & Maintainability)**: PASS — Mandatory TDD (`>= 85%` statement coverage + `-race`), `go vet`, `golangci-lint`, `govulncheck`, CodeQL, Trivy, gitleaks, structured JSON `log/slog` with `trace_id` propagation, Apache 2.0, bilingual docs.
- **Principle VI (Code & Communication Language)**: PASS — All code, specs, contracts, tests, logs, and commits strictly in English; bilingual EN/PT-BR public/ops docs; PT-BR chat interaction.

## Assumptions

- `TELEGRAM_BOT_TOKEN` and `TELEGRAM_WEBHOOK_SECRET` values are populated out-of-band in GCP Secret Manager via `gcloud secrets versions add` before the first `telegram-bot-go` Cloud Run revision starts (matching existing secret bootstrap).
- `TELEGRAM_OWNER_CHAT_ID` is supplied via a gitignored `infra/terraform/environments/prod/*.auto.tfvars` file (same convention as `monitoring_alert_email` and `n8n_db_host`) so the personal chat ID never enters version control or CI logs.
- During cutover, the operator leaves the existing `SpawnOps — Telegram Command Bot` workflow in the production n8n UI untouched (simply deactivated after `setWebhook` cutover succeeds) until live cold/warm verification passes, enabling instant rollback via `setWebhook`; once verified, the operator deletes the legacy workflow and `spawnops_telegram_dedup` Data Table from n8n.
- `analytics-py` requires zero code changes for this feature (existing `GET /api/v1/prices/compare`, `POST /api/v1/catalog/watch`, and per-caller IP rate limiter remain unchanged).
