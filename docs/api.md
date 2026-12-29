# API reference and multi-store comparison

> Português: [api.pt-BR.md](api.pt-BR.md)

The live interactive docs are at [`/docs`](https://analytics-py-eckzrbtrta-uc.a.run.app/docs).

![GET /api/v1/deals executed in the live Swagger UI](assets/swagger-deals.png)

<sub>`GET /api/v1/deals` on the live API (2026-12-02): deals grouped by currency, every price in
integer cents.</sub>

## API endpoints

`analytics-py` ([OpenAPI contract](../specs/002-multistore-price-comparison/contracts/analytics-api.openapi.yaml)):

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` | `/health` | public | Liveness and readiness (use this path on the public Cloud Run URL) |
| `GET` | `/healthz` | public | Same probe, kept for compatibility; the Google Front End answers it with a 404 on public Cloud Run URLs |
| `GET` | `/api/v1/games` | public | List tracked games and listings |
| `POST` | `/api/v1/games` | operator | Register a game with optional listings (`store_url` must pass the allowlist) |
| `POST` | `/api/v1/games/{game_id}/listings` | operator | Add a storefront listing (`store_url` must pass the allowlist) |
| `POST` | `/api/v1/catalog/watch` | operator | Idempotent create or update of a listing with a target price (`201` created, `200` updated); used by `/watch` |
| `GET` | `/api/v1/prices/compare` | public, rate limited | Multi-store comparison: `q` (1–120 chars), optional `currency` (`BRL`/`USD`); `429` with `Retry-After` when over the limit |
| `PATCH` | `/api/v1/listings/{listing_id}` | operator | Pause/resume a listing or update/clear its target price |
| `GET` | `/api/v1/games/{game_id}/history` | public | Chronological price history |
| `GET` | `/api/v1/deals` | public | Current deals grouped and ranked by currency |
| `GET` | `/api/v1/alerts` | public | Alerts with `cross_store_context` and per-channel delivery status (optional `currency`, `limit` ≤ 100) |
| `GET` | `/api/v1/alerts/pending` | public | Dispatchable deliveries for n8n, oldest first (`limit` ≤ 100, default 20); skips deliveries in backoff or `dead_letter` |
| `POST` | `/api/v1/alerts/{alert_id}/deliveries/{channel}` | operator | n8n delivery ack (`delivered` / `failed` + sanitized `error_message`); drives the retry backoff |
| `POST` | `/internal/pubsub/price-collected` | Google OIDC | Pub/Sub push endpoint (signature, issuer, audience and SA email verified) |

"operator" means `Authorization: Bearer <OPERATOR_API_TOKEN>`, compared in constant time.

Every response carries `Strict-Transport-Security`, `X-Content-Type-Options`, `X-Frame-Options`,
`Referrer-Policy` and a `Content-Security-Policy`. The policy denies everything on API responses;
`/docs` and `/redoc` may load only the CDN assets that they use.

**Store URL allowlist (FR-019).** Every `store_url` written to the catalog must be `https` on the
exact host of its storefront, with a product path and without userinfo or an explicit port:
`steam` → `store.steampowered.com`, `gog` → `www.gog.com`, `epic` → `store.epicgames.com`.
HTTP downgrades, spoofed hosts (`store.steampowered.com.evil.com`) and another storefront's host
are rejected with `422` before anything is written.

**Historical lows ([data-model §4.D](../specs/002-multistore-price-comparison/data-model.md)).**
`is_historical_low` means the same in `/deals`, `/history` and alerts: it is `true` only when the
price is discounted, equals or beats the listing's lowest available price in that currency, and a
higher price was seen before. A listing's first snapshot is never a historical low. The
`all_time_low` alert rule stays strict (below the previous low). The flags agree when a snapshot
is evaluated; an alert keeps the flag it was created with, while `/history` re-evaluates every
past snapshot against the listing's full history, so an older low stops being flagged once a
lower price appears.

**Delivery retries (FR-015–FR-017).** A `failed` ack schedules the next attempt in
`next_retry_at`: 5 minutes after attempt 1, 30 minutes after attempt 2, 2 hours after attempt 3
and 6 hours after attempt 4. The 5th failure (`max_attempts`, default 5) moves the delivery to the
terminal `dead_letter` status. Acks on a `delivered` or `dead_letter` delivery are idempotent
no-ops. `/alerts/pending` never returns a delivery that is backing off or dead-lettered, and it
serves alerts with never-attempted deliveries before retries (then oldest first), so
persistently failing alerts never block newer ones.

`collector-go` ([internal contract](../specs/002-multistore-price-comparison/contracts/collector-internal.openapi.yaml)):
`GET /healthz`, `POST /internal/collect` (single-flight: `409` while a cycle runs) and
`GET /internal/v1/search`. In production the collector accepts all ingress, so `analytics-py`
can reach it without a VPC connector, and requires `roles/run.invoker`, which only the Cloud
Scheduler and `analytics-py` service accounts hold (never `allUsers`). The GitHub deploy service
account can also invoke it, because its `roles/run.developer` (needed to roll out revisions)
includes the invoke permission.

## Multi-store price comparison

`GET /api/v1/prices/compare?q=hollow%20knight` searches Steam, GOG and Epic Games Store in
parallel and returns up to 5 offers per storefront per currency, grouped strictly by currency
(`BRL` and `USD` are never mixed or converted). Each offer says whether the listing is already
tracked and whether it beats that listing's historical low.

- **Ranking.** `collector-go` and `analytics-py` rank each currency group the same way
  ([data-model §4.C](../specs/002-multistore-price-comparison/data-model.md)). Titles and the
  query are lowercased and split on every non-alphanumeric character; an exact title comes
  first, then a title that starts with the query or contains all its words, then one that
  contains some of them, then the rest. Within each group, paid offers (including 100%-off
  giveaways) come before free-to-play items, then the lowest final price, the biggest discount,
  storefront and ID. A free add-on such as REDmod therefore never outranks Cyberpunk 2077, while a
  search for "REDmod" still lists it first. GOG search only returns games and packs, and Epic
  search only base games, editions and bundles.

- **Caching.** A complete result is cached for 20 minutes per normalized query and currency
  filter (`  Hollow   KNIGHT ` and `hollow knight` share an entry). A result with a failed
  storefront is returned but never cached.
- **Degraded storefronts.** `storefront_statuses` reports `ok`, `timeout`, `rate_limited`,
  `error` or `skipped` per storefront and currency; `partial_failure` is `true` when any
  storefront failed.
- **Rate limit.** 10 requests per caller per 60 seconds by default
  (`COMPARE_RATE_LIMIT_REQUESTS`, 1..100, and `COMPARE_RATE_LIMIT_WINDOW_SECONDS`, 10..3600, with
  no more requests than seconds); over the limit the API answers `429` with `Retry-After`. IPv6
  callers share one budget per `/64`.
- **Epic Games Store** is searched through `store.epicgames.com/graphql`.
