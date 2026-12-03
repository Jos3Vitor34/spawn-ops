---

description: "Dependency-ordered TDD task list for Phase 2: Multi-Store Price Comparison, Interactive Telegram Commands & Delivery Hardening"
---

# Tasks: Multi-Store Price Comparison, Interactive Telegram Commands & Delivery Hardening (Phase 2)

**Input**: Design documents from `/specs/002-multistore-price-comparison/`

**Prerequisites**: [plan.md](./plan.md), [spec.md](./spec.md), [research.md](./research.md), [data-model.md](./data-model.md), [contracts/analytics-api.openapi.yaml](./contracts/analytics-api.openapi.yaml), [contracts/collector-internal.openapi.yaml](./contracts/collector-internal.openapi.yaml), [quickstart.md](./quickstart.md)

**Tests**: MANDATORY per SpawnOps Constitution Principle V (TDD is required for every new feature and bug fix; Go MUST pass `go test -race ./...`, Python MUST pass `pytest --cov --cov-fail-under=85`). Write failing tests first in each user story before writing production code.

**Organization**: Tasks are grouped by user story (US1–US4) to enable independent implementation, verification, and incremental delivery.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies on incomplete tasks)
- **[Story]**: User story label (`[US1]`, `[US2]`, `[US3]`, `[US4]`) — used in user story phases only
- Exact file paths are included in every task description

## Path Conventions

- Go collector & search service: `services/collector-go/`
- Python analytics & comparison API: `services/analytics-py/`
- Declarative n8n workflows: `workflows/n8n/`
- Terraform serverless IaC: `infra/terraform/`

---

## Phase 1: Setup (Shared Infrastructure & Configuration)

**Purpose**: Promote runtime HTTP client dependency and add Phase 2 configuration settings across both services.

- [X] T001 Promote `httpx>=0.28` from dev optional dependencies to runtime `dependencies` in `services/analytics-py/pyproject.toml` and refresh `services/analytics-py/uv.lock`
- [X] T002 [P] Add Phase 2 search and storefront rate-limit settings (`NUUVEM_RATE_LIMIT_INTERVAL`, `EPIC_RATE_LIMIT_INTERVAL`, `SEARCH_STOREFRONT_TIMEOUT` defaulting to `4s`) with validation tests in `services/collector-go/internal/config/config.go` and `services/collector-go/internal/config/config_test.go`
- [X] T003 [P] Add Phase 2 comparison and rate-limit settings (`COLLECTOR_SEARCH_URL`, `COLLECTOR_OIDC_ENABLED`, `COLLECTOR_SEARCH_TIMEOUT_SECONDS`, `COMPARE_CACHE_TTL_SECONDS=1200`, `COMPARE_RATE_LIMIT_REQUESTS=10`, `COMPARE_RATE_LIMIT_WINDOW_SECONDS=60`) with unit tests in `services/analytics-py/src/spawnops_analytics/core/config.py` and `services/analytics-py/tests/unit/test_config.py`

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Core database schema evolution, ORM models, shared domain types, and adapter interfaces that MUST be complete before any user story can be implemented.

**⚠️ CRITICAL**: No user story work can begin until this phase is complete.

