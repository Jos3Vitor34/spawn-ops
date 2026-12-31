# Feature Specification: Monitoring as Code (Cloud Monitoring Alerts & Dashboard)

**Feature Branch**: `004-monitoring-as-code`

**Created**: 2026-12-28

**Status**: Draft

**Input**: User description: "Create spec 004 for Terraform monitoring: alerts for DLQ messages, 5xx responses, failed Cloud Scheduler executions, and ~7h silent-collection absence on raw-game-prices, plus a dashboard, within the US$ 10/month limit."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Pub/Sub Dead-Letter Queue Alerting (Priority: P1)

As the SpawnOps operator, I want to be alerted automatically whenever any price-collection event exhausts delivery retries and lands in the dead-letter queue (`raw-game-prices-dlq` / `raw-game-prices-dlq-pull`), so that silent price-history loss or sustained ingestion failures are detected and triaged before the 7-day message retention window expires.

**Why this priority**: The asynchronous event bus is the sole ingestion path between price collection and analytics storage. Without an automated dead-letter alert, poison messages or sustained consumer errors could silently drop price snapshots and miss deal alerts for days.

**Independent Test**: Can be fully tested by provisioning the dead-letter alert policy and notification channel via Infrastructure as Code, publishing a test message (or inducing a failed delivery that dead-letters after 5 attempts) into the dead-letter subscription, verifying that an incident opens and delivers an email notification with triage guidance, and confirming that the incident resolves cleanly once the message is acknowledged.

**Acceptance Scenarios**:

1. **Given** the dead-letter alert policy and operator notification channel are provisioned and `raw-game-prices-dlq-pull` has zero unacknowledged messages, **When** one or more messages arrive in `raw-game-prices-dlq-pull`, **Then** an incident opens within the configured evaluation window and sends an actionable notification identifying the dead-letter subscription and triage steps.
2. **Given** an incident is open because unacknowledged messages remain in `raw-game-prices-dlq-pull`, **When** the messages sit awaiting operator inspection, **Then** the alerting system keeps a single open incident (with bounded auto-close) rather than repeatedly emailing on every evaluation cycle.
3. **Given** an open dead-letter incident, **When** the operator inspects and acknowledges (drains) all dead-lettered messages so the backlog returns to zero, **Then** the incident auto-resolves cleanly without manual incident dismissal.

---

### User Story 2 - Cloud Run 5xx Server Error Alerting (Priority: P1)

As the SpawnOps operator, I want to be alerted promptly whenever any production Cloud Run service (`collector-go`, `analytics-py`, or `n8n`) returns HTTP `5xx` server errors, with clear attribution to the failing service, while ignoring expected client-side `4xx` rejections, so that runtime crashes, database outages, or broken deployments are caught rapidly without alert fatigue.

**Why this priority**: All three runtime workloads serve critical automated or interactive flows (`collector-go` scraping/search, `analytics-py` API/ingestion, and `n8n` alert dispatch and Telegram bot). Unnoticed `5xx` errors directly degrade user commands and automated deal alerting. Production evidence (1 isolated `5xx` across 21 days) confirms a default threshold of `>= 1` server error is practical without causing noise.

**Independent Test**: Can be fully tested by provisioning the `5xx` alert policy via Infrastructure as Code, triggering a controlled `5xx` response on one service (or verifying policy evaluation against historical/synthetic `5xx` metrics), confirming the notification identifies the specific service, and confirming that `401`, `403`, `404`, `409`, and `429` responses produce zero alerts.

**Acceptance Scenarios**:

1. **Given** the `5xx` alert policy is active across `collector-go`, `analytics-py`, and `n8n`, **When** any of the three services emits `5xx` responses meeting or exceeding the configured threshold (default `>= 1`) within the evaluation window, **Then** an incident opens attributing the failure to that specific service and notifies the operator with log-correlation guidance (`trace_id` / `event_id`).
2. **Given** normal production traffic or external internet probing, **When** `analytics-py` or `n8n` returns expected `4xx` responses (`401` invalid OIDC token, `403` invalid Telegram webhook secret, `404` unknown path, `409` concurrent collection guard, or `429` rate limit exceeded), **Then** zero `5xx` incidents are opened.
3. **Given** a brief transient `5xx` incident has opened on a low-traffic service, **When** subsequent periods record zero `5xx` responses (or when the service scales back to zero and stops emitting data), **Then** the incident closes cleanly once a clean evaluation window passes with zero `5xx` responses, falling back to the configured auto-close window if data stops arriving.

