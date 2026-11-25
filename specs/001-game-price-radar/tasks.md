# Tasks: SpawnOps Multi-Platform Game Price Monitoring & Historical-Low Radar (Phase 1)

**Input**: Design documents from `/specs/001-game-price-radar/` (`spec.md`, `plan.md`, `research.md`, `data-model.md`, `quickstart.md`, `contracts/`)
**Governance**: `.specify/memory/constitution.md` (v1.1.1)
**Tests**: **MANDATORY TDD** per Constitution Principle V — failing unit and integration tests MUST be written and confirmed failing BEFORE implementing production code in both `services/analytics-py/` and `services/collector-go/`.

## Format: `[ID] [P?] [Story?] Description`

- **[P]**: Can run in parallel (different files, no dependencies on incomplete tasks)
- **[Story]**: Maps task to User Story from `spec.md` (`[US1]`, `[US2]`, `[US3]`); omitted in Setup (Phase 1), Foundational (Phase 2), and Polish (Phase 6) phases
- Exact file paths are specified for every task relative to the repository root

---

## Phase 1: Setup — Monorepo Scaffolding, Licensing, Linters & CI/DevSecOps Gates

**Purpose**: Initialize the polyglot monorepo layout, Apache 2.0 license, local PostgreSQL 16 + Pub/Sub Emulator test harness, language linters/typecheckers, and GitHub Actions CI/CD workflows with keyless WIF and DevSecOps security gates.

- [X] T001 Create canonical monorepo directory scaffolding (`services/collector-go/`, `services/analytics-py/`, `workflows/n8n/`, `infra/terraform/modules/`, `infra/terraform/environments/prod/`, `.github/workflows/`) and root `.gitignore` excluding `.env*`, `.local/`, `__pycache__/`, `.venv/`, `*.tfstate*`, and build binaries
- [X] T002 [P] Add Apache License 2.0 text in `LICENSE` per Constitution Principle V
- [X] T003 [P] Create local development and integration-test stack in `docker-compose.yml` providing PostgreSQL 16 (`postgres:16-alpine` on port 5432) and Google Cloud Pub/Sub Emulator (`gcr.io/google.com/cloudsdktool/google-cloud-cli:emulators` on port 8085)
- [X] T004 [P] Initialize Python 3.12+ project configuration in `services/analytics-py/pyproject.toml` with FastAPI, Uvicorn, Pydantic v2, SQLAlchemy 2.0 (`asyncpg`), Alembic, `structlog`, `google-auth`, `google-cloud-storage`, `httpx`, `pytest`, `pytest-asyncio`, `pytest-cov` (`--cov-fail-under=85`), `ruff`, `mypy --strict`, and `pip-audit`
- [X] T005 [P] Initialize Go 1.26+ module in `services/collector-go/go.mod` (`cloud.google.com/go/pubsub/v2`, `cloud.google.com/go/storage`, `golang.org/x/sync`, `golang.org/x/time`, `github.com/google/uuid`) and configure linter rules in `services/collector-go/.golangci.yml`
- [X] T006 [P] Create CI/DevSecOps workflow in `.github/workflows/ci.yml` running: Go (`go vet ./...`, `golangci-lint run`, `go test -race ./...`, `govulncheck ./...`), Python with a PostgreSQL 16 service container (`ruff check .`, `ruff format --check .`, `mypy --strict .`, `pytest --cov --cov-fail-under=85`, `pip-audit`), Terraform (`terraform fmt -check -recursive`, `terraform validate`), and repository/IaC security scanners (`gitleaks`, `Trivy`)
- [X] T007 [P] Create keyless WIF deployment workflow in `.github/workflows/deploy.yml` authenticating via `google-github-actions/auth` (Workload Identity Federation, zero static SA JSON keys), building and pushing slim images to Artifact Registry, fetching `NEON_DIRECT_DATABASE_URL` from GCP Secret Manager to run Alembic migrations against `DIRECT_DATABASE_URL`, and deploying `collector-go` and `analytics-py` to Cloud Run (`min-instances=0`) *(runs AFTER initial Terraform infrastructure bootstrap in `T055`/`T057`; container image vulnerability gate `trivy image` before push/deploy is finalized in `T062` once both service Dockerfiles exist)*

**Checkpoint**: Monorepo scaffolding, linters, local PostgreSQL 16 + Pub/Sub test dependencies, and CI/DevSecOps gates are configured.

---

## Phase 2: Foundational — `services/analytics-py/` Database Models, Migrations, Schemas & Core Deal Engine

**Purpose**: Establish the relational persistence layer on PostgreSQL 16, Alembic migrations, strict integer-cent Pydantic v2 contracts, structured JSON logging, and the core currency-isolated deal intelligence engine (`deal_engine.py`) with strict TDD ordering.

**⚠️ CRITICAL**: No API route, ingestion consumer, or end-to-end user story work can begin until this phase is complete and passing against a real PostgreSQL 16 database.

### 2.1 Core Configuration, Logging & Async Database Setup

- [X] T008 Implement Pydantic Settings configuration in `services/analytics-py/src/spawnops_analytics/core/config.py` binding `DATABASE_URL` (Neon `-pooler`), `DIRECT_DATABASE_URL` (Alembic), `OPERATOR_API_TOKEN`, `CATALOG_MANIFEST_BUCKET`, `CATALOG_MANIFEST_OBJECT`, `CATALOG_MANIFEST_LOCAL_PATH`, `PUBSUB_OIDC_VERIFY`, `PUBSUB_OIDC_AUDIENCE`, `PUBSUB_PUSH_SA_EMAIL`, and `MAJOR_DISCOUNT_THRESHOLD` (default `50`)
- [X] T009 [P] Implement structured JSON logging in `services/analytics-py/src/spawnops_analytics/core/logging.py` using `structlog` with contextvars binding mandatory `trace_id` and `event_id` fields on every log entry
- [X] T010 Implement SQLAlchemy 2.0 `DeclarativeBase` and Neon PgBouncer-compatible async engine/session factory (`statement_cache_size=0`, `pool_pre_ping=True`, `NullPool` or bounded pool) in `services/analytics-py/src/spawnops_analytics/db/base.py`
- [X] T011 Configure real PostgreSQL 16 integration test harness in `services/analytics-py/tests/conftest.py` connecting to a PostgreSQL 16 database (never SQLite), running `alembic upgrade head` once per test session, truncating tables between tests, and exposing async SQLAlchemy sessions and `httpx.AsyncClient` fixtures

