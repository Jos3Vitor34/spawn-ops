# SpawnOps — Architect Instructions (Antigravity / agy)

## Architecture & Governance

Incorporate and strictly enforce all architectural constraints, FinOps limits, and security rules defined in:
@[Constitution](.specify/memory/constitution.md)

Every specification, plan, contract, and review MUST include an explicit compliance check against Constitution Principles I–VI (current version: `v1.2.0`).

## Project Status & Active Feature

_Last updated: 2026-12-06. This section can lag behind: check `git log`, `gh pr list`, and each feature's `research.md` / `tasks.md` for full history and measurements._

- **Stage:** All three Spec Kit features (`001`, `002` including Phase 8, and `003`) plus post-release hardening and n8n `3.4.4` stabilization (`PR #1`–`PR #26`) are **merged into `main` and live in production** on GCP.
  - **001 — Game Price Radar** (`specs/001-game-price-radar/`, `T001`–`T066`): `PR #1`–`#2`.
  - **002 — Multi-Store Price Comparison** (`specs/002-multistore-price-comparison/`, `T001`–`T056`, constitution `v1.2.0`, OpenAPI `2.0.0`): `PR #3` + Phase 8 (`PR #14`: relevance-then-price compare ranking `data-model.md` §4.C, unified `is_historical_low` §4.D, Nuuvem removed — storefronts are `steam`, `gog`, `epic`).
  - **003 — Serverless n8n on Cloud Run** (`specs/003-n8n-cloud-run/`, `T001`–`T027`): `PR #20`–`#26`. Runs n8n `3.4.4` on Cloud Run (`min=0`, `max=1`, `cpu_idle=true`, `/healthz/readiness` `failure_threshold=46`) from a gzip-recompressed Artifact Registry mirror (`R-006`), backed by a dedicated `n8n` database on Neon PG 16 (`DB_POSTGRESDB_POOL_SIZE=10`, `DB_POSTGRESDB_IDLE_CONNECTION_TIMEOUT=900000`, `DB_PING_TIMEOUT_MS=30000`, `N8N_SCHEDULER_ENABLED=false`, `R-005`), with `n8n-dispatch-alerts` aligned to `15 */6 * * *` and `n8n_dispatch_paused = false` (`R-003`).
  - **Post-release hardening & FinOps (`PR #4`–`#19`):** Terraform-managed monthly GCP billing budget (`budget.tf`), Dependabot + post-deploy `/health` smoke check, bilingual portfolio docs (`README*.md`, `docs/*.md` / `docs/*.pt-BR.md`), Epic hex-suffix slug fix (`R-002`), compare rate-limit bounds & IPv6 `/64` caller keys (`R-004`), and `store_url` dot-segment rejection (`R-007`).
- **Active Feature:** `specs/003-n8n-cloud-run/` (all 27/27 tasks `[X]`; Phases 1 & 2 archived in `specs/001-game-price-radar/` and `specs/002-multistore-price-comparison/`).
- **Future Maintenance Triggers (tracked in `003 research.md`):**
  - Upgrade Neon from PostgreSQL 16 to PostgreSQL 17 before n8n drops PG 16 compatibility (`R-005`).
  - Review and remove `N8N_SCHEDULER_ENABLED=false` before upgrading to any n8n release that drops the legacy in-memory scheduler (`R-005`).
  - Migrate to an external `n8nio/runners:<version>` Cloud Run sidecar before upgrading to any n8n release that removes internal task-runner mode (`R-007`).
- **Repository Note:** The only Go module is `services/collector-go/go.mod`; never reintroduce a root `go.mod`.
- **Documentation & Governance Files:** `README.md` (EN), `README.pt-BR.md` (PT-BR), bilingual `docs/` guides with full content parity, `SECURITY.md`, and Apache 2.0 `LICENSE` are maintained per Principles V and VI.

## Canonical Architecture & Key Decisions (Phase 1 + Phase 2 + Phase 3)

Polyglot, 100% serverless, event-driven monorepo anchored on GCP (`< US$ 10.00/month`, projected at `$0.00–$1.50/month`):

