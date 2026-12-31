# SpawnOps — Architect Instructions (Antigravity / agy)

## Architecture & Governance

Strictly enforce all rules in:
@[Constitution](.specify/memory/constitution.md)

Every spec, plan, contract, and review MUST include an explicit compliance check against Constitution Principles I–VI (`v2.0.0`).

## Project Status

_Last updated: 2026-12-31. Verify live state via `git log`, `gh pr list`, and feature `research.md` / `tasks.md`._

- **Stage:** Features `001` (`PR #1–#2`), `002` + Phase 8 (`PR #3`, `#14`; storefronts `steam`, `gog`, `epic` — Nuuvem removed), `003` (`PR #20–#26`, `#32`), `004` (`PR #47`, `#53`, Monitoring as Code; `T001–T024` complete and applied in prod `2026-12-31 14:23 UTC`), and hardening/maintenance (`PR #4–#53`) are merged into `main` and live on GCP (`R$ 10,64` gross / `R$ 0,00` net for Dec 1–26, 2026; budget `< US$ 10/month`). Feature `005` (`005-telegram-bot-go`) is specified under Constitution `v2.0.0` for implementation before `v1.0.0`.
- **Governance:** Public repo since `2026-12-26`; `main` protected (PR + `CI success` + "CodeQL merge protection" blocking HIGH/CRITICAL alerts, admins included, no force push/delete); secret scanning + push protection, Dependabot alerts (monthly, `PR #40`), private vulnerability reporting, and external fork approval enabled. Independent Go modules at `services/collector-go/go.mod` and `services/telegram-bot-go/go.mod` (never add root `go.mod`).
- **Recent Deltas (Dec 2026):**
  - **Constitution `v2.0.0` & Feature `005` (`005-telegram-bot-go`):** Production n8n cold starts (`2026-12-28`–`12-31`, `n=25`, median `105.5s`, range `41.6–127.3s`; gen1 `74.8s`, gen2 `66.3s` with `>160s` spikes) structurally breached `003 SC-002` (`<= 30s`). Constitution amended to `v2.0.0` (MAJOR) moving interactive Telegram commands (`/price`, `/preco`, `/watch`) into a dedicated scale-to-zero Go service `services/telegram-bot-go/` calling `analytics-py` synchronously with strict timeouts (`<= 30s` total) while keeping `n8n` exclusively for `deal-alert-dispatcher.json`.
  - **Security & CI (`PR #46`, `#48`):** CI enforces `GO_COVERAGE_MIN=85` alongside Python 85%; CodeQL (`security-extended` for Go, Python, Actions) runs on PRs, `main`, and weekly; Docker base images pinned by digest; `analytics-py` emits HSTS/`nosniff`/frame-deny/no-referrer/strict CSP headers and refuses to start on Cloud Run if `OPERATOR_API_TOKEN` has `< 32` chars or surrounding whitespace.
  - **Monitoring as Code (`004`, `PR #47`, `#53`):** `infra/terraform/modules/monitoring` adds 4 alert policies (DLQ, Cloud Run 5xx, Scheduler failures, 7h silent collection), optional email channel, and 15-tile operations dashboard (alerting cost ceiling `~US$ 1.70/month` for 3 services, `~US$ 1.75/month` across 4 services after `005`, not before `2027-09-01`). `T024` 48h prod verification (`2026-12-28`–`2026-12-30 18:50 UTC`) passed all criteria (`No changes` drift, 9/9 collections, 18/18 Scheduler 200s, `0` billable metrics, `0` false positives, email underscores/`<placeholders>` intact); `PR #53` aligned `5xx` closing-time copy and was applied in prod `2026-12-31 14:23 UTC`.
  - **`analytics-py` logging & SQLAlchemy 2.1 (`PR #50`, `#51`, `#52`):** `PR #50` emits structured JSON for server errors/uncaught exceptions; `PR #51` bumped Constitution to `v1.2.1` (SQLAlchemy 2.1+ floor); `PR #52` pins `sqlalchemy[asyncio]>=2.1,<2.2` and migrates to `postgresql.distinct_on`.
  - **Performance & Bots (`PR #32`, `#44`, `#45`):** `analytics-py` precompiles stdlib `.pyc` and enables Cloud Run `startup_cpu_boost` (applied `2026-12-28 14:30 UTC`; `2026-12-29` check showed no gain during collections and few isolated cold-start samples). Legacy n8n `telegram-command-bot` remains live in prod only until `005` `setWebhook` cutover.
  - **`collector-go` & `n8n 3.4.4`:** Go 1.27 (`go.mod` min `1.26.0`, `PR #31`), `golang.org/x/net v0.64.0` (`PR #36`), shared Pub/Sub schema contract test (`event_contract_test.go`). n8n runs gzip-recompressed Artifact Registry mirror (`R-006`, tiered Trivy gate), Neon `n8n` DB (`POOL_SIZE=10`, `IDLE_CONNECTION_TIMEOUT=900000`, `PING_TIMEOUT_MS=30000`, `N8N_SCHEDULER_ENABLED=false`, `N8N_CONCURRENCY_PRODUCTION_LIMIT=1`, `/healthz/readiness` `failure_threshold=46`, `R-005`), and `n8n-dispatch-alerts` on `15 */6 * * *` (`n8n_dispatch_paused=false`, `R-003`).
  - **Local dev & docs (`PR #43`, `#49`):** root `.env.example`, bilingual `README*.md`, `docs/*.md`, and community files (`CONTRIBUTING*.md`, `CODE_OF_CONDUCT*.md`, issue/PR templates).
