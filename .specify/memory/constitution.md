<!--
Sync Impact Report
- Version change: 1.0.0 → 1.1.0
- Modified principles:
  - None (Principles I–V preserved; Compliance Review updated to cover Principles I–VI)
- Added sections:
  - Principle VI. Code & Communication Language (NON-NEGOTIABLE)
- Removed sections: None
- Follow-up TODOs: None
-->

# SpawnOps Constitution

## Core Principles

### I. Polyglot Architecture & Asynchronous Decoupling (NON-NEGOTIABLE)

SpawnOps MUST enforce strict language, runtime, and communication boundaries across its monorepo so that each workload runs on the runtime best suited to its operational profile without tight coupling:

- **Concurrent HTTP Collection (Go 1.23+)**: All external HTTP scraping and price collection MUST be implemented exclusively in Go 1.23+ under `services/collector-go/`. Collectors MUST use bounded worker pools, per-domain rate limiters, and exponential backoff with jitter for transient failures.
- **Analytical Domain, Persistence & REST API (Python 3.12+)**: All analytical domain logic, relational persistence, and public/internal REST APIs MUST be implemented exclusively in Python 3.12+ under `services/analytics-py/` using FastAPI, Pydantic v2, and asynchronous SQLAlchemy 2.0.
- **Asynchronous Event-Driven Messaging**: Communication between `services/collector-go/` and `services/analytics-py/` MUST occur exclusively asynchronously through Google Cloud Pub/Sub using the `raw-game-prices` topic paired with the `raw-game-prices-dlq` dead-letter topic. Direct synchronous HTTP coupling between `collector-go` and `analytics-py` is strictly PROHIBITED.
- **Decoupled Orchestration & Notifications**: Scheduling orchestration and outbound user notifications (Discord and Telegram) MUST be decoupled into n8n workflows versioned as declarative JSON files under `workflows/n8n/`.

**Rationale**: Isolating high-concurrency I/O in Go, rich domain modeling in Python, and event buffering in Pub/Sub prevents cascading failures, enables independent scaling, and keeps external notification channels isolated from core data ingestion.

### II. Data Contract & Financial Integrity (NON-NEGOTIABLE)

All price ingestion, storage, and analytical processing MUST guarantee exact financial arithmetic and idempotent event handling:

- **Integer-Only Monetary Representation**: All monetary values MUST be stored, processed, and transmitted exclusively as integer minor units (cents), using explicit fields `base_price_cents` and `final_price_cents`. Using floating-point types (`float`, `float32`, `float64`, `DOUBLE PRECISION`) for prices is strictly PROHIBITED across Go structs, Pub/Sub JSON payloads, Pydantic schemas, SQLAlchemy models, and PostgreSQL columns.
- **End-to-End Idempotency**: Every collected price event MUST carry a globally unique `event_id` (UUID v4) generated at collection time and enforced via a `UNIQUE` constraint in PostgreSQL. Consumers MUST absorb Google Cloud Pub/Sub at-least-once redeliveries idempotently without duplicating price history records or firing duplicate alerts.

**Rationale**: Floating-point rounding errors corrupt discount calculations and historical price comparisons, while Pub/Sub at-least-once delivery semantics require database-backed deduplication to preserve accurate analytics and alert hygiene.

### III. FinOps & Cloud-Native Serverless on GCP (NON-NEGOTIABLE)

SpawnOps MUST operate as a cost-disciplined, 100% serverless Google Cloud Platform architecture:

- **Serverless Scale-to-Zero Design**: All compute and scheduling workloads MUST use scale-to-zero GCP services (Cloud Run with `min-instances=0`, Cloud Scheduler, and Cloud Pub/Sub). The complete production architecture MUST be designed to operate strictly below US$ 10.00/month. Always-on compute instances or non-zero minimum instance counts MUST NOT be introduced without a formal constitutional amendment.
- **Infrastructure as Code (IaC)**: All GCP resources, IAM bindings, Pub/Sub topics/subscriptions, Cloud Run services, Cloud Scheduler jobs, and Secret Manager references MUST be declared as code in Terraform under `infra/terraform/`. Manual click-ops provisioning in production is PROHIBITED.

**Rationale**: Enforcing scale-to-zero defaults and declarative IaC keeps operating costs predictable and ensures every environment is reproducible and auditable.

### IV. Security & DevSecOps (NON-NEGOTIABLE)

Security controls MUST be built into CI/CD, infrastructure, and runtime service boundaries by default:

- **Zero Static Credentials**: Hardcoded credentials, API tokens, and static Service Account JSON keys are strictly PROHIBITED in source code, configuration files, containers, and CI secrets. CI/CD authentication to GCP MUST use GitHub Actions with Workload Identity Federation (WIF), and runtime secrets MUST be retrieved exclusively from GCP Secret Manager.
- **Authenticated Internal Endpoints & Strict Validation**: Internal Cloud Run endpoints receiving Pub/Sub Push deliveries MUST validate Google-signed OIDC tokens (verifying signature, issuer, audience, and authorized service account). All incoming payloads and business rules MUST be enforced via strict schema validation before any state mutation.

**Rationale**: Keyless WIF authentication and OIDC-verified push subscriptions eliminate long-lived credential leakage vectors and prevent unauthorized event injection into internal analytics endpoints.

### V. Quality, Observability & Maintainability (NON-NEGOTIABLE)

Every change MUST meet automated verification, observability, licensing, and documentation standards prior to merge:

