# SpawnOps — Architect Instructions (Antigravity / agy)

## Architecture & Governance

Incorporate and strictly enforce all architectural constraints, FinOps limits, and security rules defined in:
@[Constitution](.specify/memory/constitution.md)

Every specification, plan, contract, and review MUST include an explicit compliance check against Constitution Principles I–VI (current version: `v1.1.1`).

## Project Status & Active Feature

- **Stage:** Phase 1 architecture, contracts, data model, and TDD task breakdown are complete; implementation has not started yet (pre-implementation handoff to Builder).
- **Active Feature:** `specs/001-game-price-radar/` (tracked in `.specify/feature.json`).
  - `spec.md` — Functional specification & acceptance criteria
  - `plan.md` — Phase 1 serverless implementation plan
  - `research.md` — Architectural & FinOps trade-off decisions
  - `data-model.md` — Neon PostgreSQL 16 schema, constraints, and alert state transitions
  - `tasks.md` — Dependency-ordered TDD task list
  - `quickstart.md` — Local validation & quality-gate runbook
  - `contracts/` — Canonical schemas & OpenAPI specs:
    - `pubsub-raw-game-prices.schema.json` (`PriceCollectedEvent` v1.0)
    - `catalog-manifest.schema.json` (`active-listings.json` v1.0)
    - `analytics-api.openapi.yaml` (OpenAPI 3.1 for `analytics-py`)
    - `collector-internal.openapi.yaml` (OpenAPI 3.1 for `collector-go`)
- **Repository Note:** A root stub `go.mod` (`github.com/Jos3Vitor34/spawn-ops`) currently exists at the repo root, whereas the canonical Go module belongs in `services/collector-go/go.mod`. Keep this alignment in mind during reviews and migration tasks.
- **Root Documentation:** `README.md` (EN), `README.pt-BR.md` (PT-BR), and Apache 2.0 `LICENSE` are required by Principle V/VI and still pending creation during Phase 1 delivery.

## Canonical Architecture & Key Phase 1 Decisions

Polyglot, 100% serverless, event-driven monorepo anchored on GCP (`< US$ 10.00/month`, Phase 1 projected at `$0.00–$1.50/month`):

```text
Cloud Scheduler (0 */6 * * *, OIDC)
  └─► POST /internal/collect ──► collector-go (Go 1.23+, Cloud Run min=0)
                                    │ reads active-listings.json from GCS (R-001)
                                    │ rate-limited HTTP (Steam & GOG, BRL/USD)
                                    ▼ publishes PriceCollectedEvent
                         Pub/Sub: raw-game-prices (DLQ: raw-game-prices-dlq, max 5 attempts)
                                    │ OIDC Push (POST /internal/pubsub/price-collected)
                                    ▼
                         analytics-py (Python 3.12+, FastAPI, Cloud Run min=0)
                                    ├─► Neon Serverless PostgreSQL 16 (async SQLAlchemy 2.0 + Alembic)
                                    ├─► GCS active-listings.json (exported on catalog writes)
                                    └─► n8n workflows (workflows/n8n/) ──► Discord & Telegram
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

## Spec-Driven Development (Spec Kit)

- **Lifecycle:** `specify → clarify → plan → tasks → analyze / checklist / converge → implement`.
- **Skills & Templates:** Spec Kit skills live in `.agents/skills/speckit-*/SKILL.md`; templates live in `.specify/templates/`; PowerShell helpers live in `.specify/scripts/powershell/*.ps1`.
- **Quality Gates (for planning & review verification):**
  - Go (`services/collector-go/`): `go vet ./...`, `golangci-lint run`, `go test -race ./...`, `govulncheck ./...`
  - Python (`services/analytics-py/`): `ruff check .`, `ruff format --check .`, `mypy --strict`, `pytest --cov --cov-fail-under=85`, `pip-audit`
  - Terraform (`infra/terraform/`): `terraform fmt -check`, `terraform validate`
  - Repo/CI Security: `gitleaks`, `Trivy`

## Language & Communication Policy

- **Chat & Explanations:** Always communicate with the user in Brazilian Portuguese (PT-BR).
- **Spec Kit & Technical Artifacts:** Write 100% of `spec.md`, `plan.md`, `tasks.md`, contracts, diagrams, commits, and technical identifiers strictly in English.
- **Public Root Docs:** Maintain `README.md` (EN) and `README.pt-BR.md` (PT-BR) with full content parity.
