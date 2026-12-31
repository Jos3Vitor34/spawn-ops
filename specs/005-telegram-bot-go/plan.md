# Implementation Plan: Standalone Go Telegram Command Bot

**Branch**: `005-telegram-bot-go` | **Date**: 2026-12-31 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `/specs/005-telegram-bot-go/spec.md`

## Summary

Implement `services/telegram-bot-go/`, a dedicated, scale-to-zero Go 1.23+ (toolchain `1.27`) Cloud Run service that replaces `workflows/n8n/telegram-command-bot.json` for interactive owner Telegram commands (`/price`, `/preco`, `/preço`, `/watch`). The service validates `X-Telegram-Bot-Api-Secret-Token` in constant time, enforces a strict numeric `TELEGRAM_OWNER_CHAT_ID` gate, deduplicates retries in bounded process memory (`15m` TTL, max `1,000` entries), calls `analytics-py` (`GET /api/v1/prices/compare` with `20s` timeout and `POST /api/v1/catalog/watch` with `15s` timeout), formats currency-isolated integer-cent replies escaped for Telegram HTML, delivers the reply via Telegram `sendMessage` using a dedicated `5s` budget, and returns HTTP `200 {"ok":true}` synchronously so Cloud Run's `cpu_idle = true` never throttles in-flight replies.

Provision all GCP resources declaratively in `infra/terraform/` (2 new Secret Manager secrets, dedicated `sa-telegram-bot`, Cloud Run `telegram-bot-go` with `min=0`/`max=1`, and monitoring integration across all 4 Cloud Run services), extend CI/CodeQL/Dependabot/`deploy.yml` to cover the new independent Go module and 3rd container image, retire `workflows/n8n/telegram-command-bot.json` and its unit tests, and update bilingual EN/PT-BR documentation before `v1.0.0`. Zero changes are required to `services/collector-go/`, `services/analytics-py/` application code, Neon database schema, or Pub/Sub topology.

## Technical Context

**Language/Version**: Go `1.26.0` minimum directive in `go.mod`, built and tested with Go `1.27` (matching `services/collector-go/` and `.github/workflows/ci.yml`); Terraform `>= 1.9` (`hashicorp/google ~> 8.12`).

**Primary Dependencies**: Go standard library only (`net/http`, `log/slog`, `crypto/subtle`, `crypto/sha256`, `encoding/json`, `regexp`, `sync`, `time`, `unicode/utf8`) — zero external Go runtime dependencies required, keeping the binary tiny (~8 MB), cold starts fast (~1.3 s), and supply-chain surface minimal.

**Storage**: Stateless across restarts; bounded in-memory `update_id` deduplication map (`sync.Mutex`, `15m` TTL, `1,000` max entries). Zero PostgreSQL, GCS, or Pub/Sub access.

**Testing**: Mandatory TDD (`go test -race -count=1 -covermode=atomic ./...` with `>= 85%` statement coverage, `go vet ./...`, `golangci-lint run`, `govulncheck ./...`); offline Terraform unit tests (`terraform test` with `mock_provider "google" {}`); Python `pytest --cov --cov-fail-under=85` after retiring n8n bot tests; `gitleaks`, `Trivy` (`fs` + `image`), and `CodeQL` (`security-extended`).

**Target Platform**: Google Cloud Run (`us-central1`, `min_instance_count = 0`, `max_instance_count = 1`, `max_instance_request_concurrency = 8`, `cpu = 1`, `memory = 256Mi`, `cpu_idle = true`, `timeout = 35s`, `distroless/static-debian12` non-root `10001:10001`).

**Project Type**: Polyglot serverless monorepo extension (independent Go module + Terraform IaC + CI/CD + bilingual docs).

**Performance Goals**: Cold-start interactive `/price` reply in **<= 30 seconds** (target ~5–20 s); warm reply in **<= 5 seconds** (`SC-001`, superseding `003 SC-002`).

**Constraints**:
- Strictly `< US$ 10.00/month` total SpawnOps spend (marginal cost **~$0.06/month** today for 1 active Secret Manager version above the 6-version free tier when old rotated versions are destroyed, plus **~$0.04–0.05/month** on the post-`2027-09-01` Cloud Monitoring alerting ceiling — `~$1.70` → `~$1.75/month` across 8 evaluated series; Cloud Run and Artifact Registry stay within free tier).
- Zero floating-point types or functions (`forbidigo` enforced); integer `int64` cents and string formatting only.
- Zero `TELEGRAM_BOT_TOKEN` leakage in logs or Go `*url.Error` strings.
- Independent Go modules at `services/collector-go/go.mod` and `services/telegram-bot-go/go.mod` (never add a root `go.mod`).

## Constitution Check

*GATE: Verified against SpawnOps Constitution `v2.0.0` (Principles I–VI).*

