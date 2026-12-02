# Architecture, data invariants, FinOps and security

> Português: [architecture.pt-BR.md](architecture.pt-BR.md)

The diagram is in the [README](../README.md#architecture). This page explains the boundaries and guarantees behind it.

## Data flow

```text
Cloud Scheduler (0 */6 * * *, OIDC)
  └─► POST /internal/collect ──► collector-go (Cloud Run, min=0, max=2, concurrency=8)
                                    │ reads active-listings.json from GCS (R-001)
                                    │ rate-limited HTTP: Steam (2s), GOG (500ms), Epic (1s), Nuuvem (1s, opt-in)
                                    ▼ publishes PriceCollectedEvent
                         Pub/Sub: raw-game-prices (DLQ: raw-game-prices-dlq, max 5 attempts)
                                    │ OIDC push → POST /internal/pubsub/price-collected
                                    ▼
                         analytics-py (Cloud Run, min=0)
                                    ├─► Neon serverless PostgreSQL 16
                                    ├─► GCS active-listings.json (exported after catalog writes)
                                    ├─◄ n8n polls pending alerts every 30 min ──► Discord & Telegram
                                    ├─◄ n8n Telegram bot: /price, /preco, /watch (owner chat only)
                                    └─► GET /internal/v1/search on collector-go (cache miss only, OIDC)
```

## Polyglot boundaries

| Component | Path | Responsibility |
| --- | --- | --- |
| `collector-go` | `services/collector-go/` | All storefront HTTP I/O: scheduled collection (a bounded worker pool per storefront, per-domain rate limiters, exponential backoff with full jitter) and the read-only on-demand search `GET /internal/v1/search` (4 s per storefront, partial results on timeout or throttling). It reads the catalog from the GCS manifest and publishes to Pub/Sub. |
| `analytics-py` | `services/analytics-py/` | Domain logic, persistence, and REST APIs: FastAPI, Pydantic v2 (strict), async SQLAlchemy 2.0, Alembic. It runs the deal engine, ingests events idempotently, exports the catalog manifest, caches comparisons for 20 minutes, and serves the operator and public APIs. |
| Pub/Sub | `raw-game-prices` + `raw-game-prices-dlq` | The **only** channel for price ingestion and alerts between the two services. Push deliveries carry Google-signed OIDC tokens. |
| Cloud Scheduler | `infra/terraform/modules/scheduler` | Triggers a collection every 6 hours. |
| n8n | `workflows/n8n/` | Alert orchestration, outbound Discord/Telegram notifications, and the owner-only Telegram command bot. |
| Terraform | `infra/terraform/` | All GCP resources, IAM, and Workload Identity Federation. No click-ops. |

**Zero synchronous coupling for ingestion (R-001):** `collector-go` never calls `analytics-py`
over HTTP. When the catalog changes, `analytics-py` exports `active-listings.json` to GCS, and the
collector reads that manifest at the start of each cycle.

**One bounded read-only exception (Constitution v1.2.0, Principle I):** on a comparison cache miss,
`analytics-py` calls `GET /internal/v1/search` on `collector-go` with a Google-signed OIDC ID token
(`roles/run.invoker`). Each storefront gets at most 4 seconds, slow or throttled storefronts are
reported as degraded instead of failing the request, results are cached for 20 minutes, callers
are rate limited, and the search never writes state or publishes to Pub/Sub.

## Data and financial invariants

- **Integer cents only.** `base_price_cents`, `final_price_cents`, `target_price_cents` and
  `last_alerted_price_cents` are `int64` in Go, `StrictInt` in Pydantic and `INTEGER` in
  PostgreSQL. GOG decimal strings are parsed with exact string arithmetic, and the n8n workflow
  formats cents with string operations only. No floats anywhere.
- **Currency isolation.** Every price carries a mandatory ISO 4217 `currency` (`BRL`, `USD`).
  Prices are never compared or aggregated across currencies, and an event whose currency differs
  from its listing's currency is rejected.
- **Idempotency.** The collector generates a UUID v4 `event_id` for each price. The database
  enforces `UNIQUE (event_id)` and inserts with `ON CONFLICT DO NOTHING`, so Pub/Sub redeliveries
  never duplicate history or alerts.
- **Alert hygiene.** One consolidated alert per qualifying price drop. A repeated snapshot at the
  same price is suppressed through `last_alerted_price_cents`, which is cleared once the price
  rises out of every deal condition (the promotion ended).
- **Cross-store context.** When an alert fires, `analytics-py` freezes the cheapest competing
  price of the same game in the **same currency** (other active listings with an `available`
  snapshot from the last 24 hours) into `cross_store_context`. The dispatcher shows it as
  `Cheaper at Nuuvem: R$ 69,90` or `Best tracked price in BRL`.
- **Observability.** Both services log structured JSON (`log/slog` and `structlog`) with
  `trace_id` and `event_id` on every entry. Both IDs are propagated across Pub/Sub as message
  attributes.

## FinOps: serverless under US$ 10/month

| Component | Configuration | Expected usage | Est. cost (USD/month) |
| --- | --- | --- | --- |
| Cloud Run `collector-go` | min 0, max 2, concurrency 8, timeout 630s, 256Mi, 1 vCPU | 120 runs/month × ~30s + on-demand searches on cache misses | $0.00 (free tier) |
| Cloud Run `analytics-py` | min 0, max 5, 512Mi, 1 vCPU | ~2,500–5,000 requests/month (includes 30-min n8n polling and `/price` commands) | $0.00 (free tier) |
| Cloud Scheduler | 1 job (`0 */6 * * *`) | 1 job | $0.00 (3 free jobs) |
| Pub/Sub | topic + DLQ + DLQ pull subscription | < 100 MB/month | $0.00 (10 GB free) |
| Cloud Storage | `active-listings.json` | < 1 MB | $0.00 |
| Secret Manager | 3 active secret versions | < 1,000 accesses/month | $0.00 (6 free versions) |
| Artifact Registry | 2 images, keep the 3 latest versions | < 0.4 GB | $0.00 (0.5 GB free) |
| Neon PostgreSQL 16 | free tier, `-pooler` endpoint | ~35 MB plus a small `price_search_cache`, ~30–35 CU-h/month | $0.00 (0.5 GB / 190 CU-h free) |
| Contingency | logging / egress | minimal | $0.00–1.50 |
| **Total** | **scale-to-zero everywhere** | | **$0.00–1.50** |

Guardrails: every Cloud Run service runs with `min-instances=0`, and `deploy.yml` fails a
deployment that leaves a non-zero minimum. There is no Cloud SQL, no always-on compute and no
VPC connector: `collector-go` accepts all ingress but only the scheduler and `analytics-py`
service accounts hold `roles/run.invoker` on it (the deploy service account can also invoke it
through `roles/run.developer`). The n8n poll runs every 30 minutes with `limit=20` so Neon can
auto-suspend between polls. Artifact Registry keeps the 3 latest versions of each image
(`keep-latest-3`, `cleanup_policy_dry_run = false`).

## Security model

- **No static credentials.** There are no service account keys, and CI/CD uses GitHub OIDC with
  Workload Identity Federation, restricted to this repository's `main` branch. Runtime secrets
  live only in Secret Manager, each readable only by the identity that needs it.
- **Authenticated boundaries.**
  - `/internal/collect` and `/internal/v1/search`: Cloud Run IAM (`roles/run.invoker` for the
    scheduler and `analytics-py` service accounts only; the deploy service account's
    `roles/run.developer` also includes invoke).
  - `/internal/pubsub/price-collected`: Google OIDC JWT verification of signature, issuer,
    audience and service account email.
  - Operator writes and delivery acks: a Bearer token compared in constant time.
- **Strict validation.** Every payload is schema-validated (Pydantic strict mode, JSON Schema
  contracts) before any state change, including the per-storefront HTTPS `store_url` allowlist.
- **Abuse protection.** The public comparison endpoint is rate limited per caller and cached for
  20 minutes, so it cannot be used to hammer the storefronts. The Telegram bot ignores every chat
  except the owner's.
- **Supply chain.** The pipelines run `govulncheck`, `pip-audit`, `gitleaks`, `trivy fs`,
  `trivy config` and `trivy image`. Containers run as non-root (the collector on distroless).
