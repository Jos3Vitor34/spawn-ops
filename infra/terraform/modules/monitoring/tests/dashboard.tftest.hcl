# Offline checks of the operations dashboard
# (specs/004-monitoring-as-code/contracts/monitoring-policies-and-dashboard.md §3).
# Uses mock_provider, so `terraform test` needs no GCP credentials and makes no API call.

mock_provider "google" {}

variables {
  project_id              = "spawnops-test"
  dlq_subscription_id     = "test-dlq-pull"
  pubsub_topic_id         = "test-prices"
  push_subscription_id    = "test-prices-push"
  cloud_run_service_names = ["test-collector", "test-analytics", "test-n8n"]
  scheduler_job_names     = ["test-collect", "test-dispatch"]
}

run "dashboard_is_one_page_of_twelve_columns" {
  command = plan

  assert {
    condition = (
      google_monitoring_dashboard.operations.project == "spawnops-test" &&
      jsondecode(google_monitoring_dashboard.operations.dashboard_json).displayName == "SpawnOps Production Operations" &&
      jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.columns == 12
    )
    error_message = "The dashboard must be a 12-column mosaic with the contract name."
  }

  # An omitted coordinate means 0.
  assert {
    condition = [
      for tile in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles :
      "${try(tile.yPos, 0)},${try(tile.xPos, 0)},${tile.width},${tile.height},${tile.widget.title}"
      ] == [
      "0,0,12,2,Section 1 — Pub/Sub Ingestion & DLQ",
      "2,0,6,4,DLQ Unacknowledged Messages (test-dlq-pull)",
      "2,6,6,4,Successful Price Publishes (test-prices)",
      "6,0,6,4,Push Delivery Attempts by Response (test-prices-push)",
      "6,6,6,4,Push Subscription Unacked Backlog",
      "10,0,12,2,Section 2 — Cloud Run Requests & 5xx Server Errors",
      "12,0,6,4,Cloud Run Requests by Service & Response Class",
      "12,6,6,4,Cloud Run 5xx Server Errors by Service",
      "16,0,12,2,Section 3 — Cloud Run Latency, Scale-to-Zero & Resource Utilization",
      "18,0,6,4,Cloud Run Request Latency (p50 & p95)",
      "18,6,6,4,Cloud Run Container Instances (Scale-to-Zero)",
      "22,0,6,4,Cloud Run CPU Utilization (p95)",
      "22,6,6,4,Cloud Run Memory Utilization (p95)",
      "26,0,12,2,Section 4 — Cloud Scheduler Execution Log Entries",
      "28,0,12,4,Cloud Scheduler Log Entries by Job & Severity",
    ]
    error_message = "The tiles (y, x, width, height, title) must follow the contract layout."
  }

  assert {
    condition = alltrue([
      for tile in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles :
      try(tile.xPos, 0) >= 0 && try(tile.xPos, 0) + tile.width <= 12
    ])
    error_message = "Every tile must fit in the 12 columns."
  }

  assert {
    condition = alltrue(flatten([
      for i, a in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles : [
        for j, b in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles :
        i >= j ||
        try(a.xPos, 0) + a.width <= try(b.xPos, 0) || try(b.xPos, 0) + b.width <= try(a.xPos, 0) ||
        try(a.yPos, 0) + a.height <= try(b.yPos, 0) || try(b.yPos, 0) + b.height <= try(a.yPos, 0)
      ]
    ]))
    error_message = "Tiles must not overlap."
  }
}

# The API drops zero-valued fields, and the provider reports a key that exists only in the
# configuration as a change: an explicit 0 would show a false diff on every plan.
run "dashboard_omits_zero_coordinates" {
  command = plan

  assert {
    condition = alltrue([
      for tile in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles :
      try(tile.xPos, 1) != 0 && try(tile.yPos, 1) != 0
    ])
    error_message = "xPos and yPos must be omitted when they are 0."
  }

  assert {
    condition     = !can(regex("\\[\\]|\\{\\}|:\"\"|:null", google_monitoring_dashboard.operations.dashboard_json))
    error_message = "Empty or null values must be omitted for the same reason."
  }
}

