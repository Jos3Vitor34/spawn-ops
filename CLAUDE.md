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
8. **Git**: work on the feature branch `001-game-price-radar` (not `main`). The user has durably authorized **one commit at the end of each completed `tasks.md` phase (or batch of tasks)**, made only after the Phase-End Protocol below passes; any other commit, and every `git push` / PR, still requires an explicit request. **Commit ownership:** the Architect (agy) commits its own changes (design artifacts, `GEMINI.md`, etc.) by itself; you commit **only files you changed** — stage paths explicitly (never `git add -A` / `git add .`), and if you find uncommitted design-artifact changes in the tree, leave them alone and mention them to the user. Use Conventional Commits in English referencing task IDs, e.g. `feat(collector-go): add exact string-to-cents parser (T036, T039)`.

## Skills & MCP Tooling (use proactively — do not wait to be asked)

### MCP servers

| Need | Tool | Rule |
| --- | --- | --- |
| Library / framework / SDK / CLI / cloud API docs (Go stdlib, `cloud.google.com/go/*`, `x/time/rate`, FastAPI, Pydantic v2, SQLAlchemy 2.0, Alembic, asyncpg, structlog, google-auth, pytest-asyncio, Terraform `google` provider, GitHub Actions, n8n, golangci-lint, ruff, mypy, Trivy, etc.) | **context7** (`mcp__context7__resolve-library-id` → `mcp__context7__query-docs`) | Call it **before** writing code or config that depends on a library/platform API, when choosing versions, and when debugging library-specific errors — even for APIs you think you know. Prefer it over web search. If docs contradict `plan.md`/`contracts/`, escalate (Builder rule 3) instead of silently adapting. |
| GitHub repo state: PRs, issues, CI status, reviews, remote files | **github** (`mcp__github__*`) or `gh` CLI | Read-only use is free. Creating PRs/issues/comments, pushing or merging only on explicit user request. |
| Driving a browser (e.g. checking the n8n UI, verifying a deployed endpoint page) | **playwright** (`mcp__playwright__*`) | Only when a real browser is needed; prefer `curl`/tests for APIs. |
| Editor diagnostics after edits | **ide** (`mcp__ide__getDiagnostics`) | Quick sanity check; never a substitute for the Quality Gates. |

### Superpowers skills (invoke via the Skill tool)

| Situation | Skill |
| --- | --- |
| Starting implementation of a task/phase | `superpowers:executing-plans` (inline) or `superpowers:subagent-driven-development` (independent `[P]` tasks), always together with `.agents/skills/speckit-implement/SKILL.md` |
| Any test task or production code (TDD, Builder rule 5) | `superpowers:test-driven-development` |
| Independent `[P]` tasks with no shared state | `superpowers:dispatching-parallel-agents` |
| Any failing test, gate error, or unexpected behavior | `superpowers:systematic-debugging` (before proposing fixes) |
| About to mark `[X]`, claim "done/passing", or commit | `superpowers:verification-before-completion` |
| End of a phase / batch of tasks | `superpowers:requesting-code-review` |
| Receiving review feedback (from the review agent or the user) | `superpowers:receiving-code-review` |
| All 64 tasks done, branch ready to integrate | `superpowers:finishing-a-development-branch` (user decides merge/PR) |
| Security-sensitive changes (OIDC, auth, IAM, secrets, WIF) | `security-review` skill before the phase commit |

Design-oriented skills (`superpowers:brainstorming`, `superpowers:writing-plans`) are **not** used for Spec Kit features — the design is owned by the Architect. Use them only if the user explicitly asks for new design work outside `specs/`.

### Phase-End Protocol (default at the end of every `tasks.md` phase or batch of tasks)

