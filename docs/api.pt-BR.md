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

`collector-go` ([contrato interno](../specs/002-multistore-price-comparison/contracts/collector-internal.openapi.yaml)):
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