- [X] T004 Create Alembic migration `services/analytics-py/alembic/versions/0002_phase2_comparison_and_delivery.py` adding `price_search_cache` table (`price_search_cache.normalized_query`, `price_search_cache.currency_scope`, `price_search_cache.offers_by_currency`, `price_search_cache.storefront_statuses`, `price_search_cache.created_at`, `price_search_cache.expires_at` per `data-model.md`), adding `price_alerts.cross_store_context` per `data-model.md`, extending `alert_deliveries` (`alert_deliveries.status`, `alert_deliveries.max_attempts`, `alert_deliveries.next_retry_at` per `data-model.md`), and replacing `ix_alert_deliveries_pending` with `ix_alert_deliveries_dispatchable`
- [X] T005 Update SQLAlchemy 2.0 ORM models in `services/analytics-py/src/spawnops_analytics/db/models.py` to add `PriceSearchCache` (enforcing `price_search_cache.normalized_query`, `price_search_cache.currency_scope`, `price_search_cache.offers_by_currency`, `price_search_cache.storefront_statuses`, `price_search_cache.created_at`, `price_search_cache.expires_at` per `data-model.md`) and extend `PriceAlert` (`price_alerts.cross_store_context` per `data-model.md`) and `AlertDelivery` (`alert_deliveries.status`, `alert_deliveries.max_attempts`, `alert_deliveries.next_retry_at` per `data-model.md`)
- [X] T006 [P] Extend shared Pydantic enums (`DeliveryStatus` adding `dead_letter`, `StorefrontSearchStatusCode`, `SupportedCompareCurrency`) in `services/analytics-py/src/spawnops_analytics/schemas/common.py`
- [X] T007 [P] Update `services/collector-go/internal/domain/event.go` to register `nuuvem` and `epic` storefronts and create `services/collector-go/internal/domain/search.go` defining integer-cent `SearchOffer`, `StorefrontSearchStatus`, and `SearchResult` structs (zero floats) with unit tests in `services/collector-go/internal/domain/search_test.go`
- [X] T008 [P] Extend `services/collector-go/internal/adapter/adapter.go` with the `SearchAdapter` interface (`Storefront()`, `SupportsCurrency(currency string) bool`, `Search(ctx, query, currency, limit) ([]domain.SearchOffer, error)`), slug validation helper, and canonical allowlisted URL builders
- [X] T009 Add PostgreSQL 16 Alembic upgrade/downgrade and constraint verification tests for migration `0002` in `services/analytics-py/tests/integration/test_migrations.py`

**Checkpoint**: Foundation ready — user story implementation can now begin in priority order or in parallel.

---

## Phase 3: User Story 1 - On-Demand Multi-Store Price Comparison with Currency Isolation (Priority: P1) 🎯 MVP

**Goal**: Deliver live, parallel, currency-isolated multi-store price comparison across Steam, GOG, Nuuvem (`BRL`), and Epic Games Store with 4-second per-storefront timeouts, partial-failure degradation, 20-minute PostgreSQL caching, dynamic watchlist/historical-low enrichment, and per-caller rate limiting (10 req/min).

**Independent Test**: Execute a game title search across all four storefronts (including one simulated storefront timeout >4s), verifying currency-isolated integer-cent offers ranked lowest-first (max 5 per storefront per currency), degraded storefront metadata, dynamic `is_tracked`/`beats_historical_low` flags, 100% cache hit on normalized repeat query within 20 minutes, Nuuvem graceful skip on `currency=USD`, and HTTP `429` with `Retry-After` on the 11th request within 60 seconds.

### Tests for User Story 1 (TDD — Write First & Ensure Failure) ⚠️

- [X] T010 [P] [US1] Write unit tests for Steam and GOG on-demand `Search()` (integer cents, currency isolation, max 5 cap, malformed price/redirect rejection) in `services/collector-go/internal/adapter/steam_test.go` and `services/collector-go/internal/adapter/gog_test.go`
- [X] T011 [P] [US1] Write unit tests for Nuuvem (`BRL`-only, `SupportsCurrency("USD") == false`) and Epic Games Store (`BRL`/`USD` GraphQL `totalPrice`) on-demand `Search()` in `services/collector-go/internal/adapter/nuuvem_test.go` and `services/collector-go/internal/adapter/epic_test.go`
- [X] T012 [P] [US1] Write unit/race tests for parallel fan-out search, 4-second per-storefront timeout, partial-failure reporting, deterministic ranking, and `GET /internal/v1/search` HTTP validation in `services/collector-go/internal/search/service_test.go` and `services/collector-go/internal/httpserver/handler_test.go`
- [X] T013 [P] [US1] Write unit tests for per-caller sliding-window rate limiter (10 req/min, `Retry-After`, bounded memory eviction) and OIDC collector HTTP client (`X-Cloud-Trace-Context` propagation, error mapping) in `services/analytics-py/tests/unit/test_rate_limiter.py` and `services/analytics-py/tests/unit/test_collector_client.py`
- [X] T014 [P] [US1] Write unit and PostgreSQL 16 integration tests for `GET /api/v1/prices/compare` (query normalization, 20-min cache hit/miss, no caching on `partial_failure`, dynamic `is_tracked`/`beats_historical_low`, currency isolation, 422 empty/long query, 429 rate limit) in `services/analytics-py/tests/unit/test_compare_service.py` and `services/analytics-py/tests/integration/test_compare_api.py`

