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
