# Production deployment (staged Terraform bootstrap)

> Português: [deployment.pt-BR.md](deployment.pt-BR.md)

How to provision the whole stack on a fresh GCP project and ship it through keyless GitHub Actions.

Everything is provisioned by Terraform in `infra/terraform/environments/prod/`, and application
images are shipped by `.github/workflows/deploy.yml` through keyless Workload Identity Federation.
WIF trusts only the `main` branch of `Jos3Vitor34/spawn-ops`, so the deployment code must be on
`main` first.

Prerequisites: a GCP project with billing enabled, `gcloud` authenticated as a project owner
(`gcloud auth login` and `gcloud auth application-default login`), Terraform 1.9+, `openssl`,
the GitHub CLI `gh` authenticated with admin rights on the repository (for `gh variable set`),
and a Neon project with a PostgreSQL 16 database for `analytics-py`.

```bash
export PROJECT_ID=<gcp-project-id>
export REGION=us-central1
export STATE_BUCKET=${PROJECT_ID}-tfstate
gcloud config set project "$PROJECT_ID"
```

### Step 1: create the Terraform state bucket (once)

```bash
gcloud storage buckets create "gs://${STATE_BUCKET}" --location="$REGION" \
  --uniform-bucket-level-access --public-access-prevention
gcloud storage buckets update "gs://${STATE_BUCKET}" --versioning

cd infra/terraform/environments/prod
terraform init -backend-config="bucket=${STATE_BUCKET}"
```

### Step 2: create the n8n database and its local variables

n8n keeps its owner account, workflows and encrypted credentials in its own database on the same
Neon project, isolated from the `analytics-py` schema and its Alembic migrations.

1. In the Neon Console, create a database named `n8n` owned by a dedicated role (for example
   `n8n_user`) with a strong password. Keep the password for Step 4.
2. Note the **direct** host (`ep-….<region>.aws.neon.tech`, without `-pooler`). n8n runs its
   database migrations at startup, and they need a real session, which PgBouncer's transaction
   mode does not provide. With at most one n8n instance, the direct endpoint uses very few
   connections.
3. Every plan needs the two root variables that have no default, so put them in a local,
   gitignored file (`*.auto.tfvars` is in `.gitignore`) before the first apply:

   ```hcl
   # infra/terraform/environments/prod/n8n.auto.tfvars
   n8n_db_host = "ep-xxxx-xxxx.<region>.aws.neon.tech"
   n8n_db_user = "n8n_user"
   ```

### Step 3: staged apply (APIs, secret shells, service accounts, WIF)

```bash
terraform apply -var="project_id=${PROJECT_ID}" -var="region=${REGION}" \
  -target=google_project_service.apis \
  -target=module.storage_secrets \
  -target=module.iam_wif
```

This apply enables the APIs and creates the Secret Manager secrets (without versions), the
catalog bucket, the six service accounts (including `sa-n8n`, which can read only the two n8n
secrets) and the WIF pool and provider. Terraform warns that
`-target` is for exceptional use; it is expected here.

### Step 4: add the five secret versions

Cloud Run refuses to create a revision that references a secret without a version, so populate
them before the full apply. Read each value from the prompt, so it never lands in shell history
or in a file:

```bash
read -rsp 'Neon pooled URL: ' NEON_POOLED_URL; echo
printf '%s' "$NEON_POOLED_URL" | tr -d '\r\n' | gcloud secrets versions add NEON_DATABASE_URL --data-file=-
read -rsp 'Neon direct URL: ' NEON_DIRECT_URL; echo
printf '%s' "$NEON_DIRECT_URL" | tr -d '\r\n' | gcloud secrets versions add NEON_DIRECT_DATABASE_URL --data-file=-
openssl rand -hex 32 | tr -d '\r\n' | gcloud secrets versions add OPERATOR_API_TOKEN --data-file=-
read -rsp 'Neon n8n role password: ' N8N_DB_PASSWORD; echo
printf '%s' "$N8N_DB_PASSWORD" | tr -d '\r\n' | gcloud secrets versions add N8N_DB_PASSWORD --data-file=-
openssl rand -hex 32 | tr -d '\r\n' | gcloud secrets versions add N8N_ENCRYPTION_KEY --data-file=-
unset NEON_POOLED_URL NEON_DIRECT_URL N8N_DB_PASSWORD
```

- `NEON_DATABASE_URL`: the Neon **pooled** (`-pooler`) connection string, used by the runtime.
- `NEON_DIRECT_DATABASE_URL`: the Neon **direct** connection string, used only by the Alembic
  migrations in `deploy.yml`.