### Implementation for User Story 1

- [X] T015 [P] [US1] Implement Steam `Search()` (`store.steampowered.com/api/storesearch/`) in `services/collector-go/internal/adapter/steam.go` and GOG `Search()` (`catalog.gog.com/v1/catalog`) in `services/collector-go/internal/adapter/gog.go`
- [X] T016 [P] [US1] Implement Nuuvem `BRL` adapter `Search()` (mapping non-JSON/HTML or HTTP `403` anti-bot responses cleanly to degraded `error`/`rate_limited` status without failing healthy storefronts) in `services/collector-go/internal/adapter/nuuvem.go` and Epic Games Store GraphQL `Search()` in `services/collector-go/internal/adapter/epic.go`
- [X] T017 [US1] Implement parallel fan-out `SearchService` (4-second per-storefront `context.WithTimeout`, per-domain rate limiting, graceful `skipped` status for unsupported currencies, max 5 offers/storefront/currency, deterministic integer-cent ranking) in `services/collector-go/internal/search/service.go`
- [X] T018 [US1] Expose `GET /internal/v1/search` and add in-process single-flight lock (`409 Conflict` on concurrent collection) on `POST /internal/collect` in `services/collector-go/internal/httpserver/handler.go` and wire `SearchService` in `services/collector-go/cmd/collector/main.go`
- [X] T019 [P] [US1] Create comparison Pydantic v2 response schemas (`ComparisonOfferResponse`, `StorefrontSearchStatusResponse`, `PriceComparisonResponse`, `RateLimitErrorResponse`) in `services/analytics-py/src/spawnops_analytics/schemas/compare.py`
- [X] T020 [P] [US1] Implement bounded per-caller rate limiter (`10 req/min` default, returning `retry_after_seconds`) in `services/analytics-py/src/spawnops_analytics/services/rate_limiter.py`
- [X] T021 [P] [US1] Implement async `CollectorSearchClient` (`httpx.AsyncClient` + dynamic `google.oauth2.id_token.fetch_id_token` when `COLLECTOR_OIDC_ENABLED=true`, propagating `X-Cloud-Trace-Context`) in `services/analytics-py/src/spawnops_analytics/services/collector_client.py`
- [X] T022 [US1] Implement `compare_prices()` in `services/analytics-py/src/spawnops_analytics/services/compare_service.py` (query normalization, 20-min `price_search_cache` read/write using `price_search_cache.normalized_query`, `price_search_cache.currency_scope`, `price_search_cache.offers_by_currency`, `price_search_cache.storefront_statuses`, `price_search_cache.created_at`, `price_search_cache.expires_at` per `data-model.md`, skipping cache writes on `partial_failure`, opportunistic expired-row pruning, and live `is_tracked`/`beats_historical_low` enrichment)
- [X] T023 [US1] Expose rate-limited `GET /api/v1/prices/compare` in `services/analytics-py/src/spawnops_analytics/api/routes/compare.py` and register router/lifespan clients in `services/analytics-py/src/spawnops_analytics/main.py`

**Checkpoint**: User Story 1 (MVP) is complete and independently verifiable via Go and Python test suites and Scenario A of `quickstart.md`.

---

## Phase 4: User Story 2 - Expanded Storefront Coverage & Cross-Store Alert Context (Priority: P2)

**Goal**: Enable scheduled price collection for Nuuvem (`BRL`) and Epic Games Store (`BRL`/`USD`) alongside Steam and GOG, and enrich triggered deal alerts with immutable same-currency 24-hour cross-store best-price context.

**Independent Test**: Register a game with active `BRL` listings on Steam, Nuuvem, and Epic Games Store plus a `USD` listing on GOG, run scheduled collection across all four storefronts, trigger a deal alert on Steam `BRL`, and verify the alert payload includes `cross_store_context` referencing the cheapest competing `BRL` listing (within 24h) while strictly excluding the `USD` listing and any paused/unavailable/stale listings.