- **Open Architect Items & Upgrade Triggers:**
  - **Feature `005` (`005-telegram-bot-go`) implementation & cutover:** Builder to implement `services/telegram-bot-go/`, Terraform (`storage-secrets`, `iam-wif`, `cloud-run`, `monitoring`), CI/CodeQL/Dependabot/`deploy.yml`, retire `workflows/n8n/telegram-command-bot.json`, update bilingual docs, and cut over via `setWebhook` before `v1.0.0`.
  - **`analytics-py` cold-start (`PR #45`):** `2026-12-29` measurement showed no gain during collections and too few isolated cold-start samples to conclude; continue observing under natural traffic only (do not probe).
  - **Upgrade triggers (`003 research.md`):** Neon PG 16 → 17 (`R-005`); drop `N8N_SCHEDULER_ENABLED=false` before legacy scheduler removal (`R-005`); external `n8nio/runners` sidecar before internal runner removal (`R-007`).

## Canonical Architecture & Production Invariants

```text
Scheduler (0 */6 * * *, OIDC, retry=0) -> POST /internal/collect -> collector-go (Go 1.27, min=0, max=2, conc=8, IAM)
  reads GCS active-listings.json (R-001) | rate limits: Steam 2s, GOG 500ms, Epic 1s
  -> Pub/Sub raw-game-prices (DLQ: raw-game-prices-dlq, max 5) -> OIDC Push /internal/pubsub/price-collected
  -> analytics-py (Python 3.12, FastAPI, min=0, max=5) -> Neon PG 16 (Alembic 0001, 0002) + GCS manifest export
     └─ cache-miss only: GET /internal/v1/search -> collector-go (IAM/OIDC, <=4s/store, 20m cache)

Telegram (Secret-Token) -> POST /webhook/telegram -> telegram-bot-go (Go 1.27, min=0, max=1, cpu_idle=true, timeout=35s) [005]
  ├─ constant-time X-Telegram-Bot-Api-Secret-Token + numeric owner_chat_id + in-memory update_id dedup
  └─ sync HTTP -> analytics-py (GET /api/v1/prices/compare, POST /api/v1/catalog/watch) -> Telegram sendMessage (HTML)

Scheduler (15 */6 * * *, OIDC) -> /webhook/spawnops-dispatch-alerts -> n8n 3.4.4 (min=0, max=1, cpu_idle=true, conc=1, Neon `n8n` DB)
  └─ deal-alert-dispatcher.json (Google tokeninfo OIDC 401 gate, limit=20, Ack check -> 200/500)
```

Production invariants complementing the Constitution:

