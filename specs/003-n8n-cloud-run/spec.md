# Feature Specification: Serverless n8n Hosting on Cloud Run

**Feature Branch**: `003-n8n-cloud-run`

**Created**: 2026-12-04

**Status**: Draft

**Input**: User description: "Host the SpawnOps n8n orchestration service on Google Cloud Run (replacing local Docker) while staying strictly below the US$ 10/month FinOps budget, so both the 30-minute Discord/Telegram deal-alert dispatcher and the interactive Telegram price-lookup and watch command bot work 24/7."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Scale-to-Zero n8n Cloud Service with Persistent State (Priority: P1)

As the SpawnOps operator, I want the workflow orchestration service hosted on a managed serverless cloud platform that scales to zero when idle and persists all workflows, credentials, and execution metadata in an external database, so that I no longer need to keep my local machine running and my monthly operating cost stays strictly below US$ 10.00.

**Why this priority**: Without a publicly reachable, HTTPS-enabled, state-preserving n8n runtime in the cloud, neither the automated alert dispatcher nor the interactive Telegram command bot can operate continuously when the developer's workstation is offline.

**Independent Test**: Can be fully tested by provisioning the cloud service via Infrastructure as Code, verifying its health endpoint responds over public HTTPS, importing a workflow and credential, allowing the service to scale down to zero idle instances, and confirming that after waking up on the next request the workflow and encrypted credentials remain intact.

**Acceptance Scenarios**:

1. **Given** the infrastructure is provisioned and runtime secrets are populated, **When** an HTTPS request arrives at the orchestration service's public URL while zero instances are running, **Then** the service cold-starts cleanly, passes readiness checks before serving webhook traffic, and responds without returning a gateway error.
2. **Given** workflows and credentials have been configured in the orchestration service, **When** the service scales down to zero after an idle period and later starts a fresh instance, **Then** all active workflows and encrypted credentials are restored automatically from external persistent storage.
3. **Given** a full month of normal SpawnOps operation (6-hourly post-collection alert dispatch triggers plus interactive owner commands), **When** compute and database usage are measured, **Then** the combined SpawnOps monthly spend remains strictly below US$ 10.00.

---

### User Story 2 - Cloud-Scheduled Alert Dispatch to Discord and Telegram (Priority: P1)

As a SpawnOps user, I want the deal-alert dispatcher workflow to be triggered reliably every 6 hours after each scheduled collection cycle (`15 */6 * * *`, `Etc/UTC`) by an external cloud scheduler over an authenticated endpoint and to complete all Discord and Telegram deliveries before the service returns to idle, so that price drops are delivered 24/7 even when the orchestration service scales to zero between runs.

**Why this priority**: With scale-to-zero hosting, an internal timer inside the orchestration container cannot fire while the container is stopped, and background work after an early HTTP response is throttled. External authenticated scheduling with synchronous response completion is mandatory for reliable 24/7 Discord and Telegram alerts.

**Independent Test**: Can be fully tested by creating a pending alert, triggering the cloud scheduler job on demand while the orchestration service is at zero instances, and verifying that the service wakes up, validates the scheduler's cryptographic identity, delivers the alert to both Discord and Telegram, acknowledges both deliveries to the analytics API, and returns HTTP 200 only after the batch completes.

**Acceptance Scenarios**:

1. **Given** the orchestration service is scaled to zero and at least one pending alert exists, **When** the 6-hourly post-collection cloud scheduler job invokes the dispatcher webhook with a valid signed identity token, **Then** the workflow verifies the token's signature, issuer, audience, and authorized service account, fetches pending alerts, sends each delivery to Discord and Telegram with 1-second pacing, acknowledges each channel, and returns HTTP 200 only after finishing the batch.
2. **Given** an unauthenticated caller or a caller presenting an invalid, expired, wrong-audience, or unauthorized identity token invokes the dispatcher webhook, **When** the request reaches the workflow, **Then** the workflow rejects the request with HTTP 401 before calling the analytics API, Discord, or Telegram.
3. **Given** a scheduled dispatch run encounters a transient failure on one notification channel, **When** the workflow completes, **Then** the healthy channel is acknowledged as delivered, the failing channel is acknowledged as failed with a sanitized error summary (no secrets or URLs), and the cloud scheduler does not automatically retry the whole batch.

---

### User Story 3 - Interactive Telegram Price Lookup & Watch Commands in the Cloud (Priority: P2) *(Superseded by Feature `005-telegram-bot-go`)*

