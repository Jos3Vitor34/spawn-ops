# Relational Data Model: Multi-Store Price Comparison & Delivery Hardening (Phase 2)

**Feature**: `002-multistore-price-comparison`  
**Database Engine**: Serverless PostgreSQL 16 (Neon)  
**ORM & Migrations**: Async SQLAlchemy 2.0 (`asyncpg`) + Alembic (`alembic/versions/0002_phase2_comparison_and_delivery.py`, owned exclusively by `services/analytics-py/`)

This document defines the additive Phase 2 schema evolution on top of the Phase 1 relational schema (`specs/001-game-price-radar/data-model.md`). All monetary values remain strictly PostgreSQL `INTEGER` (minor currency units / cents) with zero floating-point types (Constitution Principle II). All timestamps use `TIMESTAMPTZ` in UTC.

---

## Entity-Relationship Diagram (Phase 2 Additions & Extensions)

```mermaid
erDiagram
    tracked_games ||--o{ storefront_listings : "has"
    storefront_listings ||--o{ price_snapshots : "records"
    storefront_listings ||--o{ price_alerts : "triggers"
    price_snapshots ||--o| price_alerts : "originates"
    price_alerts ||--o{ alert_deliveries : "dispatches"

    price_search_cache {
        varchar normalized_query PK
        varchar currency_scope PK
        jsonb offers_by_currency
        jsonb storefront_statuses
        timestamptz created_at
        timestamptz expires_at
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
        jsonb cross_store_context "NEW (nullable)"
        timestamptz created_at
    }

    alert_deliveries {
        uuid id PK
        uuid alert_id FK
        varchar channel
        varchar status "pending|delivered|failed|dead_letter"
        smallint attempt_count
        smallint max_attempts "NEW (default 5)"
        timestamptz next_retry_at "NEW (nullable)"
        text last_error
        timestamptz delivered_at
        timestamptz updated_at
    }
```

---

## 1. New Table: `price_search_cache`

Stores short-lived (20-minute TTL) normalized multi-store search results fetched from `collector-go` (`GET /internal/v1/search`) so identical repeat searches are served without re-querying upstream storefronts (`FR-007`, `SC-003`).

| Column | Type | Constraints | Description |
|--------|------|-------------|-------------|
| `normalized_query` | `VARCHAR(120)` | `PRIMARY KEY (part 1)` | Trimmed, lowercased, whitespace-collapsed game search query (`re.sub(r"\s+", " ", q.strip().lower())`). |
| `currency_scope` | `VARCHAR(3)` | `PRIMARY KEY (part 2)`, `CHECK (currency_scope IN ('BRL', 'USD', 'ALL'))` | Requested currency filter (`BRL`, `USD`, or `ALL` when omitted). |
| `offers_by_currency` | `JSONB` | `NOT NULL` | Currency-grouped map of raw normalized offers (max 5 per storefront per currency, integer minor units only, no `is_tracked`/`beats_historical_low` flags because those are computed dynamically on read). |
| `storefront_statuses` | `JSONB` | `NOT NULL` | Array of per-storefront execution status records (`storefront`, `currency`, `status`, `offer_count`, `latency_ms`). |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Timestamp when the cache entry was populated (UTC). |
| `expires_at` | `TIMESTAMPTZ` | `NOT NULL` | Expiration timestamp (`created_at + INTERVAL '20 minutes'`, UTC). |

### Constraints & Indexes
- `pk_price_search_cache`: `PRIMARY KEY (normalized_query, currency_scope)`
- `ck_price_search_cache_query_non_empty`: `CHECK (char_length(normalized_query) BETWEEN 1 AND 120)`
- `ck_price_search_cache_currency_scope`: `CHECK (currency_scope IN ('BRL', 'USD', 'ALL'))`
- `ck_price_search_cache_expires_after_created`: `CHECK (expires_at > created_at)`
- `ix_price_search_cache_expires_at` on `(expires_at)` for fast opportunistic expired-row pruning (`DELETE FROM price_search_cache WHERE expires_at <= NOW()`).