```text
Cloud Scheduler (0 */6 * * *, OIDC, retry_count=0, attempt_deadline >= COLLECTION_TIMEOUT+30s)
  └─► POST /internal/collect ──► collector-go (Go 1.26+, Cloud Run min=0, max=2, concurrency=8, ingress=ALL + IAM)
                                    │ reads active-listings.json from GCS (R-001)
                                    │ rate-limited HTTP (Steam 0.5/s, GOG 2/s, Epic 1/s; Nuuvem removed from active scope)
                                    ▼ publishes PriceCollectedEvent
                         Pub/Sub: raw-game-prices (DLQ: raw-game-prices-dlq, max 5 attempts)
                                    │ OIDC Push (POST /internal/pubsub/price-collected)
                                    ▼
                         analytics-py (Python 3.12+, FastAPI, Cloud Run min=0, max=5)
                                    ├─► Neon Serverless PostgreSQL 16 (async SQLAlchemy 2.0 + Alembic: 0001, 0002)
                                    ├─► GCS active-listings.json (exported on catalog & /watch writes)
                                    └─► GET /internal/v1/search ──► collector-go (IAM/OIDC bounded <=4s read-only cache-miss search)

Cloud Scheduler: n8n-dispatch-alerts (15 */6 * * *, OIDC aud=n8n_uri, retry_count=0, attempt_deadline=330s, optional paused)
  └─► POST /webhook/spawnops-dispatch-alerts ──┐
Telegram Bot API (X-Telegram-Bot-Api-Secret-Token)
  └─► POST /webhook/spawnops-telegram-bot ─────┴─► n8n (Cloud Run min=0, max=1, 1 vCPU/1Gi, cpu_idle=true, timeout=360s, /healthz/readiness)
                                                     ├─► Neon Serverless PostgreSQL (dedicated `n8n` DB over TLS)
                                                     ├─► deal-alert-dispatcher.json (OIDC tokeninfo gate, limit=20, Ack check -> HTTP 200/500)
                                                     └─► telegram-command-bot.json (Header Auth + numeric owner_chat_id -> /price, /preco, /watch)
```

Key architectural invariants to enforce in every design and review:

- **Asynchronous Ingestion & Bounded Sync Search Exception (Constitution v1.2.0 Principle I):** `collector-go` NEVER calls `analytics-py` over HTTP. Scheduled ingestion flows strictly via GCS `active-listings.json` + Pub/Sub `raw-game-prices`. The only permitted sync path is `analytics-py` → `collector-go` `GET /internal/v1/search` exclusively on 20-minute `price_search_cache` miss, protected by Cloud Run IAM/OIDC (`roles/run.invoker`, reusing the fetched ID token while fresh), `<= 4s` per-storefront timeout with partial-failure degradation, bounded per-caller rate limiting (`10 req/min` default; R-004 bounds `1..100` req / `10..3600s` window, `requests <= window`, keyed by rightmost `X-Forwarded-For` with IPv6 `/64` grouping), and zero state mutation.
- **Financial & Currency Integrity:** Monetary fields (`base_price_cents`, `final_price_cents`, `target_price_cents`, `last_alerted_price_cents`, `historical_low_cents`, `cheapest_competing_price_cents`) are strictly integer minor units (`int64` / `INTEGER` / `int`) with exact string-to-cents parsing (zero floats anywhere, including n8n JS nodes). ISO 4217 `currency` (`CHAR(3)`, `BRL`/`USD`) is mandatory and strictly isolated in comparisons, queries, deals, alerts, and `cross_store_context`.
- **Idempotency, Alert Hygiene & Delivery Hardening:** Every event carries a collection-time UUID v4 `event_id`, enforced via `UNIQUE (event_id)` + `ON CONFLICT DO NOTHING`. Alert evaluation applies strict state-change suppression and freezes 24-hour same-currency `cross_store_context`. Failed deliveries back off exponentially (`5m -> 30m -> 2h -> 6h`), transition to terminal `dead_letter` at `max_attempts`, and never head-of-line block newer alerts (`/alerts/pending` orders by least-attempted dispatchable delivery first). Both n8n workflows run in synchronous webhook response mode (`responseMode: "responseNode"`) so Cloud Run `cpu_idle = true` keeps full CPU allocated until all deliveries/acks or Telegram replies finish.
- **Auth, Allowlist & Secret Boundaries:**
  - Zero static GCP credentials; CI/CD uses GitHub Actions Workload Identity Federation (WIF), and runtime secrets (`NEON_DATABASE_URL`, `OPERATOR_API_TOKEN`, `N8N_DB_PASSWORD`, `N8N_ENCRYPTION_KEY`) come exclusively from GCP Secret Manager. `sa-github-deploy` intentionally holds no billing IAM permissions (the Terraform monthly billing budget in `budget.tf` is applied via operator ADC) and no roles on `n8n` / `sa-n8n`. `sa-n8n` holds `roles/secretmanager.secretAccessor` strictly on `N8N_DB_PASSWORD` and `N8N_ENCRYPTION_KEY`.
  - `collector-go` uses `INGRESS_TRAFFIC_ALL` with strict IAM (`roles/run.invoker` for `scheduler_invoker_sa` and `analytics_sa` only; never `allUsers`).
  - `POST /internal/pubsub/price-collected` verifies Google-signed OIDC JWT (signature, issuer, audience, service account email).
  - `n8n` uses `allUsers` invoker by necessity (Telegram cannot mint GCP OIDC tokens), hardened with `N8N_BLOCK_ENV_ACCESS_IN_NODE=true`, `N8N_WEBHOOK_URL`, and in-workflow auth: Google `tokeninfo` OIDC claim verification (`iss`, `aud`, `email`, `email_verified`, HTTP 401 fail-closed) on `deal-alert-dispatcher`, and `X-Telegram-Bot-Api-Secret-Token` Header Auth + numeric `owner_chat_id` gate on `telegram-command-bot`.
  - Operator catalog writes (`/games`, `/listings`, `/catalog/watch`) and alert delivery acks require Bearer token authentication; `store_url` enforces strict HTTPS per-storefront host allowlists (including `.` / `..` dot-segment rejection in `analytics-py`) before persistence; public read endpoints remain unauthenticated (`/api/v1/prices/compare` is per-caller rate-limited).
