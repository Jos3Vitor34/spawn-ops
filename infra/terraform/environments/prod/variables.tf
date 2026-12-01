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

variable "nuuvem_enabled" {
  description = "collector-go NUUVEM_ENABLED (off by default: www.nuuvem.com serves an anti-bot challenge to non-browser clients)."
  type        = bool
  default     = false
}

variable "nuuvem_rate_limit_interval" {
  description = "collector-go NUUVEM_RATE_LIMIT_INTERVAL (1s = 1 req/s)."
  type        = string
  default     = "1s"
}

variable "epic_rate_limit_interval" {
  description = "collector-go EPIC_RATE_LIMIT_INTERVAL (1s = 1 req/s)."
  type        = string
  default     = "1s"
}

variable "search_storefront_timeout" {
  description = "collector-go SEARCH_STOREFRONT_TIMEOUT (<= 4s, Constitution Principle I)."
  type        = string
  default     = "4s"
}

variable "compare_rate_limit_requests" {
  description = "analytics-py COMPARE_RATE_LIMIT_REQUESTS per caller and window."
  type        = number
  default     = 10
}

variable "compare_rate_limit_window_seconds" {
  description = "analytics-py COMPARE_RATE_LIMIT_WINDOW_SECONDS."
  type        = number
  default     = 60
}

variable "deletion_protection" {
  description = "Protect the Cloud Run services from accidental deletion."
  type        = bool
  default     = true
}
