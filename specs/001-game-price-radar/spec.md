# Feature Specification: SpawnOps Multi-Platform Game Price Monitoring & Historical-Low Radar (Phase 1)

**Feature Branch**: `001-game-price-radar`

**Created**: 2026-11-23

**Status**: Draft

**Input**: User description: "Create the Phase 1 functional specification (`spec.md`) for SpawnOps — a multi-platform game price monitoring and historical-low radar covering Tracked Game Catalog & Watchlist Management, Scheduled Price Collection, Price History & Deal Intelligence, Deal Queries & Outbound Notifications, and Phase 1 Out-of-Scope boundaries."

## Clarifications

### Session 2026-11-23

- Q: Which digital storefronts must have working automated price collection in Phase 1? → A: Steam and GOG (catalog model remains extensible for additional storefronts such as Nuuvem and Epic Games Store in future phases).
- Q: What access control model should separate read-only deal queries from catalog management writes in Phase 1? → A: Public read-only access for price history, active deals, and alert queries; authenticated operator-only access for catalog mutations (registering games/listings, pausing/resuming monitoring, and updating target prices).
- Q: During an ongoing promotion where a game's price stays unchanged across collection runs, should the system strictly suppress repeat alerts until the price changes or re-alert after a cooldown window? → A: Strictly suppress repeat alerts while the price remains at or above the last alerted price; re-alert only if the price drops strictly lower or rises above the trigger condition and drops again.
- Q: What should the default recurring price collection frequency be in Phase 1? → A: Every 6 hours (4 scheduled runs per day).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Catalog Management & Automated Price Snapshot Recording (Priority: P1)

An operator registers video games to monitor across supported digital storefronts (Steam and GOG in Phase 1, with an extensible catalog model for additional storefronts in future phases), associating each listing with its storefront-specific product identifier, regional currency (`BRL`, `USD`, or other ISO 4217 currency), and an optional target price threshold. The operator can list all tracked games, pause or resume monitoring for individual game-storefront listings, and update target price thresholds. On a recurring schedule, the system automatically collects current price snapshots for every active listing and records each valid snapshot into the game's price history without losing progress when a single storefront is temporarily unavailable and without creating duplicate records if the same collection event is delivered more than once.

**Why this priority**: Managing the watchlist and reliably recording accurate, deduplicated price snapshots is the foundational capability of SpawnOps. Without a maintained catalog and trustworthy historical price records, deal detection, alerting, and price-history queries cannot function.

**Independent Test**: Can be fully tested by registering a game with listings on two storefronts in distinct currencies, pausing one listing, triggering a scheduled collection cycle (including one simulated storefront failure and one duplicate collection event delivery), and verifying that only active listings are collected, healthy storefronts succeed despite isolated failures, and exactly one historical snapshot is recorded per unique collection event.

**Acceptance Scenarios**:

1. **Given** an empty catalog, **When** an operator registers a game with a Steam listing in `BRL` (with a storefront product identifier and target price of 9990 cents) and a GOG listing in `USD` (with no target price), **Then** both listings appear in the tracked catalog as active with their exact minor-unit prices and respective currencies.
2. **Given** an active tracked game listing, **When** an operator pauses monitoring for that listing, **Then** the listing remains visible in the catalog as paused and is excluded from subsequent scheduled price collection runs until resumed.
3. **Given** a catalog with multiple active listings across different storefronts, **When** a scheduled price collection runs and one storefront is temporarily unavailable or rate-throttled, **Then** the system still collects and records valid price snapshots (base price, final price, discount percentage, currency, availability status, and direct storefront link) for all remaining healthy listings.
4. **Given** a valid price snapshot associated with a unique collection event identifier, **When** the same collection event is received a second time, **Then** the system absorbs the duplicate silently and does not create a second price history record.

---

### User Story 2 - Historical-Low & Target-Price Detection with Outbound Alerts (Priority: P2)

Whenever a new valid price snapshot is recorded for a `(game, storefront, currency)` combination, the system automatically evaluates whether the snapshot qualifies as an actionable deal under three rules: an All-Time Historical Low, a Target Price Reached condition, or a Major Discount Drop. When one or more conditions are met (and not suppressed by deduplication or cooldown rules), the system generates a single consolidated price alert and delivers a formatted notification to configured messaging channels (Discord and Telegram) containing the game title, storefront, original price, final price, discount percentage, historical-low indicator, and direct storefront link. Once delivered, the alert is marked as delivered so the same event is never notified twice.