> **Superseded (2026-12-31, Constitution `v2.0.0`)**: Interactive Telegram commands moved to `services/telegram-bot-go/` (`specs/005-telegram-bot-go/spec.md`) after production telemetry showed n8n cold starts taking a median of `105.5 s` (`n = 25`), breaching `SC-002`. `n8n` remains dedicated to `deal-alert-dispatcher.json` (US1, US2, US4).

As the SpawnOps owner, I want to send `/price <game>`, `/preco <game>`, and `/watch <storefront> <external_id> <currency> <target_price_cents>` to my Telegram bot from anywhere at any time and receive an accurate reply even after a cold start, without exposing the endpoint to unauthorized senders or losing replies to compute throttling.

**Why this priority**: Interactive on-demand price comparison and watchlist registration are the primary user-facing workflows requested for cloud hosting; they depend on the public HTTPS service from US1 and require holding the webhook response open until the reply is sent so scale-to-zero CPU throttling never stalls a command.

**Independent Test**: Can be fully tested by registering the bot's webhook against the public cloud HTTPS URL with a secret token, sending `/price hades` and `/watch ...` from the owner's Telegram chat while the service is idle (cold start) and while warm, verifying accurate replies, and confirming that requests with a missing/wrong webhook secret are rejected and messages from non-owner chats produce zero API calls and zero replies.

**Acceptance Scenarios**:

1. **Given** the orchestration service is scaled to zero and the Telegram webhook is registered with a secret token, **When** the owner sends `/price hades` (or `/preco hades`) in Telegram, **Then** the service wakes up, validates the Telegram webhook secret and owner chat ID, queries the live multi-store price comparison API, sends the formatted top-5-per-currency reply to the owner's chat, and returns HTTP 200 to Telegram only after the reply is sent.
2. **Given** the owner sends `/watch epic cyberpunk-2077 BRL 7500`, **When** the workflow processes the command, **Then** it registers or updates the monitored listing through the analytics API and confirms the result in the owner's chat before completing the webhook response.
3. **Given** a request arrives at the Telegram bot webhook without a valid webhook secret header, **When** the orchestration service evaluates the request, **Then** it rejects the request with an authorization error and performs no downstream API calls or Telegram replies.
4. **Given** a valid Telegram webhook update arrives from any chat other than the configured owner chat ID, **When** the workflow evaluates the owner gate, **Then** it performs zero analytics API calls and sends zero Telegram replies, returning HTTP 200 cleanly so Telegram does not retry the update.

---

### User Story 4 - Declarative Infrastructure, Automated Verification & Bilingual Operations Docs (Priority: P3)

As a maintainer, I want the entire cloud hosting setup to be declared as Infrastructure as Code, covered by automated workflow and IaC validation in CI, and documented in both English and Brazilian Portuguese, so that any deployment or recovery is reproducible without manual click-ops.

**Why this priority**: Reproducible IaC, automated CI checks, and clear bilingual runbooks ensure the migration from local Docker to cloud hosting complies with SpawnOps governance and can be safely maintained or rebuilt.

**Independent Test**: Can be fully tested by running formatting, validation, unit tests, and security scans in CI with zero errors, and verifying that the EN and PT-BR guides cover bootstrap, secret creation, workflow import, Telegram webhook registration, and live smoke tests with content parity.

**Acceptance Scenarios**:

1. **Given** the Infrastructure as Code changes and updated workflow definitions, **When** CI runs all validation gates (IaC format/validate, Python workflow tests, secret scanning, and IaC security scanning), **Then** every gate passes with zero errors and zero hardcoded credentials.
2. **Given** an operator migrating from local Docker to the cloud service, **When** they follow the bilingual deployment and n8n guides, **Then** every bootstrap step, secret name, Neon database setup, Telegram webhook registration command, and smoke-test check is documented in both English and Brazilian Portuguese.

---

### Edge Cases

