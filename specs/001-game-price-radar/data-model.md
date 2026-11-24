# Relational Data Model: SpawnOps (Phase 1)

**Feature**: `001-game-price-radar`  
**Database Engine**: Serverless PostgreSQL 16 (Neon)  
**ORM & Migrations**: Async SQLAlchemy 2.0 (`asyncpg`) + Alembic (owned exclusively by `services/analytics-py/`)

---

## Entity-Relationship Diagram

```mermaid
erDiagram
    tracked_games ||--o{ storefront_listings : "has"
    storefront_listings ||--o{ price_snapshots : "records"
    storefront_listings ||--o{ price_alerts : "triggers"
    price_snapshots ||--o| price_alerts : "originates"
    price_alerts ||--o{ alert_deliveries : "dispatches"

    tracked_games {
        uuid id PK
        varchar title
        boolean is_active
        timestamptz created_at
        timestamptz updated_at
    }

    storefront_listings {
        uuid id PK
        uuid game_id FK
        varchar storefront
        varchar external_id
        text store_url
        char currency
        varchar status
        integer target_price_cents
        integer last_alerted_price_cents
        varchar last_availability
        timestamptz created_at
        timestamptz updated_at
    }

    price_snapshots {
        uuid id PK
        uuid event_id UK
        uuid listing_id FK
        integer base_price_cents
        integer final_price_cents
        smallint discount_percent
        char currency
        varchar availability
        text store_url
        timestamptz collected_at
    }

    price_alerts {
        uuid id PK
        uuid snapshot_id UK
        uuid listing_id FK
        jsonb triggered_rules
        boolean is_historical_low
        varchar game_title
        varchar storefront
        char currency
        integer base_price_cents
        integer final_price_cents
        smallint discount_percent
        text store_url
        timestamptz created_at
    }

    alert_deliveries {
        uuid id PK
        uuid alert_id FK
        varchar channel
        varchar status
        smallint attempt_count
        text last_error
        timestamptz delivered_at
        timestamptz updated_at
    }
```

---

## Table Specifications & Integrity Constraints

All monetary columns strictly use PostgreSQL `INTEGER` (minor currency units / cents). Floating-point types (`REAL`, `DOUBLE PRECISION`, `FLOAT`) are strictly prohibited per Constitution Principle II. All timestamps use `TIMESTAMPTZ` in UTC.

### 1. `tracked_games`

Represents a canonical video game in the watchlist catalog.

| Column | Type | Constraints | Description |
|--------|------|-------------|-------------|
| `id` | `UUID` | `PRIMARY KEY` | Internal game identifier (UUID v4). |
| `title` | `VARCHAR(255)` | `NOT NULL` | Canonical game title. |
| `is_active` | `BOOLEAN` | `NOT NULL DEFAULT TRUE` | Soft-active flag for catalog management. |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Creation timestamp (UTC). |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Last update timestamp (UTC). |

**Indexes**:
- `ix_tracked_games_title` on `(title)` for search/sorting.

---

### 2. `storefront_listings`

Links a `tracked_games` record to a specific digital storefront, external product ID, and ISO 4217 currency.

| Column | Type | Constraints | Description |
|--------|------|-------------|-------------|
| `id` | `UUID` | `PRIMARY KEY` | Internal listing identifier (UUID v4). |
| `game_id` | `UUID` | `NOT NULL REFERENCES tracked_games(id) ON DELETE CASCADE` | Parent tracked game. |
| `storefront` | `VARCHAR(32)` | `NOT NULL` | Lowercase storefront slug (Phase 1 automated collection: `steam`, `gog`; extensible to `nuuvem`, `epic`, etc.). |
| `external_id` | `VARCHAR(128)` | `NOT NULL` | Storefront-specific product ID (e.g., Steam AppID `"1245620"`, GOG product ID). |
| `store_url` | `TEXT` | `NOT NULL` | Canonical direct URL to the storefront product page. |
| `currency` | `CHAR(3)` | `NOT NULL CHECK (currency ~ '^[A-Z]{3}$')` | Mandatory ISO 4217 currency code (e.g., `BRL`, `USD`). |
| `status` | `VARCHAR(16)` | `NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused'))` | Monitoring status (`FR-002`, `FR-004`). |
| `target_price_cents` | `INTEGER` | `NULL CHECK (target_price_cents IS NULL OR target_price_cents >= 0)` | Optional desired target price in integer cents (`FR-002`). |
| `last_alerted_price_cents` | `INTEGER` | `NULL CHECK (last_alerted_price_cents IS NULL OR last_alerted_price_cents >= 0)` | Last alerted price for strict state-change suppression (`FR-014`). `NULL` when no active alerted promotion is ongoing. |
| `last_availability` | `VARCHAR(16)` | `NULL CHECK (last_availability IS NULL OR last_availability IN ('available', 'unavailable', 'delisted'))` | Most recently observed availability status. |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Creation timestamp (UTC). |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Last update timestamp (UTC). |