**Why this priority**: Automated deal intelligence and timely outbound notifications deliver the core value proposition of a price radar, allowing users to act on rare discounts and historical lows without manually checking storefronts.

**Independent Test**: Can be fully tested by recording a sequence of price snapshots for a tracked listing (baseline price, moderate discount, target-price drop, and new all-time historical low), verifying that alerts trigger only when business rules are satisfied, that multiple simultaneous triggers produce one consolidated notification per channel, that duplicate collection events never cause duplicate notifications, and that delivery status is recorded.

**Acceptance Scenarios**:

1. **Given** a listing in `BRL` with a prior recorded historical low of 12000 cents and a target price of 10000 cents, **When** a new snapshot arrives with a base price of 20000 cents, a final price of 9000 cents, and a 55% discount (meeting the 50% major-discount threshold), **Then** the system creates a single consolidated alert tagged with All-Time Historical Low, Target Price Reached, and Major Discount Drop, and dispatches one formatted notification per configured channel (Discord and Telegram).
2. **Given** a game tracked on the same storefront in both `BRL` (prior low 15000 cents) and `USD` (prior low 3000 cents), **When** a new `BRL` snapshot arrives at 16000 cents, **Then** the system compares it strictly against `BRL` history and does not trigger an All-Time Historical Low alert despite 16000 being compared against `USD` figures.
3. **Given** an alert has already been delivered for a specific collection event, **When** the same collection event is re-delivered, **Then** no duplicate alert is created and no second notification is sent to Discord or Telegram.
4. **Given** an ongoing promotion where a listing remains at 9000 cents across consecutive scheduled collection runs after an alert was already sent at 9000 cents, **When** the next snapshot records the same 9000 cents price, **Then** the system records the price snapshot in history but suppresses repeat alerts for the same unchanged promotional price.
5. **Given** a listing with no configured target price threshold, **When** a new snapshot arrives at a strictly lower price than all previous snapshots for that `(game, storefront, currency)`, **Then** the system still evaluates and triggers the All-Time Historical Low alert without requiring a target price.

---

### User Story 3 - Price History & Best-Deals Querying (Priority: P3)

An operator or consumer queries the system to inspect a game's complete chronological price timeline, discover current active deals across storefronts, and review previously triggered alerts. Price timelines can be inspected per storefront and currency, active deals are strictly grouped and ranked within each currency without cross-currency mixing, and alert logs clearly show why each alert fired and whether outbound notification delivery succeeded.

**Why this priority**: Querying historical price trends, active deals, and alert delivery history enables verification of deal quality, auditing of past notifications, and informed purchasing decisions beyond real-time push alerts.

**Independent Test**: Can be fully tested by seeding historical snapshots and triggered alerts across multiple games, storefronts, and currencies (`BRL` and `USD`), then executing timeline, active-deals, and alert-history queries to verify chronological accuracy, strict currency grouping, and complete alert metadata.

**Acceptance Scenarios**:

1. **Given** a game with multiple timestamped snapshots recorded across Steam and GOG in `BRL`, **When** an operator queries that game's price history, **Then** the system returns the chronological timeline including base price, final price, discount percentage, currency, availability status, and an indicator of the all-time historical low for each `(storefront, currency)` pair.
2. **Given** active discounted listings in both `BRL` and `USD`, **When** an operator queries current active deals, **Then** deals are grouped and ranked strictly within their respective currency (`BRL` separately from `USD`) with no cross-currency comparison or aggregation.
3. **Given** several triggered alerts with mixed delivery states (delivered and pending retry), **When** an operator inspects triggered alerts, **Then** each alert displays the game title, storefront, currency, triggering price details, triggered rule(s), historical-low flag, timestamp, and delivery status.

---

### Edge Cases