- **Cold start latency on first Telegram command**: When the service has scaled to zero, container initialization may take 10–20 seconds before the webhook route is ready. Readiness/startup checks must prevent incoming webhook requests from failing with 404/502 during startup, and total response time must stay well within Telegram's 60-second webhook timeout.
- **Overlapping scheduled runs or concurrent commands**: With maximum instances capped at 1 to prevent uncoordinated internal state without a queue broker, an incoming Telegram command during an active alert dispatch must be served concurrently by the same instance without crashing or exhausting memory.
- **Database auto-suspend wake-up**: Because the external serverless PostgreSQL database auto-suspends after inactivity, the first connection after a cold start may experience a brief 1–3 second wake-up delay; the service must tolerate this during startup without crashing.
- **Partial Telegram/Discord outages during dispatch**: A failing Discord webhook or Telegram Bot API error must not prevent the workflow from finishing the loop and returning HTTP 200 to the cloud scheduler after recording sanitized failure acknowledgements.
- **Invalid or malformed OIDC token on dispatcher webhook**: Missing `Authorization` header, non-Bearer scheme, malformed token, expired token, wrong `aud`, or wrong `email` must all fail closed with HTTP 401 and zero downstream side effects.
- **Secret rotation / re-deployment**: Because the encryption key and database password are stored in Secret Manager (referenced as `latest`), rolling a new revision must never wipe stored workflows or credentials.
- **Zero static secrets in repository and IaC state**: Neither the database password, encryption key, Telegram bot token, Discord webhook URL, operator API token, nor Telegram webhook secret may ever appear in source files, Terraform files, Terraform state, or CI logs.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Infrastructure as Code MUST declare a dedicated scale-to-zero cloud service for n8n (`min_instance_count = 0`, `max_instance_count = 1`, request-based CPU allocation) with sufficient memory (at least 1 GiB) and an HTTP startup health check so cold-start webhook deliveries wait until the runtime is ready.
- **FR-002**: The n8n cloud service MUST persist its state in an external serverless PostgreSQL database over TLS (`SSL` enabled) and decrypt stored credentials using an encryption key retrieved exclusively from the cloud secret manager.
- **FR-003**: A dedicated least-privilege runtime identity MUST be provisioned for the n8n cloud service with read access limited strictly to its own runtime secrets (database password and encryption key), and zero access to unrelated service secrets, storage buckets, or Pub/Sub topics.
- **FR-004**: The service's public HTTPS URL MUST be deterministically configured as the n8n external webhook base URL (`N8N_WEBHOOK_URL` / `N8N_HOST`, replacing the deprecated 1.x `WEBHOOK_URL` variable) and exposed as an IaC output for operator setup.
- **FR-005**: Infrastructure as Code MUST declare a 6-hourly cloud scheduler job (default `15 */6 * * *`, `Etc/UTC`, running 15 minutes after each `0 */6 * * *` collection cycle, with an optional declarative `paused` toggle defaulting to `false` to prevent console drift during FinOps or maintenance windows) that invokes the alert dispatcher webhook on the n8n service using a Google-signed OIDC identity token scoped to the n8n service URL as audience, with zero automatic retries and an attempt deadline exceeding the workflow execution timeout.
- **FR-006**: The declarative alert dispatcher workflow (`workflows/n8n/deal-alert-dispatcher.json`) MUST be triggered by an HTTP POST webhook instead of an internal schedule timer, MUST validate the incoming Google-signed OIDC token (signature, issuer, audience, verified email matching the authorized scheduler service account) before calling any downstream API, MUST reject invalid requests with HTTP 401, and MUST hold the HTTP response open until all deliveries are processed and acknowledged before responding HTTP 200.
- **FR-007**: The alert dispatcher workflow MUST preserve all existing financial integrity and delivery guarantees: integer-cent formatting without floats, same-currency `cross_store_context`, 1-second delivery pacing, explicit Telegram `ok === true` + `message_id` verification, sanitized failure summaries, and bounded polling (`limit=20&max_attempts=5`).
- **FR-008** *(Superseded by Feature `005-telegram-bot-go`, Constitution `v2.0.0`)*: The declarative Telegram command bot workflow (`workflows/n8n/telegram-command-bot.json`) MUST accept Telegram webhook updates via an HTTP POST webhook protected by Telegram's `X-Telegram-Bot-Api-Secret-Token` header verification, MUST preserve the strict numeric owner chat ID gate before any side effect, MUST preserve `/price`, `/preco`, and `/watch` behavior and integer-cent formatting, and MUST hold the HTTP response open until the Telegram reply is sent before returning HTTP 200. *(Retired in Feature `005` in favor of `services/telegram-bot-go/`.)*
- **FR-009**: Execution history pruning and minimal execution persistence (`save on error` only, `none` on success) MUST be configured on the n8n service to keep external database storage and compute usage within free-tier limits.
- **FR-010**: Automated unit tests MUST validate the updated declarative JSON structure, security gates (OIDC validation on dispatcher, secret-token header auth and owner gate on Telegram bot), synchronous webhook response wiring, absence of hardcoded secrets, and integer-only formatting logic of both workflows.
- **FR-011**: Bilingual documentation (`README.md`/`README.pt-BR.md`, `docs/n8n.md`/`docs/n8n.pt-BR.md`, `docs/deployment.md`/`docs/deployment.pt-BR.md`, `docs/architecture.md`/`docs/architecture.pt-BR.md`) MUST be updated in parity to document the Cloud Run n8n deployment, Neon database bootstrap, Secret Manager secrets, Cloud Scheduler trigger, and Telegram webhook registration.

