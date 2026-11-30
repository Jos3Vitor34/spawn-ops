# Feature Specification: Multi-Store Price Comparison, Interactive Telegram Commands & Delivery Hardening (Phase 2)

**Feature Branch**: `002-multistore-price-comparison`

**Created**: 2026-11-30

**Status**: Draft

**Input**: User description: "Build Phase 2 of SpawnOps (`002-multistore-price-comparison`), expanding the event-driven game price radar into a multi-store price comparator with interactive Telegram commands and production delivery hardening, strictly compliant with the SpawnOps Project Constitution v1.1.1."

## Clarifications

### Session 2026-11-30

- Q: How should on-demand comparison cache-miss fulfillment interact with Constitution Principle I's prohibition on direct synchronous service-to-service HTTP coupling? → A: Formally amend Constitution Principle I (`v1.1.1 -> v1.2.0`) to allow a bounded, authenticated, read-only synchronous search call strictly for on-demand comparison cache misses (with 4-second per-storefront timeouts and partial-result degradation), while preserving 100% asynchronous event-driven decoupling for all scheduled price ingestion and alert pipelines.
- Q: What access control and abuse-protection model should govern on-demand multi-store price comparison? → A: Publicly accessible read-only comparison protected by per-caller rate limiting in addition to the 20-minute normalized query cache, preventing cache-busting bursts from exhausting upstream storefront limits or serverless quotas.
- Q: How many matching offers per storefront (per currency) should on-demand comparison return, cache, and display in Telegram? → A: Up to 5 offers per storefront per currency in comparison results and cache; Telegram summary displays the top 5 ranked offers per currency.
- Q: What default per-caller rate limit should apply to public on-demand price comparison, and should it cover all requests or only cache misses? → A: 10 requests per minute per caller across all comparison requests, returning HTTP 429 with a `Retry-After` header when exceeded.
- Q: How should `/watch <storefront> <external_id> <currency> <target_price_cents>` resolve `store_url` and game title when neither is passed as an argument? → A: Resolve `store_url` and title from recent comparison cache when available; otherwise derive canonical allowlisted HTTPS `store_url` from `(storefront, external_id)` and fall back to `<storefront>:<external_id>` for the title.
- Q: Should cross-store best-price context in triggered alerts require a freshness window for competing storefront snapshots? → A: Yes — consider only the latest `available` snapshot per competing active listing collected within the last 24 hours, and include its `collected_at` timestamp in the alert context.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - On-Demand Multi-Store Price Comparison with Currency Isolation (Priority: P1)

A consumer or operator searches for a video game by title (optionally filtering by currency `BRL` or `USD`) to compare live prices across all enabled digital storefronts (Steam, GOG, Nuuvem, and Epic Games Store) in a single request. The system checks a short-lived comparison cache (20-minute TTL) first; on a cache miss, it queries all enabled storefronts in parallel with a 4-second per-store timeout, returning partial results cleanly if one or more storefronts time out or rate-limit. Returned offers are strictly grouped by ISO 4217 currency (`BRL` separately from `USD`, with zero cross-currency conversion or mixing), ranked from lowest final price to highest in exact minor currency units (cents), and enriched with watchlist status indicating whether each offer is already tracked and whether it beats the listing's recorded all-time historical low.

**Why this priority**: Expanding SpawnOps from a passive watchlist radar into an active multi-store price comparator is the core user-facing value of Phase 2 and provides the underlying comparison capability used by interactive chat commands.

**Independent Test**: Can be fully tested by executing a game title search across all four storefronts (including one simulated storefront timeout), verifying that healthy storefronts return currency-isolated, price-ranked offers in integer cents with tracked/historical-low flags, that partial-failure metadata identifies the timed-out storefront, and that an identical repeat query within 20 minutes is served from cache without re-querying upstream storefronts.

**Acceptance Scenarios**:

