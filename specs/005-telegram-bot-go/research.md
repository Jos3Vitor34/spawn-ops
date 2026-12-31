# Phase 0 Architecture Research & Design Decisions: Standalone Go Telegram Command Bot

**Feature**: `005-telegram-bot-go`
**Date**: 2026-12-31
**Constitution Version**: `v2.0.0`

This document records the architectural decisions, production telemetry rationale, security controls, timeout budgets, and FinOps projections for Feature `005`.

---

## R-001: Standalone Go Service (`Option B`) vs. Go-Ack-and-Queue (`Option A`)

- **Decision**: Implement a dedicated Go 1.23+ Cloud Run service (`services/telegram-bot-go/`) that handles the entire Telegram webhook lifecycle synchronously (authentication, owner gate, deduplication, command parsing, `analytics-py` HTTP call, integer-cent HTML formatting, Telegram `sendMessage`, and HTTP `200 {"ok":true}` response). Retire `workflows/n8n/telegram-command-bot.json` and leave `n8n` exclusively responsible for the 6-hourly `deal-alert-dispatcher.json` workflow.
- **Evidence & Rationale**:
  - Production n8n cold-start telemetry (`2026-12-28`–`2026-12-31`, `n = 25`): median **105.5 s** (min **41.6 s**, max **127.3 s**).
  - Execution-environment benchmark (`2026-12-31`, temporary test service deleted): `gen1` median **74.8 s** (`n = 8`), `gen2` median **66.3 s** (`n = 8`, two spikes `> 160 s`), default median **81.9 s** (`n = 4`). No Cloud Run generation brings n8n cold starts under the 30-second SLA (`003 SC-002`) or even under Telegram's ~60-second webhook retry timeout.
  - Go + `analytics-py` production baselines: `collector-go` boots in median **1.3 s** (max **5.8 s**, `n = 52`), and `GET /api/v1/prices/compare` returns HTTP `200` in median **2.7 s** (max **13.4 s**, `n = 16`). End-to-end cold-start `/price` latency drops from **~110 s** to **~5–20 s**.
  - Keeping `telegram-bot-go` separate from `collector-go` enforces strict blast-radius and IAM isolation: `collector-go` stays private (`roles/run.invoker` only, never `allUsers`) with Pub/Sub + GCS access, whereas `telegram-bot-go` is public (`allUsers` required by Telegram) with zero access to Pub/Sub, GCS, or external storefronts.
- **Alternatives Considered**:
  - *Option A (Go replies "received" and enqueues to n8n)*: Rejected. The user still waits ~2 minutes for actual prices, `003 SC-002` remains violated, an extra queue/Pub/Sub hop is required, and n8n remains coupled to interactive commands.
  - *Combining Telegram bot into `collector-go`*: Rejected. Would force granting `allUsers` on `collector-go` (weakening IAM isolation on `/internal/collect` and `/internal/v1/search`) and violate single-responsibility IAM (`sa-collector` would need Telegram and operator secrets).
  - *Setting `min_instance_count = 1` on `n8n`*: Rejected. Always-on `1 vCPU / 1 GiB` Cloud Run costs ~$25–$40/month, violating Constitution Principle III (`< US$ 10/month`, 100% scale-to-zero).

---

## R-002: Bounded In-Memory `update_id` Deduplication (No Database Dependency)

- **Decision**: Deduplicate owner `update_id`s in process memory using a mutex-protected map (`TTL = 15 minutes`, `max_entries = 1,000`, evicting expired entries first and then the oldest entry on overflow) paired with Cloud Run `max_instance_count = 1`.
- **Rationale**:
  - In `003`, the Neon-backed n8n Data Table `spawnops_telegram_dedup` was necessary **only** because n8n's ~105 s cold start guaranteed that Telegram would retry every cold-start update at ~60 s.
  - With Go responding in ~5–20 s, normal requests finish well inside Telegram's ~60 s timeout, making redeliveries rare.
  - Avoiding any Neon PostgreSQL connection keeps `telegram-bot-go` 100% stateless across restarts, eliminates DB cold-start/TLS overhead (~1–3 s), prevents `sa-telegram-bot` from needing `NEON_DATABASE_URL`, and keeps Neon compute hours unaffected.
  - In the edge case where an instance restarts mid-retry: `POST /api/v1/catalog/watch` is already idempotent in `analytics-py`, and `GET /api/v1/prices/compare` is read-only (at worst sending a duplicate comparison reply).
  - Marking `update_id` as seen **after** Layer 1 (`secret_token`) and Layer 2 (`owner_chat_id`) prevents unauthenticated or non-owner callers from polluting or evicting the dedup cache.
