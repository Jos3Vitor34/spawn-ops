# SpawnOps — Game Price Radar

[![CI](https://github.com/Jos3Vitor34/spawn-ops/actions/workflows/ci.yml/badge.svg)](https://github.com/Jos3Vitor34/spawn-ops/actions/workflows/ci.yml)
[![Deploy](https://github.com/Jos3Vitor34/spawn-ops/actions/workflows/deploy.yml/badge.svg)](https://github.com/Jos3Vitor34/spawn-ops/actions/workflows/deploy.yml)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Go 1.26+](https://img.shields.io/badge/Go-1.26+-00ADD8?logo=go&logoColor=white)](services/collector-go/)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)](services/analytics-py/)
[![Terraform](https://img.shields.io/badge/Terraform-IaC-7B42BC?logo=terraform&logoColor=white)](infra/terraform/)
[![GCP Serverless](https://img.shields.io/badge/GCP-Serverless-4285F4?logo=googlecloud&logoColor=white)](infra/terraform/)

> Português: [README.pt-BR.md](README.pt-BR.md)

SpawnOps tracks game prices on four digital storefronts (Steam, GOG, Epic Games Store and
Nuuvem), keeps an exact price history in integer cents per currency, detects real deals (all-time
historical low, target price reached, major discount drop), and notifies Discord and Telegram,
without sending the same alert twice. Phase 2 adds on-demand multi-store price comparison,
same-currency cross-store alert context, owner-only Telegram commands (`/price`, `/preco`,
`/watch`), and hardened alert delivery (retry backoff, `dead_letter`, verified Telegram acks,
strict store URL allowlist).

It is a **100% serverless, event-driven polyglot monorepo on Google Cloud**, designed to run for
**less than US$ 10.00/month** (projected US$ 0.00–1.50).

> **Live API (scale-to-zero on Cloud Run):** explore the interactive OpenAPI docs at
> [`/docs`](https://analytics-py-eckzrbtrta-uc.a.run.app/docs) or test a live multi-store price
> comparison (rate-limited to 10 req/min, 20-min cache; first request after idle may take ~1–2 s
> cold start):
>
> ```bash
> curl -s "https://analytics-py-eckzrbtrta-uc.a.run.app/api/v1/prices/compare?q=Hades&currency=BRL"
> ```

---

## Table of contents

1. [Tech stack](#tech-stack)
2. [Architecture](#architecture)
3. [Polyglot boundaries](#polyglot-boundaries)
4. [Data and financial invariants](#data-and-financial-invariants)
5. [FinOps: serverless under US$ 10/month](#finops-serverless-under-us-10month)
6. [Repository layout](#repository-layout)
7. [Local development](#local-development)
8. [API endpoints](#api-endpoints)
9. [Multi-store price comparison](#multi-store-price-comparison)
10. [n8n alert workflow](#n8n-alert-workflow)
11. [n8n Telegram command bot](#n8n-telegram-command-bot)
12. [Production deployment (two-stage Terraform bootstrap)](#production-deployment-two-stage-terraform-bootstrap)
13. [Quality gates](#quality-gates)
14. [Security model](#security-model)
15. [Spec-driven development](#spec-driven-development)
16. [License](#license)

---

## Tech stack

| Layer | Technologies |
| --- | --- |
| Languages | Go 1.26, Python 3.12, HCL (Terraform), SQL |
| Collector service (`collector-go`) | Go standard library (`net/http`, `log/slog`), `golang.org/x/time/rate` (per-storefront rate limiting), `golang.org/x/sync/errgroup` (bounded worker pools), `google/uuid` |
| Analytics API (`analytics-py`) | FastAPI, Uvicorn, Pydantic v2, SQLAlchemy 2.0 (async) + asyncpg, Alembic, structlog, httpx |
| Data | PostgreSQL 16 (Neon serverless in production), Google Cloud Storage (catalog manifest) |
| Messaging | Google Cloud Pub/Sub (OIDC push subscription, dead-letter topic) |
| Cloud (GCP) | Cloud Run (scale-to-zero), Cloud Scheduler, Pub/Sub, Cloud Storage, Secret Manager, Artifact Registry, IAM, Workload Identity Federation |
| Automation and notifications | n8n workflows, Discord, Telegram Bot API |
| Infrastructure as Code | Terraform ≥ 1.9 (`google` provider `~> 8.12`), reusable modules |
| Containers | Docker multi-stage builds (distroless non-root image for Go, `python:3.12-slim` for Python), Docker Compose for local development (PostgreSQL + Pub/Sub emulator) |
| CI/CD | GitHub Actions (keyless deploy through WIF), uv (Python dependency management) |
| Testing and quality | pytest, pytest-asyncio, pytest-cov (≥ 85% coverage), `go test -race`, Ruff, mypy `--strict`, `go vet`, golangci-lint |
| Security scanning | govulncheck, pip-audit, gitleaks, Trivy (filesystem, IaC and container images) |
| Process | Spec-driven development ([Spec Kit](https://github.com/github/spec-kit)), TDD, Conventional Commits |

Dependency manifests: [`services/analytics-py/pyproject.toml`](services/analytics-py/pyproject.toml)
(locked in `uv.lock`) and [`services/collector-go/go.mod`](services/collector-go/go.mod) (checksums
in `go.sum`).

---

## Architecture

```mermaid
flowchart TD
    SCHED["Cloud Scheduler<br/>0 */6 * * * (OIDC)"] -->|POST /internal/collect| COL
    GCS[("GCS<br/>active-listings.json")] -->|reads catalog| COL
    COL["collector-go<br/>Go 1.26, Cloud Run min=0, max=2, concurrency=8"] -->|rate-limited HTTPS| STORES["Steam / GOG / Epic / Nuuvem<br/>BRL + USD (Nuuvem: BRL)"]
    COL -->|PriceCollectedEvent v1.0| TOPIC[["Pub/Sub: raw-game-prices"]]
    TOPIC -->|OIDC push| ANA["analytics-py<br/>Python 3.12, FastAPI, Cloud Run min=0"]
    TOPIC -.->|after 5 failed attempts| DLQ[["raw-game-prices-dlq"]]
    ANA --> NEON[("Neon serverless<br/>PostgreSQL 16")]
    ANA -->|exports after catalog writes| GCS
    N8N["n8n<br/>deal-alert-dispatcher"] -->|"GET /api/v1/alerts/pending (every 30 min)"| ANA
    N8N -->|"1 delivery/s"| DISCORD["Discord"]
    N8N -->|"1 delivery/s"| TELEGRAM["Telegram"]
    N8N -->|per-channel ack| ANA
    ANA -->|"GET /internal/v1/search on cache miss (OIDC, run.invoker)"| COL
    BOT["n8n<br/>telegram-command-bot"] -->|"/price, /watch"| ANA
```

The same flow as text:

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

## Repository layout

```text
services/collector-go/     Go collector (cmd/collector, internal/{adapter,catalog,collector,config,domain,httpserver,publisher})
services/analytics-py/     FastAPI service (src/spawnops_analytics/{api,core,db,schemas,services}, alembic/, tests/)
workflows/n8n/             deal-alert-dispatcher.json, telegram-command-bot.json (both ship inactive)
infra/terraform/           modules/{iam-wif,storage-secrets,pubsub,cloud-run,scheduler} + environments/prod
.github/workflows/         ci.yml (all gates + scanners), deploy.yml (keyless WIF deploy)
specs/001-game-price-radar/ Phase 1 spec, plan, research, data model, contracts, tasks, quickstart
specs/002-multistore-price-comparison/ Phase 2 design artifacts (same structure)
docker-compose.yml         PostgreSQL 16 + Pub/Sub emulator for local development and integration tests
```

## Local development

### Prerequisites

- Docker with Compose
- Go 1.26+, `golangci-lint`, `govulncheck`
- Python 3.12+ and [`uv`](https://docs.astral.sh/uv/)
- Terraform 1.9+, `gitleaks`, `trivy` (or run them as Docker images)

### 1. Start the dependencies

```bash
docker compose up -d        # PostgreSQL 16 on 127.0.0.1:5432, Pub/Sub emulator on 127.0.0.1:8085

# The collector does not create topics. Create raw-game-prices in the emulator once:
curl -X PUT http://127.0.0.1:8085/v1/projects/spawnops-local/topics/raw-game-prices
```

Use `127.0.0.1` rather than `localhost` in local URLs. On hosts where `localhost` resolves to IPv6
first, every new database connection otherwise waits for an IPv4 fallback.

### 2. Configure the environment

Keep local values in `.env.local`, which git ignores. Never commit real credentials.

`analytics-py`:

```bash
DATABASE_URL=postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/spawnops
DIRECT_DATABASE_URL=postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/spawnops
OPERATOR_API_TOKEN=local-dev-operator-token
CATALOG_MANIFEST_LOCAL_PATH=../../.local/active-listings.json
PUBSUB_OIDC_VERIFY=false          # local emulator only; production always verifies OIDC
MAJOR_DISCOUNT_THRESHOLD=50
COLLECTOR_SEARCH_URL=http://127.0.0.1:8080   # collector-go origin for /api/v1/prices/compare
COLLECTOR_OIDC_ENABLED=false      # local only; production always sends an OIDC ID token
```

`collector-go`:

```bash
CATALOG_MANIFEST_PATH=../../.local/active-listings.json
PUBSUB_EMULATOR_HOST=127.0.0.1:8085
GCP_PROJECT_ID=spawnops-local
PUBSUB_TOPIC_ID=raw-game-prices
MAX_CONCURRENCY=10
SEARCH_STOREFRONT_TIMEOUT=4s      # per storefront, at most 4s
NUUVEM_ENABLED=false              # see "Multi-store price comparison"
```

Neither service reads `.env.local` by itself. Export it into each terminal before you start a
service; the relative manifest paths assume that you then `cd` into the service directory:

```bash
set -a; . ./.env.local; set +a   # from the repository root
```

Both services fail closed on Cloud Run (`K_SERVICE` set) when they see local-only settings:
- `analytics-py` refuses `PUBSUB_OIDC_VERIFY=false` and `COLLECTOR_OIDC_ENABLED=false`;
- `collector-go` refuses `CATALOG_MANIFEST_PATH`, `PUBSUB_EMULATOR_HOST` and
  `STORAGE_EMULATOR_HOST`.

### 3. Migrate and run

Start `analytics-py`:

```bash
# Terminal 1: analytics-py (from the repository root)
set -a; . ./.env.local; set +a
cd services/analytics-py
uv sync
uv run alembic upgrade head
uv run uvicorn spawnops_analytics.main:app --host 127.0.0.1 --port 8000
```

Create a push subscription so the emulator delivers events to the local `analytics-py`. The
emulator publishes nothing to a topic without subscriptions, so do this before collecting. The
emulator runs in Docker and reaches the host through `host.docker.internal`, which works on
Docker Desktop (Windows/macOS). On Linux, map `host.docker.internal` to `host-gateway` in a
Compose override and bind uvicorn to `0.0.0.0`.

```bash
curl -X PUT http://127.0.0.1:8085/v1/projects/spawnops-local/subscriptions/raw-game-prices-local-push \
  -H 'Content-Type: application/json' \
  -d '{"topic":"projects/spawnops-local/topics/raw-game-prices","pushConfig":{"pushEndpoint":"http://host.docker.internal:8000/internal/pubsub/price-collected"}}'
```

Register at least one game. The collector reads the manifest that `analytics-py` writes after each
catalog change, and a cycle fails while that manifest does not exist:

```bash
# Any terminal with .env.local exported (step 2)
curl -fsS -X POST http://127.0.0.1:8000/api/v1/games \
  -H "Authorization: Bearer ${OPERATOR_API_TOKEN}" -H 'Content-Type: application/json' \
  -d '{"title":"Elden Ring","listings":[{"storefront":"steam","external_id":"1245620","store_url":"https://store.steampowered.com/app/1245620/","currency":"BRL","target_price_cents":15000}]}'
```

Start `collector-go` and trigger one collection cycle:

```bash
# Terminal 2: collector-go (from the repository root)
set -a; . ./.env.local; set +a
cd services/collector-go
go run ./cmd/collector             # listens on :8080

# Terminal 3
curl -X POST http://127.0.0.1:8080/internal/collect
```

The full end-to-end validation scenarios (catalog and auth, collection and log correlation,
idempotent ingestion and alert suppression, currency-grouped queries and delivery acks) are in
[`specs/001-game-price-radar/quickstart.md`](specs/001-game-price-radar/quickstart.md). The
Phase 2 scenarios (comparison, caching and rate limiting, cross-store context, `/watch`, retry
backoff, `dead_letter` and the URL allowlist) are in
[`specs/002-multistore-price-comparison/quickstart.md`](specs/002-multistore-price-comparison/quickstart.md).

## API endpoints

`analytics-py` ([OpenAPI contract](specs/002-multistore-price-comparison/contracts/analytics-api.openapi.yaml)):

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

**Store URL allowlist (FR-019).** Every `store_url` written to the catalog must be `https` on the
exact host of its storefront, with a product path and without userinfo or an explicit port:
`steam` → `store.steampowered.com`, `gog` → `www.gog.com`, `nuuvem` → `www.nuuvem.com`,
`epic` → `store.epicgames.com`. HTTP downgrades, spoofed hosts (`store.steampowered.com.evil.com`)
and another storefront's host are rejected with `422` before anything is written.

**Delivery retries (FR-015–FR-017).** A `failed` ack schedules the next attempt in
`next_retry_at`: 5 minutes after attempt 1, 30 minutes after attempt 2, 2 hours after attempt 3
and 6 hours after attempt 4. The 5th failure (`max_attempts`, default 5) moves the delivery to the
terminal `dead_letter` status. Acks on a `delivered` or `dead_letter` delivery are idempotent
no-ops. `/alerts/pending` never returns a delivery that is backing off or dead-lettered, and it
serves alerts with never-attempted deliveries before retries (then oldest first), so
persistently failing alerts never block newer ones.

`collector-go` ([internal contract](specs/002-multistore-price-comparison/contracts/collector-internal.openapi.yaml)):
`GET /healthz`, `POST /internal/collect` (single-flight: `409` while a cycle runs) and
`GET /internal/v1/search`. In production the collector accepts all ingress, so `analytics-py`
can reach it without a VPC connector, and requires `roles/run.invoker`, which only the Cloud
Scheduler and `analytics-py` service accounts hold (never `allUsers`). The GitHub deploy service
account can also invoke it, because its `roles/run.developer` (needed to roll out revisions)
includes the invoke permission.

## Multi-store price comparison

`GET /api/v1/prices/compare?q=hollow%20knight` searches Steam, GOG, Epic Games Store and Nuuvem
in parallel and returns up to 5 offers per storefront per currency, grouped strictly by currency
(`BRL` and `USD` are never mixed or converted). Offers are ranked by final price, then discount,
storefront and ID. Each offer says whether the listing is already tracked and whether it beats
that listing's historical low.

- **Caching.** A complete result is cached for 20 minutes per normalized query and currency
  filter (`  Hollow   KNIGHT ` and `hollow knight` share an entry). A result with a failed
  storefront is returned but never cached.
- **Degraded storefronts.** `storefront_statuses` reports `ok`, `timeout`, `rate_limited`,
  `error` or `skipped` per storefront and currency; `partial_failure` is `true` when any
  storefront failed.
- **Rate limit.** 10 requests per caller per 60 seconds by default
  (`COMPARE_RATE_LIMIT_REQUESTS`, `COMPARE_RATE_LIMIT_WINDOW_SECONDS`); over the limit the API
  answers `429` with `Retry-After`.
- **Nuuvem is opt-in.** Nuuvem prices in BRL only, and `www.nuuvem.com` currently answers
  non-browser clients with an anti-bot challenge. `NUUVEM_ENABLED` defaults to `false`: search
  reports Nuuvem as `skipped`, and scheduled quotes for Nuuvem listings fail fast without sending
  a request. Set the Terraform variable `nuuvem_enabled = true` once the storefront answers JSON
  again.
- **Epic Games Store** is searched through `store.epicgames.com/graphql`.

## n8n alert workflow

`workflows/n8n/deal-alert-dispatcher.json` ships **inactive**. Each execution:

1. runs every **30 minutes** and fetches `GET /api/v1/alerts/pending?limit=20&max_attempts=5`
   (deliveries in retry backoff or `dead_letter` are skipped by the API);
2. expands each alert into one item per dispatchable delivery (`discord`, `telegram`) and formats
   prices from integer cents without floats, adding the same-currency `cross_store_context` line
   when the alert has one;
3. sends the deliveries **one at a time with a 1-second pause** (Loop Over Items + Wait) to stay
   within Discord and Telegram rate limits;
4. verifies Telegram explicitly: **Verify Telegram response** acks `delivered` only for a 2xx
   response whose body has `ok === true` and a `message_id`; anything else is a failure;
5. acks each channel through `POST /api/v1/alerts/{alert_id}/deliveries/{channel}`. A failed ack
   carries only a sanitized summary such as `Discord webhook HTTP 502` or
   `Telegram Bot API HTTP 403 (error_code=403)`, never webhook URLs, bot tokens, chat IDs or raw
   errors, because `last_error` is publicly readable.

The execution timeout is 300 s. With healthy channels, a full batch (20 alerts × 2 channels with
the pause) takes about 1–2 minutes. A qualifying price drop is notified within about 30 minutes
of collection (SC-005).

### Import and configure

1. In n8n, go to **Workflows → Import from File** and select `deal-alert-dispatcher.json`.
2. Create three credentials. No secret lives in the workflow file.
   - **Discord Webhook** named `SpawnOps Discord webhook`: the channel's webhook URL.
   - **Telegram API** named `SpawnOps Telegram bot`: the bot token from @BotFather.
   - **Header Auth** named `SpawnOps operator API token`: name `Authorization`, value
     `Bearer <OPERATOR_API_TOKEN>`.
3. Open the **Workflow configuration** node and set:
   - `api_base_url`: the `analytics-py` URL (Terraform output `analytics_uri`);
   - `telegram_chat_id`: the target chat or channel ID.
4. Open each Send/Report node and confirm it points to the matching credential.

### Pre-activation live smoke test (required)

Run these checks with **Execute workflow** before you activate the schedule:

1. **Get a pending alert.** Register (or `PATCH`) a listing whose `target_price_cents` is at or
   above its current price, then run one collection
   (`gcloud scheduler jobs run collector-go-collect --location="$REGION"` in production). The
   listing's first snapshot fires `target_price_reached`. Confirm that the alert appears in
   `GET /api/v1/alerts/pending`.
2. **Failure path.** Temporarily break one channel: point the Discord credential to an invalid
   webhook, or set `telegram_chat_id` to a chat the bot cannot reach. Execute the workflow and
   confirm that:
   - the healthy channel is acked `delivered` and the broken one `failed`;
   - the failed delivery's `last_error` is a short sanitized label and contains no URL, token or
     stack trace, for example `Telegram Bot API HTTP 400 (error_code=400)` or
     `Discord webhook delivery failed` (Discord exposes the HTTP status only sometimes);
   - the failed delivery has a `next_retry_at` 5 minutes ahead, and the alert leaves
     `/alerts/pending` until then (after 5 failed attempts it becomes `dead_letter`).
3. **Valid delivery.** Restore the correct credential and configuration, wait until
   `next_retry_at` has passed (or test with a fresh alert), and execute again. Confirm that:
   - the message arrives with correct prices, for example `R$ 124,95` or `US$ 4.99`;
   - `GET /api/v1/alerts` shows both deliveries as `delivered`;
   - the alert no longer appears in `/alerts/pending`.
4. Only then toggle the workflow to **Active**.

## n8n Telegram command bot

`workflows/n8n/telegram-command-bot.json` ships **inactive** and answers only the owner's chat:

| Command | What it does |
| --- | --- |
| `/price <game>` or `/preco <game>` | Calls `GET /api/v1/prices/compare` and replies with the top 5 offers per currency, badges (tracked, beats historical low), degraded storefronts and direct links |
| `/watch <storefront> <external_id> <BRL\|USD> <target_price_cents>` | Calls `POST /api/v1/catalog/watch` to create or update a tracked listing, for example `/watch nuuvem cyberpunk-2077 BRL 7500` |

Any other text from the owner gets a short usage hint. A message from any other chat stops at
**Owner chat only** with no API call, no reply and no change.

Setup before activating:

1. Import `telegram-command-bot.json`. The Telegram trigger needs n8n on a public HTTPS URL.
2. Credentials: **Telegram API** `SpawnOps Telegram bot` (trigger and replies) and **Header Auth**
   `SpawnOps operator API token` (for `/watch`).
3. In **Workflow configuration**, set `api_base_url` and `owner_chat_id` (your numeric chat ID),
   and set the same ID in the trigger's *Restrict to Chat IDs*.
4. Smoke test from the owner chat (`/price hades`, `/watch ...`) and from a second chat, which
   must get no answer, before you activate it. Never share workflow URLs or exports: n8n derives
   the Telegram webhook secret from the workflow ID assigned on import.

## Production deployment (two-stage Terraform bootstrap)

Everything is provisioned by Terraform in `infra/terraform/environments/prod/`, and application
images are shipped by `.github/workflows/deploy.yml` through keyless Workload Identity Federation.
WIF trusts only the `main` branch of `Jos3Vitor34/spawn-ops`, so the deployment code must be on
`main` first.

Prerequisites: a GCP project with billing enabled, `gcloud` authenticated as a project owner
(`gcloud auth login` and `gcloud auth application-default login`), Terraform 1.9+, `openssl`,
the GitHub CLI `gh` authenticated with admin rights on the repository (for `gh variable set`),
and a Neon project with a PostgreSQL 16 database.

```bash
export PROJECT_ID=<gcp-project-id>
export REGION=us-central1
export STATE_BUCKET=${PROJECT_ID}-tfstate
gcloud config set project "$PROJECT_ID"
```

### Step 1: create the Terraform state bucket (once)

```bash
gcloud storage buckets create "gs://${STATE_BUCKET}" --location="$REGION" \
  --uniform-bucket-level-access --public-access-prevention
gcloud storage buckets update "gs://${STATE_BUCKET}" --versioning

cd infra/terraform/environments/prod
terraform init -backend-config="bucket=${STATE_BUCKET}"
```

### Step 2: staged apply (APIs, secret shells, service accounts, WIF)

```bash
terraform apply -var="project_id=${PROJECT_ID}" -var="region=${REGION}" \
  -target=google_project_service.apis \
  -target=module.storage_secrets \
  -target=module.iam_wif
```

This apply enables the APIs and creates the Secret Manager secrets (without versions), the
catalog bucket, the five service accounts and the WIF pool and provider. Terraform warns that
`-target` is for exceptional use; it is expected here.

### Step 3: add the three secret versions

Cloud Run refuses to create a revision that references a secret without a version, so populate
them before the full apply. Read each value from the prompt, so it never lands in shell history
or in a file:

```bash
read -rsp 'Neon pooled URL: ' NEON_POOLED_URL; echo
printf '%s' "$NEON_POOLED_URL" | tr -d '\r\n' | gcloud secrets versions add NEON_DATABASE_URL --data-file=-
read -rsp 'Neon direct URL: ' NEON_DIRECT_URL; echo
printf '%s' "$NEON_DIRECT_URL" | tr -d '\r\n' | gcloud secrets versions add NEON_DIRECT_DATABASE_URL --data-file=-
openssl rand -hex 32 | tr -d '\r\n' | gcloud secrets versions add OPERATOR_API_TOKEN --data-file=-
unset NEON_POOLED_URL NEON_DIRECT_URL
```

- `NEON_DATABASE_URL`: the Neon **pooled** (`-pooler`) connection string, used by the runtime.
- `NEON_DIRECT_DATABASE_URL`: the Neon **direct** connection string, used only by the Alembic
  migrations in `deploy.yml`.
- Standard `postgresql://…?sslmode=require` URLs are fine; the service normalizes them for
  asyncpg.
- Every value goes through `tr -d '\r\n'` before it reaches Secret Manager. On Windows (Git
  Bash, WSL reading Windows files, values pasted from Windows apps) a stray CR or LF would be
  stored as part of the secret, which corrupts the database URLs and makes every operator
  request fail the constant-time `OPERATOR_API_TOKEN` comparison. To check a stored value
  without printing it, run
  `gcloud secrets versions access latest --secret=OPERATOR_API_TOKEN | tr -cd '\r\n' | wc -c`;
  it must print `0`.
- Keep the operator token in your password manager. n8n and operators need it, and you can read
  it back with `gcloud secrets versions access latest --secret=OPERATOR_API_TOKEN`.

### Step 4: full apply

```bash
terraform apply -var="project_id=${PROJECT_ID}" -var="region=${REGION}"
```

This apply creates:

- Artifact Registry;
- both Cloud Run services, on a public placeholder image whose image and client fields
  Terraform ignores afterwards;
- Pub/Sub: the topic, the DLQ, the DLQ pull subscription, the OIDC push subscription, and
  `roles/iam.serviceAccountTokenCreator` for the Pub/Sub service agent on `sa-pubsub-push`;
- the Cloud Scheduler job;
- `roles/run.invoker` on `collector-go` for the `analytics-py` service account, and the
  Phase 2 settings (`COLLECTOR_SEARCH_URL` wired to the collector URL, `NUUVEM_ENABLED`, the
  Epic/Nuuvem rate-limit intervals, `SEARCH_STOREFRONT_TIMEOUT`, `COMPARE_RATE_LIMIT_*`), all
  overridable through Terraform variables.

If a freshly enabled API or service agent is not ready yet, wait a minute and run the apply
again.

### Step 5: configure GitHub and deploy

Set the repository **variables** (not secrets) from the Terraform outputs:

```bash
gh variable set GCP_PROJECT_ID --body "$PROJECT_ID"
gh variable set GCP_WORKLOAD_IDENTITY_PROVIDER --body "$(terraform output -raw workload_identity_provider)"
gh variable set GCP_DEPLOY_SERVICE_ACCOUNT --body "$(terraform output -raw github_deploy_service_account)"
gh variable set ARTIFACT_REGISTRY_REPOSITORY --body "$(terraform output -raw artifact_registry_repository)"
gh variable set GCP_REGION --body "$REGION"   # optional, defaults to us-central1
```

`deploy.yml` runs automatically after a successful CI run on a push to `main`. You can also start
it by hand with `gh workflow run deploy.yml --ref main`. It authenticates through WIF, builds
both images, gates them with `trivy image` (HIGH/CRITICAL), pushes them, runs
`alembic upgrade head` against the direct Neon URL, deploys the revisions with
`min-instances=0` (`collector-go`: max 2 instances, concurrency 8, matching Terraform), and
verifies the scale-to-zero guardrail.

### Step 6: verify production

Register at least one game before the first collection; until then the collector has no manifest
and the cycle fails. The token is passed through a file descriptor, so it never appears in the
process list:

```bash
ANALYTICS_URL=$(terraform output -raw analytics_uri)
curl -fsS "$ANALYTICS_URL/health"

OPERATOR_TOKEN=$(gcloud secrets versions access latest --secret=OPERATOR_API_TOKEN | tr -d '\r\n')
curl -fsS -X POST "$ANALYTICS_URL/api/v1/games" \
  -H @<(printf 'Authorization: Bearer %s\n' "$OPERATOR_TOKEN") \
  -H 'Content-Type: application/json' \
  -d '{"title":"Elden Ring","listings":[{"storefront":"steam","external_id":"1245620","store_url":"https://store.steampowered.com/app/1245620/","currency":"BRL","target_price_cents":15000}]}'
unset OPERATOR_TOKEN

gcloud scheduler jobs run collector-go-collect --location="$REGION"        # one collection cycle now
gcloud logging read 'resource.type="cloud_run_revision" AND jsonPayload.trace_id:*' --limit=20 --freshness=15m
gcloud pubsub subscriptions pull raw-game-prices-dlq-pull --limit=5        # should be empty
curl -fsS "$ANALYTICS_URL/api/v1/prices/compare?q=hollow%20knight" | jq '{cache_hit, partial_failure, storefront_statuses}'
```

Then import and smoke-test the n8n workflows as described in [n8n alert workflow](#n8n-alert-workflow)
and [n8n Telegram command bot](#n8n-telegram-command-bot).

## Quality gates

All gates must pass before a commit or merge. CI enforces them in `.github/workflows/ci.yml`.

```bash
# Go (services/collector-go/)
go vet ./... && golangci-lint run && go test -race ./... && govulncheck ./...

# Python (services/analytics-py/, with PostgreSQL from docker compose running)
uv sync --extra dev
uv run ruff check . && uv run ruff format --check . && uv run mypy --strict . && uv run pytest --cov --cov-fail-under=85 && uv run pip-audit

# Terraform (infra/terraform/)
terraform fmt -check -recursive
for dir in modules/* environments/prod; do
  terraform -chdir="$dir" init -backend=false -input=false && terraform -chdir="$dir" validate || break
done
trivy config .

# Repository
gitleaks detect --source . && trivy fs .
trivy image --exit-code 1 --severity HIGH,CRITICAL --ignore-unfixed <image>   # same gate deploy.yml runs before every push
```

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

## Spec-driven development

This repository follows [Spec Kit](https://github.com/github/spec-kit). The design artifacts for
Phase 1 are in [`specs/001-game-price-radar/`](specs/001-game-price-radar/) and for Phase 2 in
[`specs/002-multistore-price-comparison/`](specs/002-multistore-price-comparison/): spec, plan,
research decisions, data model, contracts, tasks and quickstart. The governing rules are in the
project constitution, [`.specify/memory/constitution.md`](.specify/memory/constitution.md).

## License

Licensed under the [Apache License 2.0](LICENSE).