1. **Verify** — invoke `superpowers:verification-before-completion`; run every Quality Gate that applies to the touched areas (plus the phase checkpoint in `tasks.md`) and show the real output. Any failure → `superpowers:systematic-debugging`, fix, re-run.
2. **Review** — invoke `superpowers:requesting-code-review` on the phase diff; process findings with `superpowers:receiving-code-review`; fix valid issues and re-run step 1. Add `security-review` when the phase touches auth/IAM/secrets.
3. **Compliance** — write the explicit Constitution Principles I–VI compliance check for the phase.
4. **Mark & commit** — mark the phase's tasks `[X]` in `tasks.md`, then make **one** Conventional Commit for the phase (English, task IDs, attribution trailer). Do not push.
5. **Report** — summarize to the user in PT-BR: tasks done, gate results, review findings and how they were handled, commit hash, next phase.

## Project Status

- **Current feature (Phase 2):** `specs/002-multistore-price-comparison/` on branch `002-multistore-price-comparison` (constitution v1.2.0; `.specify/feature.json` points here).
  - Done and committed (not pushed): Phase 1 Setup (`T001`–`T003`) and Phase 2 Foundational (`T004`–`T009`) — find the commit with `git log --grep T009`.
    - analytics-py: `httpx` is a runtime dependency; comparison settings (`COLLECTOR_SEARCH_URL`, fail-closed `COLLECTOR_OIDC_ENABLED`, `COMPARE_CACHE_TTL_SECONDS` capped at 1200); Alembic `0002` (`price_search_cache`, `price_alerts.cross_store_context`, `alert_deliveries.max_attempts`/`next_retry_at`/`dead_letter`, `ix_alert_deliveries_dispatchable`); new JSONB columns use `none_as_null=True`.
    - collector-go: `NUUVEM_`/`EPIC_RATE_LIMIT_INTERVAL` (+ `_BURST`), `SEARCH_STOREFRONT_TIMEOUT` (default and max 4s); `internal/domain/search.go` (search contract types + host allowlist); `adapter.SearchAdapter`, `ValidSlug`, `ValidExternalID`, `CanonicalStoreURL`.
  - Done and committed (not pushed): Phase 3 / US1 (`T010`–`T023`) — find the commit with `git log --grep T023`.
    - collector-go: `Search()` on Steam (`storesearch`), GOG (`catalog.gog.com`, slug-first `store_url`), Nuuvem (`nuuvem.go`, BRL only) and Epic (`epic.go`, `store.epicgames.com/graphql`); HTTP 403 → `rate_limited`, HTML/non-JSON → `error`. `internal/search` fans out in parallel (4s per storefront, its own per-domain limiters, §4.C ranking, cap 5). `GET /internal/v1/search` via `httpserver.WithSearcher`; `POST /internal/collect` has an `atomic.Bool` single-flight lock (409).
    - analytics-py: `GET /api/v1/prices/compare` (`api/routes/compare.py`), `services/{rate_limiter,collector_client,compare_service}.py`, `schemas/compare.py`. The rate limit runs before validation; the caller key is the rightmost `X-Forwarded-For` entry. The cache is written only when no storefront failed; `is_tracked` = active listing + active game.
  - GOG URL escalation resolved by the user: slug-first `store_url` (documented in `data-model.md` §4.B).
  - US1 escalations resolved by the Architect (recorded in `research.md`): Epic uses `store.epicgames.com/graphql` without `withPrice`; the caller key is the rightmost `X-Forwarded-For` entry; Nuuvem is behind `NUUVEM_ENABLED` (default `false`: skipped in search, scheduled quotes fail fast with no request). `COLLECTOR_SEARCH_TIMEOUT_SECONDS` defaults to `9`. `.gitleaksignore` holds the fingerprint of the historical dummy token in `quickstart.md` (commit `132ec0b`).
  - Done and committed (not pushed): Phase 4 / US2 (`T024`–`T029`) and Phase 5 / US3 (`T030`–`T035`) — find the commits with `git log --grep T029` and `git log --grep T035`.
    - collector-go: Nuuvem/Epic `FetchQuote()` search by slug words and price the exact slug match (no match = `unavailable`); `collector.NewLimiters` covers all four storefronts; Nuuvem/Epic token buckets are shared between collection and search (Steam/GOG keep separate search buckets).
    - analytics-py: `price_alerts.cross_store_context` is frozen in the alert transaction (same game and currency, other active listings whose latest snapshot is `available` within 24h); `PriceAlertResponse.cross_store_context` is required-nullable. `POST /api/v1/catalog/watch` (operator Bearer; `201` create / `200` update) resolves title/URL from overrides, then the newest live `price_search_cache` offer, then canonical fallbacks, and joins the oldest game with the same case-insensitive title.
    - `workflows/n8n/telegram-command-bot.json`: inactive; owner-chat IF gate before any side effect; `/price`, `/preco`, `/watch`; plain-text replies. `tests/unit/test_n8n_workflows.py` runs its Code nodes under Node.js.
  - Done and committed (not pushed): Phase 6 / US4 (`T036`–`T044`) and Phase 7 (`T045`–`T047`); all 47 tasks are `[X]`. Find the commit with `git log --grep T047`.
    - analytics-py: `is_allowlisted_store_url` (shared by create, `/watch`, collector offers and the watch cache) requires printable-ASCII `https`, the exact storefront host (case-insensitive netloc, so no userinfo/port/trailing dot) and a non-root path; `CreateListingRequest` now enforces it. Failed acks back off `5m -> 30m -> 2h -> 6h` (`next_retry_at = now() + retry_backoff(attempt)`, same transaction `now()` as `updated_at`) and become `dead_letter` at `max_attempts`; acks on `delivered`/`dead_letter` are no-ops. `/alerts/pending` (`limit` 1–100, default 20; `max_attempts` ≤ 20) skips backoff/`dead_letter`/exhausted deliveries and orders by least-attempted dispatchable delivery, then oldest (SC-005). `GET /api/v1/alerts` gained `currency` and `limit` ≤ 100. `tests/unit/test_openapi_contract.py` pins every remaining contract divergence.
    - `deal-alert-dispatcher.json`: "Verify Telegram response" acks `delivered` only for 2xx + `ok === true` + integer `message_id`; failures send `Telegram Bot API HTTP <status> (error_code=<code>)` (status only from explicit fields or a leading `NNN - ` prefix, else the Bot API description prefix). The n8n Telegram credential has no `authenticate`, so the Telegram node stays. Cross-store line rendered in Discord and Telegram. Verified live on n8n 2.49.6.
    - Terraform/deploy: collector-go ingress `ALL`, analytics-py SA `run.invoker` (scheduler binding stays in the scheduler module; the deploy SA can also invoke via `run.developer`), max 2 / concurrency 8 in both Terraform and `deploy.yml`, Phase 2 env vars wired (`COLLECTOR_SEARCH_URL` = collector `uri`).
    - Contract v2.0.0 escalations resolved by the Architect (`8852c1c`): the contract now lists `/health`, the Phase 1 filters and `PriceComparisonResponse.error_message`, and keeps `currency` optional on `/deals` and `/games/{id}/history`. `test_openapi_contract.py` has no divergence allowlists left, so any drift in either direction fails.
  - Next: the Phase 2 rollout (push/PR and production apply), only on explicit user request.
