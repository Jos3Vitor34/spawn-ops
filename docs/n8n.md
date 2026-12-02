# n8n workflows: alert dispatcher and Telegram bot

> Português: [n8n.pt-BR.md](n8n.pt-BR.md)

Both workflows live in [`workflows/n8n/`](../workflows/n8n/) and ship inactive. No secret lives in the workflow files.

## n8n alert workflow

`workflows/n8n/deal-alert-dispatcher.json` ships **inactive**. Each execution:

1. runs every **30 minutes** and fetches `GET /api/v1/alerts/pending?limit=20&max_attempts=5`
   (deliveries in retry backoff or `dead_letter` are skipped by the API);
2. expands each alert into one item per dispatchable delivery (`discord`, `telegram`) and formats
   prices from integer cents without floats, adding the same-currency `cross_store_context` line
   when the alert has one;
3. sends the deliveries **one at a time with a 1-second pause** (Loop Over Items + Wait) to stay
   within Discord and Telegram rate limits;
4. verifies Telegram explicitly: **Verify Telegram response** acks `delivered` only for a 2xx
   response whose body has `ok === true` and a `message_id`; anything else is a failure;
5. acks each channel through `POST /api/v1/alerts/{alert_id}/deliveries/{channel}`. A failed ack
   carries only a sanitized summary such as `Discord webhook HTTP 502` or
   `Telegram Bot API HTTP 403 (error_code=403)`, never webhook URLs, bot tokens, chat IDs or raw
   errors, because `last_error` is publicly readable.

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
     stack trace, for example `Telegram Bot API HTTP 400 (error_code=400)` or
     `Discord webhook delivery failed` (Discord exposes the HTTP status only sometimes);
   - the failed delivery has a `next_retry_at` 5 minutes ahead, and the alert leaves
     `/alerts/pending` until then (after 5 failed attempts it becomes `dead_letter`).
3. **Valid delivery.** Restore the correct credential and configuration, wait until
   `next_retry_at` has passed (or test with a fresh alert), and execute again. Confirm that:
   - the message arrives with correct prices, for example `R$ 124,95` or `US$ 4.99`;
   - `GET /api/v1/alerts` shows both deliveries as `delivered`;
   - the alert no longer appears in `/alerts/pending`.
4. Only then toggle the workflow to **Active**.

## n8n Telegram command bot

`workflows/n8n/telegram-command-bot.json` ships **inactive** and answers only the owner's chat:

| Command | What it does |
| --- | --- |
| `/price <game>` or `/preco <game>` | Calls `GET /api/v1/prices/compare` and replies with the top 5 offers per currency, badges (tracked, beats historical low), degraded storefronts and direct links |
| `/watch <storefront> <external_id> <BRL\|USD> <target_price_cents>` | Calls `POST /api/v1/catalog/watch` to create or update a tracked listing, for example `/watch nuuvem cyberpunk-2077 BRL 7500` |

Any other text from the owner gets a short usage hint. A message from any other chat stops at
**Owner chat only** with no API call, no reply and no change.

Setup before activating:

1. Import `telegram-command-bot.json`. The Telegram trigger needs n8n on a public HTTPS URL.
2. Credentials: **Telegram API** `SpawnOps Telegram bot` (trigger and replies) and **Header Auth**
   `SpawnOps operator API token` (for `/watch`).
3. In **Workflow configuration**, set `api_base_url` and `owner_chat_id` (your numeric chat ID),
   and set the same ID in the trigger's *Restrict to Chat IDs*.
4. Smoke test from the owner chat (`/price hades`, `/watch ...`) and from a second chat, which
   must get no answer, before you activate it. Never share workflow URLs or exports: n8n derives
   the Telegram webhook secret from the workflow ID assigned on import.
