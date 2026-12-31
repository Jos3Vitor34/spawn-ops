# Webhook Contracts: Serverless n8n on Cloud Run

**Feature**: `003-n8n-cloud-run` | **Date**: 2026-12-04

Both webhooks run on `https://n8n-<project_number>.<region>.run.app` (`N8N_PROXY_HOPS=1`, `cpu_idle=true`) and MUST use `responseMode: "responseNode"` with explicit `Respond to Webhook` nodes on every execution path so Cloud Run keeps CPU allocated until execution completes.

---

## 1. Alert Dispatcher Webhook (`deal-alert-dispatcher.json`)

- **Method & Path**: `POST /webhook/spawnops-dispatch-alerts`
- **Caller**: GCP Cloud Scheduler job `n8n-dispatch-alerts` (default `15 */6 * * *`, `Etc/UTC`, 15 minutes after each `0 */6 * * *` collection cycle, `retry_count = 0`, `attempt_deadline = 330s`, optional declarative `paused` toggle defaulting to `false`).
- **Authentication**: `Authorization: Bearer <google-oidc-id-token>` minted by `sa-scheduler@<project_id>.iam.gserviceaccount.com` with `audience = https://n8n-<project_number>.<region>.run.app`.
- **Verification Flow**:
  1. **Extract bearer token** (`Code` node): parses `headers.authorization` (case-insensitive header key), requires `Bearer <jwt>` where `<jwt>` matches `/^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/`.
  2. **Verify Google OIDC token** (`HTTP Request` node): calls `GET https://oauth2.googleapis.com/tokeninfo?id_token=<token>` (`timeout: 5000`, `fullResponse: true`, `neverError: true`, `responseFormat: "json"`).
  3. **Validate OIDC claims** (`Code` or `IF` node): fails closed unless ALL hold:
     - HTTP status is `200`
     - `body.iss === "https://accounts.google.com"` (or `"accounts.google.com"`)
     - `body.aud === expected_oidc_audience` (configured in `Workflow configuration`, trimmed of trailing `/`, matching `n8n_uri`)
     - `body.email === expected_scheduler_sa_email` (configured in `Workflow configuration`, matching `sa-scheduler@<project_id>.iam.gserviceaccount.com`)
     - `body.email_verified === "true" || body.email_verified === true`
     - Placeholder values (`REPLACE` in `expected_oidc_audience` or `expected_scheduler_sa_email`) NEVER match.
  4. **Unauthorized branch**: `Respond to Webhook` returns HTTP `401` with body `{"error": "unauthorized"}` and stops (zero calls to `analytics-py`, Discord, or Telegram).
  5. **Authorized branch**: runs `Fetch pending alerts` (`limit=20&max_attempts=5`; any overflow above 20 alerts/run or 80/day drains on subsequent 6-hourly sweeps per `research.md` R-003) → `Expand deliveries` → `Loop over deliveries` (1-second pacing, Discord embed + Telegram verified `ok === true` & `message_id`, sanitized error acks via `Report delivery status` with `onError: "continueRegularOutput"`) → from `Loop over deliveries` **done** output (`index 0`), `Ack check` (`Code` node, `runOnceForAllItems`) inspects the accumulated ack results before `Respond 200 OK`:
     - **All acks succeeded (including channel failures successfully acked as `failed`)**: routes to `Respond to Webhook` returning HTTP `200` with body `{"status": "ok"}`.
     - **Any ack failed** (an item carries an `error` property from `Report delivery status`): throws a fixed, sanitized error (`Delivery ack failed for N of M deliveries` — no URL, token, or response body) before `Respond 200 OK`. n8n answers HTTP `500`, persists the failed execution (`EXECUTIONS_DATA_SAVE_ON_ERROR=all`), and Cloud Scheduler surfaces the failed run (no retry because `retry_count = 0`). Running `Ack check` before `Respond 200 OK` keeps Cloud Run CPU allocated (`cpu_idle = true`) until the check and error persistence finish.
  - *Note on empty alert batch*: When `Fetch pending alerts` returns an empty list `[]` (or when every returned alert is invalid and skipped), `Expand deliveries` emits a single sentinel item and an `Any deliveries?` (`IF`) node routes that sentinel directly to `Respond 200 OK` (HTTP `200`, `{"status": "ok"}`), preventing the HTTP request from hanging until timeout. Valid delivery items take the true branch into `Loop over deliveries`, whose `done` output (`index 0`) routes through `Ack check` to `Respond 200 OK`.

---

## 2. Telegram Command Bot Webhook (`telegram-command-bot.json`) — Superseded by Feature `005-telegram-bot-go`