run "pubsub_charts_follow_the_contract" {
  command = plan

  assert {
    condition = [
      for data_set in one([for tile in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles : tile if tile.widget.title == "DLQ Unacknowledged Messages (test-dlq-pull)"]).widget.xyChart.dataSets : [
        data_set.plotType,
        data_set.timeSeriesQuery.timeSeriesFilter.filter,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.alignmentPeriod,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.perSeriesAligner,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.crossSeriesReducer,
        join(",", try(data_set.timeSeriesQuery.timeSeriesFilter.aggregation.groupByFields, [])),
      ]
      ] == [
      [
        "LINE",
        join(" AND ", [
          "metric.type = \"pubsub.googleapis.com/subscription/num_undelivered_messages\"",
          "resource.type = \"pubsub_subscription\"",
          "resource.labels.subscription_id = \"test-dlq-pull\"",
        ]),
        "60s",
        "ALIGN_MAX",
        "REDUCE_MAX",
        "",
      ],
    ]
    error_message = "Wrong query in: DLQ Unacknowledged Messages (test-dlq-pull)"
  }

  assert {
    condition = [
      for data_set in one([for tile in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles : tile if tile.widget.title == "Successful Price Publishes (test-prices)"]).widget.xyChart.dataSets : [
        data_set.plotType,
        data_set.timeSeriesQuery.timeSeriesFilter.filter,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.alignmentPeriod,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.perSeriesAligner,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.crossSeriesReducer,
        join(",", try(data_set.timeSeriesQuery.timeSeriesFilter.aggregation.groupByFields, [])),
      ]
      ] == [
      [
        "STACKED_BAR",
        join(" AND ", [
          "metric.type = \"pubsub.googleapis.com/topic/send_request_count\"",
          "resource.type = \"pubsub_topic\"",
          "resource.labels.topic_id = \"test-prices\"",
          "metric.labels.response_class = \"success\"",
        ]),
        "300s",
        "ALIGN_SUM",
        "REDUCE_SUM",
        "",
      ],
    ]
    error_message = "Wrong query in: Successful Price Publishes (test-prices)"
  }

  assert {
    condition = [
      for data_set in one([for tile in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles : tile if tile.widget.title == "Push Delivery Attempts by Response (test-prices-push)"]).widget.xyChart.dataSets : [
        data_set.plotType,
        data_set.timeSeriesQuery.timeSeriesFilter.filter,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.alignmentPeriod,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.perSeriesAligner,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.crossSeriesReducer,
        join(",", try(data_set.timeSeriesQuery.timeSeriesFilter.aggregation.groupByFields, [])),
      ]
      ] == [
      [
        "STACKED_BAR",
        join(" AND ", [
          "metric.type = \"pubsub.googleapis.com/subscription/push_request_count\"",
          "resource.type = \"pubsub_subscription\"",
          "resource.labels.subscription_id = \"test-prices-push\"",
        ]),
        "300s",
        "ALIGN_SUM",
        "REDUCE_SUM",
        "metric.label.response_class",
      ],
    ]
    error_message = "Wrong query in: Push Delivery Attempts by Response (test-prices-push)"
  }

  assert {
    condition = [
      for data_set in one([for tile in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles : tile if tile.widget.title == "Push Subscription Unacked Backlog"]).widget.xyChart.dataSets : [
        data_set.plotType,
        data_set.timeSeriesQuery.timeSeriesFilter.filter,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.alignmentPeriod,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.perSeriesAligner,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.crossSeriesReducer,
        join(",", try(data_set.timeSeriesQuery.timeSeriesFilter.aggregation.groupByFields, [])),
      ]
      ] == [
      [
        "LINE",
        join(" AND ", [
          "metric.type = \"pubsub.googleapis.com/subscription/num_undelivered_messages\"",
          "resource.type = \"pubsub_subscription\"",
          "resource.labels.subscription_id = \"test-prices-push\"",
        ]),
        "60s",
        "ALIGN_MAX",
        "REDUCE_MAX",
        "",
      ],
    ]
    error_message = "Wrong query in: Push Subscription Unacked Backlog"
  }
}

