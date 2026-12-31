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

output "n8n_db_password_secret_id" {
  description = "Secret ID of N8N_DB_PASSWORD (password of the dedicated n8n Neon database)."
  value       = google_secret_manager_secret.this["N8N_DB_PASSWORD"].secret_id
}

output "n8n_encryption_key_secret_id" {
  description = "Secret ID of N8N_ENCRYPTION_KEY (encrypts the credentials n8n stores in Neon)."
  value       = google_secret_manager_secret.this["N8N_ENCRYPTION_KEY"].secret_id
}

output "telegram_bot_token_secret_id" {
  description = "Secret ID of TELEGRAM_BOT_TOKEN."
  value       = google_secret_manager_secret.this["TELEGRAM_BOT_TOKEN"].secret_id
}

output "telegram_webhook_secret_secret_id" {
  description = "Secret ID of TELEGRAM_WEBHOOK_SECRET (sent by Telegram in X-Telegram-Bot-Api-Secret-Token)."
  value       = google_secret_manager_secret.this["TELEGRAM_WEBHOOK_SECRET"].secret_id
}
