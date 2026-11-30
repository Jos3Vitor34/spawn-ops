# Implementation Plan: Multi-Store Price Comparison, Interactive Telegram Commands & Delivery Hardening (Phase 2)

**Branch**: `002-multistore-price-comparison` | **Date**: 2026-11-30 | **Spec**: [spec.md](./spec.md)

**Input**: Feature specification from `/specs/002-multistore-price-comparison/spec.md`

## Summary

Phase 2 expands SpawnOps from a 2-storefront passive watchlist radar (Steam + GOG) into a 4-storefront price comparator (Steam, GOG, Nuuvem `BRL`, and Epic Games Store) with interactive owner-restricted Telegram commands (`/price`, `/preco`, `/watch`) and hardened production alert delivery.

- **Concurrent Multi-Store Collection & Bounded Search (`services/collector-go/`)**: Add Nuuvem and Epic Games Store adapters for scheduled collection (`StoreAdapter`) and implement on-demand parallel search (`SearchAdapter`) across all four storefronts behind `GET /internal/v1/search` with strict 4-second per-storefront timeouts, per-domain rate limiting, integer-cent parsing, and partial-failure reporting.
- **Comparison Cache, Cross-Store Intelligence & Delivery Hardening (`services/analytics-py/`)**: Add public rate-limited `GET /api/v1/prices/compare` (10 req/min per caller with HTTP 429 + `Retry-After`) backed by a 20-minute PostgreSQL `price_search_cache` table and IAM/OIDC-authenticated calls to `collector-go` on cache misses; add idempotent `POST /api/v1/catalog/watch`; compute and persist same-currency 24-hour `cross_store_context` on triggered alerts; enforce strict per-storefront HTTPS `store_url` allowlist validation; and add exponential delivery retry backoff (`5m -> 30m -> 2h -> 6h`) with terminal `dead_letter` transition after `max_attempts` (default `5`).
- **Interactive Telegram & Hardened Dispatch (`workflows/n8n/`)**: Harden Telegram response verification (`2xx` + `ok === true`) and cross-store formatting in `deal-alert-dispatcher.json`, and add companion `telegram-command-bot.json` strictly gated to the configured owner chat ID.
- **Serverless IaC (`infra/terraform/`)**: Grant `analytics-py` SA `roles/run.invoker` on `collector-go`, update `collector-go` Cloud Run ingress (`INGRESS_TRAFFIC_ALL` with strict IAM, no `allUsers`) and scaling (`min=0, max=2, concurrency=8`), wire `COLLECTOR_SEARCH_URL` + rate-limit env vars, and verify 3-version Artifact Registry cleanup policies.

## Technical Context

**Language/Version**: Go 1.26+ (`services/collector-go/`, Constitution requires Go 1.23+); Python 3.12+ (`services/analytics-py/`); Terraform `>= 1.9` (`infra/terraform/`); n8n declarative JSON workflows (`workflows/n8n/`)

**Primary Dependencies**:
- Go: standard library `net/http`, `log/slog`, `golang.org/x/sync`, `golang.org/x/time`, `cloud.google.com/go/pubsub/v2`, `cloud.google.com/go/storage`, `github.com/google/uuid`
- Python: FastAPI, Pydantic v2, `pydantic-settings`, async SQLAlchemy 2.0 (`asyncpg`), Alembic, `structlog`, `httpx` (promoted to runtime dependency for async OIDC calls to `collector-go`), `google-auth`, `google-cloud-storage`

**Storage**: Neon Serverless PostgreSQL 16 (adds `price_search_cache` table + columns on `price_alerts` and `alert_deliveries` via Alembic migration `0002_phase2_comparison_and_delivery.py`); GCS private bucket (`active-listings.json` unchanged)

**Testing**: Go `go test -race ./...` (httptest mock storefronts + concurrency/timeout tests); Python `pytest --cov --cov-fail-under=85` (unit + real PostgreSQL 16 integration tests + Alembic upgrade/downgrade test); Terraform `terraform fmt -check` & `terraform validate`

**Target Platform**: GCP Cloud Run (`min-instances=0`), Cloud Pub/Sub, Cloud Scheduler, Artifact Registry, Secret Manager, Neon Serverless PostgreSQL 16, external n8n instance

**Project Type**: Polyglot serverless monorepo (`collector-go` + `analytics-py` + `workflows/n8n` + `infra/terraform`)

**Performance Goals**:
- Cached `GET /api/v1/prices/compare`: `< 1s` p95 (`SC-001`)
- Uncached `GET /api/v1/prices/compare`: `< 5s` p95 even when one storefront hits the 4-second per-storefront timeout (`SC-001`)
- Non-blocking pending alert polling under 20+ failing deliveries (`SC-005`)