### Tests for User Story 2 (TDD — Write First & Ensure Failure) ⚠️

- [X] T024 [P] [US2] Write unit tests for Nuuvem and Epic Games Store scheduled `FetchQuote()` (exact integer cents, currency mismatch rejection, availability mapping, transient 429/5xx handling) and 4-storefront runner execution in `services/collector-go/internal/adapter/nuuvem_test.go`, `services/collector-go/internal/adapter/epic_test.go`, and `services/collector-go/internal/collector/runner_test.go`
- [X] T025 [P] [US2] Write unit and PostgreSQL 16 integration tests for same-currency 24-hour `cross_store_context` computation (cheaper competitor, alerting listing is cheapest, stale >24h excluded, paused/unavailable excluded, cross-currency excluded) in `services/analytics-py/tests/unit/test_deal_engine.py` and `services/analytics-py/tests/integration/test_deal_engine_pg.py`

### Implementation for User Story 2

- [X] T026 [P] [US2] Implement scheduled `FetchQuote()` for Nuuvem (`BRL`, mapping non-JSON/HTML or HTTP `403` anti-bot responses cleanly to transient/degraded errors without aborting other storefronts) in `services/collector-go/internal/adapter/nuuvem.go` and Epic Games Store (`BRL`/`USD`) in `services/collector-go/internal/adapter/epic.go`
- [X] T027 [US2] Register Nuuvem and Epic Games Store adapters with independent per-domain rate limiters in `services/collector-go/internal/collector/runner.go` and `services/collector-go/cmd/collector/main.go`
- [X] T028 [P] [US2] Add `CrossStoreContextResponse` schema and `cross_store_context` field on `PriceAlertResponse` in `services/analytics-py/src/spawnops_analytics/schemas/deals.py`
- [X] T029 [US2] Compute and persist `price_alerts.cross_store_context` (per `data-model.md`) inside the alert creation transaction in `services/analytics-py/src/spawnops_analytics/services/deal_engine.py` and ensure `GET /api/v1/alerts` and `GET /api/v1/alerts/pending` serialize it in `services/analytics-py/src/spawnops_analytics/services/queries.py`

**Checkpoint**: User Stories 1 and 2 both work independently; scheduled collection covers all 4 storefronts and alerts include same-currency cross-store context.

---

## Phase 5: User Story 3 - Interactive Telegram Price Lookup & Watchlist Registration (Priority: P3)

**Goal**: Enable the authorized Telegram owner to run `/price <game>`, `/preco <game>`, and `/watch <storefront> <external_id> <currency> <target_price_cents>` directly in chat, backed by an idempotent operator-authenticated `/api/v1/catalog/watch` endpoint and strict owner-chat authorization.

**Independent Test**: Invoke `POST /api/v1/catalog/watch` (verifying cache-aware URL/title resolution, canonical fallback, idempotent update on repeat call, and Bearer auth) and validate `workflows/n8n/telegram-command-bot.json` against authorized owner chat commands (top 5 ranked offers per currency for `/price`/`/preco`, confirmed registration for `/watch`, usage hints on malformed args) and unauthorized chat IDs (strictly ignored with zero mutations).

### Tests for User Story 3 (TDD — Write First & Ensure Failure) ⚠️

- [X] T030 [P] [US3] Write unit and PostgreSQL 16 integration tests for `POST /api/v1/catalog/watch` (cache-resolved URL & title, canonical allowlisted URL fallback + `<storefront>:<external_id>` title fallback, idempotent reactivation/target update returning 200 vs 201 create, GCS manifest export trigger, 401/422 errors) in `services/analytics-py/tests/integration/test_catalog_watch.py`
- [X] T031 [P] [US3] Write JSON structure and logic validation tests for `workflows/n8n/telegram-command-bot.json` (zero hardcoded secrets, strict owner chat ID gate, `/price` & `/preco` & `/watch` routing, integer-cent formatting) in `services/analytics-py/tests/unit/test_n8n_workflows.py`

### Implementation for User Story 3