- **Duplicate Collection Events**: If the same collection event identifier is processed multiple times, the system MUST record at most one price snapshot and generate at most one alert, with zero duplicate outbound notifications.
- **Free-to-Play vs. 100%-Off Giveaways**:
  - A permanently free-to-play listing (`base_price_cents = 0`, `final_price_cents = 0`) MUST be recorded with `0%` discount and MUST NOT trigger Major Discount Drop or All-Time Historical Low deal alerts.
  - A temporary 100%-off giveaway (`base_price_cents > 0`, `final_price_cents = 0`) MUST be recorded with `100%` discount and MUST be evaluated normally for All-Time Historical Low, Target Price Reached, and Major Discount Drop alerts.
- **Temporary Storefront Outage, Rate Throttling, or Product Delisting**:
  - When a storefront is unreachable or throttles requests, collection for other games and storefronts MUST continue unaffected.
  - When a listing is temporarily unavailable or delisted on a storefront, the system MUST record its availability status as unavailable/delisted without treating it as a real zero-price offer (storing `0` only as a non-monetary sentinel where integer price columns are non-null), MUST NOT overwrite or corrupt prior historical-low records, and MUST NOT trigger false price-drop alerts.
- **Price Increase Immediately After a Drop**: When a promotion ends and the final price rises back above a previously alerted price, the system MUST record the new higher price snapshot normally, MUST NOT fire any deal alert, and MUST clear the active-promotion suppression state so that a subsequent future drop to that price can trigger a new alert.
- **First-Ever Snapshot for a New Listing**: The very first valid snapshot recorded for a `(game, storefront, currency)` listing establishes the initial historical baseline. It MUST NOT trigger an All-Time Historical Low alert (because no prior price exists to beat), though it MUST still evaluate Target Price Reached and Major Discount Drop conditions.
- **Missing Target Price Threshold**: When a listing has no target price configured, the Target Price Reached rule MUST be skipped cleanly while All-Time Historical Low and Major Discount Drop rules continue to operate normally.
- **Invalid or Inconsistent Pricing Data**: Snapshots with negative prices, a final price higher than the base price, a missing or unrecognized ISO 4217 currency code, or a missing collection event identifier MUST be rejected without mutating price history or firing alerts.
- **Outbound Notification Channel Failure**: If one configured notification channel (e.g., Telegram) is temporarily unreachable while another (e.g., Discord) succeeds, the successful channel MUST be marked delivered so it is not re-notified, while the failed channel remains eligible for retry.

## Requirements *(mandatory)*

### Functional Requirements

#### Catalog & Watchlist Management

- **FR-001**: The system MUST allow operators to register a tracked game with a canonical title and associate it with one or more storefront listings.
- **FR-002**: Each storefront listing MUST store a storefront name (Phase 1 automated collection supports Steam and GOG, with the catalog model extensible to additional storefronts), a storefront-specific product identifier, a direct storefront URL, a mandatory ISO 4217 currency code (e.g., `BRL`, `USD`), an active/paused monitoring status, and an optional target price threshold expressed in integer minor currency units (cents).
- **FR-003**: The system MUST prevent duplicate registration of the same `(storefront, storefront product identifier, currency)` combination while allowing the same game to be tracked across multiple storefronts and multiple currencies.
- **FR-004**: Operators MUST be able to list tracked games and their associated storefront listings, filter by active/paused status or storefront, pause or resume monitoring on any listing, and create, update, or clear a listing's target price threshold.
- **FR-004a**: All catalog mutation operations (registering games or listings, pausing/resuming monitoring, and setting or clearing target price thresholds) MUST require operator authentication, whereas read-only queries (listing tracked games, price history timelines, active deals, and triggered alerts) MUST be publicly accessible without user accounts.

#### Scheduled Price Collection & Data Integrity

