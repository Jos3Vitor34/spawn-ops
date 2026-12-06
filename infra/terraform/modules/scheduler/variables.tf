variable "project_id" {
  description = "GCP project ID."
  type        = string
}

variable "region" {
  description = "Cloud Scheduler and Cloud Run region."
  type        = string
  default     = "us-central1"
}

variable "collector_service_name" {
  description = "collector-go Cloud Run service name."
  type        = string
}

variable "collector_uri" {
  description = "collector-go service URL."
  type        = string

  validation {
    condition     = startswith(var.collector_uri, "https://")
    error_message = "collector_uri must be an https URL."
  }
}

variable "scheduler_sa_email" {
  description = "Service account whose OIDC token invokes collector-go."
  type        = string
}

variable "schedule" {
  description = "Cron schedule of the collection cycle."
  type        = string
  default     = "0 */6 * * *"
}

variable "time_zone" {
  description = "Time zone of the cron schedule."
  type        = string
  default     = "Etc/UTC"
}

variable "collection_timeout_seconds" {
  description = "collector-go COLLECTION_TIMEOUT in seconds; attempt_deadline is this + 30s."
  type        = number
  default     = 600

  validation {
    # Cloud Scheduler caps HTTP attempt_deadline at 1800s.
    condition     = var.collection_timeout_seconds >= 10 && var.collection_timeout_seconds <= 1770 && floor(var.collection_timeout_seconds) == var.collection_timeout_seconds
    error_message = "collection_timeout_seconds must be a whole number between 10 and 1770."
  }
}

# --- n8n alert dispatch (003, contracts/n8n-webhooks.md §1, research.md R-002) ---

variable "n8n_uri" {
  description = "Deterministic n8n URL: base of the dispatcher webhook and audience of its OIDC token."
  type        = string

  validation {
    condition     = startswith(var.n8n_uri, "https://") && !endswith(var.n8n_uri, "/")
    error_message = "n8n_uri must be an https URL without a trailing slash (it is also the exact OIDC audience)."
  }
}

variable "n8n_dispatch_schedule" {
  description = "Cron schedule of the n8n alert dispatch; the default runs 15 minutes after each collection (0 */6 * * *)."
  type        = string
  default     = "15 */6 * * *"
  nullable    = false
}

variable "n8n_dispatch_paused" {
  description = "Pauses the n8n alert dispatch job (kill switch, for example while the Neon free tier is near its limit)."
  type        = bool
  default     = false
  nullable    = false
}

variable "n8n_dispatch_timeout_seconds" {
  description = "Execution timeout of the dispatcher workflow in seconds; attempt_deadline is this + 30s."
  type        = number
  default     = 300
  nullable    = false

  validation {
    # Cloud Scheduler caps HTTP attempt_deadline at 1800s.
    condition     = var.n8n_dispatch_timeout_seconds >= 60 && var.n8n_dispatch_timeout_seconds <= 1770 && floor(var.n8n_dispatch_timeout_seconds) == var.n8n_dispatch_timeout_seconds
    error_message = "n8n_dispatch_timeout_seconds must be a whole number between 60 and 1770."
  }
}

variable "n8n_request_timeout_seconds" {
  description = "Cloud Run request timeout of the n8n service (cloud-run module output); must cover this job's attempt deadline."
  type        = number
  nullable    = false

  validation {
    # Cloud Run would otherwise cut the held-open dispatcher request before Cloud Scheduler stops
    # waiting for it (research.md R-005).
    condition     = var.n8n_request_timeout_seconds >= local.n8n_dispatch_attempt_deadline_seconds
    error_message = "n8n_request_timeout_seconds must be at least n8n_dispatch_timeout_seconds + 30 (the n8n-dispatch-alerts attempt deadline)."
  }
}
