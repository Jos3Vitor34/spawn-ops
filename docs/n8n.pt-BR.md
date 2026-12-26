# Workflows do n8n: dispatcher de alertas e bot do Telegram

> English: [n8n.md](n8n.md)

Os dois workflows ficam em [`workflows/n8n/`](../workflows/n8n/) e vêm não publicados (`"active": false`). Nenhum segredo fica nos arquivos dos workflows.

## n8n no Cloud Run

O n8n roda como o serviço Cloud Run `n8n`, gerenciado pelo Terraform. O serviço escala até zero
(`min=0`, `max=1`) com cobrança por requisição (`cpu_idle = true`): não custa nada parado e só
recebe CPU enquanto atende uma requisição. Ele roda o n8n `3.4.4`, fixado via `n8n_image` (a
produção usa um espelho em gzip de `docker.io/n8nio/n8n:3.4.4`; veja [Atualizando o
n8n](deployment.pt-BR.md#atualizando-o-n8n)). O estado dele (conta de dono, workflows, credenciais
criptografadas e execuções com falha) fica em um banco `n8n` dedicado no Neon, via TLS. A senha do
banco e a `N8N_ENCRYPTION_KEY` vêm do Secret Manager. Um startup probe em `/healthz/readiness`
segura as requisições até o n8n conectar ao Neon, rodar as migrações e montar os webhooks
publicados. Entre requisições a instância quase não tem CPU, então o pool do banco é dimensionado
para isso: 10 conexões (`DB_POSTGRESDB_POOL_SIZE`), conexões TLS ociosas mantidas por 15 minutos
(`DB_POSTGRESDB_IDLE_CONNECTION_TIMEOUT`) e timeout de 30 s no ping do banco (`DB_PING_TIMEOUT_MS`).
Com os padrões do n8n (2 conexões, 30 s, 5 s), as tarefas de fundo do n8n 3.x esgotam o pool cerca
de um minuto depois que o tráfego para, e toda requisição passa a receber HTTP 503 `Database is not
ready` até a instância escalar a zero. Só os ajustes do pool ainda deixavam alguns minutos de 503
depois de cada cold start, então o agendador durável também fica desligado
(`N8N_SCHEDULER_ENABLED=false`). Ele só roda Schedule Triggers, triggers de polling e tarefas de
agente, que estes workflows não usam. Isso torna os 503 raros, não impossíveis: em 2026-12-22 um
despacho encontrou uma instância ociosa com as conexões do banco expiradas e recebeu um, e a execução
seguinte funcionou. Com o agendador desligado, o n8n volta ao agendador legado em memória, e a
limpeza de execuções continua em timers em memória enquanto há uma instância de pé. O n8n 3.4.4
marca essa variável como obsoleta, então remova-a antes de atualizar para uma versão que descarte o
agendador em memória. As execuções de produção (as iniciadas por um webhook) rodam uma de cada vez
(`N8N_CONCURRENCY_PRODUCTION_LIMIT=1`): as outras esperam numa fila, por ordem de chegada, então
uma atualização do Telegram reenviada só roda depois que a primeira gravou o `update_id` dela (veja
[Atualizações repetidas](#atualizações-repetidas)). Por isso, um comando do Telegram enviado durante
um dispatch de alertas espera o dispatch terminar, e um dispatch pode esperar até cerca de um minuto
atrás de um comando do Telegram antes de o timeout de execução de 300 s começar. O editor, o `/healthz/readiness` e as requisições
recusadas pelo Header Auth nunca esperam. Os Code nodes rodam no task runner embutido do n8n (modo interno), que o n8n
não recomenda para produção: código que escapa do sandbox dele tem o mesmo acesso do próprio n8n.
Aqui, só a conta de dono edita workflows. Code nodes e expressões não conseguem ler variáveis de
ambiente (`N8N_BLOCK_ENV_ACCESS_IN_NODE=true`), e o diagnóstico e a verificação de versão ficam
desligados. Bootstrap: Etapas 2 a 6 do [guia de
deploy](deployment.pt-BR.md#etapa-2-crie-o-banco-do-n8n-e-as-variáveis-locais).

Não há timers de workflow (Schedule Triggers) dentro do n8n, porque uma instância escalada a zero
nunca os dispararia. Cada workflow começa por um webhook:

| Workflow | Webhook | Quem chama | Autenticação |
| --- | --- | --- | --- |
| `deal-alert-dispatcher.json` | `POST /webhook/spawnops-dispatch-alerts` | Job `n8n-dispatch-alerts` do Cloud Scheduler, 15 minutos depois de cada coleta (`15 */6 * * *`) | ID token OIDC do Google da `sa-scheduler`, verificado dentro do workflow (HTTP 401 caso contrário) |
| `telegram-command-bot.json` | `POST /webhook/spawnops-telegram-bot` | Bot API do Telegram | Header `X-Telegram-Bot-Api-Secret-Token` verificado pelo n8n (HTTP 403 caso contrário), depois o filtro do chat do dono |

Os dois webhooks respondem por um nó **Respond to Webhook** em todos os caminhos, e só depois de
terminar o trabalho. O Cloud Run mantém a CPU alocada enquanto a requisição está aberta, então uma
execução nunca perde a CPU no meio.

Obtenha a URL com `terraform output -raw n8n_uri` (em `infra/terraform/environments/prod/`). Ela é
determinística: `https://n8n-<project_number>.<region>.run.app`.

## Workflow de alertas no n8n

`workflows/n8n/deal-alert-dispatcher.json` vem **não publicado**. Cada execução:

1. começa quando o Cloud Scheduler (`n8n-dispatch-alerts`, às **00:15, 06:15, 12:15 e 18:15 UTC**, sem retentativas,
   prazo de 330 s por tentativa) chama o webhook com um ID token OIDC do Google. Os nós
   **Extract bearer token**, **Verify Google OIDC token** (`tokeninfo` do Google) e
   **Validate OIDC claims** falham de forma segura, a menos que o emissor seja o Google, o `aud` seja igual
   a `expected_oidc_audience`, o `email` seja igual a `expected_scheduler_sa_email` e o e-mail
   esteja verificado. Qualquer outro chamador recebe HTTP 401 `{"error":"unauthorized"}`, e a
   execução não faz nenhuma outra chamada;
2. busca `GET /api/v1/alerts/pending?limit=20&max_attempts=5` (a API ignora entregas em backoff ou
   em `dead_letter`). Um lote vazio responde HTTP 200 na hora;
3. expande cada alerta em um item por entrega despachável (`discord`, `telegram`) e formata os
   preços a partir de centavos inteiros, sem floats, acrescentando a linha de
   `cross_store_context` na mesma moeda quando o alerta a tem;
4. envia as entregas **uma por vez, com pausa de 1 segundo** (Loop Over Items + Wait), para
   respeitar os rate limits do Discord e do Telegram;
5. verifica o Telegram explicitamente: o nó **Verify Telegram response** só confirma
   `delivered` para uma resposta 2xx cujo corpo tenha `ok === true` e um `message_id`; qualquer
   outra coisa é falha;
6. confirma cada canal via `POST /api/v1/alerts/{alert_id}/deliveries/{channel}`. Um ack de
   falha leva só um resumo sanitizado, como `Discord webhook HTTP 502` ou
   `Telegram Bot API HTTP 403 (error_code=403)`, nunca URLs de webhook, tokens de bot, IDs de chat
   nem erros brutos, porque o `last_error` é de leitura pública;
7. verifica os resultados dos acks no nó **Ack check** antes de responder: se todos os acks deram
   certo (inclusive falhas de canal confirmadas como `failed`), responde HTTP 200 `{"status":"ok"}`.
   Se alguma chamada de ack falhou, **Ack check** lança um erro sanitizado (`Delivery ack failed
   for N of M deliveries`, sem URL, token nem corpo de resposta), fazendo o n8n responder HTTP 500,
   gravar a execução com erro e o Cloud Scheduler sinalizar a falha (sem retentativa).

O timeout de execução é de 300 s, dentro do prazo de 330 s do Scheduler e do timeout de
requisição de 360 s do Cloud Run. O n8n roda uma execução de produção de cada vez, então um dispatch que chega
durante um comando do Telegram primeiro espera por ele (até cerca de um minuto). Com os canais saudáveis, um lote cheio (20 alertas × 2 canais
com a pausa) leva cerca de 1–2 minutos. Uma queda de preço qualificada encontrada por uma coleta é
notificada cerca de 15–20 minutos depois. O que a execução deixar para trás (uma entrega em backoff
de retentativa, ou alertas além do `limit=20`) espera a próxima execução, 6 horas depois. O despacho
roda só 4 vezes por dia porque cada execução acorda o n8n, que mantém o Neon ativo por cerca de 20
minutos; defina `n8n_dispatch_paused = true` no Terraform para pausá-lo (por exemplo, quando o free
tier do Neon estiver perto do limite). Os alertas pendentes esperam em `/api/v1/alerts/pending` e
saem na primeira execução depois que ele for retomado.

### Importação e configuração

1. Abra a URL de `terraform output -raw n8n_uri`, entre com a conta de dono, vá em
   **Workflows → Import from File** e selecione `deal-alert-dispatcher.json`.
2. Crie três credenciais. Nenhum segredo fica no arquivo do workflow.
   - **Discord Webhook** chamada `SpawnOps Discord webhook`: a URL do webhook do canal.
   - **Telegram API** chamada `SpawnOps Telegram bot`: o token do bot gerado pelo @BotFather.
   - **Header Auth** chamada `SpawnOps operator API token`: nome `Authorization`, valor
     `Bearer <OPERATOR_API_TOKEN>`.
3. Abra o nó **Workflow configuration** e defina:
   - `api_base_url`: a URL do `analytics-py` (output `analytics_uri` do Terraform);
   - `telegram_chat_id`: o ID do chat ou canal de destino;
   - `expected_oidc_audience`: o output `n8n_uri` do Terraform, exatamente;
   - `expected_scheduler_sa_email`: `sa-scheduler@<project_id>.iam.gserviceaccount.com`.
   Um valor que ainda contenha `REPLACE` nunca casa, então toda chamada recebe 401 até os dois
   campos de OIDC estarem preenchidos.
4. Abra cada nó de envio/report e confirme que ele aponta para a credencial correspondente.

Enquanto este workflow não estiver publicado, o job do Scheduler recebe HTTP 404 do n8n em toda
execução. Isso é inofensivo: o job não tem retentativas, e nada mais acontece.

### Smoke test ao vivo antes de confiar nos alertas (obrigatório)

O webhook de produção só existe enquanto o workflow está publicado, então este teste publica o
workflow primeiro e o dispara pelo job do Scheduler:

1. **Publique.** Clique em **Publish** no workflow e defina
   `N8N_URI=$(terraform output -raw n8n_uri)` no seu shell.
2. **Chamador não autorizado.** `curl -i -X POST "$N8N_URI/webhook/spawnops-dispatch-alerts"`
   precisa retornar HTTP 401 `{"error":"unauthorized"}`.
3. **Obtenha um alerta pendente.** Cadastre (ou faça `PATCH` em) uma listagem com
   `target_price_cents` igual ou acima do preço atual e rode uma coleta
   (`gcloud scheduler jobs run collector-go-collect --location="$REGION"`). O primeiro snapshot da
   listagem dispara `target_price_reached`. Confirme que o alerta aparece em
   `GET /api/v1/alerts/pending`.
4. **Caminho de falha.** Quebre temporariamente um canal: aponte a credencial do Discord para um
   webhook inválido ou defina `telegram_chat_id` como um chat que o bot não alcança. Rode
   `gcloud scheduler jobs run n8n-dispatch-alerts --location="$REGION"` e confirme que:
   - a última tentativa do job deu certo: o comando retorna na hora, então espere 1–2 minutos até
     `gcloud scheduler jobs describe n8n-dispatch-alerts --location="$REGION"` mostrar um
     `lastAttemptTime` mais novo e confira que ele não tem `status` de erro;
   - o canal saudável recebe ack `delivered` e o quebrado, `failed`;
   - o `last_error` da entrega com falha é um rótulo curto e sanitizado, sem URL, token nem stack
     trace, por exemplo `Telegram Bot API HTTP 400 (error_code=400)` ou
     `Discord webhook delivery failed` (o Discord só às vezes expõe o status HTTP);
   - a entrega com falha tem um `next_retry_at` 5 minutos à frente, e o alerta sai de
     `/alerts/pending` até lá (após 5 tentativas com falha ela vira `dead_letter`).
5. **Entrega válida.** Restaure a credencial e a configuração corretas, espere o
   `next_retry_at` passar (ou teste com um alerta novo) e rode o job de novo. Confirme que:
   - a mensagem chega com os preços corretos, por exemplo `R$ 124,95` ou `US$ 4.99`;
   - o `GET /api/v1/alerts` mostra as duas entregas como `delivered`;
   - o alerta sai de `/alerts/pending`.

## Bot de comandos do Telegram no n8n

`workflows/n8n/telegram-command-bot.json` vem **não publicado** e só responde ao chat do dono:

| Comando | O que faz |
| --- | --- |
| `/price <jogo>` ou `/preco <jogo>` | Chama `GET /api/v1/prices/compare` e responde com as 5 melhores ofertas por moeda, selos (monitorado, bate o menor preço histórico), lojas degradadas e links diretos |
| `/watch <loja> <external_id> <BRL\|USD> <target_price_cents>` | Chama `POST /api/v1/catalog/watch` para criar ou atualizar uma listagem monitorada, por exemplo `/watch epic cyberpunk-2077 BRL 7500` |

Qualquer outro texto do dono recebe uma dica curta de uso. Uma mensagem de qualquer outro chat vai
do nó **Owner chat only** direto para **Respond 200 OK**, sem chamada à API, sem resposta e sem
mudança. O HTTP 200 evita que o Telegram reenvie a mensagem.

Duas camadas protegem o webhook. Primeiro, o nó **Telegram webhook** usa Header Auth: o n8n
responde HTTP 403 a qualquer requisição sem o header `X-Telegram-Bot-Api-Secret-Token` correto,
antes de rodar qualquer nó. Depois, o filtro do dono exige um `owner_chat_id` numérico e uma
igualdade exata com o `chat.id` da atualização.

Configuração antes de publicar:

1. Gere o secret do webhook e guarde-o no seu gerenciador de senhas. O Telegram aceita de 1 a 256
   caracteres entre `A-Z`, `a-z`, `0-9`, `_` e `-`; 64 caracteres hexadecimais servem:
   `openssl rand -hex 32`.
2. Importe `telegram-command-bot.json` e crie as credenciais dele:
   - **Telegram API** `SpawnOps Telegram bot` (respostas), a mesma credencial do dispatcher;
   - **Header Auth** `SpawnOps operator API token` (para o `/watch`);
   - **Header Auth** chamada `SpawnOps Telegram webhook secret`: nome
     `X-Telegram-Bot-Api-Secret-Token`, valor o secret do passo 1.
3. Crie a Data Table `spawnops_telegram_dedup` (**Overview** > **Data tables**, no mesmo projeto do
   workflow) com uma coluna: `updateId` (number). Os nós a encontram pelo nome, então nenhum ID
   precisa ser copiado para o workflow; enquanto ela não existir, todo comando do dono falha antes
   da chamada à API (os outros chats continuam recebendo HTTP 200).
4. Em **Workflow configuration**, defina `api_base_url` e `owner_chat_id` (o ID numérico do seu
   chat). Confirme que o nó **Telegram webhook** usa `SpawnOps Telegram webhook secret`.
5. Se uma instância antiga do n8n (por exemplo, uma local) ainda roda este bot com o Telegram
   Trigger anterior, desative-o lá primeiro. O trigger antigo registra a própria URL de webhook no
   Telegram sempre que é ativado, e isso tiraria o bot do Cloud Run.
6. **Publique** o workflow e registre o webhook no Telegram uma única vez. O token e o
   secret são lidos do prompt e passados ao `curl` por descritores de arquivo, então ficam fora do
   histórico do shell e da lista de processos:

   ```bash
   N8N_URI=$(terraform output -raw n8n_uri)
   read -rsp 'Telegram bot token: ' TELEGRAM_BOT_TOKEN; echo
   read -rsp 'Webhook secret: ' TELEGRAM_WEBHOOK_SECRET; echo
   curl -sS --fail-with-body -K <(printf 'url = "https://api.telegram.org/bot%s/setWebhook"\n' "$TELEGRAM_BOT_TOKEN") \
     -H 'Content-Type: application/json' \
     -d @<(printf '{"url":"%s/webhook/spawnops-telegram-bot","secret_token":"%s","allowed_updates":["message"]}' \
       "$N8N_URI" "$TELEGRAM_WEBHOOK_SECRET")
   curl -sS --fail-with-body -K <(printf 'url = "https://api.telegram.org/bot%s/getWebhookInfo"\n' "$TELEGRAM_BOT_TOKEN")
   unset TELEGRAM_BOT_TOKEN TELEGRAM_WEBHOOK_SECRET
   ```

   O `getWebhookInfo` precisa mostrar a URL do n8n, `allowed_updates: ["message"]` e nenhum
   `last_error_message`. Em caso de falha, o `--fail-with-body` mostra a descrição do erro do
   Telegram, que nunca contém o token.

### Atualizações repetidas

O Telegram reenvia uma atualização quando não recebe um HTTP 2xx em cerca de 60 segundos. Um cold
start do n8n demora mais que isso (cerca de 90 a 100 segundos até o workflow rodar), então o
primeiro comando depois de um período parado chegava duas vezes e recebia duas respostas. O
Telegram também não promete entregar as atualizações em ordem. Depois do filtro do dono, o workflow
guarda uma linha por `update_id` já visto na Data Table do n8n `spawnops_telegram_dedup`:

1. **Check update_id** só aceita um `update_id` inteiro positivo; **Valid update_id?** manda
   qualquer outra atualização direto para **Respond 200 OK**, sem consulta, sem gravação e sem
   resposta;
2. **Find update_id** procura exatamente esse `update_id`, e **New update?** manda uma repetição
   direto para **Respond 200 OK**, sem chamada à API e sem resposta;
3. **Save update_id** grava um `update_id` novo antes de qualquer chamada à API ou resposta, então
   cada comando é respondido no máximo uma vez;
4. **Prune old update_ids** apaga as linhas criadas há mais de 24 horas, para a tabela continuar
   minúscula. A limpeza é best effort: quando não apaga nada ou falha, o comando roda do mesmo
   jeito, e ela nunca toca a linha recém-gravada. O **Parse command** roda uma vez só, mesmo quando
   a limpeza devolve várias linhas apagadas.

Só uma repetição exata é descartada, então dois comandos diferentes são respondidos em qualquer
ordem de chegada (por exemplo, um `/watch` e um `/price` enviados enquanto o n8n subia), e o
`update_id` aleatório que o Telegram escolhe depois de uma semana sem atualizações é só mais um id
novo. As duas entregas da mesma atualização chegam ao n8n no mesmo instante, e o n8n roda as
execuções de produção uma de cada vez (`N8N_CONCURRENCY_PRODUCTION_LIMIT=1`), então a segunda
entrega encontra a linha que a primeira gravou. Se a consulta ou a gravação na Data Table falhar, a
execução para sem HTTP 200, e o Telegram reenvia a atualização mais tarde. O primeiro comando
depois de um período parado ainda leva cerca de dois minutos, o preço de o n8n escalar a zero.

### Formato da resposta

O **Send reply** define o parse mode como `HTML` e escapa `&`, `<` e `>`, então o Telegram mostra
cada resposta exatamente como o workflow a escreveu. Não remova o parse mode: sem ele, o nó do
Telegram no n8n envia Markdown legado, que transforma os sublinhados de um link da GOG em itálico e
quebra o link.

### Smoke test ao vivo

1. **Sem o secret.** Esta requisição precisa retornar HTTP 403:

   ```bash
   curl -i -X POST "$N8N_URI/webhook/spawnops-telegram-bot" \
     -H 'Content-Type: application/json' -d '{"message":{"chat":{"id":123},"text":"/price hades"}}'
   ```

2. **Dono, com cold start.** Espere o serviço `n8n` escalar a zero (cerca de 15 minutos sem
   requisições) e envie `/price hades` do chat do dono. Chega exatamente uma resposta, em cerca de
   dois minutos; com a instância quente, em poucos segundos. A Data Table passa a ter uma linha com o
   `update_id` da atualização. Depois teste `/watch ...` e uma mensagem de texto comum (dica de uso).
   Nada nas respostas aparece em itálico, e o `/price cyberpunk` mostra um link da GOG que abre o jogo.
3. **Outro chat.** Envie `/price hades` de um segundo chat. Ele não pode receber resposta nem
   causar chamada à API.

O n8n guarda as execuções com falha por 7 dias, e os dados salvos delas incluem os headers da
requisição recebida — o secret do webhook do Telegram no bot e o token OIDC de curta duração
(1 hora, restrito ao n8n) do Cloud Scheduler no dispatcher. Trate dados e exports de execuções como
segredos. Se o secret do webhook do Telegram vazar, gere um novo, atualize a credencial e chame o
`setWebhook` de novo.
