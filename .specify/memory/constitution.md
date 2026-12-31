<!--
Sync Impact Report
- Version change: 1.2.1 → 2.0.0
- Rationale: Production telemetry (2026-12-28 to 2026-12-31) established that n8n Cloud Run cold starts take a median of 105.5 s (n=25, range 41.6–127.3 s; gen1 74.8 s, gen2 66.3 s with >160 s spikes), structurally breaching Feature 003 SC-002 (interactive `/price` reply within 30 s from zero instances) and exceeding Telegram's ~60 s webhook retry window. By contrast, Go (`collector-go`) cold-starts in a median of 1.3 s (max 5.8 s) and `/api/v1/prices/compare` answers in a median of 2.7 s (max 13.4 s). Moving interactive Telegram commands into a dedicated Go Cloud Run service (`services/telegram-bot-go/`) achieves ~5–20 s cold-start replies while keeping n8n focused exclusively on asynchronous 6-hourly alert dispatching (`deal-alert-dispatcher.json`).
- Modified principles:
  - I. Polyglot Architecture & Asynchronous Decoupling (MAJOR: moved owner-restricted interactive Telegram command workflows out of n8n into a dedicated Go service `services/telegram-bot-go/`; authorized bounded synchronous HTTP calls from `telegram-bot-go` to `analytics-py` public/operator REST endpoints `GET /api/v1/prices/compare` and `POST /api/v1/catalog/watch` while keeping `collector-go` -> `analytics-py` synchronous HTTP strictly prohibited)
  - IV. Security & DevSecOps (specified two-layer defense-in-depth authentication and fail-closed startup validation for `services/telegram-bot-go/` public webhook)
  - V. Quality, Observability & Maintainability (explicitly codified the 85% Go statement coverage floor alongside Python across all Go service modules)
- Modified sections:
  - Technology Stack & Repository Boundaries (added `services/telegram-bot-go/`; narrowed `workflows/n8n/` to alert orchestration and outbound notifications)
  - Development Workflow & Quality Gates (updated Go verification commands to cover both `services/collector-go/` and `services/telegram-bot-go/` with >= 85% coverage)
- Added sections: None
- Removed sections: None
- Impact on existing services & Terraform state:
  - No breaking change to `collector-go`, `analytics-py`, Pub/Sub topology, or Neon database schema.
  - Adds a new scale-to-zero Cloud Run service (`telegram-bot-go`), service account (`sa-telegram-bot`), and 2 Secret Manager secrets (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, ~US$ 0.06/month above the 6 free active versions) in `infra/terraform/`.
  - `workflows/n8n/telegram-command-bot.json` is retired from the repository in Feature 005; production cutover and instant rollback happen via Telegram Bot API `setWebhook`.
- Migration steps:
  - Dedicated amendment PR updating `.specify/memory/constitution.md` and `GEMINI.md`.
  - Feature 005 (`005-telegram-bot-go`) implements `services/telegram-bot-go/`, Terraform resources, CI/CodeQL/Dependabot/`deploy.yml` updates, removes `workflows/n8n/telegram-command-bot.json`, updates bilingual docs, and cuts over production via `setWebhook` (deactivating the legacy n8n bot workflow and deleting `spawnops_telegram_dedup` only after live verification).
-->

# SpawnOps Constitution

## Core Principles

### I. Polyglot Architecture & Asynchronous Decoupling (NON-NEGOTIABLE)

SpawnOps MUST enforce strict language, runtime, and communication boundaries across its monorepo so that each workload runs on the runtime best suited to its operational profile without tight coupling:

- **Concurrent HTTP Collection & Search (Go 1.23+)**: All external HTTP scraping, scheduled price collection, and on-demand multi-store catalog search MUST be implemented exclusively in Go 1.23+ under `services/collector-go/`. Collectors MUST use bounded worker pools, per-domain rate limiters, per-host timeouts, and exponential backoff with jitter for transient failures.
- **Interactive Telegram Command Bot (Go 1.23+)**: All owner-restricted interactive Telegram command webhook handling (`/price`, `/preco`, `/watch`) MUST be implemented in Go 1.23+ under `services/telegram-bot-go/` as an independent Go module (never a root `go.mod`). The bot service MUST remain stateless across cold starts (aside from bounded in-memory deduplication), MUST NOT scrape external storefronts directly, and MUST NOT access PostgreSQL, Cloud Pub/Sub, or Cloud Storage directly.
- **Analytical Domain, Persistence & REST API (Python 3.12+)**: All analytical domain logic, relational persistence, database schema migrations, comparison caching, and public/internal REST APIs MUST be implemented exclusively in Python 3.12+ under `services/analytics-py/` using FastAPI, Pydantic v2, asynchronous SQLAlchemy 2.1+, and Alembic.
- **Asynchronous Event-Driven Ingestion & Bounded Synchronous Exceptions**:
  - All scheduled price collection, price-snapshot ingestion, and alert-triggering communication between `services/collector-go/` and `services/analytics-py/` MUST occur exclusively asynchronously through Google Cloud Pub/Sub using the `raw-game-prices` topic paired with the `raw-game-prices-dlq` dead-letter topic.
  - `collector-go` MUST NEVER call `analytics-py` synchronously over HTTP.
  - **Narrow Read-Only Search Exception (`analytics-py` → `collector-go`)**: `analytics-py` MAY issue a bounded, read-only synchronous HTTP query to `collector-go` (`GET /internal/v1/search`) exclusively on cache miss for on-demand multi-store price comparison, provided all of the following guardrails are enforced: (1) authenticated service-to-service Cloud Run IAM/OIDC invocation (`roles/run.invoker`), (2) strict per-storefront timeout (<= 4 seconds) with graceful partial-result degradation on timeout or rate throttling, (3) short-TTL comparison caching (20 minutes) paired with per-caller rate limiting on the public comparison surface, and (4) zero state mutation or Pub/Sub ingestion side effects during search. All other direct synchronous HTTP coupling between `collector-go` and `analytics-py` remains strictly PROHIBITED.
  - **Interactive Bot API Exception (`telegram-bot-go` → `analytics-py`)**: `services/telegram-bot-go/` MAY issue bounded synchronous HTTP requests exclusively to the documented REST API surface of `services/analytics-py/` (`GET /api/v1/prices/compare` and `POST /api/v1/catalog/watch`), provided all of the following guardrails are enforced: (1) operator writes authenticate via `OPERATOR_API_TOKEN` retrieved from GCP Secret Manager, (2) strict per-request HTTP timeouts keep end-to-end interactive latency within the 30-second cold-start SLA with sanitized user-facing errors and zero internal retries, (3) public rate limiting on `/api/v1/prices/compare` remains enforced without bypass, and (4) `telegram-bot-go` NEVER calls `collector-go`, external storefronts, PostgreSQL, Pub/Sub, or GCS directly.
- **Decoupled Triggers, Orchestration & Notifications**: Periodic collection and alert-dispatch triggers MUST be managed by GCP Cloud Scheduler, while multi-step alert orchestration and outbound user notifications (Discord and Telegram) MUST be decoupled into n8n workflows versioned as declarative JSON files under `workflows/n8n/`.

**Rationale**: Isolating high-concurrency storefront I/O in `collector-go`, low-latency scale-to-zero interactive Telegram webhook handling in `telegram-bot-go`, rich analytical domain modeling and schema evolution in `analytics-py`, event buffering in Pub/Sub, and 6-hourly multi-channel alert dispatch in `n8n` matches each workload to the runtime that satisfies its latency and cost constraints without compromising asynchronous ingestion durability.

### II. Data Contract & Financial Integrity (NON-NEGOTIABLE)

All price ingestion, storage, and analytical processing MUST guarantee exact financial arithmetic and idempotent event handling:

- **Integer-Only Monetary Representation & Currency Isolation**: All monetary values MUST be stored, processed, and transmitted exclusively as integer minor units (cents), using explicit fields `base_price_cents` and `final_price_cents`, paired with a mandatory ISO 4217 `currency` field (e.g., `BRL`, `USD`). Using floating-point types (`float`, `float32`, `float64`, `DOUBLE PRECISION`) for prices is strictly PROHIBITED across Go structs, Pub/Sub JSON payloads, Pydantic schemas, SQLAlchemy models, and PostgreSQL columns. Cross-currency price comparisons or aggregations without explicit isolation by `currency` are strictly PROHIBITED.
- **End-to-End Idempotency**: Every collected price event MUST carry a globally unique `event_id` (UUID v4) generated at collection time and enforced via a `UNIQUE` constraint in PostgreSQL. Consumers MUST absorb Google Cloud Pub/Sub at-least-once redeliveries idempotently without duplicating price history records or firing duplicate alerts.

**Rationale**: Floating-point rounding errors and unguarded cross-currency comparisons corrupt discount calculations and historical price analytics, while Pub/Sub at-least-once delivery semantics require database-backed deduplication to preserve accurate analytics and alert hygiene.

### III. FinOps & Cloud-Native Serverless on GCP (NON-NEGOTIABLE)

SpawnOps MUST operate as a cost-disciplined, 100% serverless architecture anchored on Google Cloud Platform:

- **Serverless Scale-to-Zero Design**: All compute and scheduling workloads MUST use scale-to-zero GCP services (Cloud Run with `min-instances=0`, Cloud Scheduler, and Cloud Pub/Sub) paired with an external serverless PostgreSQL tier (such as Neon) rather than always-on Cloud SQL instances. The complete production architecture MUST be designed to operate strictly below US$ 10.00/month. Always-on compute or database instances and non-zero minimum instance counts MUST NOT be introduced without a formal constitutional amendment.
- **Infrastructure as Code (IaC)**: All GCP resources, IAM bindings, Pub/Sub topics/subscriptions, Cloud Run services, Cloud Scheduler jobs, and Secret Manager references MUST be declared as code in Terraform under `infra/terraform/`. Manual click-ops provisioning in production is PROHIBITED.

**Rationale**: Pairing scale-to-zero GCP compute with a serverless PostgreSQL tier and declarative IaC keeps operating costs strictly predictable below budget and ensures every environment is reproducible and auditable.

### IV. Security & DevSecOps (NON-NEGOTIABLE)

Security controls MUST be built into CI/CD, infrastructure, and runtime service boundaries by default:

- **Zero Static Credentials**: Hardcoded credentials, API tokens, and static Service Account JSON keys are strictly PROHIBITED in source code, configuration files, containers, and CI secrets. CI/CD authentication to GCP MUST use GitHub Actions with Workload Identity Federation (WIF), and runtime secrets MUST be retrieved exclusively from GCP Secret Manager.
- **Authenticated Endpoints & Strict Validation**: Internal Cloud Run endpoints receiving Pub/Sub Push deliveries MUST validate Google-signed OIDC tokens (verifying signature, issuer, audience, and authorized service account). Internal Cloud Run endpoints invoked service-to-service (including `collector-go` collection and on-demand search endpoints) MUST require Cloud Run IAM / Google-signed OIDC authentication (`roles/run.invoker`). Public endpoints capable of triggering live upstream storefront lookups MUST enforce per-caller rate limiting alongside short-TTL caching. Public Telegram webhook endpoints (`services/telegram-bot-go/`) MUST authenticate every request in constant time against Telegram's `X-Telegram-Bot-Api-Secret-Token` header backed by Secret Manager (`TELEGRAM_WEBHOOK_SECRET`), MUST enforce a strict numeric owner chat ID gate before any downstream API call or reply, and MUST fail closed at startup if required credentials or owner configuration are missing or malformed. All incoming payloads and business rules MUST be enforced via strict schema validation before any state mutation.

**Rationale**: Keyless WIF authentication, OIDC/IAM-verified internal endpoints, constant-time webhook secret verification paired with an owner chat gate, and per-caller rate limiting eliminate long-lived credential leakage vectors, prevent unauthorized event injection or command execution, and protect upstream storefronts and serverless quotas from abuse.

### V. Quality, Observability & Maintainability (NON-NEGOTIABLE)

Every change MUST meet automated verification, observability, licensing, and documentation standards prior to merge:

- **Mandatory TDD & Automated Coverage**: Test-Driven Development (TDD) is mandatory for every new feature and bug fix. Every Go service module (`services/collector-go/` and `services/telegram-bot-go/`) MUST pass `go test -race ./...` with a minimum statement coverage of 85%, and Python services MUST pass `pytest` with a minimum test coverage of 85%.
- **Mandatory Static & Security Gates**: Before any commit or merge, all static analysis and security gates MUST pass with zero errors: `go vet` and `golangci-lint` for every Go module; `Ruff` and `mypy --strict` for Python; and `govulncheck ./...`, `pip-audit`, `gitleaks`, and `Trivy` in CI pipelines.
- **Structured JSON Logging & Correlation**: All services MUST emit structured JSON logs (`log/slog` in Go and `structlog` in Python) and MUST propagate `trace_id` (and `event_id` on price-event flows) across service boundaries without logging secrets, tokens, or raw webhook headers.
- **Open-Source Licensing & Bilingual Documentation**: The repository MUST be licensed under the Apache License 2.0, and user-facing and architectural documentation MUST be maintained bilingually in Portuguese (PT-BR) and English (EN).

**Rationale**: Automated race detection, strict static typing, language-specific and supply-chain vulnerability scanning, and end-to-end correlated JSON logs catch defects early and make distributed flows debuggable in production.

### VI. Code & Communication Language (NON-NEGOTIABLE)

SpawnOps MUST maintain strict linguistic consistency across technical artifacts, public documentation, and developer collaboration:

- **English-Only Technical Artifacts**: All source code (Go, Python, Terraform, SQL, YAML), identifiers, inline comments, docstrings, test messages, structured log messages, git commit messages, and Spec Kit artifacts (`constitution.md`, `spec.md`, `plan.md`, `tasks.md`) MUST be written strictly in English.
- **Bilingual Root Public Documentation**: Root public documentation MUST maintain `README.md` in English (EN) and `README.pt-BR.md` in Brazilian Portuguese (PT-BR) with content parity.
- **Brazilian Portuguese Developer Interaction**: All conversational interactions, explanations, clarifications, and reviews conducted in chat with the developer MUST be in Brazilian Portuguese (PT-BR).

**Rationale**: Standardizing all technical artifacts in English maximizes global open-source accessibility and tooling compatibility, while bilingual root documentation and PT-BR developer communication preserve clarity and ergonomics for the primary maintainer.

## Technology Stack & Repository Boundaries

The SpawnOps monorepo MUST adhere to the following canonical layout and stack constraints:

- `services/collector-go/`: Go 1.23+ concurrent HTTP collector and search service (worker pools, per-domain rate limiting, exponential backoff, `log/slog` JSON logs, Pub/Sub publisher, IAM/OIDC-authenticated read-only on-demand multi-store search).
- `services/telegram-bot-go/`: Go 1.23+ scale-to-zero interactive Telegram command bot service (independent Go module, constant-time `X-Telegram-Bot-Api-Secret-Token` validation, numeric owner chat ID gate, bounded in-memory `update_id` deduplication, integer-cent HTML-escaped replies, `log/slog` JSON logs, bounded synchronous HTTP client to `analytics-py`).
- `services/analytics-py/`: Python 3.12+ analytics domain and REST API (FastAPI, Pydantic v2, async SQLAlchemy 2.1+, Alembic migrations, serverless PostgreSQL such as Neon, `structlog` JSON logs, OIDC-protected Pub/Sub Push consumer, short-TTL comparison cache).
- `workflows/n8n/`: Declarative n8n workflow JSON definitions for multi-step alert orchestration and outbound Discord/Telegram notifications (`deal-alert-dispatcher.json`).
- `infra/terraform/`: Terraform modules and environment configurations for all GCP serverless resources (Cloud Run `min-instances=0`, Cloud Scheduler for periodic collection and alert-dispatch triggers, Pub/Sub `raw-game-prices` + `raw-game-prices-dlq`, Artifact Registry retention policies, Secret Manager, WIF, Cloud Monitoring, and least-privilege IAM).
- **Licensing & Docs**: Root `LICENSE` MUST contain Apache 2.0; root public documentation MUST maintain `README.md` (EN) and `README.pt-BR.md` (PT-BR) in parity.

## Development Workflow & Quality Gates

All feature development, pull requests, and CI pipelines MUST enforce the following gates:

1. **Test-First Implementation**: Write failing unit/integration tests covering the contract and edge cases (including integer-cent arithmetic, ISO 4217 currency isolation, and `event_id` idempotency) before implementing production code.
2. **Local Pre-Commit Verification**:
   - Go (`services/collector-go/` and `services/telegram-bot-go/`): `go vet ./...`, `golangci-lint run`, and `go test -race ./...` (minimum 85% statement coverage).
   - Python (`services/analytics-py/`): `ruff check .`, `ruff format --check .`, `mypy --strict`, and `pytest --cov --cov-fail-under=85`.
   - Terraform (`infra/terraform/`): `terraform fmt -check` and `terraform validate`.
3. **CI DevSecOps Pipeline (GitHub Actions + WIF)**:
   - Execute all language linters, type checks, and test suites.
   - Execute `govulncheck ./...` for Go vulnerability scanning, `pip-audit` for Python dependency auditing, `gitleaks` for secret detection, and `Trivy` for container/IaC/filesystem vulnerability scanning.
   - Block merges on any failed gate, coverage drop below 85%, or unauthenticated/static-credential introduction.

## Governance

This constitution supersedes all informal practices, ad-hoc scripts, and convenience shortcuts across the SpawnOps repository.

- **Compliance Review**: Every specification, implementation plan, and pull request MUST include an explicit constitution compliance check verifying adherence to Principles I through VI. Any architectural exception MUST be justified in writing and approved before merge.
- **Amendment Procedure**: Modifying or adding a constitutional rule requires a dedicated pull request updating `.specify/memory/constitution.md`, documenting the rationale, impact on existing services or Terraform state, and any required migration steps.
- **Versioning Policy**: The constitution follows Semantic Versioning (`MAJOR.MINOR.PATCH`):
  - `MAJOR`: Backward-incompatible removals or redefinitions of non-negotiable principles or architectural boundaries.
  - `MINOR`: Addition of a new principle/section or material expansion of governance requirements.
  - `PATCH`: Clarifications, wording improvements, or non-semantic refinements.

**Version**: 2.0.0 | **Ratified**: 2026-11-22 | **Last Amended**: 2026-12-31
