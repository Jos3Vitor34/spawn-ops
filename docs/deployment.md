# Production deployment (two-stage Terraform bootstrap)

> Português: [deployment.pt-BR.md](deployment.pt-BR.md)

How to provision the whole stack on a fresh GCP project and ship it through keyless GitHub Actions.

Everything is provisioned by Terraform in `infra/terraform/environments/prod/`, and application
images are shipped by `.github/workflows/deploy.yml` through keyless Workload Identity Federation.
WIF trusts only the `main` branch of `Jos3Vitor34/spawn-ops`, so the deployment code must be on
`main` first.

Prerequisites: a GCP project with billing enabled, `gcloud` authenticated as a project owner
(`gcloud auth login` and `gcloud auth application-default login`), Terraform 1.9+, `openssl`,
the GitHub CLI `gh` authenticated with admin rights on the repository (for `gh variable set`),
and a Neon project with a PostgreSQL 16 database.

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

### Step 2: staged apply (APIs, secret shells, service accounts, WIF)

```bash
terraform apply -var="project_id=${PROJECT_ID}" -var="region=${REGION}" \
  -target=google_project_service.apis \
  -target=module.storage_secrets \
  -target=module.iam_wif
```

This apply enables the APIs and creates the Secret Manager secrets (without versions), the
catalog bucket, the five service accounts and the WIF pool and provider. Terraform warns that
`-target` is for exceptional use; it is expected here.

### Step 3: add the three secret versions

Cloud Run refuses to create a revision that references a secret without a version, so populate
them before the full apply. Read each value from the prompt, so it never lands in shell history
or in a file:

```bash
read -rsp 'Neon pooled URL: ' NEON_POOLED_URL; echo
printf '%s' "$NEON_POOLED_URL" | tr -d '\r\n' | gcloud secrets versions add NEON_DATABASE_URL --data-file=-
read -rsp 'Neon direct URL: ' NEON_DIRECT_URL; echo
printf '%s' "$NEON_DIRECT_URL" | tr -d '\r\n' | gcloud secrets versions add NEON_DIRECT_DATABASE_URL --data-file=-
openssl rand -hex 32 | tr -d '\r\n' | gcloud secrets versions add OPERATOR_API_TOKEN --data-file=-
unset NEON_POOLED_URL NEON_DIRECT_URL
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
- Keep the operator token in your password manager. n8n and operators need it, and you can read
  it back with `gcloud secrets versions access latest --secret=OPERATOR_API_TOKEN`.

### Step 4: full apply

```bash
terraform apply -var="project_id=${PROJECT_ID}" -var="region=${REGION}"
```

This apply creates:

- Artifact Registry;
- both Cloud Run services, on a public placeholder image whose image and client fields
  Terraform ignores afterwards;
- Pub/Sub: the topic, the DLQ, the DLQ pull subscription, the OIDC push subscription, and
  `roles/iam.serviceAccountTokenCreator` for the Pub/Sub service agent on `sa-pubsub-push`;
- the Cloud Scheduler job;
- `roles/run.invoker` on `collector-go` for the `analytics-py` service account, and the
  Phase 2 settings (`COLLECTOR_SEARCH_URL` wired to the collector URL, `NUUVEM_ENABLED`, the
  Epic/Nuuvem rate-limit intervals, `SEARCH_STOREFRONT_TIMEOUT`, `COMPARE_RATE_LIMIT_*`), all
  overridable through Terraform variables.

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

### Step 5: configure GitHub and deploy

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
verifies the scale-to-zero guardrail.

### Step 6: verify production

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

Then import and smoke-test the n8n workflows as described in [n8n alert workflow](n8n.md#n8n-alert-workflow)
and [n8n Telegram command bot](n8n.md#n8n-telegram-command-bot).

A healthy deployment looks like this in the Cloud Run console: both services in `us-central1`,
scaling between bursts over the last 7 days.

![Cloud Run overview with analytics-py and collector-go healthy in us-central1](assets/cloud-run-services.png)
