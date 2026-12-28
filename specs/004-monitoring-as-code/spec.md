# Feature Specification: Monitoring as Code (Cloud Monitoring Alerts & Dashboard)

**Feature Branch**: `004-monitoring-as-code`

**Created**: 2026-12-28

**Status**: Draft

**Input**: User description: "Create spec 004 for Terraform monitoring: alerts for DLQ messages, 5xx responses, and failed Cloud Scheduler executions, plus a dashboard, within the US$ 10/month limit."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Pub/Sub Dead-Letter Queue Alerting (Priority: P1)

As the SpawnOps operator, I want to be alerted automatically whenever any price-collection event exhausts delivery retries and lands in the dead-letter queue (`raw-game-prices-dlq` / `raw-game-prices-dlq-pull`), so that silent price-history loss or sustained ingestion failures are detected and triaged before the 7-day message retention window expires.

**Why this priority**: The asynchronous event bus is the sole ingestion path between price collection and analytics storage. Without an automated dead-letter alert, poison messages or sustained consumer errors could silently drop price snapshots and miss deal alerts for days.

**Independent Test**: Can be fully tested by provisioning the dead-letter alert policy and notification channel via Infrastructure as Code, publishing a test message (or inducing a failed delivery that dead-letters after 5 attempts) into the dead-letter subscription, verifying that an incident opens and delivers an email notification with triage guidance, and confirming that the incident resolves cleanly once the message is acknowledged.

**Acceptance Scenarios**:

1. **Given** the dead-letter alert policy and operator notification channel are provisioned and `raw-game-prices-dlq-pull` has zero unacknowledged messages, **When** one or more messages arrive in `raw-game-prices-dlq-pull`, **Then** an incident opens within the configured evaluation window and sends an actionable notification identifying the dead-letter subscription and triage steps.
2. **Given** an incident is open because unacknowledged messages remain in `raw-game-prices-dlq-pull`, **When** the messages sit awaiting operator inspection, **Then** the alerting system does not flood the operator with repeated notifications on every evaluation cycle.
3. **Given** an open dead-letter incident, **When** the operator inspects and acknowledges (drains) all dead-lettered messages so the backlog returns to zero, **Then** the incident auto-resolves cleanly without manual incident dismissal.

---

### User Story 2 - Cloud Run 5xx Server Error Alerting (Priority: P1)

As the SpawnOps operator, I want to be alerted promptly whenever any production Cloud Run service (`collector-go`, `analytics-py`, or `n8n`) returns HTTP `5xx` server errors, with clear attribution to the failing service, while ignoring expected client-side `4xx` rejections, so that runtime crashes, database outages, or broken deployments are caught rapidly without alert fatigue.

**Why this priority**: All three runtime workloads serve critical automated or interactive flows (`collector-go` scraping/search, `analytics-py` API/ingestion, and `n8n` alert dispatch and Telegram bot). Unnoticed `5xx` errors directly degrade user commands and automated deal alerting.

**Independent Test**: Can be fully tested by provisioning the `5xx` alert policy via Infrastructure as Code, triggering a controlled `5xx` response on one service (or verifying policy evaluation against historical/synthetic `5xx` metrics), confirming the notification identifies the specific service, and confirming that `401`, `403`, `404`, `409`, and `429` responses produce zero alerts.

**Acceptance Scenarios**:

1. **Given** the `5xx` alert policy is active across `collector-go`, `analytics-py`, and `n8n`, **When** any of the three services emits `5xx` responses meeting or exceeding the configured threshold within the evaluation window, **Then** an incident opens attributing the failure to that specific service and notifies the operator with log-correlation guidance (`trace_id` / `event_id`).
2. **Given** normal production traffic or external internet probing, **When** `analytics-py` or `n8n` returns expected `4xx` responses (`401` invalid OIDC token, `403` invalid Telegram webhook secret, `404` unknown path, `409` concurrent collection guard, or `429` rate limit exceeded), **Then** zero `5xx` incidents are opened.
3. **Given** a brief transient `5xx` incident has opened on a low-traffic service, **When** subsequent periods record zero `5xx` responses (including when the service scales back to zero with no incoming traffic), **Then** the incident auto-closes cleanly after the configured auto-close window.