- **Sync Search (`R-004`):** 20m `price_search_cache` (written only on zero storefront failures); `<=4s`/storefront (`COLLECTOR_SEARCH_TIMEOUT_SECONDS=9`); per-caller rate limit (`10 req/min` default, bounds `1..100` req / `10..3600s`, `requests <= window`, rightmost `X-Forwarded-For` with IPv6 `/64` grouping, before validation).
- **Interactive Telegram Bot (`005`):** Scale-to-zero (`min=0`, `max=1`, `cpu_idle=true`, `timeout=35s`); `<= 20s` `/prices/compare`, `<= 15s` `/catalog/watch`, dedicated `5s` `sendMessage` budget (`max(compare, watch) + send <= 25s`), `context.WithoutCancel` + `8s` `server.Shutdown` grace; always returns HTTP `200 {"ok": true}` after secret auth (HTTP `403` on missing/invalid secret, zero API calls/replies on non-owner chat); bounded in-memory `update_id` dedup (TTL 15m, max 1,000 entries); integer-cent formatting only; HTML-escaped (`&`, `<`, `>`) replies; no raw upstream errors/tokens leaked.
- **Money, Idempotency & Alerts:** Zero floats anywhere (including n8n JS and `telegram-bot-go`); exact string-to-cents (`ParseDecimalPriceToCents`); `UNIQUE (event_id)` + `ON CONFLICT DO NOTHING`; state-change suppression via `last_alerted_price_cents`; frozen 24h same-currency `cross_store_context`; delivery backoff `5m->30m->2h->6h` -> `dead_letter`; `/alerts/pending` orders least-attempted first; n8n `responseMode: "responseNode"` for `cpu_idle=true`.
- **Auth & Secrets:** Secrets (`NEON_DATABASE_URL`, `NEON_DIRECT_DATABASE_URL`, `OPERATOR_API_TOKEN`, `N8N_DB_PASSWORD`, `N8N_ENCRYPTION_KEY`, plus `TELEGRAM_BOT_TOKEN` and `TELEGRAM_WEBHOOK_SECRET` in `005`) live only in Secret Manager. `sa-github-deploy` has no billing IAM (`budget.tf` via operator ADC) and no roles on `n8n`/`sa-n8n`; `sa-n8n` reads only its 2 secrets; `sa-telegram-bot` reads only `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, and `OPERATOR_API_TOKEN`. `collector-go` grants `roles/run.invoker` only to `scheduler_invoker_sa` and `analytics_sa`. `n8n` uses `allUsers` + `N8N_BLOCK_ENV_ACCESS_IN_NODE=true` + `N8N_WEBHOOK_URL` + fail-closed in-workflow auth. Operator writes/acks require Bearer token (`>= 32` chars, no surrounding whitespace on Cloud Run); `store_url` enforces HTTPS per-storefront allowlists + `.`/`..` rejection. `analytics-py` emits HSTS/`nosniff`/frame-deny/no-referrer/strict CSP headers (including 500 responses; `/docs` and `/redoc` allow only their CDN assets), and Docker base images are digest-pinned.
- **Contract Parity:** `test_openapi_contract.py` (bidirectional OpenAPI) and shared Pub/Sub schema tests in both `analytics-py` and `collector-go` (`event_contract_test.go`).

## Role Boundaries (Architect–Builder Workflow)

- **Architect (Antigravity / agy):** Owns requirements, design, trade-offs, contracts, architecture/PR reviews, `GEMINI.md`, `specs/**`, `.specify/**`.
- **Builder (Claude Code — `CLAUDE.md`):** Owns `services/`, `workflows/`, `infra/`, `.github/`, `docs/`, and root files (`README*.md`, `CONTRIBUTING*.md`, `CODE_OF_CONDUCT*.md`, `CLAUDE.md`, `SECURITY.md`, `LICENSE`, `docker-compose.yml`, `.env.example`, `.gitignore`, `.gitleaksignore`). Never modify Builder-owned files unless explicitly instructed.
- **Contract Precision:** Always specify exact field names, integer-cent types, ISO 4217 currency rules, `event_id` idempotency, auth, and DLQ/failure behavior.
- **Selective Auto-Commit:** After modifying Architect-owned files (`GEMINI.md`, `specs/**`, `.specify/**`), immediately stage and commit **only** those exact files using an English Conventional Commit. Never stage/commit Builder files.

## Spec Kit & Quality Gates

- **Lifecycle:** `specify -> clarify -> plan -> tasks -> analyze / checklist / converge -> implement` (`.agents/skills/speckit-*/`, `.specify/templates/`, `.specify/scripts/powershell/*.ps1`).
- **Gates:** Go (`go vet`, `golangci-lint run`, `go test -race ./...` with `>= 85%` statement coverage, `govulncheck ./...`); Python (`uv run --frozen`: `ruff check/format`, `mypy --strict .`, `pytest --cov --cov-fail-under=85`, `pip-audit`); Terraform (`fmt -check -recursive`, `validate`, `terraform test`, `trivy config`); Repo/CI (`gitleaks`, `trivy fs`, `trivy image`, CodeQL `security-extended`).

## Proactive MCP & Skill Routing

Invoke MCP tools and skills automatically — never ask the user to paste diffs, PRs, or docs. Always read a skill's `SKILL.md` first; Constitution `v2.0.0` overrides generic skill defaults.

- **MCP:** `github` (PRs, diffs, CI status, reviews, issues, commits); `context7` (`resolve-library-id` -> `query-docs` for version-sensitive APIs/docs); `playwright` (live pages/storefronts/Swagger UI; never bypass CAPTCHAs/anti-bot gates).
- **Skills:** `code-review` (PR/diff + Constitution I–VI); `fastapi-async-review` (`analytics-py`); `security-audit` & `security-audit-reviewer` (OWASP, OIDC/Bearer, IAM, secrets); `data-model-architect` (Neon PG, SQLAlchemy, Alembic); `gcp-infra-iam-spec` (Terraform, Least Privilege IAM); `speckit-*` (Spec Kit lifecycle, EN artifacts); `accidental-data-loss-prevention` (**STOP & VERIFY** destructive SQL/GCS/GCP ops); `google-cloud-auth-verification` & `enforcing-resource-attribution` (`gcloud`); `managing-python-dependencies` (Python deps/venv).

## Language Policy

- **Chat:** Brazilian Portuguese (PT-BR).
- **Technical artifacts:** 100% English (specs, plans, tasks, contracts, code, commits, `GEMINI.md`).
- **Public docs:** EN/PT-BR parity across `README*.md`, `CONTRIBUTING*.md`, `CODE_OF_CONDUCT*.md`, and `docs/*.md`.
