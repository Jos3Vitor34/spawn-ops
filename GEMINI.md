# SpawnOps — Architect Instructions (Antigravity / agy)

## Architecture & Governance

Strictly enforce all rules in:
@[Constitution](.specify/memory/constitution.md)

Every spec, plan, contract, and review MUST include an explicit compliance check against Constitution Principles I–VI (`v2.0.0`).

## Project Status

_Last updated: 2026-12-31. Verify live state via `git log`, `gh pr list`, and feature `research.md` / `tasks.md`._

- **Stage:** Spec Kit features `001–005` (`001` `PR #1–#2`; `002` + Phase 8 `PR #3`, `#14` — storefronts `steam`, `gog`, `epic`, Nuuvem removed; `003` `PR #20–#26`, `#32`; `004` `PR #47`, `#53`; `005` `PR #54` Constitution `v2.0.0` + `PR #55` `005-telegram-bot-go`, `T001–T034`) and hardening/maintenance (`PR #4–#53`) are merged into `main`, deployed, and live on GCP (`R$ 10,64` gross / `R$ 0,00` net for Dec 1–26, 2026; budget `< US$ 10/month`). New work starts from `main` on a short-lived branch and lands via PR with green CI.
- **Governance:** Public repo since `2026-12-26`; `main` protected (PR + `CI success` + "CodeQL merge protection" blocking HIGH/CRITICAL alerts, admins included, no force push/delete); secret scanning + push protection, Dependabot alerts (monthly, `PR #40`, `PR #55`), private vulnerability reporting, and external fork approval enabled. Independent Go modules at `services/collector-go/go.mod` and `services/telegram-bot-go/go.mod` (stdlib-only, no `go.sum`; never add root `go.mod`).
- **Recent Deltas (Dec 2026):**
  - **Constitution `v2.0.0` & Feature `005` (`005-telegram-bot-go`, `PR #54`, `#55`, `T001–T034`):** Merged, deployed, and cut over in production on `2026-12-31`. Replaced the legacy n8n `telegram-command-bot` (cold starts `2026-12-28`–`12-31`, `n=25`, median `105.5s`, range `41.6–127.3s`; gen1 `74.8s`, gen2 `66.3s` with `>160s` spikes) with standalone stdlib-only Go Cloud Run service `services/telegram-bot-go/` (no `go.sum`, `forbidigo` float/print/text-logger bans, digest-pinned distroless non-root image). Prod cutover smoke test: cold-start `/price` **`11.9s`** (bot boot `~0.2s`, `/prices/compare` `11.0s` — well within `SC-001` / `003 SC-002 <= 30s`), warm `/preco` **`2.0s`**, `/watch` **`3.1s`**, unknown command **`0.5s`**, 1 request per command, zero 5xx. Retired `workflows/n8n/telegram-command-bot.json` and `docs/assets/n8n-telegram-command-bot.png` from git and deleted the prod n8n workflow, `spawnops_telegram_dedup` Data Table, and its webhook credential (rolling back to n8n requires re-importing the JSON from commit `2b70300` and recreating both). CI, CodeQL (`services/*/go.*`), Dependabot, `deploy.yml` (3 custom images + scale-to-zero check), Terraform (`sa-telegram-bot`, 2 new secrets → 7 total, `telegram.auto.tfvars`, 4 services in `monitoring`), `SECURITY.md`, `.env.example`, and bilingual docs updated in parity.
  - **Monitoring as Code (`004`, `PR #47`, `#53`, `#55`):** `infra/terraform/modules/monitoring` manages 4 alert policies (DLQ, Cloud Run 5xx, Scheduler failures, 7h silent collection), optional email channel (`monitoring.auto.tfvars`), and 15-tile operations dashboard across all 4 Cloud Run services (`collector-go`, `analytics-py`, `n8n`, `telegram-bot-go`; alerting cost ceiling `~US$ 1.75/month`, not before `2027-09-01`). `T024` 48h prod verification (`2026-12-28`–`12-30 18:50 UTC`) passed all criteria (`No changes` drift, 9/9 collections, 18/18 Scheduler 200s, `0` billable metrics, `0` false positives, 2 real incidents [DLQ smoke + n8n 503 on `2026-12-29 18:48 UTC` alerted in 4.5m], email underscores/`<placeholders>` intact); runbooks use `join("\n", [...])` for Windows CRLF checkouts; `PR #53` aligned `5xx` closing-time copy (5-min clean window while alive; `auto_close` only when data stops) and was applied in prod `2026-12-31 14:23 UTC`.
  - **Security & CI (`PR #46`, `#48`, `#55`):** CI enforces `GO_COVERAGE_MIN=85` on both Go modules alongside Python 85%; CodeQL (`security-extended` for Go, Python, Actions) runs on PRs, `main`, and weekly; all 3 custom Dockerfiles pin base images by digest (`trivy image` blocks fixable HIGH/CRITICAL before push); `analytics-py` emits HSTS/`nosniff`/frame-deny/no-referrer/strict CSP headers and refuses to start on Cloud Run if `OPERATOR_API_TOKEN` has `< 32` chars or surrounding whitespace.
  - **`analytics-py` logging & SQLAlchemy 2.1 (`PR #50`, `#51`, `#52`):** `PR #50` emits structured JSON for server errors/uncaught exceptions (`test_server_logging.py` enforces zero plain-text lines); `PR #51` bumped Constitution to `v1.2.1` (SQLAlchemy 2.1+ floor); `PR #52` pins `sqlalchemy[asyncio]>=2.1,<2.2` and migrates to `postgresql.distinct_on`.
  - **Performance (`PR #45`):** `analytics-py` precompiles stdlib `.pyc` and enables Cloud Run `startup_cpu_boost` (applied `2026-12-28 14:30 UTC`; `2026-12-29` check showed no gain during collections and too few isolated cold-start samples to conclude).
  - **`collector-go` & `n8n 3.4.4`:** Go 1.27 (`go.mod` min `1.26.0`, `PR #31`), `golang.org/x/net v0.64.0` (`PR #36`), shared Pub/Sub schema contract test (`event_contract_test.go`). n8n runs gzip-recompressed Artifact Registry mirror (`R-006`, tiered Trivy gate), Neon `n8n` DB (`POOL_SIZE=10`, `IDLE_CONNECTION_TIMEOUT=900000`, `PING_TIMEOUT_MS=30000`, `N8N_SCHEDULER_ENABLED=false`, `N8N_CONCURRENCY_PRODUCTION_LIMIT=1`, `/healthz/readiness` `failure_threshold=46`, `R-005`), and runs exclusively `deal-alert-dispatcher.json` via `n8n-dispatch-alerts` on `15 */6 * * *` (`n8n_dispatch_paused=false`, `R-003`).
  - **Local dev & docs (`PR #43`, `#49`, `#55`):** root `.env.example`, `SECURITY.md`, bilingual `README*.md`, `docs/*.md`, and community files (`CONTRIBUTING*.md`, `CODE_OF_CONDUCT*.md`, issue/PR templates).