- **Mandatory TDD & Automated Coverage**: Test-Driven Development (TDD) is mandatory for every new feature and bug fix. Go services MUST pass `go test -race ./...`, and Python services MUST pass `pytest` with a minimum test coverage of 85%.
- **Mandatory Static & Security Gates**: Before any commit or merge, all static analysis and security gates MUST pass with zero errors: `go vet` and `golangci-lint` for Go; `Ruff` and `mypy --strict` for Python; and `gitleaks`, `Trivy`, and `pip-audit` in CI pipelines.
- **Structured JSON Logging & Correlation**: All services MUST emit structured JSON logs (`log/slog` in Go and `structlog` in Python) and MUST propagate both `trace_id` and `event_id` on every log entry across service boundaries.
- **Open-Source Licensing & Bilingual Documentation**: The repository MUST be licensed under the Apache License 2.0, and user-facing and architectural documentation MUST be maintained bilingually in Portuguese (PT-BR) and English (EN).

**Rationale**: Automated race detection, strict static typing, vulnerability scanning, and end-to-end correlated JSON logs catch defects early and make asynchronous distributed flows debuggable in production.

### VI. Code & Communication Language (NON-NEGOTIABLE)

SpawnOps MUST maintain strict linguistic consistency across technical artifacts, public documentation, and developer collaboration:

- **English-Only Technical Artifacts**: All source code (Go, Python, Terraform, SQL, YAML), identifiers, inline comments, docstrings, test messages, structured log messages, git commit messages, and Spec Kit artifacts (`constitution.md`, `spec.md`, `plan.md`, `tasks.md`) MUST be written strictly in English.
- **Bilingual Root Public Documentation**: Root public documentation MUST maintain `README.md` in English (EN) and `README.pt-BR.md` in Brazilian Portuguese (PT-BR) with content parity.
- **Brazilian Portuguese Developer Interaction**: All conversational interactions, explanations, clarifications, and reviews conducted in chat with the developer MUST be in Brazilian Portuguese (PT-BR).

**Rationale**: Standardizing all technical artifacts in English maximizes global open-source accessibility and tooling compatibility, while bilingual root documentation and PT-BR developer communication preserve clarity and ergonomics for the primary maintainer.

## Technology Stack & Repository Boundaries

The SpawnOps monorepo MUST adhere to the following canonical layout and stack constraints:

- `services/collector-go/`: Go 1.23+ concurrent HTTP collector (worker pools, per-domain rate limiting, exponential backoff, `log/slog` JSON logs, Pub/Sub publisher).
- `services/analytics-py/`: Python 3.12+ analytics domain and REST API (FastAPI, Pydantic v2, async SQLAlchemy 2.0, PostgreSQL, `structlog` JSON logs, OIDC-protected Pub/Sub Push consumer).
- `workflows/n8n/`: Declarative n8n workflow JSON definitions for scheduling orchestration and Discord/Telegram notifications.
- `infra/terraform/`: Terraform modules and environment configurations for all GCP serverless resources (Cloud Run `min-instances=0`, Cloud Scheduler, Pub/Sub `raw-game-prices` + `raw-game-prices-dlq`, Secret Manager, WIF, and least-privilege IAM).
- **Licensing & Docs**: Root `LICENSE` MUST contain Apache 2.0; root public documentation MUST maintain `README.md` (EN) and `README.pt-BR.md` (PT-BR) in parity.

## Development Workflow & Quality Gates

All feature development, pull requests, and CI pipelines MUST enforce the following gates:

1. **Test-First Implementation**: Write failing unit/integration tests covering the contract and edge cases (including integer-cent arithmetic and `event_id` idempotency) before implementing production code.
2. **Local Pre-Commit Verification**:
   - Go (`services/collector-go/`): `go vet ./...`, `golangci-lint run`, and `go test -race ./...`.
   - Python (`services/analytics-py/`): `ruff check .`, `ruff format --check .`, `mypy --strict`, and `pytest --cov --cov-fail-under=85`.
   - Terraform (`infra/terraform/`): `terraform fmt -check` and `terraform validate`.
3. **CI DevSecOps Pipeline (GitHub Actions + WIF)**:
   - Execute all language linters, type checks, and test suites.
   - Execute `gitleaks` for secret detection, `Trivy` for container/IaC/filesystem vulnerability scanning, and `pip-audit` for Python dependency auditing.
   - Block merges on any failed gate, coverage drop below 85%, or unauthenticated/static-credential introduction.

## Governance

This constitution supersedes all informal practices, ad-hoc scripts, and convenience shortcuts across the SpawnOps repository.

- **Compliance Review**: Every specification, implementation plan, and pull request MUST include an explicit constitution compliance check verifying adherence to Principles I through VI. Any architectural exception MUST be justified in writing and approved before merge.
- **Amendment Procedure**: Modifying or adding a constitutional rule requires a dedicated pull request updating `.specify/memory/constitution.md`, documenting the rationale, impact on existing services or Terraform state, and any required migration steps.
- **Versioning Policy**: The constitution follows Semantic Versioning (`MAJOR.MINOR.PATCH`):
  - `MAJOR`: Backward-incompatible removals or redefinitions of non-negotiable principles or architectural boundaries.
  - `MINOR`: Addition of a new principle/section or material expansion of governance requirements.
  - `PATCH`: Clarifications, wording improvements, or non-semantic refinements.

**Version**: 1.1.0 | **Ratified**: 2026-11-22 | **Last Amended**: 2026-11-22
