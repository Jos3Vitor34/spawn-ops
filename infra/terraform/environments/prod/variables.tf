variable "project_id" {
  description = "GCP project ID of the production environment."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{4,28}[a-z0-9]$", var.project_id))
    error_message = "project_id must be a valid GCP project ID."
  }
}

variable "region" {
  description = "Region of every regional resource (Always Free tier eligible)."
  type        = string
  default     = "us-central1"
}

variable "github_repository" {
  description = "GitHub repository allowed to deploy through Workload Identity Federation."
  type        = string
  default     = "Jos3Vitor34/spawn-ops"
}

variable "github_ref" {
  description = "Git ref allowed to deploy."
  type        = string
  default     = "refs/heads/main"
}

variable "catalog_bucket_name" {
  description = "Catalog manifest bucket name; defaults to <project_id>-catalog-manifest."
  type        = string
  default     = null
}

variable "collection_timeout_seconds" {
  description = "collector-go COLLECTION_TIMEOUT in seconds (Cloud Run timeout and Scheduler attempt_deadline are this + 30s)."
  type        = number
  default     = 600

  validation {
    condition     = var.collection_timeout_seconds >= 10 && var.collection_timeout_seconds <= 1770 && floor(var.collection_timeout_seconds) == var.collection_timeout_seconds
    error_message = "collection_timeout_seconds must be a whole number between 10 and 1770 (Cloud Scheduler max attempt_deadline is 1800s)."
  }
}

variable "steam_rate_limit_interval" {
  description = "collector-go STEAM_RATE_LIMIT_INTERVAL."
  type        = string
  default     = "2s"
}

variable "gog_rate_limit_interval" {
  description = "collector-go GOG_RATE_LIMIT_INTERVAL."
  type        = string
  default     = "500ms"
}

variable "deletion_protection" {
  description = "Protect the Cloud Run services from accidental deletion."
  type        = bool
  default     = true
}
