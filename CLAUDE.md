# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## SpawnOps — Execution Rules (Builder)

Strictly follow all principles, stack standards, security requirements, and cost limits defined in the project constitution (current version **v1.2.0**):
@.specify/memory/constitution.md

Every implementation change and PR must include an explicit compliance check against Constitution Principles I–VI.

## Your Role: Builder (Claude Code)

SpawnOps uses an **Architect → Builder** workflow:

- **Architect — Antigravity / agy** (instructions in `GEMINI.md`): owns requirements, system design, trade-offs, and all Spec Kit design artifacts (`spec.md`, `plan.md`, `research.md`, `data-model.md`, `contracts/`, `checklists/`, `tasks.md`), plus `GEMINI.md`, `specs/**` and `.specify/**`.
- **Builder — Claude Code (you)**: executes the approved task list. You own production implementation under `services/collector-go/`, `services/analytics-py/`, `workflows/n8n/`, `infra/terraform/`, `.github/` (workflows and `dependabot.yml`), plus `docs/` and the root files (`LICENSE`, `README.md`, `README.pt-BR.md`, `SECURITY.md`, `CLAUDE.md`, `docker-compose.yml`, `.gitignore`, `.gitleaksignore`).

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
| Library / framework / SDK / CLI / cloud API docs (Go stdlib, `cloud.google.com/go/*`, `x/time/rate`, FastAPI, Pydantic v2, SQLAlchemy 2.0, Alembic, asyncpg, httpx, structlog, google-auth, pytest-asyncio, Terraform `google` provider, GitHub Actions, n8n, golangci-lint, ruff, mypy, Trivy, etc.) | **context7** (`mcp__context7__resolve-library-id` → `mcp__context7__query-docs`) | Call it **before** writing code or config that depends on a library/platform API, when choosing versions, and when debugging library-specific errors — even for APIs you think you know. Prefer it over web search. If docs contradict `plan.md`/`contracts/`, escalate (Builder rule 3) instead of silently adapting. |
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

_Last updated: 2026-12-06. This section can lag behind: check `git log`, `gh pr list` and the `tasks.md` `[X]` marks for the real state._

