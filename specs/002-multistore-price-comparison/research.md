# Phase 0 Architecture Research & Design Decisions: Multi-Store Price Comparison, Interactive Telegram Commands & Delivery Hardening (Phase 2)

**Feature**: `002-multistore-price-comparison`  
**Date**: 2026-11-30  
**Constitution Version**: `v1.2.0`

This document resolves all technical unknowns and records the architectural, FinOps, and security trade-offs for Phase 2 of SpawnOps.

---

## R-001: Bounded Read-Only Search Path (`analytics-py` → `collector-go`) & Cloud Run Ingress/Concurrency

- **Decision**:
  1. `analytics-py` invokes `collector-go` over HTTPS via `GET /internal/v1/search?q=<query>&currency=<BRL|USD>&limit=5` exclusively on comparison cache misses, authenticating with a Google-signed OIDC ID token minted dynamically from the Cloud Run metadata server via `google.oauth2.id_token.fetch_id_token` (using the `collector-go` Cloud Run service URL as audience).
  2. Grant `roles/run.invoker` on `collector-go` exclusively to `scheduler-invoker` SA (existing) and `analytics-py` SA (new). Never grant `allUsers`.
  3. Update `collector-go` Cloud Run ingress from `INGRESS_TRAFFIC_INTERNAL_ONLY` to `INGRESS_TRAFFIC_ALL` while preserving strict IAM enforcement (`roles/run.invoker` only for the two authorized SAs).
  4. Update `collector-go` scaling from `max_instance_request_concurrency = 1, max_instance_count = 1` to `max_instance_request_concurrency = 8, max_instance_count = 2` (`min_instance_count = 0` unchanged), and enforce single-flight exclusivity on `POST /internal/collect` in-process via an atomic lock (`atomic.Bool` returning HTTP `409 Conflict` if a collection cycle is already active).
- **Rationale**:
  - Constitution v1.2.0 Principle I explicitly authorizes this narrow, bounded, IAM/OIDC-authenticated read-only search path on cache miss while preserving 100% asynchronous Pub/Sub decoupling for scheduled ingestion.
  - Cloud Run-to-Cloud Run HTTPS calls without a Serverless VPC Connector or Direct VPC Egress traverse Google's public edge and are rejected by `INGRESS_TRAFFIC_INTERNAL_ONLY`. Using `INGRESS_TRAFFIC_ALL` with strict IAM (`roles/run.invoker` only, no `allUsers`) enforces Google-signed OIDC token validation at the Cloud Run edge at **$0.00/month** (avoiding VPC Connector minimum costs of ~$7–15/month that would breach Constitution Principle III).
  - Keeping `max_instance_request_concurrency = 1, max_instance_count = 1` from Phase 1 would block all on-demand `/internal/v1/search` requests whenever a 6-hour `/internal/collect` cycle is running. Allowing concurrency `8` and up to `2` scale-to-zero instances lets `/internal/v1/search` respond within 5 seconds even during scheduled collection.
- **Alternatives Considered**:
  - *Direct VPC Egress / Serverless VPC Connector*: Rejected due to VPC networking complexity and FinOps risk (NAT/connector charges).
  - *Async Pub/Sub request/reply for live search*: Rejected due to high interactive latency and unnecessary complexity for a stateless read-only search.
  - *Direct storefront HTTP scraping inside `analytics-py`*: Strictly prohibited by Constitution Principle I (all external storefront HTTP I/O must live in `services/collector-go/`).

---

## R-002: Storefront Integration Strategy (Steam, GOG, Nuuvem, Epic Games Store)

