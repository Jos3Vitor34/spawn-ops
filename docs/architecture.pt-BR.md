# Arquitetura, invariantes de dados, FinOps e segurança

> English: [architecture.md](architecture.md)

O diagrama está no [README](../README.pt-BR.md#arquitetura). Esta página explica as fronteiras e as garantias por trás dele.

## Fluxo de dados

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