### 2.2 TDD: Relational Models & Alembic Initial Migration (PostgreSQL 16)

> **NOTE**: Write failing migration and schema constraint tests FIRST before implementing models and migrations.

- [X] T012 Write failing PostgreSQL 16 integration tests in `services/analytics-py/tests/integration/test_migrations.py` verifying `alembic upgrade head` creates all 5 tables, all `CHECK` constraints (`final_price_cents <= base_price_cents`, non-negative integer cents, ISO 4217 `currency`, `discount_percent` 0–100, `status`/`availability`/`channel` enums), all `UNIQUE` constraints (`uq_storefront_listings_identity`, `uq_price_snapshots_event_id`, `snapshot_id`, `uq_alert_deliveries_alert_channel`), partial indexes, and rejects floating-point columns
- [X] T013 Implement async SQLAlchemy 2.0 ORM models in `services/analytics-py/src/spawnops_analytics/db/models.py` defining all 5 entities and exact column/table constraints per `specs/001-game-price-radar/data-model.md`: `tracked_games` (`tracked_games.id`, `tracked_games.title`, `tracked_games.is_active`, `tracked_games.created_at`, `tracked_games.updated_at`), `storefront_listings` (`storefront_listings.id`, `storefront_listings.game_id`, `storefront_listings.storefront`, `storefront_listings.external_id`, `storefront_listings.store_url`, `storefront_listings.currency`, `storefront_listings.status`, `storefront_listings.target_price_cents`, `storefront_listings.last_alerted_price_cents`, `storefront_listings.last_availability`, `storefront_listings.created_at`, `storefront_listings.updated_at`), `price_snapshots` (`price_snapshots.id`, `price_snapshots.event_id`, `price_snapshots.listing_id`, `price_snapshots.base_price_cents`, `price_snapshots.final_price_cents`, `price_snapshots.discount_percent`, `price_snapshots.currency`, `price_snapshots.availability`, `price_snapshots.store_url`, `price_snapshots.collected_at`), `price_alerts` (`price_alerts.id`, `price_alerts.snapshot_id`, `price_alerts.listing_id`, `price_alerts.triggered_rules`, `price_alerts.is_historical_low`, `price_alerts.game_title`, `price_alerts.storefront`, `price_alerts.currency`, `price_alerts.base_price_cents`, `price_alerts.final_price_cents`, `price_alerts.discount_percent`, `price_alerts.store_url`, `price_alerts.created_at`), and `alert_deliveries` (`alert_deliveries.id`, `alert_deliveries.alert_id`, `alert_deliveries.channel`, `alert_deliveries.status`, `alert_deliveries.attempt_count`, `alert_deliveries.last_error`, `alert_deliveries.delivered_at`, `alert_deliveries.updated_at`) — zero `Float` columns
- [X] T014 Configure async Alembic runner in `services/analytics-py/alembic.ini` and `services/analytics-py/alembic/env.py` reading `DIRECT_DATABASE_URL` (populated from `NEON_DIRECT_DATABASE_URL` in Secret Manager) and normalizing standard Neon connection strings automatically without manual editing: rewrite `postgres://`, `postgresql://`, or `postgresql+psycopg2://` schemes to `postgresql+asyncpg://`, strip `asyncpg`-incompatible query parameters (`sslmode`, `channel_binding`), and map `sslmode` (`require`/`verify-ca`/`verify-full` → SSL enabled via `connect_args={"ssl": ...}`; `disable` → no SSL for local dev). Author the initial migration in `services/analytics-py/alembic/versions/0001_initial_schema.py` creating all 5 tables, `CHECK` constraints, `UNIQUE` constraints, and performance/partial indexes per `specs/001-game-price-radar/data-model.md`, then verify `test_migrations.py` passes against PostgreSQL 16 (including unit tests for Neon URL normalization)

### 2.3 TDD: Strict Pydantic v2 Schemas (Integer Cents & ISO 4217 Currency)

- [X] T015 Write failing unit tests in `services/analytics-py/tests/unit/test_schemas.py` verifying strict rejection of float prices (e.g., `99.90`), negative cents, `final_price_cents > base_price_cents`, invalid ISO 4217 currencies (`"br"`, `"USDT"`), invalid UUID v4 `event_id`, `additionalProperties`, and `discount_percent` outside `0..100` across `PriceCollectedEvent`, `CreateGameRequest`, `CreateListingRequest`, `UpdateListingRequest`, and `DeliveryAckRequest`
- [X] T016 [P] Implement strict Pydantic v2 event and Pub/Sub envelope schemas (`PriceCollectedEvent`, `PubSubPushEnvelope`, `ActiveListingsManifest`) in `services/analytics-py/src/spawnops_analytics/schemas/events.py` matching `specs/001-game-price-radar/contracts/pubsub-raw-game-prices.schema.json` and `catalog-manifest.schema.json` (enforcing `StrictInt` for `price_snapshots.base_price_cents`, `price_snapshots.final_price_cents`, `price_snapshots.discount_percent` and ISO 4217 `price_snapshots.currency` per `data-model.md`)
- [X] T017 [P] Implement strict Pydantic v2 catalog, history, deal, and alert API schemas in `services/analytics-py/src/spawnops_analytics/schemas/catalog.py` and `services/analytics-py/src/spawnops_analytics/schemas/deals.py` matching `specs/001-game-price-radar/contracts/analytics-api.openapi.yaml` and citing `tracked_games.title`, `storefront_listings.storefront`, `storefront_listings.external_id`, `storefront_listings.currency`, `storefront_listings.status`, `storefront_listings.target_price_cents`, `price_alerts.triggered_rules`, and `alert_deliveries.channel` / `alert_deliveries.status` per `data-model.md`

### 2.4 TDD: Core Deal Intelligence Engine (`deal_engine.py`)

