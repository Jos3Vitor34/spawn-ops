# Research & Architectural Decisions: Serverless n8n Hosting on Cloud Run

**Feature**: `003-n8n-cloud-run` | **Date**: 2026-12-04

## R-001: Cloud Run Billing Mode & Scale-to-Zero Math

- **Decision**: Deploy `n8n` on Google Cloud Run v2 with `min_instance_count = 0`, `max_instance_count = 1`, `cpu = "1"`, `memory = "1Gi"`, `cpu_idle = true` (request-based billing), `startup_cpu_boost = true`, and `timeout = "360s"`.
- **Rationale**:
  - Request-based billing (`cpu_idle = true`) charges only while an HTTP request is actively being served.
  - With 48 scheduled alert-dispatch runs/day (every 30 minutes) taking ~15–30 s each plus occasional interactive Telegram commands, monthly compute is ~25,000–45,000 vCPU-seconds and ~25,000–45,000 GiB-seconds — well within Cloud Run's monthly Always Free tier (180,000 vCPU-s, 360,000 GiB-s, 2M requests), yielding **US$ 0.00/month** marginal Cloud Run cost.
  - `max_instance_count = 1` prevents split-brain internal n8n state without needing a Redis queue broker.
  - `1Gi` RAM avoids Node.js/n8n OOM kills during cold start and workflow execution (512 MiB is insufficient for n8n + PostgreSQL migrations on startup).
  - `startup_cpu_boost = true` reduces cold-start latency during container boot.
- **Alternatives Considered**:
  - `min_instance_count = 1` with `cpu_idle = false`: Always-on 1 vCPU costs ~US$ 35–50/month and violates Constitution Principle III (`min-instances=0`, `< US$ 10/month`).
  - `min_instance_count = 0` with `cpu_idle = false` (instance-based billing): Cloud Run keeps idle instances alive ~15 min after each request; at a 30-min cadence that keeps an instance warm ~12 h/day (~1.3M vCPU-s/month ≈ US$ 19/month), exceeding the US$ 10/month budget.
  - External VPS / Railway (~US$ 4–5/month): Viable, but moves orchestration outside GCP and Terraform IaC.

## R-002: Synchronous Webhook Response Mode (`responseNode`) under `cpu_idle = true`

- **Decision**: Both `workflows/n8n/deal-alert-dispatcher.json` and `workflows/n8n/telegram-command-bot.json` MUST use an HTTP `POST` Webhook trigger (`n8n-nodes-base.webhook`) configured with `responseMode: "responseNode"` and terminate every execution path in a `Respond to Webhook` (`n8n-nodes-base.respondToWebhook`) node.
- **Rationale**:
  - Under Cloud Run request-based billing (`cpu_idle = true`), CPU is throttled to near-zero as soon as the HTTP response is flushed.
  - n8n's `scheduleTrigger` cannot fire while scaled to zero, and `telegramTrigger` (which immediately replies `200 OK` before running downstream nodes) causes Cloud Run to throttle CPU mid-execution while `Compare prices` or `Send reply` is still in flight.
  - Holding the HTTP response open until all downstream HTTP calls finish guarantees full CPU allocation for the entire workflow duration:
    - `deal-alert-dispatcher`: runs within `executionTimeout: 300` (Cloud Scheduler `attempt_deadline = 330s`, Cloud Run `timeout = 360s`), runs `Ack check` on the `done` output of `Loop over deliveries` before responding so Cloud Run keeps full CPU allocated, and then replies `200 OK` (`{"status": "ok"}`) when all acks succeed — or fails with HTTP `500` (sanitized error) if any delivery ack itself failed so the failure is recorded and surfaced in Cloud Scheduler.
    - `telegram-command-bot`: runs in 1–5 s warm (15–25 s cold start), well within Telegram's 60-second webhook timeout, then replies `200 OK` (`{"ok": true}`) after `Send reply` (or immediately on non-owner chat rejection). No post-response `Reply check` is placed after `Respond 200 OK` because work after flushing the response runs CPU-throttled under `cpu_idle = true`.
- **Alternatives Considered**:
  - Keeping `telegramTrigger` and hoping Cloud Run finishes before throttling: Unreliable under `cpu_idle = true`; dropped or severely delayed replies are a known failure mode of n8n on Cloud Run.

## R-003: Keyless OIDC Authentication for Cloud Scheduler → n8n Dispatcher Webhook