### Caching Rules
1. **Cache Hit**: `SELECT ... FROM price_search_cache WHERE normalized_query = :q AND currency_scope = :scope AND expires_at > NOW()`.
2. **Cache Write Policy (No Partial-Failure Poisoning)**: Only write/upsert (`INSERT ... ON CONFLICT (normalized_query, currency_scope) DO UPDATE ...`) when **all** applicable storefronts succeeded (`partial_failure == False` and at least one storefront was queried). Partial or all-failed searches MUST NOT be cached for 20 minutes.
3. **Dynamic Watchlist Enrichment**: On every `GET /api/v1/prices/compare` response (both cache hit and cache miss), `analytics-py` enriches each offer with live `is_tracked` and `beats_historical_low` values by querying `storefront_listings` and the partial historical-low index `ix_price_snapshots_listing_currency_min` for all `(storefront, external_id, currency)` tuples present in the result set.
4. **`/watch` Metadata Lookup**: `POST /api/v1/catalog/watch` may inspect non-expired `price_search_cache` rows (ordered by `created_at DESC`) to resolve the matching `(storefront, external_id, currency)` offer's `store_url` and `title` before falling back to canonical allowlisted URL templates and `<storefront>:<external_id>`.

---

## 2. Extended Table: `price_alerts`

Adds an optional `cross_store_context` column to persist same-currency competing storefront context at alert creation time (`FR-011`).

| Column | Type | Constraints | Description |
|--------|------|-------------|-------------|
| `cross_store_context` | `JSONB` | `NULL` | Optional same-currency best-price comparison against competing active listings of the same `tracked_games.id` with `available` snapshots collected within the last 24 hours. `NULL` when no qualifying competing listing exists. |

### `cross_store_context` JSON Schema (when non-null)
```json
{
  "is_best_tracked_price": false,
  "cheapest_competing_storefront": "gog",
  "cheapest_competing_price_cents": 6990,
  "cheapest_competing_store_url": "https://www.gog.com/en/game/cyberpunk_2077",
  "cheapest_competing_collected_at": "2026-11-30T12:00:00Z"
}
```
- `is_best_tracked_price`: `true` iff `alert.final_price_cents <= cheapest_competing_price_cents`.
- `cheapest_competing_storefront`: lowercase storefront slug (`steam`, `gog`, `epic`).
- `cheapest_competing_price_cents`: non-negative integer minor units in the **exact same** ISO 4217 currency as `price_alerts.currency`.
- `cheapest_competing_store_url`: direct HTTPS URL from the competing active listing.
- `cheapest_competing_collected_at`: ISO 8601 UTC timestamp of the competing listing's latest `available` snapshot (must be `>= alerting_snapshot.collected_at - INTERVAL '24 hours'`).

---

## 3. Extended Table: `alert_deliveries`

Extends Phase 1 delivery tracking with exponential retry backoff and terminal `dead_letter` governance (`FR-015`–`FR-017`).

| Column | Type | Constraints | Description |
|--------|------|-------------|-------------|
| `status` | `VARCHAR(16)` | `NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'delivered', 'failed', 'dead_letter'))` | Updated enum adding terminal `dead_letter` status. |
| `max_attempts` | `SMALLINT` | `NOT NULL DEFAULT 5 CHECK (max_attempts >= 1)` | Maximum delivery attempts before transitioning to `dead_letter` (`FR-015`). |
| `next_retry_at` | `TIMESTAMPTZ` | `NULL` | Earliest UTC timestamp when a `failed` delivery becomes eligible for polling again. `NULL` for `pending`, `delivered`, and `dead_letter`. |

### Updated Indexes
- Drop Phase 1 `ix_alert_deliveries_pending`.
- Create `ix_alert_deliveries_dispatchable` on `(status, next_retry_at, attempt_count, updated_at) WHERE status IN ('pending', 'failed')` to support non-blocking pending queries (`FR-016`).

---

## 4. State Transitions & Domain Validation Rules

### A. `alert_deliveries` Retry Backoff & `dead_letter` State Machine

All acknowledgments (`POST /api/v1/alerts/{alert_id}/deliveries/{channel}`) lock the target row via `SELECT ... FOR UPDATE`:

