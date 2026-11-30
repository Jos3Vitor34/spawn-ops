# Quickstart & End-to-End Validation Guide (Phase 2)

**Feature**: `002-multistore-price-comparison`  
**References**: [plan.md](./plan.md) · [data-model.md](./data-model.md) · [analytics-api.openapi.yaml](./contracts/analytics-api.openapi.yaml) · [collector-internal.openapi.yaml](./contracts/collector-internal.openapi.yaml)

This guide documents runnable validation scenarios and mandatory quality gates proving all Phase 2 user stories (US1–US4) work end-to-end locally before deployment.

---

## Prerequisites

- Go `1.26+` (`go`, `golangci-lint`, `govulncheck`)
- Python `3.12+` with `uv` (`ruff`, `mypy`, `pytest`, `pip-audit`)
- Docker (for local PostgreSQL 16 test instance)
- Terraform `>= 1.9`

---

## 1. Local Environment Setup

Start a local PostgreSQL 16 database and apply Alembic migrations (`0001` + `0002`):

```bash
docker run --rm -d --name spawnops-pg16 \
  -e POSTGRES_USER=spawnops -e POSTGRES_PASSWORD=spawnops -e POSTGRES_DB=spawnops \
  -p 5432:5432 postgres:16-alpine

cd services/analytics-py
export DATABASE_URL="postgresql+asyncpg://spawnops:spawnops@localhost:5432/spawnops"
export OPERATOR_API_TOKEN="local-dev-operator-token"
export COLLECTOR_SEARCH_URL="http://localhost:8080"
export COLLECTOR_OIDC_ENABLED="false"
uv run alembic upgrade head
```

Start `collector-go` locally in a separate terminal:

```bash
cd services/collector-go
export PORT=8080
export SEARCH_STOREFRONT_TIMEOUT="4s"
go run ./cmd/collector
```

Start `analytics-py` locally:

```bash
cd services/analytics-py
uv run uvicorn spawnops_analytics.main:app --host 127.0.0.1 --port 8000
```

---

## 2. End-to-End Validation Scenarios

### Scenario A (US1): On-Demand Multi-Store Comparison, Caching & Rate Limiting

1. **Cold comparison search (cache miss)**:
   ```bash
   curl -s "http://127.0.0.1:8000/api/v1/prices/compare?q=Hollow%20Knight" | jq '{cache_hit, partial_failure, currencies: (.offers_by_currency | keys), statuses: .storefront_statuses}'
   ```
   - **Expected**: HTTP `200`, `cache_hit: false`, offers grouped separately under `BRL` and `USD`, ranked lowest `final_price_cents` first, integer cents only, at most 5 offers per storefront per currency.

2. **Repeat normalized search within 20 minutes (cache hit)**:
   ```bash
   curl -s "http://127.0.0.1:8000/api/v1/prices/compare?q=%20%20hollow%20%20knight%20" | jq '{cache_hit, normalized_query}'
   ```
   - **Expected**: HTTP `200`, `cache_hit: true` (when the prior search had `partial_failure: false`), `normalized_query: "hollow knight"`, served in `< 1s` without hitting upstream storefronts.

3. **Currency-specific skip (Nuuvem on USD)**:
   ```bash
   curl -s "http://127.0.0.1:8000/api/v1/prices/compare?q=Hollow%20Knight&currency=USD" | jq '{currencies: (.offers_by_currency | keys), nuuvem: [.storefront_statuses[] | select(.storefront=="nuuvem")]}'
   ```
   - **Expected**: Only `USD` key present; Nuuvem status is `skipped` with zero error and zero `BRL` offers.

4. **Per-caller rate limit enforcement (10 req/min)**:
   - Execute 11 rapid requests to `GET /api/v1/prices/compare?q=Portal`.
   - **Expected**: Requests 1–10 return HTTP `200`; request 11 returns HTTP `429` with a positive integer `Retry-After` header.

### Scenario B (US2): Multi-Store Catalog & Same-Currency Cross-Store Alert Context

1. Register a game with active `BRL` listings on `steam` and `nuuvem`, plus a `USD` listing on `gog` via `POST /api/v1/games` (with `Authorization: Bearer local-dev-operator-token`).
2. Ingest a recent `available` snapshot (`collected_at` within 24h) for Nuuvem `BRL` at `6990` cents and GOG `USD` at `1500` cents.
3. Ingest a qualifying deal-triggering snapshot for Steam `BRL` at `7990` cents.
4. Query `GET /api/v1/alerts/pending`.
   - **Expected**: The Steam `BRL` alert includes `cross_store_context` identifying `nuuvem` at `6990` cents with `is_best_tracked_price: false` and `cheapest_competing_collected_at`, while excluding the GOG `USD` listing.

### Scenario C (US3): Idempotent `/watch` Registration & Telegram Command Workflow

1. Invoke `POST /api/v1/catalog/watch` with Bearer auth:
   ```bash
   curl -s -X POST http://127.0.0.1:8000/api/v1/catalog/watch \
     -H "Authorization: Bearer local-dev-operator-token" \
     -H "Content-Type: application/json" \
     -d '{"storefront":"nuuvem","external_id":"cyberpunk-2077","currency":"BRL","target_price_cents":7500}'
   ```
   - **Expected**: HTTP `201` with `action: "created"` and allowlisted `store_url` (`https://www.nuuvem.com/br-pt/item/cyberpunk-2077` or cached URL).
2. Repeat the exact same request with `target_price_cents: 6500`.
   - **Expected**: HTTP `200` with `action: "updated"` (idempotent update, no duplicate listing).
3. Validate `workflows/n8n/telegram-command-bot.json` imports cleanly in n8n and verify:
   - Authorized owner chat ID receives formatted `/price` (`/preco`) and `/watch` replies.
   - Unauthorized chat ID is silently ignored on the false branch with zero API calls.

### Scenario D (US4): Delivery Retry Backoff, `dead_letter`, URL Allowlist & Artifact Retention

1. **URL allowlist rejection (`FR-019`)**:
   - Submit `POST /api/v1/games` with `storefront: "nuuvem"` and `store_url: "https://store.steampowered.com.evil.com/item/x"` or `"http://www.nuuvem.com/br-pt/item/x"`.
   - **Expected**: HTTP `422 Unprocessable Entity`, zero DB rows written.
2. **Exponential backoff & `dead_letter` (`FR-015`–`FR-017`)**:
   - Record 4 consecutive `failed` acks via `POST /api/v1/alerts/{id}/deliveries/telegram`: verify `next_retry_at` advances by `5m -> 30m -> 2h -> 6h` and `GET /api/v1/alerts/pending` excludes the alert while `next_retry_at > NOW()`.
   - Record a 5th `failed` ack: verify `status == "dead_letter"`, `next_retry_at == null`, and it never reappears in `GET /api/v1/alerts/pending`.
3. **Artifact Registry retention (`FR-020`)**:
   - Verify `infra/terraform/modules/cloud-run/main.tf` declares `cleanup_policy_dry_run = false` with `keep-latest-3` (`keep_count = 3`) and `delete-older`.

---

## 3. Mandatory Quality Gates (Constitution Principle V)

```bash
# Go gates
cd services/collector-go
go vet ./...
golangci-lint run
go test -race ./...
govulncheck ./...

# Python gates
cd ../analytics-py
uv run ruff check .
uv run ruff format --check .
uv run mypy --strict src tests
uv run pytest --cov --cov-fail-under=85
uv run pip-audit

# Terraform gates
cd ../../infra/terraform/environments/prod
terraform fmt -check -recursive ../..
terraform validate
```
