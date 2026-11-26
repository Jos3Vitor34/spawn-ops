# SpawnOps — Architect Instructions (Antigravity / agy)

## Architecture & Governance

Incorporate and strictly enforce all architectural constraints, FinOps limits, and security rules defined in:
@[Constitution](.specify/memory/constitution.md)

Every specification, plan, contract, and review MUST include an explicit compliance check against Constitution Principles I–VI (current version: `v1.1.1`).

## Project Status & Active Feature

- **Stage:** Phase 1 implementation (`001-game-price-radar`, `T001`–`T066`, 66/66 tasks) is **100% complete and APPROVED** by final Architect sign-off (`T066`/CR-004 `7e22a64`, Phase 6 docs `68ef6d9`, local E2E & repo-wide gates `1a3aa08`). **Authorized for Production Rollout (Steps 1–4)**: (1) push branch and open PR; (2) two-stage Terraform bootstrap + 3 Secret Manager versions; (3) configure GitHub repository variables and merge to `main` (triggers `deploy.yml`); (4) live production E2E verification + n8n pre-activation smoke test on real channels.
- **Active Feature:** `specs/001-game-price-radar/` (tracked in `.specify/feature.json`).
  - `spec.md` — Functional specification & acceptance criteria
  - `plan.md` — Phase 1 serverless implementation plan
  - `research.md` — Architectural & FinOps trade-off decisions
  - `data-model.md` — Neon PostgreSQL 16 schema, constraints, and alert state transitions
  - `tasks.md` — Dependency-ordered TDD task list (66/66 `[X]`)
  - `quickstart.md` — Local validation & quality-gate runbook
  - `contracts/` — Canonical schemas & OpenAPI specs:
    - `pubsub-raw-game-prices.schema.json` (`PriceCollectedEvent` v1.0)
    - `catalog-manifest.schema.json` (`active-listings.json` v1.0)
    - `analytics-api.openapi.yaml` (OpenAPI 3.1 for `analytics-py`)
    - `collector-internal.openapi.yaml` (OpenAPI 3.1 for `collector-go`)
- **Repository Note:** The former root stub `go.mod` has been removed. The only Go module is `services/collector-go/go.mod`; no root Go module should be reintroduced.
- **Root Documentation:** `README.md` (EN), `README.pt-BR.md` (PT-BR) with full content parity, and Apache 2.0 `LICENSE` are delivered and verified per Principles V and VI.
- **Phase 2 Backlog (Deferred / Escalated Items):**
  - **Alert Delivery Retry Backoff & Head-of-Line Prevention** (escalated during Phase 6 E2E): `GET /api/v1/alerts/pending` currently orders oldest-first without per-delivery retry backoff; with n8n polling `limit=20` every 30 minutes, 20 persistently failing alerts can delay newer alerts by up to ~2.5 hours until `max_attempts=5` is exhausted. Add `next_retry_at` exponential backoff in `alert_deliveries` / `/api/v1/alerts/pending` and preserve/expose the Telegram HTTP error code in `workflows/n8n/deal-alert-dispatcher.json` whenever n8n surfaces it.
  - **Strict Storefront Host Allowlist for `store_url`** (deferred from CR-003): enforce per-storefront domain allowlist validation on `store_url` in `analytics-py` (currently operator-authenticated and never fetched by `collector-go`).

## Canonical Architecture & Key Phase 1 Decisions

Polyglot, 100% serverless, event-driven monorepo anchored on GCP (`< US$ 10.00/month`, Phase 1 projected at `$0.00–$1.50/month`):

```text
Cloud Scheduler (0 */6 * * *, OIDC, retry_count=0, attempt_deadline >= COLLECTION_TIMEOUT+30s)
  └─► POST /internal/collect ──► collector-go (Go 1.26+, Cloud Run min=0, max=1, concurrency=1)
                                    │ reads active-listings.json from GCS (R-001)
                                    │ rate-limited HTTP (Steam 0.5 req/s & GOG 2 req/s, BRL/USD)
                                    ▼ publishes PriceCollectedEvent
                         Pub/Sub: raw-game-prices (DLQ: raw-game-prices-dlq, max 5 attempts)
                                    │ OIDC Push (POST /internal/pubsub/price-collected)
                                    ▼
                         analytics-py (Python 3.12+, FastAPI, Cloud Run min=0)
                                    ├─► Neon Serverless PostgreSQL 16 (async SQLAlchemy 2.0 + Alembic)
                                    ├─► GCS active-listings.json (exported on catalog writes)
                                    └─◄ n8n workflows (workflows/n8n/, 30-min poll, limit=20) ──► Discord & Telegram
```

