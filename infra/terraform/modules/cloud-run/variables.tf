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