- **FR-005**: On a recurring schedule defaulting to every 6 hours (4 runs per day), the system MUST collect current pricing snapshots for all active storefront listings and skip paused listings.
- **FR-006**: Every collected price snapshot MUST capture: a globally unique collection event identifier, the associated storefront listing, the collection timestamp, `base_price_cents` (integer minor units), `final_price_cents` (integer minor units), discount percentage (integer 0–100), ISO 4217 `currency`, availability status (`available`, `unavailable`, or `delisted`), and direct storefront URL.
- **FR-007**: All monetary values across catalog thresholds, price snapshots, deal evaluations, queries, and notifications MUST be represented and calculated exclusively in exact integer minor currency units (cents), with zero floating-point rounding discrepancies.
- **FR-008**: Transient errors, timeouts, unavailability, or rate throttling affecting one game or storefront during a scheduled collection run MUST NOT abort or block price collection for the remaining active listings.
- **FR-009**: The system MUST enforce end-to-end event deduplication using the globally unique collection event identifier so that repeated deliveries of the same collection event never produce duplicate price snapshots or duplicate alerts.
- **FR-010**: The system MUST reject invalid snapshots—including negative prices, `final_price_cents > base_price_cents`, missing or invalid ISO 4217 currency codes, or missing event identifiers—before recording history or evaluating deals.

#### Price History, Currency Isolation & Deal Intelligence

- **FR-011**: The system MUST strictly isolate all price comparisons, historical-low calculations, active-deal rankings, and aggregations by ISO 4217 `currency`; cross-currency comparisons without isolation are prohibited.
- **FR-012**: Whenever a valid `available` price snapshot is recorded for a `(game, storefront, currency)` listing, the system MUST evaluate three deal conditions:
  - **All-Time Historical Low**: At least one prior valid `available` snapshot exists for that `(game, storefront, currency)`, `base_price_cents > 0`, and the new `final_price_cents` is strictly lower than the minimum previously recorded `final_price_cents`.
  - **Target Price Reached**: A target price threshold is configured for the listing and `final_price_cents <= target_price_cents`.
  - **Major Discount Drop**: `base_price_cents > 0` and the discount percentage is greater than or equal to the configured significant-discount threshold (default: 50%).
- **FR-013**: When a single price snapshot satisfies more than one deal condition simultaneously, the system MUST emit a single consolidated price alert listing all satisfied conditions rather than multiple separate alerts.
- **FR-014**: The system MUST apply strict state-change alert suppression so that consecutive snapshots at the same or higher price during an ongoing promotion never re-trigger repeated alerts for the same listing. A new alert for the same listing MUST trigger only when: (a) the new `final_price_cents` drops strictly lower than the last alerted price, or (b) the price first rises above all active trigger conditions (ending the promotion) and subsequently drops again to satisfy a deal condition.

#### Deal Queries & Outbound Notifications

- **FR-015**: Operators MUST be able to query a game's chronological price history timeline, filterable by storefront and currency, including base price, final price, discount percentage, currency, availability status, and historical-low marker.
- **FR-016**: Operators MUST be able to query current active deals across storefronts, strictly grouped and ranked within each currency (e.g., `BRL` deals separated from `USD` deals).
- **FR-017**: Operators MUST be able to inspect triggered price alerts, including the game title, storefront, currency, base and final prices, discount percentage, triggered condition(s), historical-low indicator, creation timestamp, and per-channel delivery status.
- **FR-018**: Whenever a new price alert is created, the system MUST deliver a formatted notification to all configured outbound messaging channels (Discord and Telegram) containing: game title, storefront name, original price (formatted with currency symbol/code), final price, discount percentage, historical-low indicator, triggered reason(s), and direct storefront link.
- **FR-019**: The system MUST track delivery status independently per alert and notification channel, marking each channel as delivered upon confirmation so the same alert is never delivered twice to the same channel while allowing failed channels to be retried safely.

### Key Entities *(include if feature involves data)*