---

### User Story 3 - Cloud Scheduler Failed Execution Alerting (Priority: P1)

As the SpawnOps operator, I want to be alerted whenever either scheduled production job (`collector-go-collect` or `n8n-dispatch-alerts`) records a failed execution, using GCP's free system metric `logging.googleapis.com/log_entry_count` on monitored resource `cloud_scheduler_job` (by `job_id` and `severity`), without false alarms during idle periods between 6-hourly runs or while a job is intentionally paused, so that broken collection or alert-dispatch cycles never go unnoticed.

**Why this priority**: Both `collector-go-collect` (`0 */6 * * *`) and `n8n-dispatch-alerts` (`15 */6 * * *`) intentionally run with zero automatic retries. Cloud Scheduler does not export native `cloudscheduler.googleapis.com` metrics, so monitoring `logging.googleapis.com/log_entry_count` (`resource.type = cloud_scheduler_job`, `severity = ERROR`, where each failed run emits `1` `INFO` start entry plus `1` `ERROR` finish entry and each successful run emits `2` `INFO` entries for start and completion) is the zero-cost, reliable signal for failed executions.

**Independent Test**: Can be fully tested by provisioning the scheduler failure alert policy via Infrastructure as Code, verifying that normal 6-hour idle gaps (zero `ERROR` entries) and a declaratively paused `n8n-dispatch-alerts` job trigger zero incidents, and verifying that a failed scheduler execution emitting `severity = ERROR` opens an incident naming the specific `job_id` with runbook instructions to cross-check Cloud Run before taking action.

**Acceptance Scenarios**:

1. **Given** both scheduled jobs are monitored via `logging.googleapis.com/log_entry_count` on resource `cloud_scheduler_job` filtered by `severity = ERROR`, **When** either `collector-go-collect` or `n8n-dispatch-alerts` fails an execution (emitting `1` `ERROR` log entry for a non-2xx target response, attempt timeout, or OIDC/IAM invocation error), **Then** an incident opens identifying the failing `job_id` and notifies the operator with triage steps—including checking the target Cloud Run service's actual completion status before re-running or taking action.
2. **Given** normal 6-hourly scheduling (`0 */6 * * *` and `15 */6 * * *`), **When** executions succeed (each emitting `2` `INFO` entries and `0` `ERROR` entries) or nearly 6 hours elapse with zero executions between runs, **Then** zero false-positive incidents are triggered.
3. **Given** `n8n-dispatch-alerts` is intentionally paused declaratively (`n8n_dispatch_paused = true`) for FinOps or maintenance, **When** scheduled windows pass without running the job, **Then** zero false-positive incidents are triggered.

---

### User Story 4 - Silent Collection / Publishing Absence Alerting (Priority: P1)

As the SpawnOps operator, I want to be alerted whenever zero price events are published to the `raw-game-prices` Pub/Sub topic for approximately 7 consecutive hours, so that silent end-to-end collection failures—such as all storefronts failing while `collector-go` still returns HTTP `200`, or the collection schedule failing to execute at all—are caught even when none of the DLQ, `5xx`, or Cloud Scheduler failure alerts fire.

**Why this priority**: Currently `collector-go` returns HTTP `200` on `POST /internal/collect` even when upstream storefront scraping fails for every storefront and publishes zero events. Without a publishing-absence alert on `raw-game-prices`, an upstream storefront outage, broken scraper parser, empty/corrupt manifest, or stalled collection trigger could halt all price ingestion silently without triggering DLQ, `5xx`, or Scheduler `ERROR` alerts.

**Independent Test**: Can be fully tested by provisioning the absence alert policy on `raw-game-prices` with an ~7-hour absence window, verifying that normal 6-hourly collection cycles (publishing events every 6 hours) trigger zero incidents, and confirming that halting publications to `raw-game-prices` for more than the configured ~7-hour window opens a single incident that resolves once publishing resumes.

