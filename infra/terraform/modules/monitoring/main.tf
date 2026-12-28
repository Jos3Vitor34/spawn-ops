# Cloud Monitoring as code (004): one optional email channel, four alert policies and one operations
# dashboard. Only free GCP system metrics are used: no custom metrics, no user-defined log-based
# metrics (Constitution Principle III, research.md R-006). Applied with the operator's own
# credentials; no service account gets a monitoring role (R-004).

terraform {
  required_version = ">= 1.9"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
  }
}

locals {
  # Alert policies and channels take user_labels, not the provider's default_labels.
  common_user_labels = {
    app        = "spawnops"
    component  = "monitoring"
    managed-by = "terraform"
  }

  notification_channels = concat(
    google_monitoring_notification_channel.email[*].name,
    var.additional_notification_channels,
  )
}

# Email works even when n8n, Discord or Telegram is the failing part. The address is personal data:
# it comes from a gitignored *.auto.tfvars file and is stored only in the private state bucket.
resource "google_monitoring_notification_channel" "email" {
  count = var.alert_email != null ? 1 : 0

  project      = var.project_id
  display_name = "SpawnOps Operator Email"
  type         = "email"
  labels       = { email_address = var.alert_email }
  user_labels  = local.common_user_labels
  force_delete = false
}