**Constraints & Indexes**:
- `uq_storefront_listings_identity`: `UNIQUE (storefront, external_id, currency)` (`FR-003`).
- `ix_storefront_listings_game_id` on `(game_id)`.
- `ix_storefront_listings_active_currency` on `(status, currency)` for fast active-catalog manifest export and currency-isolated deal queries.

---

### 3. `price_snapshots`

Immutable, timestamped price observation collected for a `storefront_listings` entry.

| Column | Type | Constraints | Description |
|--------|------|-------------|-------------|
| `id` | `UUID` | `PRIMARY KEY` | Internal snapshot identifier (UUID v4). |
| `event_id` | `UUID` | `NOT NULL UNIQUE` | Globally unique Pub/Sub collection event UUID v4 (`FR-009`, Constitution Principle II). |
| `listing_id` | `UUID` | `NOT NULL REFERENCES storefront_listings(id) ON DELETE CASCADE` | Associated storefront listing. |
| `base_price_cents` | `INTEGER` | `NOT NULL CHECK (base_price_cents >= 0)` | Regular non-discounted price in integer cents (`FR-007`). |
| `final_price_cents` | `INTEGER` | `NOT NULL CHECK (final_price_cents >= 0)` | Current payable price in integer cents (`FR-007`). |
| `discount_percent` | `SMALLINT` | `NOT NULL CHECK (discount_percent BETWEEN 0 AND 100)` | Integer discount percentage (`0`–`100`). |
| `currency` | `CHAR(3)` | `NOT NULL CHECK (currency ~ '^[A-Z]{3}$')` | Mandatory ISO 4217 currency code matching the parent listing (`FR-011`). |
| `availability` | `VARCHAR(16)` | `NOT NULL CHECK (availability IN ('available', 'unavailable', 'delisted'))` | Availability status observed at collection time (`FR-006`). |
| `store_url` | `TEXT` | `NOT NULL` | Direct storefront URL observed at collection time. |
| `collected_at` | `TIMESTAMPTZ` | `NOT NULL` | Timestamp when `collector-go` fetched the price (UTC). |

**Table-Level Constraints**:
- `ck_price_snapshots_price_order`: `CHECK (final_price_cents <= base_price_cents)` (`FR-010`).

**Performance Indexes (Supporting `SC-007`: `<2s` for 1,000 listings & 100,000 snapshots)**:
- `uq_price_snapshots_event_id`: `UNIQUE (event_id)` for O(log N) idempotent deduplication (`INSERT ... ON CONFLICT (event_id) DO NOTHING`).
- `ix_price_snapshots_listing_collected_desc` on `(listing_id, collected_at DESC)` for fast chronological timeline queries (`GET /api/v1/games/{game_id}/history`) and latest-snapshot retrieval (`DISTINCT ON (listing_id)`).
- `ix_price_snapshots_listing_currency_min` on `(listing_id, currency, final_price_cents) WHERE availability = 'available'` (partial index) for instant O(log N) All-Time Historical Low lookups (`FR-012`).

---

### 4. `price_alerts`

Consolidated actionable deal alert generated from a single qualifying `price_snapshots` record.

