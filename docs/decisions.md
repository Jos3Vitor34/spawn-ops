# Engineering decisions

> Português: [decisions.pt-BR.md](decisions.pt-BR.md)

The trade-offs that shaped SpawnOps, in short form. Each entry links to the full research record in
`specs/`, which has the measurements and the rejected options in detail.

The constraints behind almost every choice are in the
[project constitution](../.specify/memory/constitution.md): Go owns all storefront I/O, Python
owns the domain and persistence, prices are integer cents, nothing is always on, and the whole
system costs less than US$ 10 a month.

---

## 1. The collector reads the catalog from a GCS file, not from the API or the database

**Context.** `collector-go` needs the list of active listings at the start of each cycle, but the
catalog belongs to `analytics-py`.

**Decision.** After every catalog write, `analytics-py` exports `active-listings.json` to a
private GCS bucket, and `collector-go` reads that file.

**Rejected.**
- An HTTP call from the collector to the API: collection would then depend on the API being up
  (and warm) at 03:00.
- A read-only SQL query from Go: it would couple Go code to the Alembic schema.

**Trade-off accepted.** The collector can read a manifest that is a few seconds stale. Collection
keeps working while the API is deploying or down.
[R-001 (Phase 1)](../specs/001-game-price-radar/research.md#r-001-decoupling-active-catalog-sync-between-analytics-py-and-collector-go)

## 2. Pub/Sub push with database-enforced idempotency

**Context.** Pub/Sub delivers at least once, but a duplicate price must never duplicate history
or fire a second alert.

**Decision.** Each price carries a UUID v4 `event_id` that is generated when it is collected. One
transaction then:
- locks the listing row (`SELECT ... FOR UPDATE`);
- inserts the snapshot with `ON CONFLICT (event_id) DO NOTHING`;
- evaluates the deal rules and writes the alert and its deliveries.

A redelivery inserts nothing and is acknowledged. Push requests carry Google-signed OIDC tokens,
which are verified for signature, issuer, audience and service account. Poison messages go to a
dead-letter topic after 5 attempts.

**Rejected.**
- A Redis lock: it would add an always-on instance.
- In-memory deduplication: instances scale to zero, and several can run at once.

**Trade-off accepted.** Snapshots for the same listing are serialized by the row lock. This is
not a bottleneck at four collections a day.
[R-004 (Phase 1)](../specs/001-game-price-radar/research.md#r-004-oidc-protected-pubsub-push-idempotency--deal-engine-concurrency-analytics-py)

## 3. Integer cents end to end, with exact parsing

**Context.** `19.99 * 100` is `1998.9999999999998` in binary floating point, and discount maths
and historical lows have to be exact.

**Decision.** Prices are integer minor units everywhere: Go `int64`, Pydantic `StrictInt`,
PostgreSQL `INTEGER`, JSON integers, and string formatting in the n8n JavaScript. Decimal strings
are parsed by splitting on `.` and calling `strconv.ParseInt`, never `ParseFloat`. A mandatory
ISO 4217 `currency` goes with every price, and prices are never compared across currencies.

**Rejected.** Floats, and `NUMERIC` with conversion at the edges, which leaves rounding to each
consumer.

**Trade-off accepted.** Every adapter needs its own exact parser and tests. GOG, for example,
returns `"2499 BRL"`.
[R-002 (Phase 1)](../specs/001-game-price-radar/research.md#r-002-phase-1-storefront-adapters-steam--gog-and-exact-minor-unit-normalization)

## 4. Neon serverless PostgreSQL instead of Cloud SQL

**Context.** The system needs relational integrity (`UNIQUE`, row locks, `DISTINCT ON`) at
near-zero cost.

**Decision.** Neon PostgreSQL 16 on the free tier:
- the runtime connects through the PgBouncer pooled endpoint (`statement_cache_size=0`);
- Alembic migrations run over the direct endpoint, whose secret only the deploy identity can read.

**Rejected.** Cloud SQL: the smallest instance costs about US$ 9–15 a month because it is always
on.

**Trade-off accepted.** A cold Neon compute adds latency to the first query after idle, on top of
the Cloud Run cold start.
[R-005 (Phase 1)](../specs/001-game-price-radar/research.md#r-005-serverless-postgresql-neon-connection-pooling-from-cloud-run)

## 5. One bounded synchronous exception, added by amending the constitution

**Context.** Interactive comparison needs live prices in seconds, which an asynchronous
request/reply over Pub/Sub cannot deliver.

**Decision.** Constitution v1.2.0 allows exactly one synchronous path:
`analytics-py → GET /internal/v1/search` on `collector-go`, on cache miss only. The path:
- is read-only and authenticated with OIDC and `roles/run.invoker`;
- gives each storefront at most 4 s and returns partial results when one is slow or throttled;
- is cached for 20 minutes and rate limited per caller.

The collector accepts all ingress, but IAM allows only the scheduler and analytics service
accounts.

**Rejected.**
- A Serverless VPC Connector: about US$ 7–15 a month, above the budget.
- Pub/Sub request/reply: too slow for an interactive call.
- Scraping from Python: all storefront I/O stays in Go.

**Trade-off accepted.** A synchronous dependency exists, so it was made explicit, narrow and
documented as an amendment instead of being hidden.
[R-001 (Phase 2)](../specs/002-multistore-price-comparison/research.md#r-001-bounded-read-only-search-path-analytics-py--collector-go--cloud-run-ingressconcurrency)

## 6. The comparison cache is a PostgreSQL table

**Context.** Comparison results must survive scale-to-zero and be shared by up to five API
instances.

**Decision.** A `price_search_cache` table keyed by normalized query and currency scope, with
lazy expiry. Only results in which every storefront succeeded are cached. The `is_tracked` and
`beats_historical_low` flags are recomputed on every response, so a cache hit never shows stale
watchlist state.

**Rejected.**
- Memorystore for Redis: about US$ 35 a month, always on.
- A process-local LRU: lost on cold start and not shared between instances.
- GCS: write latency and awkward concurrency.

**Trade-off accepted.** A cache hit costs one database query (under 50 ms) instead of a memory
lookup.
[R-003 (Phase 2)](../specs/002-multistore-price-comparison/research.md#r-003-comparison-cache-storage-neon-postgresql-vs-redis--memorystore)

## 7. An in-memory rate limit keyed by the client IP that Cloud Run appends

**Context.** The public compare endpoint can trigger live storefront requests, so it must be
protected from abuse.

**Decision.** A bounded per-instance limiter allows 10 requests per 60 s per caller. It runs
before any database or collector call and answers `429` with `Retry-After`. The caller key is the
rightmost `X-Forwarded-For` entry, which Cloud Run's front end appends. The leftmost entries are
client-supplied and spoofable. IPv4 callers are keyed by address (IPv4-mapped IPv6 addresses
count as IPv4) and IPv6 callers by their `/64`, so rotating addresses inside one subscriber's
block does not mint new budgets. The limits are configurable within 1..100 requests and
10..3600 s, with no more requests than seconds (at most 1 request per second on average), so a
setting cannot switch the limit off. Both the app settings and Terraform enforce these bounds.

**Rejected.**
- Counters in PostgreSQL: an abusive burst would then hammer the database.
- Cloud Armor: it adds fixed monthly policy charges.

**Trade-off accepted.** Each instance enforces its own limit, so the effective ceiling rises with
the number of instances (at most five). Callers behind the same NAT, or in the same IPv6 `/64`,
share one budget. A dual-stack client gets one budget per address family.
[R-004 (Phase 2)](../specs/002-multistore-price-comparison/research.md#r-004-per-caller-rate-limiting-on-get-apiv1pricescompare)

## 8. Alerts freeze their cross-store context

**Context.** An alert should say whether another store is cheaper, and that statement must not
change after the fact.

**Decision.** When an alert is created, the same transaction stores the cheapest competing price
in `cross_store_context`. That price comes from the same game in the same currency, from active
listings with an `available` snapshot taken in the last 24 hours.

**Rejected.** Computing the context when alerts are read: the history would drift, and every
poll would pay for lateral joins.

**Trade-off accepted.** The context is only as fresh as the last collection of the competing
listings.
[R-005 (Phase 2)](../specs/002-multistore-price-comparison/research.md#r-005-cross-store-best-price-alert-context-fr-011)

## 9. Delivery state lives in PostgreSQL, and n8n is stateless

**Context.** n8n runs 15 minutes after each 6-hourly collection and keeps no memory between runs, and a channel
that keeps failing must not block newer alerts.

**Decision.** Each channel acknowledges its delivery back to the API. A failure schedules
`next_retry_at` with a backoff of 5 min, 30 min, 2 h and then 6 h, and the 5th failure moves the
delivery to `dead_letter`. `/alerts/pending` returns only deliveries that are due, serving
never-attempted ones first. A Telegram delivery counts as delivered only when the response is 2xx
with `ok === true` and a `message_id`. Error text is sanitized because `last_error` is publicly
readable.

**Rejected.** Retry state kept inside n8n, which is neither durable nor queryable.

**Trade-off accepted.** Delivery latency is bounded by the dispatch schedule, not by real time: a
new alert goes out about 15–20 minutes after its collection, and a retry waits for the next run,
6 hours later (the dispatch runs 4 times a day to keep Neon within its free tier).
[R-006 (Phase 2)](../specs/002-multistore-price-comparison/research.md#r-006-delivery-retry-backoff-dead_letter-terminal-status--telegram-verification-fr-015fr-018)

## 10. Storefront integration uses public JSON endpoints, and Nuuvem was dropped

**Context.** Each storefront has its own API surface, and some of them use anti-bot protection.
Nuuvem was planned as a fourth, BRL-only storefront.

**Decision.** Each storefront gets fixed upstream hosts, strict ID validation (to prevent SSRF),
disabled redirects and a 1 MiB response cap:
- Steam: `appdetails` and `storesearch`;
- GOG: the price API and `catalog.gog.com`;
- Epic: the `store.epicgames.com/graphql` endpoint, pricing only the exact `BASE_GAME` slug match.

Nuuvem first shipped behind `NUUVEM_ENABLED=false`, because `www.nuuvem.com` answers non-browser
clients with an HTML anti-bot challenge, so its JSON shape could never be verified. On 2026-12-03
it was removed from scope: the disabled adapter was dead code that could not be tested against
the real storefront, and it added `nuuvem: skipped` to every comparison response. The supported
storefronts are now `steam`, `gog` and `epic`.

**Rejected.**
- A headless browser: too heavy for a 256 MiB container, and cold starts would exceed 4 s.
- Third-party aggregators: they add API-key dependencies and lose exact per-currency prices.

**Trade-off accepted.** There is no Brazilian-only storefront in the comparison. Bringing Nuuvem
back means new research, a new spec and new code, not flipping a flag.
[R-002 (Phase 2)](../specs/002-multistore-price-comparison/research.md#r-002-storefront-integration-strategy-steam-gog-nuuvem-epic-games-store)

## 11. The n8n image is an upstream mirror with a tiered Trivy gate

**Context.** SpawnOps builds `collector-go` and `analytics-py` itself, and `deploy.yml` blocks
either image on any fixable HIGH or CRITICAL finding. n8n is different: production runs the
official `n8nio/n8n` release, re-compressed to gzip only because Cloud Run cannot import its mixed
gzip and zstd layers. SpawnOps cannot patch the Node.js and OS packages inside that image, and
official releases ship with fixable HIGH findings.

**Decision.** The operator scans the mirror before every n8n version bump. Fixable CRITICAL
findings block the upgrade, except in a documented emergency where the new release strictly
reduces exposure. Fixable HIGH findings are reported and triaged, and they do not block
when all of them come from the upstream image, the new release does not regress the vulnerability
profile of the running one, and the compensating controls still hold:
- `N8N_BLOCK_ENV_ACCESS_IN_NODE=true`, and n8n runs only the two workflows versioned in this
  repository, with no untrusted user code;
- both webhooks authenticate every request (a Google OIDC token, or the Telegram secret header
  plus the owner chat check);
- the `sa-n8n` service account can read only its 2 secrets, and n8n has its own database.

Terraform also rejects n8n images older than 3.x, because the module relies on 3.x behavior
(`N8N_WEBHOOK_URL` and the readiness check that waits for the webhooks).

Accepted baseline: 3.4.4 has 53 HIGH and 0 CRITICAL findings (scanned on 2026-12-05). The
1.123.103 image it replaced had 108 HIGH and 12 CRITICAL. This entry is updated whenever the
accepted baseline changes.

**Rejected.**
- Blocking n8n upgrades on any HIGH finding: production would stay on older, more vulnerable
  releases.
- Building n8n in CI from a custom Dockerfile: it adds CI minutes and deploy permissions on the
  `n8n` service, and still inherits the upstream packages unless n8n is rebuilt from source.

**Trade-off accepted.** The n8n service runs with known, triaged upstream HIGH findings instead of
claiming a gate that the official image cannot pass. The first-party images keep the blocking
HIGH/CRITICAL gate.
[R-006 (n8n on Cloud Run)](../specs/003-n8n-cloud-run/research.md#r-006-container-image-management-gzip-mirror-vulnerability-policy--terraform-ownership)
