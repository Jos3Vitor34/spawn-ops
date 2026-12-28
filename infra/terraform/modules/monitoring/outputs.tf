# Outputs of the monitoring module (specs/004-monitoring-as-code/data-model.md §4).

output "email_notification_channel_name" {
  description = "Resource name of the operator email channel, or null when alert_email is not set."
  value       = try(google_monitoring_notification_channel.email[0].name, null)
}

output "notification_channels" {
  description = "Resource names of every channel attached to the alert policies."
  value       = local.notification_channels
}

output "alert_policy_names" {
  description = "Resource names of the alert policies, by policy key."
  value = {
    dlq_messages               = google_monitoring_alert_policy.dlq_messages.name
    cloud_run_5xx              = google_monitoring_alert_policy.cloud_run_5xx.name
    scheduler_failures         = google_monitoring_alert_policy.scheduler_failures.name
    collection_publish_absence = google_monitoring_alert_policy.collection_publish_absence.name
  }
}

output "dashboard_id" {
  description = "Resource ID of the operations dashboard."
  value       = google_monitoring_dashboard.operations.id
}

output "dashboard_url" {
  description = "Console URL of the operations dashboard."
  value       = "https://console.cloud.google.com/monitoring/dashboards/builder/${basename(google_monitoring_dashboard.operations.id)}?project=${var.project_id}"
}
