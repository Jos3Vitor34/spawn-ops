# SpawnOps — Radar de Preços de Jogos

[![CI](https://github.com/Jos3Vitor34/spawn-ops/actions/workflows/ci.yml/badge.svg)](https://github.com/Jos3Vitor34/spawn-ops/actions/workflows/ci.yml)
[![Deploy](https://github.com/Jos3Vitor34/spawn-ops/actions/workflows/deploy.yml/badge.svg)](https://github.com/Jos3Vitor34/spawn-ops/actions/workflows/deploy.yml)
[![Licença: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Go 1.26+](https://img.shields.io/badge/Go-1.26+-00ADD8?logo=go&logoColor=white)](services/collector-go/)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)](services/analytics-py/)
[![Terraform](https://img.shields.io/badge/Terraform-IaC-7B42BC?logo=terraform&logoColor=white)](infra/terraform/)
[![GCP Serverless](https://img.shields.io/badge/GCP-Serverless-4285F4?logo=googlecloud&logoColor=white)](infra/terraform/)

> English: [README.md](README.md)

O SpawnOps acompanha preços de jogos em quatro lojas digitais (Steam, GOG, Epic Games Store e
Nuuvem), mantém um histórico de preços exato em centavos inteiros por moeda, detecta promoções
reais (menor preço histórico, preço-alvo atingido, queda de preço com grande desconto) e notifica
no Discord e no Telegram, sem enviar o mesmo alerta duas vezes. A Fase 2 adiciona comparação de
preços sob demanda entre lojas, contexto de outras lojas na mesma moeda nos alertas, comandos do
Telegram restritos ao dono (`/price`, `/preco`, `/watch`) e entrega de alertas reforçada (backoff
de novas tentativas, `dead_letter`, ack do Telegram verificado, allowlist estrita de URLs das
lojas).

É um **monorepo poliglota 100% serverless e orientado a eventos no Google Cloud**, projetado para
custar **menos de US$ 10,00/mês** (projeção de US$ 0,00–1,50).

> **API ao vivo (scale-to-zero no Cloud Run):** explore a documentação interativa OpenAPI em
> [`/docs`](https://analytics-py-eckzrbtrta-uc.a.run.app/docs) ou teste uma comparação de preços
> entre lojas ao vivo (rate limit de 10 req/min, cache de 20 min; a primeira requisição após
> ociosidade pode levar ~1–2 s de cold start):
>
> ```bash
> curl -s "https://analytics-py-eckzrbtrta-uc.a.run.app/api/v1/prices/compare?q=Hades&currency=BRL"
> ```

---

## Sumário

1. [Stack tecnológica](#stack-tecnológica)
2. [Arquitetura](#arquitetura)
3. [Fronteiras poliglotas](#fronteiras-poliglotas)
4. [Invariantes de dados e financeiros](#invariantes-de-dados-e-financeiros)
5. [FinOps: serverless abaixo de US$ 10/mês](#finops-serverless-abaixo-de-us-10mês)
6. [Estrutura do repositório](#estrutura-do-repositório)
7. [Desenvolvimento local](#desenvolvimento-local)
8. [Endpoints da API](#endpoints-da-api)
9. [Comparação de preços entre lojas](#comparação-de-preços-entre-lojas)
10. [Workflow de alertas no n8n](#workflow-de-alertas-no-n8n)
11. [Bot de comandos do Telegram no n8n](#bot-de-comandos-do-telegram-no-n8n)
12. [Deploy em produção (bootstrap do Terraform em duas etapas)](#deploy-em-produção-bootstrap-do-terraform-em-duas-etapas)
13. [Quality gates](#quality-gates)
14. [Modelo de segurança](#modelo-de-segurança)
15. [Desenvolvimento orientado a especificação](#desenvolvimento-orientado-a-especificação)
16. [Licença](#licença)

---

## Stack tecnológica

| Camada | Tecnologias |
| --- | --- |
| Linguagens | Go 1.26, Python 3.12, HCL (Terraform), SQL |
| Serviço coletor (`collector-go`) | Biblioteca padrão do Go (`net/http`, `log/slog`), `golang.org/x/time/rate` (rate limiting por loja), `golang.org/x/sync/errgroup` (worker pools limitados), `google/uuid` |
| API de análise (`analytics-py`) | FastAPI, Uvicorn, Pydantic v2, SQLAlchemy 2.0 (async) + asyncpg, Alembic, structlog, httpx |
| Dados | PostgreSQL 16 (Neon serverless em produção), Google Cloud Storage (manifesto do catálogo) |
| Mensageria | Google Cloud Pub/Sub (assinatura push com OIDC, tópico de dead-letter) |
| Nuvem (GCP) | Cloud Run (scale-to-zero), Cloud Scheduler, Pub/Sub, Cloud Storage, Secret Manager, Artifact Registry, IAM, Workload Identity Federation |
| Automação e notificações | Workflows do n8n, Discord, Telegram Bot API |
| Infraestrutura como código | Terraform ≥ 1.9 (provider `google` `~> 8.12`), módulos reutilizáveis |
| Contêineres | Builds Docker multi-stage (imagem distroless não-root para Go, `python:3.12-slim` para Python), Docker Compose para desenvolvimento local (PostgreSQL + emulador do Pub/Sub) |
| CI/CD | GitHub Actions (deploy sem chaves via WIF), uv (gerenciamento de dependências Python) |
| Testes e qualidade | pytest, pytest-asyncio, pytest-cov (cobertura ≥ 85%), `go test -race`, Ruff, mypy `--strict`, `go vet`, golangci-lint |
| Varredura de segurança | govulncheck, pip-audit, gitleaks, Trivy (sistema de arquivos, IaC e imagens de contêiner) |
| Processo | Desenvolvimento orientado a especificação ([Spec Kit](https://github.com/github/spec-kit)), TDD, Conventional Commits |

Manifestos de dependências: [`services/analytics-py/pyproject.toml`](services/analytics-py/pyproject.toml)
(versões fixadas no `uv.lock`) e [`services/collector-go/go.mod`](services/collector-go/go.mod)
(checksums no `go.sum`).

---

## Arquitetura

```mermaid
flowchart TD
    SCHED["Cloud Scheduler<br/>0 */6 * * * (OIDC)"] -->|POST /internal/collect| COL
    GCS[("GCS<br/>active-listings.json")] -->|lê o catálogo| COL
    COL["collector-go<br/>Go 1.26, Cloud Run min=0, max=2, concurrency=8"] -->|HTTPS com rate limit| STORES["Steam / GOG / Epic / Nuuvem<br/>BRL + USD (Nuuvem: BRL)"]
    COL -->|PriceCollectedEvent v1.0| TOPIC[["Pub/Sub: raw-game-prices"]]
    TOPIC -->|push com OIDC| ANA["analytics-py<br/>Python 3.12, FastAPI, Cloud Run min=0"]
    TOPIC -.->|após 5 tentativas com falha| DLQ[["raw-game-prices-dlq"]]
    ANA --> NEON[("Neon serverless<br/>PostgreSQL 16")]
    ANA -->|exporta após escritas no catálogo| GCS
    N8N["n8n<br/>deal-alert-dispatcher"] -->|"GET /api/v1/alerts/pending (a cada 30 min)"| ANA
    N8N -->|"1 entrega/s"| DISCORD["Discord"]
    N8N -->|"1 entrega/s"| TELEGRAM["Telegram"]
    N8N -->|ack por canal| ANA
    ANA -->|"GET /internal/v1/search em cache miss (OIDC, run.invoker)"| COL
    BOT["n8n<br/>telegram-command-bot"] -->|"/price, /watch"| ANA
```

O mesmo fluxo em texto:

```text
Cloud Scheduler (0 */6 * * *, OIDC)
  └─► POST /internal/collect ──► collector-go (Cloud Run, min=0, max=2, concurrency=8)
                                    │ lê active-listings.json do GCS (R-001)
                                    │ HTTP com rate limit: Steam (2s), GOG (500ms), Epic (1s), Nuuvem (1s, opcional)
                                    ▼ publica PriceCollectedEvent
                         Pub/Sub: raw-game-prices (DLQ: raw-game-prices-dlq, máx. 5 tentativas)
                                    │ push com OIDC → POST /internal/pubsub/price-collected
                                    ▼
                         analytics-py (Cloud Run, min=0)
                                    ├─► Neon serverless PostgreSQL 16
                                    ├─► GCS active-listings.json (exportado após escritas no catálogo)
                                    ├─◄ n8n consulta alertas pendentes a cada 30 min ──► Discord e Telegram
                                    ├─◄ bot do Telegram no n8n: /price, /preco, /watch (só o chat do dono)
                                    └─► GET /internal/v1/search no collector-go (só em cache miss, OIDC)
```

## Fronteiras poliglotas

| Componente | Caminho | Responsabilidade |
| --- | --- | --- |
| `collector-go` | `services/collector-go/` | Todo o I/O HTTP com as lojas: a coleta agendada (worker pool limitado por loja, rate limiters por domínio, backoff exponencial com full jitter) e a busca sob demanda somente leitura `GET /internal/v1/search` (4 s por loja, resultado parcial em timeout ou throttling). Lê o catálogo do manifesto no GCS e publica no Pub/Sub. |
| `analytics-py` | `services/analytics-py/` | Lógica de domínio, persistência e APIs REST: FastAPI, Pydantic v2 (strict), SQLAlchemy 2.0 assíncrono, Alembic. Roda o motor de promoções, ingere eventos de forma idempotente, exporta o manifesto do catálogo, guarda comparações em cache por 20 minutos e serve as APIs de operador e públicas. |
| Pub/Sub | `raw-game-prices` + `raw-game-prices-dlq` | O **único** canal de ingestão de preços e alertas entre os dois serviços. As entregas push levam tokens OIDC assinados pelo Google. |
| Cloud Scheduler | `infra/terraform/modules/scheduler` | Dispara uma coleta a cada 6 horas. |
| n8n | `workflows/n8n/` | Orquestração de alertas, notificações de saída para Discord/Telegram e o bot de comandos do Telegram restrito ao dono. |
| Terraform | `infra/terraform/` | Todos os recursos GCP, IAM e Workload Identity Federation. Sem click-ops. |

**Zero acoplamento síncrono na ingestão (R-001):** o `collector-go` nunca chama o `analytics-py`
por HTTP. Quando o catálogo muda, o `analytics-py` exporta `active-listings.json` para o GCS, e o
coletor lê esse manifesto no início de cada ciclo.

**Uma única exceção limitada e somente leitura (Constituição v1.2.0, Princípio I):** em um cache
miss da comparação, o `analytics-py` chama `GET /internal/v1/search` no `collector-go` com um ID
token OIDC assinado pelo Google (`roles/run.invoker`). Cada loja tem no máximo 4 segundos, lojas
lentas ou com throttling aparecem como degradadas em vez de derrubar a requisição, os resultados
ficam 20 minutos em cache, os chamadores têm rate limit e a busca nunca grava estado nem publica
no Pub/Sub.

## Invariantes de dados e financeiros

- **Somente centavos inteiros.** `base_price_cents`, `final_price_cents`, `target_price_cents` e
  `last_alerted_price_cents` são `int64` em Go, `StrictInt` no Pydantic e `INTEGER` no
  PostgreSQL. As strings decimais da GOG são convertidas com aritmética exata de strings, e o
  workflow do n8n formata centavos apenas com operações de string. Nenhum float em lugar algum.
- **Isolamento de moedas.** Todo preço tem uma `currency` ISO 4217 obrigatória (`BRL`, `USD`).
  Preços nunca são comparados nem agregados entre moedas, e um evento cuja moeda difere da moeda
  da listagem é rejeitado.
- **Idempotência.** O coletor gera um `event_id` UUID v4 para cada preço. O banco garante
  `UNIQUE (event_id)` e insere com `ON CONFLICT DO NOTHING`, então reentregas do Pub/Sub nunca
  duplicam histórico nem alertas.
- **Higiene de alertas.** Um alerta consolidado por queda de preço qualificada. Um snapshot
  repetido no mesmo preço é suprimido via `last_alerted_price_cents`, que é zerado quando o preço
  sai de todas as condições de promoção (fim da promoção).
- **Contexto de outras lojas.** Quando um alerta dispara, o `analytics-py` congela em
  `cross_store_context` o menor preço concorrente do mesmo jogo na **mesma moeda** (outras
  listagens ativas com snapshot `available` das últimas 24 horas). O dispatcher o exibe como
  `Cheaper at Nuuvem: R$ 69,90` ou `Best tracked price in BRL`.
- **Observabilidade.** Os dois serviços geram logs JSON estruturados (`log/slog` e `structlog`)
  com `trace_id` e `event_id` em toda entrada. Os dois IDs são propagados pelo Pub/Sub como
  atributos da mensagem.

## FinOps: serverless abaixo de US$ 10/mês

| Componente | Configuração | Uso esperado | Custo est. (USD/mês) |
| --- | --- | --- | --- |
| Cloud Run `collector-go` | min 0, max 2, concurrency 8, timeout 630s, 256Mi, 1 vCPU | 120 execuções/mês × ~30s + buscas sob demanda em cache miss | $0,00 (free tier) |
| Cloud Run `analytics-py` | min 0, max 5, 512Mi, 1 vCPU | ~2.500–5.000 requisições/mês (inclui o polling do n8n a cada 30 min e os comandos `/price`) | $0,00 (free tier) |
| Cloud Scheduler | 1 job (`0 */6 * * *`) | 1 job | $0,00 (3 jobs grátis) |
| Pub/Sub | tópico + DLQ + assinatura pull da DLQ | < 100 MB/mês | $0,00 (10 GB grátis) |
| Cloud Storage | `active-listings.json` | < 1 MB | $0,00 |
| Secret Manager | 3 versões de secret ativas | < 1.000 acessos/mês | $0,00 (6 versões grátis) |
| Artifact Registry | 2 imagens, mantém as 3 versões mais recentes | < 0,4 GB | $0,00 (0,5 GB grátis) |
| Neon PostgreSQL 16 | free tier, endpoint `-pooler` | ~35 MB mais um pequeno `price_search_cache`, ~30–35 CU-h/mês | $0,00 (0,5 GB / 190 CU-h grátis) |
| Contingência | logging / egress | mínimo | $0,00–1,50 |
| **Total** | **scale-to-zero em tudo** | | **$0,00–1,50** |

Proteções: todo serviço Cloud Run roda com `min-instances=0`, e o `deploy.yml` falha se um deploy
deixar um mínimo diferente de zero. Não há Cloud SQL, computação sempre ligada nem VPC
connector: o `collector-go` aceita todo ingress, mas só as service accounts do scheduler e do
`analytics-py` têm `roles/run.invoker` nele (a service account de deploy também pode invocá-lo
via `roles/run.developer`). O polling do n8n roda a cada 30 minutos com `limit=20`, para o
Neon poder suspender automaticamente entre as consultas. O Artifact Registry mantém as 3 versões
mais recentes de cada imagem (`keep-latest-3`, `cleanup_policy_dry_run = false`).

## Estrutura do repositório

```text
services/collector-go/     Coletor em Go (cmd/collector, internal/{adapter,catalog,collector,config,domain,httpserver,publisher})
services/analytics-py/     Serviço FastAPI (src/spawnops_analytics/{api,core,db,schemas,services}, alembic/, tests/)
workflows/n8n/             deal-alert-dispatcher.json, telegram-command-bot.json (ambos vêm inativos)
infra/terraform/           modules/{iam-wif,storage-secrets,pubsub,cloud-run,scheduler} + environments/prod
.github/workflows/         ci.yml (todos os gates + scanners), deploy.yml (deploy sem chaves via WIF)
specs/001-game-price-radar/ spec, plan, research, modelo de dados, contratos, tasks e quickstart da Fase 1
specs/002-multistore-price-comparison/ artefatos de design da Fase 2 (mesma estrutura)
docker-compose.yml         PostgreSQL 16 + emulador do Pub/Sub para desenvolvimento local e testes de integração
```

## Desenvolvimento local

### Pré-requisitos

- Docker com Compose
- Go 1.26+, `golangci-lint`, `govulncheck`
- Python 3.12+ e [`uv`](https://docs.astral.sh/uv/)
- Terraform 1.9+, `gitleaks`, `trivy` (ou rode-os como imagens Docker)

### 1. Suba as dependências

```bash
docker compose up -d        # PostgreSQL 16 em 127.0.0.1:5432, emulador do Pub/Sub em 127.0.0.1:8085

# O coletor não cria tópicos. Crie o raw-game-prices no emulador uma vez:
curl -X PUT http://127.0.0.1:8085/v1/projects/spawnops-local/topics/raw-game-prices
```

Use `127.0.0.1` em vez de `localhost` nas URLs locais. Em hosts onde `localhost` resolve primeiro
para IPv6, cada nova conexão com o banco fica esperando o fallback para IPv4.

### 2. Configure o ambiente

Guarde os valores locais em `.env.local`, que o git ignora. Nunca commite credenciais reais.

`analytics-py`:

```bash
DATABASE_URL=postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/spawnops
DIRECT_DATABASE_URL=postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/spawnops
OPERATOR_API_TOKEN=local-dev-operator-token
CATALOG_MANIFEST_LOCAL_PATH=../../.local/active-listings.json
PUBSUB_OIDC_VERIFY=false          # só com o emulador local; produção sempre verifica OIDC
MAJOR_DISCOUNT_THRESHOLD=50
COLLECTOR_SEARCH_URL=http://127.0.0.1:8080   # origem do collector-go para /api/v1/prices/compare
COLLECTOR_OIDC_ENABLED=false      # só local; produção sempre envia um ID token OIDC
```

`collector-go`:

```bash
CATALOG_MANIFEST_PATH=../../.local/active-listings.json
PUBSUB_EMULATOR_HOST=127.0.0.1:8085
GCP_PROJECT_ID=spawnops-local
PUBSUB_TOPIC_ID=raw-game-prices
MAX_CONCURRENCY=10
SEARCH_STOREFRONT_TIMEOUT=4s      # por loja, no máximo 4s
NUUVEM_ENABLED=false              # veja "Comparação de preços entre lojas"
```

Nenhum dos serviços lê o `.env.local` sozinho. Exporte-o em cada terminal antes de iniciar um
serviço; os caminhos relativos do manifesto supõem que você depois entre no diretório do serviço:

```bash
set -a; . ./.env.local; set +a   # a partir da raiz do repositório
```

Os dois serviços falham de forma segura no Cloud Run (`K_SERVICE` definido) quando encontram
configurações exclusivamente locais:
- o `analytics-py` recusa `PUBSUB_OIDC_VERIFY=false` e `COLLECTOR_OIDC_ENABLED=false`;
- o `collector-go` recusa `CATALOG_MANIFEST_PATH`, `PUBSUB_EMULATOR_HOST` e
  `STORAGE_EMULATOR_HOST`.

### 3. Migre e execute

Suba o `analytics-py`:

```bash
# Terminal 1: analytics-py (a partir da raiz do repositório)
set -a; . ./.env.local; set +a
cd services/analytics-py
uv sync
uv run alembic upgrade head
uv run uvicorn spawnops_analytics.main:app --host 127.0.0.1 --port 8000
```

Crie uma assinatura push para o emulador entregar os eventos ao `analytics-py` local. O emulador
não publica nada em um tópico sem assinaturas, então faça isso antes de coletar. O emulador roda
no Docker e alcança o host por `host.docker.internal`, o que funciona no Docker Desktop
(Windows/macOS). No Linux, mapeie `host.docker.internal` para `host-gateway` em um override do
Compose e faça o bind do uvicorn em `0.0.0.0`.

```bash
curl -X PUT http://127.0.0.1:8085/v1/projects/spawnops-local/subscriptions/raw-game-prices-local-push \
  -H 'Content-Type: application/json' \
  -d '{"topic":"projects/spawnops-local/topics/raw-game-prices","pushConfig":{"pushEndpoint":"http://host.docker.internal:8000/internal/pubsub/price-collected"}}'
```

Cadastre pelo menos um jogo. O coletor lê o manifesto que o `analytics-py` grava após cada mudança
no catálogo, e o ciclo falha enquanto esse manifesto não existe:

```bash
# Qualquer terminal com o .env.local exportado (passo 2)
curl -fsS -X POST http://127.0.0.1:8000/api/v1/games \
  -H "Authorization: Bearer ${OPERATOR_API_TOKEN}" -H 'Content-Type: application/json' \
  -d '{"title":"Elden Ring","listings":[{"storefront":"steam","external_id":"1245620","store_url":"https://store.steampowered.com/app/1245620/","currency":"BRL","target_price_cents":15000}]}'
```

Suba o `collector-go` e dispare um ciclo de coleta:

```bash
# Terminal 2: collector-go (a partir da raiz do repositório)
set -a; . ./.env.local; set +a
cd services/collector-go
go run ./cmd/collector             # escuta em :8080

# Terminal 3
curl -X POST http://127.0.0.1:8080/internal/collect
```

Os cenários completos de validação ponta a ponta (catálogo e autenticação, coleta e correlação de
logs, ingestão idempotente e supressão de alertas, consultas agrupadas por moeda e acks de
entrega) estão em
[`specs/001-game-price-radar/quickstart.md`](specs/001-game-price-radar/quickstart.md). Os
cenários da Fase 2 (comparação, cache e rate limit, contexto de outras lojas, `/watch`, backoff
de novas tentativas, `dead_letter` e a allowlist de URLs) estão em
[`specs/002-multistore-price-comparison/quickstart.md`](specs/002-multistore-price-comparison/quickstart.md).

## Endpoints da API

`analytics-py` ([contrato OpenAPI](specs/002-multistore-price-comparison/contracts/analytics-api.openapi.yaml)):

| Método | Caminho | Auth | Finalidade |
| --- | --- | --- | --- |
| `GET` | `/health` | pública | Liveness e readiness (use este caminho na URL pública do Cloud Run) |
| `GET` | `/healthz` | pública | Mesma verificação, mantida por compatibilidade; o Google Front End responde 404 a ela nas URLs públicas do Cloud Run |
| `GET` | `/api/v1/games` | pública | Lista jogos e listagens monitorados |
| `POST` | `/api/v1/games` | operador | Cadastra um jogo com listagens opcionais (o `store_url` precisa passar na allowlist) |
| `POST` | `/api/v1/games/{game_id}/listings` | operador | Adiciona uma listagem de loja (o `store_url` precisa passar na allowlist) |
| `POST` | `/api/v1/catalog/watch` | operador | Cria ou atualiza, de forma idempotente, uma listagem com preço-alvo (`201` criada, `200` atualizada); usado pelo `/watch` |
| `GET` | `/api/v1/prices/compare` | pública, com rate limit | Comparação entre lojas: `q` (1–120 caracteres), `currency` opcional (`BRL`/`USD`); `429` com `Retry-After` acima do limite |
| `PATCH` | `/api/v1/listings/{listing_id}` | operador | Pausa/retoma uma listagem ou altera/remove seu preço-alvo |
| `GET` | `/api/v1/games/{game_id}/history` | pública | Histórico cronológico de preços |
| `GET` | `/api/v1/deals` | pública | Promoções atuais agrupadas e ranqueadas por moeda |
| `GET` | `/api/v1/alerts` | pública | Alertas com `cross_store_context` e status de entrega por canal (`currency` opcional, `limit` ≤ 100) |
| `GET` | `/api/v1/alerts/pending` | pública | Entregas despacháveis para o n8n, mais antigas primeiro (`limit` ≤ 100, padrão 20); ignora entregas em backoff ou `dead_letter` |
| `POST` | `/api/v1/alerts/{alert_id}/deliveries/{channel}` | operador | Ack de entrega do n8n (`delivered` / `failed` + `error_message` sanitizado); controla o backoff das novas tentativas |
| `POST` | `/internal/pubsub/price-collected` | OIDC do Google | Endpoint push do Pub/Sub (verifica assinatura, issuer, audience e e-mail da SA) |

"operador" significa `Authorization: Bearer <OPERATOR_API_TOKEN>`, comparado em tempo constante.

**Allowlist de URLs das lojas (FR-019).** Todo `store_url` gravado no catálogo precisa ser `https`
no host exato da sua loja, com caminho de produto e sem userinfo nem porta explícita:
`steam` → `store.steampowered.com`, `gog` → `www.gog.com`, `nuuvem` → `www.nuuvem.com`,
`epic` → `store.epicgames.com`. Downgrade para HTTP, hosts falsificados
(`store.steampowered.com.evil.com`) e o host de outra loja são rejeitados com `422` antes de
qualquer escrita.

**Novas tentativas de entrega (FR-015–FR-017).** Um ack `failed` agenda a próxima tentativa em
`next_retry_at`: 5 minutos após a tentativa 1, 30 minutos após a 2, 2 horas após a 3 e 6 horas
após a 4. A 5ª falha (`max_attempts`, padrão 5) leva a entrega ao status terminal `dead_letter`.
Acks em uma entrega `delivered` ou `dead_letter` são no-ops idempotentes. O `/alerts/pending`
nunca devolve uma entrega em backoff ou em `dead_letter` e serve os alertas com entregas nunca
tentadas antes das novas tentativas (depois, os mais antigos primeiro), então alertas que falham
sempre nunca bloqueiam os mais novos.

`collector-go` ([contrato interno](specs/002-multistore-price-comparison/contracts/collector-internal.openapi.yaml)):
`GET /healthz`, `POST /internal/collect` (single-flight: `409` enquanto um ciclo roda) e
`GET /internal/v1/search`. Em produção o coletor aceita todo ingress, para o `analytics-py`
alcançá-lo sem VPC connector, e exige `roles/run.invoker`, que só as service accounts do Cloud
Scheduler e do `analytics-py` têm (nunca `allUsers`). A service account de deploy do GitHub
também pode invocá-lo, porque a sua `roles/run.developer` (necessária para publicar revisões)
inclui a permissão de invoke.

## Comparação de preços entre lojas

`GET /api/v1/prices/compare?q=hollow%20knight` busca na Steam, GOG, Epic Games Store e Nuuvem em
paralelo e devolve até 5 ofertas por loja e por moeda, agrupadas estritamente por moeda (`BRL` e
`USD` nunca se misturam nem são convertidos). As ofertas são ordenadas por preço final, depois
desconto, loja e ID. Cada oferta informa se a listagem já é monitorada e se bate o menor preço
histórico dessa listagem.

- **Cache.** Um resultado completo fica 20 minutos em cache por consulta normalizada e filtro de
  moeda (`  Hollow   KNIGHT ` e `hollow knight` compartilham a entrada). Um resultado com alguma
  loja em falha é devolvido, mas nunca vai para o cache.
- **Lojas degradadas.** `storefront_statuses` informa `ok`, `timeout`, `rate_limited`, `error`
  ou `skipped` por loja e moeda; `partial_failure` é `true` quando alguma loja falhou.
- **Rate limit.** Por padrão, 10 requisições por chamador a cada 60 segundos
  (`COMPARE_RATE_LIMIT_REQUESTS`, `COMPARE_RATE_LIMIT_WINDOW_SECONDS`); acima do limite a API
  responde `429` com `Retry-After`.
- **A Nuuvem é opcional.** A Nuuvem só cobra em BRL, e o `www.nuuvem.com` hoje responde a
  clientes que não são navegadores com um desafio anti-bot. `NUUVEM_ENABLED` tem padrão `false`:
  a busca informa a Nuuvem como `skipped`, e as cotações agendadas de listagens da Nuuvem falham
  na hora, sem enviar requisição. Defina a variável do Terraform `nuuvem_enabled = true` quando a
  loja voltar a responder JSON.
- **A Epic Games Store** é consultada via `store.epicgames.com/graphql`.

## Workflow de alertas no n8n

`workflows/n8n/deal-alert-dispatcher.json` vem **inativo**. Cada execução:

1. roda a cada **30 minutos** e busca `GET /api/v1/alerts/pending?limit=20&max_attempts=5`
   (a API ignora entregas em backoff ou em `dead_letter`);
2. expande cada alerta em um item por entrega despachável (`discord`, `telegram`) e formata os
   preços a partir de centavos inteiros, sem floats, acrescentando a linha de
   `cross_store_context` na mesma moeda quando o alerta a tem;
3. envia as entregas **uma por vez, com pausa de 1 segundo** (Loop Over Items + Wait), para
   respeitar os rate limits do Discord e do Telegram;
4. verifica o Telegram explicitamente: o nó **Verify Telegram response** só confirma
   `delivered` para uma resposta 2xx cujo corpo tenha `ok === true` e um `message_id`; qualquer
   outra coisa é falha;
5. confirma cada canal via `POST /api/v1/alerts/{alert_id}/deliveries/{channel}`. Um ack de
   falha leva só um resumo sanitizado, como `Discord webhook HTTP 502` ou
   `Telegram Bot API HTTP 403 (error_code=403)`, nunca URLs de webhook, tokens de bot, IDs de chat
   nem erros brutos, porque o `last_error` é de leitura pública.

O timeout de execução é de 300 s. Com os canais saudáveis, um lote cheio (20 alertas × 2 canais
com a pausa) leva cerca de 1–2 minutos. Uma queda de preço qualificada é notificada em até cerca
de 30 minutos após a coleta (SC-005).

### Importação e configuração

1. No n8n, vá em **Workflows → Import from File** e selecione `deal-alert-dispatcher.json`.
2. Crie três credenciais. Nenhum segredo fica no arquivo do workflow.
   - **Discord Webhook** chamada `SpawnOps Discord webhook`: a URL do webhook do canal.
   - **Telegram API** chamada `SpawnOps Telegram bot`: o token do bot gerado pelo @BotFather.
   - **Header Auth** chamada `SpawnOps operator API token`: nome `Authorization`, valor
     `Bearer <OPERATOR_API_TOKEN>`.
3. Abra o nó **Workflow configuration** e defina:
   - `api_base_url`: a URL do `analytics-py` (output `analytics_uri` do Terraform);
   - `telegram_chat_id`: o ID do chat ou canal de destino.
4. Abra cada nó de envio/report e confirme que ele aponta para a credencial correspondente.

### Smoke test ao vivo antes da ativação (obrigatório)

Rode estas verificações com **Execute workflow** antes de ativar o agendamento:

1. **Obtenha um alerta pendente.** Cadastre (ou faça `PATCH` em) uma listagem com
   `target_price_cents` igual ou acima do preço atual e rode uma coleta
   (`gcloud scheduler jobs run collector-go-collect --location="$REGION"` em produção). O
   primeiro snapshot da listagem dispara `target_price_reached`. Confirme que o alerta aparece em
   `GET /api/v1/alerts/pending`.
2. **Caminho de falha.** Quebre temporariamente um canal: aponte a credencial do Discord para um
   webhook inválido ou defina `telegram_chat_id` como um chat que o bot não alcança. Execute o
   workflow e confirme que:
   - o canal saudável recebe ack `delivered` e o quebrado, `failed`;
   - o `last_error` da entrega com falha é um rótulo curto e sanitizado, sem URL, token nem stack
     trace, por exemplo `Telegram Bot API HTTP 400 (error_code=400)` ou
     `Discord webhook delivery failed` (o Discord só às vezes expõe o status HTTP);
   - a entrega com falha tem um `next_retry_at` 5 minutos à frente, e o alerta sai de
     `/alerts/pending` até lá (após 5 tentativas com falha ela vira `dead_letter`).
3. **Entrega válida.** Restaure a credencial e a configuração corretas, espere o
   `next_retry_at` passar (ou teste com um alerta novo) e execute de novo. Confirme que:
   - a mensagem chega com os preços corretos, por exemplo `R$ 124,95` ou `US$ 4.99`;
   - o `GET /api/v1/alerts` mostra as duas entregas como `delivered`;
   - o alerta sai de `/alerts/pending`.
4. Só então coloque o workflow em **Active**.

## Bot de comandos do Telegram no n8n

`workflows/n8n/telegram-command-bot.json` vem **inativo** e só responde ao chat do dono:

| Comando | O que faz |
| --- | --- |
| `/price <jogo>` ou `/preco <jogo>` | Chama `GET /api/v1/prices/compare` e responde com as 5 melhores ofertas por moeda, selos (monitorado, bate o menor preço histórico), lojas degradadas e links diretos |
| `/watch <loja> <external_id> <BRL\|USD> <target_price_cents>` | Chama `POST /api/v1/catalog/watch` para criar ou atualizar uma listagem monitorada, por exemplo `/watch nuuvem cyberpunk-2077 BRL 7500` |

Qualquer outro texto do dono recebe uma dica curta de uso. Uma mensagem de qualquer outro chat
para no nó **Owner chat only**, sem chamada à API, sem resposta e sem mudança.

Configuração antes de ativar:

1. Importe `telegram-command-bot.json`. O trigger do Telegram exige o n8n em uma URL HTTPS
   pública.
2. Credenciais: **Telegram API** `SpawnOps Telegram bot` (trigger e respostas) e **Header Auth**
   `SpawnOps operator API token` (para o `/watch`).
3. Em **Workflow configuration**, defina `api_base_url` e `owner_chat_id` (o ID numérico do seu
   chat), e coloque o mesmo ID em *Restrict to Chat IDs* no trigger.
4. Faça o smoke test a partir do chat do dono (`/price hades`, `/watch ...`) e de um segundo chat,
   que não pode receber resposta, antes de ativar. Nunca compartilhe URLs ou exports do workflow:
   o n8n deriva o secret do webhook do Telegram a partir do ID do workflow gerado na importação.

## Deploy em produção (bootstrap do Terraform em duas etapas)

Tudo é provisionado pelo Terraform em `infra/terraform/environments/prod/`, e as imagens das
aplicações são publicadas pelo `.github/workflows/deploy.yml` via Workload Identity Federation,
sem chaves. O WIF confia apenas na branch `main` de `Jos3Vitor34/spawn-ops`, então o código de
deploy precisa estar na `main` primeiro.

Pré-requisitos: um projeto GCP com faturamento ativo, `gcloud` autenticado como owner do projeto
(`gcloud auth login` e `gcloud auth application-default login`), Terraform 1.9+, `openssl`, o
GitHub CLI `gh` autenticado com permissão de admin no repositório (para o `gh variable set`) e um
projeto Neon com um banco PostgreSQL 16.

```bash
export PROJECT_ID=<id-do-projeto-gcp>
export REGION=us-central1
export STATE_BUCKET=${PROJECT_ID}-tfstate
gcloud config set project "$PROJECT_ID"
```

### Etapa 1: crie o bucket de state do Terraform (uma única vez)

```bash
gcloud storage buckets create "gs://${STATE_BUCKET}" --location="$REGION" \
  --uniform-bucket-level-access --public-access-prevention
gcloud storage buckets update "gs://${STATE_BUCKET}" --versioning

cd infra/terraform/environments/prod
terraform init -backend-config="bucket=${STATE_BUCKET}"
```

### Etapa 2: apply parcial (APIs, secrets vazios, service accounts, WIF)

```bash
terraform apply -var="project_id=${PROJECT_ID}" -var="region=${REGION}" \
  -target=google_project_service.apis \
  -target=module.storage_secrets \
  -target=module.iam_wif
```

Esse apply habilita as APIs e cria os secrets do Secret Manager (sem versões), o bucket do
catálogo, as cinco service accounts e o pool e provider do WIF. O Terraform avisa que `-target`
é para uso excepcional; aqui isso é esperado.

### Etapa 3: adicione as três versões de secret

O Cloud Run se recusa a criar uma revisão que referencia um secret sem versão, então preencha os
secrets antes do apply completo. Leia cada valor do prompt, para que nunca vá parar no histórico
do shell nem em arquivo:

```bash
read -rsp 'URL pooled do Neon: ' NEON_POOLED_URL; echo
printf '%s' "$NEON_POOLED_URL" | tr -d '\r\n' | gcloud secrets versions add NEON_DATABASE_URL --data-file=-
read -rsp 'URL direta do Neon: ' NEON_DIRECT_URL; echo
printf '%s' "$NEON_DIRECT_URL" | tr -d '\r\n' | gcloud secrets versions add NEON_DIRECT_DATABASE_URL --data-file=-
openssl rand -hex 32 | tr -d '\r\n' | gcloud secrets versions add OPERATOR_API_TOKEN --data-file=-
unset NEON_POOLED_URL NEON_DIRECT_URL
```

- `NEON_DATABASE_URL`: a connection string **pooled** (`-pooler`) do Neon, usada em runtime.
- `NEON_DIRECT_DATABASE_URL`: a connection string **direta** do Neon, usada só pelas migrações do
  Alembic no `deploy.yml`.
- URLs padrão `postgresql://…?sslmode=require` funcionam; o serviço as normaliza para o asyncpg.
- Todo valor passa por `tr -d '\r\n'` antes de chegar ao Secret Manager. No Windows (Git Bash,
  WSL lendo arquivos do Windows, valores colados de apps do Windows) um CR ou LF perdido seria
  gravado como parte do secret, o que corrompe as URLs do banco e faz toda requisição de
  operador falhar na comparação em tempo constante do `OPERATOR_API_TOKEN`. Para conferir um
  valor gravado sem exibi-lo, rode
  `gcloud secrets versions access latest --secret=OPERATOR_API_TOKEN | tr -cd '\r\n' | wc -c`;
  o resultado deve ser `0`.
- Guarde o token de operador no seu gerenciador de senhas. O n8n e os operadores precisam dele, e
  você pode lê-lo de volta com `gcloud secrets versions access latest --secret=OPERATOR_API_TOKEN`.

### Etapa 4: apply completo

```bash
terraform apply -var="project_id=${PROJECT_ID}" -var="region=${REGION}"
```

Esse apply cria:

- o Artifact Registry;
- os dois serviços Cloud Run, com uma imagem placeholder pública cujos campos de imagem e de
  client o Terraform passa a ignorar;
- o Pub/Sub: o tópico, a DLQ, a assinatura pull da DLQ, a assinatura push com OIDC e a
  `roles/iam.serviceAccountTokenCreator` para o service agent do Pub/Sub na `sa-pubsub-push`;
- o job do Cloud Scheduler;
- a `roles/run.invoker` no `collector-go` para a service account do `analytics-py`, e as
  configurações da Fase 2 (`COLLECTOR_SEARCH_URL` ligada à URL do coletor, `NUUVEM_ENABLED`, os
  intervalos de rate limit da Epic e da Nuuvem, `SEARCH_STOREFRONT_TIMEOUT`,
  `COMPARE_RATE_LIMIT_*`), todas ajustáveis por variáveis do Terraform.

Se uma API recém-habilitada ou um service agent ainda não estiver pronto, espere um minuto e rode
o apply de novo.

### Etapa 5: configure o GitHub e faça o deploy

Defina as **variables** do repositório (não secrets) a partir dos outputs do Terraform:

```bash
gh variable set GCP_PROJECT_ID --body "$PROJECT_ID"
gh variable set GCP_WORKLOAD_IDENTITY_PROVIDER --body "$(terraform output -raw workload_identity_provider)"
gh variable set GCP_DEPLOY_SERVICE_ACCOUNT --body "$(terraform output -raw github_deploy_service_account)"
gh variable set ARTIFACT_REGISTRY_REPOSITORY --body "$(terraform output -raw artifact_registry_repository)"
gh variable set GCP_REGION --body "$REGION"   # opcional, padrão us-central1
```

O `deploy.yml` roda automaticamente depois de um CI bem-sucedido em um push na `main`. Você também
pode dispará-lo manualmente com `gh workflow run deploy.yml --ref main`. Ele se autentica via WIF,
faz o build das duas imagens, barra vulnerabilidades com `trivy image` (HIGH/CRITICAL), faz o push, roda
`alembic upgrade head` na URL direta do Neon, faz o deploy das revisões com `min-instances=0`
(`collector-go`: no máximo 2 instâncias, concurrency 8, igual ao Terraform) e verifica a proteção
de scale-to-zero.

### Etapa 6: verifique a produção

Cadastre pelo menos um jogo antes da primeira coleta; até lá o coletor não tem manifesto e o ciclo
falha. O token é passado por um descritor de arquivo, então nunca aparece na lista de processos:

```bash
ANALYTICS_URL=$(terraform output -raw analytics_uri)
curl -fsS "$ANALYTICS_URL/health"

OPERATOR_TOKEN=$(gcloud secrets versions access latest --secret=OPERATOR_API_TOKEN | tr -d '\r\n')
curl -fsS -X POST "$ANALYTICS_URL/api/v1/games" \
  -H @<(printf 'Authorization: Bearer %s\n' "$OPERATOR_TOKEN") \
  -H 'Content-Type: application/json' \
  -d '{"title":"Elden Ring","listings":[{"storefront":"steam","external_id":"1245620","store_url":"https://store.steampowered.com/app/1245620/","currency":"BRL","target_price_cents":15000}]}'
unset OPERATOR_TOKEN

gcloud scheduler jobs run collector-go-collect --location="$REGION"        # um ciclo de coleta agora
gcloud logging read 'resource.type="cloud_run_revision" AND jsonPayload.trace_id:*' --limit=20 --freshness=15m
gcloud pubsub subscriptions pull raw-game-prices-dlq-pull --limit=5        # deve vir vazio
curl -fsS "$ANALYTICS_URL/api/v1/prices/compare?q=hollow%20knight" | jq '{cache_hit, partial_failure, storefront_statuses}'
```

Depois importe os workflows do n8n e faça os smoke tests descritos em
[Workflow de alertas no n8n](#workflow-de-alertas-no-n8n) e
[Bot de comandos do Telegram no n8n](#bot-de-comandos-do-telegram-no-n8n).

## Quality gates

Todos os gates precisam passar antes de um commit ou merge. O CI os aplica em
`.github/workflows/ci.yml`.

```bash
# Go (services/collector-go/)
go vet ./... && golangci-lint run && go test -race ./... && govulncheck ./...

# Python (services/analytics-py/, com o PostgreSQL do docker compose rodando)
uv sync --extra dev
uv run ruff check . && uv run ruff format --check . && uv run mypy --strict . && uv run pytest --cov --cov-fail-under=85 && uv run pip-audit

# Terraform (infra/terraform/)
terraform fmt -check -recursive
for dir in modules/* environments/prod; do
  terraform -chdir="$dir" init -backend=false -input=false && terraform -chdir="$dir" validate || break
done
trivy config .

# Repositório
gitleaks detect --source . && trivy fs .
trivy image --exit-code 1 --severity HIGH,CRITICAL --ignore-unfixed <imagem>   # mesmo gate que o deploy.yml roda antes de todo push
```

## Modelo de segurança

- **Nenhuma credencial estática.** Não há chaves de service account, e o CI/CD usa o OIDC do
  GitHub com Workload Identity Federation, restrito à branch `main` deste repositório. Os secrets
  de runtime ficam só no Secret Manager, cada um legível apenas pela identidade que precisa dele.
- **Fronteiras autenticadas.**
  - `/internal/collect` e `/internal/v1/search`: IAM do Cloud Run (`roles/run.invoker` só para
    as service accounts do scheduler e do `analytics-py`; a `roles/run.developer` da service
    account de deploy também inclui invoke).
  - `/internal/pubsub/price-collected`: verificação do JWT OIDC do Google (assinatura, issuer,
    audience e e-mail da service account).
  - Escritas de operador e acks de entrega: token Bearer comparado em tempo constante.
- **Validação estrita.** Todo payload passa por validação de schema (modo strict do Pydantic,
  contratos JSON Schema) antes de qualquer mudança de estado, incluindo a allowlist HTTPS de
  `store_url` por loja.
- **Proteção contra abuso.** O endpoint público de comparação tem rate limit por chamador e cache
  de 20 minutos, então não serve para martelar as lojas. O bot do Telegram ignora todo chat que
  não seja o do dono.
- **Cadeia de suprimentos.** Os pipelines rodam `govulncheck`, `pip-audit`, `gitleaks`,
  `trivy fs`, `trivy config` e `trivy image`. Os containers rodam como non-root (o coletor em
  distroless).

## Desenvolvimento orientado a especificação

Este repositório segue o [Spec Kit](https://github.com/github/spec-kit). Os artefatos de design da
Fase 1 estão em [`specs/001-game-price-radar/`](specs/001-game-price-radar/) e os da Fase 2 em
[`specs/002-multistore-price-comparison/`](specs/002-multistore-price-comparison/): spec, plan,
decisões de pesquisa, modelo de dados, contratos, tasks e quickstart. As regras de governança
estão na constituição do projeto,
[`.specify/memory/constitution.md`](.specify/memory/constitution.md).

## Licença

Licenciado sob a [Apache License 2.0](LICENSE).
