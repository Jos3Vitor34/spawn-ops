# Monthly FinOps guardrail declared as IaC (Constitution Principle III).
# Managed by the operator's ADC identity; sa-github-deploy intentionally receives
# no billing permissions (Constitution Principle IV).

resource "google_billing_budget" "monthly" {
  count    = var.billing_account_id != null ? 1 : 0
  provider = google.billing

  billing_account = var.billing_account_id
  display_name    = var.budget_display_name

  budget_filter {
    # Always use project number; GCP normalizes project IDs to numbers and causes plan drift.
    projects               = ["projects/${data.google_project.this.number}"]
    calendar_period        = "MONTH"
    credit_types_treatment = var.budget_credit_types_treatment
  }

  amount {
    specified_amount {
      currency_code = var.budget_currency_code
      units         = tostring(var.budget_monthly_units)
    }
  }

  threshold_rules {
    threshold_percent = 0.5
    spend_basis       = "CURRENT_SPEND"
  }

  threshold_rules {
    threshold_percent = 0.9
    spend_basis       = "CURRENT_SPEND"
  }

  threshold_rules {
    threshold_percent = 1.0
    spend_basis       = "CURRENT_SPEND"
  }

  # No all_updates_rule: threshold alerts go to the default recipients (Billing Account
  # Administrators and Users), matching the budget's original console configuration.

  # billing_account_id gates count: an apply that runs without it must fail instead of deleting
  # the budget.
  lifecycle {
    prevent_destroy = true
  }

  depends_on = [google_project_service.apis]
}
