output "workload_identity_provider" {
  description = "GitHub repository variable GCP_WORKLOAD_IDENTITY_PROVIDER."
  value       = module.iam_wif.workload_identity_provider
}

output "github_deploy_service_account" {
  description = "GitHub repository variable GCP_DEPLOY_SERVICE_ACCOUNT."
  value       = module.iam_wif.github_deploy_sa_email
}

output "artifact_registry_repository" {
  description = "GitHub repository variable ARTIFACT_REGISTRY_REPOSITORY."
  value       = module.cloud_run.artifact_registry_repository
}

output "collector_uri" {
  description = "collector-go URL (all ingress, IAM-protected: run.invoker for the scheduler and analytics-py SAs; the deploy SA via run.developer)."
  value       = module.cloud_run.collector_uri
}

output "analytics_uri" {
  description = "analytics-py URL (n8n api_base_url)."
  value       = module.cloud_run.analytics_uri
}

output "pubsub_oidc_audience" {
  description = "OIDC audience shared by the push subscription and analytics-py."
  value       = local.analytics_oidc_audience
}

output "catalog_bucket_name" {
  description = "Catalog manifest bucket."
  value       = module.storage_secrets.bucket_name
}

output "pubsub_topic_id" {
  description = "raw-game-prices topic."
  value       = module.pubsub.topic_id
}

output "dlq_subscription" {
  description = "Pull subscription holding dead-lettered events."
  value       = module.pubsub.dlq_subscription
}

output "scheduler_attempt_deadline" {
  description = "Cloud Scheduler attempt deadline (COLLECTION_TIMEOUT + 30s)."
  value       = module.scheduler.attempt_deadline
}

output "monthly_budget_name" {
  description = "Resource name of the monthly GCP billing budget, or null when not managed."
  value       = try(google_billing_budget.monthly[0].name, null)
}

output "n8n_uri" {
  description = "Deterministic n8n URL (N8N_WEBHOOK_URL base, editor UI, Cloud Scheduler OIDC audience = workflow expected_oidc_audience)."
  value       = local.n8n_url
}

output "n8n_dispatcher_webhook_url" {
  description = "Webhook the n8n-dispatch-alerts Cloud Scheduler job calls."
  value       = "${local.n8n_url}/webhook/spawnops-dispatch-alerts"
}

output "telegram_bot_uri" {
  description = "telegram-bot-go URL; Telegram's webhook URL is this + /webhook/telegram."
  value       = module.cloud_run.telegram_bot_uri
}

output "telegram_bot_service_name" {
  description = "telegram-bot-go Cloud Run service name."
  value       = module.cloud_run.telegram_bot_service_name
}

output "monitoring_email_channel_name" {
  description = "Cloud Monitoring email channel of the operator, or null when monitoring_alert_email is not set."
  value       = module.monitoring.email_notification_channel_name
}

output "monitoring_alert_policy_names" {
  description = "Cloud Monitoring alert policies, by policy key."
  value       = module.monitoring.alert_policy_names
}

output "monitoring_dashboard_url" {
  description = "Console URL of the operations dashboard."
  value       = module.monitoring.dashboard_url
}