### Key Entities *(include if feature involves data)*

- **n8n Runtime Configuration**: Environment and secret bindings connecting the serverless n8n container to its dedicated external PostgreSQL database, encryption key, public HTTPS webhook base URL, structured JSON logging, and execution pruning settings.
- **Dispatcher Schedule Job**: Cloud Scheduler job definition triggering the alert dispatcher webhook every 6 hours (default `15 */6 * * *`, `Etc/UTC`, 15 minutes after each collection cycle) with an OIDC token minted by the dedicated scheduler service account and an optional declarative `paused` toggle (default `false`).
- **Authenticated Webhook Contract**: The HTTP POST trigger schemas for `deal-alert-dispatcher` (Google OIDC Bearer token verified against issuer, audience, and authorized service account email) and `telegram-command-bot` (Telegram `X-Telegram-Bot-Api-Secret-Token` header plus numeric `owner_chat_id` gate), both holding responses open until execution completes.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: The complete SpawnOps production stack including cloud-hosted n8n operates strictly below **US$ 10.00/month** (projected US$ 0.00–1.50/month under normal usage within Cloud Run and Neon free tiers).
- **SC-002** *(Unmet on n8n; superseded & fulfilled by Feature `005-telegram-bot-go` `SC-001`)*: Starting from zero running instances (cold start), an owner `/price <game>` command sent in Telegram receives a complete, accurate price comparison reply within **30 seconds** (well within Telegram's 60-second webhook timeout), and warm commands respond within **5 seconds**. *(Production n8n telemetry `2026-12-28`–`2026-12-31` measured median boot `105.5 s`, `n = 25`; `gen1` `74.8 s`, `gen2` `66.3 s` with `> 160 s` spikes. Superseded by `services/telegram-bot-go/` under Constitution `v2.0.0`.)*
- **SC-003**: Pending price-drop alerts are dispatched to Discord and Telegram within **20 minutes** of a scheduled collection cycle (15-minute post-collection offset plus execution time; up to **~6 hours 20 minutes** worst case if an alert is created immediately after a dispatch sweep or overflows the 20-alert per-run cap) with **0% reliance** on any local workstation.
- **SC-004**: 100% of unauthorized requests to the dispatcher webhook (missing, malformed, expired, wrong-audience, or wrong-service-account OIDC token) are rejected with HTTP 401 and trigger **0** downstream API calls or notifications.
- **SC-005**: 100% of Telegram webhook requests with a missing/invalid secret token or from a non-owner chat trigger **0** analytics API calls and **0** outbound Telegram messages.
- **SC-006**: 100% of CI quality, IaC, unit-test (Python coverage >= 85%), and security gates (`terraform fmt`, `terraform validate`, `ruff`, `mypy --strict`, `pytest`, `gitleaks`, `Trivy`) pass with zero errors.

## Assumptions

- The operator will create a dedicated database (e.g., `n8n`) and role/password inside the existing Neon Serverless PostgreSQL project and populate `N8N_DB_PASSWORD` and `N8N_ENCRYPTION_KEY` in GCP Secret Manager out-of-band via `gcloud secrets versions add` (matching the existing bootstrap pattern for `NEON_DATABASE_URL`).
- Although Terraform declares a pinned upstream reference image (`docker.io/n8nio/n8n:<pinned-version>`) as its default rather than building a custom image in `deploy.yml`, Cloud Run rejects upstream `n8nio/n8n` images that mix gzip and zstd layers (`ContainerImageImportFailed`). Production therefore runs a gzip-recompressed mirror of the pinned upstream image pushed to Artifact Registry and configured via `n8n_image` (see `research.md` R-006).
- The n8n web editor UI remains accessible over the same Cloud Run HTTPS URL protected by n8n's built-in owner email/password login (configured on first visit and persisted in Neon); no static credentials are stored in Terraform or git.
- Interactive Discord slash commands remain out of scope for this feature; Discord continues to receive automated deal alerts via outbound webhooks from `deal-alert-dispatcher.json`.
- A 10–20 second cold start on the first Telegram command after an idle period is an accepted trade-off for keeping monthly hosting costs near US$ 0.00/month.