| Column | Type | Constraints | Description |
|--------|------|-------------|-------------|
| `id` | `UUID` | `PRIMARY KEY` | Internal alert identifier (UUID v4). |
| `snapshot_id` | `UUID` | `NOT NULL UNIQUE REFERENCES price_snapshots(id) ON DELETE CASCADE` | Triggering snapshot; `UNIQUE` guarantees at most one consolidated alert per snapshot (`FR-013`). |
| `listing_id` | `UUID` | `NOT NULL REFERENCES storefront_listings(id) ON DELETE CASCADE` | Associated storefront listing. |
| `triggered_rules` | `JSONB` | `NOT NULL` | Non-empty JSON array of triggered rule slugs: `["all_time_low", "target_price_reached", "major_discount_drop"]`. |
| `is_historical_low` | `BOOLEAN` | `NOT NULL DEFAULT FALSE` | Convenience flag (`true` iff `"all_time_low"` is in `triggered_rules`). |
| `game_title` | `VARCHAR(255)` | `NOT NULL` | Denormalized game title at alert time for immutable notification history. |
| `storefront` | `VARCHAR(32)` | `NOT NULL` | Denormalized storefront slug. |
| `currency` | `CHAR(3)` | `NOT NULL CHECK (currency ~ '^[A-Z]{3}$')` | Mandatory ISO 4217 currency code. |
| `base_price_cents` | `INTEGER` | `NOT NULL CHECK (base_price_cents >= 0)` | Original price in integer cents. |
| `final_price_cents` | `INTEGER` | `NOT NULL CHECK (final_price_cents >= 0)` | Discounted price in integer cents. |
| `discount_percent` | `SMALLINT` | `NOT NULL CHECK (discount_percent BETWEEN 0 AND 100)` | Discount percentage at alert time. |
| `store_url` | `TEXT` | `NOT NULL` | Direct storefront link for outbound notification. |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Alert creation timestamp (UTC). |

**Table-Level Constraints**:
- `ck_price_alerts_triggered_rules_non_empty`: `CHECK (jsonb_typeof(triggered_rules) = 'array' AND jsonb_array_length(triggered_rules) > 0)`.

**Indexes**:
- `ix_price_alerts_created_at_desc` on `(created_at DESC)` for `GET /api/v1/alerts`.
- `ix_price_alerts_listing_created` on `(listing_id, created_at DESC)`.

---

### 5. `alert_deliveries`

Tracks outbound notification delivery independently per alert and messaging channel (`FR-019`).

| Column | Type | Constraints | Description |
|--------|------|-------------|-------------|
| `id` | `UUID` | `PRIMARY KEY` | Internal delivery record identifier (UUID v4). |
| `alert_id` | `UUID` | `NOT NULL REFERENCES price_alerts(id) ON DELETE CASCADE` | Parent price alert. |
| `channel` | `VARCHAR(32)` | `NOT NULL CHECK (channel IN ('discord', 'telegram'))` | Outbound messaging channel. |
| `status` | `VARCHAR(16)` | `NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'delivered', 'failed'))` | Current delivery state. |
| `attempt_count` | `SMALLINT` | `NOT NULL DEFAULT 0 CHECK (attempt_count >= 0)` | Number of delivery attempts recorded. |
| `last_error` | `TEXT` | `NULL` | Last error message if `status = 'failed'`. Callers (n8n) MUST send sanitized error summaries only (no webhook URLs, bot tokens, or credentials) because this field is publicly exposed on `GET /api/v1/alerts`. |
| `delivered_at` | `TIMESTAMPTZ` | `NULL` | Timestamp when delivery was confirmed (UTC). |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Last status update timestamp (UTC). |

**Constraints & Indexes**:
- `uq_alert_deliveries_alert_channel`: `UNIQUE (alert_id, channel)` guaranteeing each alert is tracked and delivered at most once per channel (`FR-019`).
- `ix_alert_deliveries_pending` on `(status, attempt_count, updated_at) WHERE status IN ('pending', 'failed')` (partial index) for fast n8n polling via `GET /api/v1/alerts/pending`.

---

## State Transitions & Business Invariants

### A. Deal Engine Ingestion, Ordering & Alert Suppression (`FR-009`–`FR-014`)

