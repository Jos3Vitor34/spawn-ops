# Inputs of the monitoring module (specs/004-monitoring-as-code/data-model.md §1).

# --- Monitored targets, always wired from the other modules' outputs (FR-010) ---

variable "project_id" {
  description = "GCP project ID that owns the alert policies, the notification channel and the dashboard."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{4,28}[a-z0-9]$", var.project_id))
    error_message = "project_id must be a valid GCP project ID."
  }
}

variable "dlq_subscription_id" {
  description = "Dead-letter pull subscription (raw-game-prices-dlq-pull)."
  type        = string

  validation {
    condition     = length(var.dlq_subscription_id) > 0
    error_message = "dlq_subscription_id must not be empty."
  }
}

variable "pubsub_topic_id" {
  description = "Price event topic (raw-game-prices)."
  type        = string

  validation {
    condition     = length(var.pubsub_topic_id) > 0
    error_message = "pubsub_topic_id must not be empty."
  }
}

variable "push_subscription_id" {
  description = "Push subscription delivering price events to analytics-py (raw-game-prices-analytics-push)."
  type        = string

  validation {
    condition     = length(var.push_subscription_id) > 0
    error_message = "push_subscription_id must not be empty."
  }
}

variable "cloud_run_service_names" {
  description = "Production Cloud Run services covered by the 5xx alert and the dashboard."
  type        = list(string)

  validation {
    condition     = length(var.cloud_run_service_names) >= 1 && alltrue([for name in var.cloud_run_service_names : can(regex("^[a-z0-9-]+$", name))])
    error_message = "cloud_run_service_names needs at least one name made of lowercase letters, digits and hyphens."
  }
}

variable "scheduler_job_names" {
  description = "Production Cloud Scheduler jobs covered by the failure alert and the dashboard."
  type        = list(string)

  validation {
    condition     = length(var.scheduler_job_names) >= 1 && alltrue([for name in var.scheduler_job_names : can(regex("^[a-zA-Z0-9_-]+$", name))])
    error_message = "scheduler_job_names needs at least one name made of letters, digits, hyphens and underscores."
  }
}

# --- Notification channels ---

variable "alert_email" {
  description = "Operator email that receives the alerts; null creates no email channel. Set it only in a gitignored *.auto.tfvars file."
  type        = string
  default     = null

  validation {
    condition     = var.alert_email == null || can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.alert_email))
    error_message = "alert_email must be null or a valid email address."
  }
}

variable "additional_notification_channels" {
  description = "Existing notification channels to attach too, as projects/<project>/notificationChannels/<id>."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for name in var.additional_notification_channels : can(regex("^projects/[^/]+/notificationChannels/[0-9]+$", name))])
    error_message = "additional_notification_channels entries must look like projects/<project>/notificationChannels/<id>."
  }
}

# --- Tuning ---

variable "cloud_run_5xx_threshold" {
  description = "Number of 5xx responses of one service within the alignment window that opens an incident."
  type        = number
  default     = 1

  validation {
    condition     = var.cloud_run_5xx_threshold >= 1 && var.cloud_run_5xx_threshold <= 1000 && floor(var.cloud_run_5xx_threshold) == var.cloud_run_5xx_threshold
    error_message = "cloud_run_5xx_threshold must be a whole number between 1 and 1000."
  }
}

variable "cloud_run_5xx_alignment_period_seconds" {
  description = "Window in seconds over which 5xx responses are counted."
  type        = number
  default     = 300

  validation {
    condition     = var.cloud_run_5xx_alignment_period_seconds >= 60 && var.cloud_run_5xx_alignment_period_seconds <= 3600 && var.cloud_run_5xx_alignment_period_seconds % 60 == 0
    error_message = "cloud_run_5xx_alignment_period_seconds must be a multiple of 60 between 60 and 3600."
  }
}

variable "publish_absence_duration_seconds" {
  description = "Seconds without a successful publish to the price event topic that open an incident."
  type        = number
  default     = 25200

  validation {
    # Collections run every 6 h (longest normal gap: 5.98 h), so a shorter window would raise false
    # alarms. Cloud Monitoring documents 23.5 h as the longest absence window.
    condition     = var.publish_absence_duration_seconds >= 23400 && var.publish_absence_duration_seconds <= 84600 && var.publish_absence_duration_seconds % 60 == 0
    error_message = "publish_absence_duration_seconds must be a multiple of 60 between 23400 (6.5 h) and 84600 (23.5 h)."
  }
}

variable "dashboard_display_name" {
  description = "Display name of the operations dashboard."
  type        = string
  default     = "SpawnOps Production Operations"

  validation {
    condition     = length(var.dashboard_display_name) > 0
    error_message = "dashboard_display_name must not be empty."
  }
}
