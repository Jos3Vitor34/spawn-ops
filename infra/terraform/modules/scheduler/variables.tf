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
