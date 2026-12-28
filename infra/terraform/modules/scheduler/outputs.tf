output "job_name" {
  description = "Cloud Scheduler job name."
  value       = google_cloud_scheduler_job.collect.name
}

output "attempt_deadline" {
  description = "Effective attempt deadline (COLLECTION_TIMEOUT + 30s)."
  value       = google_cloud_scheduler_job.collect.attempt_deadline
}

output "n8n_dispatch_attempt_deadline" {
  description = "Effective attempt deadline of the n8n dispatch job (dispatch timeout + 30s)."
  value       = google_cloud_scheduler_job.n8n_dispatch_alerts.attempt_deadline
}

output "n8n_dispatch_job_name" {
  description = "n8n alert dispatch Cloud Scheduler job name."
  value       = google_cloud_scheduler_job.n8n_dispatch_alerts.name
}
