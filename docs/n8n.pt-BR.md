# Workflows do n8n: dispatcher de alertas e bot do Telegram

> English: [n8n.md](n8n.md)

Os dois workflows ficam em [`workflows/n8n/`](../workflows/n8n/) e vêm inativos. Nenhum segredo fica nos arquivos dos workflows.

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