**Acceptance Scenarios**:

1. **Given** `collector-go-collect` runs every 6 hours (`0 */6 * * *`) against a non-empty active catalog and publishes price events to `raw-game-prices`, **When** every scheduled cycle publishes at least one event within the ~7-hour window, **Then** zero absence incidents are opened.
2. **Given** a collection cycle returns HTTP `200` but fails across all storefronts (publishing zero events) or fails to run at all, **When** approximately 7 consecutive hours pass with zero messages published to `raw-game-prices`, **Then** an incident opens notifying the operator of silent collection stoppage with triage guidance covering `collector-go` logs, GCS manifest inspection, and Cloud Scheduler job state.
3. **Given** an open publishing-absence incident on `raw-game-prices`, **When** a subsequent collection cycle successfully publishes price events to `raw-game-prices`, **Then** the incident auto-resolves cleanly.

---

### User Story 5 - Unified Production Operations Dashboard (Priority: P2)

As the SpawnOps operator, I want a single declarative cloud operations dashboard showing the health of the Pub/Sub ingestion pipeline and DLQ, all three Cloud Run services (requests, errors, latency, scale-to-zero instance counts, and resource utilization), and both Cloud Scheduler jobs (via `logging.googleapis.com/log_entry_count` grouped by `job_id` and `severity`), so that I can assess system health and investigate incidents from one view in seconds.

**Why this priority**: Alerts notify the operator *that* something failed; a unified dashboard lets the operator immediately inspect *what* happened across upstream and downstream components (e.g., whether a Cloud Scheduler `502` still completed with `200` on Cloud Run, or whether a collection silence coincided with zero Pub/Sub publishes, a `5xx` spike, cold-start latency, or DLQ growth) without crafting ad-hoc queries.

**Independent Test**: Can be fully tested by provisioning the dashboard via Infrastructure as Code, opening it in the cloud console, and verifying that every panel renders live data (or clean zero/empty states when idle) across the DLQ, ingestion topic/subscription, all three Cloud Run services, and both Cloud Scheduler jobs.

**Acceptance Scenarios**:

1. **Given** the monitoring dashboard is provisioned via Infrastructure as Code, **When** the operator opens the dashboard in the cloud console, **Then** all four operational views (Pub/Sub & DLQ health, Cloud Run request & `5xx` error health, Cloud Run latency/scaling/resource utilization, and Cloud Scheduler log-entry outcomes by `job_id` and `severity`) are visible on a single page with clear panel titles and units.
2. **Given** all three Cloud Run services operate in scale-to-zero mode, **When** the operator inspects the dashboard during idle and active 6-hourly cycles, **Then** the scaling chart visually confirms instances return to `0` when idle and shows bounded bursts during collection, dispatch, or interactive Telegram traffic.
3. **Given** any of the four alerts fires (DLQ, `5xx`, Scheduler `ERROR`, or `raw-game-prices` publishing absence), **When** the operator opens the dashboard during triage, **Then** the failing service, job, or topic/subscription is distinguishable at a glance without editing filters manually.

---

### User Story 6 - Declarative IaC, Cost Guardrails, Automated Verification & Bilingual Runbooks (Priority: P3)

As a SpawnOps maintainer, I want all monitoring resources declared as Infrastructure as Code with predictable FinOps cost well below the `< US$ 10/month` ceiling (US$ 0.00/month until GCP alerting billing starts—no earlier than 2027-09-01—and US$ 0.35/month per referenced metric + US$ 0.50 per million data points thereafter), strict privacy for personal notification addresses in the public repository, preserved least-privilege IAM, automated CI tests and security checks, and bilingual EN/PT-BR operational documentation, so that observability stays reproducible, secure, and within budget.

**Why this priority**: Maintaining SpawnOps's FinOps ceiling, public-repository security hygiene, and bilingual documentation parity ensures monitoring never introduces unexpected bills, leaked PII/secrets, or manual console drift.