- [X] T018 Write failing unit tests in `services/analytics-py/tests/unit/test_deal_engine.py` covering pure rule evaluation: (a) first-ever snapshot baseline does NOT trigger `all_time_low` while still evaluating `target_price_reached` and `major_discount_drop`, (b) consolidation of 2–3 simultaneous rules into one alert, (c) free-to-play (`base=0, final=0`) never triggers `all_time_low` or `major_discount_drop`, (d) 100%-off giveaway (`base>0, final=0`) triggers all applicable rules, (e) missing `target_price_cents` skips target rule cleanly, (f) strict state-change suppression (`final >= last_alerted_price_cents` suppresses; `final < last_alerted_price_cents` alerts; non-qualifying price resets `last_alerted_price_cents = None`), and (g) `unavailable`/`delisted` snapshots skip deal evaluation without modifying historical lows or suppression state
- [X] T019 Write failing PostgreSQL 16 integration tests in `services/analytics-py/tests/integration/test_deal_engine_pg.py` verifying: `SELECT ... FOR UPDATE` row locking on `storefront_listings`, rejection of unknown `listing_id` or `event.currency != listing.currency` mismatch, idempotent `INSERT ... ON CONFLICT (event_id) DO NOTHING` absorbing 3x duplicate deliveries (`SC-004`), strict currency isolation (`BRL` vs. `USD` on same game/storefront never cross-comparing), atomic creation of 1 `price_alerts` row + 2 `alert_deliveries` rows (`discord`, `telegram` as `pending`), and `last_alerted_price_cents` reset on price rise followed by re-alert on subsequent drop (`FR-014`)
- [X] T020 Implement `services/analytics-py/src/spawnops_analytics/services/deal_engine.py` enforcing `SELECT ... FOR UPDATE` on `storefront_listings`, validating parent `listing_id` existence and `event.currency == storefront_listings.currency` (raising a typed domain validation error on mismatch), `INSERT ... ON CONFLICT (event_id) DO NOTHING RETURNING id` on `price_snapshots.event_id`, ignoring non-monetary `0` sentinels when `price_snapshots.availability IN ('unavailable', 'delisted')`, currency-isolated historical-low queries over `price_snapshots.final_price_cents` filtered by `price_snapshots.listing_id`, `price_snapshots.currency`, and `price_snapshots.availability = 'available'`, consolidated `price_alerts` creation, `alert_deliveries` seeding (`discord`, `telegram`), and `storefront_listings.last_alerted_price_cents` / `storefront_listings.last_availability` transitions per `data-model.md` and `FR-009`–`FR-014`

**Checkpoint**: `services/analytics-py/` database schema, Alembic migrations, strict schemas, and `deal_engine.py` pass all unit and PostgreSQL 16 integration tests.

---

## Phase 3: `services/analytics-py/` REST API, Atomic Manifest Exporter & OIDC Pub/Sub Ingestion

**Purpose**: Implement all HTTP surfaces of `services/analytics-py/` (public read APIs, Bearer-authenticated catalog & delivery-ack mutations, atomic post-commit GCS/local manifest export, and Google OIDC-verified Pub/Sub push ingestion) strictly test-first.

**Independent Test**: Verified via `pytest` against PostgreSQL 16 covering catalog registration/pause/resume + auth boundaries (US1), OIDC push ingestion + consolidated alert creation + per-channel delivery ack (US2), and chronological history, currency-grouped active deals, and alert queries (US3).

### 3.0 TDD: Phase 2 Domain & Schema Hardening Patch (Code Review CR-001)

- [X] T063 [US1] [US2] Apply Phase 2 code-review domain & schema hardening patch strictly test-first (write failing unit/PostgreSQL integration tests in `services/analytics-py/tests/unit/test_schemas.py`, `services/analytics-py/tests/unit/test_deal_engine.py`, and `services/analytics-py/tests/integration/test_deal_engine_pg.py`, then update `services/analytics-py/src/spawnops_analytics/schemas/events.py`, `services/analytics-py/src/spawnops_analytics/schemas/catalog.py`, and `services/analytics-py/src/spawnops_analytics/services/deal_engine.py`) per `data-model.md` §A: (1) out-of-order `collected_at` event handling (persist snapshot idempotently, skip listing state mutation and `price_alerts` emission when `event.collected_at < prior_max_collected_at`), (2) integer-only `discount_percent` consistency with `base_price_cents`/`final_price_cents` in `PriceCollectedEvent` plus strict `storefront` and `external_id` match validation against `storefront_listings` in `deal_engine.py`, (3) paused listing (`status == 'paused'` or `tracked_games.is_active == False`) snapshot persistence with alert suppression, and (4) mutual exclusion in `UpdateListingRequest` rejecting simultaneous non-null `target_price_cents` and `clear_target_price=True`

### 3.1 TDD: Auth Dependencies (Operator Bearer & Google OIDC Push Verifier)

- [X] T021 [P] [US1] Write failing unit tests in `services/analytics-py/tests/unit/test_auth_oidc.py` verifying Operator Bearer token constant-time comparison (`401` on missing/wrong token) and Google OIDC JWT verification (validating signature, issuer `https://accounts.google.com`, audience matching Cloud Run URL, and `email` matching authorized Pub/Sub push SA; `401` on invalid/expired/mismatched tokens; bypass only when `PUBSUB_OIDC_VERIFY=false` in local dev)
- [X] T022 [US1] Implement FastAPI dependencies (`get_db_session`, `require_operator_token`, `verify_pubsub_oidc_token`) in `services/analytics-py/src/spawnops_analytics/api/deps.py` using `hmac.compare_digest` and `google.oauth2.id_token.verify_oauth2_token` per `FR-004a` and Constitution Principle IV

### 3.2 TDD: Atomic Post-Commit Catalog Manifest Exporter (`manifest_exporter.py`) & Catalog Service