**Constraints**:
- Strictly `< US$ 10.00/month` total GCP + Neon operating cost (`SC-007`, projected `$0.00–$1.50/month`)
- Zero floating-point monetary types anywhere; strict ISO 4217 currency isolation (`BRL` vs `USD`)
- Artifact Registry retention capped at 3 latest versions per service (`< 500 MB` free tier)
- Zero static GCP credentials; OIDC/IAM only for service-to-service and CI/CD

**Scale/Scope**: Single-owner Telegram bot + public read-only comparison API rate-limited to 10 req/min/caller; 4 storefronts (`steam`, `gog`, `nuuvem`, `epic`); up to 5 offers per storefront per currency.

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

### Pre-Design & Post-Design Gate Evaluation (Constitution `v1.2.0`)

| Principle | Compliance Check | Status |
|---|---|---|
| **I. Polyglot Architecture & Asynchronous Decoupling** | All external storefront HTTP scraping, scheduled collection, and on-demand search live exclusively in Go (`services/collector-go/`). All analytical logic, PostgreSQL persistence, caching, and REST APIs live exclusively in Python (`services/analytics-py/`). Scheduled collection remains 100% asynchronous via Pub/Sub (`raw-game-prices` + DLQ); `collector-go` never calls `analytics-py`. The single synchronous `analytics-py` → `collector-go` (`GET /internal/v1/search`) call complies strictly with the `v1.2.0` narrow read-only search exception: (1) IAM/OIDC `roles/run.invoker`, (2) 4s per-storefront timeout + partial-result degradation, (3) 20-min cache + 10 req/min/caller rate limiting, (4) zero state mutation or Pub/Sub side effects. Interactive Telegram commands are decoupled in `workflows/n8n/telegram-command-bot.json`. | **PASS** |
| **II. Data Contract & Financial Integrity** | All prices across Go structs, OpenAPI schemas, Pydantic v2 models, SQLAlchemy models, PostgreSQL `INTEGER`/`JSONB`, and n8n formatters use exact integer minor units (`base_price_cents`, `final_price_cents`, `target_price_cents`) with zero floats. Offers and cross-store alert contexts are strictly isolated by ISO 4217 `currency` (`BRL` never mixed with `USD`). Scheduled collection preserves UUID v4 `event_id` idempotency. | **PASS** |
| **III. FinOps & Cloud-Native Serverless on GCP** | 100% scale-to-zero Cloud Run (`min_instance_count = 0`), Neon Serverless PostgreSQL (`price_search_cache` avoids paid Redis/Memorystore), `INGRESS_TRAFFIC_ALL` + IAM avoids paid VPC Connector, and 3-version Artifact Registry retention stays under 500 MB free tier. Projected monthly cost: `$0.00–$1.50/month` (`< US$ 10.00/month`). All GCP changes declared in `infra/terraform/`. | **PASS** |
| **IV. Security & DevSecOps** | Zero static GCP credentials; `analytics-py` uses Cloud Run metadata OIDC ID tokens (`google-auth`) to invoke `collector-go`. `collector-go` grants `roles/run.invoker` exclusively to `scheduler-invoker` SA and `analytics-py` SA (never `allUsers`). Public `GET /api/v1/prices/compare` enforces per-caller rate limiting (10 req/min, HTTP 429 + `Retry-After`). `POST /api/v1/catalog/watch` requires Operator Bearer Auth. Strict HTTPS host allowlist enforced on `store_url`. Interactive Telegram commands strictly gated to configured owner chat ID. | **PASS** |
| **V. Quality, Observability & Maintainability** | TDD mandatory; Go passes `go vet`, `golangci-lint`, `go test -race ./...`, `govulncheck ./...`; Python passes `ruff`, `mypy --strict`, `pytest --cov --cov-fail-under=85`, `pip-audit`; Terraform passes `fmt -check` and `validate`. `trace_id` propagated via `X-Cloud-Trace-Context` from `analytics-py` to `collector-go` in structured JSON logs (`structlog` / `log/slog`). | **PASS** |
| **VI. Code & Communication Language** | All technical artifacts, schemas, code, migrations, logs, and commits are strictly in English. Root `README.md` (EN) and `README.pt-BR.md` (PT-BR) will be updated in parity during implementation. | **PASS** |

*Post-design re-check*: All Phase 1 design artifacts (`data-model.md`, `contracts/analytics-api.openapi.yaml`, `contracts/collector-internal.openapi.yaml`, `quickstart.md`) satisfy all six principles with zero violations.

## Project Structure

### Documentation (this feature)

```text
specs/002-multistore-price-comparison/
├── spec.md              # Feature specification & clarifications
├── plan.md              # This file (/speckit-plan output)
├── research.md          # Phase 0 architecture & FinOps decisions (R-001..R-010)
├── data-model.md        # Phase 1 PostgreSQL 16 schema evolution & state machines
├── quickstart.md        # Phase 1 end-to-end validation & quality-gate runbook
├── contracts/
│   ├── analytics-api.openapi.yaml      # OpenAPI 3.1 v2.0.0 for analytics-py
│   └── collector-internal.openapi.yaml # OpenAPI 3.1 v2.0.0 for collector-go
├── checklists/
│   └── requirements.md  # Spec quality checklist
└── tasks.md             # Phase 2 output (/speckit-tasks - NOT created by /speckit-plan)
```

