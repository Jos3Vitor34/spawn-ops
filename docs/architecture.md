# Architecture, data invariants, FinOps and security

> Português: [architecture.pt-BR.md](architecture.pt-BR.md)

The diagram is in the [README](../README.md#architecture). This page explains the boundaries and guarantees behind it.

## Data flow

```text
Cloud Scheduler (0 */6 * * *, OIDC)
  └─► POST /internal/collect ──► collector-go (Cloud Run, min=0, max=2, concurrency=8)
                                    │ reads active-listings.json from GCS (R-001)
                                    │ rate-limited HTTP: Steam (2s), GOG (500ms), Epic (1s)
                                    ▼ publishes PriceCollectedEvent
                         Pub/Sub: raw-game-prices (DLQ: raw-game-prices-dlq, max 5 attempts)
                                    │ OIDC push → POST /internal/pubsub/price-collected
                                    ▼
                         analytics-py (Cloud Run, min=0)
                                    ├─► Neon serverless PostgreSQL 16
                                    ├─► GCS active-listings.json (exported after catalog writes)
                                    ├─◄ n8n polls pending alerts ──► Discord & Telegram
                                    ├─◄ telegram-bot-go: /price, /preco, /watch (owner chat only)
                                    └─► GET /internal/v1/search on collector-go (cache miss only, OIDC)

Cloud Scheduler (15 */6 * * *, OIDC)
  └─► POST /webhook/spawnops-dispatch-alerts ──► n8n (Cloud Run, min=0, max=1, cpu_idle=true)
                                                   └─► Neon serverless PostgreSQL 16 (`n8n` database)

Telegram Bot API (secret-token header)
  └─► POST /webhook/telegram ──► telegram-bot-go (Cloud Run, min=0, max=1, cpu_idle=true)
                                    ├─► analytics-py (public comparison, operator watch)
                                    └─► Telegram sendMessage (the reply)
```

## Polyglot boundaries

| Component | Path | Responsibility |
| --- | --- | --- |
| `collector-go` | `services/collector-go/` | All storefront HTTP I/O: scheduled collection (a bounded worker pool per storefront, per-domain rate limiters, exponential backoff with full jitter) and the read-only on-demand search `GET /internal/v1/search` (4 s per storefront, partial results on timeout or throttling). It reads the catalog from the GCS manifest and publishes to Pub/Sub. |
| `analytics-py` | `services/analytics-py/` | Domain logic, persistence, and REST APIs: FastAPI, Pydantic v2 (strict), async SQLAlchemy 2.1+, Alembic. It runs the deal engine, ingests events idempotently, exports the catalog manifest, caches comparisons for 20 minutes, and serves the operator and public APIs. |
| `telegram-bot-go` | `services/telegram-bot-go/` | The owner-only Telegram commands. It authenticates the webhook, calls two `analytics-py` endpoints and replies. It has no access to the storefronts, `collector-go`, the database, Pub/Sub or Cloud Storage. |
| Pub/Sub | `raw-game-prices` + `raw-game-prices-dlq` | The **only** channel for price ingestion and alerts between `collector-go` and `analytics-py`. Push deliveries carry Google-signed OIDC tokens. |
| Cloud Scheduler | `infra/terraform/modules/scheduler` | Triggers a collection every 6 hours and the n8n alert dispatch 15 minutes after each collection. |
| n8n | `workflows/n8n/` (workflows), `infra/terraform/modules/cloud-run` (service) | Alert orchestration and outbound Discord/Telegram notifications. It runs on Cloud Run and keeps its state in its own Neon database. |
| Cloud Monitoring | `infra/terraform/modules/monitoring` | Four alert policies, the operator email channel, and one operations dashboard. It only reads metrics that GCP already exports. |
| Terraform | `infra/terraform/` | All GCP resources, IAM, and Workload Identity Federation. No click-ops. |

**Zero synchronous coupling for ingestion (R-001):** `collector-go` never calls `analytics-py`
over HTTP. When the catalog changes, `analytics-py` exports `active-listings.json` to GCS, and the
collector reads that manifest at the start of each cycle.

**n8n scales to zero too (003).** The `n8n` Cloud Run service runs a pinned mirror of the official image
in Artifact Registry ([decision 11](decisions.md#11-the-n8n-image-is-an-upstream-mirror-with-a-tiered-trivy-gate)) with
`min=0`, `max=1` (n8n keeps in-process state and has no queue broker, so one instance avoids split
brain) and request-based billing (`cpu_idle = true`). Because an idle instance gets almost no CPU, the
workflow does not rely on n8n's own timers. Cloud Scheduler calls the dispatcher webhook 15 minutes after each
collection (`15 */6 * * *`) with an OIDC token. The workflow answers from a Respond to Webhook node
only after its work is done, so Cloud Run keeps the CPU allocated for the whole run. A startup
probe on `/healthz/readiness` holds the first request after a cold start until n8n has connected to
Neon, run its migrations and mounted the published webhook. n8n's owner account, workflow,
encrypted credentials and failed executions (kept 7 days) live in a dedicated `n8n` database on the
same Neon project, reached over TLS on the direct endpoint, apart from the `analytics-py` schema.

**Bounded read-only search exception (Constitution v1.2.0, Principle I):** on a comparison cache miss,
`analytics-py` calls `GET /internal/v1/search` on `collector-go` with a Google-signed OIDC ID token
(`roles/run.invoker`). Each storefront gets at most 4 seconds, slow or throttled storefronts are
reported as degraded instead of failing the request, results are cached for 20 minutes, callers
are rate limited, and the search never writes state or publishes to Pub/Sub.

## Telegram command bot

`telegram-bot-go` answers only the owner's chat (Constitution v2.0.0, Principle I):

| Command | What it does |
| --- | --- |
| `/price <game>`, `/preco <game>` or `/preço <game>` | Calls `GET /api/v1/prices/compare` and replies with the top 5 offers per currency, badges (tracked, beats historical low), degraded storefronts and direct links |
| `/watch <storefront> <external_id> <BRL\|USD> <target_price_cents>` | Calls `POST /api/v1/catalog/watch` to create or update a tracked listing, for example `/watch epic cyberpunk-2077 BRL 7500` |

Any other text from the owner gets a short usage hint.

- **Two checks come first.** The `X-Telegram-Bot-Api-Secret-Token` header is compared in constant time
  before the body is read (HTTP 403 otherwise). Then the update must come from the owner's chat. Any
  other chat gets HTTP 200, so that Telegram does not re-send it, and nothing else happens.
- **The reply comes before the HTTP answer.** Cloud Run takes the CPU away after the answer, so the bot
  first calls the API (at most 20 s for `/price` and 15 s for `/watch`) and sends the reply (at most
  5 s). It never retries. If the API is slow or fails, the reply says so.
- **Repeated updates are dropped.** Telegram re-sends an update that gets no HTTP 2xx. The bot remembers
  the last 1,000 `update_id`s for 15 minutes in memory and runs on one instance at most. A restart
  forgets them, which at worst repeats a reply: `/price` only reads, and `/watch` is idempotent.
- **Replies are shown exactly as written.** They are sent as Telegram HTML with `&`, `<` and `>`
  escaped. Without a parse mode of its own, the previous n8n bot sent Markdown, which broke the
  underscores of GOG links.

To register the webhook, see the [deployment guide](deployment.md#step-10-connect-the-telegram-bot).

## Data and financial invariants

- **Integer cents only.** `base_price_cents`, `final_price_cents`, `target_price_cents` and
  `last_alerted_price_cents` are `int64` in Go, `StrictInt` in Pydantic and `INTEGER` in
  PostgreSQL. GOG decimal strings are parsed with exact string arithmetic, and the n8n workflow
  and the Telegram bot format cents with integer and string operations only. No floats anywhere.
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
  `Cheaper at GOG: R$ 69,90` or `Best tracked price in BRL`.
- **Observability.** Every service logs structured JSON (`log/slog` and `structlog`) with `trace_id` and
  `event_id` on every entry. Both IDs are propagated across Pub/Sub as message attributes. The Telegram
  bot handles no price event, so its `event_id` is null; it passes its `trace_id` to `analytics-py`.

## Monitoring

`infra/terraform/modules/monitoring` declares four alert policies. Each one opens one incident per
failing resource, emails the operator, and carries its own runbook in the notification:

| Alert | Signal | Opens when | Closes |
| --- | --- | --- | --- |
| Dead-letter queue | `pubsub.googleapis.com/subscription/num_undelivered_messages` on `raw-game-prices-dlq-pull` | 1 or more messages wait there | When the backlog returns to 0 |
| Cloud Run 5xx | `run.googleapis.com/request_count`, class `5xx`, per service | 1 or more 5xx responses in 5 minutes (4xx never count) | Once a 5-minute window has no 5xx, or 45 minutes or more if the service stops sending data |
| Cloud Scheduler failure | `logging.googleapis.com/log_entry_count`, severity `ERROR`, per job | 1 or more failed runs | 45 minutes or more after the failure |
| No price events | `pubsub.googleapis.com/topic/send_request_count`, class `success`, on `raw-game-prices` | No successful publish for 7 hours | On the next successful publish |

- **Why the last one exists.** `collector-go` answers HTTP 200 even when every storefront fails, and
  a collection that never runs leaves no error. Both only show up as silence. Collections run every
  6 hours, and the longest normal gap over 21 days was 5.98 hours.
- **Cloud Scheduler has no metrics of its own**, so its alert counts log entries. A successful run
  writes 2 `INFO` entries (start and finish). A failed run writes 1 `INFO` and 1 `ERROR`, so
  `INFO / 2` is not the number of successes.
- **Email does not depend on n8n, Discord or Telegram**, so an alert still arrives when one of them
  is the part that failed. The address lives only in a gitignored file and in the private Terraform
  state bucket.
- **The dashboard** puts Pub/Sub and the DLQ, Cloud Run traffic and errors, latency, instances, CPU
  and memory, and the Cloud Scheduler entries on one page.

Setup, tuning and triage are in the
[deployment guide](deployment.md#step-9-alerts-and-dashboard).

## FinOps: serverless under US$ 10/month

| Component | Configuration | Expected usage | Est. steady-state cost (USD/month) |
| --- | --- | --- | --- |
| Cloud Run `collector-go` | min 0, max 2, concurrency 8, timeout 630s, 256Mi, 1 vCPU | 120 runs/month × ~30s + on-demand searches on cache misses | $0.00 (free tier) |
| Cloud Run `analytics-py` | min 0, max 5, 512Mi, 1 vCPU (2 while starting, `startup_cpu_boost`) | ~2,500–5,000 requests/month (includes the n8n polling after each collection and `/price` commands); the startup boost adds at most ~16,000 vCPU-s | $0.00 (free tier) |
| Cloud Run `telegram-bot-go` | min 0, max 1, concurrency 8, `cpu_idle = true`, 256Mi, 1 vCPU, timeout 35s | the owner's commands only | $0.00 (free tier) |
| Cloud Run `n8n` | min 0, max 1, `cpu_idle = true`, 1Gi, 1 vCPU, timeout 360s | 120 dispatch runs/month (each a cold start), ~15,000 vCPU-s | $0.00 (free tier) |
| Cloud Scheduler | 2 jobs (`0 */6 * * *` collection, `15 */6 * * *` n8n dispatch) | 2 jobs | $0.00 (3 free jobs) |
| Pub/Sub | topic + DLQ + DLQ pull subscription | < 100 MB/month | $0.00 (10 GB free) |
| Cloud Storage | `active-listings.json` | < 1 MB | $0.00 |
| Secret Manager | target: 7 active secret versions (on 2026-12-26, before the Telegram bot, 8 were active: 5 in use and 3 old ones not destroyed yet) | < 7,000 accesses/month (secret env vars resolve at every instance start) | ~$0.06 (6 free versions, 10,000 free accesses) |
| Artifact Registry | 4 images (`collector-go`, `analytics-py`, `telegram-bot-go` and the `n8n` mirror), keep the 3 latest versions | target < 0.5 GB; 0.78 GB on 2026-12-26, half of it the `n8n` mirror | $0.00 under the 0.5 GB free tier |
| Neon PostgreSQL 16 | free tier; `analytics-py` on the `-pooler` endpoint, `n8n` database on the direct endpoint | ~35 MB plus a small `price_search_cache` and the n8n database (successful executions are not saved), ~15–20 CU-h/month | $0.00 (0.5 GB / 100 CU-h free) |
| Cloud Monitoring | 4 alert policies, 1 dashboard, email channel; GCP system metrics only | 4 metric references, at most ~0.7 million points/month | $0.00 until Google starts charging for alerting (not before 2027-09-01), then at most ~$1.75 |
| Contingency | logging / egress | minimal | $0.00–1.50 |
| **Total** | **scale-to-zero everywhere** | | **~$0.06–1.56** (up to ~$3.30 once alerting is charged) |

The table is the steady-state target, net of the free tiers. Measured: 1–26 December 2026 used
R$ 10,64 at list price (R$ 9,05 for Cloud Run, R$ 0,87 for Secret Manager, R$ 0,72 for Artifact
Registry), and free tier discounts and credits brought it to R$ 0,00. Cloud Run billed about 33,000
instance-seconds in that window, and its free tier is 180,000 vCPU-seconds a month, shared by the
whole billing account. That window was not steady state: it included the n8n 3.x upgrade and its
redeploys, the dispatcher running every 30 minutes until 2026-12-05, and secret versions and
Artifact Registry storage above their free tiers. The list-price run rate, about R$ 13/month, is far
below the US$ 10 ceiling. The estimate will be checked against the first full month on the current
schedule.

Google has announced alerting prices of US$ 0.35 a month per metric referenced by a policy and
US$ 0.50 per million points returned, starting no sooner than 2027-09-01. Each policy runs every 30
seconds and returns one point per series: 8 series at most here (1 DLQ, 4 services, 2 jobs,
1 topic). Custom metrics and user-defined log-based metrics are billed by volume, so the monitoring
module uses neither.

Guardrails: every Cloud Run service runs with `min-instances=0`. `deploy.yml` fails a deployment
that leaves `collector-go`, `analytics-py` or `telegram-bot-go` with a non-zero minimum, and Terraform pins `n8n` to
0. There is no Cloud SQL, no always-on compute and no
VPC connector: `collector-go` accepts all ingress but only the scheduler and `analytics-py`
service accounts hold `roles/run.invoker` on it (the deploy service account can also invoke it
through `roles/run.developer`). `analytics-py`, `telegram-bot-go` and `n8n` are public. Telegram cannot
send IAM tokens, so `telegram-bot-go` authenticates every update itself, and so does the dispatcher
webhook of `n8n` (see the security model). The deploy service account has no role on `n8n`:
Terraform owns its pinned image. Each n8n wake-up keeps Neon active for about 20 minutes (the
idle Cloud Run instance pings its database every 2 s until it scales to zero, then Neon waits 5
minutes before suspending), so the dispatch runs only 4 times a day, with `limit=20`, and
`n8n_dispatch_paused` pauses it from Terraform when the Neon free tier is near its limit. Artifact Registry keeps the 3 latest versions of each image
(`keep-latest-3`, `cleanup_policy_dry_run = false`).

## Security model

- **No static credentials.** There are no service account keys, and CI/CD uses GitHub OIDC with
  Workload Identity Federation, restricted to this repository's `main` branch. Runtime secrets
  live only in Secret Manager, each readable only by the identity that needs it (`sa-n8n` reads
  only `N8N_DB_PASSWORD` and `N8N_ENCRYPTION_KEY`; `sa-telegram-bot` reads only `TELEGRAM_BOT_TOKEN`,
  `TELEGRAM_WEBHOOK_SECRET` and `OPERATOR_API_TOKEN`). The Discord, Telegram and operator credentials of
  the alert workflow live in n8n, encrypted with `N8N_ENCRYPTION_KEY`.
- **Authenticated boundaries.**
  - `/internal/collect` and `/internal/v1/search`: Cloud Run IAM (`roles/run.invoker` for the
    scheduler and `analytics-py` service accounts only; the deploy service account's
    `roles/run.developer` also includes invoke).
  - `/internal/pubsub/price-collected`: Google OIDC JWT verification of signature, issuer,
    audience and service account email.
  - Operator writes and delivery acks: a Bearer token compared in constant time.
  - n8n dispatcher webhook: the workflow verifies the Cloud Scheduler OIDC token through Google's
    `tokeninfo` (issuer, audience, `sa-scheduler` email, verified email) and answers HTTP 401
    before any other call.
  - `telegram-bot-go` webhook: the service compares `X-Telegram-Bot-Api-Secret-Token` in constant time and
    answers HTTP 403 before it reads the body; then the owner chat gate drops every other chat.
  - The n8n editor is public but needs the owner account, which is created through an
    authenticated `gcloud run services proxy` before the public invoker binding exists.
- **Strict validation.** Every payload is schema-validated (Pydantic strict mode, JSON Schema
  contracts) before any state change, including the per-storefront HTTPS `store_url` allowlist.
- **Abuse protection.** The public comparison endpoint is rate limited per caller and cached for
  20 minutes, so it cannot be used to hammer the storefronts. The Telegram bot ignores every chat
  except the owner's.
- **Supply chain.** The pipelines run CodeQL, `govulncheck`, `pip-audit`, `gitleaks`,
  `trivy fs`, `trivy config` and `trivy image`. Containers run as non-root (the Go services on distroless).