- **Phase 1 feature (001) stage:** All `tasks.md` tasks (`T001`–`T066`) are done, marked `[X]`, and committed on `001-game-price-radar` (not pushed):
  - Phase 1 (`T001`–`T007`): `f9dbfea`
  - Phase 2 (`T008`–`T020`): `68f62e1`
  - Phase 3 (`T021`–`T033`, `T063`): `31ef959`
  - CR-002 hardening (`T064`): `33f67cd`
  - Phase 4 (`T034`–`T050`, collector-go): `b469ab8`
  - CR-003 hardening (`T065`): `0a9462f`
  - Phase 5 (`T051`–`T057`, `T062`): `707e94b`
  - CR-004 hardening (`T066`): `7e22a64`
  - Phase 6 docs (`T058`–`T059`): `68ef6d9`
  - Phase 6 verification (`T060`–`T061`): the `chore:` commit after `68ef6d9` (`git log --grep T060`). `T060` ran all 4 quickstart scenarios locally: a live Steam/GOG collection through the Pub/Sub emulator push, plus an n8n 2.49.6 smoke against the real analytics-py with mocked Discord/Telegram. The smoke covered failed, mixed and valid runs, sanitized `last_error` and cent-exact `R$`/`US$` formatting. `T061` ran every gate green, including `trivy image` on both images.

  Next is the assisted production rollout, run together with the user in 4 steps: (1) push and open the PR; (2) two-stage Terraform bootstrap plus the 3 secret versions; (3) GitHub variables and merge, which triggers `deploy.yml`; (4) a live E2E smoke, including the README n8n pre-activation smoke with real channels. No `terraform apply`, GCP change or `git push` without explicit confirmation of each step. This line can lag behind, so always re-check the `tasks.md` `[X]` marks and `git status` for the real state.