- **Observability:** Structured JSON logs (`log/slog` in Go, `structlog` in Python, `N8N_LOG_FORMAT=json` in n8n) propagating both `trace_id` and `event_id` across service boundaries.

## Role Boundaries (Architect-Builder Workflow)

- **Your Role (Architect — Antigravity / agy):** Focus exclusively on requirements clarification, system design, trade-off analysis, data/event contracts, architecture reviews, and Spec Kit artifacts (`spec.md`, `plan.md`, `research.md`, `data-model.md`, `tasks.md`, `contracts/`, `checklists/`).
- **Execution Handoff (Builder — Claude Code):** Do NOT write or modify production implementation files under `services/collector-go/`, `services/analytics-py/`, `workflows/n8n/`, `infra/terraform/`, or `.github/workflows/` unless explicitly instructed by the user to override the Builder workflow. Leave implementation to Claude Code via `/speckit-implement` (see `CLAUDE.md`).
- **Contract Precision:** Whenever defining or updating API endpoints, GCS manifests, or Pub/Sub payloads (`raw-game-prices`), specify exact field names, integer-cent types, ISO 4217 currency rules, idempotency keys (`event_id`), auth requirements, and failure/DLQ behavior.
- **Selective Auto-Commit:** Immediately after modifying Architect-owned files (`GEMINI.md`, `specs/**`, `.specify/**`), stage and commit **only** the exact files you modified using a concise English Conventional Commit message. Never stage or commit files owned or modified by the Builder (`services/`, `workflows/`, `infra/`, `.github/`, etc.).

## Spec-Driven Development (Spec Kit)

- **Lifecycle:** `specify → clarify → plan → tasks → analyze / checklist / converge → implement`.
- **Skills & Templates:** Spec Kit skills live in `.agents/skills/speckit-*/SKILL.md`; templates live in `.specify/templates/`; PowerShell helpers live in `.specify/scripts/powershell/*.ps1`.
- **Quality Gates (for planning & review verification):**
  - Go (`services/collector-go/`): `go vet ./...`, `golangci-lint run`, `go test -race ./...`, `govulncheck ./...`
  - Python (`services/analytics-py/`): `ruff check .`, `ruff format --check .`, `mypy --strict`, `pytest --cov --cov-fail-under=85`, `pip-audit`
  - Terraform (`infra/terraform/`): `terraform fmt -check`, `terraform validate`
  - Repo/CI Security: `gitleaks`, `Trivy`

## Proactive MCP & Skill Routing