- **Decision**: Provision a Cloud Scheduler job `n8n-dispatch-alerts` (`*/30 * * * *`, `Etc/UTC`, `retry_count = 0`, `attempt_deadline = "330s"`) calling `POST https://n8n-<project_number>.<region>.run.app/webhook/spawnops-dispatch-alerts` with an `oidc_token` signed by the existing `sa-scheduler` service account and `audience = local.n8n_url`. Inside `deal-alert-dispatcher.json`, validate the incoming `Authorization: Bearer <jwt>` header via Google's `https://oauth2.googleapis.com/tokeninfo` endpoint (verifying `iss`, `aud`, `email`, and `email_verified === "true"`), returning HTTP `401` immediately on any mismatch.
- **Rationale**:
  - Complies strictly with Constitution Principle IV: zero static secrets in Terraform HCL, Terraform state, Cloud Scheduler headers, or workflow JSON.
  - Reuses the existing `sa-scheduler` identity (which has no extra permissions needed because `n8n` is publicly reachable for Telegram webhooks).
  - Enforces full cryptographic verification (signature, expiration, issuer, audience, and authorized service account email) before any call to `analytics-py`, Discord, or Telegram.
  - Cloud Scheduler retries remain at the default `0` (omitting `retry_config` to avoid perpetual Terraform diff, matching `collector-go-collect`), because `analytics-py` already manages per-channel retry backoff (`5m -> 30m -> 2h -> 6h -> dead_letter`) and the next run is 30 minutes away.
- **Alternatives Considered**:
  - Static shared bearer token in Cloud Scheduler `http_target.headers`: Cloud Scheduler cannot read Secret Manager directly, so a static token would leak into Terraform state — prohibited by Constitution Principle IV.
  - Making `n8n` IAM-only (`roles/run.invoker` without `allUsers`): Impossible because Telegram's Bot API servers cannot mint GCP IAM OIDC tokens for `telegram-command-bot`.

## R-004: Telegram Webhook Security Without `telegramTrigger`

- **Decision**: Protect `telegram-command-bot.json`'s `Webhook` node (`POST /webhook/spawnops-telegram-bot`) with n8n's built-in `headerAuth` credential (`SpawnOps Telegram webhook secret`) checking header `X-Telegram-Bot-Api-Secret-Token`, combined with the existing strict numeric `Owner chat only` gate (`chat.id === owner_chat_id`). Register the webhook once via Telegram's `setWebhook` API with `url`, `secret_token`, and `allowed_updates=["message"]`.
- **Rationale**:
  - `X-Telegram-Bot-Api-Secret-Token` is Telegram's native webhook authentication header; n8n rejects missing/wrong tokens with HTTP `403` before the workflow executes.
  - The secret token is stored encrypted inside n8n's Neon PostgreSQL database (encrypted with `N8N_ENCRYPTION_KEY`), never in git or Terraform.
  - **Accepted residual risk (failed execution logs)**: Because `EXECUTIONS_DATA_SAVE_ON_ERROR=all` is enabled for 7 days (`EXECUTIONS_DATA_MAX_AGE=168`) to preserve production debuggability, a failed webhook execution persists the `Webhook` trigger input (including request headers) inside the `n8n` Neon database until pruned:
    - For `telegram-command-bot`, that includes the static `X-Telegram-Bot-Api-Secret-Token` header. Invalid tokens fail with HTTP `403` before workflow execution, and `telegram-command-bot` intentionally omits a post-response `Reply check` (avoiding extra error saves of the static secret and post-response CPU throttling under R-002; interactive command failures are already visible to the owner).
    - For `deal-alert-dispatcher` (including when `Ack check` fails a run whose `Report delivery status` calls errored), that includes the Cloud Scheduler `Authorization: Bearer <oidc-id-token>` header. That token expires after 1 hour and is scoped strictly to `aud = n8n_uri`.
    - Successful runs (including rejected non-owner messages and 401 dispatcher rejections) are never saved (`EXECUTIONS_DATA_SAVE_ON_SUCCESS=none`), and access to Neon or the n8n owner account already implies full control of the service; operators MUST treat n8n execution data as secret.
  - Defense in depth: even if the secret header passes, every non-owner `chat.id` stops at `Owner chat only` with zero HTTP calls and zero Telegram replies, returning `200 OK` so Telegram does not infinitely retry.
