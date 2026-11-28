# SpawnOps — Radar de Preços de Jogos

> English: [README.md](README.md)

O SpawnOps acompanha preços de jogos em lojas digitais (Steam e GOG na Fase 1), mantém um
histórico de preços exato em centavos inteiros por moeda, detecta promoções reais (menor preço
histórico, preço-alvo atingido, queda de preço com grande desconto) e notifica no Discord e no Telegram,
sem enviar o mesmo alerta duas vezes.

É um **monorepo poliglota 100% serverless e orientado a eventos no Google Cloud**, projetado para
custar **menos de US$ 10,00/mês** (projeção de US$ 0,00–1,50).

---

## Sumário

1. [Arquitetura](#arquitetura)
2. [Fronteiras poliglotas](#fronteiras-poliglotas)
3. [Invariantes de dados e financeiros](#invariantes-de-dados-e-financeiros)
4. [FinOps: serverless abaixo de US$ 10/mês](#finops-serverless-abaixo-de-us-10mês)
5. [Estrutura do repositório](#estrutura-do-repositório)
6. [Desenvolvimento local](#desenvolvimento-local)
7. [Endpoints da API](#endpoints-da-api)
8. [Workflow de alertas no n8n](#workflow-de-alertas-no-n8n)
9. [Deploy em produção (bootstrap do Terraform em duas etapas)](#deploy-em-produção-bootstrap-do-terraform-em-duas-etapas)
10. [Quality gates](#quality-gates)
11. [Modelo de segurança](#modelo-de-segurança)
12. [Desenvolvimento orientado a especificação](#desenvolvimento-orientado-a-especificação)
13. [Licença](#licença)

---

## Arquitetura

```mermaid
flowchart TD
    SCHED["Cloud Scheduler<br/>0 */6 * * * (OIDC)"] -->|POST /internal/collect| COL
    GCS[("GCS<br/>active-listings.json")] -->|lê o catálogo| COL
    COL["collector-go<br/>Go 1.26, Cloud Run min=0, max=1, concurrency=1"] -->|HTTPS com rate limit| STORES["Steam / GOG<br/>BRL + USD"]
    COL -->|PriceCollectedEvent v1.0| TOPIC[["Pub/Sub: raw-game-prices"]]
    TOPIC -->|push com OIDC| ANA["analytics-py<br/>Python 3.12, FastAPI, Cloud Run min=0"]
    TOPIC -.->|após 5 tentativas com falha| DLQ[["raw-game-prices-dlq"]]
    ANA --> NEON[("Neon serverless<br/>PostgreSQL 16")]
    ANA -->|exporta após escritas no catálogo| GCS
    N8N["n8n<br/>deal-alert-dispatcher"] -->|"GET /api/v1/alerts/pending (a cada 30 min)"| ANA
    N8N -->|"1 entrega/s"| DISCORD["Discord"]
    N8N -->|"1 entrega/s"| TELEGRAM["Telegram"]
    N8N -->|ack por canal| ANA
```

O mesmo fluxo em texto:

```text
Cloud Scheduler (0 */6 * * *, OIDC)
  └─► POST /internal/collect ──► collector-go (Cloud Run, min=0, max=1, concurrency=1)
                                    │ lê active-listings.json do GCS (R-001)
                                    │ HTTP com rate limit: Steam (intervalo de 2s) e GOG (intervalo de 500ms)
                                    ▼ publica PriceCollectedEvent
                         Pub/Sub: raw-game-prices (DLQ: raw-game-prices-dlq, máx. 5 tentativas)
                                    │ push com OIDC → POST /internal/pubsub/price-collected
                                    ▼
                         analytics-py (Cloud Run, min=0)
                                    ├─► Neon serverless PostgreSQL 16
                                    ├─► GCS active-listings.json (exportado após escritas no catálogo)
                                    └─◄ n8n consulta alertas pendentes a cada 30 min ──► Discord e Telegram
```

## Fronteiras poliglotas

| Componente | Caminho | Responsabilidade |
| --- | --- | --- |
| `collector-go` | `services/collector-go/` | Apenas coleta HTTP concorrente de preços: worker pool limitado por loja, rate limiters por domínio, backoff exponencial com full jitter. Lê o catálogo do manifesto no GCS e publica no Pub/Sub. |
| `analytics-py` | `services/analytics-py/` | Lógica de domínio, persistência e APIs REST: FastAPI, Pydantic v2 (strict), SQLAlchemy 2.0 assíncrono, Alembic. Roda o motor de promoções, ingere eventos de forma idempotente, exporta o manifesto do catálogo e serve as APIs de operador e públicas. |
| Pub/Sub | `raw-game-prices` + `raw-game-prices-dlq` | O **único** canal entre os dois serviços. As entregas push levam tokens OIDC assinados pelo Google. |
| Cloud Scheduler | `infra/terraform/modules/scheduler` | Dispara uma coleta a cada 6 horas. |
| n8n | `workflows/n8n/` | Orquestração de alertas e notificações de saída para Discord/Telegram. |
| Terraform | `infra/terraform/` | Todos os recursos GCP, IAM e Workload Identity Federation. Sem click-ops. |

**Zero acoplamento síncrono (R-001):** o `collector-go` nunca chama o `analytics-py` por HTTP.
Quando o catálogo muda, o `analytics-py` exporta `active-listings.json` para o GCS, e o coletor lê
esse manifesto no início de cada ciclo.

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
- **Observabilidade.** Os dois serviços geram logs JSON estruturados (`log/slog` e `structlog`)
  com `trace_id` e `event_id` em toda entrada. Os dois IDs são propagados pelo Pub/Sub como
  atributos da mensagem.

## FinOps: serverless abaixo de US$ 10/mês

| Componente | Configuração | Uso esperado | Custo est. (USD/mês) |
| --- | --- | --- | --- |
| Cloud Run `collector-go` | min 0, max 1, concurrency 1, timeout 630s, 256Mi, 1 vCPU | 120 execuções/mês × ~30s | $0,00 (free tier) |
| Cloud Run `analytics-py` | min 0, max 5, 512Mi, 1 vCPU | ~2.500–5.000 requisições/mês (inclui o polling do n8n a cada 30 min) | $0,00 (free tier) |
| Cloud Scheduler | 1 job (`0 */6 * * *`) | 1 job | $0,00 (3 jobs grátis) |
| Pub/Sub | tópico + DLQ + assinatura pull da DLQ | < 100 MB/mês | $0,00 (10 GB grátis) |
| Cloud Storage | `active-listings.json` | < 1 MB | $0,00 |
| Secret Manager | 3 versões de secret ativas | < 1.000 acessos/mês | $0,00 (6 versões grátis) |
| Artifact Registry | 2 imagens, mantém as 3 versões mais recentes | < 0,4 GB | $0,00 (0,5 GB grátis) |
| Neon PostgreSQL 16 | free tier, endpoint `-pooler` | ~35 MB, ~30–35 CU-h/mês | $0,00 (0,5 GB / 190 CU-h grátis) |
| Contingência | logging / egress | mínimo | $0,00–1,50 |
| **Total** | **scale-to-zero em tudo** | | **$0,00–1,50** |

Proteções: todo serviço Cloud Run roda com `min-instances=0`, e o `deploy.yml` falha se um deploy
deixar um mínimo diferente de zero. Não há Cloud SQL nem computação sempre ligada. O polling do
n8n roda a cada 30 minutos com `limit=20`, para o Neon poder suspender automaticamente entre as
consultas.

## Estrutura do repositório

```text
services/collector-go/     Coletor em Go (cmd/collector, internal/{adapter,catalog,collector,config,domain,httpserver,publisher})
services/analytics-py/     Serviço FastAPI (src/spawnops_analytics/{api,core,db,schemas,services}, alembic/, tests/)
workflows/n8n/             deal-alert-dispatcher.json (vem inativo)
infra/terraform/           modules/{iam-wif,storage-secrets,pubsub,cloud-run,scheduler} + environments/prod
.github/workflows/         ci.yml (todos os gates + scanners), deploy.yml (deploy sem chaves via WIF)
specs/001-game-price-radar/ spec, plan, research, modelo de dados, contratos, tasks, quickstart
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
```

`collector-go`:

```bash
CATALOG_MANIFEST_PATH=../../.local/active-listings.json
PUBSUB_EMULATOR_HOST=127.0.0.1:8085
GCP_PROJECT_ID=spawnops-local
PUBSUB_TOPIC_ID=raw-game-prices
MAX_CONCURRENCY=10
```

Nenhum dos serviços lê o `.env.local` sozinho. Exporte-o em cada terminal antes de iniciar um
serviço; os caminhos relativos do manifesto supõem que você depois entre no diretório do serviço:

```bash
set -a; . ./.env.local; set +a   # a partir da raiz do repositório
```

Os dois serviços falham de forma segura no Cloud Run (`K_SERVICE` definido) quando encontram
configurações exclusivamente locais:
- o `analytics-py` recusa `PUBSUB_OIDC_VERIFY=false`;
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
[`specs/001-game-price-radar/quickstart.md`](specs/001-game-price-radar/quickstart.md).

## Endpoints da API

`analytics-py` ([contrato OpenAPI](specs/001-game-price-radar/contracts/analytics-api.openapi.yaml)):

| Método | Caminho | Auth | Finalidade |
| --- | --- | --- | --- |
| `GET` | `/health` | pública | Liveness e readiness (use este caminho na URL pública do Cloud Run) |
| `GET` | `/healthz` | pública | Mesma verificação, mantida por compatibilidade; o Google Front End responde 404 a ela nas URLs públicas do Cloud Run |
| `GET` | `/api/v1/games` | pública | Lista jogos e listagens monitorados |
| `POST` | `/api/v1/games` | operador | Cadastra um jogo com listagens opcionais |
| `POST` | `/api/v1/games/{game_id}/listings` | operador | Adiciona uma listagem de loja |
| `PATCH` | `/api/v1/listings/{listing_id}` | operador | Pausa/retoma uma listagem ou altera/remove seu preço-alvo |
| `GET` | `/api/v1/games/{game_id}/history` | pública | Histórico cronológico de preços |
| `GET` | `/api/v1/deals` | pública | Promoções atuais agrupadas e ranqueadas por moeda |
| `GET` | `/api/v1/alerts` | pública | Alertas e status de entrega por canal |
| `GET` | `/api/v1/alerts/pending` | pública | Entregas pendentes ou reenviáveis para o n8n (mais antigas primeiro, `limit`) |
| `POST` | `/api/v1/alerts/{alert_id}/deliveries/{channel}` | operador | Ack de entrega do n8n (`delivered` / `failed` + `error_message` sanitizado) |
| `POST` | `/internal/pubsub/price-collected` | OIDC do Google | Endpoint push do Pub/Sub (verifica assinatura, issuer, audience e e-mail da SA) |

"operador" significa `Authorization: Bearer <OPERATOR_API_TOKEN>`, comparado em tempo constante.

`collector-go` ([contrato interno](specs/001-game-price-radar/contracts/collector-internal.openapi.yaml)):
`GET /healthz` e `POST /internal/collect`. Em produção o coletor usa ingress somente interno e
exige `roles/run.invoker`, que só a service account do Cloud Scheduler tem.

## Workflow de alertas no n8n

`workflows/n8n/deal-alert-dispatcher.json` vem **inativo**. Cada execução:

1. roda a cada **30 minutos** e busca `GET /api/v1/alerts/pending?limit=20&max_attempts=5`;
2. expande cada alerta em um item por entrega despachável (`discord`, `telegram`) e formata os
   preços a partir de centavos inteiros, sem floats;
3. envia as entregas **uma por vez, com pausa de 1 segundo** (Loop Over Items + Wait), para
   respeitar os rate limits do Discord e do Telegram;
4. confirma cada canal via `POST /api/v1/alerts/{alert_id}/deliveries/{channel}`. Um ack de
   falha leva só um resumo sanitizado, como `Discord webhook delivery failed` ou
   `Telegram Bot API HTTP 400`, nunca URLs de webhook, tokens de bot nem erros brutos, porque o
   `last_error` é de leitura pública.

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
     trace. Na prática costuma ser `Discord webhook delivery failed` ou
     `Telegram Bot API delivery failed`; o rótulo só inclui o status HTTP quando o n8n o expõe;
   - o alerta continua em `/alerts/pending` para nova tentativa (até `max_attempts=5`).
3. **Entrega válida.** Restaure a credencial e a configuração corretas e execute de novo.
   Confirme que:
   - a mensagem chega com os preços corretos, por exemplo `R$ 124,95` ou `US$ 4.99`;
   - o `GET /api/v1/alerts` mostra as duas entregas como `delivered`;
   - o alerta sai de `/alerts/pending`.
4. Só então coloque o workflow em **Active**.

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
- o job do Cloud Scheduler.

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
`alembic upgrade head` na URL direta do Neon, faz o deploy das revisões com `min-instances=0` e
verifica a proteção de scale-to-zero.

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
```

Depois importe o workflow do n8n e faça o smoke test descrito em
[Workflow de alertas no n8n](#workflow-de-alertas-no-n8n).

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
  - `/internal/collect`: IAM do Cloud Run.
  - `/internal/pubsub/price-collected`: verificação do JWT OIDC do Google (assinatura, issuer,
    audience e e-mail da service account).
  - Escritas de operador e acks de entrega: token Bearer comparado em tempo constante.
- **Validação estrita.** Todo payload passa por validação de schema (modo strict do Pydantic,
  contratos JSON Schema) antes de qualquer mudança de estado.
- **Cadeia de suprimentos.** Os pipelines rodam `govulncheck`, `pip-audit`, `gitleaks`,
  `trivy fs`, `trivy config` e `trivy image`. Os containers rodam como non-root (o coletor em
  distroless).

## Desenvolvimento orientado a especificação

Este repositório segue o [Spec Kit](https://github.com/github/spec-kit). Os artefatos de design da
Fase 1 estão em [`specs/001-game-price-radar/`](specs/001-game-price-radar/): spec, plan,
decisões de pesquisa, modelo de dados, contratos, tasks e quickstart. As regras de governança
estão na constituição do projeto,
[`.specify/memory/constitution.md`](.specify/memory/constitution.md).

## Licença

Licenciado sob a [Apache License 2.0](LICENSE).
