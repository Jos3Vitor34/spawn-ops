output "bucket_name" {
  description = "Catalog manifest bucket (CATALOG_MANIFEST_BUCKET)."
  value       = google_storage_bucket.catalog_manifest.name
}

output "neon_database_url_secret_id" {
  description = "Secret ID of NEON_DATABASE_URL."
  value       = google_secret_manager_secret.this["NEON_DATABASE_URL"].secret_id
}

output "neon_direct_database_url_secret_id" {
  description = "Secret ID of NEON_DIRECT_DATABASE_URL."
  value       = google_secret_manager_secret.this["NEON_DIRECT_DATABASE_URL"].secret_id
}

output "operator_api_token_secret_id" {
  description = "Secret ID of OPERATOR_API_TOKEN."
  value       = google_secret_manager_secret.this["OPERATOR_API_TOKEN"].secret_id
}
