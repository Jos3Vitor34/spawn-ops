# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## SpawnOps — Execution Rules (Builder)

Strictly follow all principles, stack standards, security requirements, and cost limits defined in the project constitution (current version **v1.1.1**):
@.specify/memory/constitution.md

Every implementation change and PR must include an explicit compliance check against Constitution Principles I–VI.

## Your Role: Builder (Claude Code)

SpawnOps uses an **Architect → Builder** workflow:

- **Architect — Antigravity / agy** (instructions in `GEMINI.md`): owns requirements, system design, trade-offs, and all Spec Kit design artifacts (`spec.md`, `plan.md`, `research.md`, `data-model.md`, `contracts/`, `checklists/`, `tasks.md`).
- **Builder — Claude Code (you)**: executes the approved task list. You own production implementation under `services/collector-go/`, `services/analytics-py/`, `workflows/n8n/`, `infra/terraform/`, `.github/workflows/`, plus root files (`LICENSE`, `README.md`, `README.pt-BR.md`, `docker-compose.yml`, `.gitignore`).

Builder rules:

1. **Execute, don't redesign.** Implement exactly what `tasks.md` specifies, using the file paths, names, types, and behaviors from `plan.md`, `data-model.md`, and `contracts/`. The contracts are canonical — code must match them, not the other way round.
2. **Do not edit design artifacts** (`spec.md`, `plan.md`, `research.md`, `data-model.md`, `contracts/`, `checklists/`, `constitution.md`). The only allowed change in `tasks.md` is marking completed tasks as `[X]`.
3. **Stop and escalate** when a task is ambiguous, contradicts a contract/the data model/the constitution, or cannot be implemented as written (e.g. an external API behaves differently than documented). Report the conflict to the user in PT-BR with a concrete proposal; do not silently deviate. Fixes to design artifacts go back to the Architect.
4. **Follow task order and dependencies** (see "Dependencies & Execution Order" in `tasks.md`). Tasks marked `[P]` may run in parallel; phase checkpoints must pass before moving on.
5. **TDD is non-negotiable**: for every test task (`T012`, `T015`, `T018`, `T019`, `T021`, `T023`, `T026`–`T028`, `T034`, `T036`–`T038`, `T042`, `T044`–`T045`, `T048`), write the test, run it, and confirm it **fails for the right reason** before touching the implementation file.
6. **Verify before claiming done**: run the relevant quality gates (below) and show the real output. A task is only `[X]` when its tests and gates pass.
7. **Spec Kit execution**: when asked to implement, read and follow `.agents/skills/speckit-implement/SKILL.md` (it runs `check-prerequisites.ps1 -Json -RequireTasks -IncludeTasks`, gates on checklists, and walks `tasks.md`).
8. **Git**: work on the feature branch `001-game-price-radar` (not `main`). Commit only when the user asks. Use Conventional Commits in English referencing task IDs, e.g. `feat(collector-go): add exact string-to-cents parser (T036, T039)`.

## Project Status

- **Stage:** Phase 1 design is complete (spec, research, plan, data model, contracts, TDD task breakdown). **Implementation has not started** — no services, tests, CI, or Terraform exist yet. Next step is `tasks.md` Phase 1 (Setup, `T001`–`T007`).
- **Active feature:** `specs/001-game-price-radar/` (pointer in `.specify/feature.json`, gitignored).
  - `spec.md` — user stories US1–US3, functional requirements (`FR-xxx`), success criteria (`SC-xxx`)
  - `plan.md` — tech context, constitution check, target source tree, FinOps breakdown
  - `research.md` — decisions `R-001`… (e.g. R-001 GCS manifest decoupling, R-002 price normalization, R-003 worker pool/backoff)
  - `data-model.md` — PostgreSQL 16 schema (5 tables), constraints, alert state transitions
  - `tasks.md` — 61 dependency-ordered TDD tasks (`T001`–`T061`) in 6 phases
  - `quickstart.md` — local env vars, 4 end-to-end validation scenarios, gate runbook
  - `contracts/` — `pubsub-raw-game-prices.schema.json` (`PriceCollectedEvent` v1.0), `catalog-manifest.schema.json` (`active-listings.json` v1.0), `analytics-api.openapi.yaml`, `collector-internal.openapi.yaml` (OpenAPI 3.1)
