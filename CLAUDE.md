# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## SpawnOps — Execution Rules (Builder)

Strictly follow all principles, stack standards, security requirements, and cost limits defined in the project constitution (current version **v2.0.0**):
@.specify/memory/constitution.md

Every implementation change and PR must include an explicit compliance check against Constitution Principles I–VI.

## Your Role: Builder (Claude Code)

SpawnOps uses an **Architect → Builder** workflow:

- **Architect — Antigravity / agy** (instructions in `GEMINI.md`): owns requirements, system design, trade-offs, and all Spec Kit design artifacts (`spec.md`, `plan.md`, `research.md`, `data-model.md`, `contracts/`, `checklists/`, `tasks.md`), plus `GEMINI.md`, `specs/**` and `.specify/**`.
- **Builder — Claude Code (you)**: executes the approved task list. You own production implementation under `services/collector-go/`, `services/telegram-bot-go/`, `services/analytics-py/`, `workflows/n8n/`, `infra/terraform/`, `.github/` (workflows, `dependabot.yml`, issue forms and the PR template), plus `docs/` and the root files (`LICENSE`, `README.md`, `README.pt-BR.md`, `SECURITY.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md` and their `.pt-BR.md` twins, `CLAUDE.md`, `docker-compose.yml`, `.env.example`, `.gitignore`, `.gitleaksignore`).

Builder rules:

1. **Execute, don't redesign.** Implement exactly what `tasks.md` specifies, using the file paths, names, types, and behaviors from `plan.md`, `data-model.md`, and `contracts/`. The contracts are canonical — code must match them, not the other way round.
2. **Do not edit design artifacts** (`spec.md`, `plan.md`, `research.md`, `data-model.md`, `contracts/`, `checklists/`, `constitution.md`). The only allowed change in `tasks.md` is marking completed tasks as `[X]`.
3. **Stop and escalate** when a task is ambiguous, contradicts a contract/the data model/the constitution, or cannot be implemented as written (e.g. an external API behaves differently than documented). Report the conflict to the user in PT-BR with a concrete proposal; do not silently deviate. Fixes to design artifacts go back to the Architect.
4. **Follow task order and dependencies** (see "Dependencies & Execution Order" in `tasks.md`). Tasks marked `[P]` may run in parallel; phase checkpoints must pass before moving on.
5. **TDD is non-negotiable**: for every test task in `tasks.md` (and for every bug fix), write the test, run it, and confirm it **fails for the right reason** before touching the implementation file.
6. **Verify before claiming done**: run the relevant quality gates (below) and show the real output. A task is only `[X]` when its tests and gates pass.
7. **Spec Kit execution**: when asked to implement, read and follow `.agents/skills/speckit-implement/SKILL.md` (it runs `check-prerequisites.ps1 -Json -RequireTasks -IncludeTasks`, gates on checklists, and walks `tasks.md`).
8. **Git**: never commit directly on `main`. Spec Kit features are built on their feature branch (`NNN-short-name`, e.g. `002-multistore-price-comparison`); any other change goes on a short-lived branch named `<type>/<short-name>` (e.g. `docs/screenshots`, `infra/billing-budget`) cut from an up-to-date `main`. Everything reaches `main` through a GitHub PR with green CI, and the user merges it. The user has durably authorized **one commit at the end of each completed `tasks.md` phase (or batch of tasks)**, made only after the Phase-End Protocol below passes; any other commit, and every `git push` / PR, still requires an explicit request. **Commit ownership:** the Architect (agy) commits its own changes (design artifacts, `GEMINI.md`, etc.) by itself; you commit **only files you changed** — stage paths explicitly (never `git add -A` / `git add .`), and if you find uncommitted design-artifact changes in the tree, leave them alone and mention them to the user. Use Conventional Commits in English, referencing task IDs when there are any, e.g. `feat(collector-go): add exact string-to-cents parser (T036, T039)`.

## Skills & MCP Tooling (use proactively — do not wait to be asked)

### MCP servers