---

### User Story 3 - Cloud Scheduler Failed Execution Alerting (Priority: P1)

As the SpawnOps operator, I want to be alerted whenever either scheduled production job (`collector-go-collect` or `n8n-dispatch-alerts`) fails an execution (non-2xx response, attempt timeout, or invocation/authentication failure), without false alarms during idle periods between 6-hourly runs or while a job is intentionally paused, so that broken collection or alert-dispatch cycles never go unnoticed.

**Why this priority**: Both `collector-go-collect` (`0 */6 * * *`) and `n8n-dispatch-alerts` (`15 */6 * * *`) intentionally run with zero automatic retries. If an execution fails, no work happens until the next 6-hour window, making immediate failure visibility essential.

**Independent Test**: Can be fully tested by provisioning the scheduler failure alert policy via Infrastructure as Code, verifying that normal 6-hour idle gaps and a declaratively paused `n8n-dispatch-alerts` job trigger zero incidents, and verifying that a failed scheduler execution opens an incident naming the specific job.

**Acceptance Scenarios**:

1. **Given** both scheduled jobs are monitored, **When** either `collector-go-collect` or `n8n-dispatch-alerts` records a failed execution attempt (non-2xx target response, timeout exceeding attempt deadline, or OIDC/IAM invocation error), **Then** an incident opens identifying the failing job and notifies the operator with triage steps.
2. **Given** normal 6-hourly scheduling (`0 */6 * * *` and `15 */6 * * *`), **When** nearly 6 hours elapse with zero scheduler executions between runs, **Then** zero false-positive incidents are triggered by the absence of data.
3. **Given** `n8n-dispatch-alerts` is intentionally paused declaratively (`n8n_dispatch_paused = true`) for FinOps or maintenance, **When** scheduled windows pass without running the job, **Then** zero false-positive incidents are triggered.

---

### User Story 4 - Unified Production Operations Dashboard (Priority: P2)

As the SpawnOps operator, I want a single declarative cloud operations dashboard showing the health of the Pub/Sub ingestion pipeline and DLQ, all three Cloud Run services (requests, errors, latency, scale-to-zero instance counts, and resource utilization), and both Cloud Scheduler jobs, so that I can assess system health and investigate incidents from one view in seconds.

**Why this priority**: Alerts notify the operator *that* something failed; a unified dashboard lets the operator immediately inspect *what* happened across upstream and downstream components (e.g., whether a scheduler failure coincided with a `5xx` spike, cold-start latency, memory pressure, or DLQ growth) without crafting ad-hoc queries.

**Independent Test**: Can be fully tested by provisioning the dashboard via Infrastructure as Code, opening it in the cloud console, and verifying that every panel renders live data (or clean zero/empty states when idle) across the DLQ, ingestion topic/subscription, all three Cloud Run services, and both Cloud Scheduler jobs.

**Acceptance Scenarios**:

1. **Given** the monitoring dashboard is provisioned via Infrastructure as Code, **When** the operator opens the dashboard in the cloud console, **Then** all four operational views (Pub/Sub & DLQ health, Cloud Run request & `5xx` error health, Cloud Run latency/scaling/resource utilization, and Cloud Scheduler execution outcomes) are visible on a single page with clear panel titles and units.
2. **Given** all three Cloud Run services operate in scale-to-zero mode, **When** the operator inspects the dashboard during idle and active 6-hourly cycles, **Then** the scaling chart visually confirms instances return to `0` when idle and shows bounded bursts during collection, dispatch, or interactive Telegram traffic.
3. **Given** a `5xx` alert, DLQ alert, or scheduler alert fires, **When** the operator opens the dashboard during triage, **Then** the failing service, job, or subscription is distinguishable at a glance without editing filters manually.

