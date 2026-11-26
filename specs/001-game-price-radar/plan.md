# Implementation Plan: SpawnOps Multi-Platform Game Price Monitoring & Historical-Low Radar (Phase 1)

**Branch**: `001-game-price-radar` | **Date**: 2026-11-23 | **Spec**: [spec.md](./spec.md)

**Input**: Feature specification from `/specs/001-game-price-radar/spec.md` and governance rules from `/.specify/memory/constitution.md` (v1.1.1).

## Summary

SpawnOps Phase 1 delivers an event-driven, 100% serverless game price monitoring and historical-low radar operating strictly below US$ 10.00/month. A Go 1.26+ concurrent collector (`services/collector-go/`) triggered every 6 hours by GCP Cloud Scheduler reads an exported active-listings manifest from Cloud Storage, collects regional pricing (`BRL`, `USD`) from **Steam** and **GOG** using bounded worker pools and per-domain rate limiters, normalizes prices strictly into integer cents, and publishes immutable `PriceCollectedEvent` payloads to Google Cloud Pub/Sub (`raw-game-prices` + `raw-game-prices-dlq`). A Python 3.12+ analytics service (`services/analytics-py/`) built with FastAPI, Pydantic v2, async SQLAlchemy 2.0, Alembic, and serverless **Neon PostgreSQL 16** verifies Google-signed OIDC push deliveries, ingests snapshots idempotently by `event_id`, evaluates currency-isolated deal rules with strict state-change alert suppression, exposes public read APIs and operator-authenticated write APIs, and drives decoupled Discord/Telegram notifications via declarative n8n workflows (`workflows/n8n/`). All GCP resources are provisioned via Terraform (`infra/terraform/`).

## Technical Context

**Language/Version**: Go 1.26+ (`services/collector-go/`), Python 3.12+ (`services/analytics-py/`), Terraform 1.9+ (`infra/terraform/`)

**Primary Dependencies**:
- Go: standard library (`net/http`, `log/slog`), `cloud.google.com/go/pubsub/v2`, `cloud.google.com/go/storage`, `golang.org/x/sync/errgroup`, `golang.org/x/time/rate`, `github.com/google/uuid`
- Python: `fastapi`, `uvicorn`, `pydantic` (v2 strict), `sqlalchemy[asyncio]` (2.0), `asyncpg`, `alembic`, `structlog`, `google-auth`, `google-cloud-storage`
- Orchestration: Declarative n8n workflow JSONs (`workflows/n8n/`) for Discord Webhook & Telegram Bot API dispatch

**Storage**: External serverless PostgreSQL 16 (**Neon** Free Tier) owned exclusively by `services/analytics-py/` via Alembic migrations; private Google Cloud Storage bucket (`active-listings.json` manifest) for decoupled catalog reads

**Testing**: Go `testing` + `httptest` (`go test -race ./...`); Python `pytest` + `pytest-asyncio` + `httpx` (`pytest --cov --cov-fail-under=85`); `terraform validate`

**Target Platform**: Google Cloud Run (Linux container runtime, `min-instances=0`), GCP Cloud Scheduler, GCP Cloud Pub/Sub, GCP Secret Manager, GitHub Actions (WIF)

**Project Type**: Polyglot serverless monorepo (two Cloud Run microservices + declarative n8n workflows + Terraform IaC)

**Performance Goals**:
- Scheduled collection of active Steam/GOG listings completes within 6-hour cadence with bounded concurrency (`MAX_CONCURRENCY=10`) and 100% fault isolation (`SC-002`)
- 95% of qualifying price drops notify Discord/Telegram within 2 minutes of collection (`SC-005`)
- Public query endpoints respond in `< 2s` for up to 1,000 tracked listings and 100,000 snapshots (`SC-007`)

**Constraints**:
- Strictly `< US$ 10.00/month` total production cost (GCP scale-to-zero + Neon Free Tier)
- Zero floating-point types for monetary values; mandatory ISO 4217 currency isolation
- Zero direct synchronous HTTP coupling between `collector-go` and `analytics-py`
- Zero static GCP credentials (GitHub Actions WIF + GCP Secret Manager + OIDC push verification)