**Independent Test**: Can be fully tested by running IaC formatting, validation, unit tests, IaC security scans, and secret scans in CI with zero errors (both with and without a personal notification email configured), verifying zero billable user-defined custom/log-based metrics or extra IAM roles on `sa-github-deploy`, and confirming EN/PT-BR documentation parity.

**Acceptance Scenarios**:

1. **Given** the monitoring Infrastructure as Code is checked into the public repository, **When** CI executes IaC formatting, validation, unit tests, IaC security scanning, and secret scanning without any personal email or private `.auto.tfvars` file present, **Then** every gate passes with zero errors and zero hardcoded personal emails or secrets.
2. **Given** the operator configures their notification email in a gitignored `.auto.tfvars` file and applies the Infrastructure as Code using operator credentials, **When** production monitoring runs for a full month, **Then** marginal monitoring spend is **US$ 0.00/month** until GCP begins billing for alerting policies (no earlier than **2027-09-01**), and thereafter stays within GCP's alerting rate (**US$ 0.35/month per referenced metric + US$ 0.50 per million data points**, keeping total SpawnOps monthly spend strictly below **US$ 10.00/month**).
3. **Given** an operator onboarding or responding to an alert, **When** they consult the bilingual deployment and architecture documentation, **Then** monitoring bootstrap, notification email configuration, dashboard access, and triage runbooks for all four alert types (including cross-checking Cloud Run status on Scheduler failures) are documented in parity in both English and Brazilian Portuguese.

---

### Edge Cases

