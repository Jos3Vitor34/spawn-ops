# Scale-to-zero Cloud Run services (Constitution Principle III) and the Artifact Registry
# repository that deploy.yml pushes to.
#
# Terraform-first bootstrap / anti-drift contract with deploy.yml (T007/T062): services start on a
# public placeholder image and Terraform ignores later image changes, so `terraform apply` never
# reverts the revisions that `gcloud run deploy` rolls out.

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
  # Cloud Run request timeout and Cloud Scheduler attempt_deadline cover the whole cycle (R-003).
  collector_request_timeout = "${var.collection_timeout_seconds + 30}s"
}

resource "google_artifact_registry_repository" "images" {
  project                = var.project_id
  location               = var.region
  repository_id          = var.artifact_repository_id
  description            = "SpawnOps service images pushed by deploy.yml."
  format                 = "DOCKER"
  cleanup_policy_dry_run = false

  # Keep the 3 most recent versions of each image and delete the rest (Free tier: 0.5 GB).
  cleanup_policies {
    id     = "keep-latest-3"
    action = "KEEP"
    most_recent_versions {
      keep_count = 3
    }
  }

  cleanup_policies {
    id     = "delete-older"
    action = "DELETE"
    condition {
      tag_state = "ANY"
    }
  }
}

resource "google_artifact_registry_repository_iam_member" "github_deploy_writer" {
  project    = var.project_id
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${var.github_deploy_sa_email}"
}

resource "google_cloud_run_v2_service" "collector" {
  project             = var.project_id
  name                = "collector-go"
  location            = var.region
  deletion_protection = var.deletion_protection
  # Phase 2 (research.md R-001): analytics-py calls GET /internal/v1/search Cloud Run to Cloud
  # Run without a VPC connector, and that traffic arrives through the public edge, which
  # INGRESS_TRAFFIC_INTERNAL_ONLY rejects. Access stays IAM-enforced at the edge: only the
  # scheduler invoker SA and the analytics-py SA hold roles/run.invoker, never allUsers (the
  # GitHub deploy SA can also invoke through roles/run.developer, which already lets it ship
  # code to this service).
  ingress = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = var.collector_sa_email
    timeout         = local.collector_request_timeout
    # On-demand searches must keep answering while a 6-hourly collection cycle runs, so an
    # instance serves several requests; collector-go's in-process single-flight lock answers 409
    # to an overlapping POST /internal/collect on the same instance.
    max_instance_request_concurrency = var.collector_max_request_concurrency

    scaling {
      min_instance_count = 0
      max_instance_count = var.collector_max_instance_count
    }

    containers {
      image = var.placeholder_image

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "256Mi"
        }
        cpu_idle = true # CPU allocated only while serving a request
      }

      env {
        name  = "GCP_PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "PUBSUB_TOPIC_ID"
        value = var.pubsub_topic_id
      }
      env {
        name  = "CATALOG_MANIFEST_BUCKET"
        value = var.catalog_bucket_name
      }
      env {
        name  = "CATALOG_MANIFEST_OBJECT"
        value = var.catalog_manifest_object
      }
      env {
        name  = "COLLECTION_TIMEOUT"
        value = "${var.collection_timeout_seconds}s"
      }
      env {
        name  = "STEAM_RATE_LIMIT_INTERVAL"
        value = var.steam_rate_limit_interval
      }
      env {
        name  = "GOG_RATE_LIMIT_INTERVAL"
        value = var.gog_rate_limit_interval
      }
      env {
        name  = "NUUVEM_ENABLED"
        value = tostring(var.nuuvem_enabled)
      }
      env {
        name  = "NUUVEM_RATE_LIMIT_INTERVAL"
        value = var.nuuvem_rate_limit_interval
      }
      env {
        name  = "EPIC_RATE_LIMIT_INTERVAL"
        value = var.epic_rate_limit_interval
      }
      env {
        name  = "SEARCH_STOREFRONT_TIMEOUT"
        value = var.search_storefront_timeout
      }
    }
  }

  lifecycle {
    # Image and gcloud client metadata are owned by deploy.yml (`gcloud run deploy`).
    ignore_changes = [
      template[0].containers[0].image,
      client,
      client_version,
    ]
  }
}

resource "google_cloud_run_v2_service" "analytics" {
  project             = var.project_id
  name                = "analytics-py"
  location            = var.region
  deletion_protection = var.deletion_protection
  # Public read API and Pub/Sub push target; writes are protected in-app (operator bearer token,
  # Google OIDC verification).
  ingress = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = var.analytics_sa_email

    scaling {
      min_instance_count = 0
      max_instance_count = 5
    }

    containers {
      image = var.placeholder_image

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
        cpu_idle = true
      }

      env {
        name = "DATABASE_URL"
        value_source {
          secret_key_ref {
            secret  = var.neon_database_url_secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "OPERATOR_API_TOKEN"
        value_source {
          secret_key_ref {
            secret  = var.operator_api_token_secret_id
            version = "latest"
          }
        }
      }
      env {
        name  = "PUBSUB_OIDC_VERIFY"
        value = "true"
      }
      env {
        name  = "PUBSUB_OIDC_AUDIENCE"
        value = var.pubsub_oidc_audience
      }
      env {
        name  = "PUBSUB_PUSH_SA_EMAIL"
        value = var.pubsub_push_sa_email
      }
      env {
        name  = "CATALOG_MANIFEST_BUCKET"
        value = var.catalog_bucket_name
      }
      env {
        name  = "CATALOG_MANIFEST_OBJECT"
        value = var.catalog_manifest_object
      }
      # Bounded read-only search path (Constitution v1.2.0 Principle I): the collector-go URL is
      # also the OIDC audience of the ID token analytics-py mints for every cache-miss search.
      env {
        name  = "COLLECTOR_SEARCH_URL"
        value = google_cloud_run_v2_service.collector.uri
      }
      env {
        name  = "COLLECTOR_OIDC_ENABLED"
        value = "true"
      }
      env {
        name  = "COMPARE_RATE_LIMIT_REQUESTS"
        value = tostring(var.compare_rate_limit_requests)
      }
      env {
        name  = "COMPARE_RATE_LIMIT_WINDOW_SECONDS"
        value = tostring(var.compare_rate_limit_window_seconds)
      }
    }
  }

  lifecycle {
    ignore_changes = [
      template[0].containers[0].image,
      client,
      client_version,
    ]
  }
}

# analytics-py is the only caller of collector-go's on-demand search (research.md R-001); the
# scheduler invoker SA's run.invoker binding lives in the scheduler module. Never allUsers.
resource "google_cloud_run_v2_service_iam_member" "collector_analytics_invoker" {
  project  = var.project_id
  location = google_cloud_run_v2_service.collector.location
  name     = google_cloud_run_v2_service.collector.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${var.analytics_sa_email}"
}

# Public read endpoints are unauthenticated by design (contracts/analytics-api.openapi.yaml).
resource "google_cloud_run_v2_service_iam_member" "analytics_public" {
  project  = var.project_id
  location = google_cloud_run_v2_service.analytics.location
  name     = google_cloud_run_v2_service.analytics.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# deploy.yml rolls out new revisions of these two services only.
resource "google_cloud_run_v2_service_iam_member" "github_deploy_developer" {
  for_each = {
    collector = google_cloud_run_v2_service.collector.name
    analytics = google_cloud_run_v2_service.analytics.name
  }

  project  = var.project_id
  location = var.region
  name     = each.value
  role     = "roles/run.developer"
  member   = "serviceAccount:${var.github_deploy_sa_email}"
}