| Current `status` | Ack `status` | New `attempt_count` | New `status` | `next_retry_at` | `delivered_at` | `last_error` |
|---|---|---|---|---|---|---|
| `pending` or `failed` | `delivered` | `attempt_count + 1` | `delivered` | `NULL` | `NOW()` | `NULL` |
| `pending` or `failed` | `failed` (`new_attempt < max_attempts`) | `attempt_count + 1` | `failed` | `NOW() + backoff(new_attempt)` | `NULL` | `sanitize(error_message)` |
| `pending` or `failed` | `failed` (`new_attempt >= max_attempts`) | `attempt_count + 1` | `dead_letter` | `NULL` | `NULL` | `sanitize(error_message)` |
| `delivered` | any | unchanged | `delivered` (idempotent no-op) | unchanged | unchanged | unchanged |
| `dead_letter` | any | unchanged | `dead_letter` (idempotent no-op) | unchanged | unchanged | unchanged |

**Backoff Schedule (`backoff(new_attempt)`)**:
- `1` → `5 minutes` (`300s`)
- `2` → `30 minutes` (`1800s`)
- `3` → `2 hours` (`7200s`)
- `4` → `6 hours` (`21600s`)
- `>= 5` (if `max_attempts > 5`) → `6 hours` (`21600s`)

**Pending Poll Filter (`GET /api/v1/alerts/pending`)**:
- Selects alerts that have at least one delivery matching:
  `status IN ('pending', 'failed') AND attempt_count < max_attempts AND (next_retry_at IS NULL OR next_retry_at <= NOW())`
- Note: The optional `max_attempts` query parameter remains supported as an upper bound (`attempt_count < LEAST(alert_deliveries.max_attempts, :query_max_attempts)`) for backward compatibility with Phase 1 callers.

### B. `storefront_listings.store_url` Strict HTTPS Allowlist (`FR-019`)