### Source Code (repository root)

```text
services/collector-go/
├── cmd/collector/
│   └── main.go                      # Wire Nuuvem/Epic adapters, SearchService, /internal/v1/search
├── internal/
│   ├── adapter/
│   │   ├── adapter.go               # Add SearchAdapter interface & canonical URL builders
│   │   ├── steam.go                 # Add Steam Search (storesearch API)
│   │   ├── gog.go                   # Add GOG Search (catalog.gog.com API)
│   │   ├── nuuvem.go                # NEW: Nuuvem BRL FetchQuote + Search adapter
│   │   └── epic.go                  # NEW: Epic Games Store BRL/USD FetchQuote + Search adapter
│   ├── config/
│   │   └── config.go                # Add NUUVEM/EPIC rate limits & SEARCH_STOREFRONT_TIMEOUT (4s)
│   ├── domain/
│   │   ├── event.go                 # Register nuuvem & epic storefront slugs
│   │   └── search.go                # NEW: SearchOffer, StorefrontSearchStatus, SearchResult types
│   ├── search/
│   │   └── service.go               # NEW: Parallel fan-out search with 4s per-storefront timeout & ranking
│   └── httpserver/
│       └── handler.go               # Add GET /internal/v1/search + single-flight lock on POST /internal/collect

services/analytics-py/
├── alembic/versions/
│   └── 0002_phase2_comparison_and_delivery.py  # NEW: price_search_cache, cross_store_context, retry backoff/dead_letter
├── src/spawnops_analytics/
│   ├── core/
│   │   └── config.py                # Add COLLECTOR_SEARCH_URL, COMPARE_CACHE_TTL_SECONDS, COMPARE_RATE_LIMIT_*
│   ├── db/
│   │   └── models.py                # Add PriceSearchCache; extend PriceAlert & AlertDelivery
│   ├── schemas/
│   │   ├── common.py                # Add dead_letter DeliveryStatus, StorefrontSearchStatusCode
│   │   ├── catalog.py               # Enforce strict HTTPS store_url allowlist + WatchListingRequest/Response
│   │   ├── deals.py                 # Add CrossStoreContextResponse, next_retry_at, max_attempts
│   │   └── compare.py               # NEW: PriceComparisonResponse, ComparisonOfferResponse
│   ├── services/
│   │   ├── collector_client.py      # NEW: Async httpx + Google OIDC ID token client for GET /internal/v1/search
│   │   ├── compare_service.py       # NEW: Normalization, 20-min PG cache, dynamic watchlist/ATL enrichment
│   │   ├── rate_limiter.py          # NEW: Bounded per-caller sliding-window rate limiter (10 req/min)
│   │   ├── catalog_service.py       # Add idempotent watch_listing() with cache-aware URL/title resolution
│   │   ├── deal_engine.py           # Compute & persist 24h same-currency cross_store_context on alerts
│   │   ├── delivery_service.py      # Exponential backoff (5m->30m->2h->6h) & dead_letter transition
│   │   └── queries.py               # Update pending alerts filter to exclude future next_retry_at & dead_letter
│   └── api/routes/
│       ├── compare.py               # NEW: GET /api/v1/prices/compare (rate-limited)
│       └── catalog.py               # Add POST /api/v1/catalog/watch (OperatorBearerAuth)
└── tests/
    ├── unit/                        # Unit tests for URL allowlist, rate limiter, backoff, compare service, watch
    └── integration/                 # PG 16 tests for cache, cross-store context, backoff polling, migration 0002

workflows/n8n/
├── deal-alert-dispatcher.json       # Harden Telegram 2xx+ok===true verification & render cross_store_context
└── telegram-command-bot.json        # NEW: Owner-gated /price, /preco, /watch interactive Telegram bot

infra/terraform/
├── modules/cloud-run/
│   ├── main.tf                      # collector-go INGRESS_TRAFFIC_ALL + IAM (analytics SA run.invoker), max=2, conc=8, env vars
│   └── variables.tf                 # Add nuuvem/epic rate limits, search timeout, compare rate limits
└── environments/prod/
    └── main.tf                      # Wire analytics_sa -> collector-go invoker & COLLECTOR_SEARCH_URL
```

**Structure Decision**: Preserves the canonical 4-directory SpawnOps monorepo (`services/collector-go/`, `services/analytics-py/`, `workflows/n8n/`, `infra/terraform/`). No new Cloud Run services or standalone packages are introduced, keeping operational overhead and monthly costs minimal.

## Complexity Tracking

No Constitution violations exist. All Phase 2 capabilities fit within Constitution `v1.2.0` Principles I–VI without exceptions.
