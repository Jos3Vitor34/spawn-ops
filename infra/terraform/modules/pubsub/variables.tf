variable "project_id" {
  description = "GCP project ID."
  type        = string
}

variable "project_number" {
  description = "GCP project number (identifies the Pub/Sub service agent)."
  type        = string
}

variable "collector_sa_email" {
  description = "collector-go runtime service account (publisher on raw-game-prices)."
  type        = string
}

variable "push_sa_email" {
  description = "Service account whose OIDC token signs each push delivery."
  type        = string
}

variable "push_sa_name" {
  description = "Fully-qualified resource name (projects/{project}/serviceAccounts/{email}) of the push service account."
  type        = string

  validation {
    condition     = can(regex("^projects/[^/]+/serviceAccounts/[^/]+@[^/]+$", var.push_sa_name))
    error_message = "push_sa_name must be projects/{project}/serviceAccounts/{email}."
  }
}

variable "push_endpoint" {
  description = "analytics-py push endpoint (https://.../internal/pubsub/price-collected)."
  type        = string

  validation {
    condition     = startswith(var.push_endpoint, "https://") && endswith(var.push_endpoint, "/internal/pubsub/price-collected")
    error_message = "push_endpoint must be the https analytics-py /internal/pubsub/price-collected URL."
  }
}

variable "push_audience" {
  description = "OIDC audience of push tokens; must equal analytics-py PUBSUB_OIDC_AUDIENCE."
  type        = string
}