Every `PriceCollectedEvent` is processed inside a single database transaction after acquiring `SELECT ... FOR UPDATE` on the target `storefront_listings` row:

#### 1. Payload & Listing Identity Consistency (Pre-Persistence Validation)

- **Monetary & Discount Consistency (Integer-Only Arithmetic)**:
  - `final_price_cents <= base_price_cents` MUST hold (`ck_price_snapshots_price_order`).
  - If `base_price_cents == 0`: `final_price_cents` MUST be `0` and `discount_percent` MUST be `0` (free-to-play or `unavailable`/`delisted` zero sentinels).
  - If `base_price_cents > 0`: let `savings = base_price_cents - final_price_cents`.
    - When `savings == 0` (`final_price_cents == base_price_cents`): `discount_percent` MUST be `0`.
    - When `savings == base_price_cents` (`final_price_cents == 0`, 100%-off giveaway): `discount_percent` MUST be `100`.
    - Otherwise (`0 < final_price_cents < base_price_cents`): `discount_percent` MUST lie within the exact integer floor/ceiling bounds `floor_pct <= discount_percent <= ceil_pct`, where `floor_pct = (savings * 100) // base_price_cents` and `ceil_pct = (savings * 100 + base_price_cents - 1) // base_price_cents` (zero floating-point operations).
- **Listing Identity Match**:
  - `event.listing_id` MUST exist in `storefront_listings`.
  - `event.currency == storefront_listings.currency`, `event.storefront == storefront_listings.storefront`, and `event.external_id == storefront_listings.external_id` MUST all match exactly. Any mismatch raises a permanent domain validation error (HTTP `422` → Pub/Sub DLQ after `max_delivery_attempts = 5`).
- **Collection Timestamp Sanity (`collected_at`)**:
  - `event.collected_at` MUST NOT exceed `now_utc + 5 minutes` (300 seconds tolerance for normal NTP clock drift). Events with `collected_at > now_utc + 5 minutes` MUST be rejected with HTTP `422` (permanent error → Pub/Sub DLQ after `max_delivery_attempts = 5`) so a single future-skewed timestamp cannot poison `MAX(collected_at)` and block state updates or alerts for subsequent legitimate snapshots of the same listing.

#### 2. Idempotent Persistence & Out-of-Order Event Handling (`collected_at`)

- Persist the snapshot idempotently via `INSERT INTO price_snapshots ... ON CONFLICT (event_id) DO NOTHING RETURNING id`. If `event_id` already exists, return a no-op duplicate result (`200 OK`).
- Query the latest previously recorded timestamp for the listing (`prior_max_collected_at = SELECT MAX(collected_at) FROM price_snapshots WHERE listing_id = :listing_id AND id != :snapshot_id`, backed by `ix_price_snapshots_listing_collected_desc`).
- **Stale / Out-of-Order Event (`prior_max_collected_at IS NOT NULL AND event.collected_at < prior_max_collected_at`)**:
  - Keep the inserted `price_snapshots` row for historical completeness.
  - Do **not** mutate `storefront_listings.last_availability` or `storefront_listings.last_alerted_price_cents`.
  - Do **not** evaluate deal rules or emit any `price_alerts` / `alert_deliveries` (prevents state regression and false alerts for expired promotions during Pub/Sub backlog or DLQ redrives).
  - Acknowledge as `200 OK` with a structured log entry carrying `trace_id` and `event_id`.

#### 3. Paused Listings & Inactive Games Behavior

- If `storefront_listings.status = 'paused'` (or parent `tracked_games.is_active = FALSE`) when a non-stale event arrives (e.g., an in-flight Pub/Sub message or DLQ redrive):
  - Keep the inserted `price_snapshots` row and update `storefront_listings.last_availability = event.availability`.
  - Leave `storefront_listings.last_alerted_price_cents` unchanged.
  - **Suppress** deal evaluation and do **not** create any `price_alerts` or `alert_deliveries` while paused/inactive.

#### 4. `storefront_listings.last_alerted_price_cents` (Strict State-Change Suppression — `FR-014`)

Applies only to non-stale events for active listings (`storefront_listings.status = 'active'` and `tracked_games.is_active = TRUE`):