- Standard `postgresql://…?sslmode=require` URLs are fine; the service normalizes them for
  asyncpg.
- Every value goes through `tr -d '\r\n'` before it reaches Secret Manager. On Windows (Git
  Bash, WSL reading Windows files, values pasted from Windows apps) a stray CR or LF would be
  stored as part of the secret, which corrupts the database URLs and makes every operator
  request fail the constant-time `OPERATOR_API_TOKEN` comparison. To check a stored value
  without printing it, run
  `gcloud secrets versions access latest --secret=OPERATOR_API_TOKEN | tr -cd '\r\n' | wc -c`;
  it must print `0`.
- `N8N_DB_PASSWORD`: the password of the n8n role from Step 2. `N8N_ENCRYPTION_KEY`: the key
  n8n encrypts its stored credentials with.
- **Never add a new version to `N8N_ENCRYPTION_KEY`** once n8n has stored credentials: n8n
  could no longer decrypt them, and every credential would have to be created again. Back the
  key up in your password manager instead
  (`gcloud secrets versions access latest --secret=N8N_ENCRYPTION_KEY`).
- On Cloud Run, `analytics-py` refuses to start with an `OPERATOR_API_TOKEN` shorter than 32
  characters, or with whitespace at either end. The command above creates 64 characters.
- Keep the operator token in your password manager. n8n and operators need it, and you can read
  it back with `gcloud secrets versions access latest --secret=OPERATOR_API_TOKEN`.

### Step 5: private n8n service and owner account

On its first start, n8n serves a setup page where the first visitor creates the owner account.
Create the service without its public `allUsers` invoker binding first, so nobody else can
reach that page, and claim the owner account through an authenticated proxy:

```bash
terraform apply -var="project_id=${PROJECT_ID}" -var="region=${REGION}" \
  -target=module.cloud_run.google_cloud_run_v2_service.n8n
gcloud run services proxy n8n --region="$REGION" --port=5678
```

Open `http://127.0.0.1:5678`, create the owner account (it is stored in Neon) and stop the
proxy with `Ctrl+C`. The first start can take about a minute while n8n migrates its database.

### Step 6: full apply

```bash
terraform apply -var="project_id=${PROJECT_ID}" -var="region=${REGION}"
```

This apply creates:

- Artifact Registry;
- the `collector-go` and `analytics-py` Cloud Run services, on a public placeholder image
  whose image and client fields Terraform ignores afterwards;
- the public `allUsers` invoker on `n8n` (Telegram cannot send IAM tokens, so the workflows
  authenticate each webhook themselves) and the `n8n-dispatch-alerts` Cloud Scheduler job,
  which calls the dispatcher webhook 15 minutes after each collection (`15 */6 * * *`) with an
  OIDC token of `sa-scheduler` (`n8n_dispatch_paused = true` pauses it);
- Pub/Sub: the topic, the DLQ, the DLQ pull subscription, the OIDC push subscription, and
  `roles/iam.serviceAccountTokenCreator` for the Pub/Sub service agent on `sa-pubsub-push`;