Validated at the Pydantic schema boundary (`CreateListingRequest`, `WatchListingRequest`, `CollectorSearchOffer`, and any future URL update) and mirrored defensively in `collector-go` (`domain.ValidAllowlistedStoreURL`):
- URL MUST contain printable non-whitespace ASCII only (`0x21..0x7e`), fit within the max URL length, and contain no malformed percent-escapes (every `%` MUST be followed by two hexadecimal digits `[0-9A-Fa-f]{2}`).
- Scheme MUST be `https` (case-insensitive).
- URL MUST NOT contain userinfo (`username:password@`), trailing dot on hostname, or any explicit port (`netloc.lower() == host`).
- Path MUST be a non-root product path (not `""` or `"/"`) and MUST NOT contain `.` or `..` dot-segments — whether literal, percent-encoded (e.g., `%2e`, `%2e%2e`), or backslash-separated (`\` normalized to `/` after percent-decoding).
- Exact lowercase hostname match per `storefront`:
  - `steam` → `store.steampowered.com`
  - `gog` → `www.gog.com`
  - `epic` → `store.epicgames.com`
- Canonical fallback URL templates (used by `POST /api/v1/catalog/watch` when the offer is not in recent `price_search_cache`):
  - `steam` → `https://store.steampowered.com/app/{external_id}`
  - `gog` → `https://www.gog.com/en/game/{external_id}`
  - `epic` → `https://store.epicgames.com/p/{external_id}`
- **GOG slug-first `store_url` rule (on-demand search, `collector-go` `GOG.Search()`)**: GOG product pages are addressed by underscore slugs (e.g. `hollow_knight`), not by the numeric product ID used as `external_id`. Search offers therefore build `store_url` as `https://www.gog.com/en/game/{slug}` from the catalog response's `slug` field when it matches `^[a-z0-9][a-z0-9_]{0,127}$` (always on the exact HTTPS `www.gog.com` host allowlist), and fall back to `https://www.gog.com/en/game/{external_id}` only when the slug is absent or invalid. `external_id` stays the numeric GOG product ID (the scheduled-quote identity).

### C. Comparison Offer Ranking & Limits (`FR-008`, `FR-009`)
- Offers are grouped strictly by ISO 4217 currency (`BRL`, `USD`). Cross-currency grouping, aggregation, or conversion is prohibited.
- At most **5 offers per storefront per currency** are retained in `collector-go` search responses and in `price_search_cache`.
- Both `collector-go` (`internal/search/service.go`) and `analytics-py` (`services/compare_service.py`) MUST apply the exact same deterministic relevance-then-price ranking within each currency group:
  - **Normalization**: Lowercase the search query and offer title, replace any run of non-alphanumeric ASCII characters (`[^a-z0-9]+`) with a single space, trim, and split into tokens (`q_tokens`, `t_tokens`).
  - **`relevance_tier` (`0..3`, lower is better)**:
    - `0` (exact match): `norm_title == norm_query`
    - `1` (prefix or all-tokens match): `norm_title.startswith(norm_query + " ")` OR every token in `q_tokens` is in `t_tokens` (when `q_tokens` is non-empty)
    - `2` (partial token match): at least one token in `q_tokens` is in `t_tokens`
    - `3` (no token match): zero tokens from `q_tokens` appear in `t_tokens` (e.g., `"REDmod"` for `"cyberpunk 2077"`)
  - **`is_free_base` (`0..1`, lower is better)**: `0` when `base_price_cents > 0` (paid games and 100%-off giveaways where `base_price_cents > 0` and `final_price_cents == 0`), `1` when `base_price_cents == 0` (free-to-play titles, free add-ons, demos, mod tools). Because `relevance_tier` takes precedence, searching explicitly for a free title still ranks its exact match first.
  - **Sort key (within each currency group)**:
    1. `relevance_tier ASC`
    2. `is_free_base ASC`
    3. `final_price_cents ASC`
    4. `discount_percent DESC`
    5. `storefront ASC`
    6. `external_id ASC`
- **Adapter-level non-game filtering**:
  - `GOG.Search()` passes `productType=in:game,pack` to `/v1/catalog` so DLCs, extras, and mod tools do not consume the 5-offer cap.
  - `Epic.Search()` keeps only elements whose `offerType` is in `{"BASE_GAME", "EDITION", "BUNDLE"}` (excluding `ADD_ON`, `DLC`, `DIGITAL_EXTRA`, etc.).

### D. Unified `is_historical_low` Semantics Across `/deals`, `/history`, and `price_alerts`
- **Alert trigger rule `all_time_low` (`triggered_rules` in `deal_engine.py`)**: Unchanged — triggers strictly when `prior_min_price_cents is not None and base_price_cents > 0 and final_price_cents < prior_min_price_cents`.
- **Boolean flag `is_historical_low`** (must produce identical results for the same snapshot across `price_alerts`, `GET /api/v1/deals`, and `GET /api/v1/games/{game_id}/history`):
  - **Write-time (`deal_engine.py`)**: `True` iff `availability == "available"`, `base_price_cents > 0`, `final_price_cents < base_price_cents`, `prior_min_price_cents is not None`, `prior_max_price_cents is not None`, `final_price_cents <= prior_min_price_cents`, and `final_price_cents < prior_max_price_cents`.
  - **Read-time (`queries.py`)**: Compute per `(listing_id, currency)` over `availability == "available"` both `lowest_price_cents = MIN(final_price_cents)` and `highest_price_cents = MAX(final_price_cents)`. A snapshot has `is_historical_low = True` iff `availability == "available"`, `base_price_cents > 0`, `final_price_cents < base_price_cents`, `lowest_price_cents is not None`, `final_price_cents == lowest_price_cents`, `highest_price_cents is not None`, and `final_price_cents < highest_price_cents`.
  - **Invariants**:
    1. A brand-new listing with only 1 snapshot (or repeated identical snapshots with no higher price ever observed) reports `is_historical_low = False` in **both** `/deals` and alerts.
    2. A genuine price drop below prior history reports `is_historical_low = True` in **both** alerts and `/deals`, and stays `True` in `/deals` across subsequent 6-hour polls during the same sale.
    3. Returning to an exact tie of a previous historical low (after a higher price was observed) reports `is_historical_low = True` in **both** `/deals` and any alert triggered by `target_price_reached` or `major_discount_drop`, while `triggered_rules` continues to omit `all_time_low` unless the prior minimum was strictly beaten.
