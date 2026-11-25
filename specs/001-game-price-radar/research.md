# Technical Research & Architectural Decisions: SpawnOps (Phase 1)

**Feature**: `001-game-price-radar`  
**Date**: 2026-11-23  
**Constitution Reference**: `.specify/memory/constitution.md` (v1.1.1)

This document resolves all architectural, integration, data-modeling, and FinOps decisions required before Phase 1 design and implementation.

---

## R-001: Decoupling Active Catalog Sync Between `analytics-py` and `collector-go`

- **Decision**: `analytics-py` exports an immutable JSON snapshot of active storefront listings (`active-listings.json`) to a private Google Cloud Storage (GCS) bucket whenever catalog state changes (`POST /api/v1/games`, `POST /api/v1/games/{game_id}/listings`, `PATCH /api/v1/listings/{listing_id}`). At the start of each scheduled collection cycle, `collector-go` reads `active-listings.json` directly from GCS (or from a local file path via `CATALOG_MANIFEST_PATH` in local development/tests).
- **Rationale**:
  - **Constitution Principle I Compliance**: Principle I strictly prohibits direct synchronous HTTP coupling between `collector-go` and `analytics-py` and assigns all relational persistence exclusively to `analytics-py`. Reading a GCS manifest written by `analytics-py` eliminates synchronous service-to-service HTTP calls without introducing shared-database coupling.
  - **Operational Resilience**: If `analytics-py` is temporarily scaling up, deploying, or unavailable when Cloud Scheduler triggers `collector-go`, price collection still executes uninterrupted and buffers `PriceCollectedEvent` payloads in Cloud Pub/Sub (`raw-game-prices`).
  - **FinOps**: Storing a single `<200 KB` JSON object in GCS Standard Storage (`us-central1`) with ~120 reads/month (4 runs/day × 30 days) falls completely within the GCP Always Free tier (`$0.00/month`).
- **Alternatives Considered**:
  1. *Synchronous HTTP GET from `collector-go` to `analytics-py`*: Rejected because it directly violates Constitution Principle I (prohibiting synchronous HTTP coupling between `collector-go` and `analytics-py`) and introduces a cold-start/availability dependency during collection triggers.
  2. *Direct read-only SQL query from `collector-go` to Neon PostgreSQL*: Rejected because it violates Principle I's ownership boundary (relational persistence and schema knowledge belong exclusively to `services/analytics-py/`) and couples Go code to Alembic schema migrations.

---

## R-002: Phase 1 Storefront Adapters (Steam & GOG) and Exact Minor-Unit Normalization

- **Decision**: Implement a pluggable `StoreAdapter` interface in `services/collector-go/internal/adapter/` with two Phase 1 implementations:
  1. **Steam Adapter**: Queries the public Steam Store `appdetails` endpoint (`https://store.steampowered.com/api/appdetails?appids={external_id}&cc={country}&filters=price_overview,basic`) where `BRL` maps to `cc=br` and `USD` maps to `cc=us`. Steam's `price_overview` natively returns `initial` and `final` in integer cents (`int64`), `discount_percent` as integer `0..100`, and `currency` as ISO 4217 (`BRL`, `USD`). If `is_free == true` and `price_overview` is absent, normalize to `base_price_cents = 0, final_price_cents = 0, discount_percent = 0, availability = "available"`. If `success == false`, normalize to `availability = "delisted"` (omitting bogus zero prices and flagging non-available status).
  2. **GOG Adapter**: Queries GOG's public per-product pricing endpoint (`https://api.gog.com/products/{external_id}/prices?countryCode={BR|US}&currency={BRL|USD}`). *(Note: `catalog.gog.com/v1/catalog` does not support filtering by product ID and `/products/{id}?expand=prices` returns HTTP `400` in live verification.)* The endpoint returns `_embedded.prices[]` where `basePrice` and `finalPrice` are formatted as `"<integer minor units> <ISO 4217>"` (e.g., `"2499 BRL"`). These strings MUST be parsed with exact regex + `strconv.ParseInt` validation confirming the currency suffix matches the requested ISO 4217 code and the value fits within PostgreSQL `INTEGER` (`<= math.MaxInt32`) — **never** `float64` — strictly upholding Constitution Principle II. HTTP `404` and HTTP `400` with `reason == "PRICES_NOT_FOUND"` map to `availability = "delisted"`; empty `_embedded.prices` maps to `availability = "unavailable"`; HTTP `400` with `reason == "UNSUPPORTED_CURRENCY_FOR_COUNTRY"` fails permanently. The shared `ParseDecimalPriceToCents` exact decimal-string parser (splitting on `.`, padding/validating 2 fractional digits, converting via `strconv.ParseInt`) remains in `adapter.go` for Phase 2 storefronts (e.g., Nuuvem, Epic) that expose decimal price strings.