---

### User Story 5 - Declarative IaC, Zero-Cost Guardrails, Automated Verification & Bilingual Runbooks (Priority: P3)

As a SpawnOps maintainer, I want all monitoring resources declared as Infrastructure as Code with zero marginal cloud cost, strict privacy for personal notification addresses in the public repository, preserved least-privilege IAM, automated CI tests and security checks, and bilingual EN/PT-BR operational documentation, so that observability stays reproducible, secure, and strictly within the `< US$ 10/month` budget.

**Why this priority**: Maintaining SpawnOps's FinOps ceiling, public-repository security hygiene, and bilingual documentation parity ensures monitoring never introduces unexpected bills, leaked PII/secrets, or manual console drift.

**Independent Test**: Can be fully tested by running IaC formatting, validation, unit tests, IaC security scans, and secret scans in CI with zero errors (both with and without a personal notification email configured), verifying zero billable custom/log-based metrics or extra IAM roles on `sa-github-deploy`, and confirming EN/PT-BR documentation parity.

**Acceptance Scenarios**:

1. **Given** the monitoring Infrastructure as Code is checked into the public repository, **When** CI executes IaC formatting, validation, unit tests, IaC security scanning, and secret scanning without any personal email or private `.auto.tfvars` file present, **Then** every gate passes with zero errors and zero hardcoded personal emails or secrets.
2. **Given** the operator configures their notification email in a gitignored `.auto.tfvars` file and applies the Infrastructure as Code using operator credentials, **When** production monitoring runs for a full month, **Then** marginal monitoring spend is **US$ 0.00/month** and total SpawnOps spend stays strictly below **US$ 10.00/month**.
3. **Given** an operator onboarding or responding to an alert, **When** they consult the bilingual deployment and architecture documentation, **Then** monitoring bootstrap, notification email configuration, dashboard access, and triage runbooks for DLQ, `5xx`, and Cloud Scheduler alerts are documented in parity in both English and Brazilian Portuguese.

---

### Edge Cases