1. **Initial state**: `last_alerted_price_cents = NULL`.
2. **Qualifying snapshot arrives** (`availability = 'available'` and at least one rule in `FR-012` holds):
   - If `last_alerted_price_cents IS NULL` **OR** `final_price_cents < last_alerted_price_cents`:
     - Emit consolidated `price_alerts` + `alert_deliveries` (`discord` = `pending`, `telegram` = `pending`).
     - Set `last_alerted_price_cents = final_price_cents`.
   - Else (`final_price_cents >= last_alerted_price_cents`):
     - Suppress alert (record snapshot in `price_snapshots`, keep `last_alerted_price_cents` unchanged).
3. **Non-qualifying snapshot arrives** (`availability = 'available'` and zero rules in `FR-012` hold, e.g., promotion ended and price rose):
   - Reset `last_alerted_price_cents = NULL` so a future drop can trigger a new alert.
4. **Unavailable / delisted snapshot arrives** (`availability IN ('unavailable', 'delisted')`):
   - Update `last_availability = availability`, do **not** evaluate deals, do **not** overwrite historical lows, and leave `last_alerted_price_cents` unchanged.

#### 5. Target Price Update Mutual Exclusion (`UpdateListingRequest`)

- `PATCH /api/v1/listings/{listing_id}` MUST reject payloads that simultaneously provide a non-null `target_price_cents` and `clear_target_price = true` with HTTP `422 Unprocessable Entity`.

### B. `alert_deliveries.status` (`FR-019`)

- `pending → delivered` (terminal): Sets `delivered_at = NOW()`, increments `attempt_count`. Subsequent delivery attempts are rejected idempotently (`200 OK` no-op) so a channel is never notified twice.
- `pending → failed` (retryable while `attempt_count < 5`): Increments `attempt_count`, stores sanitized `last_error` (callers MUST strip webhook URLs, bot tokens, and secrets before posting, as `last_error` is exposed publicly in `GET /api/v1/alerts`). Remains eligible in `GET /api/v1/alerts/pending` for n8n retry.
- `failed → delivered` (terminal): Succeeds on retry; sets `delivered_at = NOW()`, clears `last_error`.

### C. Unified `is_historical_low` Semantics (Read-Time Queries vs. Alert-Time Rule)

To ensure consistent behavior across `deal_engine.py`, `GET /api/v1/games/{game_id}/history`, and `GET /api/v1/deals` while leveraging `ix_price_snapshots_listing_currency_min`:

1. **Comparison Scope**: Always scoped strictly per `(listing_id, currency)` over `price_snapshots` rows where `availability = 'available'`. Never compare across currencies or across distinct listings (e.g., Standard vs. Deluxe editions sharing a `(storefront, currency)`).
2. **Read-Time Indicator (`PriceSnapshotResponse.is_historical_low` on `/history` and `ActiveDealItem.is_historical_low` on `/deals`)**:
   - Let `lowest_price_cents = MIN(final_price_cents)` over all `available` snapshots for that `(listing_id, currency)`.
   - `is_historical_low = TRUE` **if and only if**:
     - `availability = 'available'`, AND
     - `base_price_cents > 0` (excludes permanently free-to-play listings), AND
     - `final_price_cents < base_price_cents` (requires an active real discount; never-discounted full-price snapshots are `FALSE`, whereas 100%-off giveaways with `base_price_cents > 0, final_price_cents = 0` are eligible), AND
     - `final_price_cents = lowest_price_cents` (ties at the listing's all-time minimum are all marked `TRUE`).
3. **Event-Time Alert Rule (`all_time_low` in `deal_engine.py` and `price_alerts.is_historical_low`, `FR-012`)**:
   - Evaluates whether the incoming snapshot **strictly breaks** the prior record for `(listing_id, currency)`: `prior_min_price_cents IS NOT NULL`, `availability = 'available'`, `base_price_cents > 0`, and `final_price_cents < prior_min_price_cents` (strict `<`; ties and first-ever baseline snapshots do not emit `all_time_low` alerts). `price_alerts.is_historical_low` records `"all_time_low" IN triggered_rules` at alert creation time.
