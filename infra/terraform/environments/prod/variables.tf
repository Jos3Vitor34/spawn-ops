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

variable "billing_account_id" {
  description = "GCP Billing Account ID (XXXXXX-XXXXXX-XXXXXX) that owns the monthly FinOps budget. Null skips budget provisioning."
  type        = string
  default     = null

  validation {
    condition     = var.billing_account_id == null || can(regex("^[A-F0-9]{6}-[A-F0-9]{6}-[A-F0-9]{6}$", var.billing_account_id))
    error_message = "billing_account_id must match XXXXXX-XXXXXX-XXXXXX or be null."
  }
}

variable "budget_display_name" {
  description = "Display name of the monthly GCP billing budget."
  type        = string
  default     = "spawn-ops-limite-mensal"
}

variable "budget_currency_code" {
  description = "ISO 4217 currency code of the billing account budget."
  type        = string
  default     = "BRL"

  validation {
    condition     = can(regex("^[A-Z]{3}$", var.budget_currency_code))
    error_message = "budget_currency_code must be a 3-letter ISO 4217 code."
  }
}

variable "budget_monthly_units" {
  description = "Whole-unit monthly budget cap in budget_currency_code (Constitution Principle III)."
  type        = number
  default     = 60

  validation {
    condition     = var.budget_monthly_units > 0 && floor(var.budget_monthly_units) == var.budget_monthly_units
    error_message = "budget_monthly_units must be a positive integer."
  }
}

variable "budget_credit_types_treatment" {
  description = "How GCP credits are treated in the budget filter (INCLUDE_ALL_CREDITS or EXCLUDE_ALL_CREDITS). EXCLUDE_ALL_CREDITS alerts on gross spend, so free-trial or promotional credits cannot hide it."
  type        = string
  default     = "EXCLUDE_ALL_CREDITS"

  validation {
    condition     = contains(["INCLUDE_ALL_CREDITS", "EXCLUDE_ALL_CREDITS"], var.budget_credit_types_treatment)
    error_message = "budget_credit_types_treatment must be INCLUDE_ALL_CREDITS or EXCLUDE_ALL_CREDITS."
  }
}

# --- n8n (003) ---

variable "n8n_image" {
  description = "Pinned upstream n8n image; null keeps the cloud-run module default (validated there)."
  type        = string
  default     = null
}

variable "n8n_db_host" {
  description = "Neon host of the dedicated n8n database. Set it in a gitignored *.auto.tfvars file."
  type        = string
}

variable "n8n_db_user" {
  description = "Neon role that owns the n8n database. Set it in a gitignored *.auto.tfvars file."
  type        = string
}

variable "n8n_db_name" {
  description = "Dedicated n8n database name; null keeps the module default (n8n)."
  type        = string
  default     = null
}

variable "n8n_request_timeout_seconds" {
  description = "n8n Cloud Run request timeout in seconds; null keeps the module default (360)."
  type        = number
  default     = null
}

variable "n8n_dispatch_schedule" {
  description = "Cron schedule of the n8n alert dispatch job; null keeps the scheduler module default (15 */6 * * *, 15 minutes after each collection)."
  type        = string
  default     = null
}

variable "n8n_dispatch_paused" {
  description = "Pauses the n8n alert dispatch job; null keeps the scheduler module default (false, enabled)."
  type        = bool
  default     = null
}

variable "telegram_owner_chat_id" {
  description = "Telegram chat that telegram-bot-go obeys and answers. Set it only in a gitignored *.auto.tfvars file."
  type        = string
  nullable    = false

  validation {
    # Mirrors the startup check of telegram-bot-go, so a bad value fails at plan.
    condition     = can(regex("^-?[1-9][0-9]{0,18}$", var.telegram_owner_chat_id))
    error_message = "telegram_owner_chat_id must be the numeric ID of the owner's chat."
  }
}

variable "monitoring_alert_email" {
  description = "Operator email that receives the Cloud Monitoring alerts; null creates no email channel. Set it only in the gitignored monitoring.auto.tfvars file."
  type        = string
  default     = null
}

variable "monitoring_additional_notification_channels" {
  description = "Existing Cloud Monitoring channels to notify too, as projects/<project>/notificationChannels/<id>."
  type        = list(string)
  default     = []
}

variable "monitoring_cloud_run_5xx_threshold" {
  description = "Number of 5xx responses of one service within the window that opens an incident."
  type        = number
  default     = 1
}

variable "monitoring_cloud_run_5xx_alignment_period_seconds" {
  description = "Window in seconds over which 5xx responses are counted."
  type        = number
  default     = 300
}

variable "monitoring_publish_absence_duration_seconds" {
  description = "Seconds without a published price event that open an incident (23400 to 84600)."
  type        = number
  default     = 25200
}