- **Sparse 6-hourly traffic and scale-to-zero gaps**: Because `collector-go` and `n8n` run only every 6 hours (plus sporadic interactive commands), metric time series frequently have no data points for hours at a time. Alert policies MUST NOT open false incidents on absent data.
- **Intentionally paused Cloud Scheduler job**: Setting `n8n_dispatch_paused = true` halts `n8n-dispatch-alerts` cleanly; the scheduler alert MUST only fire on recorded failed executions, never on zero executions.
- **Persistent DLQ backlog without alert storms**: Once a message lands in `raw-game-prices-dlq-pull`, it remains unacknowledged for up to 7 days until drained. The alert policy MUST open a single incident rather than repeatedly emailing on every evaluation interval, and auto-resolve once unacknowledged messages return to zero.
- **Expected 4xx responses under public exposure**: Both `analytics-py` and `n8n` are publicly reachable (`allUsers`) and enforce authentication/rate-limiting in-app or in-workflow. Unauthorized probes (`401`/`403`), unknown paths (`404`), single-flight collection overlap (`409`), and rate-limited callers (`429`) MUST NOT trigger the `5xx` alert.
- **Isolated transient 5xx on scale-to-zero services**: Occasional transient errors (such as a single idle-instance database pool timeout on `n8n` where the next run succeeds) must still be observable and auto-close cleanly after the error stops without leaving stale open incidents indefinitely; alert thresholds/windows MUST remain configurable via IaC variables to tune sensitivity if needed.
- **Missing notification email in CI / non-interactive plans**: Because personal email addresses must not be committed to the public repository, running IaC validation/plan without an operator email configured MUST succeed gracefully (omitting email channel creation rather than failing or using a fake committed email).
- **Accidental notification channel deletion or drift**: Re-running IaC apply without unintended configuration drift must keep alert policies bound to the active notification channel(s), and invalid email inputs MUST be rejected early by variable validation.
- **FinOps cost creep**: Introducing billable custom metrics, billable log-based metrics, paid uptime/synthetic checks, or always-on monitoring containers could silently breach the `< US$ 10/month` ceiling; all alerting and dashboard charts MUST be restricted to non-chargeable GCP platform metrics.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Infrastructure as Code MUST declaratively manage the complete monitoring stack—required cloud monitoring service API enablement, alert policies, notification channel configuration, and the operations dashboard—with zero manual console provisioning (Constitution Principle III).
- **FR-002**: Infrastructure as Code MUST declare a **Pub/Sub DLQ alert policy** monitoring `raw-game-prices-dlq-pull` that opens an incident whenever unacknowledged dead-lettered messages are `>= 1`, avoids repeated alert storms while a backlog awaits operator triage, includes runbook documentation for inspecting and draining dead-lettered events, and auto-resolves once the backlog returns to `0` (or after a bounded auto-close period).
- **FR-003**: Infrastructure as Code MUST declare a **Cloud Run `5xx` alert policy** covering all three production services (`collector-go`, `analytics-py`, and `n8n`) that opens an incident whenever server-side `5xx` responses reach or exceed the configured threshold (default `>= 1` within the evaluation window), attributes each incident to the specific failing service, excludes all `2xx`, `3xx`, and `4xx` responses, and auto-closes cleanly when `5xx` responses cease.
- **FR-004**: Infrastructure as Code MUST declare a **Cloud Scheduler failure alert policy** covering both production jobs (`collector-go-collect` and `n8n-dispatch-alerts`) that opens an incident whenever any job execution completes with a failure/non-OK status, identifies the failing job name, and emits zero false positives during idle intervals between 6-hourly runs or while `n8n-dispatch-alerts` is declaratively paused (`n8n_dispatch_paused = true`).
- **FR-005**: Infrastructure as Code MUST support an **operator email notification channel** configured via an optional, validated input variable (default `null`, supplied in a gitignored `.auto.tfvars` file so no personal email is ever committed to the public repository) and MUST allow attaching optional pre-existing notification channel identifiers without storing webhook URLs, tokens, or secrets in repository files or IaC state (Constitution Principle IV).
- **FR-006**: Every alert policy MUST embed concise, actionable **incident documentation** (probable causes, structured JSON log correlation using `trace_id` and `event_id`, and safe remediation steps) and configure bounded auto-close and notification rate-limiting settings to prevent alert fatigue.
- **FR-007**: Infrastructure as Code MUST declare a **single unified production operations dashboard** displaying four coherent operational views across all production components:
  1. **Pub/Sub Ingestion & DLQ**: `raw-game-prices-dlq-pull` unacknowledged message count, `raw-game-prices` publish throughput, and `raw-game-prices-analytics-push` delivery/backlog status.
  2. **Cloud Run Requests & Server Errors**: Request rate and response class breakdown (`2xx`, `4xx`, `5xx`) and dedicated `5xx` error tracking per service (`collector-go`, `analytics-py`, `n8n`).
  3. **Cloud Run Latency, Scaling & Utilization**: Request latency percentiles, active container instance counts (confirming scale-to-zero behavior), and CPU/memory utilization across `collector-go`, `analytics-py`, and `n8n`.
  4. **Cloud Scheduler Execution Health**: Execution counts grouped by outcome (success vs. failure) for `collector-go-collect` and `n8n-dispatch-alerts`.