- **Rationale**: Both Steam and GOG expose structured public JSON endpoints supporting `BRL` and `USD` regional pricing without aggressive CAPTCHA/anti-bot gates, minimizing Phase 1 scraping fragility while validating the multi-storefront adapter pattern.
- **Alternatives Considered**:
  1. *HTML DOM scraping for Nuuvem / Epic Games Store in Phase 1*: Deferred to Phase 2 per `/speckit-clarify` Q1; Cloudflare/WAF challenges and dynamic JS storefronts increase initial maintenance overhead.
  2. *Parsing decimal price strings via `strconv.ParseFloat` and multiplying by 100*: Rejected because binary floating-point representation violates Constitution Principle II and causes rounding artifacts (e.g., `19.99 * 100 = 1998.9999999999998`).

---

## R-003: Concurrency, Per-Domain Rate Limiting & Retry Strategy (`collector-go`)

- **Decision**:
  - **Bounded Per-Storefront Worker Pools**: Partition listings by storefront and run one bounded `golang.org/x/sync/errgroup` pool per storefront (`perStorefront = max(1, cfg.MaxConcurrency / len(activeStorefronts))`, default `MAX_CONCURRENCY=10`) so a slow or throttled storefront cannot head-of-line block healthy storefronts (`SC-002`), while keeping memory and outbound socket usage within Cloud Run's `256Mi` ceiling. Shuffle listing order per cycle so cycle-budget exhaustion never starves the same tail listings.
  - **Per-Domain Token-Bucket Rate Limiter**: Maintain a `map[domain.Storefront]*rate.Limiter` (from `golang.org/x/time/rate`) keyed by storefront using float-free `rate.Every(interval)` intervals configurable via environment variables:
    - **Steam**: default `STEAM_RATE_LIMIT_INTERVAL=2s` (`0.5 req/s`, `150 req / 5 min`, burst `2`) to stay safely below Steam's undocumented ~200 req / 5 min `appdetails` ceiling (~25% headroom).
    - **GOG**: default `GOG_RATE_LIMIT_INTERVAL=500ms` (`2 req/s`, burst `4`).
  - **Cycle Timeout & Cloud Run / Scheduler Alignment**: Bound each cycle with `COLLECTION_TIMEOUT` (default `10m`, ceiling `29m30s` when triggered by Cloud Scheduler whose maximum `attempt_deadline` is `1800s`). Cloud Run `collector-go` `timeout` and Cloud Scheduler `attempt_deadline` MUST both be `>= COLLECTION_TIMEOUT + 30s` (default `630s`), Cloud Scheduler MUST set `retry_count = 0`, and Cloud Run `collector-go` MUST set `max-instances = 1` to prevent overlapping collection cycles.
  - **Exponential Backoff with Full Jitter**: Retry only transient transport errors, HTTP `429 Too Many Requests` (honoring `Retry-After` header if present), and HTTP `5xx` responses up to `3` attempts using full jitter: `sleep = rand.Int64N(min(capDelay, baseDelay * 2^attempt))` with `baseDelay = 500ms` and `capDelay = 10s`.
  - **Fault Isolation**: Individual listing failures log structured errors (`slog.Error` with `trace_id`, `listing_id`, `storefront`) and increment cycle failure counters without cancelling the `errgroup` context for healthy listings (`FR-008`, `SC-002`).