run "cloud_run_traffic_charts_follow_the_contract" {
  command = plan

  assert {
    condition = [
      for data_set in one([for tile in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles : tile if tile.widget.title == "Cloud Run Requests by Service & Response Class"]).widget.xyChart.dataSets : [
        data_set.plotType,
        data_set.timeSeriesQuery.timeSeriesFilter.filter,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.alignmentPeriod,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.perSeriesAligner,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.crossSeriesReducer,
        join(",", try(data_set.timeSeriesQuery.timeSeriesFilter.aggregation.groupByFields, [])),
      ]
      ] == [
      [
        "STACKED_BAR",
        join(" AND ", [
          "metric.type = \"run.googleapis.com/request_count\"",
          "resource.type = \"cloud_run_revision\"",
          "(resource.labels.service_name = \"test-collector\" OR resource.labels.service_name = \"test-analytics\" OR resource.labels.service_name = \"test-n8n\")",
        ]),
        "300s",
        "ALIGN_SUM",
        "REDUCE_SUM",
        "resource.label.service_name,metric.label.response_code_class",
      ],
    ]
    error_message = "Wrong query in: Cloud Run Requests by Service & Response Class"
  }

  assert {
    condition = [
      for data_set in one([for tile in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles : tile if tile.widget.title == "Cloud Run 5xx Server Errors by Service"]).widget.xyChart.dataSets : [
        data_set.plotType,
        data_set.timeSeriesQuery.timeSeriesFilter.filter,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.alignmentPeriod,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.perSeriesAligner,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.crossSeriesReducer,
        join(",", try(data_set.timeSeriesQuery.timeSeriesFilter.aggregation.groupByFields, [])),
      ]
      ] == [
      [
        "STACKED_BAR",
        join(" AND ", [
          "metric.type = \"run.googleapis.com/request_count\"",
          "resource.type = \"cloud_run_revision\"",
          "(resource.labels.service_name = \"test-collector\" OR resource.labels.service_name = \"test-analytics\" OR resource.labels.service_name = \"test-n8n\")",
          "metric.labels.response_code_class = \"5xx\"",
        ]),
        "300s",
        "ALIGN_SUM",
        "REDUCE_SUM",
        "resource.label.service_name",
      ],
    ]
    error_message = "Wrong query in: Cloud Run 5xx Server Errors by Service"
  }
}