- **Tracked Game**: Represents a distinct video game monitored in the catalog. Conceptual attributes: unique game identifier, canonical title, creation timestamp, and active status. Relationship: has one or more **Storefront Listings**.
- **Storefront Listing**: Represents a specific Tracked Game as sold on a particular digital storefront in a specific regional currency. Conceptual attributes: unique listing identifier, reference to Tracked Game, storefront name, storefront product identifier, direct storefront URL, ISO 4217 currency code, monitoring status (`active` or `paused`), optional target price threshold in minor currency units (cents), and last known availability status. Relationships: belongs to one **Tracked Game**; has zero or more **Price Snapshots** and zero or more **Price Alerts**.
- **Price Snapshot**: Represents a single immutable, timestamped price observation collected for a Storefront Listing. Conceptual attributes: globally unique collection event identifier, reference to Storefront Listing, collected-at timestamp, base price in minor currency units (cents), final price in minor currency units (cents), discount percentage (0–100), ISO 4217 currency code, availability status (`available`, `unavailable`, `delisted`), and direct storefront URL observed at collection time. Relationships: belongs to one **Storefront Listing**; may trigger zero or one consolidated **Price Alert**.
- **Price Alert**: Represents an actionable deal notification generated from a qualifying Price Snapshot. Conceptual attributes: unique alert identifier, reference to triggering Price Snapshot, reference to Storefront Listing, list of triggered deal conditions (`all_time_low`, `target_price_reached`, `major_discount_drop`), historical-low boolean indicator, captured display summary (game title, storefront, currency, base price in cents, final price in cents, discount percentage, storefront URL), alert creation timestamp, and per-channel delivery records (channel name such as Discord or Telegram, delivery status such as `pending`, `delivered`, or `failed`, and delivered-at timestamp). Relationships: belongs to one **Storefront Listing** and one **Price Snapshot**.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: An operator can register a new game with multi-storefront listings and configure target price thresholds in under 1 minute, with 100% of active listings picked up on the next scheduled collection cycle.
- **SC-002**: During scheduled collection runs where one storefront experiences complete outage or throttling, 100% of active listings on remaining healthy storefronts still complete price collection within the scheduled cycle.
- **SC-003**: 100% of stored prices, discount calculations, historical-low evaluations, and displayed alert prices match exact minor-unit (cent) arithmetic with zero floating-point rounding errors and zero cross-currency comparison leaks.
- **SC-004**: Under simulated duplicate delivery of collection events (e.g., 2x–5x redelivery of the same event), 0% duplicate price snapshots are recorded and 0% duplicate notifications are sent to Discord or Telegram.
- **SC-005**: 95% of qualifying price drops (All-Time Historical Low, Target Price Reached, or Major Discount Drop) result in formatted outbound notifications delivered to configured Discord and Telegram channels within 30 minutes of price collection (aligned with the 30-minute FinOps-compliant n8n polling cadence and rate-limited per-item dispatch).
- **SC-006**: 100% of consecutive unchanged-price snapshots during an ongoing promotion are suppressed from re-notifying, eliminating alert spam while still preserving complete chronological price history.
- **SC-007**: Operators querying a game's price timeline, current active deals (grouped by currency), or alert history receive accurate, complete results in under 2 seconds for a catalog of up to 1,000 tracked listings and 100,000 historical snapshots.

## Out of Scope (Phase 1)

- End-user self-service account registration, login flows, and multi-tenant user profiles.
- Interactive web frontend dashboard or mobile application UI.
- Automated currency conversion or live foreign-exchange (FX) rate normalization between currencies.
- Automated cart additions, checkout, or game purchasing on behalf of users.

## Assumptions

- **Operator-Managed Catalog & Public Read Access**: In Phase 1, catalog mutations (registration, pausing/resuming, and threshold configuration) require operator authentication, while read-only deal, history, and alert queries are publicly accessible without end-user accounts.
- **Default Major-Discount Threshold**: Unless overridden by configuration, the significant-discount threshold for Major Discount Drop alerts defaults to `50%`.
- **Strict State-Change Alert Suppression**: Repeat alerts are strictly suppressed while an active promotion remains at or above the last alerted price; no time-based re-alerting occurs during an unchanged promotion.
- **First-Snapshot Baseline**: The first valid `available` snapshot for a new `(game, storefront, currency)` listing establishes the baseline price and does not trigger an All-Time Historical Low alert, preventing false "historical low" notifications immediately upon onboarding a game.
- **Initial Storefronts & Currencies**: Phase 1 implements automated price collection for Steam and GOG across regional currencies `BRL` and `USD`, while keeping the catalog model extensible to additional storefronts (such as Nuuvem and Epic Games Store) and any valid ISO 4217 currency in future phases.
- **Collection Cadence**: Scheduled price collection defaults to every 6 hours (4 cycles per day) in Phase 1, balancing timely detection of daily deals and flash sales against operational cost and external storefront rate limits.
- **Outbound Notification Channels**: Discord and Telegram are the configured Phase 1 outbound notification channels, with credentials/webhooks managed outside this functional specification.