1. **Given** a game available on Steam, GOG, Nuuvem (`BRL`), and Epic Games Store with no cached comparison result, **When** a user searches for the game without a currency filter, **Then** the system queries all enabled storefronts in parallel, caches the normalized result for 20 minutes, and returns offers strictly grouped by currency (`BRL` group and `USD` group), each ranked from lowest `final_price_cents` to highest.
2. **Given** a game search where Epic Games Store exceeds the 4-second per-store timeout or responds with rate throttling, **When** the search executes, **Then** the system still returns valid ranked offers from Steam, GOG, and Nuuvem within the response budget and explicitly reports the degraded storefront status without failing the entire comparison.
3. **Given** an identical normalized game search submitted again within 20 minutes of a previous search, **When** the user repeats the query, **Then** the system serves the cached comparison result without querying external storefronts and reflects current tracked/historical-low status accurately.
4. **Given** a tracked listing in `BRL` with a recorded all-time historical low of 10000 cents, **When** a multi-store comparison returns that same `(storefront, product_id, currency)` offer at 8500 cents, **Then** the offer is flagged as both `is_tracked = true` and `beats_historical_low = true`, while an untracked offer on another storefront is flagged `is_tracked = false` and `beats_historical_low = false`.

---

### User Story 2 - Expanded Storefront Coverage & Cross-Store Alert Context (Priority: P2)

An operator registers and monitors games across four supported digital storefronts — Steam, GOG, Nuuvem (`BRL`), and Epic Games Store — in both scheduled price collection and on-demand comparison. Whenever a qualifying deal alert triggers for a monitored game that also has active tracked listings on other storefronts in the same currency, the alert includes cross-store best-price context showing how the alerting offer compares against the cheapest competing active listing in that same currency (never mixing currencies).

**Why this priority**: Adding Nuuvem and Epic Games Store unlocks key Brazilian and global PC game pricing sources, and enriching alerts with same-currency cross-store context prevents users from buying a "deal" that is still more expensive than another tracked storefront.

**Independent Test**: Can be fully tested by registering a game with active `BRL` listings on Steam, Nuuvem, and Epic Games Store (plus a `USD` listing on GOG), running scheduled price collection across all four storefronts, triggering a deal alert on one `BRL` listing, and verifying that the generated alert includes the best competing `BRL` storefront price while excluding the `USD` listing from the comparison.

**Acceptance Scenarios**:

1. **Given** active tracked listings across Steam, GOG, Nuuvem (`BRL`), and Epic Games Store, **When** a scheduled collection cycle runs, **Then** all four storefronts are queried within their respective concurrency and rate limits and record exact integer-cent snapshots with ISO 4217 currency codes.
2. **Given** a monitored game with an active Steam `BRL` listing at 7990 cents and an active Nuuvem `BRL` listing at 6990 cents, **When** a qualifying deal alert triggers for the Steam `BRL` listing, **Then** the alert payload includes cross-store context identifying Nuuvem as having a lower active `BRL` price (6990 cents) with its direct storefront link.
3. **Given** a monitored game with an active Steam `BRL` listing at 7990 cents and an active GOG `USD` listing at 1500 cents (no other `BRL` listings), **When** a deal alert triggers for the Steam `BRL` listing, **Then** the cross-store context does not compare against the `USD` listing and strictly respects currency isolation.

---

### User Story 3 - Interactive Telegram Price Lookup & Watchlist Registration (Priority: P3)

The authorized chat owner interacts with SpawnOps directly in Telegram using chat commands to compare prices on demand (`/price <game>` or Portuguese alias `/preco <game>`) and to add or activate watchlist entries (`/watch <storefront> <external_id> <currency> <target_price_cents>`). All incoming interactive commands are strictly restricted to the configured owner chat identifier so unauthorized users cannot query internal operations or modify the catalog.

**Why this priority**: Interactive Telegram commands eliminate the need to manually call APIs when checking a game's price or adding a new watchlist entry, making SpawnOps immediately usable from mobile or desktop chat.

**Independent Test**: Can be fully tested by sending `/price`, `/preco`, and `/watch` commands from the configured owner chat ID (verifying ranked currency-grouped comparison replies and confirmed catalog registration) and sending the same commands from an unauthorized chat ID (verifying zero state changes and zero data exposure).

**Acceptance Scenarios**:

1. **Given** the configured owner sends `/price Cyberpunk 2077` or `/preco Cyberpunk 2077` in Telegram, **When** the command is processed, **Then** the bot replies in chat with a clean, formatted summary grouped by currency (`BRL` and `USD`), listing ranked offers with storefront name, final price, discount percentage, tracked/historical-low indicators, and direct storefront links.
2. **Given** the configured owner sends `/watch nuuvem cyberpunk-2077 BRL 7500` in Telegram, **When** the command is processed, **Then** the system registers or activates the game and storefront listing with the specified target price (7500 cents in `BRL`) and replies in chat confirming the registration details.
3. **Given** an unauthorized Telegram user or group chat sends `/price` or `/watch`, **When** the message is received, **Then** the system strictly ignores the command, performs no catalog mutations, and leaks no internal information.
4. **Given** the configured owner sends a malformed `/watch` command (e.g., invalid storefront, non-integer target price, or unsupported currency), **When** the command is processed, **Then** the bot replies with a concise usage hint without mutating the catalog.