- **Repository notes:**
  - There is no root `go.mod` (the former stub was removed). The only Go module will be `services/collector-go/go.mod`, created by task `T005`; do not reintroduce a root module.
  - `LICENSE` (Apache 2.0), `README.md`, and `README.pt-BR.md` do not exist yet (`T002`, `T058`, `T059`).

## Target Architecture (Phase 1)

100% serverless, event-driven polyglot monorepo on GCP, budget `< US$ 10.00/month` (projected `$0.00–$1.50`):

```text
Cloud Scheduler (0 */6 * * *, OIDC)
  └─► POST /internal/collect ──► collector-go (Go 1.23+, Cloud Run min=0)
                                    │ reads active-listings.json from GCS (R-001)
                                    │ rate-limited HTTP: Steam (1 req/s) & GOG (2 req/s), BRL/USD
                                    ▼ publishes PriceCollectedEvent
                         Pub/Sub: raw-game-prices (DLQ: raw-game-prices-dlq, max 5 attempts)
                                    │ OIDC push → POST /internal/pubsub/price-collected
                                    ▼
                         analytics-py (Python 3.12+, FastAPI, Cloud Run min=0)
                                    ├─► Neon serverless PostgreSQL 16 (async SQLAlchemy 2.0 + Alembic)
                                    ├─► GCS active-listings.json (exported after catalog writes)
                                    └─◄ n8n (workflows/n8n/) polls pending alerts ──► Discord & Telegram
```

Planned source layout (full tree in `plan.md` → "Project Structure"):

- `services/collector-go/` — `cmd/collector/main.go`; `internal/{adapter,catalog,collector,config,domain,httpserver,publisher}`; distroless Dockerfile; `.golangci.yml`. Deps: stdlib `net/http` + `log/slog`, `cloud.google.com/go/pubsub`, `cloud.google.com/go/storage`, `golang.org/x/sync/errgroup`, `golang.org/x/time/rate`, `github.com/google/uuid`.
- `services/analytics-py/` — package `src/spawnops_analytics/{api,core,db,schemas,services}`, `alembic/`, `tests/{unit,integration}`, `pyproject.toml`. Deps: fastapi, uvicorn, pydantic v2 (strict), sqlalchemy[asyncio] 2.0, asyncpg, alembic, structlog, google-auth, google-cloud-storage; tests with pytest, pytest-asyncio, httpx.
- `workflows/n8n/deal-alert-dispatcher.json` — polls `GET /api/v1/alerts/pending`, sends Discord/Telegram, acks per channel.
- `infra/terraform/` — modules `iam-wif`, `storage-secrets`, `pubsub`, `cloud-run`, `scheduler`; root env `environments/prod/`.
- `.github/workflows/` — `ci.yml` (all gates + scanners), `deploy.yml` (keyless WIF deploy).

## Cross-Cutting Invariants (enforce in every task)