- **FR-008**: All alert policies, notification channels, and dashboard panels MUST use exclusively non-chargeable GCP-managed platform metrics and free email notifications, prohibiting billable custom metrics, billable log-based metrics, paid synthetic checks, and always-on observability compute, so marginal monitoring cost is **US$ 0.00/month** and total SpawnOps spend stays strictly below **US$ 10.00/month** (Constitution Principle III).
- **FR-009**: Monitoring resources MUST follow existing least-privilege IAM boundaries: applied via the operator's credentials, granting **zero** Cloud Monitoring administrative or notification-channel write roles to `sa-github-deploy` or any runtime service account (`sa-collector`, `sa-analytics`, `sa-n8n`, `sa-scheduler`, `sa-pubsub-push`) (Constitution Principle IV).
- **FR-010**: Monitoring alert filters and dashboard definitions MUST reference the production service names, Pub/Sub topic/subscription names, and Cloud Scheduler job names dynamically from existing IaC outputs rather than duplicating unvalidated hardcoded identifiers.
- **FR-011**: Automated IaC tests MUST validate alert policy configuration, threshold and email input validation rules, optional notification channel behavior (email set vs. `null`), and dashboard structure validity; all CI quality and security gates (formatting, validation, unit tests, IaC security scan, and secret scan) MUST pass with zero errors (Constitution Principle V).
- **FR-012**: Bilingual repository documentation (`README.md`/`README.pt-BR.md`, `docs/architecture.md`/`docs/architecture.pt-BR.md`, `docs/deployment.md`/`docs/deployment.pt-BR.md`) MUST be updated with EN/PT-BR content parity covering monitoring setup, gitignored operator email configuration, dashboard access, and triage procedures for DLQ, `5xx`, and Cloud Scheduler alerts (Constitution Principles V & VI).

### Key Entities *(include if feature involves data)*

- **Alert Policy**: Declarative incident detection rule bound to a specific failure class (Pub/Sub DLQ backlog, Cloud Run `5xx` server errors, or Cloud Scheduler failed executions) with evaluation window, threshold, auto-close duration, notification channel bindings, and embedded operator triage documentation.
- **Notification Channel**: Operator delivery target (free email channel supplied via gitignored configuration, plus optional pre-existing channel IDs) that routes opened and resolved incidents without embedding secrets or PII in source control.
- **Operations Dashboard**: Single declarative observability layout organizing Pub/Sub/DLQ, Cloud Run (`collector-go`, `analytics-py`, `n8n`), and Cloud Scheduler (`collector-go-collect`, `n8n-dispatch-alerts`) telemetry into unified panels for rapid triage and FinOps scale-to-zero verification.
- **Monitored Production Targets**: The live SpawnOps resource identifiers wired dynamically from existing infrastructure outputs (`raw-game-prices`, `raw-game-prices-analytics-push`, `raw-game-prices-dlq`, `raw-game-prices-dlq-pull`, `collector-go`, `analytics-py`, `n8n`, `collector-go-collect`, and `n8n-dispatch-alerts`).

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Marginal monthly cost of all provisioned alerting policies, notification delivery, and the operations dashboard is **US$ 0.00/month**, keeping total SpawnOps production spend strictly below **US$ 10.00/month**.
- **SC-002**: Within **10 minutes** of a dead-lettered message entering the DLQ, a `5xx` error occurring on any production service, or a scheduled job execution failing, the operator receives a single actionable alert identifying the exact affected resource and triage steps.
- **SC-003**: **0%** of normal 6-hourly idle gaps, intentionally paused scheduler windows, or expected `4xx` client/auth/rate-limit rejections trigger false-positive incidents over a 30-day operating period.
- **SC-004**: **100%** of core operational signals (DLQ backlog, ingestion flow, per-service requests/`5xx`/latency/scaling/utilization for all 3 services, and execution outcomes for both scheduled jobs) are visible from a single console dashboard in under **30 seconds** without running manual CLI queries.
- **SC-005**: **0** personal email addresses, static credentials, or webhook secrets appear in committed repository files or CI logs, and **0** new monitoring write permissions are granted to runtime or CI/CD service accounts.
- **SC-006**: **100%** of automated CI verification gates (IaC formatting, validation, unit tests, IaC security scanning, and secret scanning) pass with zero errors, and EN/PT-BR documentation maintains full content parity.

