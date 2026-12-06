# Implementation Plan: Serverless n8n Hosting on Cloud Run

**Branch**: `003-n8n-cloud-run` | **Date**: 2026-12-04 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `/specs/003-n8n-cloud-run/spec.md`

## Summary

Migrate SpawnOps's n8n workflow orchestration from local Docker to a 100% serverless, scale-to-zero **Google Cloud Run v2** service (`min_instance_count = 0`, `max_instance_count = 1`, `cpu_idle = true`, 1 vCPU / 1 GiB RAM) backed by a dedicated `n8n` database in the existing **Neon Serverless PostgreSQL** project and **GCP Secret Manager** (`N8N_DB_PASSWORD`, `N8N_ENCRYPTION_KEY`). To operate reliably under `min_instance_count = 0` and request-based CPU throttling (`cpu_idle = true`), both declarative workflows under `workflows/n8n/` are adapted to synchronous webhook response mode (`responseMode: "responseNode"` + `Respond to Webhook`): `deal-alert-dispatcher.json` is triggered every 6 hours (`15 */6 * * *`, 15 minutes after each collection cycle) by a new **Cloud Scheduler** job using a Google-signed OIDC token (verified inside the workflow via Google `tokeninfo` with zero static secrets), and `telegram-command-bot.json` is triggered by a `Webhook` node authenticated with Telegram's `X-Telegram-Bot-Api-Secret-Token` header plus the existing numeric `owner_chat_id` gate.

## Technical Context

**Language/Version**: Terraform `>= 1.9` (`hashicorp/google ~> 8.12`), n8n declarative JSON workflows (JavaScript Code nodes tested on Node.js), Python 3.12 (`pytest` for `test_n8n_workflows.py`)

**Primary Dependencies**: Pinned `n8nio/n8n` 3.x image on Cloud Run v2 (Terraform default `docker.io/n8nio/n8n:3.4.4`; production uses a gzip-recompressed mirror in Artifact Registry per `research.md` R-006), GCP Cloud Scheduler, GCP Secret Manager, Neon Serverless PostgreSQL (PG 16 compatibility support on n8n 3.x; PG 17 recommended)

