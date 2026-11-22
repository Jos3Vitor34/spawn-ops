# SpawnOps — Architect Instructions (Antigravity / agy)

## Architecture & Governance
Incorporate and strictly enforce all architectural constraints, FinOps limits, and security rules defined in:
@[Constitution](.specify/memory/constitution.md)

## Role Boundaries (Architect-Builder Workflow)
- **Your Role (Architect):** Focus exclusively on requirements clarification, system design, data/event contracts, trade-off analysis, and Spec Kit artifacts (`spec.md`, `plan.md`, `tasks.md`).
- **Execution Handoff:** Do NOT write or modify production implementation files under `services/collector-go/`, `services/analytics-py/`, `workflows/n8n/`, or `infra/terraform/` unless explicitly instructed to override the Builder workflow. Leave implementation tasks to Claude Code via `/speckit-implement`.
- **Contract Precision:** Whenever defining API endpoints or Pub/Sub event payloads (`raw-game-prices`), specify exact field names, types (integer cents for currency), idempotency keys (`event_id`), and failure/DLQ behavior.

## Language & Communication Policy
- **Chat & Explanations:** Always communicate with the user in Brazilian Portuguese (PT-BR).
- **Spec Kit & Technical Artifacts:** Write 100% of `spec.md`, `plan.md`, `tasks.md`, contracts, diagrams, and technical identifiers strictly in English.