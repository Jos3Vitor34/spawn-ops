output "topic_id" {
  description = "Short ID of the raw-game-prices topic (PUBSUB_TOPIC_ID)."
  value       = google_pubsub_topic.raw_game_prices.name
}

output "dlq_topic_id" {
  description = "Short ID of the raw-game-prices-dlq topic."
  value       = google_pubsub_topic.raw_game_prices_dlq.name
}

output "push_subscription" {
  description = "OIDC push subscription delivering to analytics-py."
  value       = google_pubsub_subscription.analytics_push.name
}

output "dlq_subscription" {
  description = "Pull subscription retaining dead-lettered messages for inspection."
  value       = google_pubsub_subscription.dlq_pull.name
}