**Storage**: Dedicated `n8n` database on existing Neon Serverless PostgreSQL project over TLS (`DB_TYPE=postgresdb`, isolated from `analytics-py`'s Alembic-managed database; currently PG 16 under n8n 3.x compatibility support, with PG 17 recommended for upgrades/new deployments)

**Testing**: `terraform fmt -check -recursive`, `terraform validate` across all modules and `environments/prod`, `pytest` (`services/analytics-py/tests/unit/test_n8n_workflows.py` with Node.js JS harness, overall Python coverage >= 85%), `ruff`, `mypy --strict`, `gitleaks`, `Trivy`

**Target Platform**: Google Cloud Platform (`us-central1`, Always Free tier eligible)

**Project Type**: Infrastructure as Code + declarative workflow orchestration (monorepo extension)

**Performance Goals**: Cold-start Telegram `/price` reply `< 30s` (within Telegram's 60s webhook timeout), warm reply `< 5s`; 6-hourly post-collection alert dispatch completes within `300s` execution timeout (`330s` Scheduler attempt deadline, `360s` Cloud Run request timeout)

**Constraints**: Total SpawnOps monthly cost strictly `< US$ 10.00/month` (projected US$ 0.00–1.50/month); `min_instance_count = 0` and `cpu_idle = true` mandatory; zero static secrets in git, Terraform HCL, or Terraform state

**Scale/Scope**: Single-owner interactive Telegram bot + 4 scheduled alert dispatch cycles/day (`15 */6 * * *`, up to 20 alerts × 2 channels per cycle; 80 alerts/day cap)

## Constitution Check

*GATE: Checked pre-design and re-verified post-design against SpawnOps Constitution v1.2.0.*

| Principle | Compliance | Verification |
| --- | --- | --- |
| **I. Polyglot Architecture & Asynchronous Decoupling** | PASS | No Go/Python boundary changes; `collector-go` still never calls `analytics-py`; periodic triggers managed by Cloud Scheduler (`n8n-dispatch-alerts` joins `collector-go-collect`); alert orchestration and interactive Telegram bot remain decoupled in `workflows/n8n/`. |
| **II. Data Contract & Financial Integrity** | PASS | Both n8n workflows preserve integer-only cent formatting (zero floats) and strict ISO 4217 currency isolation (`BRL`/`USD`), enforced by `test_n8n_workflows.py`. |
| **III. FinOps & Cloud-Native Serverless on GCP** | PASS | 100% serverless scale-to-zero (`min_instance_count = 0`, `cpu_idle = true`), external Neon PostgreSQL free tier, projected cost US$ 0.00–1.50/month (strictly `< US$ 10.00/month`), all GCP resources declared in Terraform under `infra/terraform/`. |
| **IV. Security & DevSecOps** | PASS | Zero static credentials in source/Terraform/CI; `N8N_DB_PASSWORD` and `N8N_ENCRYPTION_KEY` stored in Secret Manager; dedicated least-privilege `sa-n8n` SA; Cloud Scheduler → n8n dispatcher authenticated via Google-signed OIDC token (verifying signature, `iss`, `aud`, `email`, `email_verified`); Telegram → n8n bot authenticated via `X-Telegram-Bot-Api-Secret-Token` + numeric `owner_chat_id` gate. |
| **V. Quality, Observability & Maintainability** | PASS | TDD via `test_n8n_workflows.py` updated before workflow edits; `terraform fmt`/`validate`, `ruff`, `mypy --strict`, `pytest --cov --cov-fail-under=85`, `gitleaks`, `Trivy`; structured JSON logs (`N8N_LOG_FORMAT=json`); bilingual EN/PT-BR documentation parity. |
| **VI. Code & Communication Language** | PASS | All specs, Terraform, workflow JSON, tests, comments, and commits strictly in English; root/guide docs maintained in EN and PT-BR parity; developer chat in PT-BR. |

No constitutional violations or amendments required.

## Project Structure

### Documentation (this feature)

```text
specs/003-n8n-cloud-run/
├── spec.md                     # Feature specification (US1–US4, FR-001–FR-011, SC-001–SC-006)
├── plan.md                     # This implementation plan
├── research.md                 # Architectural & FinOps trade-off decisions (R-001–R-007)
├── quickstart.md               # Local validation & production bootstrap/smoke-test runbook
├── checklists/
│   └── requirements.md         # Spec quality checklist
├── contracts/
│   └── n8n-webhooks.md         # Authenticated webhook contracts (Cloud Scheduler OIDC & Telegram)
└── tasks.md                    # Dependency-ordered TDD task list for Claude Code
```

### Source Code (repository root)

```text
infra/terraform/
├── modules/
│   ├── iam-wif/
│   │   ├── main.tf             # Add sa-n8n runtime SA + secretAccessor on N8N_DB_PASSWORD & N8N_ENCRYPTION_KEY
│   │   ├── variables.tf        # Add n8n_db_password_secret_id & n8n_encryption_key_secret_id
│   │   └── outputs.tf          # Export n8n_sa_email
│   ├── storage-secrets/
│   │   ├── main.tf             # Add N8N_DB_PASSWORD & N8N_ENCRYPTION_KEY secret shells
│   │   └── outputs.tf          # Export n8n_db_password_secret_id & n8n_encryption_key_secret_id
│   ├── cloud-run/
│   │   ├── main.tf             # Add google_cloud_run_v2_service.n8n + allUsers invoker + startup_probe
│   │   ├── variables.tf        # Add n8n_* variables with strict validations
│   │   └── outputs.tf          # Export n8n_service_name & n8n_uri
│   └── scheduler/
│       ├── main.tf             # Add google_cloud_scheduler_job.n8n_dispatch_alerts (15 */6 * * *, OIDC, optional paused)
│       ├── variables.tf        # Add n8n_uri, n8n_dispatch_schedule, n8n_dispatch_paused, n8n_dispatch_timeout_seconds
│       └── outputs.tf          # Export n8n_dispatch_attempt_deadline
└── environments/prod/
    ├── main.tf                 # Wire deterministic local.n8n_url, secrets, sa-n8n, cloud_run, scheduler
    ├── variables.tf            # Expose n8n_image, n8n_db_host, n8n_db_user, n8n_db_name, n8n_dispatch_schedule, n8n_dispatch_paused
    └── outputs.tf              # Export n8n_uri & n8n_dispatcher_webhook_url

workflows/n8n/
├── deal-alert-dispatcher.json  # Webhook Trigger (responseNode) + Google OIDC tokeninfo gate + Respond to Webhook
└── telegram-command-bot.json   # Webhook Trigger (responseNode, X-Telegram-Bot-Api-Secret-Token) + Respond to Webhook

services/analytics-py/tests/unit/
└── test_n8n_workflows.py       # TDD unit & Node.js JS logic tests for updated triggers, OIDC gate, and response wiring

docs/
├── n8n.md / n8n.pt-BR.md
├── deployment.md / deployment.pt-BR.md
├── architecture.md / architecture.pt-BR.md
└── README.md / README.pt-BR.md (repository root)
```

**Structure Decision**: Reuse the existing five Terraform modules (`iam-wif`, `storage-secrets`, `cloud-run`, `scheduler`) and `environments/prod` root module rather than creating a separate Terraform state or standalone module, keeping IAM, secrets, Cloud Run, and Cloud Scheduler wiring cohesive and validated by the existing CI `terraform` job.

## Complexity Tracking

No Constitution Check violations; table intentionally omitted.