run "cloud_run_resource_charts_follow_the_contract" {
  command = plan

  assert {
    condition = [
      for data_set in one([for tile in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles : tile if tile.widget.title == "Cloud Run Request Latency (p50 & p95)"]).widget.xyChart.dataSets : [
        data_set.plotType,
        data_set.timeSeriesQuery.timeSeriesFilter.filter,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.alignmentPeriod,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.perSeriesAligner,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.crossSeriesReducer,
        join(",", try(data_set.timeSeriesQuery.timeSeriesFilter.aggregation.groupByFields, [])),
      ]
      ] == [
      [
        "LINE",
        join(" AND ", [
          "metric.type = \"run.googleapis.com/request_latencies\"",
          "resource.type = \"cloud_run_revision\"",
          "(resource.labels.service_name = \"test-collector\" OR resource.labels.service_name = \"test-analytics\" OR resource.labels.service_name = \"test-n8n\")",
        ]),
        "300s",
        "ALIGN_DELTA",
        "REDUCE_PERCENTILE_95",
        "resource.label.service_name",
      ],
      [
        "LINE",
        join(" AND ", [
          "metric.type = \"run.googleapis.com/request_latencies\"",
          "resource.type = \"cloud_run_revision\"",
          "(resource.labels.service_name = \"test-collector\" OR resource.labels.service_name = \"test-analytics\" OR resource.labels.service_name = \"test-n8n\")",
        ]),
        "300s",
        "ALIGN_DELTA",
        "REDUCE_PERCENTILE_50",
        "resource.label.service_name",
      ],
    ]
    error_message = "Wrong query in: Cloud Run Request Latency (p50 & p95)"
  }

  assert {
    condition = [
      for data_set in one([for tile in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles : tile if tile.widget.title == "Cloud Run Container Instances (Scale-to-Zero)"]).widget.xyChart.dataSets : [
        data_set.plotType,
        data_set.timeSeriesQuery.timeSeriesFilter.filter,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.alignmentPeriod,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.perSeriesAligner,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.crossSeriesReducer,
        join(",", try(data_set.timeSeriesQuery.timeSeriesFilter.aggregation.groupByFields, [])),
      ]
      ] == [
      [
        "LINE",
        join(" AND ", [
          "metric.type = \"run.googleapis.com/container/instance_count\"",
          "resource.type = \"cloud_run_revision\"",
          "(resource.labels.service_name = \"test-collector\" OR resource.labels.service_name = \"test-analytics\" OR resource.labels.service_name = \"test-n8n\")",
        ]),
        "60s",
        "ALIGN_MAX",
        "REDUCE_SUM",
        "resource.label.service_name,metric.label.state",
      ],
    ]
    error_message = "Wrong query in: Cloud Run Container Instances (Scale-to-Zero)"
  }

  assert {
    condition = [
      for data_set in one([for tile in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles : tile if tile.widget.title == "Cloud Run CPU Utilization (p95)"]).widget.xyChart.dataSets : [
        data_set.plotType,
        data_set.timeSeriesQuery.timeSeriesFilter.filter,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.alignmentPeriod,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.perSeriesAligner,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.crossSeriesReducer,
        join(",", try(data_set.timeSeriesQuery.timeSeriesFilter.aggregation.groupByFields, [])),
      ]
      ] == [
      [
        "LINE",
        join(" AND ", [
          "metric.type = \"run.googleapis.com/container/cpu/utilizations\"",
          "resource.type = \"cloud_run_revision\"",
          "(resource.labels.service_name = \"test-collector\" OR resource.labels.service_name = \"test-analytics\" OR resource.labels.service_name = \"test-n8n\")",
        ]),
        "300s",
        "ALIGN_DELTA",
        "REDUCE_PERCENTILE_95",
        "resource.label.service_name",
      ],
    ]
    error_message = "Wrong query in: Cloud Run CPU Utilization (p95)"
  }

  assert {
    condition = [
      for data_set in one([for tile in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles : tile if tile.widget.title == "Cloud Run Memory Utilization (p95)"]).widget.xyChart.dataSets : [
        data_set.plotType,
        data_set.timeSeriesQuery.timeSeriesFilter.filter,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.alignmentPeriod,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.perSeriesAligner,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.crossSeriesReducer,
        join(",", try(data_set.timeSeriesQuery.timeSeriesFilter.aggregation.groupByFields, [])),
      ]
      ] == [
      [
        "LINE",
        join(" AND ", [
          "metric.type = \"run.googleapis.com/container/memory/utilizations\"",
          "resource.type = \"cloud_run_revision\"",
          "(resource.labels.service_name = \"test-collector\" OR resource.labels.service_name = \"test-analytics\" OR resource.labels.service_name = \"test-n8n\")",
        ]),
        "300s",
        "ALIGN_DELTA",
        "REDUCE_PERCENTILE_95",
        "resource.label.service_name",
      ],
    ]
    error_message = "Wrong query in: Cloud Run Memory Utilization (p95)"
  }

  # Two percentiles share the chart: without a legend their lines cannot be told apart.
  assert {
    condition = [
      for data_set in one([for tile in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles : tile if tile.widget.title == "Cloud Run Request Latency (p50 & p95)"]).widget.xyChart.dataSets : data_set.legendTemplate
    ] == ["p95 $${resource.labels.service_name}", "p50 $${resource.labels.service_name}"]
    error_message = "The latency chart must label its p50 and p95 lines."
  }
}