| Need | Tool | Rule |
| --- | --- | --- |
| Library / framework / SDK / CLI / cloud API docs (Go stdlib, `cloud.google.com/go/*`, `x/time/rate`, FastAPI, Pydantic v2, SQLAlchemy 2.1+, Alembic, asyncpg, httpx, structlog, google-auth, pytest-asyncio, Terraform `google` provider, GitHub Actions, n8n, golangci-lint, ruff, mypy, Trivy, etc.) | **context7** (`mcp__context7__resolve-library-id` → `mcp__context7__query-docs`) | Call it **before** writing code or config that depends on a library/platform API, when choosing versions, and when debugging library-specific errors — even for APIs you think you know. Prefer it over web search. If docs contradict `plan.md`/`contracts/`, escalate (Builder rule 3) instead of silently adapting. |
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
| All tasks of a feature done, branch ready to integrate | `superpowers:finishing-a-development-branch` (user decides merge/PR) |
| Security-sensitive changes (OIDC, auth, IAM, secrets, WIF) | `security-review` skill before the phase commit |

Design-oriented skills (`superpowers:brainstorming`, `superpowers:writing-plans`) are **not** used for Spec Kit features — the design is owned by the Architect. Use them only if the user explicitly asks for new design work outside `specs/`.

### Phase-End Protocol (default at the end of every `tasks.md` phase or batch of tasks)

1. **Verify** — invoke `superpowers:verification-before-completion`; run every Quality Gate that applies to the touched areas (plus the phase checkpoint in `tasks.md`) and show the real output. Any failure → `superpowers:systematic-debugging`, fix, re-run.
2. **Review** — invoke `superpowers:requesting-code-review` on the phase diff; process findings with `superpowers:receiving-code-review`; fix valid issues and re-run step 1. Add `security-review` when the phase touches auth/IAM/secrets.
3. **Compliance** — write the explicit Constitution Principles I–VI compliance check for the phase.
4. **Mark & commit** — mark the phase's tasks `[X]` in `tasks.md`, then make **one** Conventional Commit for the phase (English, task IDs, attribution trailer). Do not push.
5. **Report** — summarize to the user in PT-BR: tasks done, gate results, review findings and how they were handled, commit hash, next phase.

## Project Status

_Last updated: 2026-12-31. This section can lag behind: check `git log`, `gh pr list` and the `tasks.md` `[X]` marks for the real state. Incident timelines and measurements live in the PR descriptions and in each feature's `research.md`._

- **Stage:** Spec Kit features 001–004 are merged into `main` and live in production on GCP; 005 is implemented on its branch and not deployed yet. New work starts from `main` on a short-lived branch and lands through a PR with green CI; a new feature starts with a new Spec Kit spec from the Architect.
  - **001 — game price radar** (`specs/001-game-price-radar/`, `T001`–`T066`): PR #1 (2026-11-26), post-smoke hardening in PR #2.
  - **002 — multi-store price comparison** (`specs/002-multistore-price-comparison/`, `T001`–`T056`, constitution v1.2.0, OpenAPI contract v2.0.0): PR #3 (2026-12-01); Phase 8 in PR #14 (2026-12-03): relevance-then-price compare ranking (`data-model.md` §4.C), unified `is_historical_low` (§4.D), and Nuuvem removed from every layer (storefronts are `steam`, `gog`, `epic`). `.specify/feature.json` (gitignored) still points here.
  - **003 — serverless n8n on Cloud Run** (`specs/003-n8n-cloud-run/`, `T001`–`T027`): PR #20 (2026-12-04), Ack check in PR #21 (HTTP 500 when a delivery ack fails).
  - **004 — monitoring as code** (`specs/004-monitoring-as-code/`, `T001`–`T024`): PR #47 (2026-12-28), applied the same day, closed by PR #53 (2026-12-31): `modules/monitoring` with 4 alert policies (DLQ, Cloud Run 5xx, Scheduler failures, 7 h without a publish), an optional email channel and one dashboard. The operator email lives in the gitignored `monitoring.auto.tfvars`. Checked 48 h after the apply (2026-12-30): no plan drift, no false positives, 2 incidents (the DLQ smoke test and a real n8n 503 on 2026-12-29 18:48 UTC, alerted in 4.5 min). A 5xx incident closes once the 5-min window is clean, because Cloud Run keeps sending points with value 0 while the instance is alive; `auto_close` only matters when the data stops. Runbook text is Terraform: a change needs an apply (the corrected 5xx closing time of PR #53 was applied on 2026-12-31). Runbooks use `join("\n", [...])`, never heredocs, because the Windows checkout is CRLF; dashboard keys with zero or empty values are omitted to avoid a permanent plan diff. The email keeps underscores and `<placeholders>` intact (checked with the smoke test). Alerting cost ceiling (R-006): one point per series every 30 s, at most ~0.6 million points a month (~US$ 1.70/month across 3 Cloud Run services; ~US$ 1.75/month across 4 services after 005, not before 2027-09-01).
  - **005 — Go Telegram bot** (`specs/005-telegram-bot-go/`, `T001`–`T034`, constitution v2.0.0): `services/telegram-bot-go/` replaces the n8n workflow `telegram-command-bot`, whose first reply after an idle period took ~2 min (n8n cold start). Branch `005-telegram-bot-go`, T001–T033 done on 2026-12-31. **T034 (production cutover) is pending**: until its `setWebhook`, the n8n workflow still answers the commands in production, although its JSON is no longer in the repository. Order: the gitignored `telegram.auto.tfvars`, a targeted apply for the two secrets and `sa-telegram-bot`, the two secret versions, a full apply **before** the merge (`deploy.yml` fails without the service), merge, `setWebhook`, smoke tests, n8n cleanup (`docs/deployment.md` "Moving the Telegram bot out of n8n").