- [X] T032 [P] [US3] Add `WatchListingRequest` and `WatchListingResponse` schemas in `services/analytics-py/src/spawnops_analytics/schemas/catalog.py`
- [X] T033 [US3] Implement idempotent `watch_listing()` (inspecting non-expired `price_search_cache` for `(storefront, external_id, currency)` URL/title before falling back to canonical allowlisted HTTPS URL templates and `<storefront>:<external_id>`, upserting `tracked_games`/`storefront_listings`, and triggering GCS manifest export) in `services/analytics-py/src/spawnops_analytics/services/catalog_service.py`
- [X] T034 [US3] Expose `POST /api/v1/catalog/watch` (protected by `OperatorBearerAuth`, returning `201` on create and `200` on idempotent update) in `services/analytics-py/src/spawnops_analytics/api/routes/catalog.py`
- [X] T035 [US3] Create owner-gated companion n8n workflow `workflows/n8n/telegram-command-bot.json` handling `/price`, `/preco` (top 5 ranked offers per currency, zero floats, badges & direct links), `/watch` (argument validation + `POST /api/v1/catalog/watch` with Header Auth), and concise usage hints on invalid syntax

**Checkpoint**: User Stories 1, 2, and 3 are independently functional and testable.

---

## Phase 6: User Story 4 - Delivery Retry Backoff, Storefront URL Allowlist & Operational Governance (Priority: P4)

**Goal**: Eliminate alert delivery head-of-line blocking with exponential backoff (`5m -> 30m -> 2h -> 6h`) and `dead_letter` transition, harden Telegram outbound verification (`2xx` + `ok === true`), enforce strict per-storefront HTTPS `store_url` allowlists, update Cloud Run IAM/ingress/scaling Terraform, and verify 3-version Artifact Registry retention.

**Independent Test**: Verify (a) 4 consecutive failed delivery acks schedule `5m -> 30m -> 2h -> 6h` backoff and skip polling until `next_retry_at` so newer alerts dispatch immediately, with the 5th failure transitioning to `dead_letter`; (b) non-2xx or `ok !== true` Telegram responses are recorded as `failed` with sanitized error codes; (c) non-HTTPS or non-allowlisted `store_url` payloads return HTTP `422`; and (d) `terraform validate` passes with IAM `roles/run.invoker` for `analytics-py` SA and 3-version Artifact Registry cleanup policies.

### Tests for User Story 4 (TDD — Write First & Ensure Failure) ⚠️

- [X] T036 [P] [US4] Write unit and API tests for strict HTTPS per-storefront `store_url` allowlist validation (rejecting HTTP downgrade, spoofed suffix domains, userinfo, cross-storefront hosts) in `services/analytics-py/tests/unit/test_schemas.py` and `services/analytics-py/tests/integration/test_catalog_api.py`
- [X] T037 [P] [US4] Write unit and PostgreSQL 16 integration tests for exponential retry backoff (`5m -> 30m -> 2h -> 6h`), terminal `dead_letter` transition on `attempt_count >= max_attempts`, idempotent no-op acks on `dead_letter`, and non-blocking `GET /api/v1/alerts/pending` under 20 failing older deliveries in `services/analytics-py/tests/unit/test_delivery_service.py` and `services/analytics-py/tests/integration/test_deals_api.py`
- [X] T038 [P] [US4] Add workflow validation assertions for hardened `workflows/n8n/deal-alert-dispatcher.json` (Telegram `2xx` + `ok === true` verification, sanitized HTTP/error_code extraction, `cross_store_context` formatting, zero hardcoded secrets) in `services/analytics-py/tests/unit/test_n8n_workflows.py`

### Implementation for User Story 4

