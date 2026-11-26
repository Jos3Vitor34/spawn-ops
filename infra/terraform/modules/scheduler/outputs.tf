output "job_name" {
  description = "Cloud Scheduler job name."
  value       = google_cloud_scheduler_job.collect.name
}

output "attempt_deadline" {
  description = "Effective attempt deadline (COLLECTION_TIMEOUT + 30s)."
  value       = google_cloud_scheduler_job.collect.attempt_deadline
}