> **Superseded (2026-12-31, Constitution `v2.0.0`, Feature `005-telegram-bot-go`)**: Interactive Telegram commands moved to `services/telegram-bot-go/` (`POST /webhook/telegram`, specified in `specs/005-telegram-bot-go/contracts/telegram-bot-webhook.md`), and `workflows/n8n/telegram-command-bot.json` is retired in Feature `005`. This section is retained for historical reference and emergency rollback via `setWebhook` until legacy n8n cleanup completes.

- **Method & Path**: `POST /webhook/spawnops-telegram-bot`
- **Caller**: Telegram Bot API servers (configured via one-time `setWebhook` with `url`, `secret_token`, and `allowed_updates=["message"]`).
- **Authentication (Defense in Depth)**:
  1. **Layer 1 — Webhook Header Auth**: n8n `Webhook` node uses `authentication: "headerAuth"` referencing credential `SpawnOps Telegram webhook secret` (header name `X-Telegram-Bot-Api-Secret-Token`, value `<32+ char random secret>`). Missing/mismatched header is rejected by n8n with HTTP `403` before any node executes.
  2. **Layer 2 — Owner Chat Gate**: `Owner chat only` checks strict numeric regex `/^-?[0-9]{1,20}$/` on `owner_chat_id` and exact string equality with `String(($json.body?.message ?? $json.message)?.chat?.id ?? '')`.
- **Response Wiring & Deduplication (hardened 2026-12-10)**:
  - **Non-owner branch** (`Owner chat only` false output): `Respond to Webhook` returns HTTP `200` with `{"ok": true}` immediately (zero Data Table reads/writes, zero analytics API calls, zero Telegram replies, prevents Telegram retry storm).
  - **Exact `update_id` deduplication** (between `Owner chat only` and `Parse command`, `002 research.md` R-008):
    1. Validate `update_id` strictly as a positive safe integer (`Number.isSafeInteger(id) && id > 0`, read from `body.update_id ?? update_id`). Absent or invalid `update_id` values route straight to `Respond 200 OK` without touching the Data Table or running downstream nodes.
    2. Query the n8n Data Table `spawnops_telegram_dedup` (referenced by name, never by environment-specific UUID; one row per seen `update_id`) for an exact match on `update_id`.
    3. **Duplicate branch** (matching row exists): routes directly to `Respond 200 OK` (`{"ok": true}`) with zero API calls and zero Telegram replies.
    4. **New update branch**: persists the `update_id` row **before** `Parse command` / `Compare prices` / `Register watch` / `Send reply` (at-most-once semantics) and prunes rows older than 24 hours so table size stays minimal in Neon's free tier.
    5. Serialized via `N8N_CONCURRENCY_PRODUCTION_LIMIT=1` (`research.md` R-005) so simultaneous post-cold-start deliveries of the same `update_id` cannot race on the empty lookup, while out-of-order deliveries of distinct `update_id`s are never dropped. `Parse command` sets `executeOnce` so even duplicate table rows cannot trigger multiple replies.
    6. If the `spawnops_telegram_dedup` table is missing, every owner command fails visibly (non-owner requests still exit cleanly at `Owner chat only`).
  - **Owner branch (new update)**: `Parse command` (`executeOnce: true`, reading the update from `Telegram webhook`) → `Route command` (`price` / `watch` / `usage`) → `Compare prices` / `Register watch` → `Format price reply` / `Format watch reply` → `Send reply` → `Respond to Webhook` returns HTTP `200` with `{"ok": true}`.
  - *Note on `continueRegularOutput`*: `Compare prices` and `Register watch` failures are formatted into sanitized user-visible replies, and `Send reply` keeps `continueRegularOutput` so the workflow always answers HTTP `200` and prevents Telegram redeliveries. No post-response failure check is added after `Respond 200 OK`: post-response work would run CPU-throttled under `cpu_idle = true` (R-002), increase persistence of the static `X-Telegram-Bot-Api-Secret-Token` header in failed executions (R-004), and a missing reply to an interactive command is immediately visible to the owner.
- **Payload Compatibility**: Because a `Webhook` node nests the JSON body under `body` (unlike `telegramTrigger` which puts update fields at top-level), `Owner chat only` reads `($json.body?.message ?? $json.message)` from its direct input while post-dedup nodes (`Parse command`, and `update_id` extraction) read `(update.body?.message ?? update.message)` / `(update.body?.update_id ?? update.update_id)` from the `Telegram webhook` node output so both Webhook payloads and direct unit-test inputs work cleanly.