---

### User Story 4 - Delivery Retry Backoff, Storefront URL Allowlist & Operational Governance (Priority: P4)

Outbound alert delivery is hardened for production reliability: failed channel deliveries back off exponentially (`5m -> 30m -> 2h -> 6h`) up to a configurable maximum attempt limit (default `5`), preventing persistently failing alerts from blocking newer alerts, and transition to a terminal `dead_letter` status once attempts are exhausted. Telegram outbound notifications verify explicit transport success and positive platform acknowledgment (`ok = true`) before marking an alert as delivered. Listing creation and updates validate storefront URLs against an explicit per-storefront domain allowlist (`store.steampowered.com`, `www.gog.com`, `www.nuuvem.com`, `store.epicgames.com`). Additionally, deployable service artifact storage automatically retains only the 3 most recent versions per service to remain permanently within zero-cost storage quotas, and all public and operational endpoints remain synchronized with the published API contract.

**Why this priority**: Hardening retry behavior, Telegram acknowledgment verification, URL validation, and image storage retention closes all deferred Phase 1 operational risks before sustained multi-store production use.

**Independent Test**: Can be fully tested by (a) simulating consecutive delivery failures on one alert while a newer alert is queued, verifying exponential backoff timing, non-blocking delivery of the newer alert, and transition to `dead_letter` after 5 failed attempts; (b) simulating a Telegram response with HTTP 200 and `ok: false` or HTTP 4xx/5xx and verifying the delivery is not marked `delivered`; and (c) submitting listing create/update requests with mismatched or untrusted domains and verifying rejection.

**Acceptance Scenarios**:

1. **Given** an outbound alert delivery that fails on attempt 1, **When** the failure is recorded, **Then** its next eligible retry time is scheduled 5 minutes later (followed by 30 minutes after attempt 2, 2 hours after attempt 3, and 6 hours after attempt 4), and pending delivery polling skips it until its retry window arrives so newer alerts are dispatched without delay.
2. **Given** an outbound alert delivery that fails on its 5th attempt (`attempt_count >= max_attempts`), **When** the failure is recorded, **Then** its delivery status transitions to `dead_letter` and it is no longer returned in pending delivery polls.
3. **Given** a Telegram notification send returns a non-success status or a response body where `ok` is not `true`, **When** the delivery result is evaluated, **Then** the delivery is recorded as failed (preserving the error detail and scheduling retry backoff) and is never marked `delivered`.
4. **Given** an operator submits a listing creation or update with `storefront = "nuuvem"` and `store_url = "https://malicious.example.com/game"`, **When** the request is validated, **Then** the system rejects the request with a validation error without mutating catalog state.
5. **Given** a service accumulates more than 3 published container image versions, **When** automated artifact retention runs, **Then** only the 3 most recent versions per service are retained and older versions are pruned to stay within free-tier storage limits.

---

### Edge Cases

