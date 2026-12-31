variable "project_id" {
  description = "GCP project ID."
  type        = string
}

variable "github_repository" {
  description = "GitHub repository (owner/name) allowed to authenticate through Workload Identity Federation."
  type        = string
  default     = "Jos3Vitor34/spawn-ops"

  validation {
    condition     = can(regex("^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$", var.github_repository))
    error_message = "github_repository must be in owner/name form."
  }
}

variable "github_ref" {
  description = "Git ref allowed to authenticate (deployments run only from main)."
  type        = string
  default     = "refs/heads/main"

  validation {
    condition     = can(regex("^refs/heads/[A-Za-z0-9._/-]+$", var.github_ref))
    error_message = "github_ref must be a branch ref such as refs/heads/main."
  }
}

variable "workload_identity_pool_id" {
  description = "Workload Identity Pool ID."
  type        = string
  default     = "github-actions"
}

variable "workload_identity_provider_id" {
  description = "Workload Identity Pool Provider ID."
  type        = string
  default     = "github"
}

variable "neon_database_url_secret_id" {
  description = "Secret Manager ID of NEON_DATABASE_URL (pooled runtime URL)."
  type        = string
}

variable "neon_direct_database_url_secret_id" {
  description = "Secret Manager ID of NEON_DIRECT_DATABASE_URL (direct URL used only by Alembic in deploy.yml)."
  type        = string
}

variable "operator_api_token_secret_id" {
  description = "Secret Manager ID of OPERATOR_API_TOKEN."
  type        = string
}

variable "n8n_db_password_secret_id" {
  description = "Secret Manager ID of N8N_DB_PASSWORD (read only by the n8n runtime identity)."
  type        = string
}

variable "n8n_encryption_key_secret_id" {
  description = "Secret Manager ID of N8N_ENCRYPTION_KEY (read only by the n8n runtime identity)."
  type        = string
}

variable "telegram_bot_token_secret_id" {
  description = "Secret Manager ID of TELEGRAM_BOT_TOKEN (read only by the telegram-bot-go runtime identity)."
  type        = string
}

variable "telegram_webhook_secret_secret_id" {
  description = "Secret Manager ID of TELEGRAM_WEBHOOK_SECRET (read only by the telegram-bot-go runtime identity)."
  type        = string
}
