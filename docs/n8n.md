# n8n workflows: alert dispatcher and Telegram bot

> Português: [n8n.pt-BR.md](n8n.pt-BR.md)

Both workflows live in [`workflows/n8n/`](../workflows/n8n/) and ship unpublished (`"active": false`). No secret lives in the workflow files.

## n8n on Cloud Run

n8n runs as the Terraform-managed Cloud Run service `n8n`. The service scales to zero (`min=0`,
`max=1`) with request-based billing (`cpu_idle = true`), so it costs nothing while idle and gets CPU
only while it handles a request. It runs n8n `3.4.4`, pinned through `n8n_image` (production uses a
gzip mirror of `docker.io/n8nio/n8n:3.4.4`; see [Upgrading n8n](deployment.md#upgrading-n8n)). Its
state (owner account, workflows, encrypted credentials and failed executions) lives in a dedicated
`n8n` database on Neon over TLS. The database password and `N8N_ENCRYPTION_KEY` come from Secret
Manager. A startup probe on `/healthz/readiness` holds incoming requests until n8n has connected to
Neon, run its migrations and mounted the published webhooks. Between requests the instance has
almost no CPU, so the database pool is sized for that: 10 connections (`DB_POSTGRESDB_POOL_SIZE`),
idle TLS connections kept for 15 minutes (`DB_POSTGRESDB_IDLE_CONNECTION_TIMEOUT`), and a 30 s
database ping timeout (`DB_PING_TIMEOUT_MS`). With n8n's defaults (2 connections, 30 s, 5 s), the
background jobs of n8n 3.x exhaust the pool about a minute after traffic stops, and every request
then gets HTTP 503 `Database is not ready` until the instance scales to zero. The pool settings
alone still left a few minutes of 503s after each cold start, so the durable scheduler is off too
(`N8N_SCHEDULER_ENABLED=false`). It runs only Schedule and polling triggers and agent tasks, which
these workflows do not use. This makes the 503s rare, not impossible: a dispatch on 2026-12-22 reached
an idle instance whose database connections had timed out and got one, and the next run succeeded.
With the scheduler off, n8n falls back to its legacy in-memory scheduler, and
execution pruning keeps running on in-memory timers while an instance is up. n8n 3.4.4 marks this
variable as deprecated, so remove it before upgrading to a release that drops the in-memory
scheduler. Production executions (those started by a webhook) run one at a time
(`N8N_CONCURRENCY_PRODUCTION_LIMIT=1`): the others wait in a queue, in arrival order, so a
re-delivered Telegram update runs only after the first one has stored its `update_id` (see
[Repeated updates](#repeated-updates)). A Telegram command sent during an alert dispatch therefore
waits for the dispatch to finish, and a dispatch can wait up to about a minute behind a Telegram
command before its 300 s execution timeout starts. The editor, `/healthz/readiness` and requests rejected by Header
Auth never wait. Code nodes run in n8n's built-in task runner (internal mode), which n8n does not
recommend for production: code that escapes its sandbox has n8n's own access. Only the owner account
can edit workflows here. Code nodes and expressions cannot read environment variables
(`N8N_BLOCK_ENV_ACCESS_IN_NODE=true`), and diagnostics and version checks are off. Bootstrap: Steps
2 to 6 of the [deployment
guide](deployment.md#step-2-create-the-n8n-database-and-its-local-variables).

There are no workflow timers (Schedule triggers) inside n8n, because a scaled-to-zero instance would
never fire them. Each workflow starts from a webhook instead:

| Workflow | Webhook | Caller | Authentication |
| --- | --- | --- | --- |
| `deal-alert-dispatcher.json` | `POST /webhook/spawnops-dispatch-alerts` | Cloud Scheduler job `n8n-dispatch-alerts`, 15 minutes after each collection (`15 */6 * * *`) | Google OIDC ID token of `sa-scheduler`, verified inside the workflow (HTTP 401 otherwise) |
| `telegram-command-bot.json` | `POST /webhook/spawnops-telegram-bot` | Telegram Bot API | `X-Telegram-Bot-Api-Secret-Token` header checked by n8n (HTTP 403 otherwise), then the owner chat gate |

Both webhooks answer from a **Respond to Webhook** node on every path, and only after the work is
done. Cloud Run keeps the CPU allocated while a request is open, so a run is never throttled
halfway through.

Get the URL with `terraform output -raw n8n_uri` (from `infra/terraform/environments/prod/`). It
is deterministic: `https://n8n-<project_number>.<region>.run.app`.

## n8n alert workflow

`workflows/n8n/deal-alert-dispatcher.json` ships **unpublished**. Each execution:

1. starts when Cloud Scheduler (`n8n-dispatch-alerts`, at **00:15, 06:15, 12:15 and 18:15 UTC**, no retries, 330 s
   attempt deadline) calls the webhook with a Google OIDC ID token. **Extract bearer token**,
   **Verify Google OIDC token** (Google `tokeninfo`) and **Validate OIDC claims** fail closed
   unless the issuer is Google, `aud` equals `expected_oidc_audience`, `email` equals
   `expected_scheduler_sa_email` and the email is verified. Any other caller gets HTTP 401
   `{"error":"unauthorized"}` and the run makes no other call;
2. fetches `GET /api/v1/alerts/pending?limit=20&max_attempts=5` (deliveries in retry backoff or
   `dead_letter` are skipped by the API). An empty batch answers HTTP 200 right away;
3. expands each alert into one item per dispatchable delivery (`discord`, `telegram`) and formats
   prices from integer cents without floats, adding the same-currency `cross_store_context` line
   when the alert has one;
4. sends the deliveries **one at a time with a 1-second pause** (Loop Over Items + Wait) to stay
   within Discord and Telegram rate limits;
5. verifies Telegram explicitly: **Verify Telegram response** acks `delivered` only for a 2xx
   response whose body has `ok === true` and a `message_id`; anything else is a failure;
6. acks each channel through `POST /api/v1/alerts/{alert_id}/deliveries/{channel}`. A failed ack
   carries only a sanitized summary such as `Discord webhook HTTP 502` or
   `Telegram Bot API HTTP 403 (error_code=403)`, never webhook URLs, bot tokens, chat IDs or raw
   errors, because `last_error` is publicly readable;
7. checks all ack results in **Ack check** before responding: if every ack succeeded (including
   channel failures properly acked as `failed`), it answers HTTP 200 `{"status":"ok"}`. If any ack
   call itself failed, **Ack check** throws a sanitized error (`Delivery ack failed for N of M
   deliveries`, with no URL, token or response body), so n8n answers HTTP 500, saves the failed
   execution, and Cloud Scheduler marks the run as failed (without retrying).

The execution timeout is 300 s, inside the 330 s Scheduler deadline and the 360 s Cloud Run
request timeout. n8n runs one production execution at a time, so a dispatch that arrives during a
Telegram command first waits for it (up to about a minute). With healthy channels, a full batch (20 alerts × 2 channels with the pause) takes
about 1–2 minutes. A qualifying price drop found by a collection is notified about 15–20 minutes
later. Anything the run leaves behind (a delivery in retry backoff, or alerts beyond `limit=20`)
waits for the next run, 6 hours later. The dispatch runs only 4 times a day because each run wakes
n8n, which keeps Neon active for about 20 minutes; set `n8n_dispatch_paused = true` in Terraform
to pause it (for example while the Neon free tier is near its limit). Pending alerts wait in
`/api/v1/alerts/pending` and go out on the first run after it is resumed.

### Import and configure

1. Open the URL from `terraform output -raw n8n_uri`, sign in with the owner account, go to
   **Workflows → Import from File** and select `deal-alert-dispatcher.json`.
2. Create three credentials. No secret lives in the workflow file.
   - **Discord Webhook** named `SpawnOps Discord webhook`: the channel's webhook URL.
   - **Telegram API** named `SpawnOps Telegram bot`: the bot token from @BotFather.
   - **Header Auth** named `SpawnOps operator API token`: name `Authorization`, value
     `Bearer <OPERATOR_API_TOKEN>`.
3. Open the **Workflow configuration** node and set:
   - `api_base_url`: the `analytics-py` URL (Terraform output `analytics_uri`);
   - `telegram_chat_id`: the target chat or channel ID;
   - `expected_oidc_audience`: the Terraform output `n8n_uri`, exactly;
   - `expected_scheduler_sa_email`: `sa-scheduler@<project_id>.iam.gserviceaccount.com`.
   A value that still contains `REPLACE` never matches, so every call gets 401 until both OIDC
   fields are set.
4. Open each Send/Report node and confirm it points to the matching credential.

Until this workflow is published, the Scheduler job gets HTTP 404 from n8n on every run. That is
harmless: the job has no retries, and nothing else happens.

### Live smoke test before relying on alerts (required)

The production webhook only exists while the workflow is published, so this test publishes it
first and triggers it through the Scheduler job:

1. **Publish.** Click **Publish** on the workflow and set
   `N8N_URI=$(terraform output -raw n8n_uri)` in your shell.
2. **Unauthorized caller.** `curl -i -X POST "$N8N_URI/webhook/spawnops-dispatch-alerts"` must
   return HTTP 401 `{"error":"unauthorized"}`.
3. **Get a pending alert.** Register (or `PATCH`) a listing whose `target_price_cents` is at or
   above its current price, then run one collection
   (`gcloud scheduler jobs run collector-go-collect --location="$REGION"`). The listing's first
   snapshot fires `target_price_reached`. Confirm that the alert appears in
   `GET /api/v1/alerts/pending`.
4. **Failure path.** Temporarily break one channel: point the Discord credential to an invalid
   webhook, or set `telegram_chat_id` to a chat the bot cannot reach. Run
   `gcloud scheduler jobs run n8n-dispatch-alerts --location="$REGION"`, and confirm that:
   - the job's last attempt succeeded: the command returns at once, so wait 1–2 minutes until
     `gcloud scheduler jobs describe n8n-dispatch-alerts --location="$REGION"` shows a newer
     `lastAttemptTime`, then check that it has no error `status`;
   - the healthy channel is acked `delivered` and the broken one `failed`;
   - the failed delivery's `last_error` is a short sanitized label and contains no URL, token or
     stack trace, for example `Telegram Bot API HTTP 400 (error_code=400)` or
     `Discord webhook delivery failed` (Discord exposes the HTTP status only sometimes);
   - the failed delivery has a `next_retry_at` 5 minutes ahead, and the alert leaves
     `/alerts/pending` until then (after 5 failed attempts it becomes `dead_letter`).
5. **Valid delivery.** Restore the correct credential and configuration, wait until
   `next_retry_at` has passed (or test with a fresh alert), and run the job again. Confirm that:
   - the message arrives with correct prices, for example `R$ 124,95` or `US$ 4.99`;
   - `GET /api/v1/alerts` shows both deliveries as `delivered`;
   - the alert no longer appears in `/alerts/pending`.

## n8n Telegram command bot

`workflows/n8n/telegram-command-bot.json` ships **unpublished** and answers only the owner's chat:

| Command | What it does |
| --- | --- |
| `/price <game>` or `/preco <game>` | Calls `GET /api/v1/prices/compare` and replies with the top 5 offers per currency, badges (tracked, beats historical low), degraded storefronts and direct links |
| `/watch <storefront> <external_id> <BRL\|USD> <target_price_cents>` | Calls `POST /api/v1/catalog/watch` to create or update a tracked listing, for example `/watch epic cyberpunk-2077 BRL 7500` |

Any other text from the owner gets a short usage hint. A message from any other chat goes from
**Owner chat only** straight to **Respond 200 OK**, with no API call, no reply and no change. The
HTTP 200 keeps Telegram from redelivering it.

Two layers protect the webhook. First, the **Telegram webhook** node uses Header Auth: n8n answers
HTTP 403 to any request whose `X-Telegram-Bot-Api-Secret-Token` header is missing or wrong,
before a single node runs. Second, the owner gate requires a numeric `owner_chat_id` and an exact
match with the update's `chat.id`.

Setup before publishing:

1. Generate the webhook secret and keep it in your password manager. Telegram accepts 1–256
   characters from `A-Z`, `a-z`, `0-9`, `_` and `-`; 64 hex characters fit:
   `openssl rand -hex 32`.
2. Import `telegram-command-bot.json` and create its credentials:
   - **Telegram API** `SpawnOps Telegram bot` (replies), the same credential as the dispatcher;
   - **Header Auth** `SpawnOps operator API token` (for `/watch`);
   - **Header Auth** named `SpawnOps Telegram webhook secret`: name
     `X-Telegram-Bot-Api-Secret-Token`, value the secret from step 1.
3. Create the Data Table `spawnops_telegram_dedup` (**Overview** > **Data tables**, in the same
   project as the workflow) with one column: `updateId` (number). The nodes find it by name, so no
   ID has to be copied into the workflow; until it exists, every owner command fails before the API
   call (other chats still get HTTP 200).
4. In **Workflow configuration**, set `api_base_url` and `owner_chat_id` (your numeric chat ID).
   Confirm that the **Telegram webhook** node uses `SpawnOps Telegram webhook secret`.
5. If an older n8n instance (for example a local one) still runs this bot with the previous
   Telegram trigger, deactivate it there first. The old trigger registers its own webhook URL
   with Telegram whenever it is activated, which would take the bot away from Cloud Run.
6. **Publish** the workflow, then register the webhook with Telegram once. The token
   and the secret are read from the prompt and passed to `curl` through file descriptors, so they
   stay out of shell history and the process list:

   ```bash
   N8N_URI=$(terraform output -raw n8n_uri)
   read -rsp 'Telegram bot token: ' TELEGRAM_BOT_TOKEN; echo
   read -rsp 'Webhook secret: ' TELEGRAM_WEBHOOK_SECRET; echo
   curl -sS --fail-with-body -K <(printf 'url = "https://api.telegram.org/bot%s/setWebhook"\n' "$TELEGRAM_BOT_TOKEN") \
     -H 'Content-Type: application/json' \
     -d @<(printf '{"url":"%s/webhook/spawnops-telegram-bot","secret_token":"%s","allowed_updates":["message"]}' \
       "$N8N_URI" "$TELEGRAM_WEBHOOK_SECRET")
   curl -sS --fail-with-body -K <(printf 'url = "https://api.telegram.org/bot%s/getWebhookInfo"\n' "$TELEGRAM_BOT_TOKEN")
   unset TELEGRAM_BOT_TOKEN TELEGRAM_WEBHOOK_SECRET
   ```

   `getWebhookInfo` must show the n8n URL, `allowed_updates: ["message"]` and no
   `last_error_message`. On failure, `--fail-with-body` prints Telegram's error description,
   which never contains the token.

### Repeated updates

Telegram re-sends an update when it gets no HTTP 2xx within about 60 seconds. An n8n cold start
takes longer than that (about 90 to 100 seconds before the workflow runs), so the first command
after an idle period used to arrive twice and get two replies. Telegram also does not promise to
deliver updates in order. Behind the owner gate, the workflow keeps one row per `update_id` it has
seen in the n8n Data Table `spawnops_telegram_dedup`:

1. **Check update_id** accepts only a positive whole `update_id`; **Valid update_id?** sends any
   other update straight to **Respond 200 OK**, with no lookup, no write and no reply;
2. **Find update_id** looks up that exact `update_id`, and **New update?** sends a repeat straight
   to **Respond 200 OK**, with no API call and no reply;
3. **Save update_id** stores a new `update_id` before any API call or reply, so each command is
   answered at most once;
4. **Prune old update_ids** deletes rows created more than 24 hours ago, so the table stays tiny.
   It is best effort: when it deletes nothing or fails, the command still runs, and it never
   touches the row just stored. **Parse command** runs once even when the prune emits several
   deleted rows.

Only an exact repeat is dropped, so two different commands are both answered whatever order they
arrive in (for example a `/watch` and a `/price` sent while n8n was starting), and the random
`update_id` Telegram picks after a week without updates is just another new id. The two
deliveries of the same update reach n8n at the same moment, and n8n runs production executions one
at a time (`N8N_CONCURRENCY_PRODUCTION_LIMIT=1`), so the second delivery finds the row the first one
stored. If the Data Table lookup or write fails, the run stops without HTTP 200, and Telegram
re-sends the update later. The first command after an idle period still takes about two minutes,
the price of scaling n8n to zero.

### Reply format

**Send reply** sets the parse mode to `HTML` and escapes `&`, `<` and `>`, so Telegram shows every
reply exactly as the workflow wrote it. Do not remove the parse mode: without one, the n8n Telegram
node sends legacy Markdown, which turns the underscores of a GOG link into italics and breaks it.

### Live smoke test

1. **Missing secret.** This request must return HTTP 403:

   ```bash
   curl -i -X POST "$N8N_URI/webhook/spawnops-telegram-bot" \
     -H 'Content-Type: application/json' -d '{"message":{"chat":{"id":123},"text":"/price hades"}}'
   ```

2. **Owner, cold start.** Wait until the `n8n` service has scaled to zero (about 15 minutes
   without requests), then send `/price hades` from the owner chat. Exactly one reply arrives,
   within about two minutes; warm replies take a few seconds. The Data Table now has a row with the
   update's `update_id`. Then try `/watch ...` and a plain text message (usage hint).
   Nothing in the replies is in italics, and `/price cyberpunk` shows a GOG link that opens the game.
3. **Other chat.** Send `/price hades` from a second chat. It must get no reply and cause no API
   call.

n8n keeps failed executions for 7 days, and their saved data includes the incoming request
headers — the Telegram webhook secret on the bot, and the short-lived (1-hour, n8n-scoped) Cloud
Scheduler OIDC token on the dispatcher. Treat execution data and exports as secrets. If the
Telegram webhook secret leaks, generate a new one, update the credential, and call `setWebhook`
again.
