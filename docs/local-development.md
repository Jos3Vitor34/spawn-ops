# Local development and quality gates

> Português: [local-development.pt-BR.md](local-development.pt-BR.md)

Run both services locally against PostgreSQL 16 and the Pub/Sub emulator, then run the same gates as CI.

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
NUUVEM_ENABLED=false              # see docs/api.md, "Multi-store price comparison"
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
[`specs/001-game-price-radar/quickstart.md`](../specs/001-game-price-radar/quickstart.md). The
Phase 2 scenarios (comparison, caching and rate limiting, cross-store context, `/watch`, retry
backoff, `dead_letter` and the URL allowlist) are in
[`specs/002-multistore-price-comparison/quickstart.md`](../specs/002-multistore-price-comparison/quickstart.md).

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