**Scale/Scope**: Phase 1 supports Steam and GOG across `BRL` and `USD` (extensible model), up to 1,000 tracked listings, 100,000 historical snapshots, 4 scheduled collection cycles/day (`0 */6 * * *`), and Discord + Telegram outbound channels.

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Principle | Status | Verification & Design Compliance |
|-----------|--------|----------------------------------|
| **I. Polyglot Architecture & Asynchronous Decoupling** | **PASS (Resolved)** | Go 1.26+ (satisfying Constitution Go 1.23+ minimum) handles all external HTTP scraping under `services/collector-go/`; Python 3.12+ (FastAPI, Pydantic v2, async SQLAlchemy 2.0, Alembic) handles domain logic, persistence, migrations, and REST API under `services/analytics-py/`. **Gate Resolution (R-001)**: Instead of `collector-go` synchronously calling `analytics-py` over HTTP (which would violate Principle I), `analytics-py` exports `active-listings.json` to GCS on catalog writes and `collector-go` reads it directly from GCS. All price ingestion flows exclusively via Pub/Sub `raw-game-prices` + `raw-game-prices-dlq`. Cloud Scheduler triggers collection; n8n (`workflows/n8n/`) handles alert orchestration and Discord/Telegram delivery. |
| **II. Data Contract & Financial Integrity** | **PASS** | All monetary fields (`base_price_cents`, `final_price_cents`, `target_price_cents`, `last_alerted_price_cents`) use integer minor units across Go (`int64`, capped at `math.MaxInt32`), JSON Schema (`integer`), Pydantic (`int`), SQLAlchemy (`Integer`), and PostgreSQL (`INTEGER`). Storefront minor-unit strings (GOG `"2499 BRL"`) and decimal strings (future Phase 2 storefronts via `ParseDecimalPriceToCents`) are parsed with exact integer arithmetic (zero floats). Every listing, snapshot, alert, and query enforces mandatory ISO 4217 `currency` (`CHAR(3)`) with strict isolation. Every event carries UUID v4 `event_id` enforced via `UNIQUE (event_id)` + `ON CONFLICT DO NOTHING`. |
| **III. FinOps & Cloud-Native Serverless on GCP** | **PASS** | Cloud Run (`min-instances=0`), Cloud Scheduler, Pub/Sub, GCS, Secret Manager, and external Neon Serverless PostgreSQL Free Tier (zero always-on Cloud SQL). Projected spend: **$0.00–$1.50/month** (strictly `< US$ 10.00/month`). All GCP resources declared in `infra/terraform/`. |
| **IV. Security & DevSecOps** | **PASS** | Zero static GCP keys; CI/CD uses GitHub Actions WIF; runtime secrets (`NEON_DATABASE_URL`, `OPERATOR_API_TOKEN`) and the migration-only direct DB secret (`NEON_DIRECT_DATABASE_URL`, scoped exclusively to the GitHub Actions deploy Service Account) come exclusively from GCP Secret Manager (3/6 Free Tier versions). `POST /internal/pubsub/price-collected` verifies Google-signed OIDC JWT (signature, issuer, audience, service account email). `POST /internal/collect` requires Cloud Run IAM `roles/run.invoker`. Operator catalog writes require Bearer token (`FR-004a`); read endpoints are public. |
| **V. Quality, Observability & Maintainability** | **PASS** | TDD mandatory; `go test -race ./...`, `go vet`, `golangci-lint`, `govulncheck ./...` for Go; `ruff`, `mypy --strict`, `pytest --cov --cov-fail-under=85`, `pip-audit` for Python; `terraform fmt -check`, `terraform validate`; `gitleaks` & `Trivy` in CI. Structured JSON logging via `log/slog` and `structlog` propagating `trace_id` and `event_id`. Apache 2.0 `LICENSE` and bilingual `README.md` / `README.pt-BR.md`. |
| **VI. Code & Communication Language** | **PASS** | All source code, contracts, schemas, comments, logs, commits, and Spec Kit artifacts (`spec.md`, `plan.md`, `research.md`, `data-model.md`, `quickstart.md`, `contracts/`) are strictly in English; developer chat is in PT-BR. |

**Post-Design Re-Check**: All 6 principles pass with **zero violations** and zero architectural exceptions required.

## System Architecture Overview