- **Sparse 6-hourly traffic and scale-to-zero gaps**: Because `collector-go` and `n8n` run only every 6 hours (plus sporadic interactive commands), metric time series frequently have no data points for hours at a time. The DLQ, `5xx`, and Cloud Scheduler `ERROR` policies MUST NOT open false incidents on absent data; conversely, the `raw-game-prices` absence policy MUST use an ~7-hour window so normal 6-hourly cycles (with up to 10-minute `COLLECTION_TIMEOUT`) never trigger false positives.
- **Cloud Scheduler transient gateway error while Cloud Run succeeds**: On `2026-12-18`, Cloud Scheduler logged HTTP `502` (`severity = ERROR`) for `n8n-dispatch-alerts` while `n8n` completed the exact same request with HTTP `200` after `114 s`. The Cloud Scheduler alert runbook MUST instruct the operator to verify the actual request outcome in Cloud Run logs before manually re-triggering a job or declaring an outage.
- **Silent all-storefront failure returning HTTP 200**: If all storefronts fail during a scheduled `collector-go-collect` run, `collector-go` currently still responds HTTP `200` and publishes `0` messages to `raw-game-prices`. The ~7-hour publishing-absence alert is the explicit safety net for this condition (as well as a missed/unscheduled collection run).
- **Intentionally paused Cloud Scheduler job**: Setting `n8n_dispatch_paused = true` halts `n8n-dispatch-alerts` cleanly; the Cloud Scheduler failure alert MUST only fire on `severity = ERROR` log entries, never on zero executions. (If `collector-go-collect` itself is intentionally paused for maintenance beyond ~7 hours, the `raw-game-prices` absence alert is expected to fire unless silenced/snoozed—documented in the runbook.)
- **Persistent DLQ backlog without alert storms**: Once a message lands in `raw-game-prices-dlq-pull`, it remains unacknowledged for up to 7 days until drained. Because GCP's `notificationRateLimit` applies only to `LogMatch` policies, metric-based alert policies prevent alert storms through single-incident lifecycle (one open incident per failing resource) and bounded `autoClose` duration, auto-resolving once unacknowledged messages return to zero.
- **Expected 4xx responses under public exposure**: Both `analytics-py` and `n8n` are publicly reachable (`allUsers`) and enforce authentication/rate-limiting in-app or in-workflow. Unauthorized probes (`401`/`403`), unknown paths (`404`), single-flight collection overlap (`409`), and rate-limited callers (`429`) MUST NOT trigger the `5xx` alert.
- **Isolated transient 5xx on scale-to-zero services**: Occasional transient errors (such as a single idle-instance database pool timeout on `n8n` where the next run succeeds) must still be observable and auto-close cleanly after the error stops without leaving stale open incidents indefinitely; alert thresholds/windows MUST remain configurable via IaC variables to tune sensitivity if needed.
- **Missing notification email in CI / non-interactive plans**: Because personal email addresses must not be committed to the public repository, running IaC validation/plan without an operator email configured MUST succeed gracefully (omitting email channel creation rather than failing or using a fake committed email).
- **Operator email storage boundary**: The operator email supplied via gitignored `.auto.tfvars` will be persisted in Terraform state inside the private GCS backend bucket, which is acceptable and outside the public repository; it MUST NEVER appear in committed files, defaults, docs, or CI logs.
- **FinOps cost creep**: Introducing billable user-defined custom metrics, billable user-defined log-based metrics, paid uptime/synthetic checks, or always-on monitoring containers could silently breach the `< US$ 10/month` ceiling once GCP alerting billing activates (no earlier than 2027-09-01); all alerting and dashboard charts MUST be restricted to non-chargeable GCP-managed system/platform metrics.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Infrastructure as Code MUST declaratively manage the complete monitoring stack—required cloud monitoring service API enablement, all four alert policies, notification channel configuration, and the operations dashboard—with zero manual console provisioning (Constitution Principle III).
- **FR-002**: Infrastructure as Code MUST declare a **Pub/Sub DLQ alert policy** monitoring `raw-game-prices-dlq-pull` that opens an incident whenever unacknowledged dead-lettered messages are `>= 1`, maintains a single open incident while a backlog awaits operator triage (with bounded `autoClose`), includes runbook documentation for inspecting and draining dead-lettered events, and auto-resolves once the backlog returns to `0`.
- **FR-003**: Infrastructure as Code MUST declare a **Cloud Run `5xx` alert policy** covering all three production services (`collector-go`, `analytics-py`, and `n8n`) that opens an incident whenever server-side `5xx` responses reach or exceed the configured threshold (default `>= 1` within the evaluation window), attributes each incident to the specific failing service, excludes all `2xx`, `3xx`, and `4xx` responses, and auto-closes cleanly when `5xx` responses cease.
- **FR-004**: Infrastructure as Code MUST declare a **Cloud Scheduler failure alert policy** covering both production jobs (`collector-go-collect` and `n8n-dispatch-alerts`) using GCP's free system metric `logging.googleapis.com/log_entry_count` on monitored resource `cloud_scheduler_job` with labels `job_id` and `severity`, opening an incident whenever `severity = ERROR` count is `>= 1` (each failed execution emits `1` `INFO` start entry + `1` `ERROR` finish entry; each successful execution emits `2` `INFO` entries for start and completion), identifying the failing `job_id`, emitting zero false positives during idle 6-hourly intervals or while `n8n_dispatch_paused = true`, and instructing the operator in its embedded runbook to verify actual request completion status in Cloud Run logs before acting (accounting for cases like `2026-12-18` where Cloud Scheduler logged `502` while `n8n` finished with `200` after `114 s`).
- **FR-005**: Infrastructure as Code MUST support an **operator email notification channel** configured via an optional, validated input variable (default `null`, supplied in a gitignored `.auto.tfvars` file so no personal email is ever committed to the public repository or printed in CI logs, while residing solely in the private GCS Terraform state bucket) and MUST allow attaching optional pre-existing notification channel identifiers without storing webhook URLs, tokens, or static secrets in repository files or IaC state (Constitution Principle IV).
- **FR-006**: Every alert policy MUST embed concise, actionable **incident documentation** (probable causes, structured JSON log correlation using `trace_id` and `event_id`, and safe remediation steps—including verifying Cloud Run status before acting on Cloud Scheduler failures). `notificationRateLimit` MUST be required only on alert policies that use a `LogMatch` condition (where GCP supports it); all metric-threshold and metric-absence alert policies MUST enforce single-incident lifecycle with a bounded `autoClose` duration to prevent alert fatigue.
- **FR-007**: Infrastructure as Code MUST declare a **single unified production operations dashboard** displaying four coherent operational views across all production components:
  1. **Pub/Sub Ingestion & DLQ**: `raw-game-prices-dlq-pull` unacknowledged message count, `raw-game-prices` publish throughput, and `raw-game-prices-analytics-push` delivery/backlog status.
  2. **Cloud Run Requests & Server Errors**: Request rate and response class breakdown (`2xx`, `4xx`, `5xx`) and dedicated `5xx` error tracking per service (`collector-go`, `analytics-py`, `n8n`).
  3. **Cloud Run Latency, Scaling & Utilization**: Request latency percentiles, active container instance counts (confirming scale-to-zero behavior), and CPU/memory utilization across `collector-go`, `analytics-py`, and `n8n`.
  4. **Cloud Scheduler Execution Health**: Log entry counts from the free GCP system metric `logging.googleapis.com/log_entry_count` on monitored resource `cloud_scheduler_job`, grouped by `job_id` and `severity` for `collector-go-collect` and `n8n-dispatch-alerts` (displaying raw `INFO`/`ERROR` counts without computing successes as `INFO / 2`, with panel context explaining `2` `INFO` entries per successful run vs. `1` `INFO` start + `1` `ERROR` finish entry per failed run).
