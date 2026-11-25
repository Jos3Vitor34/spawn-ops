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
