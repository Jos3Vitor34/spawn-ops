# SpawnOps — Game Price Radar

[![CI](https://github.com/Jos3Vitor34/spawn-ops/actions/workflows/ci.yml/badge.svg)](https://github.com/Jos3Vitor34/spawn-ops/actions/workflows/ci.yml)
[![Deploy](https://github.com/Jos3Vitor34/spawn-ops/actions/workflows/deploy.yml/badge.svg)](https://github.com/Jos3Vitor34/spawn-ops/actions/workflows/deploy.yml)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Go 1.26+](https://img.shields.io/badge/Go-1.26+-00ADD8?logo=go&logoColor=white)](services/collector-go/)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)](services/analytics-py/)
[![Terraform](https://img.shields.io/badge/Terraform-IaC-7B42BC?logo=terraform&logoColor=white)](infra/terraform/)
[![GCP Serverless](https://img.shields.io/badge/GCP-Serverless-4285F4?logo=googlecloud&logoColor=white)](infra/terraform/)

> Português: [README.pt-BR.md](README.pt-BR.md)

**SpawnOps tracks game prices across Steam, GOG and the Epic Games Store, spots real deals and
pushes them to Discord and Telegram. It runs on a 100% serverless, event-driven Google Cloud stack
(Go, Python, Pub/Sub, Cloud Run, Terraform) for less than US$ 10 a month.**

It keeps an exact price history in integer cents per currency, detects three kinds of deals
(all-time low, target price reached, major discount), never sends the same alert twice, and
compares the same game across storefronts on demand, both from a public API and from an owner-only
Telegram bot (`/price`, `/watch`).

<table>
  <tr>
    <td align="center"><img src="docs/assets/discord-alert.png" alt="Deal alerts for Red Dead Redemption 2 and Cyberpunk 2077 as Discord embeds" height="560"><br><sub>Discord</sub></td>
    <td align="center"><img src="docs/assets/telegram-alert.png" alt="The same deal alerts as Telegram messages" height="560"><br><sub>Telegram</sub></td>
  </tr>
</table>

<sub>The same alerts in both channels from a real run on 2026-12-02. The cross-store line shows
Cyberpunk 2077 at R$ 59,97 on Steam and R$ 59,95 on GOG.</sub>

## Try it live

The public API runs in production on Cloud Run. Compare one game across storefronts (prices are
integer cents and are never converted between currencies):

```bash
curl -s "https://analytics-py-eckzrbtrta-uc.a.run.app/api/v1/prices/compare?q=Cyberpunk%202077&currency=BRL" \
  | jq -r '.offers_by_currency.BRL[] | select(.title == "Cyberpunk 2077")
           | "\(.storefront)\t\(.final_price_cents)\t\(.discount_percent)% off"'
```

```text
gog	5995	70% off
steam	5997	70% off
epic	19990	0% off
```

<sub>Captured on 2026-12-02; prices change. Without the `select`, the response also lists DLC,
soundtracks and editions, ranked after the exact title matches (see
[Known limitations](#known-limitations)).</sub>

- Interactive OpenAPI docs: [`/docs`](https://analytics-py-eckzrbtrta-uc.a.run.app/docs)
- Current deals by currency: [`/api/v1/deals`](https://analytics-py-eckzrbtrta-uc.a.run.app/api/v1/deals)
- Tracked games: [`/api/v1/games`](https://analytics-py-eckzrbtrta-uc.a.run.app/api/v1/games)

Every service scales to zero, so the first request after a quiet period can take 10–20 s (cold
start). The comparison endpoint is rate limited to 10 requests per minute per caller and cached
for 20 minutes.

## Engineering highlights

- **Event-driven, with no synchronous coupling for ingestion.** The Go collector reads the catalog
  from a GCS manifest and publishes `PriceCollectedEvent`s to Pub/Sub. Pub/Sub pushes them, with
  Google-signed OIDC tokens, to the Python service, and a dead-letter topic catches poison
  messages. The collector never calls the API.
- **Financial correctness.** Prices are integer cents end to end (Go `int64`, Pydantic
  `StrictInt`, PostgreSQL `INTEGER`, string formatting in n8n). GOG decimal strings are parsed
  with exact string arithmetic. Currencies are never compared or mixed.
- **Exactly-once effects on at-least-once delivery.** Each price carries a UUID v4 `event_id` with
  a `UNIQUE` constraint and `ON CONFLICT DO NOTHING`, and alert suppression stops repeated
  snapshots from re-alerting.
- **Resilient multi-store search.** A parallel fan-out with a 4 s budget per storefront returns
  partial results instead of failing. Per-domain rate limiters, a 20-minute cache and per-caller
  rate limiting protect the storefronts.
- **Keyless security.** GitHub Actions deploys through Workload Identity Federation (no service
  account keys). Internal endpoints require Cloud Run IAM or verified OIDC, secrets live in Secret
  Manager, and store URLs pass a strict host allowlist.
- **FinOps by design.** Everything scales to zero, n8n included (see the measured bill in
  [Running cost](#running-cost)): it runs on Cloud Run with request-based billing, woken by a Cloud Scheduler OIDC call or a
  Telegram webhook. The deploy pipeline fails if `collector-go` or `analytics-py` is left with a
  non-zero minimum instance count, and Terraform pins n8n to 0.
- **Quality gates.** The project was built test-first, with about 15k lines of tests for about
  7.8k lines of service code. CI runs `go test -race`, `mypy --strict`, an 85% coverage gate, an
  OpenAPI contract test that fails on any drift, Terraform module tests (`terraform test`), and
  the govulncheck, pip-audit, gitleaks and Trivy scanners.

## Architecture

```mermaid
flowchart TD
    SCHED["Cloud Scheduler<br/>0 */6 * * * (OIDC)"] -->|POST /internal/collect| COL
    GCS[("GCS<br/>active-listings.json")] -->|reads catalog| COL
    COL["collector-go<br/>Go 1.27, Cloud Run min=0, max=2, concurrency=8"] -->|rate-limited HTTPS| STORES["Steam / GOG / Epic<br/>BRL + USD"]
    COL -->|PriceCollectedEvent v1.0| TOPIC[["Pub/Sub: raw-game-prices"]]
    TOPIC -->|OIDC push| ANA["analytics-py<br/>Python 3.12, FastAPI, Cloud Run min=0"]
    TOPIC -.->|after 5 failed attempts| DLQ[["raw-game-prices-dlq"]]
    ANA --> NEON[("Neon serverless<br/>PostgreSQL 16")]
    ANA -->|exports after catalog writes| GCS
    DSCHED["Cloud Scheduler<br/>15 */6 * * * (OIDC)"] -->|POST /webhook/spawnops-dispatch-alerts| N8N
    N8N["n8n on Cloud Run (min=0, max=1)<br/>deal-alert-dispatcher"] -->|"GET /api/v1/alerts/pending"| ANA
    N8N -->|"1 delivery/s"| DISCORD["Discord"]
    N8N -->|"1 delivery/s"| TELEGRAM["Telegram"]
    N8N -->|per-channel ack| ANA
    ANA -->|"GET /internal/v1/search on cache miss (OIDC, run.invoker)"| COL
    TELEGRAM -->|"POST /webhook/spawnops-telegram-bot (secret token)"| BOT
    BOT["n8n on Cloud Run<br/>telegram-command-bot"] -->|"/price, /watch"| ANA
    N8N --> N8NDB[("Neon<br/>n8n database")]
```

How the boundaries, invariants, costs and security model fit together:
[docs/architecture.md](docs/architecture.md).

![The deal-alert-dispatcher workflow in the n8n editor: webhook, Google OIDC verification, a 401 branch, then a paced loop that sends each delivery to Discord or Telegram and reports its status](docs/assets/n8n-deal-alert-dispatcher.png)

![The telegram-command-bot workflow in the n8n editor: webhook, owner chat check, then /price to the comparison API or /watch to the catalog, and a Telegram reply](docs/assets/n8n-telegram-command-bot.png)

<sub>The two production workflows in n8n 3.x on Cloud Run. `deal-alert-dispatcher` (top) runs only
for a Cloud Scheduler call with a verified Google OIDC token, sends each pending delivery to
Discord or Telegram one per second and acknowledges it per channel. `telegram-command-bot`
(bottom) answers only the owner's chat: `/price` queries the comparison API and `/watch` adds a
game to the catalog.</sub>

## Running cost

The production bill for 1–6 December 2026 came to R$ 2,49 gross: R$ 1,93 for Cloud Run and
R$ 0,56 for Artifact Registry. That covers everything that ran in those six days: the three Cloud Run services (`collector-go`, `analytics-py` and n8n), the
scheduled collection every 6 hours, on-demand comparisons, alert dispatch and the n8n 3.x upgrade.
The account's free-trial credit covered it, so the net cost was R$ 0,00. n8n adds no always-on
cost: it is billed only while it handles a Cloud Scheduler dispatch (15 minutes after each
collection, 120 a month) or a Telegram command, and its database shares the existing Neon free
tier (per-component estimate in
[docs/architecture.md](docs/architecture.md#finops-serverless-under-us-10month)). A monthly
budget of R$ 60 sends alerts at 50%, 90% and 100% of gross spend. Credits are excluded, so the
free-trial credit cannot hide real usage. Terraform manages the budget as `google_billing_budget`
in [`infra/terraform/environments/prod/budget.tf`](infra/terraform/environments/prod/budget.tf).

<p align="center"><img src="docs/assets/gcp-billing.png" alt="Google Cloud billing overview for 1–6 December 2026: R$ 2,49 cost offset by R$ 2,49 credit, R$ 0,00 total" width="420"></p>

## Tech stack

| Layer | Technologies |
| --- | --- |
| Languages | Go 1.27, Python 3.12, HCL (Terraform), SQL |
| Collector service (`collector-go`) | Go standard library (`net/http`, `log/slog`), `golang.org/x/time/rate` (per-storefront rate limiting), `golang.org/x/sync/errgroup` (bounded worker pools), `google/uuid` |
| Analytics API (`analytics-py`) | FastAPI, Uvicorn, Pydantic v2, SQLAlchemy 2.0 (async) + asyncpg, Alembic, structlog, httpx |
| Data | PostgreSQL 16 (Neon serverless in production), Google Cloud Storage (catalog manifest) |
| Messaging | Google Cloud Pub/Sub (OIDC push subscription, dead-letter topic) |
| Cloud (GCP) | Cloud Run (scale-to-zero), Cloud Scheduler, Pub/Sub, Cloud Storage, Secret Manager, Artifact Registry, IAM, Workload Identity Federation |
| Automation and notifications | n8n 3.x on Cloud Run (official image mirrored to Artifact Registry and scanned with Trivy before each upgrade, webhook-triggered workflows), Discord, Telegram Bot API |
| Infrastructure as Code | Terraform ≥ 1.9 (`google` provider `~> 8.12`), reusable modules |
| Containers | Docker multi-stage builds (distroless non-root image for Go, `python:3.12-slim` for Python), Docker Compose for local development (PostgreSQL + Pub/Sub emulator) |
| CI/CD | GitHub Actions (keyless deploy through WIF), uv (Python dependency management) |
| Testing and quality | pytest, pytest-asyncio, pytest-cov (≥ 85% coverage), `go test -race`, `terraform test`, Ruff, mypy `--strict`, `go vet`, golangci-lint |
| Security scanning | govulncheck, pip-audit, gitleaks, Trivy (filesystem, IaC and container images) |
| Process | Spec-driven development ([Spec Kit](https://github.com/github/spec-kit)), TDD, Conventional Commits |

Dependency manifests: [`services/analytics-py/pyproject.toml`](services/analytics-py/pyproject.toml)
(locked in `uv.lock`) and [`services/collector-go/go.mod`](services/collector-go/go.mod) (checksums
in `go.sum`).


## Repository layout

```text
services/collector-go/     Go collector (cmd/collector, internal/{adapter,catalog,collector,config,domain,httpserver,publisher,search})
services/analytics-py/     FastAPI service (src/spawnops_analytics/{api,core,db,schemas,services}, alembic/, tests/)
workflows/n8n/             deal-alert-dispatcher.json, telegram-command-bot.json (both ship unpublished)
infra/terraform/           modules/{iam-wif,storage-secrets,pubsub,cloud-run,scheduler} + environments/prod
.github/workflows/         ci.yml (all gates + scanners), deploy.yml (keyless WIF deploy)
specs/001-game-price-radar/ Phase 1 spec, plan, research, data model, contracts, tasks, quickstart
specs/002-multistore-price-comparison/ Phase 2 design artifacts (same structure)
specs/003-n8n-cloud-run/   Serverless n8n on Cloud Run design artifacts (no data model)
docs/                      Architecture, API, local development, n8n and deployment guides (EN + PT-BR)
docker-compose.yml         PostgreSQL 16 + Pub/Sub emulator for local development and integration tests
```

## Quick start (local)

```bash
docker compose up -d   # PostgreSQL 16 + Pub/Sub emulator
```

Then follow [docs/local-development.md](docs/local-development.md) to configure `.env.local`, run
the migrations, start both services, trigger a collection and run the quality gates.

## Documentation

| Guide | Contents |
| --- | --- |
| [Architecture](docs/architecture.md) | Data flow, polyglot boundaries, financial invariants, FinOps budget, security model |
| [Engineering decisions](docs/decisions.md) | Eleven trade-offs (context, decision, rejected options, cost accepted) with links to the research records |
| [API](docs/api.md) | Endpoints and auth, store URL allowlist, delivery retries, multi-store comparison |
| [Local development](docs/local-development.md) | Environment, running both services, quality gates |
| [n8n workflows](docs/n8n.md) | n8n on Cloud Run, alert dispatcher, Telegram command bot, webhook registration and smoke tests |
| [Deployment](docs/deployment.md) | Staged Terraform bootstrap (including n8n and its owner account), secrets, GitHub variables, production verification |
| [Security policy](SECURITY.md) | How to report a vulnerability |

## Lessons from production

Running the stack in production surfaced problems that the test suites could not:

- **Cloud Run could not import the official n8n image.** Its layers mix gzip and zstd
  compression, and the deploy failed with `ContainerImageImportFailed`. Production runs a
  gzip-recompressed mirror in Artifact Registry instead. The upstream image ships with HIGH
  findings that SpawnOps cannot patch, so the mirror has its own tiered Trivy gate
  ([decision 11](docs/decisions.md#11-the-n8n-image-is-an-upstream-mirror-with-a-tiered-trivy-gate)).
- **Scale-to-zero starved n8n's database pool.** With CPU allocated only during requests, n8n
  3.x background jobs exhausted the default connection pool while the CPU was throttled, and
  webhooks answered HTTP 503 `Database is not ready`. A larger pool with longer timeouts
  ([#24](https://github.com/Jos3Vitor34/spawn-ops/pull/24)) and turning off n8n's durable scheduler, unused because Cloud Scheduler
  triggers the workflows ([#25](https://github.com/Jos3Vitor34/spawn-ops/pull/25)), removed the errors. Always-allocated CPU would also
  have fixed it, and was rejected on cost.
- **A cheap trigger kept the database awake.** Each n8n wake-up keeps Neon's compute active for
  about 20 minutes, so a dispatch every 30 minutes kept it active most of the day. The dispatcher
  now runs 15 minutes after each collection (about 10 compute-hours a month), and Terraform can
  pause it with one variable ([#26](https://github.com/Jos3Vitor34/spawn-ops/pull/26)).

## Known limitations

- **Three storefronts.** Steam, GOG and Epic Games Store. Nuuvem was dropped because its website
  answers non-browser clients with an anti-bot challenge (see
  [decision 10](docs/decisions.md#10-storefront-integration-uses-public-json-endpoints-and-nuuvem-was-dropped)).
- **Relevance ranking is lexical.** The comparison ranks offers by how well the title matches the
  query's words, then paid before free, then price. It does not understand abbreviations or
  synonyms, and Steam search results are not filtered by product type. A DLC whose title contains
  every query word ranks right after an exact title match, and for a partial query such as
  `cyberpunk` a cheaper DLC can rank above the base game.
- **Catalog prices can be up to 6 hours old.** Scheduled collection runs every 6 hours; only the
  comparison endpoint queries the storefronts live.
- **Cold starts.** Scale-to-zero trades the latency of the first request for cost. A Telegram
  command that wakes n8n, `analytics-py` and `collector-go` in turn can take up to about 30 s.
- **n8n runs as a single instance.** Without a queue broker, n8n keeps in-process state, so the
  service is capped at one instance. Terraform provisions the service, but the workflows and
  their credentials are imported and configured in the n8n editor.
- **The per-caller rate limit is keyed by client IP.** Callers behind the same NAT share one
  budget.

## Spec-driven development

This repository follows [Spec Kit](https://github.com/github/spec-kit). The design artifacts for
Phase 1 are in [`specs/001-game-price-radar/`](specs/001-game-price-radar/), for Phase 2 in
[`specs/002-multistore-price-comparison/`](specs/002-multistore-price-comparison/) and for
serverless n8n in [`specs/003-n8n-cloud-run/`](specs/003-n8n-cloud-run/): spec, plan, research
decisions, data model (where there is one), contracts, tasks and quickstart. The governing rules are in the
project constitution, [`.specify/memory/constitution.md`](.specify/memory/constitution.md).

The code was written with AI coding agents inside this process. One agent (Antigravity) drafts the
Spec Kit artifacts, and another (Claude Code) implements the approved tasks test-first and runs the
quality gates. I set the requirements, approve each design, merge every pull request after green
CI and operate production. The agents' instructions are versioned in [`GEMINI.md`](GEMINI.md) and
[`CLAUDE.md`](CLAUDE.md).

## License

Licensed under the [Apache License 2.0](LICENSE).
