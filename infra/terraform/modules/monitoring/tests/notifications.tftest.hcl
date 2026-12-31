# Offline checks of the notification channels and of the input validations.
# Uses mock_provider, so `terraform test` needs no GCP credentials and makes no API call. A channel
# name only exists after an apply: the runs that create one use a mocked `command = apply`.

mock_provider "google" {}

variables {
  project_id              = "spawnops-test"
  dlq_subscription_id     = "raw-game-prices-dlq-pull"
  pubsub_topic_id         = "raw-game-prices"
  push_subscription_id    = "raw-game-prices-analytics-push"
  cloud_run_service_names = ["collector-go", "analytics-py", "n8n", "telegram-bot-go"]
  scheduler_job_names     = ["collector-go-collect", "n8n-dispatch-alerts"]
}

# CI and any plan without the gitignored tfvars file must work without an operator email.
run "no_email_creates_no_channel" {
  command = plan

  assert {
    condition     = length(google_monitoring_notification_channel.email) == 0
    error_message = "alert_email = null must not create an email channel."
  }

  assert {
    condition     = output.email_notification_channel_name == null && length(output.notification_channels) == 0
    error_message = "Without an email or extra channels, the channel outputs must be empty."
  }
}

run "email_creates_one_protected_channel" {
  command = apply

  variables {
    alert_email = "alerts@example.com"
  }

  assert {
    condition     = length(google_monitoring_notification_channel.email) == 1
    error_message = "alert_email must create exactly one channel."
  }

  assert {
    condition = (
      google_monitoring_notification_channel.email[0].project == "spawnops-test" &&
      google_monitoring_notification_channel.email[0].type == "email" &&
      google_monitoring_notification_channel.email[0].display_name == "SpawnOps Operator Email" &&
      google_monitoring_notification_channel.email[0].labels["email_address"] == "alerts@example.com"
    )
    error_message = "The channel must be an email channel for alert_email."
  }

  assert {
    condition     = google_monitoring_notification_channel.email[0].force_delete == false
    error_message = "force_delete must stay false: a channel still used by a policy must not be deleted."
  }

  assert {
    condition = google_monitoring_notification_channel.email[0].user_labels == tomap({
      app        = "spawnops"
      component  = "monitoring"
      managed-by = "terraform"
    })
    error_message = "The channel must carry the common user labels."
  }

  assert {
    condition     = output.email_notification_channel_name == google_monitoring_notification_channel.email[0].name
    error_message = "The email channel name must be exported."
  }
}

run "extra_channels_work_without_an_email" {
  command = plan

  variables {
    additional_notification_channels = ["projects/spawnops-test/notificationChannels/123"]
  }

  assert {
    condition     = tolist(output.notification_channels) == tolist(["projects/spawnops-test/notificationChannels/123"])
    error_message = "Extra channels must be attached even without an operator email."
  }
}

run "extra_channels_are_added_to_the_email_channel" {
  command = apply

  variables {
    alert_email                      = "alerts@example.com"
    additional_notification_channels = ["projects/spawnops-test/notificationChannels/123"]
  }

  assert {
    condition = tolist(output.notification_channels) == tolist([
      google_monitoring_notification_channel.email[0].name,
      "projects/spawnops-test/notificationChannels/123",
    ])
    error_message = "The effective list must hold the email channel followed by the extra channels."
  }
}

# --- Input validations ---

run "accepts_the_lower_bounds" {
  command = plan

  variables {
    cloud_run_5xx_threshold                = 1
    cloud_run_5xx_alignment_period_seconds = 60
    publish_absence_duration_seconds       = 23400
  }
}

run "accepts_the_upper_bounds" {
  command = plan

  variables {
    cloud_run_5xx_threshold                = 1000
    cloud_run_5xx_alignment_period_seconds = 3600
    publish_absence_duration_seconds       = 84600
  }
}

run "rejects_an_invalid_email_and_channel_name" {
  command = plan

  variables {
    alert_email                      = "not-an-email"
    additional_notification_channels = ["https://discord.com/api/webhooks/1"]
  }

  expect_failures = [
    var.alert_email,
    var.additional_notification_channels,
  ]
}

run "rejects_an_empty_email" {
  command = plan

  variables {
    alert_email = ""
  }

  expect_failures = [
    var.alert_email,
  ]
}

run "rejects_values_below_the_lower_bounds" {
  command = plan

  variables {
    cloud_run_5xx_threshold                = 0
    cloud_run_5xx_alignment_period_seconds = 0
    publish_absence_duration_seconds       = 23340
  }

  expect_failures = [
    var.cloud_run_5xx_threshold,
    var.cloud_run_5xx_alignment_period_seconds,
    var.publish_absence_duration_seconds,
  ]
}

run "rejects_values_above_the_upper_bounds" {
  command = plan

  variables {
    cloud_run_5xx_threshold                = 1001
    cloud_run_5xx_alignment_period_seconds = 3660
    publish_absence_duration_seconds       = 84660
  }

  expect_failures = [
    var.cloud_run_5xx_threshold,
    var.cloud_run_5xx_alignment_period_seconds,
    var.publish_absence_duration_seconds,
  ]
}

run "rejects_fractions_and_partial_minutes" {
  command = plan

  variables {
    cloud_run_5xx_threshold                = 1.5
    cloud_run_5xx_alignment_period_seconds = 90
    publish_absence_duration_seconds       = 25230
  }

  expect_failures = [
    var.cloud_run_5xx_threshold,
    var.cloud_run_5xx_alignment_period_seconds,
    var.publish_absence_duration_seconds,
  ]
}

run "rejects_empty_targets" {
  command = plan

  variables {
    project_id              = ""
    dlq_subscription_id     = ""
    pubsub_topic_id         = ""
    push_subscription_id    = ""
    cloud_run_service_names = []
    scheduler_job_names     = []
    dashboard_display_name  = ""
  }

  expect_failures = [
    var.project_id,
    var.dlq_subscription_id,
    var.pubsub_topic_id,
    var.push_subscription_id,
    var.cloud_run_service_names,
    var.scheduler_job_names,
    var.dashboard_display_name,
  ]
}

# A quote in a name would change the meaning of the metric filters.
run "rejects_names_that_break_the_filters" {
  command = plan

  variables {
    cloud_run_service_names = ["n8n\" OR \"x"]
    scheduler_job_names     = ["job name"]
  }

  expect_failures = [
    var.cloud_run_service_names,
    var.scheduler_job_names,
  ]
}