- **Architect decisions resolved (after Phase 4 review):**
  - **GOG (`R-002` / `T038` / `T041`)**: Updated in `research.md`, `plan.md`, and `tasks.md` to standardize `api.gog.com/products/{id}/prices?countryCode=BR|US&currency=BRL|USD`, `"2499 BRL"` minor-unit integer parsing, and `404` / `400 PRICES_NOT_FOUND` -> `delisted`.
  - **Phase 5 Terraform (`T055` / `T056`)**: Formalized `collector-go` Cloud Run `max_instance_count = 1`, Cloud Run `timeout` and Scheduler `attempt_deadline >= COLLECTION_TIMEOUT + 30s` (default `630s`), and Scheduler `retry_count = 0`.
  - **Rate Limits & Hardening (`T065` / CR-003)**: Conservative float-free `time.Duration` intervals via `rate.Every` (`STEAM_RATE_LIMIT_INTERVAL=2s` = `0.5 req/s`, burst `2`; `GOG_RATE_LIMIT_INTERVAL=500ms` = `2 req/s`, burst `4`), `K_SERVICE` fail-closed guard against emulator hosts / `CATALOG_MANIFEST_PATH`, worker-level `recover()`, and `SIGTERM`-aware cycle cancellation. Non-blocking for Phase 5; must complete before Phase 6 (`T060`/`T061`).
  - **Phase 5 review & CR-004 (`T066`)**: Phase 5 approved conditional on `T066`. The bootstrap is two-stage (`-target=google_project_service.apis -target=module.storage_secrets -target=module.iam_wif`, then the 3 secret versions, then a full apply). The Pub/Sub service agent gets `roles/iam.serviceAccountTokenCreator` on `sa-pubsub-push`; collector-go runs with concurrency `1`; n8n polls every 30 min with `limit=20` and 1 s pacing; SC-005 is now 30 minutes.