- **Alternatives Considered**:
  - *Persisting `update_id` in Neon PostgreSQL*: Rejected due to unnecessary DB coupling, secret sprawl, and extra latency.
  - *No deduplication at all*: Rejected because a lightweight ~50-line in-memory TTL cache cleanly handles same-instance retries at zero runtime cost.

---

## R-003: Secrets, Least-Privilege IAM & `TELEGRAM_OWNER_CHAT_ID` Placement

- **Decision**:
  1. Add two new Secret Manager secret shells in `infra/terraform/modules/storage-secrets/main.tf`:
     - `TELEGRAM_BOT_TOKEN`
     - `TELEGRAM_WEBHOOK_SECRET`
  2. Create a dedicated service account `sa-telegram-bot` in `infra/terraform/modules/iam-wif/main.tf` with `roles/secretmanager.secretAccessor` granted **strictly** on three secrets: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, and the existing `OPERATOR_API_TOKEN`. Zero access to `NEON_DATABASE_URL`, `NEON_DIRECT_DATABASE_URL`, `N8N_*`, GCS, Pub/Sub, or `collector-go`.
  3. Grant `sa-github-deploy` `roles/iam.serviceAccountUser` on `sa-telegram-bot` and `roles/run.developer` on `telegram-bot-go` (mirroring `collector-go` and `analytics-py`).
  4. Configure `TELEGRAM_OWNER_CHAT_ID` as a validated Terraform variable (`var.telegram_owner_chat_id`, regex `^-?[0-9]{1,20}$`) supplied in a gitignored `infra/terraform/environments/prod/*.auto.tfvars` file (same pattern as `monitoring_alert_email` and `n8n_db_host`) and injected as a plain Cloud Run environment variable.
  5. Enforce fail-closed startup validation in `services/telegram-bot-go/internal/config/`: refuse to start if any secret or config var is missing or malformed — `TELEGRAM_BOT_TOKEN` must match `^[0-9]+:[A-Za-z0-9_-]+$`, `TELEGRAM_WEBHOOK_SECRET` must be `>= 32` chars in `[A-Za-z0-9_-]`, `OPERATOR_API_TOKEN` must be `>= 32` printable ASCII chars without whitespace (`^[\x21-\x7E]{32,}$`), `TELEGRAM_OWNER_CHAT_ID` must be a non-zero 64-bit integer matching `^-?[0-9]{1,20}$`, `ANALYTICS_BASE_URL` must be a valid `https://` URL unless `ALLOW_INSECURE_ANALYTICS_URL=true` (default `false`, forbidden when `K_SERVICE` is set, never set in Terraform), and `max(ANALYTICS_COMPARE_TIMEOUT, ANALYTICS_WATCH_TIMEOUT) + TELEGRAM_SEND_TIMEOUT <= 25s`.
- **Rationale**:
  - `TELEGRAM_OWNER_CHAT_ID` is an authorization identifier rather than a cryptographic secret (Layer 1 `TELEGRAM_WEBHOOK_SECRET` already authenticates the caller). Keeping it in `*.auto.tfvars` keeps personal IDs out of public git history and CI logs at **$0.00/month** instead of adding another Secret Manager version.
  - Dedicated `sa-telegram-bot` obeys Least Privilege IAM (Constitution Principle IV) and ensures compromise of `telegram-bot-go` cannot reach Neon, Pub/Sub, GCS, or `collector-go`.

---

## R-004: End-to-End Timeout Budget (`<= 30 s` SLA) & Error Handling

