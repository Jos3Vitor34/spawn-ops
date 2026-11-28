# SpawnOps — Game Price Radar

> Português: [README.pt-BR.md](README.pt-BR.md)

SpawnOps tracks game prices on digital storefronts (Steam and GOG in Phase 1), keeps an exact
price history in integer cents per currency, detects real deals (all-time historical low, target
price reached, major discount drop), and notifies Discord and Telegram, without sending the same
alert twice.

It is a **100% serverless, event-driven polyglot monorepo on Google Cloud**, designed to run for
**less than US$ 10.00/month** (projected US$ 0.00–1.50).

---

## Table of contents

1. [Architecture](#architecture)
2. [Polyglot boundaries](#polyglot-boundaries)
3. [Data and financial invariants](#data-and-financial-invariants)
4. [FinOps: serverless under US$ 10/month](#finops-serverless-under-us-10month)
5. [Repository layout](#repository-layout)
6. [Local development](#local-development)
7. [API endpoints](#api-endpoints)
8. [n8n alert workflow](#n8n-alert-workflow)
9. [Production deployment (two-stage Terraform bootstrap)](#production-deployment-two-stage-terraform-bootstrap)
10. [Quality gates](#quality-gates)
11. [Security model](#security-model)
12. [Spec-driven development](#spec-driven-development)
13. [License](#license)

---

## Architecture

```mermaid
flowchart TD
    SCHED["Cloud Scheduler<br/>0 */6 * * * (OIDC)"] -->|POST /internal/collect| COL
    GCS[("GCS<br/>active-listings.json")] -->|reads catalog| COL
    COL["collector-go<br/>Go 1.26, Cloud Run min=0, max=1, concurrency=1"] -->|rate-limited HTTPS| STORES["Steam / GOG<br/>BRL + USD"]
    COL -->|PriceCollectedEvent v1.0| TOPIC[["Pub/Sub: raw-game-prices"]]
    TOPIC -->|OIDC push| ANA["analytics-py<br/>Python 3.12, FastAPI, Cloud Run min=0"]
    TOPIC -.->|after 5 failed attempts| DLQ[["raw-game-prices-dlq"]]
    ANA --> NEON[("Neon serverless<br/>PostgreSQL 16")]
    ANA -->|exports after catalog writes| GCS
    N8N["n8n<br/>deal-alert-dispatcher"] -->|"GET /api/v1/alerts/pending (every 30 min)"| ANA
    N8N -->|"1 delivery/s"| DISCORD["Discord"]
    N8N -->|"1 delivery/s"| TELEGRAM["Telegram"]
    N8N -->|per-channel ack| ANA
```

The same flow as text:

```text
Cloud Scheduler (0 */6 * * *, OIDC)
  └─► POST /internal/collect ──► collector-go (Cloud Run, min=0, max=1, concurrency=1)
                                    │ reads active-listings.json from GCS (R-001)
                                    │ rate-limited HTTP: Steam (2s interval) & GOG (500ms interval)
                                    ▼ publishes PriceCollectedEvent
                         Pub/Sub: raw-game-prices (DLQ: raw-game-prices-dlq, max 5 attempts)
                                    │ OIDC push → POST /internal/pubsub/price-collected
                                    ▼
                         analytics-py (Cloud Run, min=0)
                                    ├─► Neon serverless PostgreSQL 16
                                    ├─► GCS active-listings.json (exported after catalog writes)
                                    └─◄ n8n polls pending alerts every 30 min ──► Discord & Telegram
```

## Polyglot boundaries

| Component | Path | Responsibility |
| --- | --- | --- |
| `collector-go` | `services/collector-go/` | Concurrent HTTP price collection only: a bounded worker pool per storefront, per-domain rate limiters, exponential backoff with full jitter. It reads the catalog from the GCS manifest and publishes to Pub/Sub. |
| `analytics-py` | `services/analytics-py/` | Domain logic, persistence, and REST APIs: FastAPI, Pydantic v2 (strict), async SQLAlchemy 2.0, Alembic. It runs the deal engine, ingests events idempotently, exports the catalog manifest, and serves the operator and public APIs. |
| Pub/Sub | `raw-game-prices` + `raw-game-prices-dlq` | The **only** channel between the two services. Push deliveries carry Google-signed OIDC tokens. |
| Cloud Scheduler | `infra/terraform/modules/scheduler` | Triggers a collection every 6 hours. |
| n8n | `workflows/n8n/` | Alert orchestration and outbound Discord/Telegram notifications. |
| Terraform | `infra/terraform/` | All GCP resources, IAM, and Workload Identity Federation. No click-ops. |

**Zero synchronous coupling (R-001):** `collector-go` never calls `analytics-py` over HTTP. When
the catalog changes, `analytics-py` exports `active-listings.json` to GCS, and the collector reads
that manifest at the start of each cycle.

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
- **Observability.** Both services log structured JSON (`log/slog` and `structlog`) with
  `trace_id` and `event_id` on every entry. Both IDs are propagated across Pub/Sub as message
  attributes.

## FinOps: serverless under US$ 10/month

| Component | Configuration | Expected usage | Est. cost (USD/month) |
| --- | --- | --- | --- |
| Cloud Run `collector-go` | min 0, max 1, concurrency 1, timeout 630s, 256Mi, 1 vCPU | 120 runs/month × ~30s | $0.00 (free tier) |
| Cloud Run `analytics-py` | min 0, max 5, 512Mi, 1 vCPU | ~2,500–5,000 requests/month (includes 30-min n8n polling) | $0.00 (free tier) |
| Cloud Scheduler | 1 job (`0 */6 * * *`) | 1 job | $0.00 (3 free jobs) |
| Pub/Sub | topic + DLQ + DLQ pull subscription | < 100 MB/month | $0.00 (10 GB free) |
| Cloud Storage | `active-listings.json` | < 1 MB | $0.00 |
| Secret Manager | 3 active secret versions | < 1,000 accesses/month | $0.00 (6 free versions) |
| Artifact Registry | 2 images, keep the 3 latest versions | < 0.4 GB | $0.00 (0.5 GB free) |
| Neon PostgreSQL 16 | free tier, `-pooler` endpoint | ~35 MB, ~30–35 CU-h/month | $0.00 (0.5 GB / 190 CU-h free) |
| Contingency | logging / egress | minimal | $0.00–1.50 |
| **Total** | **scale-to-zero everywhere** | | **$0.00–1.50** |

Guardrails: every Cloud Run service runs with `min-instances=0`, and `deploy.yml` fails a
deployment that leaves a non-zero minimum. There is no Cloud SQL and no always-on compute. The
n8n poll runs every 30 minutes with `limit=20` so Neon can auto-suspend between polls.

## Repository layout

```text
services/collector-go/     Go collector (cmd/collector, internal/{adapter,catalog,collector,config,domain,httpserver,publisher})
services/analytics-py/     FastAPI service (src/spawnops_analytics/{api,core,db,schemas,services}, alembic/, tests/)
workflows/n8n/             deal-alert-dispatcher.json (ships inactive)
infra/terraform/           modules/{iam-wif,storage-secrets,pubsub,cloud-run,scheduler} + environments/prod
.github/workflows/         ci.yml (all gates + scanners), deploy.yml (keyless WIF deploy)
specs/001-game-price-radar/ spec, plan, research, data model, contracts, tasks, quickstart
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
```

`collector-go`:

```bash
CATALOG_MANIFEST_PATH=../../.local/active-listings.json
PUBSUB_EMULATOR_HOST=127.0.0.1:8085
GCP_PROJECT_ID=spawnops-local
PUBSUB_TOPIC_ID=raw-game-prices
MAX_CONCURRENCY=10
```

Neither service reads `.env.local` by itself. Export it into each terminal before you start a
service; the relative manifest paths assume that you then `cd` into the service directory:

```bash
set -a; . ./.env.local; set +a   # from the repository root
```

Both services fail closed on Cloud Run (`K_SERVICE` set) when they see local-only settings:
- `analytics-py` refuses `PUBSUB_OIDC_VERIFY=false`;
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
[`specs/001-game-price-radar/quickstart.md`](specs/001-game-price-radar/quickstart.md).

## API endpoints

`analytics-py` ([OpenAPI contract](specs/001-game-price-radar/contracts/analytics-api.openapi.yaml)):

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` | `/health` | public | Liveness and readiness (use this path on the public Cloud Run URL) |
| `GET` | `/healthz` | public | Same probe, kept for compatibility; the Google Front End answers it with a 404 on public Cloud Run URLs |
| `GET` | `/api/v1/games` | public | List tracked games and listings |
| `POST` | `/api/v1/games` | operator | Register a game with optional listings |
| `POST` | `/api/v1/games/{game_id}/listings` | operator | Add a storefront listing |
| `PATCH` | `/api/v1/listings/{listing_id}` | operator | Pause/resume a listing or update/clear its target price |
| `GET` | `/api/v1/games/{game_id}/history` | public | Chronological price history |
| `GET` | `/api/v1/deals` | public | Current deals grouped and ranked by currency |
| `GET` | `/api/v1/alerts` | public | Alerts and per-channel delivery status |
| `GET` | `/api/v1/alerts/pending` | public | Pending or retryable deliveries for n8n (oldest first, `limit`) |
| `POST` | `/api/v1/alerts/{alert_id}/deliveries/{channel}` | operator | n8n delivery ack (`delivered` / `failed` + sanitized `error_message`) |
| `POST` | `/internal/pubsub/price-collected` | Google OIDC | Pub/Sub push endpoint (signature, issuer, audience and SA email verified) |

"operator" means `Authorization: Bearer <OPERATOR_API_TOKEN>`, compared in constant time.

`collector-go` ([internal contract](specs/001-game-price-radar/contracts/collector-internal.openapi.yaml)):
`GET /healthz` and `POST /internal/collect`. In production the collector uses internal-only
ingress and requires `roles/run.invoker`, which only the Cloud Scheduler service account holds.

## n8n alert workflow

`workflows/n8n/deal-alert-dispatcher.json` ships **inactive**. Each execution:

1. runs every **30 minutes** and fetches `GET /api/v1/alerts/pending?limit=20&max_attempts=5`;
2. expands each alert into one item per dispatchable delivery (`discord`, `telegram`) and formats
   prices from integer cents without floats;
3. sends the deliveries **one at a time with a 1-second pause** (Loop Over Items + Wait) to stay
   within Discord and Telegram rate limits;
4. acks each channel through `POST /api/v1/alerts/{alert_id}/deliveries/{channel}`. A failed ack
   carries only a sanitized summary such as `Discord webhook delivery failed` or
   `Telegram Bot API HTTP 400`, never webhook URLs, bot tokens or raw errors, because
   `last_error` is publicly readable.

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
     stack trace. In practice this is usually `Discord webhook delivery failed` or
     `Telegram Bot API delivery failed`; the label includes the HTTP status only when n8n
     exposes it;
   - the alert stays in `/alerts/pending` for a retry (up to `max_attempts=5`).
3. **Valid delivery.** Restore the correct credential and configuration, and execute again.
   Confirm that:
   - the message arrives with correct prices, for example `R$ 124,95` or `US$ 4.99`;
   - `GET /api/v1/alerts` shows both deliveries as `delivered`;
   - the alert no longer appears in `/alerts/pending`.
4. Only then toggle the workflow to **Active**.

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
- the Cloud Scheduler job.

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
`min-instances=0`, and verifies the scale-to-zero guardrail.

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
```

Then import and smoke-test the n8n workflow as described in [n8n alert workflow](#n8n-alert-workflow).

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
  - `/internal/collect`: Cloud Run IAM.
  - `/internal/pubsub/price-collected`: Google OIDC JWT verification of signature, issuer,
    audience and service account email.
  - Operator writes and delivery acks: a Bearer token compared in constant time.
- **Strict validation.** Every payload is schema-validated (Pydantic strict mode, JSON Schema
  contracts) before any state change.
- **Supply chain.** The pipelines run `govulncheck`, `pip-audit`, `gitleaks`, `trivy fs`,
  `trivy config` and `trivy image`. Containers run as non-root (the collector on distroless).

## Spec-driven development

This repository follows [Spec Kit](https://github.com/github/spec-kit). The design artifacts for
Phase 1 are in [`specs/001-game-price-radar/`](specs/001-game-price-radar/): spec, plan,
research decisions, data model, contracts, tasks and quickstart. The governing rules are in the
project constitution, [`.specify/memory/constitution.md`](.specify/memory/constitution.md).

## License

Licensed under the [Apache License 2.0](LICENSE).
