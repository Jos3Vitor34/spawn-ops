# Referência da API e comparação entre lojas

> English: [api.md](api.md)

A documentação interativa ao vivo está em [`/docs`](https://analytics-py-eckzrbtrta-uc.a.run.app/docs).

![GET /api/v1/deals executado no Swagger UI ao vivo](assets/swagger-deals.png)

<sub>`GET /api/v1/deals` na API ao vivo (2026-12-02): promoções agrupadas por moeda, com todos os
preços em centavos inteiros.</sub>

## Endpoints da API

`analytics-py` ([contrato OpenAPI](../specs/002-multistore-price-comparison/contracts/analytics-api.openapi.yaml)):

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

Toda resposta leva `Strict-Transport-Security`, `X-Content-Type-Options`, `X-Frame-Options`,
`Referrer-Policy` e uma `Content-Security-Policy`. A política nega tudo nas respostas da API;
`/docs` e `/redoc` só podem carregar os arquivos de CDN que usam.

**Allowlist de URLs das lojas (FR-019).** Todo `store_url` gravado no catálogo precisa ser `https`
no host exato da sua loja, com caminho de produto e sem userinfo nem porta explícita:
`steam` → `store.steampowered.com`, `gog` → `www.gog.com`, `epic` → `store.epicgames.com`.
Downgrade para HTTP, hosts falsificados (`store.steampowered.com.evil.com`) e o host de outra
loja são rejeitados com `422` antes de qualquer escrita.

**Menor preço histórico ([data-model §4.D](../specs/002-multistore-price-comparison/data-model.md)).**
`is_historical_low` vale o mesmo em `/deals`, `/history` e nos alertas: é `true` só quando o preço
está com desconto, iguala ou bate o menor preço disponível da listagem nessa moeda, e um preço
maior já foi visto antes. O primeiro snapshot de uma listagem nunca é menor preço histórico. A
regra de alerta `all_time_low` continua estrita (abaixo do menor preço anterior). As flags
coincidem no momento em que o snapshot é avaliado; um alerta guarda a flag com que foi criado,
enquanto o `/history` reavalia cada snapshot passado contra todo o histórico da listagem, então um
menor preço antigo deixa de ser marcado quando aparece um preço ainda menor.

**Novas tentativas de entrega (FR-015–FR-017).** Um ack `failed` agenda a próxima tentativa em
`next_retry_at`: 5 minutos após a tentativa 1, 30 minutos após a 2, 2 horas após a 3 e 6 horas
após a 4. A 5ª falha (`max_attempts`, padrão 5) leva a entrega ao status terminal `dead_letter`.
Acks em uma entrega `delivered` ou `dead_letter` são no-ops idempotentes. O `/alerts/pending`
nunca devolve uma entrega em backoff ou em `dead_letter` e serve os alertas com entregas nunca
tentadas antes das novas tentativas (depois, os mais antigos primeiro), então alertas que falham
sempre nunca bloqueiam os mais novos.

`collector-go` ([contrato interno](../specs/002-multistore-price-comparison/contracts/collector-internal.openapi.yaml)):
`GET /healthz`, `POST /internal/collect` (single-flight: `409` enquanto um ciclo roda) e
`GET /internal/v1/search`. Em produção o coletor aceita todo ingress, para o `analytics-py`
alcançá-lo sem VPC connector, e exige `roles/run.invoker`, que só as service accounts do Cloud
Scheduler e do `analytics-py` têm (nunca `allUsers`). A service account de deploy do GitHub
também pode invocá-lo, porque a sua `roles/run.developer` (necessária para publicar revisões)
inclui a permissão de invoke.

## Comparação de preços entre lojas

`GET /api/v1/prices/compare?q=hollow%20knight` busca na Steam, GOG e Epic Games Store em paralelo
e devolve até 5 ofertas por loja e por moeda, agrupadas estritamente por moeda (`BRL` e `USD`
nunca se misturam nem são convertidos). Cada oferta informa se a listagem já é monitorada e se
bate o menor preço histórico dessa listagem.

- **Ordenação.** O `collector-go` e o `analytics-py` ordenam cada grupo de moeda do mesmo jeito
  ([data-model §4.C](../specs/002-multistore-price-comparison/data-model.md)). Títulos e busca
  são convertidos para minúsculas e quebrados em todo caractere não alfanumérico; primeiro vem o
  título exato, depois o título que começa com a busca ou contém todas as palavras dela, depois o
  que contém algumas, e por fim o resto. Dentro de cada grupo, ofertas pagas (inclusive brindes
  com 100% de desconto) vêm antes de itens gratuitos, depois o menor preço final, o maior
  desconto, a loja e o ID. Assim, um complemento gratuito como o REDmod nunca passa à frente do
  Cyberpunk 2077, mas uma busca por "REDmod" ainda o lista primeiro. A busca da GOG só devolve
  jogos e pacotes, e a da Epic só jogos base, edições e bundles.

- **Cache.** Um resultado completo fica 20 minutos em cache por consulta normalizada e filtro de
  moeda (`  Hollow   KNIGHT ` e `hollow knight` compartilham a entrada). Um resultado com alguma
  loja em falha é devolvido, mas nunca vai para o cache.
- **Lojas degradadas.** `storefront_statuses` informa `ok`, `timeout`, `rate_limited`, `error`
  ou `skipped` por loja e moeda; `partial_failure` é `true` quando alguma loja falhou.
- **Rate limit.** Por padrão, 10 requisições por chamador a cada 60 segundos
  (`COMPARE_RATE_LIMIT_REQUESTS`, de 1 a 100, e `COMPARE_RATE_LIMIT_WINDOW_SECONDS`, de 10 a 3600,
  sem mais requisições do que segundos); acima do limite a API responde `429` com `Retry-After`.
  Chamadores IPv6 dividem um limite por `/64`.
- **A Epic Games Store** é consultada via `store.epicgames.com/graphql`.
