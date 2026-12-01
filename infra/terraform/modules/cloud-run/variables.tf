variable "project_id" {
  description = "GCP project ID."
  type        = string
}

variable "region" {
  description = "Cloud Run and Artifact Registry region."
  type        = string
  default     = "us-central1"
}

variable "artifact_repository_id" {
  description = "Artifact Registry repository (deploy.yml ARTIFACT_REGISTRY_REPOSITORY)."
  type        = string
  default     = "spawnops"
}

variable "placeholder_image" {
  description = "Bootstrap image; deploy.yml replaces it and Terraform ignores later image changes."
  type        = string
  default     = "us-docker.pkg.dev/cloudrun/container/hello"
}

variable "deletion_protection" {
  description = "Protect the Cloud Run services from accidental `terraform destroy`."
  type        = bool
  default     = true
}

variable "collector_sa_email" {
  description = "collector-go runtime service account."
  type        = string
}

variable "analytics_sa_email" {
  description = "analytics-py runtime service account."
  type        = string
}

variable "github_deploy_sa_email" {
  description = "Deployer service account (Artifact Registry writer, Cloud Run developer)."
  type        = string
}

variable "pubsub_topic_id" {
  description = "Short ID of the raw-game-prices topic."
  type        = string
}

variable "catalog_bucket_name" {
  description = "Catalog manifest bucket."
  type        = string
}

variable "catalog_manifest_object" {
  description = "Catalog manifest object name."
  type        = string
  default     = "active-listings.json"
}

variable "collection_timeout_seconds" {
  description = "collector-go COLLECTION_TIMEOUT in seconds; the request timeout is this + 30s."
  type        = number
  default     = 600

  validation {
    # collector-go accepts 10s..29m30s, so Cloud Scheduler's 1800s attempt_deadline always fits.
    condition     = var.collection_timeout_seconds >= 10 && var.collection_timeout_seconds <= 1770 && floor(var.collection_timeout_seconds) == var.collection_timeout_seconds
    error_message = "collection_timeout_seconds must be a whole number between 10 and 1770."
  }
}

variable "steam_rate_limit_interval" {
  description = "collector-go STEAM_RATE_LIMIT_INTERVAL (2s = 0.5 req/s)."
  type        = string
  default     = "2s"
}

variable "gog_rate_limit_interval" {
  description = "collector-go GOG_RATE_LIMIT_INTERVAL (500ms = 2 req/s)."
  type        = string
  default     = "500ms"
}

variable "collector_max_instance_count" {
  description = "collector-go max instances (scale-to-zero; deploy.yml COLLECTOR_MAX_INSTANCES must match)."
  type        = number
  default     = 2

  validation {
    condition     = var.collector_max_instance_count >= 1 && var.collector_max_instance_count <= 2
    error_message = "collector_max_instance_count must be 1 or 2 (FinOps, research.md R-001)."
  }
}

variable "collector_max_request_concurrency" {
  description = "collector-go requests per instance (deploy.yml --concurrency must match)."
  type        = number
  default     = 8

  validation {
    condition     = var.collector_max_request_concurrency >= 1 && var.collector_max_request_concurrency <= 8
    error_message = "collector_max_request_concurrency must be between 1 and 8."
  }
}

variable "nuuvem_enabled" {
  description = "collector-go NUUVEM_ENABLED; www.nuuvem.com serves an anti-bot challenge to non-browser clients, so it stays off by default."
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
  # collector-go rejects values outside 100ms..4s at startup (fail closed), so no HCL check here.
  description = "collector-go SEARCH_STOREFRONT_TIMEOUT per storefront (Constitution Principle I bound: <= 4s)."
  type        = string
  default     = "4s"
}

variable "compare_rate_limit_requests" {
  description = "analytics-py COMPARE_RATE_LIMIT_REQUESTS per caller and window on /api/v1/prices/compare."
  type        = number
  default     = 10
}

variable "compare_rate_limit_window_seconds" {
  description = "analytics-py COMPARE_RATE_LIMIT_WINDOW_SECONDS."
  type        = number
  default     = 60
}

variable "neon_database_url_secret_id" {
  description = "Secret Manager ID mounted as analytics-py DATABASE_URL."
  type        = string
}

variable "operator_api_token_secret_id" {
  description = "Secret Manager ID mounted as analytics-py OPERATOR_API_TOKEN."
  type        = string
}

variable "pubsub_oidc_audience" {
  description = "analytics-py PUBSUB_OIDC_AUDIENCE; must equal the push subscription's OIDC audience."
  type        = string
}

variable "pubsub_push_sa_email" {
  description = "analytics-py PUBSUB_PUSH_SA_EMAIL (expected signer of push tokens)."
  type        = string
}