- [X] T023 [P] [US1] Write failing unit tests in `services/analytics-py/tests/unit/test_manifest_exporter.py` verifying: JSON output strictly matches `specs/001-game-price-radar/contracts/catalog-manifest.schema.json`, only `status == "active"` listings are included, atomic local-file write fallback (`tempfile` + `os.replace`) works for dev/tests, GCS upload writes `application/json` with `Cache-Control: no-store`, and export queries the latest committed catalog state post-commit to prevent out-of-order manifest overwrites
- [X] T024 [US1] Implement `services/analytics-py/src/spawnops_analytics/services/manifest_exporter.py` querying the latest committed `storefront_listings` where `status = 'active'` in a fresh post-commit read and atomically writing `active-listings.json` to GCS (`google-cloud-storage`) or local filesystem fallback (`CATALOG_MANIFEST_LOCAL_PATH`) per `R-001`
- [X] T025 [US1] Implement `services/analytics-py/src/spawnops_analytics/services/catalog_service.py` handling game registration, listing addition (`409 Conflict` on duplicate `uq_storefront_listings_identity`), listing status/target updates (`clear_target_price` support), committing the PostgreSQL transaction first, and then invoking `manifest_exporter.export_active_listings()` post-commit

### 3.3 TDD: Catalog, Deals/History/Alerts & Pub/Sub Push Routes

- [X] T026 [P] [US1] Write failing PostgreSQL 16 integration tests in `services/analytics-py/tests/integration/test_catalog_api.py` covering `GET /healthz`, `GET /api/v1/games` (public read + `status`, `storefront`, `currency` filters), `POST /api/v1/games` (`401` unauthenticated, `201` authenticated, `409` duplicate listing, manifest updated), `POST /api/v1/games/{game_id}/listings` (`401`, `404`, `409`, `201`), and `PATCH /api/v1/listings/{listing_id}` (pause/resume, set/clear `target_price_cents`, `422` on simultaneous non-null `target_price_cents` + `clear_target_price=true`, paused listing removed from manifest)
- [X] T027 [P] [US3] Write failing PostgreSQL 16 integration tests in `services/analytics-py/tests/integration/test_deals_api.py` covering public read endpoints `GET /api/v1/games/{game_id}/history` (chronological snapshots, `storefront`/`currency` filters, accurate `is_historical_low` per `(storefront, currency)`, `404` unknown game), `GET /api/v1/deals` (strict currency grouping `BRL` separated from `USD`, `min_discount` filter, zero cross-currency mixing), PostgreSQL `EXPLAIN` index-usage verification confirming history and deal queries leverage `ix_price_snapshots_listing_collected_desc` and `ix_price_snapshots_listing_currency_min` (`SC-007`), `GET /api/v1/alerts` (`limit` param + embedded `deliveries`), `GET /api/v1/alerts/pending` (`channel` & `max_attempts` filters), and Bearer-protected `POST /api/v1/alerts/{alert_id}/deliveries/{channel}` (`pending -> delivered` idempotent no-op on repeat, `pending -> failed -> delivered` retry, `401` unauthenticated, `404` unknown)
- [X] T028 [P] [US2] Write failing PostgreSQL 16 integration tests in `services/analytics-py/tests/integration/test_ingestion_api.py` covering `POST /internal/pubsub/price-collected`: `401` on invalid/missing OIDC JWT, `200 OK` on valid base64 `PriceCollectedEvent` (creating snapshot + consolidated alert + `discord`/`telegram` pending deliveries), `200 OK` idempotent no-op on duplicate `event_id` and no-alert persistence on out-of-order `collected_at` or paused listing, `422` on malformed JSON, negative/float prices, inconsistent `discount_percent`, unknown `listing_id`, or `currency`/`storefront`/`external_id` mismatch (for Pub/Sub DLQ routing after 5 attempts), `503` on simulated transient DB error, and `structlog` JSON output containing `trace_id` and `event_id`
- [X] T029 [P] [US1] Implement `GET /healthz` in `services/analytics-py/src/spawnops_analytics/api/routes/health.py` and catalog endpoints (`GET /api/v1/games`, `POST /api/v1/games`, `POST /api/v1/games/{game_id}/listings`, `PATCH /api/v1/listings/{listing_id}`) in `services/analytics-py/src/spawnops_analytics/api/routes/catalog.py` matching `contracts/analytics-api.openapi.yaml`
- [X] T030 [P] [US3] Implement public query endpoints (`GET /api/v1/games/{game_id}/history`, `GET /api/v1/deals`, `GET /api/v1/alerts`, `GET /api/v1/alerts/pending`) and Operator Bearer-protected `POST /api/v1/alerts/{alert_id}/deliveries/{channel}` (enforcing `alert_deliveries.status`, `alert_deliveries.attempt_count`, `alert_deliveries.last_error`, `alert_deliveries.delivered_at` transitions per `data-model.md`) in `services/analytics-py/src/spawnops_analytics/api/routes/deals.py`
- [X] T031 [US2] Implement OIDC-protected `POST /internal/pubsub/price-collected` in `services/analytics-py/src/spawnops_analytics/api/routes/ingestion.py` decoding base64 `PubSubPushEnvelope`, validating `PriceCollectedEvent` (`422` on schema failure, inconsistent `discount_percent`, unknown `listing_id`, or `currency`/`storefront`/`external_id` mismatch), binding `trace_id` and `event_id` to `structlog`, invoking `deal_engine`, and returning `503` on transient `SQLAlchemyError`
- [X] T032 [US1] Wire FastAPI application factory, exception handlers, and request `trace_id` middleware in `services/analytics-py/src/spawnops_analytics/main.py` and create slim non-root Python 3.12 container image in `services/analytics-py/Dockerfile`
- [X] T033 [US1] Run full `services/analytics-py/` verification suite (`ruff check .`, `ruff format --check .`, `mypy --strict .`, `pytest --cov --cov-fail-under=85`, `pip-audit`) against PostgreSQL 16 and verify >=85% coverage with zero errors

### 3.4 TDD: Phase 3 Architect Review Hardening Patch (Code Review CR-002 — Non-Blocking for Phase 4)