- **All Storefronts Time Out or Fail During Search**: If every enabled storefront times out (>4 seconds) or returns an error during an on-demand comparison, the system MUST return an empty currency-grouped result with per-storefront failure statuses and MUST NOT cache the all-failed response for 20 minutes.
- **Partial Failure Caching**: If at least one storefront succeeds while another times out, the system returns partial results with explicit degraded-storefront indicators; partial results MUST NOT overwrite or poison a full cache entry for the full 20-minute TTL (either skip caching partial results or use a much shorter degradation policy, documented in Assumptions).
- **Empty or Whitespace-Only Search Query**: Searching with an empty, whitespace-only, or excessively long query (e.g., >120 characters) MUST be rejected with a clear validation error before touching cache or external storefronts.
- **Comparison Abuse / Per-Caller Rate Limit Exceeded**: If a single caller submits rapid bursts of unique uncached comparison queries exceeding the per-caller rate limit, the system MUST reject excess requests with a rate-limit response without invoking external storefronts or degrading service for other callers.
- **Currency-Specific Storefront Availability**: When a user explicitly requests `currency=USD` and a storefront only serves `BRL` (such as Nuuvem), that storefront MUST be skipped cleanly without reporting an error or returning `BRL` offers inside the `USD` response.
- **Identical Normalized Queries**: Queries differing only by leading/trailing whitespace, repeated internal spaces, or letter casing (e.g., `"  Hollow  Knight "` vs `"hollow knight"`) MUST normalize to the same cache key so redundant upstream storefront requests are avoided.
- **Duplicate `/watch` Registration**: If the owner invokes `/watch` for a `(storefront, external_id, currency)` listing that already exists, the system MUST reactivate/update its target price idempotently rather than creating a duplicate listing or failing ungracefully.
- **Cross-Store Alert Context with Unavailable, Paused, or Stale Competing Listings**: Paused listings, listings whose latest price snapshot is `unavailable`/`delisted`, and snapshots older than 24 hours MUST be excluded from cross-store best-price comparisons in alert payloads.
- **URL Allowlist Normalization**: Listing URL validation MUST enforce HTTPS (`https://`) and exact host matching against the per-storefront allowlist (rejecting spoofed subdomains like `store.steampowered.com.evil.com`, HTTP downgrade URLs, or cross-storefront URLs such as a GOG URL on a Steam listing).
- **Head-of-Line Blocking Under Delivery Outage**: If 20+ older alerts are failing on one channel and entering retry backoff, newly generated alerts MUST still be prioritized and delivered on the next dispatch cycle without waiting for older alerts to exhaust all 5 attempts.

## Requirements *(mandatory)*

### Functional Requirements

#### Multi-Store Collection & On-Demand Search

- **FR-001**: The system MUST support four digital storefronts for both scheduled price monitoring and on-demand catalog search: Steam, GOG, Nuuvem (`BRL`), and Epic Games Store.
- **FR-002**: Every storefront integration MUST enforce per-host request timeouts, explicit identification headers, bounded worker concurrency, and per-domain rate limiting so high-volume or slow storefront responses cannot exhaust resources or block other storefronts.
- **FR-003**: On-demand catalog search MUST fan out across all enabled storefronts applicable to the requested currency in parallel with a 4-second per-storefront timeout.
- **FR-004**: If one or more storefronts time out, fail, or return rate-throttling responses during an on-demand search, the system MUST return partial results from healthy storefronts alongside per-storefront status indicators rather than failing the entire search.
- **FR-005**: On an on-demand comparison cache miss, the comparison service MUST invoke the storefront search capability via a bounded, authenticated, read-only synchronous query (4-second per-storefront timeout with partial-result fallback), while scheduled price collection and alert ingestion MUST remain 100% asynchronous and decoupled (governed by a formal Constitution Principle I amendment from `v1.1.1` to `v1.2.0`).

#### Multi-Store Price Comparison, Caching & Cross-Store Intelligence

- **FR-006**: The system MUST provide a publicly accessible on-demand multi-store price comparison capability accepting a game search query and an optional ISO 4217 currency filter (`BRL` or `USD`), protected by a configurable per-caller rate limit defaulting to 10 requests per minute across all comparison requests (returning HTTP 429 with `Retry-After` when exceeded) in addition to the 20-minute normalized query cache.
- **FR-007**: Normalized comparison results MUST be cached for 20 minutes per normalized `(query, currency)` key to protect upstream storefronts and remain within serverless compute and database free tiers.
- **FR-008**: All comparison results MUST strictly isolate currencies in exact integer minor units (`base_price_cents`, `final_price_cents`, `discount_percent`); `BRL` and `USD` offers MUST NEVER be mixed, aggregated, or converted across currencies.
- **FR-009**: Within each currency group, comparison results MUST retain at most 5 matching offers per storefront per currency (both in responses and cache) and rank offers from lowest `final_price_cents` to highest (with deterministic tie-breaking by higher `discount_percent` and then storefront name).
- **FR-010**: Each comparison offer MUST indicate whether its `(storefront, external_id, currency)` is already tracked in the catalog (`is_tracked`) and, when tracked with prior valid price history, whether the current offer strictly beats the recorded all-time historical low (`beats_historical_low`).
- **FR-011**: When a price alert triggers for a monitored game that has other active tracked listings with valid `available` snapshots collected within the last 24 hours in the same ISO 4217 currency, the alert payload MUST include cross-store best-price context (cheapest competing storefront, its `final_price_cents`, direct URL, `collected_at` timestamp, and whether the alerting listing is the overall best tracked price in that currency).

