# Quickstart & End-to-End Validation Guide: SpawnOps (Phase 1)

**Feature**: `001-game-price-radar`  
**References**: [spec.md](./spec.md) | [plan.md](./plan.md) | [data-model.md](./data-model.md) | [contracts/](./contracts/)

This guide describes how to run SpawnOps locally and execute end-to-end validation scenarios covering User Stories P1–P3, financial/currency invariants, idempotency, and all constitutional quality gates.

---

## 1. Prerequisites

- **Go** `1.26+` (`golangci-lint`, `govulncheck`)
- **Python** `3.12+` with `uv` or `venv` (`ruff`, `mypy`, `pytest`, `pytest-cov`, `pip-audit`)
- **PostgreSQL 16** (local Docker container or a Neon development branch)
- **Google Cloud Pub/Sub Emulator** (or Docker image `gcr.io/google.com/cloudsdktool/google-cloud-cli:emulators`)
- **Terraform** `1.9+` (for IaC validation)
- **Security scanners**: `gitleaks`, `trivy`

---

## 2. Local Environment Setup

1. **Start local dependencies** (PostgreSQL 16 + Pub/Sub Emulator) via Docker Compose or standalone containers.
2. **Configure environment variables** (never commit secrets; use `.env.local` ignored by git):
   - `analytics-py`:
     - `DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/spawnops`
     - `DIRECT_DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/spawnops`
     - `OPERATOR_API_TOKEN=local-dev-operator-token`
     - `CATALOG_MANIFEST_LOCAL_PATH=../../.local/active-listings.json`
     - `PUBSUB_OIDC_VERIFY=false` *(local emulator mode only; MUST remain `true` in production)*
     - `MAJOR_DISCOUNT_THRESHOLD=50`
   - `collector-go`:
     - `CATALOG_MANIFEST_PATH=../../.local/active-listings.json`
     - `PUBSUB_EMULATOR_HOST=localhost:8085`
     - `GCP_PROJECT_ID=spawnops-local`
     - `PUBSUB_TOPIC_ID=raw-game-prices`
     - `MAX_CONCURRENCY=10`
3. **Run Alembic migrations** from `services/analytics-py/`:
   ```bash
   alembic upgrade head
   ```
4. **Start both services** in separate terminals:
   - `services/analytics-py/`: `uvicorn spawnops_analytics.main:app --host 0.0.0.0 --port 8000`
   - `services/collector-go/`: `go run ./cmd/collector`

---

## 3. End-to-End Validation Scenarios

### Scenario 1 — Catalog Registration, Pause/Resume & Auth Boundary (P1, `FR-001`–`FR-004a`)
1. Call `POST /api/v1/games` **without** `Authorization: Bearer` → expect `401 Unauthorized`.
2. Call `POST /api/v1/games` **with** `Authorization: Bearer local-dev-operator-token` registering a game with:
   - Steam listing (`external_id: "1245620"`, `currency: "BRL"`, `target_price_cents: 15000`)
   - GOG listing (`external_id: "1453375253"`, `currency: "USD"`, `target_price_cents: null`)
   → expect `201 Created` and verify `active-listings.json` manifest is updated with both listings.
3. Call `PATCH /api/v1/listings/{gog_listing_id}` with `{"status": "paused"}` → expect `200 OK` and verify `active-listings.json` now contains only the active Steam listing.

### Scenario 2 — Scheduled Collection & Pub/Sub Event Publishing (P1, `FR-005`–`FR-008`)
1. Trigger `POST http://localhost:8080/internal/collect`.
2. Verify `200 OK` JSON summary (`published_events >= 1`, `trace_id` populated) and structured JSON logs from `log/slog` containing both `trace_id` and `event_id`.
3. Verify the published payload matches [pubsub-raw-game-prices.schema.json](./contracts/pubsub-raw-game-prices.schema.json) with integer-only `base_price_cents` and `final_price_cents` and ISO 4217 `currency`.

### Scenario 3 — Idempotent Ingestion, Deal Intelligence & Strict State-Change Suppression (P2, `FR-009`–`FR-014`)
1. Deliver a baseline snapshot (`base_price_cents: 24990, final_price_cents: 24990, discount_percent: 0`) to `POST /internal/pubsub/price-collected` → expect `200 OK`, 1 row in `price_snapshots`, **0** alerts (baseline does not trigger All-Time Historical Low).
2. Deliver a discounted snapshot (`base_price_cents: 24990, final_price_cents: 12495, discount_percent: 50`) → expect `200 OK`, **1** consolidated `price_alerts` row with `triggered_rules: ["all_time_low", "target_price_reached", "major_discount_drop"]`, and **2** `alert_deliveries` rows (`discord`, `telegram`, both `pending`).
3. Re-deliver the **exact same `event_id`** → expect `200 OK`, **0** new snapshots, **0** new alerts (`SC-004`).
4. Deliver a **new `event_id`** at the **same** `12495` price → expect `200 OK`, new snapshot recorded in history, **0** new alerts (strict state-change suppression `FR-014`, `SC-006`).
5. Deliver a snapshot at `24990` (promotion ended) followed by a drop to `14000` → expect `last_alerted_price_cents` reset on rise and new alert emitted on subsequent drop.

### Scenario 4 — Currency Isolation, Queries & n8n Delivery Ack (P3, `FR-011`, `FR-015`–`FR-019`)
1. Call `GET /api/v1/deals` (unauthenticated) → verify deals are strictly grouped by `BRL` and `USD` with no cross-currency mixing.
2. Call `GET /api/v1/games/{game_id}/history` → verify chronological snapshots and historical-low flags.
3. Call `GET /api/v1/alerts/pending` → verify pending deliveries for `discord` and `telegram`.
4. Simulate n8n reporting Discord success (`POST /api/v1/alerts/{alert_id}/deliveries/discord` with `{"status": "delivered"}`) and Telegram temporary failure (`{"status": "failed", "error_message": "502 Bad Gateway"}`) → verify Discord is marked `delivered` (and excluded from future pending queries) while Telegram remains eligible for retry.

---

## 4. Constitutional Pre-Commit & CI Quality Gates

Run before every commit or pull request:

```bash
# Go (services/collector-go/)
go vet ./...
golangci-lint run
go test -race ./...
govulncheck ./...

# Python (services/analytics-py/)
ruff check .
ruff format --check .
mypy --strict .
pytest --cov --cov-fail-under=85
pip-audit

# Terraform (infra/terraform/)
terraform fmt -check -recursive
terraform validate

# Repository-wide DevSecOps
gitleaks detect --source .
trivy fs .
trivy image --exit-code 1 --severity HIGH,CRITICAL spawnops-collector-go:local
trivy image --exit-code 1 --severity HIGH,CRITICAL spawnops-analytics-py:local
```