- **FR-008**: All alert policies, notification channels, and dashboard panels MUST use exclusively non-chargeable GCP-managed platform/system metrics (including `logging.googleapis.com/log_entry_count`) and free email notifications, prohibiting billable user-defined custom metrics, billable user-defined log-based metrics, paid synthetic checks, and always-on observability compute. Marginal monitoring cost MUST be **US$ 0.00/month** until GCP begins billing for alerting policies (no earlier than **2027-09-01**), and thereafter follow GCP's alerting rate (**US$ 0.35/month per referenced metric + US$ 0.50 per million data points**), keeping total SpawnOps monthly spend strictly below **US$ 10.00/month** (Constitution Principle III).
- **FR-009**: Monitoring resources MUST follow existing least-privilege IAM boundaries: applied via the operator's credentials, granting **zero** Cloud Monitoring administrative or notification-channel write roles to `sa-github-deploy` or any runtime service account (`sa-collector`, `sa-analytics`, `sa-n8n`, `sa-scheduler`, `sa-pubsub-push`). No static credentials, webhook URLs, or API tokens may appear in repository files, IaC state, or CI logs; personal operator email addresses must never appear in committed files or CI logs (Constitution Principle IV).
- **FR-010**: Monitoring alert filters and dashboard definitions MUST reference the production service names, Pub/Sub topic/subscription names, and Cloud Scheduler job names dynamically from existing IaC outputs rather than duplicating unvalidated hardcoded identifiers.
- **FR-011**: Automated IaC tests MUST validate all four alert policies, threshold/absence/email input validation rules, optional notification channel behavior (email set vs. `null`), and dashboard structure validity; all CI quality and security gates (formatting, validation, unit tests, IaC security scan, and secret scan) MUST pass with zero errors (Constitution Principle V).
- **FR-012**: Bilingual repository documentation (`README.md`/`README.pt-BR.md`, `docs/architecture.md`/`docs/architecture.pt-BR.md`, `docs/deployment.md`/`docs/deployment.pt-BR.md`) MUST be updated with EN/PT-BR content parity covering monitoring setup, gitignored operator email configuration, dashboard access, and triage procedures for all four alert types—including cross-checking Cloud Run status on Cloud Scheduler alerts and diagnosing silent collection stoppages (Constitution Principles V & VI).
- **FR-013**: Infrastructure as Code MUST declare a **Pub/Sub publishing-absence alert policy** monitoring `raw-game-prices` that opens an incident whenever zero events are published to `raw-game-prices` for approximately **7 consecutive hours** (configurable duration with an ~7-hour default providing headroom over the 6-hourly collection schedule plus `COLLECTION_TIMEOUT`), catching both all-storefront failures where `collector-go` still returns HTTP `200` and missed/unscheduled collection cycles, with embedded triage documentation and automatic resolution once publishing resumes.

### Key Entities *(include if feature involves data)*