- [X] T039 [P] [US4] Enforce strict HTTPS per-storefront `store_url` allowlist (`storefront_listings.store_url` per `data-model.md`) across `CreateListingRequest`, `WatchListingRequest` (when `store_url` is provided), and any future URL update schema in `services/analytics-py/src/spawnops_analytics/schemas/catalog.py`
- [X] T040 [P] [US4] Update `AlertDeliveryResponse` schema (`max_attempts`, `next_retry_at`, `dead_letter` status) in `services/analytics-py/src/spawnops_analytics/schemas/deals.py`
- [X] T041 [US4] Implement exponential retry backoff (`5m -> 30m -> 2h -> 6h`) and terminal `dead_letter` state transition (`alert_deliveries.status`, `alert_deliveries.max_attempts`, `alert_deliveries.next_retry_at` per `data-model.md`) in `services/analytics-py/src/spawnops_analytics/services/delivery_service.py`
- [X] T042 [US4] Update `get_pending_alerts()` in `services/analytics-py/src/spawnops_analytics/services/queries.py` to filter out deliveries where `next_retry_at > NOW()`, `status = 'dead_letter'`, or `attempt_count >= max_attempts`
- [X] T043 [US4] Harden `workflows/n8n/deal-alert-dispatcher.json` to verify Telegram HTTP `2xx` AND `body.ok === true` before acking `delivered`, preserve sanitized Telegram HTTP/error codes on failure, and render optional `cross_store_context` in Discord and Telegram alert messages
- [X] T044 [US4] Update `infra/terraform/modules/cloud-run/main.tf`, `infra/terraform/modules/cloud-run/variables.tf`, and `infra/terraform/environments/prod/main.tf` to set `collector-go` `ingress = "INGRESS_TRAFFIC_ALL"` with strict IAM (`roles/run.invoker` for `scheduler_invoker_sa` and `analytics_sa` only, never `allUsers`), update `collector-go` scaling to `min=0, max=2, concurrency=8`, wire Phase 2 env vars (`COLLECTOR_SEARCH_URL`, `NUUVEM_RATE_LIMIT_INTERVAL`, `EPIC_RATE_LIMIT_INTERVAL`, `SEARCH_STOREFRONT_TIMEOUT`, `COMPARE_RATE_LIMIT_*`), and verify Artifact Registry `keep-latest-3` cleanup policies (`cleanup_policy_dry_run = false`)

**Checkpoint**: All four user stories (US1–US4) are complete, hardened, and independently testable.

---

## Phase 7: Polish & Cross-Cutting Concerns

**Purpose**: Documentation parity, contract verification, and mandatory repo-wide static, security, and E2E quality gates.

- [X] T045 [P] Update bilingual root documentation (`README.md` in EN and `README.pt-BR.md` in PT-BR) with full content parity covering Phase 2 multi-store comparison, Nuuvem & Epic Games Store support, interactive Telegram commands, and delivery hardening
- [X] T046 [P] Verify OpenAPI contract parity between FastAPI generated schema (`/openapi.json`) and `specs/002-multistore-price-comparison/contracts/analytics-api.openapi.yaml` (including `/healthz`, `/api/v1/prices/compare`, `/api/v1/catalog/watch`, `cross_store_context`, and `dead_letter`)
- [X] T047 Run all mandatory quality and security gates across Go (`go vet ./...`, `golangci-lint run`, `go test -race ./...`, `govulncheck ./...`), Python (`ruff check .`, `ruff format --check .`, `mypy --strict src tests`, `pytest --cov --cov-fail-under=85`, `pip-audit`), Terraform (`terraform fmt -check -recursive`, `terraform validate`), and secret scanning (`gitleaks`), plus execute end-to-end validation per `specs/002-multistore-price-comparison/quickstart.md`

---

## Phase 8: Post-Release Refinements (Compare Ranking, Historical Low Parity & Nuuvem Removal)

**Purpose**: Address three post-release architectural findings per updated `data-model.md` (§4.B–§4.D), `research.md` (`R-002`), and OpenAPI contracts: (1) relevance-then-price compare ranking + GOG/Epic non-game filtering, (2) unified `is_historical_low` semantics across `/deals`, `/history`, and `price_alerts`, and (3) removal of Nuuvem from the active storefront scope.

### Tests First (Mandatory TDD — MUST fail before implementation)