- **Rationale**: Bounded concurrency paired with per-domain rate limiting prevents storefront IP bans while guaranteeing that isolated outages never abort a collection run.
- **Alternatives Considered**:
  1. *Unbounded goroutines per listing*: Rejected due to memory spikes, connection exhaustion, and immediate HTTP `429` throttling from storefronts.
  2. *Sequential single-threaded collection*: Rejected because 1,000 listings at 1–2s each would exceed Cloud Run request timeouts.

---

## R-004: OIDC-Protected Pub/Sub Push, Idempotency & Deal Engine Concurrency (`analytics-py`)

- **Decision**:
  - **OIDC Verification**: `POST /internal/pubsub/price-collected` extracts the `Authorization: Bearer <jwt>` header and validates it via `google.oauth2.id_token.verify_oauth2_token` checking signature, issuer (`https://accounts.google.com`), audience (the `analytics-py` Cloud Run service URL), and `email` matching the dedicated Pub/Sub push invoker Service Account (`Constitution Principle IV`).
  - **Idempotent Snapshot Ingestion**: Decode the Pub/Sub base64 `message.data` into a strict Pydantic v2 `PriceCollectedEvent` model. Within a single PostgreSQL transaction:
    1. Lock the parent `storefront_listings` row via `SELECT ... FOR UPDATE` to serialize concurrent snapshots for the same `(game, storefront, currency)` listing and prevent race conditions in historical-low and alert-suppression checks.
    2. Attempt `INSERT INTO price_snapshots (...) VALUES (...) ON CONFLICT (event_id) DO NOTHING RETURNING id`. If no row is returned, the `event_id` is a Pub/Sub redelivery — commit and return `200 OK` (acknowledging the Pub/Sub message) with zero side effects (`FR-009`, `SC-004`).
    3. If inserted and `availability == "available"`, compute `prior_min_price_cents` from `price_snapshots` (excluding the newly inserted snapshot, strictly filtered by `listing_id` and `currency`, and `availability = 'available'`).
    4. Evaluate the three deal rules (`FR-012`), apply strict state-change suppression against `storefront_listings.last_alerted_price_cents` (`FR-014`), update `last_alerted_price_cents` (setting to `final_price_cents` if alerting, or resetting to `NULL` if no deal condition holds because the promotion ended), and insert the consolidated `price_alerts` row plus `alert_deliveries` rows (`discord`, `telegram`) atomically in the same transaction.
  - **DLQ Behavior**: Return HTTP `200`/`204` on success or idempotent duplicate; return HTTP `400` on permanent schema validation errors (or acknowledge after dead-lettering via `422` when `max_delivery_attempts=5` routes poison messages to `raw-game-prices-dlq`); return HTTP `500`/`503` on transient database errors so Pub/Sub retries with exponential backoff (`10s` to `600s`) before routing to `raw-game-prices-dlq`.
- **Rationale**: Row-level locking on `storefront_listings` + `UNIQUE (event_id)` guarantees strict serializability per listing and 100% idempotency under Pub/Sub at-least-once delivery semantics.
- **Alternatives Considered**:
  1. *Application-level Redis lock / cache*: Rejected to avoid introducing an always-on Redis instance (violating Principle III FinOps `< US$ 10/month`).
  2. *In-memory deduplication set*: Rejected because Cloud Run instances scale to zero and run multiple replicas, making in-memory state non-durable.

---

## R-005: Serverless PostgreSQL (Neon) Connection Pooling from Cloud Run