- **n8n in production (003 follow-ups, PRs #22–#26, 2026-12-05/06):**
  - Runs n8n **3.4.4** from a gzip-recompressed mirror in Artifact Registry (Cloud Run cannot import the upstream gzip+zstd images, `ContainerImageImportFailed`), set as `n8n_image` in the gitignored `n8n.auto.tfvars` (R-006). R-006 gives the mirror a tiered Trivy gate (fixable CRITICAL blocks; upstream HIGH is triaged under compensating controls), documented in `docs/decisions.md` §11 with the accepted baseline (3.4.4: 53 HIGH / 0 CRITICAL; the 1.x mirror it replaced had 108 / 12 CRITICAL). First-party images keep the blocking HIGH/CRITICAL gate.
  - The module sets `N8N_WEBHOOK_URL`, which n8n 1.x does not read, so the `n8n_image` validation requires a pinned `MAJOR.MINOR.PATCH` tag with `MAJOR >= 3` (rolling back to 1.x means applying from an older commit and re-mirroring the image: the `1.123.103` mirror was deleted from Artifact Registry on 2026-12-06). The startup probe allows ~240 s (`failure_threshold = 46`, R-005) because 3.x runs all migrations in one transaction. The internal task-runner mode stays until a release removes it (R-007).
  - Under `cpu_idle = true`, 3.4.4's background DB jobs exhausted the default pool while the CPU was throttled (HTTP 503 `Database is not ready`). R-005 fixes it with `DB_POSTGRESDB_POOL_SIZE=10`, `DB_POSTGRESDB_IDLE_CONNECTION_TIMEOUT=900000`, `DB_PING_TIMEOUT_MS=30000` (PR #24) and `N8N_SCHEDULER_ENABLED=false` (PR #25). Residual: on 2026-12-22 18:15 UTC a dispatch hit an already-awake idle instance whose pool had timed out and got one 503 (no Scheduler retry; the next run succeeded), the only 5xx from 2026-12-07 to 2026-12-26. 3.4.4 deprecates `N8N_SCHEDULER_ENABLED`: remove it before any release that drops the in-memory scheduler. `cpu_idle = false` stays rejected on cost.
  - Each n8n wake-up keeps Neon active ~20 min (idle lifetime with a 2 s DB ping, plus the 5-min auto-suspend), so `*/30` kept Neon active most of the day. PR #26 moves `n8n-dispatch-alerts` to `15 */6 * * *` (15 min after each collection, ~10 CU-h/month) and adds `n8n_dispatch_paused` (default `false`). On 2026-12-06 the user applied it paused, saw 6.79 of 100 CU-h used in Neon, and resumed it (`n8n_dispatch_paused = false`; the job is `ENABLED`).
  - Telegram bot in n8n (superseded by 005, live until T034): a cold start (~90–100 s) outlasts Telegram's ~60 s webhook wait, so the first command after an idle period arrived twice. PR #32 (2026-12-10) drops exact repeats through the n8n Data Table `spawnops_telegram_dedup`. A high-water mark (`<=` last id) was rejected in review: Telegram may deliver out of order and picks a random id after a week idle, so it could silently drop a `/watch`; the Go bot also compares exact ids. PR #44 (2026-12-26) sends the replies as escaped HTML, because the n8n Telegram node defaults to legacy Markdown, which broke GOG links (`cyberpunk_2077`). In n8n 3.x, saving in the editor only updates the draft: the webhook runs the published version until **Publish** is confirmed.
  - The upgrade runbook is `docs/deployment.md` "Upgrading n8n" (gzip mirror, Neon branch backup, dispatcher paused through `n8n_dispatch_paused`, logs watched).
- **Other merged work:** PR #4 (OpenAPI 2.0.0 metadata, Dependabot, post-deploy smoke check, `SECURITY.md`); PRs #6–#9 (Dependabot bumps; Python minor/major base-image bumps ignored); PR #10–#12 (portfolio READMEs, bilingual `docs/` guides, production screenshots, cost section); PR #13 (Terraform-managed billing budget, billing account ID in the gitignored `budget.auto.tfvars`, so a plan without it fails by design); PR #16 (Epic slug hex-suffix fix, R-002); PR #18 (store-URL dot-segment rejection, R-004 compare rate-limit bounds, `/64` IPv6 caller keys); PR #40 (Dependabot runs monthly, at most 2 open PRs per entry).
- **Production:** Cloud Scheduler triggers collection every 6 hours; the public analytics-py API is linked from the READMEs. The demo catalog was seeded through `POST /api/v1/catalog/watch`, and the n8n dispatcher delivers alerts to Discord and Telegram.
- **Known open items:**
  - The repository is public since 2026-12-26. `main` is protected (PR required, "CI success" required, admins included, no force push or deletion); secret scanning with push protection, Dependabot alerts, private vulnerability reporting and approval for all external fork workflows are on. The ruleset "CodeQL merge protection" (2026-12-27) also blocks a merge with high or critical CodeQL security alerts. Dependabot automatic security PRs are off on purpose.
  - analytics-py cold start (branch `perf/analytics-cold-start`, 2026-12-27): over 20 days the first request after idle took a median 9.4 s, 7.7 s of it container boot. The official Python image has no stdlib `.pyc` files, so the Dockerfile now precompiles them (local import CPU −33%), and Terraform sets `startup_cpu_boost` on `analytics-py` (applied 2026-12-28 14:30 UTC). Image only, natural traffic on 2026-12-28: no gain during collections (median boot 12.5 s, 11.8 s before) and 3 isolated boots of 2.7–8.7 s (median 8.3 s before). Image and boost, natural traffic from 2026-12-28 18:00 to 2026-12-29 12:00 UTC: still no gain during collections (12 boots, median 13.7 s) and 3 isolated boots of 2.6–6.1 s, too few to credit the boost. Measure with natural traffic only, because probing keeps instances warm. The same slow boots explain all 19 Pub/Sub deliveries that took over 60 s.
  - Cloud Scheduler can report a failure for a run that succeeded (502 on 2026-12-18, while n8n answered 200 after 114 s; cause unknown).
  - A `nuuvem` listing in Neon would make the whole catalog manifest invalid (there were none on 2026-12-03). The superseded 001 OpenAPI contract still lists `nuuvem`; the user marked this as settled.
  - The compare rate-limit key (rightmost `X-Forwarded-For` entry) was verified live on 2026-12-03 for direct `run.app` access only; behind an external load balancer the rightmost entry would be the load balancer's IP. A dual-stack client can get one key per address family (accepted in R-004).
- **Key resolved decisions** (details in each feature's `research.md` and in `docs/decisions.md`):
  - GOG prices come from `api.gog.com/products/{id}/prices` as minor-unit strings (`"2499 BRL"`); `404` / `400 PRICES_NOT_FOUND` → `delisted`. GOG search results use a slug-first `store_url` (002 `data-model.md` §4.B).
  - Rate limits use float-free `rate.Every` intervals: Steam `2s` (burst `2`), GOG `500ms` (burst `4`), Epic `1s` (burst `2`). The Epic token bucket is shared between collection and search; Steam/GOG search has its own buckets.
  - collector-go runs with Cloud Run max instances `2` and concurrency `8` (Terraform and `deploy.yml`, raised in 002 so search can run during a collection); `POST /internal/collect` is single-flight per instance (`409` while a cycle runs; a cross-instance overlap is accepted under R-001). `COLLECTION_TIMEOUT` defaults to `10m` (cap `29m30s`); the Scheduler `attempt_deadline` is at least `COLLECTION_TIMEOUT + 30s` with `retry_count = 0`.
  - Epic scheduled quotes search by the slug's words, minus a trailing 6-character hex disambiguation suffix that contains a digit (`balatro-f56b77` → `balatro`), and price the exact slug `BASE_GAME` match (an unpriced match = `unavailable`, no match = `product_not_found`). Epic search uses `store.epicgames.com/graphql` without `withPrice`. HTTP 403 → `rate_limited`, HTML/non-JSON → `error`.
  - The compare caller key is the rightmost `X-Forwarded-For` entry, and the rate limit runs before validation. `COLLECTOR_SEARCH_TIMEOUT_SECONDS` defaults to `9`; each storefront gets at most 4s. The cache is written only when no storefront failed.
  - Failed alert acks back off `5m → 30m → 2h → 6h` and become `dead_letter` at `max_attempts`; `/alerts/pending` orders by least-attempted dispatchable delivery, then oldest (SC-005).
  - The Terraform bootstrap is two-stage (targeted apply of APIs, storage/secrets and WIF, then the 7 secret versions, then a full apply); see `docs/deployment.md`.
  - `.gitleaksignore` holds the fingerprint of the historical dummy token in the 002 `quickstart.md` (commit `132ec0b`). A full-history `gitleaks git --log-opts=--all` scan on 2026-12-03 (56 non-merge commits; the 9 merge commits add no diff of their own) found no leaks.
- **Spec Kit artifacts** (per feature under `specs/NNN-short-name/`): `spec.md` (user stories, `FR-xxx`, `SC-xxx`), `plan.md`, `research.md` (`R-xxx` decisions), `data-model.md`, `tasks.md`, `quickstart.md` (local env vars, end-to-end scenarios, gate runbook), `contracts/` (Pub/Sub event and catalog manifest JSON Schemas, `analytics-api.openapi.yaml`, `collector-internal.openapi.yaml`), `checklists/`.

## Architecture (current)

100% serverless, event-driven polyglot monorepo on GCP, budget `< US$ 10.00/month` (a Terraform-managed monthly budget alerts on spend):

```text
Cloud Scheduler (0 */6 * * *, OIDC)
  └─► POST /internal/collect ──► collector-go (Go 1.27, Cloud Run min=0, max=2, concurrency 8)
                                    │ reads active-listings.json from GCS (R-001)
                                    │ rate-limited HTTP: Steam (2s), GOG (500ms), Epic (1s); BRL/USD
                                    ▼ publishes PriceCollectedEvent
                         Pub/Sub: raw-game-prices (DLQ: raw-game-prices-dlq, max 5 attempts)
                                    │ OIDC push → POST /internal/pubsub/price-collected
                                    ▼
                         analytics-py (Python 3.12, FastAPI, Cloud Run min=0)
                                    ├─► Neon serverless PostgreSQL 16 (async SQLAlchemy 2.1+, Alembic)
                                    ├─► GCS active-listings.json (exported after catalog writes)
                                    ├─► GET /internal/v1/search on collector-go (IAM ID token, only on a
                                    │     compare cache miss; read-only; 4s per storefront; 20-min cache)
                                    ├─◄ n8n (workflows/n8n/): deal-alert-dispatcher polls pending
                                    │     alerts ──► Discord & Telegram
                                    └─◄ telegram-bot-go (Go 1.27, Cloud Run min=0, max=1): GET /prices/compare,
                                          POST /catalog/watch
                                          ▲ POST /webhook/telegram (secret token; owner chat only)
Telegram Bot API ─────────────────────────┘
```

Source layout:

- `services/collector-go/` — module `github.com/Jos3Vitor34/spawn-ops/services/collector-go` (no root `go.mod`; do not add one). `cmd/collector/main.go`; `internal/{adapter,catalog,collector,config,domain,httpserver,publisher,search}`. Routes: `GET /healthz`, `POST /internal/collect`, `GET /internal/v1/search`. Deps: stdlib `net/http` + `log/slog`, `cloud.google.com/go/pubsub/v2`, `cloud.google.com/go/storage`, `golang.org/x/sync`, `golang.org/x/time/rate`, `github.com/google/uuid`. Distroless non-root (`10001:10001`) Dockerfile; `.golangci.yml`.
- `services/telegram-bot-go/` — module `github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go`, standard library only (no `go.sum`). `cmd/telegram-bot/main.go`; `internal/{analytics,command,config,dedup,format,httpserver,telegram}`. Routes: `GET /healthz`, `GET /health`, `POST /webhook/telegram`. All the work happens before the HTTP 200 (`cpu_idle = true`, Cloud Run timeout `35s`), with no retries: `/price` 20s, `/watch` 15s, `sendMessage` 5s of its own (`max(compare, watch) + send <= 25s`). An in-memory cache drops repeated `update_id`s (1,000 for 15 min). `golangci-lint` forbids floats (`forbidigo`). Distroless non-root Dockerfile.
- `services/analytics-py/` — package `src/spawnops_analytics/{api/routes,core,db,schemas,services}`, `alembic/versions/` (`0001_initial_schema`, `0002_phase2_comparison_and_delivery`), `tests/{unit,integration}`, `pyproject.toml` + `uv.lock`. Routes: games/listings catalog (operator Bearer writes), `POST /api/v1/catalog/watch`, `GET /api/v1/prices/compare`, `/deals`, `/games/{id}/history`, `/alerts`, `/alerts/pending`, delivery acks, `/health` + `/healthz`, `POST /internal/pubsub/price-collected`. Deps: fastapi, uvicorn[standard], pydantic v2 (strict) + pydantic-settings, sqlalchemy[asyncio] 2.1+, asyncpg, alembic, structlog, google-auth, google-cloud-storage, httpx; dev: pytest, pytest-asyncio, pytest-cov, ruff, mypy, pip-audit. Non-root `python:3.12-slim` Dockerfile.
- `workflows/n8n/` — `deal-alert-dispatcher.json` (polls `/api/v1/alerts/pending?limit=20` 15 minutes after each collection, `15 */6 * * *`, one delivery at a time with a 1s Wait, per-channel acks with sanitized `error_message`, `delivered` only on a verified Telegram response, cross-store line in both channels). It ships unpublished (`"active": false`) and is published in the n8n UI after import; endpoint URLs and chat IDs live in a "Workflow configuration" node and secrets in n8n credentials. `tests/unit/test_n8n_workflows.py` runs its Code nodes under Node.js.
- `infra/terraform/` — modules `iam-wif`, `storage-secrets`, `pubsub`, `cloud-run`, `scheduler`, `monitoring`; root `environments/prod/` (GCS backend via `-backend-config`, google provider `~> 8.12`, `budget.tf`).
- `.github/` — `workflows/ci.yml` (Go, Python, Terraform jobs plus gitleaks and Trivy fs; a final "CI success" job), `workflows/codeql.yml` (CodeQL `security-extended` for Go, Python and the workflows, on PRs, `main` and weekly; not part of "CI success"), `workflows/deploy.yml` (keyless WIF: build → `trivy image` gate on the three images → push → migrate → deploy collector-go, analytics-py, then telegram-bot-go → post-deploy smoke check), `dependabot.yml`.
- `docs/` — bilingual guides (`architecture`, `api`, `deployment`, `local-development`, `n8n`, `decisions`, each with a `.pt-BR.md` twin) and `assets/` (production screenshots).
- Root — `README.md` / `README.pt-BR.md` (portfolio overview), `SECURITY.md`, `CONTRIBUTING.md` and `CODE_OF_CONDUCT.md` (each with a `.pt-BR.md` twin; the code of conduct is the official Contributor Covenant 2.1 text), `LICENSE` (Apache 2.0), `docker-compose.yml`, `.gitignore`, `.gitleaksignore`, `GEMINI.md` (Architect).

## Cross-Cutting Invariants (enforce in every task)

- **Async ingestion, two bounded sync exceptions (Principle I):** `collector-go` never calls `analytics-py` over HTTP; it reads the catalog from the GCS manifest (R-001) and publishes only to Pub/Sub `raw-game-prices`. The first exception is `analytics-py` → `GET /internal/v1/search`, on compare cache miss only: IAM/OIDC-authenticated, ≤ 4s per storefront with partial results on timeout or throttling, 20-minute cache plus per-caller rate limiting, and no state mutation or Pub/Sub publish during search. The second is `telegram-bot-go` → `GET /api/v1/prices/compare` and `POST /api/v1/catalog/watch`: bounded timeouts, no retries, and never `collector-go`, a storefront, PostgreSQL, Pub/Sub or GCS.
- **Integer cents only:** `base_price_cents`, `final_price_cents`, `target_price_cents`, `last_alerted_price_cents` are `int64` (Go) / `StrictInt` (Pydantic) / `Integer` (SQLAlchemy) / `INTEGER` (Postgres) / `integer` (JSON). No floats anywhere — decimal strings are parsed with exact string-to-cents arithmetic (`ParseDecimalPriceToCents`, never `strconv.ParseFloat`). n8n and telegram-bot-go format cents without float drift.
- **Currency isolation:** mandatory ISO 4217 `currency` (`CHAR(3)`; currently `BRL` and `USD`). Never compare or aggregate across currencies; reject `event.currency != listing.currency`. Cross-store alert context and comparisons stay within one currency.
- **Idempotency & alert hygiene:** UUID v4 `event_id` generated at collection time; `UNIQUE (event_id)` + `INSERT ... ON CONFLICT DO NOTHING`. Strict state-change suppression via `last_alerted_price_cents` (no duplicate alerts for repeated snapshots).
- **Auth boundaries:** `/internal/collect` and `/internal/v1/search` → Cloud Run IAM (`roles/run.invoker`). `/internal/pubsub/price-collected` → verify Google OIDC JWT (signature, issuer, audience, SA email); `PUBSUB_OIDC_VERIFY=false` and `COLLECTOR_OIDC_ENABLED=false` only for local dev (both services fail closed when `K_SERVICE` is set). `/webhook/telegram` (public) → constant-time check of `X-Telegram-Bot-Api-Secret-Token` before the body is read, then the owner chat gate before any side effect; telegram-bot-go refuses to start with missing or malformed settings, and refuses `ALLOW_INSECURE_ANALYTICS_URL` when `K_SERVICE` is set. Operator writes (catalog, `/catalog/watch`) and delivery acks → Bearer `OPERATOR_API_TOKEN` (constant-time compare; at least 32 characters and no surrounding whitespace on Cloud Run, or the service refuses to start). Public read endpoints are unauthenticated; `/prices/compare` is rate limited per caller. Store URLs must pass the printable-ASCII `https` exact-host allowlist with a non-root path and no `.`/`..` segments (`is_allowlisted_store_url`, mirrored by collector-go's `domain.ValidAllowlistedStoreURL`).
- **Browser security headers:** `core/security_headers.py` adds them to every response; the 500 handler sends them itself, because Starlette builds it outside the middlewares. `/docs` and `/redoc` have their own CSP: check both in a real browser when FastAPI changes its docs HTML.
- **Secrets:** no static credentials or SA JSON keys anywhere. CI/CD uses GitHub Actions WIF; runtime secrets (`NEON_DATABASE_URL`, `OPERATOR_API_TOKEN`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`) come from Secret Manager. Local values live in `.env.local` (gitignored), the billing account ID in the gitignored `budget.auto.tfvars` and the owner's chat ID in `telegram.auto.tfvars` — never commit them.
- **Logging:** structured JSON (`log/slog` / `structlog`) with `trace_id` and `event_id` on every entry, propagated across the Pub/Sub boundary (message attributes). In `analytics-py`, `configure_logging` also renders standard library records (uvicorn's errors included) and uncaught exceptions as one JSON entry each; `tests/unit/test_server_logging.py` runs the Dockerfile's uvicorn flags and rejects any plain-text line.
- **FinOps:** Cloud Run `min-instances=0`; no always-on compute or Cloud SQL.

## Local Development

The full guide is `docs/local-development.md` (EN) / `docs/local-development.pt-BR.md` (PT-BR).

- Dependencies: `docker compose up -d` → PostgreSQL 16 (`postgres:16-alpine`, `127.0.0.1:5432`) and Pub/Sub emulator (`127.0.0.1:8085`). Integration tests run against real PostgreSQL 16 — never SQLite. Use `127.0.0.1`, not `localhost`, in local URLs.
- Environment variables: `.env.example` (copy it to `.env.local`), `docs/local-development.md` §2 and each feature's `quickstart.md`. Neither service reads `.env.local` by itself; export it first (`set -a; . ./.env.local; set +a`).
- Run: in `services/analytics-py/`, `uv sync`, `uv run alembic upgrade head`, then `uv run uvicorn spawnops_analytics.main:app --host 127.0.0.1 --port 8000`; in `services/collector-go/`, `go run ./cmd/collector` (port 8080); in `services/telegram-bot-go/`, `PORT=8081 go run ./cmd/telegram-bot`.
- Host is Windows: Spec Kit helpers are PowerShell (`.specify/scripts/powershell/*.ps1`).

## Quality Gates (all must pass before a task is marked done / before commit)

- **Go** (`services/collector-go/` and `services/telegram-bot-go/`): `go vet ./...`, `golangci-lint run`, `go test -race ./...` (CI requires ≥ 85% total statement coverage, `GO_COVERAGE_MIN`), `govulncheck ./...`
  - Single test: `go test -race -run TestName ./internal/pkg`
- **Python** (`services/analytics-py/`, run through `uv run --frozen`): `ruff check .`, `ruff format --check .`, `mypy --strict .`, `pytest --cov --cov-fail-under=85`, `pip-audit`
  - Single test: `uv run --frozen pytest tests/unit/test_file.py::test_name`
  - `tests/unit/test_openapi_contract.py` enforces strict parity between the app and `contracts/analytics-api.openapi.yaml`, in both directions.
- **Terraform** (`infra/terraform/`): `terraform fmt -check -recursive`, `terraform validate`, `terraform test` in every module with a `tests/` folder (offline, `mock_provider`; today `modules/cloud-run` and `modules/monitoring`), `trivy config infra/terraform/`
- **Repo / CI**: `gitleaks detect --source .` (CI pins gitleaks `v8.30.1` and scans the full history), `trivy fs .`; `deploy.yml` also runs `trivy image --severity HIGH,CRITICAL --ignore-unfixed` on the three images before pushing.

## Spec-Driven Development (Spec Kit)

Lifecycle: **specify → clarify → plan → tasks → analyze / checklist / converge → implement**. The project uses the `agy` integration, so command definitions live in `.agents/skills/speckit-*/SKILL.md` (not as Claude Code slash commands) — when asked to run a Spec Kit step, read the matching `SKILL.md` and follow it. As Builder, your primary step is `speckit-implement`; run design steps (`specify`, `clarify`, `plan`, `tasks`, `constitution`) only when the user explicitly asks.

- Helper scripts: `.specify/scripts/powershell/` (`check-prerequisites.ps1`, `setup-plan.ps1 -Json`, `setup-tasks.ps1`, `create-new-feature.ps1`).
- Templates: `.specify/templates/`. Feature artifacts: `specs/NNN-short-name/`. The active feature pointer is `.specify/feature.json` (gitignored).

## Language & Communication Policy

- **Chat & explanations:** always communicate with the user in Brazilian Portuguese (PT-BR).
- **Code & repository artifacts:** 100% English — source code, identifiers, comments, docstrings, log messages, tests, commit messages, Terraform/SQL/YAML/n8n JSON, and Spec Kit artifacts (Principle VI).
- Bilingual docs: `README.md` (EN) / `README.pt-BR.md` (PT-BR), `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md` and every `docs/<name>.md` / `docs/<name>.pt-BR.md` pair keep full content parity; update both together. License: Apache 2.0.