- [X] T048 [P] Write failing Go unit tests for relevance-then-price compare ranking (`services/collector-go/internal/search/service_test.go`) covering exact match (`Cyberpunk 2077`) vs prefix/all-token match vs unrelated free add-on (`REDmod` R$ 0.00), 100%-off paid giveaway (`base > 0, final == 0`) staying ahead of paid offers in the same tier, and explicit search for a free title; plus adapter tests in `gog_test.go` (`productType=in:game,pack`) and `epic_test.go` (`BASE_GAME`/`EDITION`/`BUNDLE` filter excluding `ADD_ON`/`DLC`/`DIGITAL_EXTRA`)
- [X] T049 [P] Write failing Python unit & integration tests for relevance-then-price `rank_offers(offers, query)` in `services/analytics-py/tests/unit/test_compare_service.py` (parity with Go ranking) and unified `is_historical_low` parity in `tests/unit/test_deal_engine.py`, `tests/integration/test_deal_engine_pg.py`, and `tests/integration/test_deals_api.py` covering: (a) 1st snapshot already discounted (`False` in both alert and `/deals`), (b) genuine drop below prior min (`True` in both and stays `True` in `/deals` on subsequent 6h polls), (c) exact tie of prior historical low after a higher price (`True` in both alert and `/deals`, while `all_time_low` stays absent from `triggered_rules`)

### Implementation

- [X] T050 Implement relevance-then-price ranking (`data-model.md` §4.C) in `services/collector-go/internal/search/service.go`, add `productType=in:game,pack` to `GOG.Search()` in `services/collector-go/internal/adapter/gog.go`, and filter `Epic.Search()` to `BASE_GAME`/`EDITION`/`BUNDLE` in `services/collector-go/internal/adapter/epic.go`
- [X] T051 Implement identical relevance-then-price `rank_offers(offers, query)` (`data-model.md` §4.C) in `services/analytics-py/src/spawnops_analytics/services/compare_service.py` (pass normalized query on both cache hit and cache miss)
- [X] T052 Unify `is_historical_low` semantics (`data-model.md` §4.D) across `services/analytics-py/src/spawnops_analytics/services/deal_engine.py` (`prior_min_price_cents` + `prior_max_price_cents` check while keeping `all_time_low` rule strictly `<`) and `services/analytics-py/src/spawnops_analytics/services/queries.py` (`MIN` + `MAX` per `(listing_id, currency)` requiring `final == lowest and final < highest`)
- [X] T053 Remove Nuuvem from `services/collector-go/`: delete `internal/adapter/nuuvem.go` and `internal/adapter/nuuvem_test.go`; remove `StorefrontNuuvem`, `nuuvem` host/canonical URL, `NUUVEM_ENABLED`, and `NUUVEM_RATE_LIMIT_INTERVAL` from `internal/domain/`, `internal/adapter/`, `internal/config/`, `cmd/collector/main.go`, and associated tests
- [X] T054 Remove Nuuvem from `services/analytics-py/`, `workflows/n8n/`, `infra/terraform/`, and `.github/workflows/`: remove `nuuvem` from `StorefrontSlug`, `store_url` allowlist/fallback templates, `telegram-command-bot.json` `/watch` validation, Terraform/deploy env vars (`NUUVEM_ENABLED`, `NUUVEM_RATE_LIMIT_INTERVAL`), and update unit/integration tests (confirm `test_openapi_contract.py` passes with zero drift against `analytics-api.openapi.yaml`)
- [X] T055 [P] Update bilingual public documentation (`README.md`, `README.pt-BR.md`, `docs/*.md`, `docs/*.pt-BR.md`) to reflect the 3 active storefronts (`Steam`, `GOG`, `Epic Games Store`), the relevance-then-price compare ranking, and record in `docs/decisions.md` / `docs/decisions.pt-BR.md` why Nuuvem was removed from scope after anti-bot/FinOps evaluation
- [X] T056 Run all mandatory quality and security gates across Go (`go vet ./...`, `golangci-lint run`, `go test -race ./...`, `govulncheck ./...`), Python (`ruff check .`, `ruff format --check .`, `mypy --strict src tests`, `pytest --cov --cov-fail-under=85`, `pip-audit`), Terraform (`terraform fmt -check -recursive`, `terraform validate`), and `gitleaks` (note: before deploying, verify `SELECT COUNT(*) FROM storefront_listings WHERE storefront = 'nuuvem'` returns `0` in Neon)