- **Decision**: Use **Neon Serverless PostgreSQL 16** with `sqlalchemy.ext.asyncio` + `asyncpg`.
  - Runtime (`analytics-py` on Cloud Run): Connect via Neon's PgBouncer **pooled** connection string (`-pooler` hostname) with `ssl=require`, SQLAlchemy `NullPool` (or `pool_size=3, max_overflow=2, pool_pre_ping=True, pool_recycle=300`), and `statement_cache_size=0` (required for PgBouncer transaction pooling compatibility).
  - Migrations (`alembic`): Run migrations via Neon's **direct** (non-pooled) connection string stored in a dedicated third GCP Secret Manager secret shell (`NEON_DIRECT_DATABASE_URL`), keeping total active secrets at 3/6 within the `$0.00` GCP Secret Manager Free Tier. Under least-privilege IAM, `roles/secretmanager.secretAccessor` on `NEON_DIRECT_DATABASE_URL` is granted exclusively to the GitHub Actions deploy Service Account (used by `deploy.yml` to run Alembic migrations via WIF), while the `analytics-py` runtime Service Account remains restricted strictly to `NEON_DATABASE_URL` and `OPERATOR_API_TOKEN`.
- **Rationale**: Cloud Run scales to zero and can spawn burst containers; Neon's built-in transaction pooler prevents connection exhaustion while keeping database hosting at `$0.00/month` on Neon's Free Tier (up to 0.5 GB storage and 190 compute-hours/month, far above Phase 1's 4-runs/day footprint).
- **Alternatives Considered**:
  1. *GCP Cloud SQL (PostgreSQL)*: Rejected because even the smallest `db-f1-micro` instance runs ~US$ 9–15/month always-on, violating Constitution Principle III (`< US$ 10.00/month`).

---

## R-006: FinOps Monthly Cost Projection (GCP + Neon < US$ 10.00/month)

- **Decision**: Configure every GCP resource to scale-to-zero and fit within Always Free tiers wherever possible:
  - **Cloud Run (`collector-go`)**: `min-instances=0`, `max-instances=1` (prevents overlapping scheduled cycles), `timeout >= COLLECTION_TIMEOUT + 30s` (default `630s`), `256Mi` RAM, `1 vCPU` (CPU allocated only during request). At 4 runs/day × ~30s = ~3,600 vCPU-seconds/month → **$0.00** (Free tier: 180,000 vCPU-s/month).
  - **Cloud Run (`analytics-py`)**: `min-instances=0`, `max-instances=5`, `512Mi` RAM, `1 vCPU`. At ~4,000 Pub/Sub push events + ~1,000 API/n8n calls/month → **$0.00** (Free tier: 2M requests + 180k vCPU-s/month).
  - **Cloud Scheduler**: 1 job (`0 */6 * * *`) → **$0.00** (Free tier: 3 jobs/month).
  - **Cloud Pub/Sub**: ~120,000 messages/month (< 100 MB/month) → **$0.00** (Free tier: 10 GB/month).
  - **Cloud Storage (Catalog Manifest)**: 1 object (`<200 KB`), ~150 ops/month → **$0.00** (Always Free tier in `us-central1`).
  - **Secret Manager**: 3 active secret versions (`NEON_DATABASE_URL`, `NEON_DIRECT_DATABASE_URL`, `OPERATOR_API_TOKEN`), <1,000 accesses/month → **$0.00** (Free tier: 6 active secret versions + 10,000 access ops/month).
  - **Artifact Registry**: 2 slim container images (< 400 MB total, with cleanup policy keeping latest 3 tags) → **$0.00** (Free tier: 0.5 GB/month).
  - **Neon Serverless PostgreSQL**: Free Tier (0.5 GB storage, 190 CU-hours/month; 100,000 snapshots ≈ ~35 MB) → **$0.00**.
  - **Buffer / Egress / Logging Overage Allowance**: Cloud Logging free tier is 50 GiB/month; estimated total monthly spend is **$0.00 – $1.50/month**, providing >85% safety margin under the constitutional **$10.00/month** hard ceiling.
- **Rationale**: Every component scales to zero with zero always-on compute or database costs, guaranteeing strict compliance with Constitution Principle III.
