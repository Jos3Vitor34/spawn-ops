variable "project_id" {
  description = "GCP project ID."
  type        = string
}

variable "region" {
  description = "Bucket location (single region, Always Free eligible)."
  type        = string
  default     = "us-central1"
}

variable "bucket_name" {
  description = "Globally unique name of the catalog manifest bucket."
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]$", var.bucket_name))
    error_message = "bucket_name must be a valid Cloud Storage bucket name."
  }
}

variable "collector_sa_email" {
  description = "collector-go runtime service account (read access to the manifest)."
  type        = string
}

variable "analytics_sa_email" {
  description = "analytics-py runtime service account (write access to the manifest)."
  type        = string
}
