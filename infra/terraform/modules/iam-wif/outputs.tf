output "collector_sa_email" {
  description = "collector-go runtime service account."
  value       = google_service_account.this["collector"].email
}

output "analytics_sa_email" {
  description = "analytics-py runtime service account."
  value       = google_service_account.this["analytics"].email
}

output "pubsub_push_sa_email" {
  description = "Service account that signs Pub/Sub push OIDC tokens."
  value       = google_service_account.this["pubsub_push"].email
}

output "pubsub_push_sa_name" {
  description = "Fully-qualified resource name of the Pub/Sub push service account (IAM bindings on it)."
  value       = google_service_account.this["pubsub_push"].name
}

output "scheduler_sa_email" {
  description = "Cloud Scheduler invoker service account."
  value       = google_service_account.this["scheduler"].email
}

output "github_deploy_sa_email" {
  description = "Deployer service account (GitHub variable GCP_DEPLOY_SERVICE_ACCOUNT)."
  value       = google_service_account.this["github_deploy"].email
}

output "workload_identity_provider" {
  description = "Full provider resource name (GitHub variable GCP_WORKLOAD_IDENTITY_PROVIDER)."
  value       = google_iam_workload_identity_pool_provider.github.name
}

output "n8n_sa_email" {
  description = "n8n runtime service account."
  value       = google_service_account.this["n8n"].email
}

output "telegram_bot_sa_email" {
  description = "telegram-bot-go runtime service account."
  value       = google_service_account.this["telegram_bot"].email
}
