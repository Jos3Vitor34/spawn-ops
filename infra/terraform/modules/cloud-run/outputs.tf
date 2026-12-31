output "collector_service_name" {
  description = "collector-go Cloud Run service name."
  value       = google_cloud_run_v2_service.collector.name
}

output "collector_uri" {
  description = "collector-go service URL (Cloud Scheduler target and OIDC audience)."
  value       = google_cloud_run_v2_service.collector.uri
}

output "analytics_service_name" {
  description = "analytics-py Cloud Run service name."
  value       = google_cloud_run_v2_service.analytics.name
}

output "analytics_uri" {
  description = "analytics-py service URL (public API, n8n api_base_url, push endpoint host)."
  value       = google_cloud_run_v2_service.analytics.uri
}

output "artifact_registry_repository" {
  description = "Artifact Registry repository ID."
  value       = google_artifact_registry_repository.images.repository_id
}

output "n8n_service_name" {
  description = "n8n Cloud Run service name."
  value       = google_cloud_run_v2_service.n8n.name
}

output "n8n_uri" {
  # Deliberately the deterministic URL, not google_cloud_run_v2_service.n8n.uri (which can be the
  # legacy hash URL): it is the N8N_WEBHOOK_URL base and must equal the Scheduler OIDC audience.
  description = "Deterministic n8n URL (N8N_WEBHOOK_URL base, Cloud Scheduler OIDC audience)."
  value       = var.n8n_url
}

output "n8n_request_timeout_seconds" {
  description = "n8n Cloud Run request timeout; the scheduler module checks it covers the dispatch attempt deadline."
  value       = var.n8n_request_timeout_seconds
}

output "telegram_bot_service_name" {
  description = "telegram-bot-go Cloud Run service name."
  value       = google_cloud_run_v2_service.telegram_bot.name
}

output "telegram_bot_uri" {
  description = "telegram-bot-go service URL (base of the Telegram webhook URL)."
  value       = google_cloud_run_v2_service.telegram_bot.uri
}