#### Interactive Telegram Bot Commands

- **FR-012**: The interactive Telegram command listener MUST strictly authorize incoming commands against the single configured owner chat identifier; commands from any other chat MUST be silently ignored without mutating state or replying with sensitive data.
- **FR-013**: The Telegram bot MUST support `/price <game>` and its Portuguese alias `/preco <game>`, invoking the multi-store price comparison capability and replying with a formatted summary grouped by currency (`BRL` / `USD`), displaying up to the top 5 ranked offers per currency (from lowest to highest price) with discount percentage, tracked/historical-low indicators, and direct storefront links.
- **FR-014**: The Telegram bot MUST support `/watch <storefront> <external_id> <currency> <target_price_cents>`, validating arguments, resolving `store_url` and game title from recent comparison cache when available (falling back to a canonical allowlisted HTTPS URL template per storefront and `<storefront>:<external_id>` as the title), registering or reactivating the game and storefront listing with authenticated operator credentials, and replying in chat with confirmation of the saved listing and target threshold.

#### Delivery Hardening, Input Validation & Operational Governance

- **FR-015**: Outbound alert delivery records MUST track `next_retry_at` and `max_attempts` (defaulting to `5`) and apply exponential retry backoff across consecutive failures: 5 minutes after attempt 1, 30 minutes after attempt 2, 2 hours after attempt 3, and 6 hours after attempt 4.
- **FR-016**: Pending alert delivery queries MUST exclude deliveries whose `next_retry_at` is in the future so retrying alerts never cause head-of-line blocking for newly generated alerts.
- **FR-017**: Once an outbound alert delivery reaches `attempt_count >= max_attempts` without succeeding, its status MUST transition to `dead_letter` and it MUST stop being retried automatically.
- **FR-018**: Outbound Telegram alert dispatches MUST explicitly verify both successful HTTP transport (2xx status) and positive API acknowledgment (`ok === true`) before reporting `delivered`; any other response MUST be recorded as a failure with the error reason and trigger retry backoff.
- **FR-019**: Catalog listing creation and update operations MUST validate `store_url` against an explicit HTTPS domain allowlist per `storefront`:
  - `steam` → `store.steampowered.com`
  - `gog` → `www.gog.com`
  - `nuuvem` → `www.nuuvem.com`
  - `epic` → `store.epicgames.com`
  Any URL failing scheme or exact host allowlist validation MUST be rejected before persistence.
- **FR-020**: Automated container artifact retention MUST keep only the 3 most recent versions per service and prune older versions so storage stays permanently within free-tier quotas (`< 500 MB`).
- **FR-021**: The published service interface contract MUST document all existing operational endpoints (including health check) and all new Phase 2 comparison, cross-store alert context, and delivery status fields with full schema parity.

### Key Entities *(include if feature involves data)*

