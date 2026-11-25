# Remote state in a private GCS bucket. The bucket name is supplied at init time
# (`terraform init -backend-config="bucket=<state-bucket>"`) so no project-specific value is
# committed. Create the state bucket once with uniform access, public access prevention and
# versioning enabled, e.g.:
#   gcloud storage buckets create gs://<state-bucket> --location=us-central1 \
#     --uniform-bucket-level-access --public-access-prevention
#   gcloud storage buckets update gs://<state-bucket> --versioning
terraform {
  backend "gcs" {
    prefix = "spawnops/prod"
  }
}