- [X] T064 [US1] [US2] [US3] Apply Phase 3 Architect review hardening patch strictly test-first (write failing unit/PostgreSQL integration tests before production edits) in `services/analytics-py/`: (1) reject `PriceCollectedEvent` payloads with `collected_at > now_utc + 5 minutes` with HTTP `422` (`future_collected_at` → DLQ) using an injectable UTC clock per `data-model.md` §A.1, (2) unify read-time `is_historical_low` in `services/queries.py` (`history_statement` and `get_active_deals`) to partition strictly by `(listing_id, currency)` and require an active discount (`final_price_cents < base_price_cents`) matching the listing's all-time `available` minimum per `data-model.md` §C, (3) add `limit` query parameter (`ge=1, le=200, default=100`, oldest-first) to `GET /api/v1/alerts/pending` matching `contracts/analytics-api.openapi.yaml`, and (4) add a fail-closed startup guard in `core/config.py` rejecting `PUBSUB_OIDC_VERIFY=false` when running on Cloud Run (`K_SERVICE` environment variable is set)

**Checkpoint**: Phase 3 (`31ef959`) is **APPROVED** by Architect review (455 tests, 97.41% coverage, all Python/security gates green). **Phase 4 (`services/collector-go/`) is AUTHORIZED to begin immediately**; `T064` (CR-002) may be executed before Phase 4 or prior to Phase 5/6 integration.

---

## Phase 4: `services/collector-go/` Adapters, Manifest Loader, Worker Pool & Pub/Sub Publisher

**Purpose**: Implement the concurrent Go 1.26+ price collector for Steam and GOG with exact string-to-cents integer parsing, GCS/local manifest loading, bounded `errgroup` worker pool, per-domain rate limiting, full-jitter exponential backoff, structured `log/slog` JSON logging, and Pub/Sub publishing (`raw-game-prices`) strictly test-first.

**Independent Test**: Verified via `go test -race ./...` using `httptest` mock servers for Steam/GOG and an in-memory/emulator Pub/Sub publisher, confirming fault isolation (`SC-002`), zero floating-point conversion errors (`SC-003`), rate limiting, and contract-compliant `PriceCollectedEvent` JSON emission (US1).

### 4.1 TDD: Config & Domain Event Contract

- [X] T034 [P] [US1] Write failing unit tests in `services/collector-go/internal/config/config_test.go` and `services/collector-go/internal/domain/event_test.go` verifying env parsing defaults (`MAX_CONCURRENCY=10`, Steam `1 req/s`, GOG `2 req/s`), `PriceCollectedEvent` JSON serialization matching `contracts/pubsub-raw-game-prices.schema.json` (integer `int64` cents, UUID v4 `event_id`, ISO 4217 `currency`, UTC RFC 3339 `collected_at`), and validation rejecting negative prices or `final > base`
- [X] T035 [P] [US1] Implement `services/collector-go/internal/config/config.go` and `services/collector-go/internal/domain/event.go` using strictly `int64` for `BasePriceCents` and `FinalPriceCents` (zero `float32`/`float64` fields)

### 4.2 TDD: StoreAdapter Interface, Exact String-to-Cents Parser, Steam & GOG Adapters

- [X] T036 [P] [US1] Write failing unit tests in `services/collector-go/internal/adapter/adapter_test.go` for `ParseDecimalPriceToCents(raw string) (int64, error)` covering `"49.99" -> 4999`, `"19.99" -> 1999`, `"0.00" -> 0`, `"100" -> 10000`, `"9.5" -> 950`, `"249,90"` / currency-symbol rejection, negative values, and >2 decimal places (zero `strconv.ParseFloat` usage)
- [X] T037 [P] [US1] Write failing `httptest` unit tests in `services/collector-go/internal/adapter/steam_test.go` covering Steam `appdetails` for `BRL` (`cc=br`) and `USD` (`cc=us`): normal discounted price, 100%-off temporary giveaway (`base>0, final=0, discount=100`), free-to-play (`is_free=true`, no `price_overview` -> `base=0, final=0, discount=0, available`), `success=false` -> `availability="delisted"`, HTTP `429` with `Retry-After`, and HTTP `500` transient error
- [X] T038 [P] [US1] Write failing `httptest` unit tests in `services/collector-go/internal/adapter/gog_test.go` covering GOG `/products/{id}/prices?countryCode=BR|US&currency=BRL|USD` JSON responses (`_embedded.prices[]`) for `BRL` and `USD`, exact minor-unit string parsing (`"2499 BRL" -> 2499`), discounted games, free/giveaway items, `404` and `400 PRICES_NOT_FOUND` -> `availability="delisted"`, `400 UNSUPPORTED_CURRENCY_FOR_COUNTRY`, HTTP `429`, and HTTP `5xx` errors
- [X] T039 [US1] Implement `StoreAdapter` interface, typed `TransientError` (with optional `RetryAfter`), and exact string-to-cents parser `ParseDecimalPriceToCents` in `services/collector-go/internal/adapter/adapter.go` (strictly integer arithmetic, zero floats)
- [X] T040 [P] [US1] Implement Steam adapter in `services/collector-go/internal/adapter/steam.go` querying `appdetails` with `cc=br|us` and normalizing directly from integer cents per `R-002`
- [X] T041 [P] [US1] Implement GOG adapter in `services/collector-go/internal/adapter/gog.go` querying `https://api.gog.com/products/{id}/prices` with `countryCode=BR|US` and `currency=BRL|USD`, parsing `"<minor_units> <ISO4217>"` strings strictly via integer arithmetic and mapping `404` / `400 PRICES_NOT_FOUND` to `availability="delisted"` per `R-002`

### 4.3 TDD: Catalog Manifest Loader (GCS + Local File Fallback)

- [X] T042 [P] [US1] Write failing unit tests in `services/collector-go/internal/catalog/loader_test.go` verifying local JSON file loading (`CATALOG_MANIFEST_PATH`), GCS reader loading via mock reader interface, schema validation (`schema_version == "1.0"`, valid UUID/currency), and error handling on corrupt/missing manifests
- [X] T043 [US1] Implement GCS and local-file `ActiveListingsManifest` loader in `services/collector-go/internal/catalog/loader.go` matching `contracts/catalog-manifest.schema.json`

### 4.4 TDD: Bounded Worker Pool, Per-Domain Rate Limiting, Jitter Backoff & Pub/Sub Publisher

