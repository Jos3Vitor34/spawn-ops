# 6-hourly collection trigger (Constitution Principle I): Cloud Scheduler calls collector-go
# POST /internal/collect with an OIDC token for the dedicated invoker service account.
# 003 adds the 30-minute n8n alert dispatch trigger (POST to the dispatcher webhook, same identity).

terraform {
  required_version = ">= 1.9"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
  }
}

resource "google_cloud_run_v2_service_iam_member" "scheduler_invoker" {
  project  = var.project_id
  location = var.region
  name     = var.collector_service_name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${var.scheduler_sa_email}"
}

resource "google_cloud_scheduler_job" "collect" {
  project     = var.project_id
  region      = var.region
  name        = "collector-go-collect"
  description = "Runs one collector-go price collection cycle."
  schedule    = var.schedule
  time_zone   = var.time_zone

  # R-003: the attempt must outlive the whole cycle (COLLECTION_TIMEOUT + 30s, max 1800s).
  attempt_deadline = "${var.collection_timeout_seconds + 30}s"

  # R-003 requires zero retries: a retry would re-collect every listing with fresh event_ids, and
  # the next run is 6 hours away. Cloud Scheduler's default retryCount is already 0, so no
  # retry_config block is declared: the API omits the zero value on read, and an explicit
  # `retry_config { retry_count = 0 }` showed up as a perpetual plan diff.

  http_target {
    http_method = "POST"
    uri         = "${var.collector_uri}/internal/collect"

    oidc_token {
      service_account_email = var.scheduler_sa_email
      audience              = var.collector_uri
    }
  }

  depends_on = [google_cloud_run_v2_service_iam_member.scheduler_invoker]
}

# n8n alert dispatch (003, R-002): with request-based CPU, n8n runs only inside a request, so Cloud
# Scheduler POSTs the dispatcher webhook and the workflow answers once the batch is done. n8n is
# public (Telegram cannot mint ID tokens), so no invoker binding: the workflow itself verifies this
# OIDC token's issuer, audience and service account email before any other call.
locals {
  # Single source of the dispatch attempt deadline: the job uses it, and the
  # n8n_request_timeout_seconds validation checks the Cloud Run timeout covers it.
  n8n_dispatch_attempt_deadline_seconds = var.n8n_dispatch_timeout_seconds + 30
}

resource "google_cloud_scheduler_job" "n8n_dispatch_alerts" {
  project     = var.project_id
  region      = var.region
  name        = "n8n-dispatch-alerts"
  description = "Runs the n8n deal alert dispatcher (Discord and Telegram)."
  schedule    = var.n8n_dispatch_schedule
  time_zone   = var.time_zone

  # Each run wakes n8n, which keeps its Neon compute active for ~20 minutes (Cloud Run idle
  # lifetime plus the Neon auto-suspend delay), so the cadence is aligned with the collections.
  paused = var.n8n_dispatch_paused

  # The attempt must outlive the workflow's execution timeout. n8n runs one production execution at
  # a time (N8N_CONCURRENCY_PRODUCTION_LIMIT=1, R-005), so a dispatch can first wait up to ~60 s
  # behind a Telegram command; typical dispatches take far less than the 300 s timeout.
  attempt_deadline = "${local.n8n_dispatch_attempt_deadline_seconds}s"

  # Zero retries (the default, so no retry_config block; see the collect job): pending deliveries
  # are picked up by the next run, 6 hours later with the default schedule.

  http_target {
    http_method = "POST"
    uri         = "${var.n8n_uri}/webhook/spawnops-dispatch-alerts"

    oidc_token {
      service_account_email = var.scheduler_sa_email
      audience              = var.n8n_uri
    }
  }
}