```mermaid
flowchart LR
    CS["Cloud Scheduler (0 */6 * * * OIDC)"] -->|"POST /internal/collect"| CGO["collector-go (Cloud Run min=0)"]
    GCS["GCS Bucket (active-listings.json)"] -->|"Read active catalog"| CGO
    CGO -->|"Rate-limited HTTP (Steam / GOG)"| EXT["Steam & GOG Public APIs"]
    CGO -->|"Publish PriceCollectedEvent"| PS["Pub/Sub: raw-game-prices"]
    PS -.->|"After 5 failed attempts"| DLQ["Pub/Sub: raw-game-prices-dlq"]
    PS -->|"OIDC Push: /internal/pubsub/price-collected"| APY["analytics-py (Cloud Run min=0)"]
    APY -->|"Async SQLAlchemy + Alembic"| NEON["Neon Serverless PostgreSQL 16"]
    APY -->|"Export on catalog write"| GCS
    SM["GCP Secret Manager"] -.->|"NEON_DATABASE_URL / OPERATOR_API_TOKEN"| APY
    N8N["n8n Workflows (workflows/n8n/)"] -->|"GET /api/v1/alerts/pending"| APY
    N8N -->|"POST delivery ack (Bearer)"| APY
    N8N -->|"Webhook Embed"| DISC["Discord"]
    N8N -->|"Bot API"| TG["Telegram"]
```

## Project Structure

### Documentation (this feature)

```text
specs/001-game-price-radar/
├── spec.md                                    # Phase 1 functional specification
├── plan.md                                    # This implementation plan
├── research.md                                # Phase 0 architectural & FinOps research
├── data-model.md                              # PostgreSQL 16 schema, constraints & state transitions
├── quickstart.md                              # End-to-end validation & quality gate guide
├── checklists/
│   └── requirements.md                        # Spec quality checklist (16/16 passing)
└── contracts/
    ├── pubsub-raw-game-prices.schema.json     # PriceCollectedEvent JSON Schema (v1.0)
    ├── catalog-manifest.schema.json           # GCS active-listings.json JSON Schema (v1.0)
    ├── analytics-api.openapi.yaml             # OpenAPI 3.1 contract for analytics-py
    └── collector-internal.openapi.yaml        # OpenAPI 3.1 contract for collector-go
```

### Source Code (repository root)

