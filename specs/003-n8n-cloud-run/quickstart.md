# Quickstart & Validation Guide: Serverless n8n Hosting on Cloud Run

**Feature**: `003-n8n-cloud-run` | **Date**: 2026-12-04

This guide lists the local CI validation gates and the production bootstrap/smoke-test steps for deploying n8n on Cloud Run.

---

## Scenario A: Local Pre-Commit & CI Validation Gates

Run all three verification suites locally before committing or opening a PR:

1. **Terraform formatting & validation**:
   ```bash
   cd infra/terraform
   terraform fmt -check -recursive
   for dir in modules/iam-wif modules/storage-secrets modules/cloud-run modules/pubsub modules/scheduler environments/prod; do
     terraform -chdir="$dir" init -backend=false -input=false
     terraform -chdir="$dir" validate
   done
   ```
2. **Python & n8n workflow unit tests** (requires Node.js on `PATH` for the JS harness):
   ```bash
   cd services/analytics-py
   uv run --frozen ruff check .
   uv run --frozen ruff format --check .
   uv run --frozen mypy --strict .
   uv run --frozen pytest --cov --cov-fail-under=85
   ```
3. **Secret & IaC security scans**:
   - `gitleaks detect --source . --redact`
   - `trivy fs --scanners vuln,secret,misconfig --severity HIGH,CRITICAL --ignore-unfixed .`

**Expected outcome**: Zero formatting errors, zero validation warnings/errors, >= 85% Python test coverage with all `test_n8n_workflows.py` tests passing, and zero High/Critical findings.

---

## Scenario B: Production Bootstrap (Neon + Secret Manager + Terraform)