- **Open Architect Items & Upgrade Triggers:**
  - **Feature `001–005` complete:** No remaining `v1.0.0` implementation blockers; ready for release tagging or next Spec Kit feature cut from `main`.
  - **`analytics-py` cold-start (`PR #45`):** `2026-12-29` measurement showed no gain during collections (`12` boots, median `13.7s`) and too few isolated cold-start samples (`3` boots, `2.6–6.1s`) to conclude; continue observing under natural traffic only (do not probe).
  - **Operational invariants to keep in mind:** For any new Cloud Run service, run `terraform apply` **before** merging the PR (`deploy.yml` fails if the service or SA does not exist yet); Cloud Scheduler can occasionally report a 502 for a slow n8n 200; compare rate-limit key (rightmost `X-Forwarded-For`) assumes direct `run.app` access (verified live `2026-12-03`).
  - **Upgrade triggers (`003 research.md`):** Neon PG 16 → 17 (`R-005`); drop `N8N_SCHEDULER_ENABLED=false` before legacy scheduler removal (`R-005`); external `n8nio/runners` sidecar before internal runner removal (`R-007`).

## Canonical Architecture & Production Invariants

```text
Scheduler (0 */6 * * *, OIDC, retry=0) -> POST /internal/collect -> collector-go (Go 1.27, min=0, max=2, conc=8, IAM)
  reads GCS active-listings.json (R-001) | rate limits: Steam 2s, GOG 500ms, Epic 1s
  -> Pub/Sub raw-game-prices (DLQ: raw-game-prices-dlq, max 5) -> OIDC Push /internal/pubsub/price-collected
  -> analytics-py (Python 3.12, FastAPI, min=0, max=5) -> Neon PG 16 (Alembic 0001, 0002) + GCS manifest export
     └─ cache-miss only: GET /internal/v1/search -> collector-go (IAM/OIDC, <=4s/store, 20m cache)

Telegram (Secret-Token) -> POST /webhook/telegram -> telegram-bot-go (Go 1.27, stdlib-only, min=0, max=1, conc=8, 256Mi, cpu_idle=true, timeout=35s)
  ├─ constant-time X-Telegram-Bot-Api-Secret-Token + numeric owner_chat_id + in-memory update_id dedup (/healthz, /health)
  └─ sync HTTP -> analytics-py (GET /api/v1/prices/compare, POST /api/v1/catalog/watch) -> Telegram sendMessage (HTML)

Scheduler (15 */6 * * *, OIDC) -> /webhook/spawnops-dispatch-alerts -> n8n 3.4.4 (min=0, max=1, cpu_idle=true, conc=1, Neon `n8n` DB)
  └─ deal-alert-dispatcher.json (Google tokeninfo OIDC 401 gate, limit=20, Ack check -> 200/500)
```