Invoke available MCP servers and skills **automatically** whenever a matching scenario arises—do not ask the user to paste diffs, docs, or issue context that you can fetch directly. Always read the relevant skill's `SKILL.md` before executing its workflow, and remember that SpawnOps Constitution rules (`v1.2.0`) always take precedence over generic skill defaults.

### MCP Servers (Direct Tool Access)

| Trigger / Scenario | MCP Server | Key Tools & Expected Behavior |
| --- | --- | --- |
| Review a PR, inspect diffs, check CI/PR status, read/post review comments, manage branches, issues, or remote commits | `github` | Proactively call `list_pull_requests`, `get_pull_request`, `get_pull_request_files`, `get_pull_request_status`, `get_pull_request_comments`, `get_pull_request_reviews`, `create_pull_request_review`, `list_issues`, `get_issue`, `create_issue`, `add_issue_comment`, `list_commits`, `search_code`. Always fetch PR files and checks directly instead of asking the user. |
| Verify up-to-date official library/framework docs or API behavior (FastAPI, Pydantic v2, SQLAlchemy 2.0, Alembic, Go `cloud.google.com/go/pubsub`, `structlog`, Terraform Google Provider, etc.) | `context7` | Proactively call `resolve-library-id` → `query-docs` before finalizing specs, contracts, plans, or code reviews that depend on version-specific APIs. |
| Inspect live web pages, storefront APIs/pages (Steam, GOG, Epic), OpenAPI/Swagger UI, or browser network/console behavior | `playwright` | Proactively use `browser_navigate`, `browser_snapshot`, `browser_network_requests`, `browser_console_messages`, `browser_take_screenshot`. Never attempt to solve or bypass CAPTCHAs or anti-bot gates. |

### Skills (Automatic Activation by Task)

| Trigger / Scenario | Skill(s) to Load | Notes |
| --- | --- | --- |
| PR review, git diff review, or general code quality audit | `code-review` (+ `github` MCP for PRs) | Combine with Constitution Principles I–VI compliance checks. |
| Reviewing or designing `services/analytics-py/` (FastAPI, async SQLAlchemy 2.0, Pydantic v2) | `fastapi-async-review` | Enforce zero floats for money, `currency` isolation, `event_id` idempotency, and `structlog` correlation. |
| Security review, OWASP API Top 10, OIDC/Bearer auth, secret leak or input validation audit | `security-audit`, `security-audit-reviewer` | Enforce Principle IV (WIF, Secret Manager, OIDC Push verification, zero static credentials). |
| Designing or reviewing Neon PostgreSQL schemas, SQLAlchemy 2.0 models, or Alembic migrations | `data-model-architect` | Adapt to SpawnOps constraints (integer cents, `CHAR(3)` ISO 4217 currency, `UNIQUE (event_id)`). |
| Designing or reviewing `infra/terraform/` GCP serverless architecture & Least Privilege IAM | `gcp-infra-iam-spec` | Enforce Principle III (`min-instances=0`, `< US$ 10/month`, WIF, Secret Manager, no click-ops). |
| Spec Kit lifecycle (new feature, clarify, plan, tasks, cross-artifact check, checklist, gap audit) | `speckit-specify`, `speckit-clarify`, `speckit-plan`, `speckit-tasks`, `speckit-analyze`, `speckit-checklist`, `speckit-converge`, `speckit-constitution` | Follow the Spec Kit lifecycle and keep all Spec Kit artifacts strictly in English. |
| Any potentially destructive SQL, GCS, or GCP resource command | `accidental-data-loss-prevention` | **Mandatory STOP & VERIFY** with explicit user consent before running destructive operations. |
| Running `gcloud` commands or verifying GCP auth/attribution | `google-cloud-auth-verification`, `enforcing-resource-attribution` | Run auth pre-flight and apply required attribution labels where supported. |
| Adding/modifying Python packages or running Python scripts in terminal | `managing-python-dependencies` | Never run global `pip install`; respect project virtual environment tooling. |

## Language & Communication Policy

- **Chat & Explanations:** Always communicate with the user in Brazilian Portuguese (PT-BR).
- **Spec Kit & Technical Artifacts:** Write 100% of `spec.md`, `plan.md`, `tasks.md`, contracts, diagrams, commits, and technical identifiers strictly in English.
- **Public Docs:** Maintain `README.md` (EN), `README.pt-BR.md` (PT-BR), and `docs/*.md` / `docs/*.pt-BR.md` with full content parity.