| Principle | Compliance | Verification |
| --- | --- | --- |
| **I. Polyglot Architecture & Asynchronous Decoupling** | PASS | Constitution `v2.0.0` explicitly assigns interactive Telegram commands to `services/telegram-bot-go/` and authorizes bounded synchronous HTTP calls exclusively to `analytics-py` `GET /api/v1/prices/compare` and `POST /api/v1/catalog/watch`. `collector-go` remains strictly asynchronous via Pub/Sub (and private IAM search from `analytics-py`); `telegram-bot-go` never accesses storefronts, `collector-go`, Neon, Pub/Sub, or GCS; `workflows/n8n/` keeps `deal-alert-dispatcher.json` only. |
| **II. Data Contract & Financial Integrity** | PASS | Pure `int64` cents and string-only BRL/USD formatting; `forbidigo` forbids `float32`, `float64`, `strconv.ParseFloat`/`FormatFloat`/`AppendFloat`; strict `BRL`/`USD` currency separation; idempotent `/watch` upstream contract. |
| **III. FinOps & Cloud-Native Serverless on GCP** | PASS | 100% scale-to-zero (`min_instance_count = 0`, `cpu_idle = true`), 100% declarative Terraform under `infra/terraform/`, ~$0.06/month marginal cost (well below US$ 10.00/month). |
| **IV. Security & DevSecOps** | PASS | Zero static credentials; keyless WIF deployment; Secret Manager for `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, and `OPERATOR_API_TOKEN`; least-privilege `sa-telegram-bot`; constant-time SHA-256 secret-token check (403); strict numeric owner chat gate (200, zero side effects); fail-closed startup validation; URL/token redaction in Telegram client errors; digest-pinned distroless container; `analytics-py` rate limiter untouched. |
| **V. Quality, Observability & Maintainability** | PASS | Mandatory TDD (`>= 85%` statement coverage + `-race`), `go vet`, `golangci-lint`, `govulncheck`, CodeQL, Trivy, gitleaks, structured JSON `log/slog` with `trace_id` propagation and log-injection test, Cloud Monitoring `5xx` + dashboard coverage, Apache 2.0, bilingual EN/PT-BR docs. |
| **VI. Code & Communication Language** | PASS | All code, specs, contracts, tests, logs, and commits strictly in English; EN/PT-BR parity on root and `docs/` files; PT-BR developer chat. |

## Project Structure

### Documentation (this feature)

```text
specs/005-telegram-bot-go/
├── spec.md                              # Feature specification (US1–US4, FR-001–FR-013, SC-001–SC-006)
├── plan.md                              # This implementation plan
├── research.md                          # Architectural decisions, telemetry & FinOps (R-001–R-008)
├── quickstart.md                        # Local test, Terraform bootstrap, setWebhook cutover & rollback guide
├── contracts/
│   └── telegram-bot-webhook.md          # Exact HTTP, auth, command grammar, formatting & config contract
└── tasks.md                             # Dependency-ordered TDD task list
```

### Source Code & Infrastructure (repository root)

```text
services/telegram-bot-go/                # New independent Go module (zero external runtime deps)
├── go.mod                               # module github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go (go 1.26.0)
├── .golangci.yml                        # Mirrors collector-go/.golangci.yml (forbidigo zero floats & JSON slog)
├── .dockerignore
├── Dockerfile                           # Digest-pinned golang:1.27 -> distroless/static-debian12, non-root 10001:10001
├── cmd/
│   └── telegram-bot/
│       ├── main.go                      # Fail-closed config, HTTP server, graceful SIGTERM shutdown
│       └── main_test.go
└── internal/
    ├── config/
    │   ├── config.go                    # Env parsing & fail-closed validation (contracts §4)
    │   └── config_test.go
    ├── dedup/
    │   ├── dedup.go                     # Bounded mutex-protected TTL map (15m TTL, 1000 max entries)
    │   └── dedup_test.go
    ├── command/
    │   ├── parser.go                    # /price, /preco, /preço, /watch parser & int64 validation (contracts §2)
    │   └── parser_test.go
    ├── format/
    │   ├── format.go                    # Integer-only FormatCents, /price & /watch replies, HTML escape & safe truncation
    │   └── format_test.go
    ├── analytics/
    │   ├── client.go                    # Bounded sync client to analytics-py (/prices/compare, /catalog/watch)
    │   └── client_test.go
    ├── telegram/
    │   ├── client.go                    # Telegram Bot API sendMessage client with strict token/URL redaction
    │   └── client_test.go
    └── httpserver/
        ├── handler.go                   # /healthz, /health, /webhook/telegram, constant-time auth, owner gate, slog JSON
        └── handler_test.go              # Full handler tests + TestRequestDataCannotForgeLogEntries

infra/terraform/
├── modules/
│   ├── storage-secrets/                 # Add TELEGRAM_BOT_TOKEN & TELEGRAM_WEBHOOK_SECRET shells + outputs
│   ├── iam-wif/                         # Add sa-telegram-bot + 3 secret bindings + github_deploy act_as
│   └── cloud-run/                       # Add telegram-bot-go service, IAM, vars, outputs & tests/telegram_bot.tftest.hcl
└── environments/prod/                   # Wire telegram_owner_chat_id, outputs, and 4th service in module.monitoring

.github/
├── workflows/ci.yml                     # Run Go gates (vet, lint, -race >=85%, govulncheck) on both Go modules
├── workflows/codeql.yml                 # Cache & build both services/collector-go and services/telegram-bot-go
├── workflows/deploy.yml                 # Build, Trivy scan, push, deploy, verify min=0 & /health smoke telegram-bot-go
└── dependabot.yml                       # Add monthly gomod & docker entries for /services/telegram-bot-go

workflows/n8n/
└── telegram-command-bot.json            # REMOVED (deal-alert-dispatcher.json retained)

services/analytics-py/tests/unit/
└── test_n8n_workflows.py                # Prune telegram-command-bot tests; keep deal-alert-dispatcher tests

docs/ & root files:
├── .env.example, CLAUDE.md
├── README.md, README.pt-BR.md
└── docs/{architecture,deployment,n8n}{,.pt-BR}.md
```

**Structure Decision**: Keeping `services/telegram-bot-go/` as a zero-external-dependency Go module mirrors `services/collector-go/` conventions (package layout, `httpserver.NewLogger`, `.golangci.yml`, distroless `Dockerfile`) while maintaining strict runtime and IAM isolation between the private collector (`roles/run.invoker`) and the public Telegram webhook (`allUsers`).

## Complexity Tracking

No Constitution Check violations under `v2.0.0`; table intentionally omitted.
