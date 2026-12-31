# Changelog

This file lists the notable changes of each SpawnOps release. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and releases follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

A release version covers the whole repository: the services, the infrastructure and the n8n
workflow. The public HTTP API has its own version, in its
[OpenAPI contract](specs/002-multistore-price-comparison/contracts/analytics-api.openapi.yaml)
(`2.0.0` in this release).

## [1.0.0] - 2026-12-31

First tagged release. SpawnOps collects game prices from Steam, GOG and the Epic Games Store every
6 hours, sends deal alerts to Discord and Telegram, and compares stores on demand.

The project was already running in production before this tag. "Changed", "Removed" and "Fixed"
describe what changed there along the way.

### Added

**Game price radar** ([spec 001](specs/001-game-price-radar/spec.md), [#1])

- `collector-go` collects prices in BRL and USD every 6 hours, with a rate limit per store and
  retries with backoff.
- Prices travel through Pub/Sub to `analytics-py`. A message that fails 5 times goes to a dead-letter
  topic, and a message delivered twice is stored once.
- Price history in PostgreSQL, in integer cents, with currencies never mixed.
- Three deal rules: all-time low, target price reached and major discount (50% or more by default).
  An unchanged price does not alert again.
- Public REST API for tracked games, price history, deals and alerts. Catalog writes need the operator
  token.
- n8n workflow that sends each alert to Discord and Telegram and reports the result per channel.
- Terraform for the Google Cloud resources, and deploys from GitHub Actions without service account
  keys.

**Multi-store price comparison** ([spec 002](specs/002-multistore-price-comparison/spec.md), [#3])

- Epic Games Store, in the scheduled collection and in the search.
- `GET /api/v1/prices/compare` searches the three stores live. Each store has 4 seconds to answer, and
  a slow store does not fail the others. Results are cached for 20 minutes, and each caller can make
  10 requests per minute.
- `POST /api/v1/catalog/watch` adds a listing with a target price, or updates it.
- Telegram commands for the owner: `/price`, its Portuguese alias `/preco`, and `/watch`.
- Alerts show the best price of the same game in the other tracked stores, in the same currency.
- A failed delivery is retried after 5 minutes, 30 minutes, 2 hours and 6 hours, then marked
  `dead_letter`.

**Serverless n8n** ([spec 003](specs/003-n8n-cloud-run/spec.md), [#20])

- n8n runs on Cloud Run, scales to zero and is managed by Terraform, with its own Neon database.
- Cloud Scheduler starts the alert workflow through a webhook that verifies the Google OIDC token.

**Monitoring as code** ([spec 004](specs/004-monitoring-as-code/spec.md), [#47])

- Four Cloud Monitoring alerts, each with its runbook: dead-letter queue, 5xx responses, failed
  Scheduler runs and 7 hours without a published price.
- An operations dashboard and an optional email channel.

**Go Telegram bot** ([spec 005](specs/005-telegram-bot-go/spec.md), [#55])

- `telegram-bot-go` answers the Telegram commands. It uses only the Go standard library, checks
  Telegram's secret token, replies only to the owner's chat and drops repeated updates.

**Project**

- Monthly billing budget in Terraform ([#13]).
- Smoke check after each deploy, Dependabot and a security policy ([#4]).
- Guides in English and Portuguese ([#10]), a contributing guide and a code of conduct ([#49]).
- CodeQL analysis and a minimum of 85% test coverage for Go, as Python already had ([#46]).
- A Go test of the published events against the Pub/Sub schema that the Python service also uses
  ([#43]).

### Changed

- The Telegram commands moved from n8n to `telegram-bot-go` ([#55]). In the production
  test, `/price` took 11.9 s with the bot starting from zero. With n8n, the first reply after an idle
  period took about 2 minutes.
- Comparison offers are ranked by how well the title matches the search, then by price. Before, a free
  add-on could rank above the game ([#14]).
- `is_historical_low` means the same in alerts, deals and price history ([#14]).
- n8n was upgraded from 1.x to 3.4.4 ([#22], [#23]).
- Alerts are sent 15 minutes after each collection instead of every 30 minutes, which keeps the
  database within Neon's free tier. A Terraform variable can pause them ([#26]).
- The `analytics-py` image ships the Python standard library precompiled, and Cloud Run gives the
  service extra CPU at startup ([#45]). Starts during a collection did not get faster in production.
- Go 1.27 ([#31]) and SQLAlchemy 2.1 ([#52]).

### Removed

- Nuuvem, because its website answers automated clients with an anti-bot challenge ([#14]).
- The n8n workflow `telegram-command-bot`, replaced by `telegram-bot-go` ([#55]).

### Fixed

- Epic games whose page address ends in a generated code, such as `balatro-f56b77`, were never priced
  ([#16]).
- The alert workflow reported success when it could not record a delivery, so the same alerts were
  sent again on every run. It now fails with HTTP 500 ([#21]).
- n8n answered HTTP 503 `Database is not ready` after idle periods ([#24], [#25]). These errors are now
  rare, but not gone.
- The first Telegram command after an idle period got two replies ([#32]).
- GOG links with an underscore were broken in Telegram replies ([#44]).
- The health check did not work on the public URL, because Google's front end answers `/healthz`
  itself. `/health` was added ([#2]).
- Server errors and uncaught exceptions in `analytics-py` were logged as plain text. They are now JSON,
  like the other logs ([#50]).
- The 5xx alert email gave the wrong time for an incident to close ([#53]).

### Security

- Delivery errors shown by the public API no longer contain tokens or webhook URLs ([#2]).
- The store URL allowlist rejects `.` and `..` path segments and malformed escapes ([#18], [#27]). The
  Go and Python versions run the same test cases.
- The comparison rate limit cannot be switched off by a setting, and it counts IPv6 callers by `/64`
  network ([#18]).
- Service base images are pinned by digest, every API response has security headers, and on Cloud Run
  `analytics-py` refuses to start with an operator token shorter than 32 characters ([#48]).
- `golang.org/x/net` was updated to fix GO-2026-7051, which `collector-go` could reach ([#36]).

The current limits of the project are in the README, under
[Known limitations](README.md#known-limitations).

[1.0.0]: https://github.com/Jos3Vitor34/spawn-ops/releases/tag/v1.0.0
[#1]: https://github.com/Jos3Vitor34/spawn-ops/pull/1
[#2]: https://github.com/Jos3Vitor34/spawn-ops/pull/2
[#3]: https://github.com/Jos3Vitor34/spawn-ops/pull/3
[#4]: https://github.com/Jos3Vitor34/spawn-ops/pull/4
[#10]: https://github.com/Jos3Vitor34/spawn-ops/pull/10
[#13]: https://github.com/Jos3Vitor34/spawn-ops/pull/13
[#14]: https://github.com/Jos3Vitor34/spawn-ops/pull/14
[#16]: https://github.com/Jos3Vitor34/spawn-ops/pull/16
[#18]: https://github.com/Jos3Vitor34/spawn-ops/pull/18
[#20]: https://github.com/Jos3Vitor34/spawn-ops/pull/20
[#21]: https://github.com/Jos3Vitor34/spawn-ops/pull/21
[#22]: https://github.com/Jos3Vitor34/spawn-ops/pull/22
[#23]: https://github.com/Jos3Vitor34/spawn-ops/pull/23
[#24]: https://github.com/Jos3Vitor34/spawn-ops/pull/24
[#25]: https://github.com/Jos3Vitor34/spawn-ops/pull/25
[#26]: https://github.com/Jos3Vitor34/spawn-ops/pull/26
[#27]: https://github.com/Jos3Vitor34/spawn-ops/pull/27
[#31]: https://github.com/Jos3Vitor34/spawn-ops/pull/31
[#32]: https://github.com/Jos3Vitor34/spawn-ops/pull/32
[#36]: https://github.com/Jos3Vitor34/spawn-ops/pull/36
[#43]: https://github.com/Jos3Vitor34/spawn-ops/pull/43
[#44]: https://github.com/Jos3Vitor34/spawn-ops/pull/44
[#45]: https://github.com/Jos3Vitor34/spawn-ops/pull/45
[#46]: https://github.com/Jos3Vitor34/spawn-ops/pull/46
[#47]: https://github.com/Jos3Vitor34/spawn-ops/pull/47
[#48]: https://github.com/Jos3Vitor34/spawn-ops/pull/48
[#49]: https://github.com/Jos3Vitor34/spawn-ops/pull/49
[#50]: https://github.com/Jos3Vitor34/spawn-ops/pull/50
[#52]: https://github.com/Jos3Vitor34/spawn-ops/pull/52
[#53]: https://github.com/Jos3Vitor34/spawn-ops/pull/53
[#55]: https://github.com/Jos3Vitor34/spawn-ops/pull/55