- **Zero sync coupling (R-001):** `collector-go` never calls `analytics-py` over HTTP. It reads the catalog from the GCS manifest and publishes only to Pub/Sub `raw-game-prices`.
- **Integer cents only:** `base_price_cents`, `final_price_cents`, `target_price_cents`, `last_alerted_price_cents` are `int64` (Go) / `StrictInt` (Pydantic) / `Integer` (SQLAlchemy) / `INTEGER` (Postgres) / `integer` (JSON). No floats anywhere — decimal strings (GOG) are parsed with exact string-to-cents arithmetic (`ParseDecimalPriceToCents`, never `strconv.ParseFloat`). n8n formats cents without float drift.
- **Currency isolation:** mandatory ISO 4217 `currency` (`CHAR(3)`; Phase 1: `BRL`, `USD`). Never compare or aggregate across currencies; reject `event.currency != listing.currency`.
- **Idempotency & alert hygiene:** UUID v4 `event_id` generated at collection time; `UNIQUE (event_id)` + `INSERT ... ON CONFLICT DO NOTHING`. Strict state-change suppression via `last_alerted_price_cents` (no duplicate alerts for repeated snapshots).
- **Auth boundaries:** `/internal/collect` → Cloud Run IAM (`roles/run.invoker`). `/internal/pubsub/price-collected` → verify Google OIDC JWT (signature, issuer, audience, SA email); `PUBSUB_OIDC_VERIFY=false` only for local dev. Operator writes and delivery acks → Bearer `OPERATOR_API_TOKEN` (constant-time compare). Public read endpoints are unauthenticated.
- **Secrets:** no static credentials or SA JSON keys anywhere. CI/CD uses GitHub Actions WIF; runtime secrets (`NEON_DATABASE_URL`, `OPERATOR_API_TOKEN`) come from Secret Manager. Local values live in `.env.local` (gitignored) — never commit them.
- **Logging:** structured JSON (`log/slog` / `structlog`) with `trace_id` and `event_id` on every entry, propagated across the Pub/Sub boundary (message attributes).
- **FinOps:** Cloud Run `min-instances=0`; no always-on compute or Cloud SQL.

## Local Development

- Dependencies: `docker-compose.yml` (task `T003`) → PostgreSQL 16 (`postgres:16-alpine`, port 5432) and Pub/Sub emulator (port 8085). Integration tests run against real PostgreSQL 16 — never SQLite.
- Environment variables for both services are listed in `specs/001-game-price-radar/quickstart.md` §2.
- Run: `alembic upgrade head` then `uvicorn spawnops_analytics.main:app --port 8000` (in `services/analytics-py/`); `go run ./cmd/collector` (in `services/collector-go/`, port 8080).
- Host is Windows: Spec Kit helpers are PowerShell (`.specify/scripts/powershell/*.ps1`).

## Quality Gates (all must pass before a task is marked done / before commit)

- **Go** (`services/collector-go/`): `go vet ./...`, `golangci-lint run`, `go test -race ./...`, `govulncheck ./...`
  - Single test: `go test -race -run TestName ./internal/pkg`
- **Python** (`services/analytics-py/`): `ruff check .`, `ruff format --check .`, `mypy --strict .`, `pytest --cov --cov-fail-under=85`, `pip-audit`
  - Single test: `pytest tests/unit/test_file.py::test_name`
- **Terraform** (`infra/terraform/`): `terraform fmt -check -recursive`, `terraform validate`, `trivy config infra/terraform/`
- **Repo / CI**: `gitleaks detect --source .`, `trivy fs .`

## Spec-Driven Development (Spec Kit)

Lifecycle: **specify → clarify → plan → tasks → analyze / checklist / converge → implement**. The project uses the `agy` integration, so command definitions live in `.agents/skills/speckit-*/SKILL.md` (not as Claude Code slash commands) — when asked to run a Spec Kit step, read the matching `SKILL.md` and follow it. As Builder, your primary step is `speckit-implement`; run design steps (`specify`, `clarify`, `plan`, `tasks`, `constitution`) only when the user explicitly asks.

- Helper scripts: `.specify/scripts/powershell/` (`check-prerequisites.ps1`, `setup-plan.ps1 -Json`, `setup-tasks.ps1`, `create-new-feature.ps1`).
- Templates: `.specify/templates/`. Feature artifacts: `specs/NNN-short-name/`.

## Language & Communication Policy

- **Chat & explanations:** always communicate with the user in Brazilian Portuguese (PT-BR).
- **Code & repository artifacts:** 100% English — source code, identifiers, comments, docstrings, log messages, tests, commit messages, Terraform/SQL/YAML/n8n JSON, and Spec Kit artifacts (Principle VI).
- Root docs: `README.md` (EN) and `README.pt-BR.md` (PT-BR) with full content parity; update both together. License: Apache 2.0.