Production invariants complementing the Constitution:

- **Sync Search (`R-004`):** 20m `price_search_cache` (written only on zero storefront failures); `<=4s`/storefront (`COLLECTOR_SEARCH_TIMEOUT_SECONDS=9`); per-caller rate limit (`10 req/min` default, bounds `1..100` req / `10..3600s`, `requests <= window`, rightmost `X-Forwarded-For` with IPv6 `/64` grouping, before validation).
- **Interactive Telegram Bot (`005`):** Stdlib-only Go module (no `go.sum`, `forbidigo` float ban); scale-to-zero (`min=0`, `max=1`, `conc=8`, `256Mi`, `cpu_idle=true`, `timeout=35s`); `<= 20s` `/prices/compare`, `<= 15s` `/catalog/watch`, dedicated `5s` `sendMessage` budget (`max(compare, watch) + send <= 25s`), `context.WithoutCancel` + `8s` `server.Shutdown` grace; redirects disabled + `1 MiB` response cap + URL/token redaction on all errors; fail-closed startup validation (`TELEGRAM_BOT_TOKEN` `^[0-9]+:[A-Za-z0-9_-]+$`, `TELEGRAM_WEBHOOK_SECRET` `>= 32` `[A-Za-z0-9_-]`, `OPERATOR_API_TOKEN` `>= 32` printable ASCII no whitespace, numeric `TELEGRAM_OWNER_CHAT_ID` from gitignored `telegram.auto.tfvars`, `ALLOW_INSECURE_ANALYTICS_URL` forbidden when `K_SERVICE` is set); always returns HTTP `200 {"ok": true}` after secret auth (HTTP `403` on missing/invalid secret before reading body, zero API calls/replies on non-owner chat); bounded in-memory `update_id` dedup (TTL 15m, max 1,000 entries); integer-cent formatting only; HTML-escaped (`&`, `<`, `>`) replies; no raw upstream errors/tokens leaked.
- **Money, Idempotency & Alerts:** Zero floats anywhere (including n8n JS and `telegram-bot-go`); exact string-to-cents (`ParseDecimalPriceToCents`); `UNIQUE (event_id)` + `ON CONFLICT DO NOTHING`; state-change suppression via `last_alerted_price_cents`; frozen 24h same-currency `cross_store_context`; delivery backoff `5m->30m->2h->6h` -> `dead_letter`; `/alerts/pending` orders least-attempted first; n8n `responseMode: "responseNode"` for `cpu_idle=true`.
- **Auth & Secrets:** All 7 runtime secrets (`NEON_DATABASE_URL`, `NEON_DIRECT_DATABASE_URL`, `OPERATOR_API_TOKEN`, `N8N_DB_PASSWORD`, `N8N_ENCRYPTION_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`) live only in Secret Manager; operator/env values live in gitignored `*.auto.tfvars` (`budget.auto.tfvars`, `n8n.auto.tfvars`, `monitoring.auto.tfvars`, `telegram.auto.tfvars`). `sa-github-deploy` has `roles/iam.serviceAccountUser` and `roles/run.developer` on `collector-go`, `analytics-py`, and `telegram-bot-go`, no billing IAM (`budget.tf` via operator ADC), and no roles on `n8n`/`sa-n8n`; `sa-n8n` reads only its 2 secrets; `sa-telegram-bot` reads only `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, and `OPERATOR_API_TOKEN`. `collector-go` grants `roles/run.invoker` only to `scheduler_invoker_sa` and `analytics_sa`. `n8n` uses `allUsers` + `N8N_BLOCK_ENV_ACCESS_IN_NODE=true` + `N8N_WEBHOOK_URL` + fail-closed in-workflow OIDC auth. Operator writes/acks require Bearer token (`>= 32` chars, no surrounding whitespace on Cloud Run); `store_url` enforces HTTPS per-storefront allowlists + `.`/`..` rejection. `analytics-py` emits HSTS/`nosniff`/frame-deny/no-referrer/strict CSP headers (including 500 responses; `/docs` and `/redoc` allow only their CDN assets), and all 3 custom Dockerfiles pin base images by digest.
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
