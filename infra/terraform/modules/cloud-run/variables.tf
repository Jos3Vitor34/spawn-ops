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

variable "epic_rate_limit_interval" {
  description = "collector-go EPIC_RATE_LIMIT_INTERVAL (1s = 1 req/s)."
  type        = string
  default     = "1s"
}

variable "search_storefront_timeout" {
  description = "collector-go SEARCH_STOREFRONT_TIMEOUT per storefront (Constitution Principle I bound: <= 4s)."
  type        = string
  default     = "4s"

  validation {
    # Mirrors collector-go's startup bound (100ms..4s) so a bad value fails at plan, not at
    # revision start. Only whole values are accepted: 100ms..999ms, 1000ms..3999ms, 4000ms, 1s..4s.
    condition     = can(regex("^(([1-9][0-9]{2}|[1-3][0-9]{3}|4000)ms|[1-4]s)$", var.search_storefront_timeout))
    error_message = "search_storefront_timeout must be a whole number of ms or s between 100ms and 4s (e.g. \"4s\", \"2500ms\")."
  }
}

variable "compare_rate_limit_requests" {
  description = "analytics-py COMPARE_RATE_LIMIT_REQUESTS per caller and window on /api/v1/prices/compare."
  type        = number
  default     = 10

  validation {
    # Mirrors analytics-py's settings bound (R-004: 1..100) so a bad value fails at plan.
    condition     = var.compare_rate_limit_requests >= 1 && var.compare_rate_limit_requests <= 100 && floor(var.compare_rate_limit_requests) == var.compare_rate_limit_requests
    error_message = "compare_rate_limit_requests must be a whole number between 1 and 100."
  }

  validation {
    # R-004 cross-field ceiling (Terraform >= 1.9): a caller averages at most 1 req/s.
    condition     = var.compare_rate_limit_requests <= var.compare_rate_limit_window_seconds
    error_message = "compare_rate_limit_requests must not exceed compare_rate_limit_window_seconds (at most 1 request per second on average)."
  }
}

variable "compare_rate_limit_window_seconds" {
  description = "analytics-py COMPARE_RATE_LIMIT_WINDOW_SECONDS."
  type        = number
  default     = 60

  validation {
    # Mirrors analytics-py's settings bound (R-004: 10..3600) so a bad value fails at plan.
    condition     = var.compare_rate_limit_window_seconds >= 10 && var.compare_rate_limit_window_seconds <= 3600 && floor(var.compare_rate_limit_window_seconds) == var.compare_rate_limit_window_seconds
    error_message = "compare_rate_limit_window_seconds must be a whole number between 10 and 3600."
  }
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

# --- n8n (003): scale-to-zero orchestration service backed by Neon and Secret Manager ---

variable "n8n_sa_email" {
  description = "n8n runtime service account (reads only N8N_DB_PASSWORD and N8N_ENCRYPTION_KEY)."
  type        = string
}

variable "n8n_image" {
  description = "Pinned upstream n8n image (3.x or later) owned by Terraform (research.md R-006). Floating tags such as latest are rejected."
  type        = string
  default     = "docker.io/n8nio/n8n:3.4.4"
  nullable    = false

  validation {
    # A pinned MAJOR.MINOR.PATCH tag (optionally with a suffix such as -debian): untagged images,
    # latest, stable, beta and next would make revisions non-reproducible. MAJOR must be >= 3:
    # this module sets N8N_WEBHOOK_URL (1.x reads only WEBHOOK_URL) and relies on the 3.x
    # /healthz/readiness fullyReady semantics (research.md R-005, R-006).
    condition     = can(regex("^[a-z0-9][a-z0-9.-]*(/[a-z0-9._-]+)+:([3-9]|[1-9][0-9]+)[.][0-9]+[.][0-9]+(-[A-Za-z0-9.]+)?$", var.n8n_image))
    error_message = "n8n_image must be pinned to a MAJOR.MINOR.PATCH tag with MAJOR >= 3 (e.g. docker.io/n8nio/n8n:3.4.4); untagged images, floating tags such as :latest and 1.x/2.x images are rejected."
  }
}

variable "n8n_url" {
  description = "Deterministic public HTTPS URL of the n8n service (N8N_WEBHOOK_URL base, Cloud Scheduler OIDC audience)."
  type        = string

  validation {
    condition     = can(regex("^https://[a-z0-9.-]+$", var.n8n_url))
    error_message = "n8n_url must be an https:// origin without a path or trailing slash."
  }
}

variable "n8n_host" {
  description = "Host name of n8n_url (N8N_HOST)."
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9.-]*[a-z0-9]$", var.n8n_host))
    error_message = "n8n_host must be a bare host name."
  }

  validation {
    condition     = var.n8n_url == "https://${var.n8n_host}"
    error_message = "n8n_url must equal https://<n8n_host>."
  }
}