1. **Create dedicated Neon database & local gitignored `.auto.tfvars`**:
   - In the Neon Console for the existing SpawnOps project, create a new database named `n8n` (and optionally a dedicated role `n8n_user` with a strong password). Note the **direct** host (`ep-....<region>.aws.neon.tech`, without `-pooler` — safer for n8n's TypeORM startup migrations), username, and password.
   - Create a gitignored `infra/terraform/environments/prod/n8n.auto.tfvars` file (matching `*.auto.tfvars` in `.gitignore`) before running Stage 1, because `n8n_db_host` and `n8n_db_user` are required root variables, and set `n8n_image` to your gzip-recompressed Artifact Registry mirror (see `docs/deployment.md` "Upgrading n8n" — Cloud Run rejects upstream `n8nio/n8n` mixed gzip/zstd layers):
     ```hcl
     n8n_image   = "<REGION>-docker.pkg.dev/<PROJECT_ID>/<REPO>/n8n:3.4.4"
     n8n_db_host = "<NEON_DIRECT_HOST>"
     n8n_db_user = "<NEON_N8N_USER>"
     ```
2. **Stage 1 Terraform apply (Secret Manager shells & `sa-n8n` IAM)**:
   ```bash
   cd infra/terraform/environments/prod
   terraform apply \
     -target=module.storage_secrets \
     -target=module.iam_wif
   ```
3. **Populate runtime secrets out-of-band** (never in git or `.tfvars`):
   ```bash
   printf '%s' '<N8N_NEON_DB_PASSWORD>' | gcloud secrets versions add N8N_DB_PASSWORD --data-file=-
   openssl rand -hex 32 | tr -d '\n' | gcloud secrets versions add N8N_ENCRYPTION_KEY --data-file=-
   ```
   > **Warning**: Never add a new version to `N8N_ENCRYPTION_KEY` after n8n has stored credentials in Neon, or n8n will be unable to decrypt existing credentials.
4. **Stage 2a Terraform apply (private `n8n` Cloud Run service without public IAM)**:
   Deploy only the Cloud Run service first so the initial owner-setup page is NOT exposed on the public internet:
   ```bash
   terraform apply \
     -target=module.cloud_run.google_cloud_run_v2_service.n8n
   ```
5. **Create the n8n owner account over an authenticated proxy**:
   ```bash
   gcloud run services proxy n8n --region=us-central1 --port=5678
   ```
   Open `http://127.0.0.1:5678` in a browser, create the n8n owner account (persisted in Neon), and stop the proxy (`Ctrl+C`).
6. **Stage 2b Terraform apply (public IAM for webhooks + Cloud Scheduler `n8n-dispatch-alerts`)**:
   ```bash
   terraform apply
   ```
7. **Verify readiness over HTTPS**:
   ```bash
   N8N_URI=$(terraform output -raw n8n_uri)
   curl -fsS "${N8N_URI}/healthz/readiness"
   ```
   **Expected outcome**: Returns `{"status":"ok"}` (may take ~15s on first cold start).

---

## Scenario C: Workflow Import, Credentials & Telegram Webhook Registration

1. Open `${N8N_URI}` in a browser and sign in with the n8n owner account created in Scenario B step 5.
2. Create credentials in n8n (zero secrets in workflow JSON):
   - **Discord Webhook**: `SpawnOps Discord webhook`
   - **Telegram API**: `SpawnOps Telegram bot`
   - **Header Auth**: `SpawnOps operator API token` (`Authorization` = `Bearer <OPERATOR_API_TOKEN>`)
   - **Header Auth**: `SpawnOps Telegram webhook secret` (`X-Telegram-Bot-Api-Secret-Token` = `<32-char random secret>`)
3. Import `workflows/n8n/deal-alert-dispatcher.json`:
   - In **Workflow configuration**, set:
     - `api_base_url` = `terraform output -raw analytics_uri`
     - `telegram_chat_id` = your numeric chat ID
     - `expected_oidc_audience` = `terraform output -raw n8n_uri`
     - `expected_scheduler_sa_email` = `sa-scheduler@<project_id>.iam.gserviceaccount.com`
   - Publish the workflow.
4. Import `workflows/n8n/telegram-command-bot.json`:
   - In **Workflow configuration**, set `api_base_url` and `owner_chat_id`.
   - Confirm the `Telegram webhook` trigger uses `SpawnOps Telegram webhook secret`.
   - Publish the workflow.
5. Register the Telegram webhook (one-time command):
   ```bash
   curl -fsS -X POST "https://api.telegram.org/bot<TELEGRAM_BOT_TOKEN>/setWebhook" \
     -H "Content-Type: application/json" \
     -d '{
       "url": "'"${N8N_URI}"'/webhook/spawnops-telegram-bot",
       "secret_token": "<SAME_32_CHAR_WEBHOOK_SECRET>",
       "allowed_updates": ["message"]
     }'
   ```

---

## Scenario D: End-to-End Live Smoke Tests (Cold Start & Security Gates)

1. **Dispatcher unauthorized rejection**:
   ```bash
   curl -i -X POST "${N8N_URI}/webhook/spawnops-dispatch-alerts"
   ```
   **Expected**: HTTP `401`, body `{"error":"unauthorized"}`.
2. **Dispatcher scheduled trigger**:
   ```bash
   gcloud scheduler jobs run n8n-dispatch-alerts --location="us-central1"
   ```
   **Expected**: Cloud Scheduler logs HTTP `200`; any pending alerts arrive in Discord and Telegram and clear from `GET /api/v1/alerts/pending`.
3. **Telegram webhook unauthorized rejection**:
   ```bash
   curl -i -X POST "${N8N_URI}/webhook/spawnops-telegram-bot" \
     -H "Content-Type: application/json" -d '{"message":{"chat":{"id":123},"text":"/price hades"}}'
   ```
   **Expected**: HTTP `403` (missing `X-Telegram-Bot-Api-Secret-Token`).
4. **Telegram owner command (cold start & warm)**:
   - Wait for `n8n` to scale to 0 instances, then send `/price hades` from the owner chat.
   - **Expected**: Formatted top-5-per-currency reply arrives within 30s (warm `< 5s`).
   - Send `/price hades` from a second (non-owner) chat.
   - **Expected**: Zero reply, zero API calls.