- [X] T044 [P] [US1] Write failing unit tests in `services/collector-go/internal/collector/runner_test.go` verifying: bounded concurrency (`errgroup.SetLimit`), per-domain `rate.Limiter` isolation (Steam throttle does not block GOG), exponential backoff with full jitter up to 3 attempts on `429`/`5xx`/transport errors (honoring `Retry-After`), 100% fault isolation when one storefront fails (`SC-002`), unique UUID v4 `event_id` generation per snapshot, and structured `log/slog` JSON logs containing `trace_id` and `event_id`
- [X] T045 [P] [US1] Write failing unit tests in `services/collector-go/internal/publisher/pubsub_test.go` verifying `PriceCollectedEvent` JSON serialization, Pub/Sub message attributes (`event_id`, `trace_id`, `storefront`, `currency`), and error propagation when topic publishing fails
- [X] T046 [US1] Implement bounded `errgroup` collection runner with per-domain `golang.org/x/time/rate` limiters, full-jitter exponential backoff, and fault-isolated summary metrics in `services/collector-go/internal/collector/runner.go` per `R-003`
- [X] T047 [US1] Implement GCP Cloud Pub/Sub publisher for `raw-game-prices` using `cloud.google.com/go/pubsub/v2` (compatible with `PUBSUB_EMULATOR_HOST`) in `services/collector-go/internal/publisher/pubsub.go`

### 4.5 TDD: Internal HTTP Server, Entrypoint & Container Image

- [X] T048 [P] [US1] Write failing `httptest` unit tests in `services/collector-go/internal/httpserver/handler_test.go` verifying `GET /healthz` (`200 {"status":"ok"}`), `POST /internal/collect` (`200` summary JSON matching `contracts/collector-internal.openapi.yaml`, `X-Cloud-Trace-Context` extraction into `trace_id` or fallback generation, `500` on fatal manifest/publisher error)
- [X] T049 [US1] Implement HTTP handlers and `log/slog` JSON middleware in `services/collector-go/internal/httpserver/handler.go` and server entrypoint with graceful shutdown in `services/collector-go/cmd/collector/main.go`
- [X] T050 [US1] Create multi-stage distroless Go 1.26+ container image (matching `go.mod`) in `services/collector-go/Dockerfile` and run full Go verification gates (`go vet ./...`, `golangci-lint run`, `go test -race ./...`, `govulncheck ./...`)

### 4.6 TDD: Phase 4 Architect Review Hardening Patch (Code Review CR-003 — Non-Blocking for Phase 5)

