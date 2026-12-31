# Local development and quality gates

> Português: [local-development.pt-BR.md](local-development.pt-BR.md)

Run the services locally against PostgreSQL 16 and the Pub/Sub emulator, then run the same gates as CI.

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

```bash
cp .env.example .env.local   # from the repository root
```

[`.env.example`](../.env.example) lists the settings of the services, with local-only defaults that
work with `docker-compose.yml`. Git ignores `.env.local`. Never commit real credentials.

No service reads `.env.local` by itself. Export it into each terminal before you start a
service; the relative manifest paths assume that you then `cd` into the service directory:

```bash
set -a; . ./.env.local; set +a   # from the repository root
```

The services fail closed on Cloud Run (`K_SERVICE` set) when they see local-only settings:
- `analytics-py` refuses `PUBSUB_OIDC_VERIFY=false` and `COLLECTOR_OIDC_ENABLED=false`;
- `collector-go` refuses `CATALOG_MANIFEST_PATH`, `PUBSUB_EMULATOR_HOST` and
  `STORAGE_EMULATOR_HOST`;
- `telegram-bot-go` refuses `ALLOW_INSECURE_ANALYTICS_URL=true`.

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

Start `telegram-bot-go` and send it a command as Telegram would:

```bash
# Terminal 4: telegram-bot-go (from the repository root)
set -a; . ./.env.local; set +a
cd services/telegram-bot-go
PORT=8081 go run ./cmd/telegram-bot

# Any terminal with .env.local exported (step 2)
curl -X POST http://127.0.0.1:8081/webhook/telegram \
  -H "X-Telegram-Bot-Api-Secret-Token: ${TELEGRAM_WEBHOOK_SECRET}" \
  -d '{"update_id":1,"message":{"chat":{"id":123456789},"text":"/price hades"}}'
```

It answers `{"ok":true}`. With the fake token of `.env.example`, Telegram rejects the reply and the log
shows `telegram_reply_failed`. To see the replies, set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_OWNER_CHAT_ID`
in `.env.local` to a test bot of your own and your chat with it. Repeat the request with another
`update_id`, because the bot ignores one that it has already seen.

The full end-to-end validation scenarios (catalog and auth, collection and log correlation,
idempotent ingestion and alert suppression, currency-grouped queries and delivery acks) are in
[`specs/001-game-price-radar/quickstart.md`](../specs/001-game-price-radar/quickstart.md). The
Phase 2 scenarios (comparison, caching and rate limiting, cross-store context, `/watch`, retry
backoff, `dead_letter` and the URL allowlist) are in
[`specs/002-multistore-price-comparison/quickstart.md`](../specs/002-multistore-price-comparison/quickstart.md).

## Quality gates

All gates must pass before a commit or merge. CI enforces them in `.github/workflows/ci.yml`.
CodeQL runs only on GitHub (`.github/workflows/codeql.yml`) and reports to code scanning.

```bash
# Go (in services/collector-go/ and in services/telegram-bot-go/)
# CI also requires at least 85% total statement coverage in each
go vet ./... && golangci-lint run && go test -race -cover ./... && govulncheck ./...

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
