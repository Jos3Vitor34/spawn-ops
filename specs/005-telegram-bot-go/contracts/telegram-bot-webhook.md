# Service & Webhook Contract: Standalone Go Telegram Command Bot

**Feature**: `005-telegram-bot-go` | **Date**: 2026-12-31 | **Constitution**: `v2.0.0`

**Service**: `services/telegram-bot-go/` (`telegram-bot-go` on Cloud Run: `min_instance_count = 0`, `max_instance_count = 1`, `max_instance_request_concurrency = 8`, `cpu_idle = true`, `timeout = 35s`, `memory = 256Mi`, `ingress = INGRESS_TRAFFIC_ALL`, `allUsers` invoker).

---

## 1. HTTP Surface

### 1.1 `GET /healthz` and `GET /health`

- **Auth**: None (public liveness probe; `/health` exists because Cloud Run's front end reserves `/healthz` for external callers and `deploy.yml` smoke-checks `/health`).
- **Response**: HTTP `200 OK`, `Content-Type: application/json`, body `{"status":"ok"}`.

### 1.2 `POST /webhook/telegram`

- **Caller**: Telegram Bot API servers (configured via `setWebhook` with `url = "<telegram_bot_uri>/webhook/telegram"`, `secret_token = "<TELEGRAM_WEBHOOK_SECRET>"`, `allowed_updates = ["message"]`).
- **Body Limit**: `1 MiB` (`1 << 20` bytes) enforced via `http.MaxBytesReader`.
- **Execution Order (Fail-Closed & Synchronous under `cpu_idle = true`)**:
  1. **Layer 1 — Constant-Time Webhook Secret Verification**:
     - Read header `X-Telegram-Bot-Api-Secret-Token`.
     - Compare SHA-256 digests of the incoming header value and `TELEGRAM_WEBHOOK_SECRET` using `crypto/subtle.ConstantTimeCompare` (preventing both content and length timing leaks).
     - On missing or mismatched token: return HTTP `403 Forbidden`, `{"error":"forbidden"}`, zero body parsing, zero downstream calls.
  2. **JSON Decode**:
     - Decode request body into:
       ```json
       {
         "update_id": 123456789,
         "message": {
           "chat": { "id": 123456789 },
           "text": "/price hades"
         }
       }
       ```
     - Unknown fields MUST be tolerated (Telegram updates include many optional fields such as `from`, `date`, `entities`).
     - If body exceeds `1 MiB`: return HTTP `413 Request Entity Too Large`, `{"error":"payload_too_large"}`.
     - If JSON is syntactically malformed: return HTTP `400 Bad Request`, `{"error":"bad_request"}`.
  3. **Layer 2 — Strict Numeric Owner Chat Gate**:
     - Require `update.Message != nil` and `update.Message.Chat.ID == config.OwnerChatID`.
     - Otherwise: return HTTP `200 OK`, `{"ok":true}` immediately (zero dedup writes, zero `analytics-py` calls, zero Telegram replies).
  4. **Bounded In-Memory `update_id` Deduplication**:
     - Require `update.UpdateID > 0`. If `update.UpdateID <= 0`, return HTTP `200 OK`, `{"ok":true}` with zero side effects.
     - Atomically check-and-insert `update.UpdateID` in the mutex-protected TTL cache (`TTL = 15m`, `maxEntries = 1000`, evicting expired entries first then oldest).
     - If already present (and unexpired): return HTTP `200 OK`, `{"ok":true}` with zero API calls and zero Telegram replies.
  5. **Command Parsing, Upstream Call, Formatting & Reply (Synchronous)**:
     - Parse `update.Message.Text`, call `analytics-py` (if applicable), format plain text reply, escape `&`, `<`, `>` for HTML, call Telegram `sendMessage` synchronously, and then return HTTP `200 OK`, `{"ok":true}`.
     - Even if `analytics-py` or `sendMessage` fails, return HTTP `200 OK`, `{"ok":true}` (matching `003` contract so Telegram does not enter a retry storm) and log the sanitized failure with `trace_id`.

---

## 2. Command Grammar & Validation

Input: `strings.TrimSpace(update.Message.Text)`.

Command regex (case-insensitive on command, optional `@BotUsername` up to 64 chars):
```text
(?i)^/(price|preco|preço|watch)(?:@[A-Za-z0-9_]{1,64})?(?:\s+([\s\S]*))?$
```

| Command | Arguments & Local Validation | Downstream Call |
| --- | --- | --- |
| `/price`, `/preco`, `/preço` | Collapse whitespace runs in args to single spaces and trim. Require `1 <= utf8.RuneCountInString(query) <= 120`. | `GET {ANALYTICS_BASE_URL}/api/v1/prices/compare?q={url.QueryEscape(query)}` (timeout `20s`, no auth header, propagate `X-Cloud-Trace-Context`, zero retries, no redirects, `1 MiB` response cap). |
| `/watch` | Exact 4 whitespace-separated tokens: `<storefront> <external_id> <currency> <target_price_cents>`:<br>- `storefront` (lowercased): `steam`, `gog`, or `epic`<br>- `external_id`: `steam` → `^[1-9][0-9]{0,9}$`; `gog` → `^[1-9][0-9]{0,11}$`; `epic` → `^[a-z0-9][a-z0-9-]{0,127}$`<br>- `currency` (uppercased): `BRL` or `USD`<br>- `target_price_cents`: `^[0-9]{1,10}$` parsed as `int64` with `0 <= value <= 2147483647` | `POST {ANALYTICS_BASE_URL}/api/v1/catalog/watch` (`Authorization: Bearer <OPERATOR_API_TOKEN>`, `Content-Type: application/json`, propagate `X-Cloud-Trace-Context`, timeout `15s`, zero retries, no redirects, `1 MiB` response cap). Body: `{"storefront":"...","external_id":"...","currency":"...","target_price_cents":7500}`. |
| Anything else or invalid args | None | **Zero HTTP calls to `analytics-py`**; send usage hint directly. |

---

## 3. Reply Formatting Contract (Exact Parity, Zero Floats, HTML-Escaped)

### 3.1 Integer-Cent Currency Formatter (`FormatCents`)

Pure integer/string math (`int64`, zero `float32`/`float64`, zero `strconv.ParseFloat`/`FormatFloat`):
- `BRL`: prefix `R$ `, thousands separator `.`, decimal separator `,` (e.g., `0` → `R$ 0,00`, `7500` → `R$ 75,00`, `123456` → `R$ 1.234,56`).
- `USD`: prefix `US$ `, thousands separator `,`, decimal separator `.` (e.g., `0` → `US$ 0.00`, `1999` → `US$ 19.99`, `123456` → `US$ 1,234.56`).

### 3.2 Usage Hint

```text
Usage:
/price <game> or /preco <game> - compare live prices (top 5 per currency)
/watch <storefront> <external_id> <BRL|USD> <target_price_cents>
Storefronts: steam, gog, epic
Example: /watch epic cyberpunk-2077 BRL 7500
```

### 3.3 `/price` Reply Formatting

- **HTTP `429`**: parse `Retry-After` response header (fallback: JSON `retry_after_seconds`) as positive integer `N`:
  - If `N > 0`: `⏳ Too many price lookups. Try again in <N> s.`
  - Otherwise: `⏳ Too many price lookups. Try again in a minute.`
- **Timeout (`context.DeadlineExceeded` / timeout error)**:
  - `⚠️ Price comparison timed out. Please try again in a moment.`
- **Non-2xx status, transport error, or invalid JSON / missing `offers_by_currency`**:
  - `⚠️ Price comparison is unavailable right now (HTTP <status>).` (use `error` when no HTTP status was received; NEVER echo upstream body).
- **HTTP `200` with valid `PriceComparisonResponse`**:
  - First line: `🎮 Prices for "<query truncated to 120 runes>"`
  - Iterate currencies strictly in order `["BRL", "USD"]` (never mixed):
    - Validate each offer (`offer.Currency == currency`, `base_price_cents >= 0`, `final_price_cents >= 0`, `final_price_cents <= base_price_cents`, `0 <= discount_percent <= 100`, `store_url` matches `^https://\S+$`).
    - Take at most the first **5** valid offers per currency.
    - If non-empty, emit blank line, `<CURRENCY>`, and for each offer (`1..N`):
      - `<pos>. <StorefrontLabel>: <finalPrice>[ (was <basePrice>, -<discount_percent>%)][ ⭐ tracked][ 🏆 beats historical low]`
      - `   <title truncated to 100 runes>`
      - `   <store_url>`
    - Storefront display labels: `steam` → `Steam`, `gog` → `GOG`, `epic` → `Epic Games Store`.
  - If `0` valid offers across all currencies: blank line + `No offers found.`
  - Degraded storefronts (`storefront_statuses` entries with `status` in `{"timeout", "rate_limited", "error"}`): blank line + `⚠️ Unavailable: <StorefrontLabel> <CURRENCY> (<status>), ...`
  - If `cache_hit == true`: blank line + `(cached result)`

### 3.4 `/watch` Reply Formatting

- **HTTP `200` or `201` with non-nil `listing`**:
  - Line 1: `✅ Registered: <game_title truncated to 255 runes>` (for `201`) or `✅ Updated: <game_title truncated to 255 runes>` (for `200`).
  - Line 2: `<StorefrontLabel> <currency> - target <formatted target_price_cents or "not set">` (using `FormatCents` when `currency` is known and `target_price_cents != nil && *target_price_cents >= 0`).
  - Line 3 (only if `listing.store_url` matches `^https://\S+$`): `<store_url>`.
- **HTTP `401` or `403`**:
  - `🔒 The analytics API rejected the operator token.`
- **HTTP `422`**:
  - `⚠️ Invalid /watch arguments.\nUsage: /watch <storefront> <external_id> <BRL|USD> <target_price_cents>`
- **Timeout**:
  - `⚠️ Watch registration timed out. Please try again in a moment.`
- **Other non-2xx or transport error**:
  - `⚠️ Watch registration failed (HTTP <status|error>).`

### 3.5 HTML Escaping & Telegram `sendMessage`

- Escape plain text strictly for Telegram HTML parse mode: `&` → `&amp;`, `<` → `&lt;`, `>` → `&gt;`.
- Truncate plain text cleanly before escaping (target `<= 4000` runes with trailing `…` if truncated) and verify the HTML-escaped string does not exceed Telegram's `4096`-character limit (re-truncating on rune boundaries before escaping if heavy `&`/`<`/`>` expansion pushes it past `4096`, so no HTML entity is ever split).
- Request: `POST https://api.telegram.org/bot<TELEGRAM_BOT_TOKEN>/sendMessage`, `Content-Type: application/json`, timeout `5s` (derived from `context.WithoutCancel(r.Context())` so `trace_id` is preserved, replies still deliver after an upstream `20s` timeout, and `SIGTERM` does not cancel an in-flight command into returning a false HTTP `200`; `server.Shutdown` uses an `8s` grace period below Cloud Run's `10s` `SIGTERM` window so any command outlasting grace exits with a broken connection and is safely retried by Telegram on a new instance), redirects disabled, `1 MiB` response cap:
  ```json
  {
    "chat_id": 123456789,
    "text": "...",
    "parse_mode": "HTML",
    "disable_web_page_preview": true
  }
  ```
- Verify HTTP `2xx` and JSON `{"ok": true}`; log sanitized error (status code / error class only — **NEVER** log the URL or `TELEGRAM_BOT_TOKEN`) if Telegram rejects or fails the call.

---

## 4. Runtime Configuration & Startup Validation (Fail-Closed)

| Environment Variable | Source in Cloud Run | Validation Rule | Default |
| --- | --- | --- | --- |
| `PORT` | Cloud Run runtime | Valid TCP port `1..65535` | `8080` |
| `TELEGRAM_BOT_TOKEN` | Secret Manager (`latest`) | Required, matches `^[0-9]+:[A-Za-z0-9_-]+$` (no whitespace or URL-breaking characters) | *(none)* |
| `TELEGRAM_WEBHOOK_SECRET` | Secret Manager (`latest`) | Required, length `>= 32`, `^[A-Za-z0-9_-]+$`, no whitespace | *(none)* |
| `OPERATOR_API_TOKEN` | Secret Manager (`latest`) | Required, length `>= 32`, printable ASCII without whitespace (`^[\x21-\x7E]{32,}$`) | *(none)* |
| `TELEGRAM_OWNER_CHAT_ID` | Terraform env (`*.auto.tfvars`) | Required, `^-?[0-9]{1,20}$`, valid non-zero `int64` (use your private chat ID; any member of a group chat could issue commands) | *(none)* |
| `ANALYTICS_BASE_URL` | Terraform env (`analytics_uri`) | Required, valid `https://` URL with non-empty host (trailing `/` stripped); `http://` rejected unless `ALLOW_INSECURE_ANALYTICS_URL=true` (local dev/tests only, forbidden when `K_SERVICE` is set, never in Terraform) | *(none)* |
| `ANALYTICS_COMPARE_TIMEOUT` | Optional env | Positive Go duration `1s..25s` | `20s` |
| `ANALYTICS_WATCH_TIMEOUT` | Optional env | Positive Go duration `1s..25s` | `15s` |
| `TELEGRAM_SEND_TIMEOUT` | Optional env | Positive Go duration `1s..15s`; combined budget MUST satisfy `max(ANALYTICS_COMPARE_TIMEOUT, ANALYTICS_WATCH_TIMEOUT) + TELEGRAM_SEND_TIMEOUT <= 25s` | `5s` |
| `DEDUP_TTL` | Optional env | Positive Go duration `1m..24h` | `15m` |
| `DEDUP_MAX_ENTRIES` | Optional env | Integer `1..10000` | `1000` |

Startup validation MUST run before binding the HTTP listener and exit non-zero on any violation without printing secret values.