- [X] T065 [US1] Apply Phase 4 Architect review hardening patch strictly test-first (write failing unit tests before production edits) in `services/collector-go/`: (1) replace integer RPS env vars with float-free `time.Duration` intervals (`rate.Every`) in `internal/config/config.go` and `internal/collector/runner.go` using conservative defaults `STEAM_RATE_LIMIT_INTERVAL=2s` (`0.5 req/s`, 150 req / 5 min, burst `2`, staying safely below Steam's ~200 req / 5 min limit) and `GOG_RATE_LIMIT_INTERVAL=500ms` (`2 req/s`, burst `4`), and cap `COLLECTION_TIMEOUT` at `29m30s` (`1770s`) so Cloud Scheduler's `1800s` max `attempt_deadline` can always satisfy `>= COLLECTION_TIMEOUT + 30s`; (2) add fail-closed Cloud Run startup guard in `internal/config/config.go` rejecting `CATALOG_MANIFEST_PATH`, `PUBSUB_EMULATOR_HOST`, or `STORAGE_EMULATOR_HOST` whenever `K_SERVICE` is set (mirroring `analytics-py` `T064`); (3) add `defer recover()` inside per-storefront worker goroutines in `internal/collector/runner.go` so an unexpected panic in one listing logs `listing_collection_failed` (`reason="worker_panic"`), increments `failed_listings`, and never crashes the process (`SC-002`); and (4) propagate process `SIGTERM` cancellation to in-flight collection cycles in `cmd/collector/main.go` + `internal/httpserver/handler.go` (still detached from client disconnects via `context.WithoutCancel(r.Context())`, but cancelled when the server begins graceful shutdown so in-flight cycles stop launching new listings and flush within the 8s grace window). *(Deferred to Phase 2: strict storefront host allowlist for `store_url` in `analytics-py` — operator-authenticated and never fetched by `collector-go`.)*

**Checkpoint**: Phase 4 (`b469ab8`) and `T064` (`33f67cd`) are **APPROVED** by Architect review (476 Python tests at 97.47% coverage; 8/8 Go packages at 90.9% coverage under `-race`; all static, security, Trivy image, and live E2E smoke gates green). **Phase 5 (`workflows/n8n/` & `infra/terraform/`) is AUTHORIZED to begin immediately**; `T065` (CR-003) may be executed before, alongside, or immediately after Phase 5, and MUST be completed before Phase 6 (`T060`/`T061`) sign-off.

---

## Phase 5: n8n Outbound Alert Workflow & Serverless Terraform IaC

**Purpose**: Deliver the declarative n8n Discord/Telegram alert dispatcher workflow (`workflows/n8n/`) and all GCP serverless Terraform modules (`infra/terraform/`) enforcing `min-instances=0`, WIF, Secret Manager, Pub/Sub + DLQ, Cloud Scheduler, and FinOps budget compliance (`< US$ 10.00/month`).

### 5.1 Declarative n8n Workflow (Discord & Telegram Notifications)

- [X] T051 [US2] Author declarative n8n workflow in `workflows/n8n/deal-alert-dispatcher.json` that polls `GET /api/v1/alerts/pending` (using bounded `limit`, default `100`, oldest-first) on a 1-minute schedule, formats integer cents with currency code/symbol (zero float drift), branches independently to **Discord** (Webhook Embed) and **Telegram** (Bot API Markdown message) including game title, storefront, original price, final price, discount %, historical-low badge, triggered rules, and direct `store_url` (`FR-018`), and reports per-channel `delivered` or `failed` status to `POST /api/v1/alerts/{alert_id}/deliveries/{channel}` using `OPERATOR_API_TOKEN` from n8n credentials (`FR-019`). **Security constraint**: `error_message` sent on `failed` acknowledgments MUST be sanitized to a short, non-sensitive summary (e.g., `"Discord webhook HTTP 502"` or `"Telegram Bot API timeout"`) and MUST NEVER contain webhook URLs, bot tokens, authorization headers, or raw stack/response dumps because `alert_deliveries.last_error` is publicly exposed via `GET /api/v1/alerts`

### 5.2 Serverless GCP Terraform Modules (`infra/terraform/`)

- [X] T052 [P] [US1] Implement least-privilege IAM and GitHub Actions Workload Identity Federation module in `infra/terraform/modules/iam-wif/main.tf`, `variables.tf`, and `outputs.tf` defining Workload Identity Pool/Provider (keyless CI/CD) with a mandatory `attribute_condition` on `google_iam_workload_identity_pool_provider` restricting authentication strictly to repository `Jos3Vitor34/spawn-ops` and branch `refs/heads/main` (`assertion.repository == 'Jos3Vitor34/spawn-ops' && assertion.ref == 'refs/heads/main'`), dedicated Service Accounts (`sa-collector`, `sa-analytics`, `sa-pubsub-push`, `sa-scheduler`, `sa-github-deploy`), and scoped IAM bindings (zero static keys per Constitution Principle IV): grant `roles/secretmanager.secretAccessor` on `NEON_DIRECT_DATABASE_URL` exclusively to `sa-github-deploy` (used by `deploy.yml` for Alembic migrations), keeping `sa-analytics` restricted strictly to `NEON_DATABASE_URL` and `OPERATOR_API_TOKEN`
- [X] T053 [P] [US1] Implement GCS catalog manifest bucket (`us-central1`, uniform bucket-level access, private, no public access) and GCP Secret Manager secret shells (`NEON_DATABASE_URL`, `NEON_DIRECT_DATABASE_URL`, `OPERATOR_API_TOKEN` — 3/6 active secrets within the `$0.00` GCP Free Tier) module in `infra/terraform/modules/storage-secrets/main.tf`, `variables.tf`, and `outputs.tf`
- [X] T054 [P] [US2] Implement Cloud Pub/Sub module in `infra/terraform/modules/pubsub/main.tf`, `variables.tf`, and `outputs.tf` provisioning `raw-game-prices` topic, `raw-game-prices-dlq` dead-letter topic, dead-letter policy (`max_delivery_attempts = 5`), exponential retry policy (`10s`–`600s`), and OIDC-authenticated Push subscription targeting `analytics-py`'s `/internal/pubsub/price-collected` using `sa-pubsub-push`
- [X] T055 [P] [US1] Implement Cloud Run module in `infra/terraform/modules/cloud-run/main.tf`, `variables.tf`, and `outputs.tf` provisioning `google_cloud_run_v2_service` resources for `collector-go` (`min-instances = 0`, `max_instance_count = 1` to prevent overlapping collection cycles, `timeout >= COLLECTION_TIMEOUT + 30s` — default `630s` for `COLLECTION_TIMEOUT=10m`, `256Mi`, `1 vCPU`, internal/IAM-protected, setting `COLLECTION_TIMEOUT=10m`, `STEAM_RATE_LIMIT_INTERVAL=2s`, `GOG_RATE_LIMIT_INTERVAL=500ms`) and `analytics-py` (`min-instances = 0`, `max_instance_count = 5`, `512Mi`, `1 vCPU`, mounting Secret Manager secret `NEON_DATABASE_URL` into env var `DATABASE_URL` and secret `OPERATOR_API_TOKEN` into env var `OPERATOR_API_TOKEN`, `PUBSUB_OIDC_VERIFY=true`) plus Artifact Registry cleanup policy (keep latest 3 tags). Enforce the Terraform-first bootstrap and anti-drift contract with `T007`: initialize both `google_cloud_run_v2_service` resources with a public placeholder image (e.g., `us-docker.pkg.dev/cloudrun/container/hello`) and declare `lifecycle { ignore_changes = [template[0].containers[0].image] }` so subsequent `terraform apply` runs never revert container revisions deployed by CD (`gcloud run deploy`)
- [X] T056 [P] [US1] Implement Cloud Scheduler module in `infra/terraform/modules/scheduler/main.tf`, `variables.tf`, and `outputs.tf` provisioning the 6-hour cron job (`0 */6 * * *`) invoking `collector-go`'s `POST /internal/collect` via OIDC (`sa-scheduler` with `roles/run.invoker`), with `attempt_deadline >= COLLECTION_TIMEOUT + 30s` (default `630s`, max `1800s`) and `retry_config { retry_count = 0 }` (preventing duplicate collection runs with fresh `event_id`s on slow/partial cycles)
- [X] T057 [US1] Wire production root environment in `infra/terraform/environments/prod/main.tf`, `variables.tf`, `outputs.tf`, and `backend.tf` connecting all 5 modules, then run `terraform fmt -check -recursive`, `terraform validate`, and `trivy config infra/terraform/`
- [X] T062 [US1] Harden `.github/workflows/deploy.yml` (`T007`) to execute `trivy image --exit-code 1 --severity HIGH,CRITICAL` vulnerability scans against the newly built `collector-go` (`T050`) and `analytics-py` (`T032`) Docker images BEFORE pushing them to Artifact Registry or deploying to Cloud Run, failing the pipeline on blocking CVEs per Constitution Principle V, and verify the workflow aligns with the Terraform-first Cloud Run bootstrap order (`T055`)

**Checkpoint**: Declarative n8n alert workflow and all serverless GCP Terraform modules pass formatting, validation, and Trivy IaC security scans.

---

## Phase 6: Polish — Bilingual Root Documentation & End-to-End Quickstart Verification

**Purpose**: Maintain bilingual root documentation parity (`README.md` EN + `README.pt-BR.md` PT-BR) per Constitution Principle VI and execute the complete end-to-end validation suite from `specs/001-game-price-radar/quickstart.md`.

- [ ] T058 [P] Write root English documentation in `README.md` covering SpawnOps architecture diagram, polyglot boundaries, FinOps `< US$ 10/month` serverless design, local setup (`docker-compose.yml` + Alembic), API endpoints, n8n workflow import, Terraform deployment, quality gates, and Apache 2.0 license
- [ ] T059 [P] Write root Brazilian Portuguese documentation in `README.pt-BR.md` with full content parity to `README.md` per Constitution Principle VI
- [ ] T060 Execute all 4 end-to-end scenarios in `specs/001-game-price-radar/quickstart.md` locally against PostgreSQL 16 and Pub/Sub Emulator (Scenario 1: catalog CRUD + auth + manifest; Scenario 2: `collector-go` run + `log/slog` correlation; Scenario 3: idempotent ingestion + baseline + consolidated alert + strict suppression + price-rise reset; Scenario 4: currency-grouped deals + history + per-channel delivery ack)
- [ ] T061 Run all repository-wide constitutional quality and DevSecOps gates (`go vet`, `golangci-lint`, `go test -race ./...`, `govulncheck ./...`, `ruff check`, `ruff format --check`, `mypy --strict`, `pytest --cov --cov-fail-under=85`, `pip-audit`, `terraform fmt -check`, `terraform validate`, `gitleaks detect --source .`, `trivy fs .`, and `trivy image` against locally built `collector-go` and `analytics-py` images) and confirm zero errors

---

## Dependencies & Execution Order

### Phase Dependencies

- **Phase 1 (Setup & CI)**: No dependencies — start immediately.
- **Phase 2 (`analytics-py` Foundational)**: Depends on Phase 1 (`T001`, `T003`, `T004`). **BLOCKS** Phase 3 and end-to-end verification.
- **Phase 3 (`analytics-py` API, Manifest Exporter & Ingestion)**: Depends on Phase 2 completion.
- **Phase 4 (`collector-go`)**: Depends on Phase 1 (`T001`, `T005`) and contract schemas (`contracts/`). Can execute **in parallel** with Phases 2 and 3 because `collector-go` and `analytics-py` are decoupled by `active-listings.json` and `raw-game-prices`!
- **Phase 5 (`workflows/n8n/` & `infra/terraform/`)**: Depends on Phase 1 (`T001`) and finalized contracts/container layouts from Phases 3 & 4 (Terraform module authoring `T052`–`T056` can run in parallel once image/env contracts are stable; `T062` depends on `T007`, `T032`, `T050`, and `T055`).
- **Phase 6 (Docs & E2E Verification)**: Depends on Phases 1–5 completion.

### Production Bootstrap Order (`T055` ↔ `T007` / `T062`)

1. **Terraform Bootstrap (`T052`–`T057`)**: Apply `infra/terraform/environments/prod/` first to create WIF (`attribute_condition` locked to `Jos3Vitor34/spawn-ops` + `refs/heads/main`), Service Accounts, Secret Manager shells, GCS bucket, Artifact Registry, Pub/Sub, Cloud Scheduler, and Cloud Run services initialized with a public placeholder image and `lifecycle { ignore_changes = [template[0].containers[0].image] }`.
2. **Secret Population**: Populate initial Secret Manager versions for `NEON_DATABASE_URL`, `NEON_DIRECT_DATABASE_URL` (standard Neon connection string — normalized automatically by `T014` in Alembic `env.py`), and `OPERATOR_API_TOKEN`.
3. **CD Application Rollout (`T007` + `T062`)**: Run `.github/workflows/deploy.yml` on `refs/heads/main` to authenticate via WIF, build `collector-go` and `analytics-py` images, run `trivy image` scans before push, push to Artifact Registry, execute Alembic migrations, and deploy live revisions via `gcloud run deploy`. Future `terraform apply` runs will not revert CD-deployed images thanks to `ignore_changes`.

### User Story Traceability & Completion Order

- **US1 (P1 — Catalog Management & Automated Price Snapshot Recording)**: Completed across Phase 2 (`T008`–`T017`), Phase 3 (`T063`, `T021`–`T026`, `T029`, `T032`–`T033`), Phase 4 (`T034`–`T050`), and Phase 5 (`T052`, `T053`, `T055`–`T057`, `T062`).
- **US2 (P2 — Historical-Low & Target-Price Detection with Outbound Alerts)**: Completed across Phase 2 (`T018`–`T020`), Phase 3 (`T063`, `T028`, `T031`), and Phase 5 (`T051`, `T054`).
- **US3 (P3 — Price History & Best-Deals Querying)**: Completed in Phase 3 (`T027`, `T030`).

### Parallel Execution Examples

```bash
# Phase 1 parallel setup tasks:
T002 (LICENSE) | T003 (docker-compose.yml) | T004 (pyproject.toml) | T005 (go.mod/.golangci.yml) | T006 (ci.yml) | T007 (deploy.yml)

# Phase 4 parallel TDD tests (before adapter/loader/runner implementation):
T036 (adapter_test.go) | T037 (steam_test.go) | T038 (gog_test.go) | T042 (loader_test.go) | T044 (runner_test.go) | T045 (pubsub_test.go)

# Phase 5 parallel Terraform modules:
T052 (iam-wif) | T053 (storage-secrets) | T054 (pubsub) | T055 (cloud-run) | T056 (scheduler)
```

## Implementation Strategy

1. **MVP Increment (US1 + US2 Core)**: Complete Phase 1 → Phase 2 → Phase 3 (`T021`–`T026`, `T028`–`T033`) + Phase 4 (`T034`–`T050`) in parallel → validate catalog registration, scheduled Steam/GOG collection, Pub/Sub publishing, idempotent ingestion, and consolidated alert generation.
2. **Full Phase 1 Delivery (US3 + Outbound Notifications + Serverless IaC)**: Complete Phase 3 query routes (`T027`, `T030`), Phase 5 (`T051`–`T057`, `T062`), and Phase 6 (`T058`–`T061`).
3. **TDD Discipline**: Never skip writing and running the failing test task (`T012`, `T015`, `T018`, `T019`, `T021`, `T023`, `T026`–`T028`, `T034`, `T036`–`T038`, `T042`, `T044`–`T045`, `T048`) before editing its corresponding implementation file.