---

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1: `T001`–`T003`)**: No dependencies — start immediately.
- **Foundational (Phase 2: `T004`–`T009`)**: Depends on Phase 1 — **BLOCKS** all user stories.
- **User Stories (Phases 3–6)**: All depend on Phase 2 completion.
  - **US1 (`T010`–`T023`, P1 🎯 MVP)**: Independent after Phase 2.
  - **US2 (`T024`–`T029`, P2)**: Independent after Phase 2 (shares `nuuvem.go`/`epic.go` files with US1, so sequence `T026` after `T016` when working in the same branch).
  - **US3 (`T030`–`T035`, P3)**: Depends on `price_search_cache` from Phase 2; benefits from US1's `/api/v1/prices/compare` for live `/price` bot testing.
  - **US4 (`T036`–`T044`, P4)**: Independent after Phase 2 (`T043` renders `cross_store_context` from US2, so run `T043` after `T029`).
- **Polish (Phase 7: `T045`–`T047`)**: Depends on all desired user stories being complete.

### Within Each User Story

1. Write failing TDD tests FIRST (`T010`–`T014`, `T024`–`T025`, `T030`–`T031`, `T036`–`T038`).
2. Implement schemas/adapters/models before services.
3. Implement services before HTTP routes and n8n/Terraform wiring.
4. Verify all unit/integration tests pass before advancing to the next story.

### Parallel Opportunities

- **Phase 1**: `T002` (Go config) and `T003` (Python config) run in parallel alongside `T001`.
- **Phase 2**: `T006` (Python enums), `T007` (Go domain), and `T008` (Go `SearchAdapter` interface) run in parallel with `T004`–`T005`.
- **US1**: All TDD test tasks (`T010`–`T014`) run in parallel; Go adapters (`T015`, `T016`) run in parallel with Python schemas/rate limiter/OIDC client (`T019`, `T020`, `T021`).
- **US2**: Go `FetchQuote()` tests (`T024`) and Python `cross_store_context` tests (`T025`) run in parallel; Go `FetchQuote()` (`T026`) and Python schema (`T028`) run in parallel.
- **US3**: API tests (`T030`) and n8n workflow tests (`T031`) run in parallel.
- **US4**: Allowlist tests (`T036`), backoff tests (`T037`), and dispatcher workflow tests (`T038`) run in parallel; `T039` and `T040` run in parallel.

---

## Parallel Example: User Story 1 (MVP)

```bash
# 1. Launch all TDD test tasks for US1 in parallel:
Task: "T010 [P] [US1] Steam & GOG Search() unit tests"
Task: "T011 [P] [US1] Nuuvem & Epic Search() unit tests"
Task: "T012 [P] [US1] SearchService & /internal/v1/search tests"
Task: "T013 [P] [US1] Rate limiter & CollectorSearchClient tests"
Task: "T014 [P] [US1] Compare service & /api/v1/prices/compare PG tests"

# 2. Launch independent Go and Python implementation modules in parallel:
Task: "T015 [P] [US1] Steam & GOG Search() adapters"
Task: "T016 [P] [US1] Nuuvem & Epic Search() adapters"
Task: "T019 [P] [US1] Comparison Pydantic schemas"
Task: "T020 [P] [US1] Per-caller sliding-window rate limiter"
Task: "T021 [P] [US1] Async OIDC CollectorSearchClient"
```

---

## Implementation Strategy

### MVP First (User Story 1 Only)

1. Complete **Phase 1: Setup** (`T001`–`T003`).
2. Complete **Phase 2: Foundational** (`T004`–`T009`).
3. Complete **Phase 3: User Story 1** (`T010`–`T023`).
4. **STOP and VALIDATE**: Run Go and Python test suites + `quickstart.md` Scenario A to confirm live multi-store comparison, 20-min caching, currency isolation, partial-failure handling, and rate limiting.

### Incremental Delivery

1. Setup + Foundational → Database schema `0002` and Go/Python contracts ready.
2. **US1** → Multi-store on-demand price comparator (MVP).
3. **US2** → 4-storefront scheduled collection + same-currency cross-store alert context.
4. **US3** → Interactive owner-gated Telegram `/price`, `/preco`, `/watch` commands.
5. **US4** → Production delivery hardening (backoff, `dead_letter`, Telegram `ok === true`, URL allowlist, Terraform IAM/scaling & retention).
6. **Phase 7** → Bilingual docs parity + full DevSecOps quality gate sign-off.