- **Decision**:
  - Cloud Run request timeout: **`35s`** (`10 s` headroom above the `25 s` in-handler timeout cap so even a `5.8 s` Go cold start + `20 s` API timeout + `5 s` `sendMessage` completes without triggering a Cloud Run `504` / `5xx` alert, while keeping `SC-001` / `003 SC-002` `<= 30 s` for normal cold starts and staying well below Telegram's `~60 s` retry window).
  - `GET /api/v1/prices/compare`: **`20s`** timeout (`ANALYTICS_COMPARE_TIMEOUT=20s`), zero internal retries.
  - `POST /api/v1/catalog/watch`: **`15s`** timeout (`ANALYTICS_WATCH_TIMEOUT=15s`), zero internal retries.
  - Telegram `sendMessage`: **`5s`** timeout (`TELEGRAM_SEND_TIMEOUT=5s`) using a fresh timeout context derived from `context.WithoutCancel(r.Context())` (preserving `trace_id` and decoupling from client disconnect or upstream API timeout without canceling in-flight commands on `SIGTERM`). On `SIGTERM`, `server.Shutdown` waits up to `8s` (below Cloud Run's `10s` grace period): commands that finish inside `8s` deliver the reply and return `200`; commands that outlast `8s` exit with the process without writing `200`, so Telegram retries on a new instance instead of silently dropping the command.
  - Startup config invariant: `max(ANALYTICS_COMPARE_TIMEOUT, ANALYTICS_WATCH_TIMEOUT) + TELEGRAM_SEND_TIMEOUT <= 25s`.
  - Synchronous execution under `cpu_idle = true`: `sendMessage` MUST finish before the HTTP handler writes HTTP `200 {"ok":true}`.
  - Every `analytics-py` HTTP client call disables automatic redirects (`CheckRedirect` returning `http.ErrUseLastResponse`), caps response reads at `1 MiB` (`io.LimitReader`), and propagates `trace_id` via `X-Cloud-Trace-Context`.
  - Every Telegram `sendMessage` error MUST sanitize/redact the request URL so `https://api.telegram.org/bot<TOKEN>/sendMessage` NEVER appears in structured logs or error returns.
- **Rationale**:
  - Cold start breakdown: `telegram-bot-go` boot (`~1.3–5.8 s`) + `/prices/compare` (`~2.7–13.4 s`, capped at `20 s`) + `sendMessage` (`~0.3–1 s`, capped at `5 s`) = **`~5–20 s`** typical (meeting `SC-001 <= 30 s`), **`<= 30.8 s`** absolute worst case (safely inside Cloud Run's `35 s` timeout and Telegram's `~60 s` retry window).
  - Reserving `5 s` for `sendMessage` after a `20 s` API timeout ensures the owner receives an explicit timeout message instead of silent silence or a Cloud Run `504`.

---

## R-005: Public Rate Limiter on `GET /api/v1/prices/compare`

- **Decision**: Keep `analytics-py`'s per-caller sliding-window rate limiter (`10 req / 60 s` per rightmost `X-Forwarded-For` IP / IPv6 `/64`) completely unchanged; add zero bypasses, headers, or special-casing for `telegram-bot-go`.
- **Rationale**:
  - `telegram-bot-go` only forwards commands from the single owner chat ID (`TELEGRAM_OWNER_CHAT_ID`). Human interactive rate (~1–2 `/price` commands/minute) is far below `10 req / 60 s`.
  - Even though `telegram-bot-go` calls `analytics-py` from Cloud Run egress IPs, no other SpawnOps service calls `/api/v1/prices/compare`, so there is zero contention with scheduled pipelines.
  - If the owner ever triggers `> 10` lookups in 60 seconds, `telegram-bot-go` already handles HTTP `429` by parsing `Retry-After` / `retry_after_seconds` and replying `⏳ Too many price lookups. Try again in <N> s.`.
  - Preserving the rate limiter untouched honors Constitution v2.0.0 Principle I ("public rate limiting on `/api/v1/prices/compare` remains enforced without bypass") and keeps `analytics-py` untouched.

---

## R-006: Zero-Downtime Cutover, Rollback & Retirement of `telegram-command-bot.json`

- **Decision**:
  - Remove `workflows/n8n/telegram-command-bot.json` and its bot-specific test cases in `services/analytics-py/tests/unit/test_n8n_workflows.py` directly in Feature `005` (keeping `workflows/n8n/deal-alert-dispatcher.json` and all its tests untouched).
  - Production cutover & rollback sequence:
    1. Apply Terraform (`storage-secrets`, `iam-wif`), populate `TELEGRAM_BOT_TOKEN` and `TELEGRAM_WEBHOOK_SECRET` via `gcloud secrets versions add`, then apply full Terraform (`cloud-run`, `monitoring`).
    2. Merge Feature `005` to `main` so `deploy.yml` builds, scans, and deploys `telegram-bot-go` and verifies `/health`.
    3. Leave the existing `SpawnOps — Telegram Command Bot` workflow in the production n8n UI untouched as a warm rollback safety net during validation.
    4. Call Telegram Bot API `setWebhook` with `url = "<telegram_bot_uri>/webhook/telegram"`, `secret_token = "<TELEGRAM_WEBHOOK_SECRET>"`, and `allowed_updates = ["message"]`, then verify with `getWebhookInfo`.
    5. Run live cold-start and warm smoke tests (`/price`, `/preco`, `/watch`, invalid command) and verify structured logs in Cloud Logging.
    6. **Instant rollback (`< 10 s`)** if anything fails: call `setWebhook` back to `<n8n_uri>/webhook/spawnops-telegram-bot` with the previous n8n webhook secret.
    7. Once verified in production, deactivate and delete the legacy `SpawnOps — Telegram Command Bot` workflow, its unused webhook-secret/operator-token credentials (if not shared with `deal-alert-dispatcher`), and the `spawnops_telegram_dedup` Data Table in the n8n UI.
- **Rationale**: Eliminates dual-bot drift in git before `v1.0.0` while preserving a safe, zero-downtime rollback path in production until live verification succeeds.

---

## R-007: Go Module Layout, CI/CD, CodeQL, Dependabot & Monitoring Integration

- **Decision**:
  - Maintain **two independent Go modules**: `services/collector-go/go.mod` and `services/telegram-bot-go/go.mod` (still **never** a root `go.mod`). Both use `go 1.26.0` minimum directive and build/test with Go `1.27` in CI/Dockerfile/CodeQL.
  - Mirror `services/collector-go/.golangci.yml` into `services/telegram-bot-go/.golangci.yml` (updating `goimports.local-prefixes` to `github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go`) so `forbidigo` enforces zero floats and JSON-only `slog` logging across both Go services, keeping CodeQL's `go/log-injection` exclusion valid alongside `TestRequestDataCannotForgeLogEntries`.
  - Update `.github/workflows/ci.yml` to run the full Go quality gate (`go mod verify`, `go vet`, `golangci-lint`, `go test -race` with `GO_COVERAGE_MIN=85`, `govulncheck`) on both modules via matrix or parallel jobs required by `ci-success`.
  - Update `.github/workflows/codeql.yml` to cache `services/*/go.*` (covering `collector-go`'s `go.mod`/`go.sum` and zero-dependency `telegram-bot-go`'s `go.mod`) and build both `services/collector-go` and `services/telegram-bot-go`.
  - Update `.github/dependabot.yml` with monthly `gomod` and `docker` entries for `/services/telegram-bot-go`.
  - Update `.github/workflows/deploy.yml` to build, `trivy image` scan (`HIGH,CRITICAL`), push, deploy (`--min-instances 0 --max-instances 1 --concurrency 8`), verify scale-to-zero, and `/health` smoke-check `telegram-bot-go`.
  - Add `module.cloud_run.telegram_bot_service_name` to `module.monitoring.cloud_run_service_names` in `infra/terraform/environments/prod/main.tf` — the existing `cloud_run_5xx` alert policy and 15-tile dashboard dynamically iterate over `var.cloud_run_service_names`, giving `telegram-bot-go` automatic `5xx` alerting and dashboard panels at **$0.00/month** today (raising the post-`2027-09-01` alerting upper bound by `~$0.04–0.05/month`, from `~$1.70` to `~$1.75/month`, for the 8th evaluated time series).

---

## R-008: FinOps Cost Projection (Post-Feature `005`)

| Component | Feature 005 Change | Marginal Monthly Cost |
| --- | --- | --- |
| Cloud Run (`telegram-bot-go`) | `min=0, max=1, conc=8, 1 vCPU, 256Mi, cpu_idle=true, timeout=35s` | `$0.00` (owner-only traffic, well within 2M req & 180k vCPU-s free tier) |
| Artifact Registry | 3rd custom image (`telegram-bot-go`), `keep-latest-3` policy already applies per package (~8–12 MB distroless binary) | `$0.00` (total repo storage well under 0.5 GB free tier) |
| Secret Manager | +2 active secret versions (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`; target 5 → 7 active total; 6 free/month). Destroy old versions after rotations (`gcloud secrets versions destroy`) so disabled/superseded versions do not keep billing at `$0.06/version/month`. | `~$0.06/month` (`1 × $0.06` when old versions are cleaned up) |
| Cloud Monitoring | Added to existing `cloud_run_5xx` policy & dashboard (no new alert policy, no custom metrics; evaluated time-series ceiling 7 → 8) | `$0.00` today; `+$0.04–0.05/month` on the post-`2027-09-01` alerting ceiling (total alerting ceiling `~$1.70` → `~$1.75/month`) |
| Neon Serverless PG | Zero new connections; legacy `spawnops_telegram_dedup` Data Table removed after cutover | `$0.00` (slight reduction in n8n DB wakeups) |
| **Total Marginal Cost** | **100% Scale-to-Zero Serverless** | **`~$0.06/month` today (`~$0.10–0.11/month` post-`2027-09-01`); total stack stays strictly `< US$ 10.00/month`** |