- **Price Search Cache Entry**: Represents a short-lived cached multi-store comparison result for a normalized search query and currency scope. Conceptual attributes: normalized query key, currency scope (`BRL`, `USD`, or `ALL`), serialized currency-grouped ranked offers, per-storefront search status metadata, creation timestamp, and expiration timestamp (20 minutes from creation).
- **Comparison Offer**: Represents a single normalized storefront search result returned during on-demand comparison. Conceptual attributes: storefront identifier (`steam`, `gog`, `nuuvem`, `epic`), storefront external product identifier, game title, ISO 4217 currency code, `base_price_cents`, `final_price_cents`, `discount_percent`, direct storefront URL, `is_tracked` flag, and `beats_historical_low` flag.
- **Alert Delivery (Extended)**: Extends the Phase 1 per-channel alert delivery record with retry governance fields: `attempt_count`, `max_attempts` (default `5`), `next_retry_at` timestamp, terminal `dead_letter` status in addition to `pending`, `delivered`, and `failed`, and captured `last_error` detail (including platform error code/message when available).
- **Cross-Store Best-Price Context**: Represents optional same-currency competitive price context attached to a Price Alert when the same Tracked Game has other active, available Storefront Listings with snapshots collected within the last 24 hours in the same currency. Conceptual attributes: whether the alerting listing is the cheapest tracked storefront (`is_best_tracked_price`), cheapest competing storefront name, competing `final_price_cents`, competing direct storefront URL, and competing snapshot `collected_at` timestamp.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 95% of cached multi-store game comparisons return currency-isolated, ranked results in under 1 second, and 95% of uncached live multi-store searches complete within 5 seconds even when one storefront times out at the 4-second threshold.
- **SC-002**: 100% of multi-store comparison results and cross-store alert contexts maintain exact integer-cent arithmetic and strict ISO 4217 currency isolation (`BRL` never mixed or compared with `USD`).
- **SC-003**: Repeat searches for the same normalized game title within 20 minutes achieve a 100% cache hit rate, eliminating redundant external storefront requests during the TTL window.
- **SC-004**: 100% of authorized Telegram `/price` (`/preco`) and `/watch` commands from the configured owner chat complete with clear confirmation or ranked results, while 100% of commands from unauthorized chats are rejected/ignored with zero catalog mutations.
- **SC-005**: When up to 20 older alerts experience persistent channel delivery failure, 100% of newly generated alerts are still delivered on the next dispatch cycle without head-of-line delay, and persistently failing deliveries transition cleanly to `dead_letter` after 5 attempts following the `5m -> 30m -> 2h -> 6h` backoff schedule.
- **SC-006**: 100% of listing creation and update requests with non-HTTPS or non-allowlisted storefront URLs are rejected prior to persistence, and 100% of Telegram deliveries returning non-2xx or `ok !== true` are prevented from being falsely marked `delivered`.
- **SC-007**: Total Phase 2 recurring monthly infrastructure operating cost remains strictly under US$ 10.00/month, and container artifact storage remains permanently below the 500 MB free-tier threshold via 3-version retention.

## Out of Scope (Phase 2)

- Multi-user or public Telegram bot onboarding (commands remain strictly single-owner via configured owner chat ID).
- Automated foreign-exchange (FX) conversion or unified cross-currency ranking between `BRL` and `USD`.
- Web frontend dashboard, browser extension, or mobile application UI.
- Support for additional storefronts beyond Steam, GOG, Nuuvem, and Epic Games Store (e.g., PlayStation Store, Xbox Store, Nintendo eShop, Humble Bundle).
- Automated checkout, key purchasing, or account-linked library syncing.

## Assumptions

- **Nuuvem Currency Scope**: Nuuvem primarily targets `BRL` pricing; when a user explicitly filters a comparison to `USD`, Nuuvem is gracefully skipped without error, while Steam, GOG, and Epic Games Store support both `BRL` and `USD`.
- **Partial-Failure Cache Policy**: Comparison responses where one or more storefronts timed out or errored are returned immediately to the caller with degraded-storefront indicators, but are NOT cached for the full 20-minute TTL so subsequent requests can recover once the storefront stabilizes.
- **`/watch` URL & Game Title Resolution**: When `/watch <storefront> <external_id> <currency> <target_price_cents>` is invoked, the workflow prefers `store_url` and game title from recent comparison cache if present; otherwise it derives the canonical allowlisted HTTPS URL (`https://store.steampowered.com/app/<id>`, `https://www.gog.com/en/game/<id>`, `https://www.nuuvem.com/br-pt/item/<id>`, `https://store.epicgames.com/p/<id>`) and uses `<storefront>:<external_id>` as a fallback title (editable later by the operator).
- **Existing Workflow File Consolidation**: The interactive Telegram command listener and Telegram response-verification hardening extend the existing Phase 1 alert dispatcher workflow (`workflows/n8n/deal-alert-dispatcher.json` or a dedicated companion workflow as finalized during `/speckit-plan`).
- **Storefront Identifier Canonical Values**: Canonical storefront codes in Phase 2 are `steam`, `gog`, `nuuvem`, and `epic`.
- **Constitution Compliance & Amendment Prerequisite**: All Phase 2 technical artifacts, code, migrations, logs, and specifications remain strictly in English (Principle VI), use integer minor currency units (Principle II), maintain zero static credentials (Principle IV), and stay within the serverless `< US$ 10.00/month` FinOps ceiling (Principle III). Prior to Phase 2 implementation, Constitution Principle I will be formally amended (`v1.1.1 -> v1.2.0`) to permit the bounded, authenticated, read-only synchronous search call on comparison cache miss while keeping all scheduled ingestion and alert pipelines strictly asynchronous.