- **Decision**: Extend `services/collector-go/internal/adapter/` with a split capability design:
  - Keep `StoreAdapter` (`FetchQuote(ctx, externalID, currency) (Quote, error)`) for scheduled collection across all four storefronts (`steam`, `gog`, `nuuvem`, `epic`).
  - Add `SearchAdapter` (`Search(ctx, query, currency, limit) ([]domain.SearchOffer, error)` and `SupportsCurrency(currency string) bool`) implemented by all four storefront adapters.
  - Canonical fixed upstream endpoints (SSRF-hardened: fixed base hosts, strict parameter encoding, redirects disabled, 1 MiB response cap, zero floats via `ParseDecimalPriceToCents` or native integer minor units):
    - **Steam**:
      - Scheduled quote (existing): `https://store.steampowered.com/api/appdetails?appids=<id>&cc=<BR|US>&filters=basic,price_overview`
      - On-demand search: `https://store.steampowered.com/api/storesearch/?term=<query>&cc=<BR|US>&l=english` (returns integer minor units `price.initial`, `price.final`, `id`, `name`). Canonical URL: `https://store.steampowered.com/app/<id>`.
      - Rate limit: `0.5 req/s` (2s interval, configurable via `STEAM_RATE_LIMIT_INTERVAL`).
    - **GOG**:
      - Scheduled quote (existing): `https://api.gog.com/products/<id>?expand=downloads&locale=en-US` / GOG price API.
      - On-demand search: `https://catalog.gog.com/v1/catalog?query=<query>&currencyCode=<BRL|USD>&countryCode=<BR|US>&locale=en-US&productType=in:game,pack&limit=<limit>` (parses decimal price strings via `ParseDecimalPriceToCents`; `productType=in:game,pack` filters out free DLCs, extras, and mod tools such as REDmod). Canonical URL: `https://www.gog.com/en/game/<slug_or_id>`.
      - Rate limit: `2 req/s` (500ms interval, configurable via `GOG_RATE_LIMIT_INTERVAL`).
    - **Nuuvem (`BRL` only) — Removed from Active Scope (2026-12-03)**:
      - Verified live on 2026-11-30, `www.nuuvem.com` answers non-browser HTTP clients with an HTML anti-bot challenge, leaving the JSON response schema unverified against upstream. Initially shipped behind `NUUVEM_ENABLED=false` (reporting `skipped` on every search).
      - **Final Decision (2026-12-03)**: Removed Nuuvem from the active storefront scope (`steam`, `gog`, `epic` only). Keeping an unverified, permanently disabled adapter created dead code and polluted every `/api/v1/prices/compare` response with `nuuvem: skipped`. Headless browser workarounds remain rejected under Constitution Principle III (`256Mi` Cloud Run limit, `<4s` per-storefront timeout, FinOps `< US$ 10/month`).
    - **Epic Games Store (`BRL` and `USD`)**:
      - On-demand `Search()` retains only `offerType` in `{"BASE_GAME", "EDITION", "BUNDLE"}` (excluding `ADD_ON`, `DLC`, `DIGITAL_EXTRA`, etc.) so free add-ons do not displace base games.
      - Scheduled quote & on-demand search: `https://store.epicgames.com/graphql` (`POST` with fixed GraphQL `Catalog.searchStore` query passing `keywords`, `country` = `BR`/`US`, `locale` = `pt-BR`/`en-US`, `count`). Verified live on 2026-11-30: the previously documented `https://graphql.epicgames.com/graphql` answers HTTP `404` ("Gone") and `searchStore` rejects the `withPrice` argument, so the query omits it and requests `price(country:)` per element instead. GraphQL responses may carry partial `errors` next to `data`; only the `data` elements are used. Scheduled `FetchQuote()` searches with the slug as keywords (dashes as spaces), dropping a trailing `-`-delimited Epic disambiguation suffix — a final 6-character lowercase hexadecimal segment containing at least one digit, e.g. `balatro-f56b77` → `balatro` (verified live on 2026-12-03: `"balatro f56b77"` returns no elements, `"balatro"` returns the product) — and prices the first priced `BASE_GAME` element whose product page slug equals the listing `external_id` exactly (`offerType` is requested; editions, bundles and DLC sharing the product page are never priced as the game, verified live on 2026-11-30 where `Hades + Trilha Sonora` shares slug `hades` at a lower price). A base-game match without a price maps to `unavailable`; no base-game match fails the listing visibly (`product_not_found`) instead of recording a healthy-looking snapshot. Parses `totalPrice.originalPrice` and `totalPrice.discountPrice` directly as integer minor units (verifying `currencyCode` matches requested currency and `currencyInfo.decimals == 2`). External ID is the Epic product slug (`^[a-z0-9][a-z0-9-]{0,127}$`). Canonical URL: `https://store.epicgames.com/p/<slug>`.
      - Rate limit: `1 req/s` (1s interval, configurable via `EPIC_RATE_LIMIT_INTERVAL`).
  - **Per-Storefront Search Timeout**: `4s` (`SEARCH_STOREFRONT_TIMEOUT=4s`) enforced independently per goroutine via `context.WithTimeout` inside `internal/search/service.go`, fanning out with `errgroup` / bounded goroutines so a slow or throttled storefront never delays or fails healthy storefronts.