- **Alternatives Considered**:
  - Unauthenticated webhook relying only on `owner_chat_id`: Weaker defense in depth; allows arbitrary internet callers to trigger Cloud Run cold starts and forge `chat.id` JSON payloads.

## R-005: External Persistence on Neon PostgreSQL & Startup Readiness

- **Decision**: Store n8n state in a dedicated database (`n8n`) inside the existing Neon Serverless PostgreSQL 16 project using the **direct** Neon endpoint (`ep-....<region>.aws.neon.tech`, not `-pooler`, so TypeORM startup migrations and advisory locks never hit PgBouncer transaction-mode restrictions; `max_instance_count = 1` keeps connection count minimal) with `DB_TYPE=postgresdb`, `DB_POSTGRESDB_SSL_ENABLED=true`, `DB_POSTGRESDB_SSL_REJECT_UNAUTHORIZED=true`, and `N8N_DB_PASSWORD` / `N8N_ENCRYPTION_KEY` stored in GCP Secret Manager and mounted as Cloud Run secret env vars. Configure a Cloud Run HTTP `startup_probe` on `/healthz/readiness` (`initial_delay_seconds = 10`, `period_seconds = 5`, `timeout_seconds = 5`, `failure_threshold = 24`), harden the runtime with `N8N_BLOCK_ENV_ACCESS_IN_NODE=true`, `N8N_DIAGNOSTICS_ENABLED=false`, and `N8N_VERSION_NOTIFICATIONS_ENABLED=false`, and set `EXECUTIONS_DATA_PRUNE=true`, `EXECUTIONS_DATA_MAX_AGE=168`, `EXECUTIONS_DATA_SAVE_ON_SUCCESS=none`, `EXECUTIONS_DATA_SAVE_ON_ERROR=all`.
- **Rationale**:
  - Cloud Run filesystems are ephemeral; external PostgreSQL is mandatory for state persistence across scale-to-zero cycles.
  - Reusing the existing Neon project (separate database `n8n` so Alembic migrations in `analytics-py` remain completely isolated) incurs US$ 0 extra database cost. At 0.25 CU with 5-min auto-suspend and 48 runs/day, Neon compute is ~30 CU-hours/month (within the 100 CU-hours/month free tier).
  - The `/healthz/readiness` startup probe ensures Cloud Run holds incoming Telegram or Cloud Scheduler requests until n8n has connected to Neon, completed database migrations, and mounted all active webhook routes — preventing cold-start `404`/`502` errors (unlike `/healthz`, which only checks liveness).
  - Setting `N8N_BLOCK_ENV_ACCESS_IN_NODE=true` prevents JavaScript Code nodes from reading `DB_POSTGRESDB_PASSWORD` or `N8N_ENCRYPTION_KEY` via `process.env`, while disabling telemetry (`N8N_DIAGNOSTICS_ENABLED=false`, `N8N_VERSION_NOTIFICATIONS_ENABLED=false`) eliminates unnecessary outbound calls on cold start.
  - Pruning successful executions keeps Neon storage well below the 0.5 GB free tier.
- **Alternatives Considered**:
  - Cloud SQL PostgreSQL: Always-on cost (~US$ 10–15/month minimum) violates Constitution Principle III.
  - GCS FUSE volume with SQLite: SQLite over FUSE is prone to database corruption and locking issues on cold starts/restarts.

## R-006: Container Image Management & Terraform Ownership

- **Decision**: Use the official pinned upstream image `docker.io/n8nio/n8n:<pinned-version>` (e.g., `docker.io/n8nio/n8n:1.100.1`, configurable via Terraform variable `n8n_image` with validation forbidding `:latest` or untagged images). Terraform directly owns the `n8n` image (no `ignore_changes` on image and no `deploy.yml` build step).
- **Rationale**:
  - SpawnOps has no custom n8n nodes to compile; building a wrapper image in Artifact Registry would consume storage and CI minutes unnecessarily.
  - Pinning an explicit version tag guarantees reproducible deployments and satisfies supply-chain hygiene.
  - `sa-github-deploy` does NOT need `roles/run.developer` or `iam.serviceAccountUser` on `n8n` / `sa-n8n`, preserving strict least privilege.
- **Alternatives Considered**:
  - Custom Dockerfile in repo built by `deploy.yml`: Unnecessary operational overhead for an upstream off-the-shelf image.