- the collection Cloud Scheduler job;
- the four Cloud Monitoring alert policies and the operations dashboard (see
  [Step 9](#step-9-alerts-and-dashboard));
- `roles/run.invoker` on `collector-go` for the `analytics-py` service account, and the
  Phase 2 settings (`COLLECTOR_SEARCH_URL` wired to the collector URL, the Epic rate-limit
  interval, `SEARCH_STOREFRONT_TIMEOUT`, `COMPARE_RATE_LIMIT_*`), all overridable through
  Terraform variables.

If a freshly enabled API or service agent is not ready yet, wait a minute and run the apply
again.

**Optional: monthly billing budget.** `budget.tf` manages a monthly budget (`google_billing_budget`,
default R$ 60, alerts at 50%, 90% and 100% of gross spend, scoped to this project) when
`billing_account_id` is set. Keep the ID out of Git in a local, gitignored
`environments/prod/budget.auto.tfvars`:

```hcl
billing_account_id = "XXXXXX-XXXXXX-XXXXXX"   # gcloud billing accounts list
```

To adopt a budget created in the console, run `gcloud billing budgets list
--billing-account=<ID> --billing-project=${PROJECT_ID}`, then
`terraform import 'google_billing_budget.monthly[0]' billingAccounts/<ID>/budgets/<BUDGET_ID>`.
Review the first plan: it moves the budget to the settings above. The resource has
`prevent_destroy`, so once the budget is managed, every plan run without `budget.auto.tfvars`
fails instead of deleting the budget. The budget is managed with your own ADC identity; the
GitHub deploy service account has no billing permissions.

### Step 7: configure GitHub and deploy

Set the repository **variables** (not secrets) from the Terraform outputs:

```bash
gh variable set GCP_PROJECT_ID --body "$PROJECT_ID"
gh variable set GCP_WORKLOAD_IDENTITY_PROVIDER --body "$(terraform output -raw workload_identity_provider)"
gh variable set GCP_DEPLOY_SERVICE_ACCOUNT --body "$(terraform output -raw github_deploy_service_account)"
gh variable set ARTIFACT_REGISTRY_REPOSITORY --body "$(terraform output -raw artifact_registry_repository)"
gh variable set GCP_REGION --body "$REGION"   # optional, defaults to us-central1
```

`deploy.yml` runs automatically after a successful CI run on a push to `main`. You can also start
it by hand with `gh workflow run deploy.yml --ref main`. It authenticates through WIF, builds
both images, gates them with `trivy image` (HIGH/CRITICAL), pushes them, runs
`alembic upgrade head` against the direct Neon URL, deploys the revisions with
`min-instances=0` (`collector-go`: max 2 instances, concurrency 8, matching Terraform), and
verifies the scale-to-zero guardrail. It does not touch `n8n`: Terraform owns its pinned
image, so an n8n upgrade is a change to `n8n_image` followed by `terraform apply` (see
[Upgrading n8n](#upgrading-n8n)).

### Step 8: verify production

Register at least one game before the first collection; until then the collector has no manifest
and the cycle fails. The token is passed through a file descriptor, so it never appears in the
process list:

```bash
ANALYTICS_URL=$(terraform output -raw analytics_uri)
curl -fsS "$ANALYTICS_URL/health"

OPERATOR_TOKEN=$(gcloud secrets versions access latest --secret=OPERATOR_API_TOKEN | tr -d '\r\n')
curl -fsS -X POST "$ANALYTICS_URL/api/v1/games" \
  -H @<(printf 'Authorization: Bearer %s\n' "$OPERATOR_TOKEN") \
  -H 'Content-Type: application/json' \
  -d '{"title":"Elden Ring","listings":[{"storefront":"steam","external_id":"1245620","store_url":"https://store.steampowered.com/app/1245620/","currency":"BRL","target_price_cents":15000}]}'
unset OPERATOR_TOKEN

gcloud scheduler jobs run collector-go-collect --location="$REGION"        # one collection cycle now
gcloud logging read 'resource.type="cloud_run_revision" AND jsonPayload.trace_id:*' --limit=20 --freshness=15m
gcloud pubsub subscriptions pull raw-game-prices-dlq-pull --limit=5        # should be empty
curl -fsS "$ANALYTICS_URL/api/v1/prices/compare?q=hollow%20knight" | jq '{cache_hit, partial_failure, storefront_statuses}'
```

Check that n8n is up over HTTPS. The first request after an idle period starts an instance,
so it can take about 15 seconds:

```bash
N8N_URI=$(terraform output -raw n8n_uri)
curl -fsS "$N8N_URI/healthz/readiness"    # {"status":"ok"}
```

Then import and smoke-test the n8n workflows as described in [n8n alert workflow](n8n.md#n8n-alert-workflow)
and [n8n Telegram command bot](n8n.md#n8n-telegram-command-bot).

A healthy deployment looks like this in the Cloud Run console: the `n8n`, `analytics-py` and
`collector-go` services in `us-central1`, scaling between bursts over the last 7 days. The
`n8n-import-test` entry in the chart legend is a temporary service from the n8n image-import
test, deleted afterwards.

![Cloud Run overview with n8n, analytics-py and collector-go healthy in us-central1](assets/cloud-run-services.png)

### Step 9: alerts and dashboard

Step 6 already created the four alert policies and the dashboard, but no one is notified until you
set an address. Put it in a local, gitignored `environments/prod/monitoring.auto.tfvars`:

```hcl
monitoring_alert_email = "you@example.com"
```

The address is stored only in that file and in the private Terraform state bucket. Never commit it.
Apply with your own ADC identity (the GitHub deploy service account has no monitoring role), then
plan again:

```bash
terraform plan -var="project_id=${PROJECT_ID}" -var="region=${REGION}" -out=monitoring.tfplan
terraform apply monitoring.tfplan && rm monitoring.tfplan
terraform plan -var="project_id=${PROJECT_ID}" -var="region=${REGION}"   # must report "No changes"
terraform output -raw monitoring_dashboard_url                          # open it in the browser
```

The "no price events" alert starts to watch only after the first publish that follows an apply which
creates or changes it. Apply while collections work, and check that the next one publishes.

To test the whole path without touching the price data, publish a message straight to the
dead-letter topic. First check that no real event waits there: triage it before the test.

```bash
gcloud pubsub subscriptions pull raw-game-prices-dlq-pull --limit=10      # must list 0 items
gcloud pubsub topics publish raw-game-prices-dlq --message='monitoring smoke test'
```

The email should arrive within a few minutes. Then pull the message, check that `DATA` is
`monitoring smoke test`, and acknowledge only that one within 60 seconds, which closes the incident:

```bash
gcloud pubsub subscriptions pull raw-game-prices-dlq-pull --limit=1       # shows DATA and ACK_ID
gcloud pubsub subscriptions ack raw-game-prices-dlq-pull --ack-ids='<ACK_ID>'
```

Optional settings, in the same file:

| Variable | Default | Purpose |
| --- | --- | --- |
| `monitoring_additional_notification_channels` | `[]` | Existing Cloud Monitoring channels to notify too |
| `monitoring_cloud_run_5xx_threshold` | `1` | 5xx responses of one service that open an incident |
| `monitoring_cloud_run_5xx_alignment_period_seconds` | `300` | Window in which they are counted |
| `monitoring_publish_absence_duration_seconds` | `25200` (7 h) | Silence that opens an incident (6.5 h to 23.5 h) |

**Triage.** Every notification carries its full runbook. Logs Explorer opens on the last 5 minutes, so
widen the time range first. In short:

| Alert | Start here |
| --- | --- |
| Dead-letter queue | Pull with `gcloud pubsub subscriptions pull raw-game-prices-dlq-pull --limit=5 --format=json`, **without** `--auto-ack`. Follow the `event_id` and `trace_id` attributes in the `analytics-py` logs, fix the cause and publish the event again to `raw-game-prices` (ingestion is idempotent). Acknowledge the original only after `pubsub_message_processed` appears for that `event_id`. Messages are deleted after 7 days. |
| Cloud Run 5xx | Read the logs of the service named in the subject with `severity>=ERROR`, then check Neon and the latest revision. An isolated 503 of an idle `n8n` usually recovers by itself. Never roll `n8n` back by moving traffic after an upgrade (see [Upgrading n8n](#upgrading-n8n)). |
| Cloud Scheduler failure | **First check what Cloud Run answered to that request** (`/internal/collect` or `/webhook/spawnops-dispatch-alerts`). On 2026-12-18 Cloud Scheduler logged a 502 while `n8n` completed the same request with a 200 after 114 s. Only a confirmed failure needs `gcloud scheduler jobs run <job> --location="$REGION"`: the jobs never retry. |
| No price events | Find the `collection_cycle_*` entries in the `collector-go` logs. `collection_cycle_failed` points to the catalog manifest. `collection_cycle_completed` with `published_events` at 0 points to the storefront errors of that `trace_id`. No entry at all points to the `collector-go-collect` job. |

A 5xx incident closes once the counting window (5 minutes by default) has no 5xx, plus a short delay:
the one of 2026-12-29 closed 9 minutes after the error. If the service stops sending data before that,
it closes 45 minutes or more after the last error. A Cloud Scheduler incident should also take 45
minutes or more, because its data stops about a minute after the failure (none had happened in
production by 2026-12-30). While an incident is open, new errors of the same service or job join it and
send no new email.

Cloud Scheduler entries on the dashboard are log entries, not runs: a successful run writes 2 `INFO`,
and a failed one writes 1 `INFO` and 1 `ERROR`. Do not read `INFO / 2` as the number of successes.

Pausing `collector-go-collect` for longer than the absence window opens the "no price events" alert.
Snooze the policy in the console before planned maintenance.

### Adding n8n to an existing deployment

A deployment bootstrapped before n8n moved to Cloud Run only needs the n8n parts:

1. Step 2 (Neon database and `n8n.auto.tfvars`).
2. A targeted apply of the new secret shells and `sa-n8n`:

   ```bash
   terraform apply -var="project_id=${PROJECT_ID}" -var="region=${REGION}" \
     -target=module.storage_secrets -target=module.iam_wif
   ```

3. Only the two n8n secret versions (running all of Step 4 again would add new versions to the
   other secrets and rotate the operator token):

   ```bash
   read -rsp 'Neon n8n role password: ' N8N_DB_PASSWORD; echo
   printf '%s' "$N8N_DB_PASSWORD" | tr -d '\r\n' | gcloud secrets versions add N8N_DB_PASSWORD --data-file=-
   openssl rand -hex 32 | tr -d '\r\n' | gcloud secrets versions add N8N_ENCRYPTION_KEY --data-file=-
   unset N8N_DB_PASSWORD
   ```

4. Step 5 (private service and owner account), then Step 6 (full apply).
5. The readiness check from Step 8, then the workflow import. Deactivate both workflows on the
   old n8n instance before you publish them on Cloud Run: otherwise alerts are dispatched
   twice, and the old Telegram trigger can take the bot's webhook back.

### Upgrading n8n

Terraform owns the n8n image (`n8n_image`), so an upgrade is a new image followed by
`terraform apply`. On its first start, a new n8n version migrates the `n8n` database in a single
transaction, and some migrations are one-way (from n8n 3.0, credentials are encrypted with a data
key that n8n stores in the database). Read the release's breaking changes and test both workflows
on the new version before you upgrade production. If the release drops the in-memory scheduler,
remove `N8N_SCHEDULER_ENABLED=false` from the module first and check the idle behavior again
(see [n8n.md](n8n.md#n8n-on-cloud-run)).

1. **Mirror the image.** Cloud Run cannot import the upstream `n8nio/n8n` images, which mix gzip
   and zstd layers (`ContainerImageImportFailed`), so production runs a gzip copy from Artifact
   Registry. The copy is not built by CI and is not scanned by CI's `trivy image` gate:

   ```bash
   N8N_VERSION=3.4.4
   N8N_MIRROR="${REGION}-docker.pkg.dev/${PROJECT_ID}/$(terraform output -raw artifact_registry_repository)/n8n:${N8N_VERSION}"
   gcloud auth configure-docker "${REGION}-docker.pkg.dev"
   echo "FROM docker.io/n8nio/n8n:${N8N_VERSION}" | docker buildx build --platform linux/amd64 \
     --output "type=image,name=${N8N_MIRROR},push=true,compression=gzip,force-compression=true" -
   echo "$N8N_MIRROR"
   ```

   Scan the mirror before you use it, with the tiered gate of
   [decision 11](decisions.md#11-the-n8n-image-is-an-upstream-mirror-with-a-tiered-trivy-gate).
   Fixable CRITICAL findings block the upgrade:
   `trivy image --exit-code 1 --severity CRITICAL --ignore-unfixed "$N8N_MIRROR"` (override only in a
   documented emergency where the new release strictly reduces exposure). Then list the
   fixable HIGH findings for triage:
   `trivy image --severity HIGH,CRITICAL --ignore-unfixed "$N8N_MIRROR"`. They do not block when
   they all come from the upstream image, the release does not regress the running one, and the
   compensating controls still hold. Record the new counts in decision 11 when the accepted
   baseline changes.

   Set `n8n_image` in `n8n.auto.tfvars` to the printed mirror. The module sets the webhook base URL
   in `N8N_WEBHOOK_URL`, which n8n 3.x reads. n8n 1.x reads only `WEBHOOK_URL` and would fall back
   to `https://<host>:5678/`, so do not run the current module with a 1.x image (the `n8n_image`
   validation rejects images older than 3.x). A first
   deployment hits the same import error at Step 5: create the repository first
   (`terraform apply ... -target=module.cloud_run.google_artifact_registry_repository.images`) and
   push the mirror before Step 5.
2. **Back up only what you would restore.** Create a Neon branch from the primary branch. It copies
   every database on that branch, including the `analytics-py` one. To roll back, set `n8n_image`
   back to the previous image (for a 1.x image, apply from a commit that still sets `WEBHOOK_URL`)
   and restore only the `n8n` database from the backup branch (for example `pg_dump` of `n8n` from
   the backup branch, then `pg_restore --clean` into the primary branch). Never reset the primary
   branch to the backup: that would also roll back the price history and alert state, and the
   dispatcher would send old alerts again.
3. **Pause the dispatcher during the switch**, so an old and a new instance never dispatch at the
   same time: `gcloud scheduler jobs pause n8n-dispatch-alerts --location="$REGION"`, and set
   `n8n_dispatch_paused = true` in `n8n.auto.tfvars` so the apply below keeps it paused
   (Terraform resumes a job that was paused outside of it).
4. **Apply and watch the first start.** Run `terraform apply` and follow
   `gcloud run services logs read n8n --region="$REGION"`. The migrations run before
   `/healthz/readiness` returns 200, and the startup probe allows about 240 s. 1.123.103 to 3.4.4
   took about 95 s in a local test with 30 ms of database latency, and about 60 s in production.
   If the probe gives up first, n8n rolls the migration transaction back, the new revision fails,
   and the previous revision keeps serving the unchanged database.
5. **Verify and resume.** Run the smoke tests in [n8n.md](n8n.md), then set
   `n8n_dispatch_paused = false` (or remove it) and run `terraform apply`, which resumes the job.