```text
.github/
└── workflows/
    ├── ci.yml                                 # Go/Python/Terraform lint, typecheck, TDD, govulncheck, pip-audit, gitleaks, Trivy
    └── deploy.yml                             # Keyless WIF deploy to GCP Artifact Registry & Cloud Run

services/
├── collector-go/
│   ├── cmd/collector/main.go                  # HTTP server (/healthz, /internal/collect) & graceful shutdown
│   ├── internal/
│   │   ├── adapter/
│   │   │   ├── adapter.go                     # StoreAdapter interface & exact string-to-cents parser
│   │   │   ├── steam.go                       # Steam appdetails adapter (BRL/USD)
│   │   │   └── gog.go                         # GOG /products/{id}/prices adapter (BRL/USD, minor-unit strings)
│   │   ├── catalog/loader.go                  # GCS + local-file active-listings.json loader
│   │   ├── collector/runner.go                # Bounded errgroup worker pool, per-domain rate limiters, jitter backoff
│   │   ├── config/config.go                   # Env config parsing & validation
│   │   ├── domain/event.go                    # PriceCollectedEvent struct (int64 cents, ISO 4217 currency)
│   │   ├── httpserver/handler.go              # /internal/collect & /healthz handlers with slog trace_id
│   │   └── publisher/pubsub.go                # GCP Pub/Sub publisher for raw-game-prices
│   ├── Dockerfile                             # Distroless multi-stage Go 1.26+ image (matching go.mod)
│   ├── go.mod
│   └── .golangci.yml
│
└── analytics-py/
    ├── alembic/
    │   ├── env.py                             # Async Alembic runner (normalizes NEON_DIRECT_DATABASE_URL to postgresql+asyncpg:// + SSL connect_args)
    │   └── versions/                          # Initial schema migration for 5 core tables + indexes
    ├── src/spawnops_analytics/
    │   ├── api/
    │   │   ├── deps.py                        # DB session, Operator Bearer auth, Google OIDC push verifier
    │   │   └── routes/
    │   │       ├── health.py                  # GET /healthz
    │   │       ├── catalog.py                 # Games & listings CRUD + GCS manifest export trigger
    │   │       ├── deals.py                   # Price history, currency-grouped deals, alerts & pending queries
    │   │       └── ingestion.py               # POST /internal/pubsub/price-collected
    │   ├── core/
    │   │   ├── config.py                      # Pydantic Settings (Secret Manager env bindings)
    │   │   └── logging.py                     # structlog JSON logger binding trace_id & event_id
    │   ├── db/
    │   │   ├── base.py                        # DeclarativeBase & async engine (Neon pooler compatible)
    │   │   └── models.py                      # SQLAlchemy 2.0 models (zero Float columns)
    │   ├── schemas/                           # Strict Pydantic v2 request/response/event schemas
    │   ├── services/
    │   │   ├── catalog_service.py             # Watchlist CRUD & atomic GCS manifest export
    │   │   ├── deal_engine.py                 # Idempotent snapshot insert, 3 deal rules & strict state-change suppression
    │   │   ├── delivery_service.py            # Per-channel delivery acknowledgement state machine (FR-019)
    │   │   ├── manifest_exporter.py           # GCS + local-file active-listings.json writer (pg_advisory_xact_lock)
    │   │   └── queries.py                     # Read-side queries (history, currency-grouped deals, alerts, pending)
    │   └── main.py                            # FastAPI app factory
    ├── tests/
    │   ├── unit/                              # Deal engine, cent math, currency isolation, OIDC verifier tests
    │   └── integration/                       # FastAPI + PostgreSQL idempotency, queries & auth tests
    ├── Dockerfile                             # Slim non-root Python 3.12 image
    ├── alembic.ini
    └── pyproject.toml                         # Ruff, mypy --strict, pytest-cov (>=85%) config

workflows/
└── n8n/
    └── deal-alert-dispatcher.json             # Declarative workflow: poll pending -> Discord & Telegram -> ack status

infra/
└── terraform/
    ├── modules/
    │   ├── iam-wif/                           # Least-privilege SAs & WIF pool/provider (attribute_condition: Jos3Vitor34/spawn-ops + refs/heads/main)
    │   ├── pubsub/                            # raw-game-prices, raw-game-prices-dlq, OIDC push subscription (5 retries)
    │   ├── cloud-run/                         # collector-go & analytics-py (min-instances=0, Secret Manager refs, lifecycle ignore_changes on image)
    │   ├── scheduler/                         # Cloud Scheduler job (0 */6 * * *) invoking collector-go via OIDC
    │   └── storage-secrets/                   # GCS catalog manifest bucket + Secret Manager secret shells
    └── environments/
        └── prod/                              # Root module wiring, variables.tf, outputs.tf, backend.tf
```

**Structure Decision**: Canonical polyglot monorepo layout mandated by Constitution `Technology Stack & Repository Boundaries`, keeping Go scraping, Python analytics/persistence/migrations, n8n alert workflows, and Terraform IaC cleanly isolated with zero cross-runtime code imports.

## FinOps Monthly Cost Breakdown (Target: Strictly < US$ 10.00/month)

