# Arquitetura, invariantes de dados, FinOps e segurança

> English: [architecture.md](architecture.md)

O diagrama está no [README](../README.pt-BR.md#arquitetura). Esta página explica as fronteiras e as garantias por trás dele.

## Fluxo de dados

```text
Cloud Scheduler (0 */6 * * *, OIDC)
  └─► POST /internal/collect ──► collector-go (Cloud Run, min=0, max=2, concurrency=8)
                                    │ lê active-listings.json do GCS (R-001)
                                    │ HTTP com rate limit: Steam (2s), GOG (500ms), Epic (1s)
                                    ▼ publica PriceCollectedEvent
                         Pub/Sub: raw-game-prices (DLQ: raw-game-prices-dlq, máx. 5 tentativas)
                                    │ push com OIDC → POST /internal/pubsub/price-collected
                                    ▼
                         analytics-py (Cloud Run, min=0)
                                    ├─► Neon serverless PostgreSQL 16
                                    ├─► GCS active-listings.json (exportado após escritas no catálogo)
                                    ├─◄ n8n consulta alertas pendentes ──► Discord e Telegram
                                    ├─◄ telegram-bot-go: /price, /preco, /watch (só o chat do dono)
                                    └─► GET /internal/v1/search no collector-go (só em cache miss, OIDC)

Cloud Scheduler (15 */6 * * *, OIDC)
  └─► POST /webhook/spawnops-dispatch-alerts ──► n8n (Cloud Run, min=0, max=1, cpu_idle=true)
                                                   └─► Neon serverless PostgreSQL 16 (banco `n8n`)

Bot API do Telegram (header secret)
  └─► POST /webhook/telegram ──► telegram-bot-go (Cloud Run, min=0, max=1, cpu_idle=true)
                                    ├─► analytics-py (comparação pública, cadastro de operador)
                                    └─► sendMessage do Telegram (a resposta)
```

## Fronteiras poliglotas

| Componente | Caminho | Responsabilidade |
| --- | --- | --- |
| `collector-go` | `services/collector-go/` | Todo o I/O HTTP com as lojas: a coleta agendada (worker pool limitado por loja, rate limiters por domínio, backoff exponencial com full jitter) e a busca sob demanda somente leitura `GET /internal/v1/search` (4 s por loja, resultado parcial em timeout ou throttling). Lê o catálogo do manifesto no GCS e publica no Pub/Sub. |
| `analytics-py` | `services/analytics-py/` | Lógica de domínio, persistência e APIs REST: FastAPI, Pydantic v2 (strict), SQLAlchemy 2.1+ assíncrono, Alembic. Roda o motor de promoções, ingere eventos de forma idempotente, exporta o manifesto do catálogo, guarda comparações em cache por 20 minutos e serve as APIs de operador e públicas. |
| `telegram-bot-go` | `services/telegram-bot-go/` | Os comandos do Telegram restritos ao dono. Autentica o webhook, chama dois endpoints do `analytics-py` e responde. Não tem acesso às lojas, ao `collector-go`, ao banco, ao Pub/Sub nem ao Cloud Storage. |
| Pub/Sub | `raw-game-prices` + `raw-game-prices-dlq` | O **único** canal de ingestão de preços e alertas entre o `collector-go` e o `analytics-py`. As entregas push levam tokens OIDC assinados pelo Google. |
| Cloud Scheduler | `infra/terraform/modules/scheduler` | Dispara uma coleta a cada 6 horas e o despacho de alertas do n8n 15 minutos depois de cada coleta. |
| n8n | `workflows/n8n/` (workflows), `infra/terraform/modules/cloud-run` (serviço) | Orquestração de alertas e notificações de saída para Discord/Telegram. Roda no Cloud Run e guarda o estado num banco Neon próprio. |
| Cloud Monitoring | `infra/terraform/modules/monitoring` | Quatro políticas de alerta, o canal de e-mail do operador e um dashboard de operação. Só lê métricas que a GCP já exporta. |
| Terraform | `infra/terraform/` | Todos os recursos GCP, IAM e Workload Identity Federation. Sem click-ops. |

**Zero acoplamento síncrono na ingestão (R-001):** o `collector-go` nunca chama o `analytics-py`
por HTTP. Quando o catálogo muda, o `analytics-py` exporta `active-listings.json` para o GCS, e o
coletor lê esse manifesto no início de cada ciclo.

**O n8n também escala até zero (003).** O serviço Cloud Run `n8n` roda um espelho fixado da imagem oficial
no Artifact Registry ([decisão 11](decisions.pt-BR.md#11-a-imagem-do-n8n-é-um-espelho-da-oficial-com-um-gate-do-trivy-em-camadas)) com
`min=0`, `max=1` (o n8n guarda estado em processo e não tem broker de fila, então uma única
instância evita split brain) e cobrança por requisição (`cpu_idle = true`). Como uma instância
parada quase não recebe CPU, o workflow não depende dos timers do próprio n8n. O Cloud Scheduler chama o webhook do
dispatcher 15 minutos depois de cada coleta (`15 */6 * * *`) com um token OIDC. O workflow
responde por um nó Respond to Webhook só depois de terminar o trabalho, então o Cloud Run mantém a CPU
alocada durante toda a execução. Um startup probe em `/healthz/readiness` segura a
primeira requisição depois de um cold start até o n8n conectar ao Neon, rodar as migrações e montar
o webhook publicado. A conta de dono, o workflow, as credenciais criptografadas e as execuções
com falha (guardadas por 7 dias) ficam num banco `n8n` dedicado no mesmo projeto Neon, acessado via
TLS pelo endpoint direto, separado do schema do `analytics-py`.

**Exceção limitada e somente leitura para busca (Constituição v1.2.0, Princípio I):** em um cache
miss da comparação, o `analytics-py` chama `GET /internal/v1/search` no `collector-go` com um ID
token OIDC assinado pelo Google (`roles/run.invoker`). Cada loja tem no máximo 4 segundos, lojas
lentas ou com throttling aparecem como degradadas em vez de derrubar a requisição, os resultados
ficam 20 minutos em cache, os chamadores têm rate limit e a busca nunca grava estado nem publica
no Pub/Sub.

## Bot de comandos do Telegram

O `telegram-bot-go` só responde ao chat do dono (Constituição v2.0.0, Princípio I):

| Comando | O que faz |
| --- | --- |
| `/price <jogo>`, `/preco <jogo>` ou `/preço <jogo>` | Chama `GET /api/v1/prices/compare` e responde com as 5 melhores ofertas por moeda, selos (monitorado, bate o menor preço histórico), lojas degradadas e links diretos |
| `/watch <loja> <external_id> <BRL\|USD> <target_price_cents>` | Chama `POST /api/v1/catalog/watch` para criar ou atualizar uma listagem monitorada, por exemplo `/watch epic cyberpunk-2077 BRL 7500` |

Qualquer outro texto do dono recebe uma dica curta de uso.

- **Duas checagens vêm primeiro.** O header `X-Telegram-Bot-Api-Secret-Token` é comparado em tempo
  constante antes de o corpo ser lido (HTTP 403 caso contrário). Depois, a atualização precisa vir do
  chat do dono. Qualquer outro chat recebe HTTP 200, para o Telegram não reenviar, e nada mais acontece.
- **A resposta sai antes do retorno HTTP.** O Cloud Run tira a CPU depois do retorno, então o bot
  primeiro chama a API (no máximo 20 s no `/price` e 15 s no `/watch`) e envia a resposta (no máximo
  5 s). Ele nunca tenta de novo. Se a API demora ou falha, a resposta diz isso.
- **Atualizações repetidas são descartadas.** O Telegram reenvia uma atualização que não recebe HTTP 2xx.
  O bot guarda em memória os últimos 1.000 `update_id`s por 15 minutos e roda em no máximo uma
  instância. Um reinício os esquece, o que no pior caso repete uma resposta: o `/price` só lê, e o
  `/watch` é idempotente.
- **As respostas aparecem exatamente como foram escritas.** Elas vão como HTML do Telegram, com `&`, `<`
  e `>` escapados. Sem um parse mode próprio, o bot anterior, no n8n, enviava Markdown, que quebrava os
  sublinhados dos links da GOG.

Para registrar o webhook, veja o [guia de deploy](deployment.pt-BR.md#etapa-10-conecte-o-bot-do-telegram).

## Invariantes de dados e financeiros

- **Somente centavos inteiros.** `base_price_cents`, `final_price_cents`, `target_price_cents` e
  `last_alerted_price_cents` são `int64` em Go, `StrictInt` no Pydantic e `INTEGER` no
  PostgreSQL. As strings decimais da GOG são convertidas com aritmética exata de strings, e o
  workflow do n8n e o bot do Telegram formatam centavos apenas com operações de inteiros e strings. Nenhum float em lugar algum.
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
  `Cheaper at GOG: R$ 69,90` ou `Best tracked price in BRL`.
- **Observabilidade.** Todo serviço gera logs JSON estruturados (`log/slog` e `structlog`) com
  `trace_id` e `event_id` em toda entrada. Os dois IDs são propagados pelo Pub/Sub como atributos da
  mensagem. O bot do Telegram não trata eventos de preço, então o `event_id` dele é nulo; ele repassa o
  `trace_id` ao `analytics-py`.

## Monitoramento

O `infra/terraform/modules/monitoring` declara quatro políticas de alerta. Cada uma abre um
incidente por recurso com falha, avisa o operador por e-mail e leva o próprio runbook na notificação:

| Alerta | Sinal | Abre quando | Fecha |
| --- | --- | --- | --- |
| Fila de dead-letter | `pubsub.googleapis.com/subscription/num_undelivered_messages` em `raw-game-prices-dlq-pull` | 1 ou mais mensagens esperam ali | Quando a fila volta a 0 |
| 5xx no Cloud Run | `run.googleapis.com/request_count`, classe `5xx`, por serviço | 1 ou mais respostas 5xx em 5 minutos (4xx nunca conta) | Quando uma janela de 5 minutos fica sem 5xx, ou 45 minutos ou mais se o serviço parar de enviar dados |
| Falha no Cloud Scheduler | `logging.googleapis.com/log_entry_count`, severidade `ERROR`, por job | 1 ou mais execuções com falha | 45 minutos ou mais depois da falha |
| Nenhum evento de preço | `pubsub.googleapis.com/topic/send_request_count`, classe `success`, em `raw-game-prices` | Nenhuma publicação com sucesso por 7 horas | Na próxima publicação com sucesso |

- **Por que o último existe.** O `collector-go` responde HTTP 200 mesmo quando todas as lojas
  falham, e uma coleta que nunca roda não deixa erro. Os dois casos só aparecem como silêncio. As
  coletas rodam a cada 6 horas, e o maior intervalo normal em 21 dias foi de 5,98 horas.
- **O Cloud Scheduler não tem métricas próprias**, então o alerta dele conta entradas de log. Uma
  execução com sucesso grava 2 entradas `INFO` (início e fim). Uma com falha grava 1 `INFO` e
  1 `ERROR`, então `INFO / 2` não é o número de sucessos.
- **O e-mail não depende do n8n, do Discord nem do Telegram**, então o alerta chega mesmo quando um
  deles é a parte que falhou. O endereço fica só num arquivo ignorado pelo Git e no bucket privado
  do state do Terraform.
- **O dashboard** reúne numa página o Pub/Sub e a DLQ, o tráfego e os erros do Cloud Run, a
  latência, as instâncias, a CPU e a memória, e as entradas do Cloud Scheduler.

A configuração, os ajustes e a triagem estão no
[guia de deploy](deployment.pt-BR.md#etapa-9-alertas-e-dashboard).

## FinOps: serverless abaixo de US$ 10/mês

| Componente | Configuração | Uso esperado | Custo est. em regime (USD/mês) |
| --- | --- | --- | --- |
| Cloud Run `collector-go` | min 0, max 2, concurrency 8, timeout 630s, 256Mi, 1 vCPU | 120 execuções/mês × ~30s + buscas sob demanda em cache miss | $0,00 (free tier) |
| Cloud Run `analytics-py` | min 0, max 5, 512Mi, 1 vCPU (2 durante a partida, `startup_cpu_boost`) | ~2.500–5.000 requisições/mês (inclui o polling do n8n depois de cada coleta e os comandos `/price`); o boost na partida soma no máximo ~16.000 vCPU-s | $0,00 (free tier) |
| Cloud Run `telegram-bot-go` | min 0, max 1, concurrency 8, `cpu_idle = true`, 256Mi, 1 vCPU, timeout 35s | só os comandos do dono | $0,00 (free tier) |
| Cloud Run `n8n` | min 0, max 1, `cpu_idle = true`, 1Gi, 1 vCPU, timeout 360s | 120 execuções de despacho/mês (cada uma com cold start), ~15.000 vCPU-s | $0,00 (free tier) |
| Cloud Scheduler | 2 jobs (`0 */6 * * *` coleta, `15 */6 * * *` despacho do n8n) | 2 jobs | $0,00 (3 jobs grátis) |
| Pub/Sub | tópico + DLQ + assinatura pull da DLQ | < 100 MB/mês | $0,00 (10 GB grátis) |
| Cloud Storage | `active-listings.json` | < 1 MB | $0,00 |
| Secret Manager | meta: 7 versões de secret ativas (em 2026-12-26, antes do bot do Telegram, havia 8: 5 em uso e 3 antigas ainda não destruídas) | < 7.000 acessos/mês (secrets em variáveis de ambiente são lidos a cada início de instância) | ~$0,06 (6 versões e 10.000 acessos grátis) |
| Artifact Registry | 4 imagens (`collector-go`, `analytics-py`, `telegram-bot-go` e o espelho do `n8n`), mantém as 3 versões mais recentes | meta < 0,5 GB; 0,78 GB em 2026-12-26, metade disso do espelho do `n8n` | $0,00 abaixo do free tier de 0,5 GB |
| Neon PostgreSQL 16 | free tier; `analytics-py` no endpoint `-pooler`, banco `n8n` no endpoint direto | ~35 MB mais um pequeno `price_search_cache` e o banco do n8n (execuções bem-sucedidas não são salvas), ~15–20 CU-h/mês | $0,00 (0,5 GB / 100 CU-h grátis) |
| Cloud Monitoring | 4 políticas de alerta, 1 dashboard, canal de e-mail; só métricas de sistema da GCP | 4 referências a métricas, no máximo ~0,7 milhão de pontos/mês | $0,00 até o Google começar a cobrar por alertas (não antes de 2027-09-01), depois no máximo ~$1,75 |
| Contingência | logging / egress | mínimo | $0,00–1,50 |
| **Total** | **scale-to-zero em tudo** | | **~$0,06–1,56** (até ~$3,30 quando os alertas forem cobrados) |

A tabela é a meta em regime, já descontados os free tiers. Medido: 1–26 de dezembro de 2026 usou
R$ 10,64 a preço de tabela (R$ 9,05 de Cloud Run, R$ 0,87 de Secret Manager, R$ 0,72 de Artifact
Registry), e os descontos do free tier e os créditos levaram isso a R$ 0,00. O Cloud Run cobrou
cerca de 33.000 segundos de instância nessa janela, e o free tier dele é de 180.000 vCPU-segundos
por mês, divididos por toda a conta de faturamento. Essa janela não foi de regime: incluiu o upgrade
do n8n para a 3.x e seus redeploys, o dispatcher rodando a cada 30 minutos até 2026-12-05, e versões
de secret e armazenamento do Artifact Registry acima dos free tiers. O ritmo a preço de tabela,
cerca de R$ 13/mês, fica bem abaixo do teto de US$ 10. A estimativa será conferida com o primeiro
mês inteiro no agendamento atual.

O Google anunciou preços para alertas de US$ 0,35 por mês por métrica referenciada em uma política e
US$ 0,50 por milhão de pontos retornados, a partir de 2027-09-01, no mínimo. Cada política roda a
cada 30 segundos e retorna um ponto por série: no máximo 8 séries aqui (1 DLQ, 4 serviços, 2 jobs, 1
tópico). Métricas personalizadas e métricas baseadas em log definidas pelo usuário são cobradas por
volume, então o módulo de monitoramento não usa nenhuma delas.

Proteções: todo serviço Cloud Run roda com `min-instances=0`. O `deploy.yml` falha se um deploy
deixar o `collector-go`, o `analytics-py` ou o `telegram-bot-go` com mínimo diferente de zero, e o
Terraform fixa o `n8n` em 0. Não há Cloud SQL, computação sempre ligada nem VPC
connector: o `collector-go` aceita todo ingress, mas só as service accounts do scheduler e do
`analytics-py` têm `roles/run.invoker` nele (a service account de deploy também pode invocá-lo
via `roles/run.developer`). O `analytics-py`, o `telegram-bot-go` e o `n8n` são
públicos. O Telegram não envia tokens IAM, então o `telegram-bot-go` autentica cada atualização por conta
própria, assim como o webhook do dispatcher no `n8n` (veja o modelo de segurança). A service account de deploy não tem papel nenhum no `n8n`:
o Terraform é dono da imagem fixada dele. Cada vez que o n8n acorda, o Neon fica ativo por cerca
de 20 minutos (a instância ociosa do Cloud Run faz ping no banco a cada 2 s até escalar a zero, e o
Neon espera mais 5 minutos para suspender), por isso o despacho roda só 4 vezes por dia, com
`limit=20`, e `n8n_dispatch_paused` o pausa pelo Terraform quando o free tier do Neon está perto do limite. O Artifact Registry mantém as 3 versões
mais recentes de cada imagem (`keep-latest-3`, `cleanup_policy_dry_run = false`).

## Modelo de segurança

- **Nenhuma credencial estática.** Não há chaves de service account, e o CI/CD usa o OIDC do
  GitHub com Workload Identity Federation, restrito à branch `main` deste repositório. Os secrets
  de runtime ficam só no Secret Manager, cada um legível apenas pela identidade que precisa dele
  (a `sa-n8n` só lê `N8N_DB_PASSWORD` e `N8N_ENCRYPTION_KEY`; a `sa-telegram-bot` só lê
  `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET` e `OPERATOR_API_TOKEN`). As credenciais de Discord,
  Telegram e operador do workflow de alertas ficam no n8n, criptografadas com a `N8N_ENCRYPTION_KEY`.
- **Fronteiras autenticadas.**
  - `/internal/collect` e `/internal/v1/search`: IAM do Cloud Run (`roles/run.invoker` só para
    as service accounts do scheduler e do `analytics-py`; a `roles/run.developer` da service
    account de deploy também inclui invoke).
  - `/internal/pubsub/price-collected`: verificação do JWT OIDC do Google (assinatura, issuer,
    audience e e-mail da service account).
  - Escritas de operador e acks de entrega: token Bearer comparado em tempo constante.
  - Webhook do dispatcher no n8n: o workflow verifica o token OIDC do Cloud Scheduler pelo
    `tokeninfo` do Google (issuer, audience, e-mail da `sa-scheduler`, e-mail verificado) e
    responde HTTP 401 antes de qualquer outra chamada.
  - Webhook do `telegram-bot-go`: o serviço compara o `X-Telegram-Bot-Api-Secret-Token` em tempo constante
    e responde HTTP 403 antes de ler o corpo; depois, o filtro do chat do dono descarta todos os outros
    chats.
  - O editor do n8n é público, mas exige a conta de dono, criada por um
    `gcloud run services proxy` autenticado antes de o binding público de invoker existir.
- **Validação estrita.** Todo payload passa por validação de schema (modo strict do Pydantic,
  contratos JSON Schema) antes de qualquer mudança de estado, incluindo a allowlist HTTPS de
  `store_url` por loja.
- **Proteção contra abuso.** O endpoint público de comparação tem rate limit por chamador e cache
  de 20 minutos, então não serve para martelar as lojas. O bot do Telegram ignora todo chat que
  não seja o do dono.
- **Cadeia de suprimentos.** Os pipelines rodam CodeQL, `govulncheck`, `pip-audit`,
  `gitleaks`, `trivy fs`, `trivy config` e `trivy image`. Os containers rodam como non-root (os serviços em
  Go em distroless).