- **Alert Policy**: Declarative incident detection rule bound to one of four failure classes (Pub/Sub DLQ backlog, Cloud Run `5xx` server errors, Cloud Scheduler `ERROR` log entries via `logging.googleapis.com/log_entry_count`, or ~7-hour publishing absence on `raw-game-prices`), with evaluation/absence window, threshold, single-incident lifecycle (`autoClose`, plus `notificationRateLimit` only if a `LogMatch` condition is used), notification channel bindings, and embedded operator triage documentation.
- **Notification Channel**: Operator delivery target (free email channel supplied via gitignored configuration and stored only in private GCS Terraform state, plus optional pre-existing channel IDs) that routes opened and resolved incidents without embedding secrets or PII in source control.
- **Operations Dashboard**: Single declarative observability layout organizing Pub/Sub/DLQ, Cloud Run (`collector-go`, `analytics-py`, `n8n`), and Cloud Scheduler (`collector-go-collect`, `n8n-dispatch-alerts` via `logging.googleapis.com/log_entry_count` by `job_id` and `severity`) telemetry into unified panels for rapid triage and FinOps scale-to-zero verification.
- **Monitored Production Targets**: The live SpawnOps resource identifiers wired dynamically from existing infrastructure outputs (`raw-game-prices`, `raw-game-prices-analytics-push`, `raw-game-prices-dlq`, `raw-game-prices-dlq-pull`, `collector-go`, `analytics-py`, `n8n`, `collector-go-collect`, and `n8n-dispatch-alerts`).

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Marginal monthly cost of all provisioned alerting policies, notification delivery, and the operations dashboard is **US$ 0.00/month** until GCP begins billing for alerting policies (no earlier than **2027-09-01**), and thereafter stays within GCP's published alerting pricing (**US$ 0.35/month per referenced metric + US$ 0.50 per million data points**, projected ~US$ 1–2/month across the 4 policies), keeping total SpawnOps production spend strictly below **US$ 10.00/month**.
- **SC-002**: Within **10 minutes** of a dead-lettered message entering the DLQ, a `5xx` error occurring on any production service, or a scheduled job recording a failure `ERROR` entry—and within **~7 hours** of the last published price event when collection stops producing events—the operator receives a single actionable alert identifying the exact affected resource and triage steps.
- **SC-003**: **0%** of normal 6-hourly idle gaps, healthy 6-hourly collection cycles, intentionally paused `n8n-dispatch-alerts` windows, or expected `4xx` client/auth/rate-limit rejections trigger false-positive incidents over a 30-day operating period.
- **SC-004**: **100%** of core operational signals (DLQ backlog, ingestion flow, per-service requests/`5xx`/latency/scaling/utilization for all 3 services, and execution outcomes for both scheduled jobs by `job_id` and `severity`) are visible from a single console dashboard in under **30 seconds** without running manual CLI queries.
- **SC-005**: **0** personal email addresses, static credentials, or webhook secrets appear in committed repository files or CI logs; **0** static credentials or webhook secrets appear in Terraform state (operator email resides only in gitignored `.auto.tfvars` and private GCS Terraform state); and **0** new monitoring write permissions are granted to runtime or CI/CD service accounts.
- **SC-006**: **100%** of automated CI verification gates (IaC formatting, validation, unit tests, IaC security scanning, and secret scanning) pass with zero errors, and EN/PT-BR documentation maintains full content parity.

## Assumptions