- **Rationale**:
  - Splitting `StoreAdapter` and `SearchAdapter` keeps scheduled collection cleanly isolated from interactive search while sharing HTTP transport hardening, rate limiters, and integer-cent parsers.
  - Using fixed upstream hosts and strict regex validation on `external_id` prevents SSRF across both scheduled collection and on-demand search.
- **Alternatives Considered**:
  - *Headless browser (Playwright/Chromium) for Nuuvem/Epic*: Rejected due to high memory/CPU footprint on Cloud Run (`256Mi` container limit), cold-start latency (>4s), and FinOps cost.
  - *Third-party aggregator APIs (e.g., IsThereAnyDeal)*: Rejected because Phase 2 requires direct multi-store integration with zero external API-key dependencies and exact currency-isolated pricing.

---

## R-003: Comparison Cache Storage (Neon PostgreSQL vs. Redis / Memorystore)

- **Decision**: Store the 20-minute normalized comparison cache in a dedicated Neon PostgreSQL 16 table (`price_search_cache`) with primary key `(normalized_query, currency_scope)` and `expires_at TIMESTAMPTZ`. Perform lazy expiration checks on read (`expires_at > NOW()`) and opportunistic cleanup of expired rows on write (plus an index on `expires_at`).
- **Rationale**:
  - Cloud Memorystore for Redis costs ~$35+/month (always-on), which violates Constitution Principle III (`< US$ 10.00/month` and 100% scale-to-zero).
  - In-memory process caching alone is lost across Cloud Run scale-to-zero cold starts and is not shared across concurrent `analytics-py` instances (`max_instance_count = 5`).
  - A lightweight PostgreSQL table in the existing Neon serverless instance adds **$0.00/month**, survives cold starts, is shared across all `analytics-py` instances, and serves cache hits in <50ms (well within `SC-001`'s `<1s` SLA).
  - **Partial-failure policy**: Only cache responses when **all applicable storefronts succeeded** (`partial_failure == false` and `len(storefront_statuses) > 0`). All-failed or partially degraded responses are returned immediately to the caller without poisoning the 20-minute cache.
  - **Watchlist enrichment freshness**: Store raw normalized offers (without stale `is_tracked` / `beats_historical_low` flags) in `price_search_cache`, and compute `is_tracked` and `beats_historical_low` dynamically against `storefront_listings` and `price_snapshots` on every response (both cache hit and cache miss). This guarantees Acceptance Scenario 3 of US1 ("serves the cached comparison result without querying external storefronts and reflects current tracked/historical-low status accurately").
- **Alternatives Considered**:
  - *GCP Memorystore (Redis)*: Rejected on FinOps grounds (~$35/mo minimum).
  - *GCS object cache*: Rejected due to higher write latency and eventual-consistency/locking awkwardness for concurrent normalized queries.
  - *Process-local LRU cache*: Rejected because Cloud Run scales to zero and spawns multiple instances.

---

## R-004: Per-Caller Rate Limiting on `GET /api/v1/prices/compare`

- **Decision**: Implement a lightweight, deterministic, sliding-window (or fixed-window token bucket) per-caller rate limiter in `analytics-py` (`src/spawnops_analytics/services/rate_limiter.py`), defaulting to **10 requests per 60 seconds per caller** (`COMPARE_RATE_LIMIT_REQUESTS=10`, `COMPARE_RATE_LIMIT_WINDOW_SECONDS=60`), applied to **all** requests to `GET /api/v1/prices/compare` (both cache hits and misses).
  - **Configuration bounds (hardened 2026-12-03)**: Enforce operational bounds identically in `analytics-py` `Settings` (`core/config.py`) and Terraform (`infra/terraform/modules/cloud-run/variables.tf`, using Terraform `>= 1.9` cross-variable validation):
    - `COMPARE_RATE_LIMIT_REQUESTS`: integer `1..100` (default `10`).
    - `COMPARE_RATE_LIMIT_WINDOW_SECONDS`: integer `10..3600` (default `60`).
    - Cross-field ceiling: `COMPARE_RATE_LIMIT_REQUESTS <= COMPARE_RATE_LIMIT_WINDOW_SECONDS` (capping sustained throughput at `<= 1 req/s` per caller and preventing accidental rate-limit disabling such as `1000 req / 1s`).
    - `SlidingWindowRateLimiter` itself keeps positive-integer invariants (`>= 1`) so unit tests can exercise short synthetic windows independently of deployment bounds.
  - **Caller key extraction & IPv6 `/64` bucketing (hardened 2026-12-03)**:
    - Use the rightmost `X-Forwarded-For` entry (verified live on Cloud Run on 2026-12-03 as the client IP appended by Google Front End (GFE)), falling back to `request.client.host`, then `"unknown"`. Earlier `X-Forwarded-For` entries are client-supplied and spoofable, so they are never used. (Holds for direct `run.app` ingress; an external load balancer in front of Cloud Run would require revisiting trusted-hop count.)
    - Normalize any valid IP address (from either `X-Forwarded-For` or `client_host`) before keying:
      - **IPv4**: canonical string (e.g. `203.0.113.5`).
      - **IPv4-mapped IPv6** (`::ffff:203.0.113.5`): unwrap `addr.ipv4_mapped` and key as IPv4 so IPv4-mapped callers never collapse into a shared `::/64` bucket.
      - **IPv6**: truncate to its canonical `/64` network prefix (e.g. `2001:db8:abcd:12::/64`), ignoring any zone/scope ID. This prevents a single subscriber from rotating host addresses inside an ISP-assigned `/64` block to bypass the rate limit.
      - **Non-IP `client_host` fallback** (e.g. test client placeholder): stripped and truncated to `MAX_CALLER_KEY_LENGTH` (64 chars), else `"unknown"`.
    - **Accepted limitation**: Dual-stack clients cannot be correlated across IPv4 and IPv6, so they receive one bucket per address family (up to 2x the configured limit).
    - Bound the in-memory dictionary size (`max_callers = 10_000`, expired-first then LRU eviction) to prevent unbounded memory growth under rotating keys.
  - **Response on limit exceeded**: Return HTTP `429 Too Many Requests` with `Retry-After: <ceil_seconds>` header and a structured JSON error body (`detail`, `retry_after_seconds`, `trace_id`) before touching PostgreSQL or `collector-go`.
- **Rationale**:
  - Satisfies Constitution v1.2.0 Principle IV and `FR-006` with zero external dependencies and **$0.00/month** cost.
  - Because `analytics-py` scales between 0 and 5 instances and serves a low-traffic personal/portfolio workload, bounded in-memory per-instance rate limiting provides immediate abuse protection without adding database write amplification on every rejected request.
- **Alternatives Considered**:
  - *PostgreSQL-backed rate limit counters*: Rejected because an abusive burst of 429 requests would hammer Neon database connections and compute units.
  - *Cloud Armor*: Rejected due to monthly policy/rule charges ($5+/month + per-million requests) threatening the `< $10/month` ceiling.

---

## R-005: Cross-Store Best-Price Alert Context (`FR-011`)

- **Decision**: Persist an optional `cross_store_context JSONB NULL` column on `price_alerts` computed inside the same `deal_engine.py` transaction when a qualifying alert is created.
  - **Query scope**: Find other `storefront_listings` for the same `game_id`, `id != alerting_listing.id`, `status = 'active'`, and `currency = alerting_listing.currency` (strict ISO 4217 currency isolation).
  - **Freshness & availability filter**: Join each competing listing's latest `price_snapshots` row (`DISTINCT ON (listing_id) ... ORDER BY listing_id, collected_at DESC`), keeping only rows where `availability = 'available'` and `collected_at >= alerting_snapshot.collected_at - INTERVAL '24 hours'` (and `<= NOW()`).
  - **Selection**: Pick the competing listing with the lowest `final_price_cents` (tie-breaking by most recent `collected_at` and then `storefront` ascending).
  - **Payload structure** (stored in `price_alerts.cross_store_context` and exposed on `PriceAlertResponse`):
    ```json
    {
      "is_best_tracked_price": false,
      "cheapest_competing_storefront": "nuuvem",
      "cheapest_competing_price_cents": 6990,
      "cheapest_competing_store_url": "https://www.nuuvem.com/br-pt/item/cyberpunk-2077",
      "cheapest_competing_collected_at": "2026-11-30T12:00:00Z"
    }
    ```
    When no competing active listing has an `available` snapshot in the same currency within 24 hours, `cross_store_context` is `null`.
- **Rationale**:
  - Computing and persisting `cross_store_context` at alert creation time makes the alert record immutable and auditable, avoids N+1 queries during `GET /api/v1/alerts` and `GET /api/v1/alerts/pending`, and keeps `deal-alert-dispatcher.json` simple.
- **Alternatives Considered**:
  - *Computing cross-store context dynamically at read time (`GET /api/v1/alerts/pending`)*: Rejected because historical alert context would drift over time and add expensive lateral joins to every poll.

---

## R-006: Delivery Retry Backoff, `dead_letter` Terminal Status & Telegram Verification (`FR-015`–`FR-018`)

- **Decision**:
  1. Extend `alert_deliveries` with:
     - `max_attempts SMALLINT NOT NULL DEFAULT 5 CHECK (max_attempts >= 1)`
     - `next_retry_at TIMESTAMPTZ NULL`
     - Updated status CHECK constraint: `status IN ('pending', 'delivered', 'failed', 'dead_letter')`
  2. Exponential backoff schedule on failed delivery acknowledgment (`POST /api/v1/alerts/{alert_id}/deliveries/{channel}`):
     - Increment `attempt_count += 1`.
     - If `attempt_count >= max_attempts`: transition `status = 'dead_letter'`, set `next_retry_at = NULL`, persist sanitized `last_error`.
     - Else: set `status = 'failed'`, persist sanitized `last_error`, and set `next_retry_at = NOW() + backoff(attempt_count)`:
       - Attempt 1 failure → `+5 minutes`
       - Attempt 2 failure → `+30 minutes`
       - Attempt 3 failure → `+2 hours`
       - Attempt 4 failure → `+6 hours`
       - (For any custom `max_attempts > 5`, cap subsequent backoffs at `6 hours`.)
     - On `status = 'delivered'` (from `pending` or `failed`): set `status = 'delivered'`, `delivered_at = NOW()`, `next_retry_at = NULL`, `last_error = NULL`. Acknowledgments against already `delivered` or `dead_letter` records are idempotent no-ops.
  3. Update `GET /api/v1/alerts/pending`:
     - Filter dispatchable deliveries strictly by: `status IN ('pending', 'failed') AND attempt_count < max_attempts AND (next_retry_at IS NULL OR next_retry_at <= NOW())`.
     - Replace the partial index `ix_alert_deliveries_pending` with a covering partial index including `next_retry_at` (`(status, next_retry_at, attempt_count, updated_at) WHERE status IN ('pending', 'failed')`).
  4. Harden Telegram dispatch in `workflows/n8n/deal-alert-dispatcher.json`:
     - Use an n8n `HTTP Request` node (or `fullResponse: true` + `neverError: true`) calling `https://api.telegram.org/bot{{$credentials...}}/sendMessage` (or Telegram credential via n8n HTTP Request / Telegram node with explicit response evaluation Code node) that explicitly verifies `statusCode >= 200 && statusCode < 300 && body?.ok === true`.
     - If HTTP status is non-2xx or `body?.ok !== true`, report `status: "failed"` with a sanitized error string preserving the Telegram HTTP status code / `error_code` (e.g., `"Telegram HTTP 400 (error_code=400)"`) without ever leaking the bot token.
- **Rationale**:
  - Directly resolves the Phase 1 head-of-line blocking escalation (`GEMINI.md` Phase 2 Backlog) and guarantees `SC-005` and `SC-006`.
- **Alternatives Considered**:
  - *Handling retry backoff solely inside n8n memory*: Rejected because n8n runs on a 30-minute stateless schedule trigger; retry eligibility must live durably in PostgreSQL.

---

## R-007: Strict Per-Storefront HTTPS URL Allowlist (`FR-019`)

- **Decision**: Enforce strict `store_url` validation in `services/analytics-py/src/spawnops_analytics/schemas/compare.py` (`is_allowlisted_store_url`, invoked by `CreateListingRequest`, `WatchListingRequest`, `CollectorSearchOffer`, and any future URL update path) and mirror the same rules defensively in `services/collector-go/internal/domain/` (`ValidAllowlistedStoreURL`):
  - Printable non-whitespace ASCII only (`0x21..0x7e`) within the max URL length, with no malformed percent-escapes (every `%` MUST be followed by two hexadecimal digits `[0-9A-Fa-f]{2}`).
  - Scheme MUST be `https` (case-insensitive normalized to lowercase; `http://`, `javascript:`, `file://`, etc. rejected).
  - Exact hostname match (`parsed.netloc.lower() == host`, so userinfo/credentials, any explicit port, trailing dots, and spoofed prefixes/suffixes are rejected) against the active storefronts (Nuuvem removed in Phase 8, R-002):
    - `steam` → `store.steampowered.com`
    - `gog` → `www.gog.com`
    - `epic` → `store.epicgames.com`
  - Path MUST be non-root (not `""` or `"/"`) and MUST NOT contain `.` or `..` dot-segments — whether literal, percent-encoded (`%2e`, `%2e%2e`), or separated by `\` (checking segments after percent-decoding and replacing `\` with `/`).
  - Reject spoofed suffixes (`store.steampowered.com.evil.com`), malformed percent-escapes (`%zz`, trailing `%`), missing/root paths, dot-segment traversals, or mismatched storefront hosts with HTTP `422 Unprocessable Entity`.
- **Rationale**:
  - Closes the deferred CR-003 security item cleanly at the schema boundary before any DB write or GCS manifest export, prevents path-normalization escapes outside product pages, and keeps Go and Python allowlist validators in strict parity.

---

## R-008: Interactive Telegram Commands Architecture (`workflows/n8n/`) — Superseded by Feature `005-telegram-bot-go`

> **Superseded (2026-12-31, Constitution `v2.0.0`, Feature `005-telegram-bot-go`)**: Production n8n Cloud Run cold-start telemetry (`2026-12-28`–`2026-12-31`, `n = 25`, median `105.5 s`, range `41.6–127.3 s`; gen1 `74.8 s`, gen2 `66.3 s` with `> 160 s` spikes) proved that hosting interactive Telegram commands on n8n structurally cannot satisfy the 30-second cold-start SLA (`003 SC-002`). Under Constitution `v2.0.0` and Feature `005`, interactive `/price`, `/preco`, `/preço`, and `/watch` handling moved to the standalone Go service `services/telegram-bot-go/` (`specs/005-telegram-bot-go/contracts/telegram-bot-webhook.md`), retiring `workflows/n8n/telegram-command-bot.json` and the `spawnops_telegram_dedup` Data Table while keeping `POST /api/v1/catalog/watch` and `GET /api/v1/prices/compare` in `analytics-py` unchanged. The original Phase 2 decision record is preserved below for historical traceability.

- **Decision**: Create a dedicated companion n8n workflow file `workflows/n8n/telegram-command-bot.json` (keeping `workflows/n8n/deal-alert-dispatcher.json` focused exclusively on outbound alert polling/dispatching).
  - **Trigger**: Originally `n8n-nodes-base.telegramTrigger`, superseded in Feature `003` (`specs/003-n8n-cloud-run/research.md` R-002/R-004 and `contracts/n8n-webhooks.md` §2) by a Header-Auth `POST /webhook/spawnops-telegram-bot` webhook with `responseMode: "responseNode"` under Cloud Run `cpu_idle = true`.
  - **Owner-only gate (`FR-012`)**: First gate after configuration strictly checks `/^-?[0-9]{1,20}$/.test(owner)` and `String(message?.chat?.id ?? '') === owner`. Any non-matching chat ID terminates immediately on the false branch (`Respond 200 OK`) with zero DB writes, zero HTTP calls, zero replies, and zero mutations.
  - **Exact `update_id` deduplication (hardened 2026-12-10)**: Because n8n Cloud Run cold starts (~95 s) exceed Telegram's ~60 s webhook timeout, Telegram redelivers the same `update_id` while the container boots and Cloud Run releases both deliveries together once `/healthz/readiness` passes. Immediately after `Owner chat only` and before `Parse command`:
    - Validate `update_id` strictly as a positive safe integer (`Number.isSafeInteger(id) && id > 0`, read from `body.update_id ?? update_id`; absent/invalid IDs return `200 OK` without DB writes or side effects).
    - Look up exact equality for `update_id` in the n8n Data Table named `spawnops_telegram_dedup` (referenced by name, never by environment-specific UUID, storing one row per seen `update_id`).
    - If a matching row already exists, route directly to `Respond 200 OK` with zero API calls and zero Telegram replies.
    - Otherwise, persist the `update_id` row **before** invoking `Parse command` / `analytics-py` / `Send reply` (at-most-once semantics) and prune rows older than 24 hours so table storage stays negligible in Neon's free tier.
    - Pair with `N8N_CONCURRENCY_PRODUCTION_LIMIT=1` on the n8n Cloud Run service (`specs/003-n8n-cloud-run/research.md` R-005) so concurrent redeliveries serialize through the read-check-write sequence without racing, and set `executeOnce` on `Parse command` so duplicate table rows can never produce multiple replies.
  - **Command parser**:
    - `/price <game>` or `/preco <game>`: trims and validates query (1–120 chars), calls `GET {api_base_url}/api/v1/prices/compare?q={encoded_query}`, formats up to the top 5 ranked offers per currency (`BRL` and `USD` separately) using integer-cent string formatting (zero floats), showing storefront, final price, discount %, tracked/historical-low badges, degraded storefront notices (if any), and direct links.
    - `/watch <storefront> <external_id> <currency> <target_price_cents>`: validates 4 positional arguments (`storefront` in `steam|gog|epic`, `external_id` non-empty slug/digits, `currency` in `BRL|USD`, `target_price_cents` non-negative integer). Calls `POST {api_base_url}/api/v1/catalog/watch` (a dedicated idempotent operator-authenticated endpoint on `analytics-py`!) using the `SpawnOps operator API token` Header Auth credential.
    - Invalid syntax/args: replies in chat with a concise usage hint without mutating state.
  - **Why a dedicated `POST /api/v1/catalog/watch` endpoint on `analytics-py`?**
    - `FR-014` requires resolving `store_url` and game title from recent comparison cache (`price_search_cache`) when available, falling back to canonical allowlisted HTTPS URL templates + `<storefront>:<external_id>`, and idempotently creating or reactivating/updating the listing if `(storefront, external_id, currency)` already exists.
    - Putting that resolution + idempotent upsert + GCS manifest export inside `analytics-py` (protected by `OperatorBearerAuth`) keeps business logic, URL allowlist validation, and database access strictly inside Python (Constitution Principle I) rather than duplicating complex cache/SQL logic in n8n JavaScript!
- **Rationale**:
  - Separating `telegram-command-bot.json` from `deal-alert-dispatcher.json` isolates interactive webhook handling from the 6-hourly alert dispatcher and simplifies testing and operational rollback.
  - Adding `POST /api/v1/catalog/watch` makes `/watch` atomic, idempotent, cache-aware, and 100% unit/integration tested with `pytest`.
  - Exact `update_id` matching with 24-hour pruning avoids silently dropping valid commands when Telegram delivers updates out of order across parallel webhook connections (e.g., `/watch` id 100 queued behind `/price` id 101 during a cold start) or randomizes `update_id` after a week of inactivity.
- **Alternatives Considered**:
  - *Orchestrating 4 sequential API calls inside n8n for `/watch`*: Rejected because n8n cannot inspect `price_search_cache` directly and multi-step create-or-update orchestration in n8n risks partial state and race conditions.
  - *Single-row high-water-mark deduplication (`update_id <= last_update_id`)*: Rejected during code review because Telegram explicitly does not guarantee in-order webhook delivery (up to 40 parallel connections) and resets `update_id` randomly after ~1 week without updates; an out-of-order `/price` (id 101) completing before `/watch` (id 100) during a cold start would silently drop the state-mutating `/watch` command and all its retries.

---

## R-009: Artifact Registry Retention Policy Audit (`FR-020`)

- **Decision**: Phase 1 already provisioned `google_artifact_registry_repository.images` in `infra/terraform/modules/cloud-run/main.tf` with `cleanup_policy_dry_run = false`, `keep-latest-3` (`KEEP`, `most_recent_versions.keep_count = 3`), and `delete-older` (`DELETE`, `tag_state = "ANY"`). In Phase 2, add an explicit Terraform validation/documentation check and verify `package_name_prefixes` / per-package scoping behavior in Google Artifact Registry (`most_recent_versions` automatically applies **per package/image name** — i.e., 3 latest versions for `collector-go` and 3 latest versions for `analytics-py`).
- **Rationale**: Confirms zero-cost compliance (`< 500 MB` free-tier storage quota) with zero new GCP resources required.

---

## R-010: FinOps Cost Projection (Phase 2)

| Component | Phase 2 Change | Projected Monthly Cost |
|---|---|---|
| Cloud Run (`collector-go`) | `min=0, max=2, concurrency=8`, `INGRESS_TRAFFIC_ALL` + IAM | `$0.00` (well within 2M req/month & 180k vCPU-s free tier) |
| Cloud Run (`analytics-py`) | `min=0, max=5`, adds `/api/v1/prices/compare` & `/api/v1/catalog/watch` | `$0.00` (within free tier) |
| Cloud Pub/Sub | Unchanged (`raw-game-prices` + DLQ) | `$0.00` (<10 GB/month free tier) |
| Cloud Scheduler | Unchanged (1 job, every 6h) | `$0.00` (3 free jobs/month) |
| Neon Serverless PostgreSQL 16 | Adds small `price_search_cache` table + 3 columns | `$0.00` (Free tier: 0.5 GB storage, 191.9 compute hours) |
| Artifact Registry | 3 versions/service retention enforced | `$0.00` (<0.5 GB free tier) |
| Secret Manager + GCS | Unchanged (3 secrets, 1 manifest object) | `$0.00–$0.20` |
| **Total Projected Phase 2 Cost** | **100% Scale-to-Zero Serverless** | **`$0.00–$1.50/month` (strictly `< US$ 10.00/month`)** |
