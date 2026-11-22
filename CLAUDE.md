# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## SpawnOps — Execution Rules (Builder)

Strictly follow all principles, stack standards, security requirements, and cost limits defined in the project constitution:
@.specify/memory/constitution.md

## Project status

SpawnOps is a game-price tracking platform in its **pre-implementation** stage. The repository currently contains only a root `go.mod` (`github.com/Jos3Vitor34/spawn-ops`, `go 1.27.4`) and GitHub Spec Kit scaffolding. No services, tests, CI, or Terraform exist yet, and the directory is not yet a git repository. The binding source of truth for architecture and process is `.specify/memory/constitution.md` (v1.1.0) — read it before designing or implementing anything. Every spec, plan, and PR must include an explicit compliance check against its Principles I–VI.

Note: the constitution places all Go code under `services/collector-go/`, but `go.mod` currently sits at the repo root. Confirm with the user where the Go module should live before adding Go code.

## Language & Communication Policy

- **Chat & Explanations:** Always communicate with the user in Brazilian Portuguese (PT-BR).
- **Code & Repository Artifacts:** Write 100% of source code, identifiers, comments, docstrings, structured log messages, tests, and commit messages strictly in English. This also covers Terraform/SQL/YAML and Spec Kit artifacts (`spec.md`, `plan.md`, `tasks.md`, `constitution.md`), per constitution Principle VI.
- Root docs must exist as `README.md` (EN) and `README.pt-BR.md` (PT-BR) with content parity; keep both in sync when changing either. License is Apache 2.0.

## Target architecture

Polyglot monorepo with strict, asynchronous boundaries:

```
Cloud Scheduler / n8n ──► collector-go (Go, Cloud Run)
                              │ publish JSON events
                              ▼
                 Pub/Sub topic `raw-game-prices` (DLQ: `raw-game-prices-dlq`)
                              │ push (Google-signed OIDC)
                              ▼
                    analytics-py (Python, Cloud Run) ──► PostgreSQL
                              │
                 n8n workflows ──► Discord / Telegram notifications
```

- `services/collector-go/` — Go. The **only** place external HTTP scraping/price collection may live. Bounded worker pools, per-domain rate limiters, exponential backoff with jitter, `log/slog` JSON logs, Pub/Sub publisher.
- `services/analytics-py/` — Python 3.12+, FastAPI, Pydantic v2, async SQLAlchemy 2.0, PostgreSQL, `structlog`. All domain logic, persistence, and REST APIs. The Pub/Sub push endpoint must verify OIDC tokens (signature, issuer, audience, service account) and strictly validate payloads before any state mutation.
- `workflows/n8n/` — scheduling orchestration and Discord/Telegram notifications as versioned n8n JSON exports.
- `infra/terraform/` — every GCP resource (Cloud Run with `min-instances=0`, Scheduler, Pub/Sub + DLQ, Secret Manager, WIF, least-privilege IAM). No click-ops.

Cross-cutting invariants that span multiple services:

- **Never call analytics-py synchronously from collector-go** — Pub/Sub only.
- **Money is integer cents only**: `base_price_cents`, `final_price_cents`. No float types anywhere (Go structs, JSON payloads, Pydantic, SQLAlchemy, Postgres columns).
- **Idempotency**: each price event carries a UUID v4 `event_id` generated at collection time, enforced by a `UNIQUE` constraint in Postgres; consumers must tolerate at-least-once redelivery without duplicating history rows or alerts.
- **Logging**: structured JSON with `trace_id` and `event_id` on every entry, propagated across the service boundary.
- **Cost/security**: 100% serverless scale-to-zero, < US$10/month. No static credentials or SA JSON keys; CI uses GitHub Actions + Workload Identity Federation; runtime secrets come from Secret Manager.

## Commands (quality gates)

TDD is mandatory: write failing tests first. All gates must pass before commit:

- Go (`services/collector-go/`): `go vet ./...`, `golangci-lint run`, `go test -race ./...`
  - Single test: `go test -race -run TestName ./path/to/pkg`
- Python (`services/analytics-py/`): `ruff check .`, `ruff format --check .`, `mypy --strict`, `pytest --cov --cov-fail-under=85`
  - Single test: `pytest path/to/test_file.py::test_name`
- Terraform (`infra/terraform/`): `terraform fmt -check`, `terraform validate`
- CI additionally runs `gitleaks`, `Trivy`, and `pip-audit`.

## Spec-Driven Development (Spec Kit)

Features follow the Spec Kit cycle: **specify → clarify → plan → tasks → implement** (plus `analyze`, `checklist`, `converge`, `constitution`). The project was initialized for the `agy` integration, so the command definitions live in `.agents/skills/speckit-*/SKILL.md` rather than as Claude Code slash commands — when asked to run a Spec Kit step, read the matching `SKILL.md` and follow it.

- Helper scripts are PowerShell: `.specify/scripts/powershell/*.ps1` (e.g. `create-new-feature.ps1`, `setup-plan.ps1 -Json`, `setup-tasks.ps1`, `check-prerequisites.ps1`).
- Feature artifacts are written to `specs/NNN-short-name/` (sequential numbering). The active feature is tracked via `$env:SPECIFY_FEATURE` or the machine-local `.specify/feature.json` (gitignored).
- Templates for spec/plan/tasks/checklists are in `.specify/templates/`. Constitution amendments go through `.specify/memory/constitution.md` with a SemVer bump and Sync Impact Report.
