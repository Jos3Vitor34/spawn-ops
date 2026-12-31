# Desenvolvimento local e quality gates

> English: [local-development.md](local-development.md)

Rode os serviços localmente com PostgreSQL 16 e o emulador do Pub/Sub, depois rode os mesmos gates do CI.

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

```bash
cp .env.example .env.local   # a partir da raiz do repositório
```

O [`.env.example`](../.env.example) lista as configurações dos serviços, com padrões só para uso
local que funcionam com o `docker-compose.yml`. O git ignora o `.env.local`. Nunca commite
credenciais reais.

Nenhum serviço lê o `.env.local` sozinho. Exporte-o em cada terminal antes de iniciar um
serviço; os caminhos relativos do manifesto supõem que você depois entre no diretório do serviço:

```bash
set -a; . ./.env.local; set +a   # a partir da raiz do repositório
```

Os serviços falham de forma segura no Cloud Run (`K_SERVICE` definido) quando encontram
configurações exclusivamente locais:
- o `analytics-py` recusa `PUBSUB_OIDC_VERIFY=false` e `COLLECTOR_OIDC_ENABLED=false`;
- o `collector-go` recusa `CATALOG_MANIFEST_PATH`, `PUBSUB_EMULATOR_HOST` e
  `STORAGE_EMULATOR_HOST`;
- o `telegram-bot-go` recusa `ALLOW_INSECURE_ANALYTICS_URL=true`.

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

Suba o `telegram-bot-go` e envie um comando como o Telegram faria:

```bash
# Terminal 4: telegram-bot-go (a partir da raiz do repositório)
set -a; . ./.env.local; set +a
cd services/telegram-bot-go
PORT=8081 go run ./cmd/telegram-bot

# Qualquer terminal com o .env.local exportado (passo 2)
curl -X POST http://127.0.0.1:8081/webhook/telegram \
  -H "X-Telegram-Bot-Api-Secret-Token: ${TELEGRAM_WEBHOOK_SECRET}" \
  -d '{"update_id":1,"message":{"chat":{"id":123456789},"text":"/price hades"}}'
```

Ele responde `{"ok":true}`. Com o token falso do `.env.example`, o Telegram recusa a resposta e o log
mostra `telegram_reply_failed`. Para ver as respostas, defina no `.env.local` o `TELEGRAM_BOT_TOKEN` e o
`TELEGRAM_OWNER_CHAT_ID` de um bot de teste seu e do seu chat com ele. Repita a requisição com outro
`update_id`, porque o bot ignora um que já viu.

Os cenários completos de validação ponta a ponta (catálogo e autenticação, coleta e correlação de
logs, ingestão idempotente e supressão de alertas, consultas agrupadas por moeda e acks de
entrega) estão em
[`specs/001-game-price-radar/quickstart.md`](../specs/001-game-price-radar/quickstart.md). Os
cenários da Fase 2 (comparação, cache e rate limit, contexto de outras lojas, `/watch`, backoff
de novas tentativas, `dead_letter` e a allowlist de URLs) estão em
[`specs/002-multistore-price-comparison/quickstart.md`](../specs/002-multistore-price-comparison/quickstart.md).

## Quality gates

Todos os gates precisam passar antes de um commit ou merge. O CI os aplica em
`.github/workflows/ci.yml`. O CodeQL roda só no GitHub (`.github/workflows/codeql.yml`) e envia os
resultados para o code scanning.

```bash
# Go (em services/collector-go/ e em services/telegram-bot-go/)
# O CI também exige pelo menos 85% de cobertura total de statements em cada um
go vet ./... && golangci-lint run && go test -race -cover ./... && govulncheck ./...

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