- **Cloud Scheduler telemetry via system log-entry metric**: Cloud Scheduler does not export native `cloudscheduler.googleapis.com` metrics. Production verification confirms that GCP's free built-in system metric `logging.googleapis.com/log_entry_count` on monitored resource `cloud_scheduler_job` (labeled by `job_id` and `severity`) captures all job executions cleanly—producing `2` `INFO` entries per successful run (start and finish) and `1` `INFO` entry (start) + `1` `ERROR` entry (finish) per failed run—without creating billable user-defined log-based metrics.
- **Notification channel default**: Email via Cloud Monitoring's native free email notification channel is the default delivery mechanism because it costs **US$ 0.00/month**, works independently of `n8n` (so alerts still arrive even if `n8n`, Discord, or Telegram is the failing component), and avoids storing webhook URLs or bot tokens in Terraform state (Constitution Principle IV). An optional list of pre-existing notification channel IDs can also be passed if the operator later adds another channel out-of-band.
- **Active catalog baseline for ~7h absence alert**: Production maintains an active monitored catalog (currently ~66 listings), so every healthy 6-hourly `collector-go-collect` cycle publishes events to `raw-game-prices`. Intentional multi-hour pauses of `collector-go-collect` or emptying the catalog completely will trigger the absence alert unless temporarily snoozed.
- **Application boundary**: This feature is strictly Infrastructure as Code and documentation (`infra/terraform/` and `docs/` / `README*.md`); it requires zero code changes to `services/collector-go/`, `services/analytics-py/`, or `workflows/n8n/` because GCP automatically exports the required platform and system metrics.
- **Operator-applied monitoring IaC**: Consistent with `budget.tf` and `n8n`, Terraform changes for monitoring are applied by the operator using their own GCP credentials (ADC), not by `sa-github-deploy` in GitHub Actions.
- **Existing log correlation**: All services already emit structured JSON logs with `trace_id` and `event_id` (Constitution Principle V), so alert runbooks can direct operators straight to Cloud Logging filters without adding user-defined log-based metrics or modifying application logging.
- **Budget alerts remain separate**: The existing monthly GCP billing budget (`budget.tf`) already notifies Billing Account Administrators at 50%, 90%, and 100% spend thresholds and remains unchanged by this feature.
- **Alerting on application-internal delivery dead letters (Neon PostgreSQL) is out of scope**: This feature monitors GCP platform/system signals (Pub/Sub DLQ, Pub/Sub publishing absence, Cloud Run `5xx`, Cloud Scheduler `ERROR` log entries); querying Neon PostgreSQL for application-level Discord/Telegram `dead_letter` rows is outside the scope of GCP platform monitoring.

## Constitution Compliance Check

Explicit verification against **SpawnOps Constitution v1.2.0** (Principles I–VI):

- **Principle I (Polyglot Architecture & Asynchronous Decoupling)**: Compliant. Zero changes to Go/Python/n8n runtime boundaries or synchronous/asynchronous communication paths; monitoring observes existing Pub/Sub, Cloud Run, and Cloud Scheduler telemetry passively.
- **Principle II (Data Contract & Financial Integrity)**: Compliant. No monetary values, currency conversions, floating-point prices, or event schemas are altered; DLQ and publishing-absence alerting strengthen detection of price-event collection and delivery failures without affecting `event_id` idempotency.
- **Principle III (FinOps & Cloud-Native Serverless on GCP)**: Compliant. 100% declarative Terraform IaC under `infra/terraform/`; zero manual click-ops; exclusively non-chargeable GCP platform/system metrics (including `logging.googleapis.com/log_entry_count`) and free email notifications. Marginal cost is **US$ 0.00/month** until GCP begins billing for alerting policies (no earlier than **2027-09-01**), and thereafter **US$ 0.35/month per referenced metric + US$ 0.50 per million data points** (~US$ 1–2/month projected), keeping total SpawnOps spend strictly below **US$ 10.00/month** with `min-instances=0`.
- **Principle IV (Security & DevSecOps)**: Compliant. Zero static credentials, API tokens, or webhook secrets in source control, IaC state, or CI logs. The operator notification email is supplied via a gitignored `.auto.tfvars` file and is stored in the private GCS Terraform state bucket, never in the public repository or CI logs. Least-privilege IAM is preserved (`sa-github-deploy` and runtime SAs receive zero monitoring write roles).
- **Principle V (Quality, Observability & Maintainability)**: Compliant. Enhances production observability with four alert policies + unified dashboard linked to existing `trace_id`/`event_id` structured JSON logs; requires automated Terraform unit tests, `terraform fmt -check`, `terraform validate`, `Trivy`, and `gitleaks` CI gates; maintains Apache 2.0 and bilingual docs.
- **Principle VI (Code & Communication Language)**: Compliant. This specification and all resulting technical artifacts (plan, tasks, Terraform code, tests, commits) are strictly in English; root and operations docs maintain EN/PT-BR parity; developer chat remains in PT-BR.