Key architectural invariants to enforce in every design and review:

- **Zero Sync Coupling (R-001):** `collector-go` NEVER calls `analytics-py` over HTTP. `analytics-py` exports `active-listings.json` to a private GCS bucket on catalog writes; `collector-go` reads that manifest from GCS and publishes results exclusively to Pub/Sub `raw-game-prices`.
- **Financial & Currency Integrity:** Monetary fields (`base_price_cents`, `final_price_cents`, `target_price_cents`, `last_alerted_price_cents`) are strictly integer minor units (`int64` / `INTEGER` / `int`) with exact string-to-cents parsing (zero floats anywhere). ISO 4217 `currency` (`CHAR(3)`, Phase 1: `BRL`, `USD`) is mandatory and strictly isolated in queries, deals, and alerts.
- **Idempotency & Alert Hygiene:** Every event carries a collection-time UUID v4 `event_id`, enforced via `UNIQUE (event_id)` + `ON CONFLICT DO NOTHING`. Alert evaluation applies strict state-change suppression so repeated snapshots at the same price never emit duplicate notifications.
- **Auth & Secret Boundaries:**
  - Zero static GCP credentials; CI/CD uses GitHub Actions Workload Identity Federation (WIF), and runtime secrets (`NEON_DATABASE_URL`, `OPERATOR_API_TOKEN`) come exclusively from GCP Secret Manager.
  - `POST /internal/collect` requires Cloud Run IAM (`roles/run.invoker`).
  - `POST /internal/pubsub/price-collected` verifies Google-signed OIDC JWT (signature, issuer, audience, service account email).
  - Operator catalog writes and alert delivery acks require Bearer token authentication; public read endpoints remain unauthenticated.
- **Observability:** Structured JSON logs (`log/slog` in Go, `structlog` in Python) propagating both `trace_id` and `event_id` across service boundaries.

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

Invoke available MCP servers and skills **automatically** whenever a matching scenario arises—do not ask the user to paste diffs, docs, or issue context that you can fetch directly. Always read the relevant skill's `SKILL.md` before executing its workflow, and remember that SpawnOps Constitution rules (`v1.1.1`) always take precedence over generic skill defaults.

### MCP Servers (Direct Tool Access)

| Trigger / Scenario | MCP Server | Key Tools & Expected Behavior |
| --- | --- | --- |
| Review a PR, inspect diffs, check CI/PR status, read/post review comments, manage branches, issues, or remote commits | `github` | Proactively call `list_pull_requests`, `get_pull_request`, `get_pull_request_files`, `get_pull_request_status`, `get_pull_request_comments`, `get_pull_request_reviews`, `create_pull_request_review`, `list_issues`, `get_issue`, `create_issue`, `add_issue_comment`, `list_commits`, `search_code`. Always fetch PR files and checks directly instead of asking the user. |
| Verify up-to-date official library/framework docs or API behavior (FastAPI, Pydantic v2, SQLAlchemy 2.0, Alembic, Go `cloud.google.com/go/pubsub`, `structlog`, Terraform Google Provider, etc.) | `context7` | Proactively call `resolve-library-id` → `query-docs` before finalizing specs, contracts, plans, or code reviews that depend on version-specific APIs. |
| Inspect live web pages, storefront APIs/pages (Steam, GOG), OpenAPI/Swagger UI, or browser network/console behavior | `playwright` | Proactively use `browser_navigate`, `browser_snapshot`, `browser_network_requests`, `browser_console_messages`, `browser_take_screenshot`. Never attempt to solve or bypass CAPTCHAs or anti-bot gates. |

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
- **Public Root Docs:** Maintain `README.md` (EN) and `README.pt-BR.md` (PT-BR) with full content parity.
