# Quickstart, Cutover & Rollback Runbook: Standalone Go Telegram Command Bot

**Feature**: `005-telegram-bot-go` | **Date**: 2026-12-31 | **Constitution**: `v2.0.0`

---

## 1. Local Quality & TDD Verification

Run from `services/telegram-bot-go/`:

```bash
go mod verify
go vet ./...
golangci-lint run
go test -race -count=1 -covermode=atomic -coverprofile=coverage.out ./...
go tool cover -func=coverage.out | tail -n 1
go run golang.org/x/vuln/cmd/govulncheck@v1.10.0 ./...
```

Run container build & Trivy scan from the repository root:

```bash
docker build -t telegram-bot-go:local services/telegram-bot-go
trivy image --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 telegram-bot-go:local
```

Run Terraform offline checks from `infra/terraform/`:

```bash
terraform fmt -check -recursive
terraform -chdir=modules/storage-secrets validate
terraform -chdir=modules/iam-wif validate
terraform -chdir=modules/cloud-run test
terraform -chdir=modules/monitoring test
terraform -chdir=environments/prod validate
```

---

## 2. Production Bootstrap (Terraform-First, Before First Deploy)

1. Add `telegram_owner_chat_id = "<your_private_numeric_chat_id>"` to your gitignored `infra/terraform/environments/prod/telegram.auto.tfvars` (or existing gitignored `*.auto.tfvars`). Use your **private** Telegram chat ID (in a group chat, any member could issue `/price` or `/watch`). Never commit this file.
2. Create the new secret shells and `sa-telegram-bot` IAM bindings first:
   ```bash
   terraform -chdir=infra/terraform/environments/prod apply \
     -target=module.storage_secrets \
     -target=module.iam_wif
   ```
3. Populate the two new Secret Manager secrets out-of-band (generate a fresh 48-char `[A-Za-z0-9_-]` webhook secret, or reuse the existing one without trailing newlines; if you ever rotate or replace a version, destroy superseded versions with `gcloud secrets versions destroy <N> --secret=<NAME>` so only the 7 active versions remain billed):
   ```bash
   printf '%s' '<YOUR_TELEGRAM_BOT_TOKEN>' | gcloud secrets versions add TELEGRAM_BOT_TOKEN --data-file=-
   printf '%s' '<YOUR_32_PLUS_CHAR_WEBHOOK_SECRET>' | gcloud secrets versions add TELEGRAM_WEBHOOK_SECRET --data-file=-
   ```
4. Apply the full production plan (provisions `telegram-bot-go` on the placeholder image and adds it to Cloud Monitoring's `5xx` alert policy & operations dashboard):
   ```bash
   terraform -chdir=infra/terraform/environments/prod apply
   ```
5. Merge the Feature `005` PR to `main` so `.github/workflows/deploy.yml` builds, Trivy-scans, pushes, deploys `telegram-bot-go`, checks `min-instances=0`, and smoke-checks `GET <telegram_bot_uri>/health`.

---

## 3. Zero-Downtime Cutover via `setWebhook`

Keep the legacy `SpawnOps — Telegram Command Bot` workflow intact in the production n8n UI until Step 4 passes.

1. Read the Cloud Run URL from Terraform output:
   ```bash
   BOT_URI=$(terraform -chdir=infra/terraform/environments/prod output -raw telegram_bot_uri)
   ```
2. Point Telegram's webhook at `telegram-bot-go` (passing the secret token via header/JSON, never logging the bot token):
   ```bash
   curl --fail --silent --show-error -X POST \
     "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/setWebhook" \
     -H "Content-Type: application/json" \
     -d "{\"url\":\"${BOT_URI}/webhook/telegram\",\"secret_token\":\"${TELEGRAM_WEBHOOK_SECRET}\",\"allowed_updates\":[\"message\"]}"
   ```
3. Confirm webhook registration:
   ```bash
   curl --fail --silent --show-error \
     "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/getWebhookInfo"
   ```
   Verify `url` equals `${BOT_URI}/webhook/telegram` and `last_error_message` is absent.

---

## 4. Live Verification (`SC-001` & `SC-002`)

1. Wait until `telegram-bot-go` has scaled to zero (`0` active instances), then send `/price hades` from the owner's Telegram chat and time the reply:
   - Expected: complete BRL + USD top-5 reply with working GOG/Steam/Epic links (no broken underscores) within **<= 30 seconds** (target ~5–20 s).
2. Send `/preco cyberpunk 2077` (warm) — expected reply within **<= 5 seconds**.
3. Send `/watch epic cyberpunk-2077 BRL 7500` (or an already-tracked listing to test idempotent `✅ Updated:`) — verify confirmation.
4. Send `/unknown` — verify concise usage hint and zero `analytics-py` calls in Cloud Logging.
5. Verify a request without `X-Telegram-Bot-Api-Secret-Token` returns HTTP `403`:
   ```bash
   curl -i -X POST "${BOT_URI}/webhook/telegram" -H "Content-Type: application/json" -d '{}'
   ```
6. Inspect Cloud Logging for `service_name="telegram-bot-go"` and confirm structured JSON logs with `trace_id` and zero leaked tokens/headers.

---

## 5. Instant Rollback (`< 10 s`) & Legacy n8n Cleanup

- **If anything fails during Step 4**, revert immediately back to n8n:
  ```bash
  N8N_URI=$(terraform -chdir=infra/terraform/environments/prod output -raw n8n_uri)
  curl --fail --silent --show-error -X POST \
    "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/setWebhook" \
    -H "Content-Type: application/json" \
    -d "{\"url\":\"${N8N_URI}/webhook/spawnops-telegram-bot\",\"secret_token\":\"${PREVIOUS_N8N_WEBHOOK_SECRET}\",\"allowed_updates\":[\"message\"]}"
  ```
- **Once Step 4 passes cleanly**, clean up the legacy artifacts in the production n8n UI:
  1. Deactivate and delete the `SpawnOps — Telegram Command Bot` workflow.
  2. Delete the `spawnops_telegram_dedup` Data Table.
  3. Delete the unused `SpawnOps Telegram webhook secret` credential (keep `SpawnOps Telegram bot` and `SpawnOps operator API token` because `deal-alert-dispatcher.json` still uses both!).