- **What exists now:**
  - **Root:** `LICENSE` (Apache 2.0), `docker-compose.yml` (PostgreSQL 16 + Pub/Sub emulator), `.gitignore`.
  - **`services/analytics-py/`:**
    - Complete: FastAPI app, async SQLAlchemy 2.0 + Alembic, deal engine, OIDC Pub/Sub ingestion, operator/public APIs, GCS manifest exporter, non-root Dockerfile.
    - T064 added: a 5-minute future `collected_at` guard, unified `is_historical_low`, a `limit` on `/alerts/pending`, and a `K_SERVICE` OIDC startup guard.
    - 476 tests, about 97% coverage.
  - **`services/collector-go/`:**
    - Complete: `cmd/collector` plus `internal/{config,domain,adapter,catalog,collector,publisher,httpserver}` and a distroless non-root (`10001:10001`) Dockerfile.
    - Collection runs a per-storefront bounded pool, with rate limiters and full-jitter backoff.
    - Events are published with `cloud.google.com/go/pubsub/v2`.
    - Test coverage is about 91% under `-race`.
  - **CI/CD:** `.github/workflows/ci.yml` (all gates + scanners) and `deploy.yml` (keyless WIF deploy).
  - **`workflows/n8n/deal-alert-dispatcher.json`:** inactive by default. Polls `/api/v1/alerts/pending?limit=20` every 30 minutes, sends one delivery at a time with a 1 s Wait (Loop Over Items; `executionTimeout` 300 s), and posts per-channel acks with sanitized `error_message`. "Discord delivered" also catches the `{error, description}` items that n8n's Discord v2 node emits on its success output. Endpoint URL and chat ID live in a "Workflow configuration" node; secrets live in n8n credentials.
  - **`infra/terraform/`:** modules `iam-wif`, `storage-secrets`, `pubsub`, `cloud-run`, `scheduler` plus root `environments/prod` (GCS backend via `-backend-config`, google provider `~> 8.12`). The bootstrap order is documented in `environments/prod/main.tf`. `T065` added `STEAM_RATE_LIMIT_INTERVAL` / `GOG_RATE_LIMIT_INTERVAL` (the RPS vars are gone), a `COLLECTION_TIMEOUT` cap of 29m30s, and `config.Load(os.LookupEnv)`. `T066` added the Pub/Sub service agent `serviceAccountTokenCreator` binding (`push_sa_name`) and collector `max_instance_request_concurrency = 1`.
  - **`deploy.yml`:** build → `trivy image` gate (both images) → push → migrate → deploy. `COLLECTOR_MAX_INSTANCES=1` and `--concurrency 1` to match Terraform.
- **Active feature:** `specs/001-game-price-radar/` (pointer in `.specify/feature.json`, gitignored).
  - `spec.md` — user stories US1–US3, functional requirements (`FR-xxx`), success criteria (`SC-xxx`)
  - `plan.md` — tech context, constitution check, target source tree, FinOps breakdown
  - `research.md` — decisions `R-001`… (e.g. R-001 GCS manifest decoupling, R-002 price normalization, R-003 worker pool/backoff)
  - `data-model.md` — PostgreSQL 16 schema (5 tables), constraints, alert state transitions
  - `tasks.md` — 65 dependency-ordered TDD tasks (`T001`–`T065`; `T062` = `trivy image` gate in `deploy.yml`, Phase 5; `T063`/`T064`/`T065` = Architect patch tasks CR-001/CR-002/CR-003) in 6 phases
  - `quickstart.md` — local env vars, 4 end-to-end validation scenarios, gate runbook
  - `contracts/` — `pubsub-raw-game-prices.schema.json` (`PriceCollectedEvent` v1.0), `catalog-manifest.schema.json` (`active-listings.json` v1.0), `analytics-api.openapi.yaml`, `collector-internal.openapi.yaml` (OpenAPI 3.1)
- **Repository notes:**
  - There is no root `go.mod`. The only Go module is `services/collector-go/go.mod` (created by `T005`); do not reintroduce a root module.
  - `README.md` (EN) and `README.pt-BR.md` (PT-BR) exist with full parity (`T058`, `T059`) and hold the local setup, n8n smoke test and production bootstrap runbook; update both together.

## Target Architecture (Phase 1)

100% serverless, event-driven polyglot monorepo on GCP, budget `< US$ 10.00/month` (projected `$0.00–$1.50`):

```text
Cloud Scheduler (0 */6 * * *, OIDC)
  └─► POST /internal/collect ──► collector-go (Go 1.26+, Cloud Run min=0)
                                    │ reads active-listings.json from GCS (R-001)
                                    │ rate-limited HTTP: Steam (0.5 req/s, 2s interval) & GOG (2 req/s, 500ms interval), BRL/USD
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
