<!--
Sync Impact Report
- Version change: 1.2.0 → 1.2.1
- Modified principles:
  - I. Polyglot Architecture & Asynchronous Decoupling (updated SQLAlchemy minimum version floor from 2.0 to 2.1+ to align with validated production runtime 2.1.9, match the Go 1.23+ / Python 3.12+ floor convention, and enable migration from deprecated Select.distinct(*expr) to sqlalchemy.dialects.postgresql.distinct_on)
- Modified sections:
  - Technology Stack & Repository Boundaries (updated async SQLAlchemy 2.0 to async SQLAlchemy 2.1+ under services/analytics-py/)
- Added sections: None
- Removed sections: None
- Impact: None on running services, database schema, data integrity, or Terraform state (analytics-py already runs SQLAlchemy 2.1.9 in production since PR #8)
- Follow-up TODOs:
  - Builder follow-up PR to set sqlalchemy[asyncio]>=2.1,<2.2 in services/analytics-py/pyproject.toml, replace the 2 deprecated Select.distinct(col) calls with sqlalchemy.dialects.postgresql.distinct_on, and update Builder-owned docs/docstrings (CLAUDE.md, docs/architecture*.md, and 3 docstrings). Historical specs 001 and 002 remain unchanged as point-in-time records.
-->

# SpawnOps Constitution

## Core Principles

### I. Polyglot Architecture & Asynchronous Decoupling (NON-NEGOTIABLE)

SpawnOps MUST enforce strict language, runtime, and communication boundaries across its monorepo so that each workload runs on the runtime best suited to its operational profile without tight coupling:

- **Concurrent HTTP Collection & Search (Go 1.23+)**: All external HTTP scraping, scheduled price collection, and on-demand multi-store catalog search MUST be implemented exclusively in Go 1.23+ under `services/collector-go/`. Collectors MUST use bounded worker pools, per-domain rate limiters, per-host timeouts, and exponential backoff with jitter for transient failures.
- **Analytical Domain, Persistence & REST API (Python 3.12+)**: All analytical domain logic, relational persistence, database schema migrations, comparison caching, and public/internal REST APIs MUST be implemented exclusively in Python 3.12+ under `services/analytics-py/` using FastAPI, Pydantic v2, asynchronous SQLAlchemy 2.1+, and Alembic.
- **Asynchronous Event-Driven Ingestion & Bounded Synchronous Search Exception**:
  - All scheduled price collection, price-snapshot ingestion, and alert-triggering communication between `services/collector-go/` and `services/analytics-py/` MUST occur exclusively asynchronously through Google Cloud Pub/Sub using the `raw-game-prices` topic paired with the `raw-game-prices-dlq` dead-letter topic.
  - `collector-go` MUST NEVER call `analytics-py` synchronously over HTTP.
  - **Narrow Read-Only Search Exception**: `analytics-py` MAY issue a bounded, read-only synchronous HTTP query to `collector-go` (`GET /internal/v1/search`) exclusively on cache miss for on-demand multi-store price comparison, provided all of the following guardrails are enforced: (1) authenticated service-to-service Cloud Run IAM/OIDC invocation (`roles/run.invoker`), (2) strict per-storefront timeout (<= 4 seconds) with graceful partial-result degradation on timeout or rate throttling, (3) short-TTL comparison caching (20 minutes) paired with per-caller rate limiting on the public comparison surface, and (4) zero state mutation or Pub/Sub ingestion side effects during search. All other direct synchronous HTTP coupling between `collector-go` and `analytics-py` remains strictly PROHIBITED.
- **Decoupled Triggers, Orchestration & Notifications**: Periodic collection triggers MUST be managed by GCP Cloud Scheduler, while multi-step alert orchestration, outbound user notifications (Discord and Telegram), and owner-restricted interactive Telegram command workflows MUST be decoupled into n8n workflows versioned as declarative JSON files under `workflows/n8n/`.

**Rationale**: Isolating high-concurrency I/O in Go, rich domain modeling and schema evolution in Python, and event buffering in Pub/Sub prevents cascading failures and enables independent scaling. Allowing a single, strictly bounded, IAM-authenticated read-only search path on comparison cache miss delivers low-latency interactive multi-store comparison without compromising the asynchronous durability of scheduled price ingestion or alert pipelines.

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
- **Authenticated Internal Endpoints & Strict Validation**: Internal Cloud Run endpoints receiving Pub/Sub Push deliveries MUST validate Google-signed OIDC tokens (verifying signature, issuer, audience, and authorized service account). Internal Cloud Run endpoints invoked service-to-service (including `collector-go` collection and on-demand search endpoints) MUST require Cloud Run IAM / Google-signed OIDC authentication (`roles/run.invoker`). Public endpoints capable of triggering live upstream storefront lookups MUST enforce per-caller rate limiting alongside short-TTL caching. All incoming payloads and business rules MUST be enforced via strict schema validation before any state mutation.

**Rationale**: Keyless WIF authentication, OIDC/IAM-verified internal endpoints, and per-caller rate limiting eliminate long-lived credential leakage vectors, prevent unauthorized event injection, and protect upstream storefronts and serverless quotas from abuse.

### V. Quality, Observability & Maintainability (NON-NEGOTIABLE)

Every change MUST meet automated verification, observability, licensing, and documentation standards prior to merge:

- **Mandatory TDD & Automated Coverage**: Test-Driven Development (TDD) is mandatory for every new feature and bug fix. Go services MUST pass `go test -race ./...`, and Python services MUST pass `pytest` with a minimum test coverage of 85%.
- **Mandatory Static & Security Gates**: Before any commit or merge, all static analysis and security gates MUST pass with zero errors: `go vet` and `golangci-lint` for Go; `Ruff` and `mypy --strict` for Python; and `govulncheck ./...`, `pip-audit`, `gitleaks`, and `Trivy` in CI pipelines.
- **Structured JSON Logging & Correlation**: All services MUST emit structured JSON logs (`log/slog` in Go and `structlog` in Python) and MUST propagate both `trace_id` and `event_id` on every log entry across service boundaries.
- **Open-Source Licensing & Bilingual Documentation**: The repository MUST be licensed under the Apache License 2.0, and user-facing and architectural documentation MUST be maintained bilingually in Portuguese (PT-BR) and English (EN).

**Rationale**: Automated race detection, strict static typing, language-specific and supply-chain vulnerability scanning, and end-to-end correlated JSON logs catch defects early and make asynchronous distributed flows debuggable in production.

### VI. Code & Communication Language (NON-NEGOTIABLE)

SpawnOps MUST maintain strict linguistic consistency across technical artifacts, public documentation, and developer collaboration:

- **English-Only Technical Artifacts**: All source code (Go, Python, Terraform, SQL, YAML), identifiers, inline comments, docstrings, test messages, structured log messages, git commit messages, and Spec Kit artifacts (`constitution.md`, `spec.md`, `plan.md`, `tasks.md`) MUST be written strictly in English.
- **Bilingual Root Public Documentation**: Root public documentation MUST maintain `README.md` in English (EN) and `README.pt-BR.md` in Brazilian Portuguese (PT-BR) with content parity.
- **Brazilian Portuguese Developer Interaction**: All conversational interactions, explanations, clarifications, and reviews conducted in chat with the developer MUST be in Brazilian Portuguese (PT-BR).

**Rationale**: Standardizing all technical artifacts in English maximizes global open-source accessibility and tooling compatibility, while bilingual root documentation and PT-BR developer communication preserve clarity and ergonomics for the primary maintainer.

## Technology Stack & Repository Boundaries

The SpawnOps monorepo MUST adhere to the following canonical layout and stack constraints:

- `services/collector-go/`: Go 1.23+ concurrent HTTP collector and search service (worker pools, per-domain rate limiting, exponential backoff, `log/slog` JSON logs, Pub/Sub publisher, IAM/OIDC-authenticated read-only on-demand multi-store search).
- `services/analytics-py/`: Python 3.12+ analytics domain and REST API (FastAPI, Pydantic v2, async SQLAlchemy 2.1+, Alembic migrations, serverless PostgreSQL such as Neon, `structlog` JSON logs, OIDC-protected Pub/Sub Push consumer, short-TTL comparison cache).
- `workflows/n8n/`: Declarative n8n workflow JSON definitions for multi-step alert orchestration, outbound Discord/Telegram notifications, and owner-restricted interactive Telegram commands.
- `infra/terraform/`: Terraform modules and environment configurations for all GCP serverless resources (Cloud Run `min-instances=0`, Cloud Scheduler for periodic collection triggers, Pub/Sub `raw-game-prices` + `raw-game-prices-dlq`, Artifact Registry retention policies, Secret Manager, WIF, and least-privilege IAM).
- **Licensing & Docs**: Root `LICENSE` MUST contain Apache 2.0; root public documentation MUST maintain `README.md` (EN) and `README.pt-BR.md` (PT-BR) in parity.

## Development Workflow & Quality Gates

All feature development, pull requests, and CI pipelines MUST enforce the following gates:

1. **Test-First Implementation**: Write failing unit/integration tests covering the contract and edge cases (including integer-cent arithmetic, ISO 4217 currency isolation, and `event_id` idempotency) before implementing production code.
2. **Local Pre-Commit Verification**:
   - Go (`services/collector-go/`): `go vet ./...`, `golangci-lint run`, and `go test -race ./...`.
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

**Version**: 1.2.1 | **Ratified**: 2026-11-22 | **Last Amended**: 2026-12-29