run "scheduler_charts_follow_the_contract" {
  command = plan

  assert {
    condition = [
      for data_set in one([for tile in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles : tile if tile.widget.title == "Cloud Scheduler Log Entries by Job & Severity"]).widget.xyChart.dataSets : [
        data_set.plotType,
        data_set.timeSeriesQuery.timeSeriesFilter.filter,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.alignmentPeriod,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.perSeriesAligner,
        data_set.timeSeriesQuery.timeSeriesFilter.aggregation.crossSeriesReducer,
        join(",", try(data_set.timeSeriesQuery.timeSeriesFilter.aggregation.groupByFields, [])),
      ]
      ] == [
      [
        "STACKED_BAR",
        join(" AND ", [
          "metric.type = \"logging.googleapis.com/log_entry_count\"",
          "resource.type = \"cloud_scheduler_job\"",
          "(resource.labels.job_id = \"test-collect\" OR resource.labels.job_id = \"test-dispatch\")",
        ]),
        "300s",
        "ALIGN_SUM",
        "REDUCE_SUM",
        "resource.label.job_id,metric.label.severity",
      ],
    ]
    error_message = "Wrong query in: Cloud Scheduler Log Entries by Job & Severity"
  }
}

run "every_chart_has_a_unit_and_every_section_a_note" {
  command = plan

  assert {
    condition = alltrue([
      for tile in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles :
      length(tile.widget.xyChart.yAxis.label) > 0 if can(tile.widget.xyChart)
    ])
    error_message = "Every chart must name the unit of its axis."
  }

  assert {
    condition = length([
      for tile in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles :
      tile if can(tile.widget.text) && try(tile.widget.text.format == "MARKDOWN" && length(tile.widget.text.content) > 0, false)
    ]) == 4
    error_message = "The four sections must have a Markdown note."
  }
}

# A failed run also writes one INFO entry (its start), so INFO / 2 would count it as half a success.
run "scheduler_note_explains_the_log_entries" {
  command = plan

  assert {
    condition = alltrue([
      for text in ["2 INFO", "0 ERROR", "1 INFO", "1 ERROR", "INFO / 2", "Cloud Run", "2026-12-18", "502", "200"] :
      strcontains(one([for tile in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles : tile if tile.widget.title == "Section 4 — Cloud Scheduler Execution Log Entries"]).widget.text.content, text)
    ])
    error_message = "The Scheduler note must explain the entries per run and the Cloud Run check."
  }

  assert {
    condition = alltrue(flatten([
      for tile in jsondecode(google_monitoring_dashboard.operations.dashboard_json).mosaicLayout.tiles : [
        for data_set in try(tile.widget.xyChart.dataSets, []) : keys(data_set.timeSeriesQuery) == ["timeSeriesFilter"]
      ]
    ]))
    error_message = "Charts must plot plain metric filters, never a ratio or a computed query."
  }
}

run "dashboard_uses_only_free_metrics" {
  command = plan

  assert {
    condition = (
      !strcontains(google_monitoring_dashboard.operations.dashboard_json, "custom.googleapis.com/") &&
      !strcontains(google_monitoring_dashboard.operations.dashboard_json, "logging.googleapis.com/user/")
    )
    error_message = "Custom and user-defined log-based metrics are billed and must not be used."
  }
}

run "dashboard_exports_its_console_url" {
  command = apply

  assert {
    condition     = output.dashboard_id == google_monitoring_dashboard.operations.id
    error_message = "The dashboard ID must be exported."
  }

  assert {
    condition     = output.dashboard_url == "https://console.cloud.google.com/monitoring/dashboards/builder/${basename(google_monitoring_dashboard.operations.id)}?project=spawnops-test"
    error_message = "The dashboard URL must open the dashboard in the console."
  }
}
