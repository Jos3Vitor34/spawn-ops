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

## R-005: External Persistence on Neon PostgreSQL, Idle Pool Tuning & Startup Readiness

- **Decision**: Store n8n state in a dedicated database (`n8n`) inside the existing Neon Serverless PostgreSQL project (currently PostgreSQL 16, which carries compatibility support in n8n 3.x; PostgreSQL 17 is recommended for future Neon upgrades or fresh deployments) using the **direct** Neon endpoint (`ep-....<region>.aws.neon.tech`, not `-pooler`, so TypeORM startup migrations and advisory locks never hit PgBouncer transaction-mode restrictions; `max_instance_count = 1` keeps connection count minimal) with `DB_TYPE=postgresdb`, `DB_POSTGRESDB_SSL_ENABLED=true`, `DB_POSTGRESDB_SSL_REJECT_UNAUTHORIZED=true`, `DB_POSTGRESDB_POOL_SIZE=10`, `DB_POSTGRESDB_IDLE_CONNECTION_TIMEOUT=900000`, `DB_PING_TIMEOUT_MS=30000`, `N8N_SCHEDULER_ENABLED=false`, and `N8N_DB_PASSWORD` / `N8N_ENCRYPTION_KEY` stored in GCP Secret Manager and mounted as Cloud Run secret env vars. Configure a Cloud Run HTTP `startup_probe` on `/healthz/readiness` (`initial_delay_seconds = 10`, `period_seconds = 5`, `timeout_seconds = 5`, `failure_threshold = 46`, giving a ~240 s startup budget), harden the runtime with `N8N_BLOCK_ENV_ACCESS_IN_NODE=true`, `N8N_DIAGNOSTICS_ENABLED=false`, and `N8N_VERSION_NOTIFICATIONS_ENABLED=false`, and set `EXECUTIONS_DATA_PRUNE=true`, `EXECUTIONS_DATA_MAX_AGE=168`, `EXECUTIONS_DATA_SAVE_ON_SUCCESS=none`, `EXECUTIONS_DATA_SAVE_ON_ERROR=all`.
- **Rationale**:
  - Cloud Run filesystems are ephemeral; external PostgreSQL is mandatory for state persistence across scale-to-zero cycles.
  - Reusing the existing Neon project (separate database `n8n` so Alembic migrations in `analytics-py` remain completely isolated) incurs US$ 0 extra database cost. At 0.25 CU with 5-min auto-suspend and 48 runs/day, Neon compute is ~30 CU-hours/month (within the 100 CU-hours/month free tier).
  - **PostgreSQL 16 vs 17 on n8n 3.x**: n8n 3.x recommends PostgreSQL 17 and keeps PostgreSQL 16 on compatibility support. Because the existing SpawnOps Neon project runs PG 16 (and the in-place `1.123.103 -> 3.4.4` migration of 267 migrations was verified cleanly on PG 16), staying on PG 16 avoids an unrelated database-engine migration right now; upgrading Neon to PG 17 is tracked as a future maintenance step before n8n drops PG 16 compatibility.
  - **Idle CPU DB pool, ping & durable-scheduler tuning (n8n 3.x under `cpu_idle = true`)**: After the 2026-12-05 upgrade to `3.4.4`, Cloud Run instances returned `503 "Database is not ready"` ~1 minute after traffic stopped until scale-to-zero. While `1.123.103` and `3.4.4` share the same defaults (`DB_POSTGRESDB_POOL_SIZE=2`, `DB_POSTGRESDB_IDLE_CONNECTION_TIMEOUT=30000`, 2 s ping interval with `DB_PING_TIMEOUT_MS=5000`), n8n 3.x runs heavier background DB tasks (`DurableScheduler`, publish outbox, system tasks). Under Cloud Run's idle CPU throttling, closing idle sockets every 30 s forces new TCP+TLS handshakes to Neon that time out, exhausting the 2-connection pool and failing the 5 s DB ping; once marked disconnected, subsequent requests fail with `503` in milliseconds and never hold CPU long enough to recover.
    - Raising the pool to `10` (well within Neon free tier connection limits at `max_instance_count = 1`), extending idle connection timeout to `900000` ms (15 min, matching Cloud Run's idle instance lifetime without preventing Neon scale-to-zero, which depends on queries rather than open idle sockets), and raising `DB_PING_TIMEOUT_MS` to `30000` ms substantially reduced failures, but production observation (`n8n-00006-cwj`) still showed a ~3–8 min `503` window after cold starts, and a 2-round throttled-CPU harness (0.01 vCPU, TLS, 25 ms, 120 s idle) still recorded 16 connection timeouts, 1 ping failure, and 7 failed scheduler cycles under pool/ping tuning alone.
    - Adding `N8N_SCHEDULER_ENABLED=false` eliminated all ping and scheduler failures in the same 2-round harness (2 timeouts, 0 failures). Code inspection and local boot verification confirmed that execution pruning (`EXECUTIONS_DATA_PRUNE=true`) and other system tasks still run on in-memory timers because `enabledForSystemTasks` defaults to `false`; only Schedule Triggers, polling triggers, and agent tasks rely on the durable scheduler, none of which are used by SpawnOps's webhook-driven workflows (R-002).
    - **Exit trigger (analogous to R-007)**: n8n `3.4.4` emits a deprecation warning for `N8N_SCHEDULER_ENABLED=false`, which falls back to the legacy in-memory scheduler scheduled for removal in a future release along with the env var. Review and remove `N8N_SCHEDULER_ENABLED=false` (re-evaluating Cloud Run idle behavior or upstream fixes) before upgrading to any n8n release that drops the in-memory scheduler.
  - **Startup probe margin & readiness semantics**: Starting in n8n `3.4.4`, `/healthz/readiness` requires `fullyReady`, so Cloud Run holds incoming Telegram or Cloud Scheduler requests until n8n has connected to Neon, completed database migrations, and mounted all published webhook routes — preventing cold-start `404`/`502` errors (unlike `/healthz`, which only checks liveness; note that in n8n 1.x `/healthz/readiness` did not wait for webhook mounting, which previously caused cold-start `404`s on the dispatcher). Because n8n runs all pending migrations inside a single transaction before `/healthz/readiness` returns `200`, major upgrades can be slow (`1.123.103 -> 3.4.4` took ~95 s locally at ~30 ms DB latency and ~60 s in production against the original `failure_threshold = 24` / ~130 s budget). Raising `failure_threshold` to `46` (~240 s budget) adds >2x headroom for major-version migrations at zero cost to normal cold starts (a healthy container still returns `200` on the first probe after boot, ~15 s). If the probe still expires, Cloud Run terminates the container, PostgreSQL rolls back the migration transaction cleanly, and the previous revision keeps serving.
  - Setting `N8N_BLOCK_ENV_ACCESS_IN_NODE=true` prevents JavaScript Code nodes from reading `DB_POSTGRESDB_PASSWORD` or `N8N_ENCRYPTION_KEY` via `process.env`, while disabling telemetry (`N8N_DIAGNOSTICS_ENABLED=false`, `N8N_VERSION_NOTIFICATIONS_ENABLED=false`) eliminates unnecessary outbound calls on cold start.
  - Pruning successful executions keeps Neon storage well below the 0.5 GB free tier.
- **Alternatives Considered**:
  - Cloud SQL PostgreSQL: Always-on cost (~US$ 10–15/month minimum) violates Constitution Principle III.
  - GCS FUSE volume with SQLite: SQLite over FUSE is prone to database corruption and locking issues on cold starts/restarts.
  - Pool/ping tuning alone without `N8N_SCHEDULER_ENABLED=false`: Left a ~3–8 min post-cold-start `503` window in production (`n8n-00006-cwj`) and 7 failed scheduler cycles in the throttled-CPU harness.
  - Setting `cpu_idle = false` (Plan C, rejected): Eliminates idle CPU throttling directly, but costs ~US$ 19–25/month (see R-001), violating Constitution Principle III (`< US$ 10/month`) without a constitutional amendment.

## R-006: Container Image Management, Gzip Mirror & Terraform Ownership

- **Decision**: Terraform directly owns the `n8n` image via the `n8n_image` variable (no `ignore_changes` on image and no `deploy.yml` build step), defaulting to the pinned upstream reference `docker.io/n8nio/n8n:3.4.4` with validation forbidding `:latest` or untagged images. **In production, `n8n_image` MUST point to a gzip-recompressed mirror in Artifact Registry** (`<region>-docker.pkg.dev/<project>/<repo>/n8n:<version>`, set in gitignored `n8n.auto.tfvars`), because Cloud Run rejects upstream `n8nio/n8n` images that mix gzip and zstd layers (`ContainerImageImportFailed`).
- **Rationale**:
  - SpawnOps has no custom n8n nodes to compile; mirroring the pinned upstream image with `docker buildx build --output type=image,...,compression=gzip,force-compression=true` resolves Cloud Run's layer-compression restriction without maintaining a custom Dockerfile or CI image build pipeline.
  - Pinning an explicit `MAJOR.MINOR.PATCH` tag guarantees reproducible deployments.
  - `sa-github-deploy` does NOT need `roles/run.developer` or `iam.serviceAccountUser` on `n8n` / `sa-n8n`, preserving strict least privilege.
  - **Accepted supply-chain trade-off**: Because the Artifact Registry mirror is pushed manually by the operator rather than built in `deploy.yml`, it is not scanned by CI's `trivy image` job; operators SHOULD scan the mirrored image locally before bumping `n8n_image`.
- **Alternatives Considered**:
  - Referencing `docker.io/n8nio/n8n:<version>` directly in Cloud Run: Fails at deploy time with `ContainerImageImportFailed` due to mixed gzip/zstd layers in upstream images.
  - Custom Dockerfile in repo built by `deploy.yml`: Adds CI minutes, Artifact Registry churn, and requires granting `sa-github-deploy` deployment permissions on `n8n`.

## R-007: Task Runner Execution Mode on Cloud Run (Internal vs External Sidecar)

- **Decision**: Remain on n8n's built-in internal task runner mode while supported in the 3.x release line (single container, `1 vCPU / 1 GiB`, `N8N_BLOCK_ENV_ACCESS_IN_NODE=true`), and defer migrating to external mode (`N8N_RUNNERS_MODE=external` with an `n8nio/runners:<version>` sidecar container) until n8n removes internal mode or a future feature introduces untrusted/Python code nodes.
- **Rationale**:
  - In n8n 3.x, internal task runner mode is deprecated in favor of external mode, which requires deploying a matching `n8nio/runners:<version>` sidecar container sharing a Secret Manager `N8N_RUNNERS_AUTH_TOKEN`.
  - On Cloud Run v2, adding an `n8nio/runners` sidecar requires: (1) a second gzip-recompressed Artifact Registry mirror pinned to the exact `n8n` version on every upgrade, (2) a new Secret Manager secret (`N8N_RUNNERS_AUTH_TOKEN`), and (3) additional container CPU/memory allocation and startup coordination, increasing cold-start latency and FinOps resource footprint.
  - SpawnOps's two workflows execute only repository-versioned, CI-tested JavaScript `Code` nodes with `N8N_BLOCK_ENV_ACCESS_IN_NODE=true`, so the multi-tenant sandboxing risk that motivates external runners does not apply to this single-owner deployment.
  - **Migration trigger**: Before upgrading to any n8n release that removes internal task runner mode (e.g., n8n 4.x), update `google_cloud_run_v2_service.n8n` to run a Cloud Run multi-container sidecar (`n8nio/runners:<version>` gzip mirror + `N8N_RUNNERS_MODE=external` + `N8N_RUNNERS_AUTH_TOKEN` from Secret Manager).
- **Alternatives Considered**:
  - Adopting the `n8nio/runners` sidecar immediately on `3.4.4`: Premature operational and FinOps overhead while internal mode remains functional in 3.x.