| Component | Configuration | Expected Phase 1 Usage | Est. Monthly Cost (USD) |
|-----------|---------------|------------------------|-------------------------|
| Cloud Run (`collector-go`) | `min-instances=0`, `max=1`, `concurrency=1`, `timeout >= COLLECTION_TIMEOUT + 30s` (default `630s`), `256Mi`, `1 vCPU` | 120 runs/mo × ~30s (~3,600 vCPU-s) | **$0.00** (Free tier: 180k vCPU-s) |
| Cloud Run (`analytics-py`) | `min-instances=0`, `max=5`, `512Mi`, `1 vCPU` | ~2,500–5,000 req/mo (~1,500 vCPU-s; includes 30-min n8n polling) | **$0.00** (Free tier: 2M req) |
| Cloud Scheduler | 1 cron job (`0 */6 * * *`) | 1 job | **$0.00** (Free tier: 3 jobs) |
| Cloud Pub/Sub | `raw-game-prices` + `raw-game-prices-dlq` (+ DLQ pull subscription) | < 100 MB/mo | **$0.00** (Free tier: 10 GB) |
| Cloud Storage (GCS) | Standard (`us-central1`), `active-listings.json` | < 1 MB, ~150 ops/mo | **$0.00** (Always Free tier) |
| Secret Manager | 3 active secret versions (`NEON_DATABASE_URL`, `NEON_DIRECT_DATABASE_URL`, `OPERATOR_API_TOKEN`) | < 1,000 accesses/mo | **$0.00** (Free tier: 6 versions) |
| Artifact Registry | 2 slim images (retention policy: keep 3) | < 0.4 GB | **$0.00** (Free tier: 0.5 GB) |
| Neon Serverless PostgreSQL | Free Tier (PostgreSQL 16, `-pooler`) | ~35 MB storage, ~30–35 CU-hrs/mo (30-min n8n poll allows auto-suspend) | **$0.00** (Free tier: 0.5 GB / 190 CU-h) |
| Contingency (egress / minor overage) | Cloud Logging / networking buffer | Minimal | **$0.00 – $1.50** |
| **Total Estimated Spend** | **100% Serverless Scale-to-Zero** | **Phase 1 Production** | **$0.00 – $1.50 / month** (< $10.00 limit) |

## Quality, Testing & DevSecOps Gates

1. **Test-First Development (TDD)**: Every adapter, parser, deal rule, API route, and migration is implemented test-first, explicitly covering integer-cent arithmetic, ISO 4217 currency isolation, `event_id` idempotency, giveaway vs. free-to-play handling, and strict state-change alert suppression.
2. **Automated Verification**:
   - **Go (`services/collector-go/`)**: `go vet ./...`, `golangci-lint run`, `go test -race ./...`, `govulncheck ./...`.
   - **Python (`services/analytics-py/`)**: `ruff check .`, `ruff format --check .`, `mypy --strict .`, `pytest --cov --cov-fail-under=85`, `pip-audit`.
   - **Terraform (`infra/terraform/`)**: `terraform fmt -check -recursive`, `terraform validate`.
   - **Repository & Containers**: `gitleaks` (secret scanning) and `Trivy` (filesystem, Dockerfile, and Terraform IaC misconfiguration/CVE scanning in `.github/workflows/ci.yml`, plus `trivy image` vulnerability scanning on built `collector-go` and `analytics-py` Docker images in `.github/workflows/deploy.yml` before pushing to Artifact Registry or deploying to Cloud Run).
   - **Production Bootstrap Order (Two-Stage Terraform + Secret Population)**:
     1. Create the private GCS Terraform state bucket (`uniform-bucket-level-access`, `public-access-prevention`, `versioning`) and run `terraform init -backend-config="bucket=<state-bucket>"`.
     2. Run staged `terraform apply -target=google_project_service.apis -target=module.storage_secrets -target=module.iam_wif` to enable APIs and create the Secret Manager shells, GCS catalog bucket, Service Accounts, and WIF pool/provider.
     3. Populate initial Secret Manager versions via `gcloud secrets versions add` for `NEON_DATABASE_URL`, `NEON_DIRECT_DATABASE_URL`, and `OPERATOR_API_TOKEN` (Cloud Run refuses to create a revision referencing secret versions that do not yet exist).
     4. Run full `terraform apply` to provision Artifact Registry, Cloud Run services (`collector-go` and `analytics-py` initialized with a public placeholder image and `lifecycle { ignore_changes = [template[0].containers[0].image, client, client_version] }`), Pub/Sub (`raw-game-prices` + `raw-game-prices-dlq` + DLQ pull subscription + `roles/iam.serviceAccountTokenCreator` for the Pub/Sub service agent on `sa-pubsub-push`), and Cloud Scheduler.
     5. Configure GitHub repository variables from Terraform outputs and trigger `.github/workflows/deploy.yml` via WIF (`Jos3Vitor34/spawn-ops` on `refs/heads/main`) to build, `trivy image`-scan, push, migrate Neon via Alembic, and roll out live Cloud Run revisions via `gcloud run deploy`.
3. **Observability**: Both services emit structured JSON logs (`log/slog` and `structlog`) with mandatory `trace_id` and `event_id` correlation fields on every ingestion and collection log line.

## Complexity Tracking

> No constitutional violations exist. All six principles (I–VI) are satisfied without architectural exceptions.
