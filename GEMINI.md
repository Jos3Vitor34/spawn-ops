# SpawnOps — Architect Instructions (Antigravity / agy)

## Architecture & Governance

Incorporate and strictly enforce all architectural constraints, FinOps limits, and security rules defined in:
@[Constitution](.specify/memory/constitution.md)

Every specification, plan, contract, and review MUST include an explicit compliance check against Constitution Principles I–VI (current version: `v1.2.0`).

## Project Status & Active Feature

_Last updated: 2026-12-06._

- **Stage:** All three Spec Kit features (`001`, `002` including Phase 8, and `003`) plus post-release hardening and the n8n `3.4.4` upgrade (`PR #1`–`PR #23`) are **merged into `main` and LIVE in production** on GCP.
  - **Phase 1 (`001-game-price-radar`, `T001`–`T066`, 66/66 tasks):** Merged into `main` (`PR #1`) + post-smoke hardening (`PR #2`).
  - **Phase 2 (`002-multistore-price-comparison`, `T001`–`T056`, 56/56 tasks):**
    - **Core Phase 2 (`T001`–`T047`, `PR #3`, `d6ecbe2`):** `collector-go` + `analytics-py` on Cloud Run via `deploy.yml`, Terraform IAM/ingress/scaling applied, Alembic `0002` applied on Neon, n8n workflows active, and end-to-end OIDC multi-store comparison smoke-verified.
    - **Phase 8 Post-Release Refinements (`T048`–`T056`, `PR #14`, `35c46d8`):** Relevance-then-price compare ranking + GOG/Epic non-game filtering (`data-model.md` §4.C), mathematically unified `is_historical_low` semantics across `/deals`, `/history`, and alerts (`data-model.md` §4.D), Nuuvem removed from all layers (`steam`, `gog`, `epic` only; `research.md` R-002), `deploy.yml` ordered to roll out `collector-go` before `analytics-py`, `NUUVEM_*` Terraform env vars removed, and Phase 8 n8n workflows re-imported in production.
  - **Phase 3 (`003-n8n-cloud-run`, `T001`–`T027`, 27/27 tasks):**
    - **Serverless n8n on Cloud Run (`PR #20`, `0f57777`):** Provisioned `google_cloud_run_v2_service.n8n` (`min=0`, `max=1`, `cpu=1`, `memory=1Gi`, `cpu_idle=true`, `startup_cpu_boost=true`, `/healthz/readiness` startup probe, dedicated `n8n` DB on Neon over TLS, least-privilege `sa-n8n` + Secret Manager `N8N_DB_PASSWORD`/`N8N_ENCRYPTION_KEY`, `N8N_BLOCK_ENV_ACCESS_IN_NODE=true`), `n8n-dispatch-alerts` Cloud Scheduler job (`*/30 * * * *`, OIDC), and synchronous webhook workflows (`responseMode: "responseNode"`) for both `deal-alert-dispatcher.json` (Google `tokeninfo` OIDC gate) and `telegram-command-bot.json` (`X-Telegram-Bot-Api-Secret-Token` Header Auth + numeric `owner_chat_id` gate). Live on Cloud Run since 2026-12-05 using a gzip-recompressed Artifact Registry mirror (`n8n_image` in gitignored `n8n.auto.tfvars`, per `003 research.md` R-006).
    - **Dispatcher Ack Check Fix (`PR #21`, `953357d`):** Added pre-response `Ack check` on `Loop over deliveries` done output so `deal-alert-dispatcher.json` fails with HTTP `500` (sanitized error) instead of `200 OK` if any `Report delivery status` call fails (`003 contracts/n8n-webhooks.md` §1).
    - **n8n 3.4.4 Upgrade (`PR #22`, `PR #23`, rolled out 2026-12-05):** Bumped Terraform `n8n_image` default from `1.123.103` to `3.4.4` (gzip-recompressed Artifact Registry mirror in prod, R-006), replaced deprecated `WEBHOOK_URL` with `N8N_WEBHOOK_URL` (`FR-004`, not compatible with n8n 1.x), raised `/healthz/readiness` `failure_threshold` to `46` (~240 s startup budget for single-transaction major-version migrations, R-005), kept Neon PG 16 under 3.x compatibility support with PG 17 recommended for future upgrades (R-005), and deferred external `n8nio/runners` sidecar until n8n removes internal task-runner mode (R-007).
    - **Post-Upgrade Idle DB Pool, Ping & Scheduler Tuning (`R-005` updated 2026-12-05):** Rolled out `DB_POSTGRESDB_POOL_SIZE=10`, `DB_POSTGRESDB_IDLE_CONNECTION_TIMEOUT=900000`, and `DB_PING_TIMEOUT_MS=30000` (`n8n-00006-cwj`), which still left a ~3–8 min post-cold-start `503` window in production; approved activating `N8N_SCHEDULER_ENABLED=false` (Terraform rollout & live cold-start window verification pending) with a mandatory exit trigger before any n8n release that drops the in-memory scheduler.
    - **Post-Collection Alert Dispatch Schedule & Declarative Pause (`R-001`/`R-003`/`R-005` updated 2026-12-06, branch `infra/n8n-dispatch-schedule`):** Because each n8n wakeup keeps Neon active ~20 min (~15–16 min Cloud Run idle + 2 s DB keepalive ping + 5 min Neon auto-suspend), `*/30 * * * *` drove ~4 CU-h/day (~120 CU-h/month, exceeding Neon's 100 CU-h/month free tier). Approved changing `n8n-dispatch-alerts` default schedule to `15 */6 * * *` (4 runs/day, ~10 CU-h/month, 15 min after `0 */6 * * *` collection), exposing `n8n_dispatch_paused` (default `false`) in Terraform to eliminate console pause drift, and accepting the coarser 6-hour retry sweep and `limit=20` (80 alerts/day) cap.
  - **Post-Phase 2 Polish, FinOps IaC & Production Hardening (`PR #4`–`PR #19`):**
    - **FinOps Billing Budget as IaC (`PR #13`):** Monthly GCP billing budget (`google_billing_budget.monthly`, 50%/90%/100% thresholds, `prevent_destroy = true`, credits excluded) declared in `infra/terraform/environments/prod/budget.tf` (applied via operator ADC using gitignored `budget.auto.tfvars`; `sa-github-deploy` intentionally has no billing IAM).
    - **Supply-Chain & Release Hygiene (`PR #4`, `PR #6`–`#9`):** Added `SECURITY.md`, post-deploy `/health` smoke check in `deploy.yml`, OpenAPI `2.0.0` metadata sync with zero-drift `test_openapi_contract.py`, and `.github/dependabot.yml` (weekly grouped updates for `github-actions`, `gomod`, `uv`, `docker`, and `terraform`, with Python Docker image pinned to `3.12`).
    - **Portfolio Docs & Bilingual Guides (`PR #10`–`PR #12`, `PR #15`, `PR #17`, `PR #19`):** Restructured `README.md` / `README.pt-BR.md` into a portfolio overview with CI/Deploy badges, live Cloud Run API demo, production screenshots (`docs/assets/`), and running cost, backed by dedicated EN/PT-BR guides under `docs/` (`architecture`, `decisions`, `api`, `local-development`, `deployment`, `n8n`), plus live Cloud Run `X-Forwarded-For` rate-limit key verification recorded.
    - **Epic Quote Suffix Fix (`PR #16`, `6821651`):** Epic scheduled quotes drop a trailing 6-character hex disambiguation suffix containing a digit from search keywords (`balatro-f56b77` → `balatro`; `002 research.md` R-002), fixing Balatro `product_not_found` errors (66/66 scheduled listings publishing cleanly in production).
    - **Compare Rate-Limit & Deferred Review Hardening (`PR #18`, `46ede0d`):** Enforced R-004 bounds (`COMPARE_RATE_LIMIT_REQUESTS` `1..100`, `COMPARE_RATE_LIMIT_WINDOW_SECONDS` `10..3600`, `requests <= window`) in `Settings` and Terraform HCL cross-variable validation (alongside `search_storefront_timeout` `100ms..4s`); normalized `caller_key` (IPv4 as-is, IPv4-mapped IPv6 as IPv4, other IPv6 and `client_host` fallback by `/64` without zone ID); rejected `.` / `..` path segments (including percent-encoded and `\`-separated) in `analytics-py` `store_url` allowlist; enabled collector OIDC ID token reuse while fresh; hardened Alembic `0002` downgrade for `dead_letter` rows (`attempt_count` raised to Phase 1 poll cap `10`); declared `pyyaml` and `types-pyyaml` dev dependencies.
- **Active Feature:** `specs/003-n8n-cloud-run/` (tracked in `.specify/feature.json`; Phases 1 & 2 archived in `specs/001-game-price-radar/` and `specs/002-multistore-price-comparison/`).
  - `spec.md` — Functional specification & acceptance criteria (US1–US4, FR-001–FR-011, SC-001–SC-006)
  - `plan.md` — Phase 3 serverless n8n implementation plan
  - `research.md` — Cloud Run billing, `responseNode`, OIDC/Telegram auth, Neon PG 16/17 & startup probe, gzip mirror, and task-runner trade-offs (R-001–R-007)
  - `tasks.md` — Dependency-ordered TDD task list (27/27 `[X]`)
  - `quickstart.md` — Local validation, production bootstrap, upgrade, and smoke-test runbook
  - `contracts/n8n-webhooks.md` — Canonical authenticated webhook contracts (Cloud Scheduler OIDC dispatcher & Telegram command bot)
  - `checklists/requirements.md` — Spec quality checklist
- **Open Architect Backlog (Low Priority):**
  - `002 data-model.md` §4.B / R-007 do not yet document the `.` / `..` dot-segment rejection rule, and `collector-go`'s `ValidAllowlistedStoreURL` does not yet mirror it (currently unreachable because `collector-go` only constructs URLs from regex-validated IDs and slugs).
  - Optional `n8n_image` Terraform validation rejecting 1.x image tags (now that `cloud-run/main.tf` sets `N8N_WEBHOOK_URL`, which n8n 1.x ignores).
  - Future n8n maintenance triggers: upgrade Neon from PG 16 to PG 17 before n8n drops PG 16 compatibility (`003 research.md` R-005), review and remove `N8N_SCHEDULER_ENABLED=false` before upgrading to any n8n release that drops the legacy in-memory scheduler (`003 research.md` R-005), and migrate to an external `n8nio/runners:<version>` sidecar before upgrading to any n8n release that removes internal task-runner mode (`003 research.md` R-007).
- **Repository Note:** The former root stub `go.mod` has been removed. The only Go module is `services/collector-go/go.mod`; no root Go module should be reintroduced.
- **Documentation & Governance Files:** `README.md` (EN), `README.pt-BR.md` (PT-BR), bilingual guides in `docs/` (`*.md` / `*.pt-BR.md`) with full content parity, `SECURITY.md`, and Apache 2.0 `LICENSE` are delivered and verified per Principles V and VI.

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