- **Stage:** all three Spec Kit features (001, 002 including Phase 8, and 003) are merged into `main` and live in production on GCP (003 merged in PR #20 on 2026-12-04, the Ack check in PR #21 on 2026-12-05). New work starts from `main` on a short-lived branch and lands through a PR with green CI; a new feature starts with a new Spec Kit spec from the Architect.
  - **003 — serverless n8n on Cloud Run** (`specs/003-n8n-cloud-run/`, `T001`–`T027`): merged in PR #20 (2026-12-04): `google_cloud_run_v2_service.n8n` (min 0 / max 1, Neon TLS, public invoker, startup probe on `/healthz/readiness`), the OIDC-verified dispatcher webhook driven by the `n8n-dispatch-alerts` Scheduler job, and the Telegram bot on a Header Auth `POST /webhook/spawnops-telegram-bot` webhook. Rolled out to production on 2026-12-04/05 (both workflows active on Cloud Run since 2026-12-05). Cloud Run cannot import the upstream `n8nio/n8n` images, which mix gzip and zstd layers (`ContainerImageImportFailed`), so production runs a gzip-recompressed mirror in Artifact Registry, set as `n8n_image` in the gitignored `n8n.auto.tfvars` (not built by IaC/CI; R-006 makes it the documented production image, and the operator scans it with `trivy image` before bumping `n8n_image`). PR #21 (2026-12-05): the dispatcher's **Ack check** fails the run (HTTP 500) when a delivery ack fails.
  - **n8n 3.4.4 upgrade, live and validated in production; dispatch schedule change in progress:** PR #22 (merged 2026-12-05) moves the `n8n_image` default from `1.123.103` to `3.4.4` and switches the docs from Active to Publish; PR #23 (merged 2026-12-05) applies the Architect's decisions below. The user applied it on 2026-12-05 (revision `n8n-00005-rj8`, gzip mirror `.../spawnops/n8n:3.4.4`, migrations ~60 s; `trivy image --ignore-unfixed --severity HIGH,CRITICAL` on the mirror found 53 HIGH / 0 CRITICAL, all in upstream dependencies, so it does not pass the documented gate; the user accepted it knowingly because the 1.123.103 mirror it replaced had 108 / 12 CRITICAL; for the Architect: how the R-006 image policy treats an upstream image that fails the gate). The upgrade fixed a production bug: on 1.123.103, `/healthz/readiness` passed before the webhooks were registered, so nearly every cold-start dispatch got HTTP 404 (all of 01:30–13:30 UTC that day); 3.4.4's readiness waits for `fullyReady`, and the 19:00/19:30 cold-start dispatches returned 200. **Incident:** about a minute after traffic stops, 3.4.4 under `cpu_idle = true` answers every request with HTTP 503 `Database is not ready` until scale-to-zero, because its background DB jobs exhaust the default 2-connection pool while the CPU is throttled. A throttled-CPU harness (TLS Postgres, 25 ms latency, 0.01 vCPU while idle) failed 5 of 21 requests on the defaults and passed 29 of 29 with `DB_POSTGRESDB_POOL_SIZE=10`, `DB_POSTGRESDB_IDLE_CONNECTION_TIMEOUT=900000` and `DB_PING_TIMEOUT_MS=30000`. The Architect approved these in R-005, and PR #24 (merged and applied 2026-12-05, revision `n8n-00006-cwj`) added them: the instance now recovers by itself, but a ~3–8 min 503 window remained after each cold start. The Architect then promoted Plan B `N8N_SCHEDULER_ENABLED=false` into R-005 (same harness, 2 runs with 120 s idle: pool settings alone logged 16 connect timeouts, 1 ping failure and 7 failed scheduler cycles, with Plan B 2, 0 and 0; it turns off only the durable scheduler, which runs Schedule/polling triggers and agent tasks (unused here), and n8n falls back to its legacy in-memory scheduler, while execution pruning and system tasks stay on in-memory timers; n8n 3.4.4 deprecates the variable, so R-005 requires removing it before any release that drops the in-memory scheduler). `cpu_idle = false` stays rejected on cost. PR #25 (merged and applied 2026-12-05, revision `n8n-00007-mln`) adds it: since then Cloud Run logged no 5xx, a fresh instance answered 200 at 3/6/9/12 min with no connect timeouts, and a cold-start dispatch returned 200 (95 s). **Neon quota (2026-12-05):** each n8n wake-up keeps Neon active ~20 min (the idle instance pings its DB every 2 s for its ~15–16 min idle lifetime, then Neon's 5-min auto-suspend), so `*/30 * * * *` used ~4 CU-h/day (~120/month, over the 100 CU-h free tier; R-005 had assumed ~30). With the user's approval, `n8n-dispatch-alerts` was paused with `gcloud` (alerts wait in `/alerts/pending`; the Telegram bot still wakes n8n), which shows as `paused true -> false` drift in `terraform plan`. The Architect updated R-001/R-003/R-005, FR-005 and SC-003 on 2026-12-06: the default schedule becomes `15 */6 * * *` (15 min after each collection, ~10 CU-h/month), a new `n8n_dispatch_paused` variable (default `false`) pauses the job from Terraform, and the 6-hour retry sweep and the `limit=20` (80 alerts/day) cap are accepted. Branch `infra/n8n-dispatch-schedule` implements it; the user must set `n8n_dispatch_paused = true` in `n8n.auto.tfvars` before any apply while the Neon quota is near its limit. Keep the Neon backup branch (its compute endpoint is `ep-curly-river`) until the user drops it; n8n uses the default branch's endpoint `ep-lively-frog`. A local upgrade test (1.123.103 → 3.4.4 on the same Postgres, plus a fresh 3.4.4 install, both workflows run against a stub) passed every path. It also showed that 1.123.103 answers HTTP **200 with an empty body** when Ack check throws, while 3.4.4 answers the contract's 500. The rollout steps are in `docs/deployment.md` "Upgrading n8n": gzip mirror, a Neon branch with a restore of only the `n8n` database, the dispatcher job paused, logs watched. n8n runs all migrations in one transaction (a kill rolls everything back), and locally, with 30 ms of DB latency, 1.123.103 → 3.4.4 took ~95 s; the startup probe now allows ~240 s (`failure_threshold = 46`, R-005, raised from ~130 s). The Architect settled the 3.x escalations on 2026-12-05: FR-004 now names `N8N_WEBHOOK_URL` (the module sets it; n8n 1.x reads only `WEBHOOK_URL`, so the current module must not run a 1.x image), PG 16 stays under 3.x compatibility support with PG 17 recommended (R-005), the gzip mirror is the documented production image (R-006), and the internal task-runner mode stays until a release removes it, with the `n8nio/runners` sidecar as the migration path (R-007). Still for the Architect (optional): an `n8n_image` validation that rejects 1.x images.
  - **001 — game price radar** (`specs/001-game-price-radar/`, `T001`–`T066`): merged in PR #1 (2026-11-26); post-smoke hardening (health alias, `last_error` sanitization, scheduler drift) in PR #2 (2026-11-28).
  - **002 — multi-store price comparison** (`specs/002-multistore-price-comparison/`, `T001`–`T047`, constitution v1.2.0, OpenAPI contract v2.0.0): merged in PR #3 (2026-12-01). Phase 8 (post-release refinements, `T048`–`T056`) merged in PR #14 (2026-12-03): relevance-then-price compare ranking in both services (`data-model.md` §4.C; GOG search `productType=in:game,pack`, Epic search keeps `BASE_GAME`/`EDITION`/`BUNDLE`), unified `is_historical_low` across alerts, `/deals` and `/history` (§4.D), and Nuuvem removed from every layer (storefronts are `steam`, `gog`, `epic`). `.specify/feature.json` (gitignored) still points here.
- **Merged since 002:**
  - PR #4: OpenAPI 2.0.0 metadata sync, Dependabot (`.github/dependabot.yml`), a post-deploy smoke check in `deploy.yml`, and `SECURITY.md`.
  - PRs #6–#8: Dependabot bumps (Go minor/patch group, `httpx`, `sqlalchemy[asyncio] <2.2`). PR #9 makes Dependabot ignore Python minor/major Docker base-image bumps (the `3.15-slim` bump, PR #5, was closed).
  - PR #10: READMEs restructured into a portfolio overview, plus bilingual guides in `docs/` (`architecture`, `api`, `deployment`, `local-development`, `n8n`, `decisions`, each with a `.pt-BR.md` twin). PR #11: relative spec link in the 002 requirements checklist.
  - PR #12: production screenshots (`docs/assets/`) and the running cost section in both READMEs.
  - PR #13: the monthly billing budget is managed by Terraform (`infra/terraform/environments/prod/budget.tf`, imported, `prevent_destroy`, credits excluded). The billing account ID is read from the local, gitignored `budget.auto.tfvars`, so a plan without it fails by design.
  - PR #14: 002 Phase 8 (above), plus `deploy.yml` now rolls out collector-go before analytics-py, so a new analytics-py revision never queries an older collector-go search endpoint. After the merge, `terraform apply` removed the `NUUVEM_*` env vars from collector-go. The post-deploy check on 2026-12-03 found both services Ready with min instances `0`. `/prices/compare?q=Cyberpunk 2077` returned `ok` from all 3 storefronts with the base game ranked first and no free add-ons. Neither `/compare` nor `/deals` returned any Nuuvem data, and Cloud Run logged no errors after the rollout.
  - PR #15: CLAUDE.md status after the Phase 8 merge.
  - PR #16: Epic scheduled quotes drop a trailing 6-character hex disambiguation suffix from the search keywords (R-002 updated by the Architect). It fixed Balatro on Epic (BRL and USD, slug `balatro-f56b77`), which had failed with `product_not_found` in every collection since 2026-12-02: the 2026-12-04 00:00, 06:00 and 12:00 UTC collections published 66 of 66 listings with no failures.
  - PR #17: records the live `X-Forwarded-For` verification (see "Known open items").
  - PR #18: deferred review minors and the compare rate-limit hardening. The store-URL allowlist rejects `.`/`..` path segments (also percent-encoded or `\`-separated); `pyyaml` and `types-pyyaml` are declared dev dependencies; HCL validation mirrors the app bounds for `search_storefront_timeout` (100ms..4s) and `compare_rate_limit_*`; the collector ID token is reused while google-auth reports it fresh; the 0002 downgrade raises `attempt_count` of `dead_letter` rows to the Phase 1 poll cap (10). R-004 (approved by the Architect on 2026-12-03): `COMPARE_RATE_LIMIT_REQUESTS` 1..100, `COMPARE_RATE_LIMIT_WINDOW_SECONDS` 10..3600, and requests <= window, in `Settings` and in Terraform (cross-variable validation); `SlidingWindowRateLimiter` keeps only `>= 1`. `caller_key` keys IPv4 as is, IPv4-mapped IPv6 as IPv4, and other IPv6 (also the `client_host` fallback) by its `/64` without a zone ID. After the deploy, a live check got 10 compare responses `200`, then `429` over IPv4.
- **Production:** Cloud Scheduler triggers collection every 6 hours; the public analytics-py API is linked from the READMEs. The demo catalog was seeded through `POST /api/v1/catalog/watch`, and the n8n dispatcher delivers alerts to Discord and Telegram.
- **Known open items:**
  - The user re-imported the Phase 8 n8n workflows (`deal-alert-dispatcher.json`, `telegram-command-bot.json`) on 2026-12-03. A `nuuvem` listing in Neon would make the whole catalog manifest invalid; there were none on 2026-12-03.
  - The 001 `contracts/analytics-api.openapi.yaml`, superseded by the 002 contract v2.0.0, still lists `nuuvem` in its storefront enum; the user marked this as settled on 2026-12-03. The 001 JSON schemas were fixed in `d137544`.
  - Verified live on 2026-12-03: the rightmost `X-Forwarded-For` entry on Cloud Run is the client IP (the compare rate-limit key). Twelve compare requests from one client, each carrying a different spoofed `X-Forwarded-For`, were served by one instance. The client's IPv6 key was cut off with `429` after exactly 10 requests, and a request that left over IPv4 got its own key. This holds only for direct `run.app` access: behind an external load balancer, the rightmost entry would be the load balancer's IP. A dual-stack client can get one key per address family (up to twice the limit), an accepted limitation in R-004.
  - Still open, for the Architect (low priority): `data-model.md` §4.B / R-007 do not yet list the dot-segment rule, and collector-go's `ValidAllowlistedStoreURL` lacks it (unreachable today, because collector-go only builds store URLs from regex-validated IDs and slugs).
  - The repository is private; making it public is the user's call.
- **Key resolved decisions** (details in each feature's `research.md` and in `docs/decisions.md`):
  - GOG prices come from `api.gog.com/products/{id}/prices` as minor-unit strings (`"2499 BRL"`); `404` / `400 PRICES_NOT_FOUND` → `delisted`. GOG search results use a slug-first `store_url` (002 `data-model.md` §4.B).
  - Rate limits use float-free `rate.Every` intervals: Steam `2s` (burst `2`), GOG `500ms` (burst `4`), Epic `1s` (burst `2`). The Epic token bucket is shared between collection and search; Steam/GOG search has its own buckets.
  - collector-go runs with Cloud Run max instances `2` and concurrency `8` (Terraform and `deploy.yml`, raised in 002 so search can run during a collection); `POST /internal/collect` is single-flight per instance (`409` while a cycle runs; a cross-instance overlap is accepted under R-001). `COLLECTION_TIMEOUT` defaults to `10m` (cap `29m30s`); the Scheduler `attempt_deadline` is at least `COLLECTION_TIMEOUT + 30s` with `retry_count = 0`.
  - Epic scheduled quotes search by the slug's words, minus a trailing 6-character hex disambiguation suffix that contains a digit (`balatro-f56b77` → `balatro`), and price the exact slug `BASE_GAME` match (an unpriced match = `unavailable`, no match = `product_not_found`). Epic search uses `store.epicgames.com/graphql` without `withPrice`. HTTP 403 → `rate_limited`, HTML/non-JSON → `error`.
  - The compare caller key is the rightmost `X-Forwarded-For` entry, and the rate limit runs before validation. `COLLECTOR_SEARCH_TIMEOUT_SECONDS` defaults to `9`; each storefront gets at most 4s. The cache is written only when no storefront failed.
  - Failed alert acks back off `5m → 30m → 2h → 6h` and become `dead_letter` at `max_attempts`; `/alerts/pending` orders by least-attempted dispatchable delivery, then oldest (SC-005).
  - The Terraform bootstrap is two-stage (targeted apply of APIs, storage/secrets and WIF, then the 3 secret versions, then a full apply); see `docs/deployment.md`.
  - `.gitleaksignore` holds the fingerprint of the historical dummy token in the 002 `quickstart.md` (commit `132ec0b`). A full-history `gitleaks git --log-opts=--all` scan on 2026-12-03 (56 non-merge commits; the 9 merge commits add no diff of their own) found no leaks.
- **Spec Kit artifacts** (per feature under `specs/NNN-short-name/`): `spec.md` (user stories, `FR-xxx`, `SC-xxx`), `plan.md`, `research.md` (`R-xxx` decisions), `data-model.md`, `tasks.md`, `quickstart.md` (local env vars, end-to-end scenarios, gate runbook), `contracts/` (Pub/Sub event and catalog manifest JSON Schemas, `analytics-api.openapi.yaml`, `collector-internal.openapi.yaml`), `checklists/`.

## Architecture (current)

100% serverless, event-driven polyglot monorepo on GCP, budget `< US$ 10.00/month` (a Terraform-managed monthly budget alerts on spend):

```text
Cloud Scheduler (0 */6 * * *, OIDC)
  └─► POST /internal/collect ──► collector-go (Go 1.26, Cloud Run min=0, max=2, concurrency 8)
                                    │ reads active-listings.json from GCS (R-001)
                                    │ rate-limited HTTP: Steam (2s), GOG (500ms), Epic (1s); BRL/USD
                                    ▼ publishes PriceCollectedEvent
                         Pub/Sub: raw-game-prices (DLQ: raw-game-prices-dlq, max 5 attempts)
                                    │ OIDC push → POST /internal/pubsub/price-collected
                                    ▼
                         analytics-py (Python 3.12, FastAPI, Cloud Run min=0)
                                    ├─► Neon serverless PostgreSQL 16 (async SQLAlchemy 2.0 + Alembic)
                                    ├─► GCS active-listings.json (exported after catalog writes)
                                    ├─► GET /internal/v1/search on collector-go (IAM ID token, only on a
                                    │     compare cache miss; read-only; 4s per storefront; 20-min cache)
                                    └─◄ n8n (workflows/n8n/)
                                          ├─ deal-alert-dispatcher: polls pending alerts ──► Discord & Telegram
                                          └─ telegram-command-bot: owner-gated /price, /preco, /watch
```

Source layout:

- `services/collector-go/` — module `github.com/Jos3Vitor34/spawn-ops/services/collector-go` (no root `go.mod`; do not add one). `cmd/collector/main.go`; `internal/{adapter,catalog,collector,config,domain,httpserver,publisher,search}`. Routes: `GET /healthz`, `POST /internal/collect`, `GET /internal/v1/search`. Deps: stdlib `net/http` + `log/slog`, `cloud.google.com/go/pubsub/v2`, `cloud.google.com/go/storage`, `golang.org/x/sync`, `golang.org/x/time/rate`, `github.com/google/uuid`. Distroless non-root (`10001:10001`) Dockerfile; `.golangci.yml`.
- `services/analytics-py/` — package `src/spawnops_analytics/{api/routes,core,db,schemas,services}`, `alembic/versions/` (`0001_initial_schema`, `0002_phase2_comparison_and_delivery`), `tests/{unit,integration}`, `pyproject.toml` + `uv.lock`. Routes: games/listings catalog (operator Bearer writes), `POST /api/v1/catalog/watch`, `GET /api/v1/prices/compare`, `/deals`, `/games/{id}/history`, `/alerts`, `/alerts/pending`, delivery acks, `/health` + `/healthz`, `POST /internal/pubsub/price-collected`. Deps: fastapi, uvicorn[standard], pydantic v2 (strict) + pydantic-settings, sqlalchemy[asyncio] 2.0, asyncpg, alembic, structlog, google-auth, google-cloud-storage, httpx; dev: pytest, pytest-asyncio, pytest-cov, ruff, mypy, pip-audit. Non-root `python:3.12-slim` Dockerfile.
- `workflows/n8n/` — `deal-alert-dispatcher.json` (polls `/api/v1/alerts/pending?limit=20` 15 minutes after each collection, `15 */6 * * *`, one delivery at a time with a 1s Wait, per-channel acks with sanitized `error_message`, `delivered` only on a verified Telegram response, cross-store line in both channels) and `telegram-command-bot.json` (owner-chat IF gate before any side effect, plain-text replies). Both ship unpublished (`"active": false`) and are published in the n8n UI after import; endpoint URLs and chat IDs live in a "Workflow configuration" node and secrets in n8n credentials. `tests/unit/test_n8n_workflows.py` runs their Code nodes under Node.js.
- `infra/terraform/` — modules `iam-wif`, `storage-secrets`, `pubsub`, `cloud-run`, `scheduler`; root `environments/prod/` (GCS backend via `-backend-config`, google provider `~> 8.12`, `budget.tf`).
- `.github/` — `workflows/ci.yml` (Go, Python, Terraform jobs plus gitleaks and Trivy fs; a final "CI success" job), `workflows/deploy.yml` (keyless WIF: build → `trivy image` gate on both images → push → migrate → deploy collector-go, then analytics-py → post-deploy smoke check), `dependabot.yml`.
- `docs/` — bilingual guides (`architecture`, `api`, `deployment`, `local-development`, `n8n`, `decisions`, each with a `.pt-BR.md` twin) and `assets/` (production screenshots).
- Root — `README.md` / `README.pt-BR.md` (portfolio overview), `SECURITY.md`, `LICENSE` (Apache 2.0), `docker-compose.yml`, `.gitignore`, `.gitleaksignore`, `GEMINI.md` (Architect).

## Cross-Cutting Invariants (enforce in every task)

- **Async ingestion, one bounded sync exception (Principle I):** `collector-go` never calls `analytics-py` over HTTP; it reads the catalog from the GCS manifest (R-001) and publishes only to Pub/Sub `raw-game-prices`. The only allowed sync call is `analytics-py` → `GET /internal/v1/search`, on compare cache miss only: IAM/OIDC-authenticated, ≤ 4s per storefront with partial results on timeout or throttling, 20-minute cache plus per-caller rate limiting, and no state mutation or Pub/Sub publish during search.
- **Integer cents only:** `base_price_cents`, `final_price_cents`, `target_price_cents`, `last_alerted_price_cents` are `int64` (Go) / `StrictInt` (Pydantic) / `Integer` (SQLAlchemy) / `INTEGER` (Postgres) / `integer` (JSON). No floats anywhere — decimal strings are parsed with exact string-to-cents arithmetic (`ParseDecimalPriceToCents`, never `strconv.ParseFloat`). n8n formats cents without float drift.
- **Currency isolation:** mandatory ISO 4217 `currency` (`CHAR(3)`; currently `BRL` and `USD`). Never compare or aggregate across currencies; reject `event.currency != listing.currency`. Cross-store alert context and comparisons stay within one currency.
- **Idempotency & alert hygiene:** UUID v4 `event_id` generated at collection time; `UNIQUE (event_id)` + `INSERT ... ON CONFLICT DO NOTHING`. Strict state-change suppression via `last_alerted_price_cents` (no duplicate alerts for repeated snapshots).
- **Auth boundaries:** `/internal/collect` and `/internal/v1/search` → Cloud Run IAM (`roles/run.invoker`). `/internal/pubsub/price-collected` → verify Google OIDC JWT (signature, issuer, audience, SA email); `PUBSUB_OIDC_VERIFY=false` and `COLLECTOR_OIDC_ENABLED=false` only for local dev (both services fail closed when `K_SERVICE` is set). Operator writes (catalog, `/catalog/watch`) and delivery acks → Bearer `OPERATOR_API_TOKEN` (constant-time compare). Public read endpoints are unauthenticated; `/prices/compare` is rate limited per caller. Store URLs must pass the printable-ASCII `https` exact-host allowlist (`is_allowlisted_store_url`).
- **Secrets:** no static credentials or SA JSON keys anywhere. CI/CD uses GitHub Actions WIF; runtime secrets (`NEON_DATABASE_URL`, `OPERATOR_API_TOKEN`) come from Secret Manager. Local values live in `.env.local` (gitignored), and the billing account ID in the gitignored `budget.auto.tfvars` — never commit them.
- **Logging:** structured JSON (`log/slog` / `structlog`) with `trace_id` and `event_id` on every entry, propagated across the Pub/Sub boundary (message attributes).
- **FinOps:** Cloud Run `min-instances=0`; no always-on compute or Cloud SQL.

## Local Development

The full guide is `docs/local-development.md` (EN) / `docs/local-development.pt-BR.md` (PT-BR).

- Dependencies: `docker compose up -d` → PostgreSQL 16 (`postgres:16-alpine`, `127.0.0.1:5432`) and Pub/Sub emulator (`127.0.0.1:8085`). Integration tests run against real PostgreSQL 16 — never SQLite. Use `127.0.0.1`, not `localhost`, in local URLs.
- Environment variables: `docs/local-development.md` §2 and each feature's `quickstart.md`. Neither service reads `.env.local` by itself; export it first (`set -a; . ./.env.local; set +a`).
- Run: in `services/analytics-py/`, `uv sync`, `uv run alembic upgrade head`, then `uv run uvicorn spawnops_analytics.main:app --host 127.0.0.1 --port 8000`; in `services/collector-go/`, `go run ./cmd/collector` (port 8080).
- Host is Windows: Spec Kit helpers are PowerShell (`.specify/scripts/powershell/*.ps1`).

## Quality Gates (all must pass before a task is marked done / before commit)

- **Go** (`services/collector-go/`): `go vet ./...`, `golangci-lint run`, `go test -race ./...`, `govulncheck ./...`
  - Single test: `go test -race -run TestName ./internal/pkg`
- **Python** (`services/analytics-py/`, run through `uv run --frozen`): `ruff check .`, `ruff format --check .`, `mypy --strict .`, `pytest --cov --cov-fail-under=85`, `pip-audit`
  - Single test: `uv run --frozen pytest tests/unit/test_file.py::test_name`
  - `tests/unit/test_openapi_contract.py` enforces strict parity between the app and `contracts/analytics-api.openapi.yaml`, in both directions.
- **Terraform** (`infra/terraform/`): `terraform fmt -check -recursive`, `terraform validate`, `trivy config infra/terraform/`
- **Repo / CI**: `gitleaks detect --source .` (CI pins gitleaks `v8.30.1` and scans the full history), `trivy fs .`; `deploy.yml` also runs `trivy image --severity HIGH,CRITICAL --ignore-unfixed` on both images before pushing.

## Spec-Driven Development (Spec Kit)

Lifecycle: **specify → clarify → plan → tasks → analyze / checklist / converge → implement**. The project uses the `agy` integration, so command definitions live in `.agents/skills/speckit-*/SKILL.md` (not as Claude Code slash commands) — when asked to run a Spec Kit step, read the matching `SKILL.md` and follow it. As Builder, your primary step is `speckit-implement`; run design steps (`specify`, `clarify`, `plan`, `tasks`, `constitution`) only when the user explicitly asks.

- Helper scripts: `.specify/scripts/powershell/` (`check-prerequisites.ps1`, `setup-plan.ps1 -Json`, `setup-tasks.ps1`, `create-new-feature.ps1`).
- Templates: `.specify/templates/`. Feature artifacts: `specs/NNN-short-name/`. The active feature pointer is `.specify/feature.json` (gitignored).

## Language & Communication Policy

- **Chat & explanations:** always communicate with the user in Brazilian Portuguese (PT-BR).
- **Code & repository artifacts:** 100% English — source code, identifiers, comments, docstrings, log messages, tests, commit messages, Terraform/SQL/YAML/n8n JSON, and Spec Kit artifacts (Principle VI).
- Bilingual docs: `README.md` (EN) / `README.pt-BR.md` (PT-BR) and every `docs/<name>.md` / `docs/<name>.pt-BR.md` pair keep full content parity; update both together. License: Apache 2.0.
