# 6-hourly collection trigger (Constitution Principle I): Cloud Scheduler calls collector-go
# POST /internal/collect with an OIDC token for the dedicated invoker service account.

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