variable "n8n_db_host" {
  description = "Neon host of the dedicated n8n database (quickstart.md Scenario B)."
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9.-]*[a-z0-9]$", var.n8n_db_host))
    error_message = "n8n_db_host must be a bare host name."
  }
}

variable "n8n_db_port" {
  description = "PostgreSQL port of the n8n database."
  type        = number
  default     = 5432
  nullable    = false

  validation {
    condition     = var.n8n_db_port >= 1 && var.n8n_db_port <= 65535 && floor(var.n8n_db_port) == var.n8n_db_port
    error_message = "n8n_db_port must be a whole number between 1 and 65535."
  }
}

variable "n8n_db_name" {
  description = "Dedicated n8n database, isolated from the analytics-py Alembic-managed database."
  type        = string
  default     = "n8n"
  nullable    = false

  validation {
    condition     = can(regex("^[A-Za-z_][A-Za-z0-9_-]{0,62}$", var.n8n_db_name))
    error_message = "n8n_db_name must be a valid PostgreSQL database name."
  }
}

variable "n8n_db_user" {
  description = "Neon role that owns the n8n database (its password lives only in N8N_DB_PASSWORD)."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z_][A-Za-z0-9_-]{0,62}$", var.n8n_db_user))
    error_message = "n8n_db_user must be a valid PostgreSQL role name."
  }
}

variable "n8n_db_password_secret_id" {
  description = "Secret Manager ID mounted as n8n DB_POSTGRESDB_PASSWORD."
  type        = string
}

variable "n8n_encryption_key_secret_id" {
  description = "Secret Manager ID mounted as n8n N8N_ENCRYPTION_KEY."
  type        = string
}

variable "n8n_request_timeout_seconds" {
  description = "Cloud Run request timeout of n8n; covers the dispatcher's 300s execution timeout plus the Scheduler 330s attempt deadline (R-002, R-005)."
  type        = number
  default     = 360
  nullable    = false

  validation {
    condition     = var.n8n_request_timeout_seconds >= 60 && var.n8n_request_timeout_seconds <= 1800 && floor(var.n8n_request_timeout_seconds) == var.n8n_request_timeout_seconds
    error_message = "n8n_request_timeout_seconds must be a whole number between 60 and 1800."
  }
}

# --- telegram-bot-go (005) ---

variable "telegram_bot_sa_email" {
  description = "telegram-bot-go runtime service account (reads only its three secrets)."
  type        = string
}

variable "telegram_bot_token_secret_id" {
  description = "Secret Manager ID of TELEGRAM_BOT_TOKEN mounted in telegram-bot-go."
  type        = string
}

variable "telegram_webhook_secret_secret_id" {
  description = "Secret Manager ID of TELEGRAM_WEBHOOK_SECRET mounted in telegram-bot-go."
  type        = string
}

variable "telegram_owner_chat_id" {
  description = "Telegram chat that telegram-bot-go obeys and answers (TELEGRAM_OWNER_CHAT_ID)."
  type        = string
  nullable    = false

  validation {
    # Mirrors the startup check of telegram-bot-go, so a bad value fails at plan.
    condition     = can(regex("^-?[1-9][0-9]{0,18}$", var.telegram_owner_chat_id))
    error_message = "telegram_owner_chat_id must be the numeric ID of the owner's chat."
  }
}