## Assumptions

- **Notification channel default**: Email via Cloud Monitoring's native free email notification channel is the default delivery mechanism because it costs **US$ 0.00/month**, works independently of `n8n` (so alerts still arrive even if `n8n`, Discord, or Telegram is the failing component), and avoids storing webhook URLs or bot tokens in Terraform state (Constitution Principle IV). An optional list of pre-existing notification channel IDs can also be passed if the operator later adds another channel out-of-band.
- **Application boundary**: This feature is strictly Infrastructure as Code and documentation (`infra/terraform/` and `docs/` / `README*.md`); it requires zero code changes to `services/collector-go/`, `services/analytics-py/`, or `workflows/n8n/` because GCP automatically exports platform metrics for Cloud Run, Cloud Pub/Sub, and Cloud Scheduler.
- **Operator-applied monitoring IaC**: Consistent with `budget.tf` and `n8n`, Terraform changes for monitoring are applied by the operator using their own GCP credentials (ADC), not by `sa-github-deploy` in GitHub Actions.
- **Existing log correlation**: All services already emit structured JSON logs with `trace_id` and `event_id` (Constitution Principle V), so alert runbooks can direct operators straight to Cloud Logging filters without adding log-based metrics or modifying application logging.
- **Budget alerts remain separate**: The existing monthly GCP billing budget (`budget.tf`) already notifies Billing Account Administrators at 50%, 90%, and 100% spend thresholds and remains unchanged by this feature.
- **Alerting on application-internal delivery dead letters (Neon PostgreSQL) is out of scope**: This feature monitors GCP platform signals (Pub/Sub DLQ, Cloud Run `5xx`, Cloud Scheduler failures); querying Neon PostgreSQL for application-level Discord/Telegram `dead_letter` rows is outside the scope of zero-cost GCP platform monitoring.

## Constitution Compliance Check

Explicit verification against **SpawnOps Constitution v1.2.0** (Principles I–VI):

- **Principle I (Polyglot Architecture & Asynchronous Decoupling)**: Compliant. Zero changes to Go/Python/n8n runtime boundaries or synchronous/asynchronous communication paths; monitoring observes existing Pub/Sub, Cloud Run, and Cloud Scheduler telemetry passively.
- **Principle II (Data Contract & Financial Integrity)**: Compliant. No monetary values, currency conversions, floating-point prices, or event schemas are altered; DLQ alerting strengthens detection of price-event delivery failures without affecting `event_id` idempotency.
- **Principle III (FinOps & Cloud-Native Serverless on GCP)**: Compliant. 100% declarative Terraform IaC under `infra/terraform/`; zero manual click-ops; exclusively non-chargeable GCP platform metrics and free email notifications (**US$ 0.00/month** marginal cost, preserving `< US$ 10.00/month` total budget and `min-instances=0`).
- **Principle IV (Security & DevSecOps)**: Compliant. Zero static credentials, webhook URLs, or personal emails in source control or IaC state; operator email supplied exclusively via gitignored `.auto.tfvars`; least-privilege IAM preserved (`sa-github-deploy` and runtime SAs receive zero monitoring write roles).
- **Principle V (Quality, Observability & Maintainability)**: Compliant. Enhances production observability with alerts + dashboard linked to existing `trace_id`/`event_id` structured JSON logs; requires automated Terraform unit tests, `terraform fmt -check`, `terraform validate`, `Trivy`, and `gitleaks` CI gates; maintains Apache 2.0 and bilingual docs.
- **Principle VI (Code & Communication Language)**: Compliant. This specification and all resulting technical artifacts (plan, tasks, Terraform code, tests, commits) are strictly in English; root and operations docs maintain EN/PT-BR parity; developer chat remains in PT-BR.
