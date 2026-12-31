# Deploy em produção (bootstrap do Terraform em etapas)

> English: [deployment.md](deployment.md)

Como provisionar a stack inteira em um projeto GCP novo e publicá-la via GitHub Actions sem chaves.

Tudo é provisionado pelo Terraform em `infra/terraform/environments/prod/`, e as imagens das
aplicações são publicadas pelo `.github/workflows/deploy.yml` via Workload Identity Federation,
sem chaves. O WIF confia apenas na branch `main` de `Jos3Vitor34/spawn-ops`, então o código de
deploy precisa estar na `main` primeiro.

Pré-requisitos: um projeto GCP com faturamento ativo, `gcloud` autenticado como owner do projeto
(`gcloud auth login` e `gcloud auth application-default login`), Terraform 1.9+, `openssl`, o
GitHub CLI `gh` autenticado com permissão de admin no repositório (para o `gh variable set`) e um
projeto Neon com um banco PostgreSQL 16 para o `analytics-py`.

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

### Etapa 2: crie o banco do n8n e as variáveis locais

O n8n guarda a conta de dono, os workflows e as credenciais criptografadas em um banco próprio no
mesmo projeto Neon, isolado do schema do `analytics-py` e das migrações do Alembic.

1. No Neon Console, crie um banco chamado `n8n` pertencente a uma role dedicada (por exemplo,
   `n8n_user`) com uma senha forte. Guarde a senha para a Etapa 4.
2. Anote o host **direto** (`ep-….<region>.aws.neon.tech`, sem `-pooler`). O n8n roda as
   migrações do banco na inicialização, e elas precisam de uma sessão de verdade, que o modo
   transaction do PgBouncer não oferece. Com no máximo uma instância do n8n, o endpoint direto
   usa pouquíssimas conexões.
3. Todo plan precisa das três variáveis raiz que não têm padrão, então coloque-as em arquivos
   locais ignorados pelo Git (`*.auto.tfvars` está no `.gitignore`) antes do primeiro apply:

   ```hcl
   # infra/terraform/environments/prod/n8n.auto.tfvars
   n8n_db_host = "ep-xxxx-xxxx.<region>.aws.neon.tech"
   n8n_db_user = "n8n_user"
   ```

   ```hcl
   # infra/terraform/environments/prod/telegram.auto.tfvars
   telegram_owner_chat_id = "123456789"   # o único chat a que o bot do Telegram obedece
   ```

   Num chat privado com o bot, o ID do chat é o seu ID numérico de usuário do Telegram — prefira
   seu chat privado a um grupo, pois qualquer membro de um grupo poderia dar comandos. Para
   descobri-lo, mande uma mensagem ao bot e leia o `message.chat.id` no `getUpdates` da Bot API, que só
   funciona enquanto o bot não tem webhook.

### Etapa 3: apply parcial (APIs, secrets vazios, service accounts, WIF)

```bash
terraform apply -var="project_id=${PROJECT_ID}" -var="region=${REGION}" \
  -target=google_project_service.apis \
  -target=module.storage_secrets \
  -target=module.iam_wif
```

Esse apply habilita as APIs e cria os secrets do Secret Manager (sem versões), o bucket do
catálogo, as sete service accounts (incluindo a `sa-n8n` e a `sa-telegram-bot`, que só leem os
secrets do próprio serviço) e o pool e provider do WIF. O Terraform avisa que `-target`
é para uso excepcional; aqui isso é esperado.

### Etapa 4: adicione as sete versões de secret

O Cloud Run se recusa a criar uma revisão que referencia um secret sem versão, então preencha os
secrets antes do apply completo. Leia cada valor do prompt, para que nunca vá parar no histórico
do shell nem em arquivo:

```bash
read -rsp 'URL pooled do Neon: ' NEON_POOLED_URL; echo
printf '%s' "$NEON_POOLED_URL" | tr -d '\r\n' | gcloud secrets versions add NEON_DATABASE_URL --data-file=-
read -rsp 'URL direta do Neon: ' NEON_DIRECT_URL; echo
printf '%s' "$NEON_DIRECT_URL" | tr -d '\r\n' | gcloud secrets versions add NEON_DIRECT_DATABASE_URL --data-file=-
openssl rand -hex 32 | tr -d '\r\n' | gcloud secrets versions add OPERATOR_API_TOKEN --data-file=-
read -rsp 'Senha da role n8n no Neon: ' N8N_DB_PASSWORD; echo
printf '%s' "$N8N_DB_PASSWORD" | tr -d '\r\n' | gcloud secrets versions add N8N_DB_PASSWORD --data-file=-
openssl rand -hex 32 | tr -d '\r\n' | gcloud secrets versions add N8N_ENCRYPTION_KEY --data-file=-
read -rsp 'Token do bot do Telegram: ' TELEGRAM_BOT_TOKEN; echo
printf '%s' "$TELEGRAM_BOT_TOKEN" | tr -d '\r\n' | gcloud secrets versions add TELEGRAM_BOT_TOKEN --data-file=-
openssl rand -hex 32 | tr -d '\r\n' | gcloud secrets versions add TELEGRAM_WEBHOOK_SECRET --data-file=-
unset NEON_POOLED_URL NEON_DIRECT_URL N8N_DB_PASSWORD TELEGRAM_BOT_TOKEN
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
- `N8N_DB_PASSWORD`: a senha da role do n8n criada na Etapa 2. `N8N_ENCRYPTION_KEY`: a chave
  com que o n8n criptografa as credenciais que guarda.
- **Nunca adicione uma versão nova à `N8N_ENCRYPTION_KEY`** depois que o n8n tiver guardado
  credenciais: ele não conseguiria mais descriptografá-las, e todas teriam de ser criadas de novo.
  Em vez disso, faça backup da chave no seu gerenciador de senhas
  (`gcloud secrets versions access latest --secret=N8N_ENCRYPTION_KEY`).
- `TELEGRAM_BOT_TOKEN`: o token que o @BotFather deu a você. `TELEGRAM_WEBHOOK_SECRET`: o Telegram o
  envia em toda atualização, para o bot distinguir o Telegram de qualquer outro. Precisa de pelo menos
  32 caracteres entre `A-Z`, `a-z`, `0-9`, `_` e `-`.
- No Cloud Run, o `analytics-py` e o `telegram-bot-go` se recusam a iniciar com um
  `OPERATOR_API_TOKEN` de menos de 32 caracteres ou com espaço em branco em uma das pontas. O comando acima gera 64 caracteres.
- Guarde o token de operador no seu gerenciador de senhas. O n8n e os operadores precisam dele, e
  você pode lê-lo de volta com `gcloud secrets versions access latest --secret=OPERATOR_API_TOKEN`.
- Sempre que rotacionar ou substituir uma versão de secret (exceto `N8N_ENCRYPTION_KEY`, que nunca
  deve ser rotacionada), destrua as versões substituídas com
  `gcloud secrets versions destroy <N> --secret=<NAME>` para que versões antigas ativas não
  continuem sendo cobradas a US$ 0,06/versão/mês acima do free tier de 6 versões.

### Etapa 5: serviço n8n privado e conta de dono

Na primeira inicialização, o n8n serve uma página de setup em que o primeiro visitante cria a
conta de dono. Crie o serviço primeiro sem o binding público de invoker para `allUsers`, para que
ninguém mais alcance essa página, e reivindique a conta de dono por um proxy autenticado:

```bash
terraform apply -var="project_id=${PROJECT_ID}" -var="region=${REGION}" \
  -target=module.cloud_run.google_cloud_run_v2_service.n8n
gcloud run services proxy n8n --region="$REGION" --port=5678
```

Abra `http://127.0.0.1:5678`, crie a conta de dono (ela fica no Neon) e pare o proxy com
`Ctrl+C`. A primeira inicialização pode levar cerca de um minuto enquanto o n8n migra o banco.

### Etapa 6: apply completo

```bash
terraform apply -var="project_id=${PROJECT_ID}" -var="region=${REGION}"
```

Esse apply cria:

- o Artifact Registry;
- os serviços Cloud Run `collector-go`, `analytics-py` e `telegram-bot-go`, com uma imagem placeholder
  pública cujos campos de imagem e de client o Terraform passa a ignorar;
- o invoker público `allUsers` no `telegram-bot-go` (o Telegram não envia tokens IAM, então o serviço
  autentica cada atualização por conta própria);
- o invoker público `allUsers` no `n8n` (o workflow autentica o webhook por conta própria) e o job `n8n-dispatch-alerts` do Cloud Scheduler,
  que chama o webhook do dispatcher 15 minutos depois de cada coleta (`15 */6 * * *`) com um
  token OIDC da `sa-scheduler` (`n8n_dispatch_paused = true` o pausa);
- o Pub/Sub: o tópico, a DLQ, a assinatura pull da DLQ, a assinatura push com OIDC e a
  `roles/iam.serviceAccountTokenCreator` para o service agent do Pub/Sub na `sa-pubsub-push`;
- o job de coleta do Cloud Scheduler;
- as quatro políticas de alerta do Cloud Monitoring e o dashboard de operação (veja a
  [Etapa 9](#etapa-9-alertas-e-dashboard));
- a `roles/run.invoker` no `collector-go` para a service account do `analytics-py`, e as
  configurações da Fase 2 (`COLLECTOR_SEARCH_URL` ligada à URL do coletor, o intervalo de rate
  limit da Epic, `SEARCH_STOREFRONT_TIMEOUT`, `COMPARE_RATE_LIMIT_*`), todas ajustáveis por
  variáveis do Terraform.

Se uma API recém-habilitada ou um service agent ainda não estiver pronto, espere um minuto e rode
o apply de novo.

**Opcional: orçamento mensal de faturamento.** O `budget.tf` gerencia um orçamento mensal
(`google_billing_budget`, padrão de R$ 60, alertas em 50%, 90% e 100% do gasto bruto, restrito a
este projeto) quando `billing_account_id` está definido. Mantenha o ID fora do Git, num
`environments/prod/budget.auto.tfvars` local e ignorado pelo Git:

```hcl
billing_account_id = "XXXXXX-XXXXXX-XXXXXX"   # gcloud billing accounts list
```

Para adotar um orçamento criado no console, rode `gcloud billing budgets list
--billing-account=<ID> --billing-project=${PROJECT_ID}` e depois
`terraform import 'google_billing_budget.monthly[0]' billingAccounts/<ID>/budgets/<BUDGET_ID>`.
Revise o primeiro plan: ele leva o orçamento para as configurações acima. O recurso tem
`prevent_destroy`, então, depois que o orçamento passa a ser gerenciado, todo plan rodado sem o
`budget.auto.tfvars` falha em vez de apagar o orçamento. O orçamento é gerenciado com a sua
própria identidade ADC; a service account de deploy do GitHub não tem permissão de faturamento.

### Etapa 7: configure o GitHub e faça o deploy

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
faz o build das três imagens, barra vulnerabilidades com `trivy image` (HIGH/CRITICAL), faz o push, roda
`alembic upgrade head` na URL direta do Neon, faz o deploy das revisões com `min-instances=0`
(`collector-go`: no máximo 2 instâncias, concurrency 8; `telegram-bot-go`: no máximo 1 instância,
concurrency 8; os dois iguais ao Terraform) e verifica a proteção
de scale-to-zero. Ele não mexe no `n8n`: o Terraform é dono da imagem fixada dele, então atualizar
o n8n é mudar `n8n_image` e rodar `terraform apply` (veja
[Atualizando o n8n](#atualizando-o-n8n)).

### Etapa 8: verifique a produção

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

Confira se o n8n está no ar via HTTPS. A primeira requisição depois de um período parado sobe
uma instância, então pode levar cerca de 15 segundos:

```bash
N8N_URI=$(terraform output -raw n8n_uri)
curl -fsS "$N8N_URI/healthz/readiness"    # {"status":"ok"}
```

Depois importe o [workflow de alertas no n8n](n8n.pt-BR.md#workflow-de-alertas-no-n8n), faça o smoke test
dele e conecte o bot do Telegram na [Etapa 10](#etapa-10-conecte-o-bot-do-telegram).

Um deploy saudável fica assim no console do Cloud Run (captura anterior ao `telegram-bot-go`): os serviços `n8n`, `analytics-py` e
`collector-go` em `us-central1`, escalando entre os picos de uso nos últimos 7 dias. A entrada
`n8n-import-test` na legenda do gráfico é um serviço temporário do teste de importação da imagem
do n8n, apagado depois.

![Visão geral do Cloud Run com n8n, analytics-py e collector-go saudáveis em us-central1](assets/cloud-run-services.png)

### Etapa 9: alertas e dashboard

A Etapa 6 já criou as quatro políticas de alerta e o dashboard, mas ninguém é avisado até você
definir um endereço. Coloque-o num `environments/prod/monitoring.auto.tfvars` local e ignorado pelo
Git:

```hcl
monitoring_alert_email = "voce@example.com"
```

O endereço fica só nesse arquivo e no bucket privado do state do Terraform. Nunca faça commit dele.
Aplique com a sua própria identidade ADC (a service account de deploy do GitHub não tem papel de
monitoramento) e depois rode o plan de novo:

```bash
terraform plan -var="project_id=${PROJECT_ID}" -var="region=${REGION}" -out=monitoring.tfplan
terraform apply monitoring.tfplan && rm monitoring.tfplan
terraform plan -var="project_id=${PROJECT_ID}" -var="region=${REGION}"   # deve informar "No changes"
terraform output -raw monitoring_dashboard_url                          # abra no navegador
```

O alerta de "nenhum evento de preço" só começa a vigiar depois da primeira publicação que vier após um
apply que o crie ou altere. Aplique com as coletas funcionando e confira se a próxima publica.

Para testar o caminho inteiro sem tocar nos dados de preço, publique uma mensagem direto no tópico
de dead-letter. Antes, confira que nenhum evento real espera ali: se houver, faça a triagem primeiro.

```bash
gcloud pubsub subscriptions pull raw-game-prices-dlq-pull --limit=10      # deve listar 0 itens
gcloud pubsub topics publish raw-game-prices-dlq --message='monitoring smoke test'
```

O e-mail deve chegar em alguns minutos. Depois leia a mensagem, confira que `DATA` é
`monitoring smoke test` e confirme só essa em até 60 segundos, o que fecha o incidente:

```bash
gcloud pubsub subscriptions pull raw-game-prices-dlq-pull --limit=1       # mostra DATA e ACK_ID
gcloud pubsub subscriptions ack raw-game-prices-dlq-pull --ack-ids='<ACK_ID>'
```

Configurações opcionais, no mesmo arquivo:

| Variável | Padrão | Para que serve |
| --- | --- | --- |
| `monitoring_additional_notification_channels` | `[]` | Canais do Cloud Monitoring já existentes que também serão avisados |
| `monitoring_cloud_run_5xx_threshold` | `1` | Respostas 5xx de um serviço que abrem um incidente |
| `monitoring_cloud_run_5xx_alignment_period_seconds` | `300` | Janela em que elas são contadas |
| `monitoring_publish_absence_duration_seconds` | `25200` (7 h) | Silêncio que abre um incidente (de 6,5 h a 23,5 h) |

**Triagem.** Toda notificação leva o runbook completo. O Logs Explorer abre nos últimos 5 minutos, então
amplie o intervalo de tempo primeiro. Em resumo:

| Alerta | Comece por aqui |
| --- | --- |
| Fila de dead-letter | Leia com `gcloud pubsub subscriptions pull raw-game-prices-dlq-pull --limit=5 --format=json`, **sem** `--auto-ack`. Siga os atributos `event_id` e `trace_id` nos logs do `analytics-py`, corrija a causa e publique o evento de novo em `raw-game-prices` (a ingestão é idempotente). Confirme a mensagem original só depois que `pubsub_message_processed` aparecer para aquele `event_id`. As mensagens são apagadas depois de 7 dias. |
| 5xx no Cloud Run | Leia os logs do serviço citado no assunto com `severity>=ERROR` e depois confira o Neon e a última revisão. Um 503 isolado do `n8n` ocioso costuma se resolver sozinho. Nunca volte o `n8n` movendo o tráfego depois de um upgrade (veja [Atualizando o n8n](#atualizando-o-n8n)). |
| Falha no Cloud Scheduler | **Primeiro confira o que o Cloud Run respondeu àquela requisição** (`/internal/collect` ou `/webhook/spawnops-dispatch-alerts`). Em 2026-12-18 o Cloud Scheduler registrou um 502 enquanto o `n8n` concluiu a mesma requisição com 200 após 114 s. Só uma falha confirmada precisa de `gcloud scheduler jobs run <job> --location="$REGION"`: os jobs nunca tentam de novo. |
| Nenhum evento de preço | Procure as entradas `collection_cycle_*` nos logs do `collector-go`. `collection_cycle_failed` aponta para o manifesto do catálogo. `collection_cycle_completed` com `published_events` em 0 aponta para os erros das lojas daquele `trace_id`. Nenhuma entrada aponta para o job `collector-go-collect`. |

Um incidente de 5xx fecha quando a janela de contagem (5 minutos por padrão) fica sem 5xx, mais um
pequeno atraso: o de 2026-12-29 fechou 9 minutos depois do erro. Se o serviço parar de enviar dados
antes disso, ele fecha 45 minutos ou mais depois do último erro. Um incidente do Cloud Scheduler também
deve levar 45 minutos ou mais, porque os dados dele param cerca de um minuto depois da falha (nenhum
tinha acontecido em produção até 2026-12-30). Enquanto um incidente está aberto, novos erros do mesmo
serviço ou job entram nele e não geram outro e-mail.

As entradas do Cloud Scheduler no dashboard são entradas de log, não execuções: uma execução com
sucesso grava 2 `INFO`, e uma com falha grava 1 `INFO` e 1 `ERROR`. Não leia `INFO / 2` como o número
de sucessos.

Pausar o `collector-go-collect` por mais tempo que a janela de ausência abre o alerta de "nenhum
evento de preço". Silencie a política no console (snooze) antes de uma manutenção planejada.

### Etapa 10: conecte o bot do Telegram

O `telegram-bot-go` responde a `/price`, `/preco` e `/watch` no chat do dono (veja
[Bot de comandos do Telegram](architecture.pt-BR.md#bot-de-comandos-do-telegram)). Registre o webhook
dele uma única vez. O token e o secret são passados ao `curl` por descritores de arquivo, então ficam
fora do histórico do shell e da lista de processos:

```bash
BOT_URI=$(terraform output -raw telegram_bot_uri)
TELEGRAM_BOT_TOKEN=$(gcloud secrets versions access latest --secret=TELEGRAM_BOT_TOKEN | tr -d '\r\n')
TELEGRAM_WEBHOOK_SECRET=$(gcloud secrets versions access latest --secret=TELEGRAM_WEBHOOK_SECRET | tr -d '\r\n')
curl -sS --fail-with-body -K <(printf 'url = "https://api.telegram.org/bot%s/setWebhook"\n' "$TELEGRAM_BOT_TOKEN") \
  -H 'Content-Type: application/json' \
  -d @<(printf '{"url":"%s/webhook/telegram","secret_token":"%s","allowed_updates":["message"]}' \
    "$BOT_URI" "$TELEGRAM_WEBHOOK_SECRET")
curl -sS --fail-with-body -K <(printf 'url = "https://api.telegram.org/bot%s/getWebhookInfo"\n' "$TELEGRAM_BOT_TOKEN")
unset TELEGRAM_BOT_TOKEN TELEGRAM_WEBHOOK_SECRET
```

O `getWebhookInfo` precisa mostrar a URL do `telegram-bot-go`, `allowed_updates: ["message"]` e nenhum
`last_error_message`. Em caso de falha, o `--fail-with-body` mostra a descrição do erro do Telegram, que
nunca contém o token.

Depois teste:

1. **Sem o secret.** Esta requisição precisa retornar HTTP 403 `{"error":"forbidden"}`:

   ```bash
   curl -i -X POST "$BOT_URI/webhook/telegram" -H 'Content-Type: application/json' -d '{}'
   ```

2. **Dono, com cold start.** Espere o serviço escalar a zero (cerca de 15 minutos sem requisições) e
   envie `/price hades` do chat do dono. Chega exatamente uma resposta, em até 30 segundos. O
   `/price cyberpunk` mostra um link da GOG que abre o jogo.
3. **Outros comandos.** `/watch epic cyberpunk-2077 BRL 7500` confirma a listagem (cria ou atualiza), e
   uma mensagem de texto comum recebe a dica de uso.
4. **Outro chat.** Envie `/price hades` de um segundo chat. Ele não pode receber resposta.
5. **Logs.** `gcloud run services logs read telegram-bot-go --region="$REGION"` mostra entradas JSON com
   `trace_id`, sem token, ID de chat nem texto de mensagem.

Se o secret do webhook vazar, adicione uma versão nova ao `TELEGRAM_WEBHOOK_SECRET` (Etapa 4), faça o
deploy de novo com `gh workflow run deploy.yml --ref main`, porque uma instância só lê os secrets quando
inicia, e rode o bloco acima de novo.

### Tirando o bot do Telegram do n8n

Até a feature 005, quem respondia aos comandos do Telegram era um workflow do n8n. Para migrar um deploy
existente, com o workflow antigo ainda publicado como caminho de volta:

1. Crie o `telegram.auto.tfvars` (Etapa 2).
2. Crie os dois secrets vazios e a `sa-telegram-bot`:

   ```bash
   terraform apply -var="project_id=${PROJECT_ID}" -var="region=${REGION}" \
     -target=module.storage_secrets -target=module.iam_wif
   ```

3. Adicione só as duas versões de secret do Telegram. Gere um secret de webhook novo e guarde o antigo
   até o fim:

   ```bash
   read -rsp 'Token do bot do Telegram: ' TELEGRAM_BOT_TOKEN; echo
   printf '%s' "$TELEGRAM_BOT_TOKEN" | tr -d '\r\n' | gcloud secrets versions add TELEGRAM_BOT_TOKEN --data-file=-
   openssl rand -hex 32 | tr -d '\r\n' | gcloud secrets versions add TELEGRAM_WEBHOOK_SECRET --data-file=-
   unset TELEGRAM_BOT_TOKEN
   ```

4. Rode o apply completo (Etapa 6) **antes** de a versão nova chegar à `main`: o `deploy.yml` publica o
   `telegram-bot-go` e falha se o Terraform ainda não o criou. Depois faça o merge e espere o deploy.
5. Registre o webhook e teste (Etapa 10). O Telegram tem um único webhook por bot, então isso move todos
   os comandos de uma vez.
6. **Se algo falhar**, aponte o Telegram de volta para o n8n, com o secret antigo:

   ```bash
   N8N_URI=$(terraform output -raw n8n_uri)
   read -rsp 'Secret antigo do webhook: ' N8N_WEBHOOK_SECRET; echo
   TELEGRAM_BOT_TOKEN=$(gcloud secrets versions access latest --secret=TELEGRAM_BOT_TOKEN | tr -d '\r\n')
   curl -sS --fail-with-body -K <(printf 'url = "https://api.telegram.org/bot%s/setWebhook"\n' "$TELEGRAM_BOT_TOKEN") \
     -H 'Content-Type: application/json' \
     -d @<(printf '{"url":"%s/webhook/spawnops-telegram-bot","secret_token":"%s","allowed_updates":["message"]}' \
       "$N8N_URI" "$N8N_WEBHOOK_SECRET")
   unset TELEGRAM_BOT_TOKEN N8N_WEBHOOK_SECRET
   ```

7. Quando o bot novo estiver funcionando, abra o n8n: despublique e apague o workflow
   `SpawnOps — Telegram Command Bot`, e apague a Data Table `spawnops_telegram_dedup` e a credencial
   `SpawnOps Telegram webhook secret`. Mantenha `SpawnOps Telegram bot` e `SpawnOps operator API token`: o
   workflow de alertas usa as duas.

### Adicionando o n8n a um deploy existente

Um deploy feito antes de o n8n ir para o Cloud Run só precisa das partes do n8n:

1. A Etapa 2 (banco no Neon e `n8n.auto.tfvars`).
2. Um apply parcial dos novos secrets vazios e da `sa-n8n`:

   ```bash
   terraform apply -var="project_id=${PROJECT_ID}" -var="region=${REGION}" \
     -target=module.storage_secrets -target=module.iam_wif
   ```

3. Só as duas versões de secret do n8n (rodar a Etapa 4 inteira de novo adicionaria versões novas
   aos outros secrets e trocaria o token de operador):

   ```bash
   read -rsp 'Senha da role n8n no Neon: ' N8N_DB_PASSWORD; echo
   printf '%s' "$N8N_DB_PASSWORD" | tr -d '\r\n' | gcloud secrets versions add N8N_DB_PASSWORD --data-file=-
   openssl rand -hex 32 | tr -d '\r\n' | gcloud secrets versions add N8N_ENCRYPTION_KEY --data-file=-
   unset N8N_DB_PASSWORD
   ```

4. A Etapa 5 (serviço privado e conta de dono) e depois a Etapa 6 (apply completo).
5. A verificação de readiness da Etapa 8 e depois a importação dos workflows. Desative antes
   os workflows na instância antiga do n8n: senão os alertas são despachados duas vezes, e um Telegram
   Trigger antigo pode tomar de volta o webhook do bot.

### Atualizando o n8n

O Terraform é dono da imagem do n8n (`n8n_image`), então atualizar é trocar a imagem e rodar
`terraform apply`. Na primeira subida, uma versão nova do n8n migra o banco `n8n` em uma única
transação, e algumas migrações não têm volta (a partir do n8n 3.0, as credenciais são
criptografadas com uma chave de dados que o n8n guarda no banco). Leia as breaking changes da
versão e teste o workflow nela antes de atualizar a produção. Se a versão descartar o
agendador em memória, remova antes `N8N_SCHEDULER_ENABLED=false` do módulo e verifique de novo o
comportamento ocioso (veja [n8n.pt-BR.md](n8n.pt-BR.md#n8n-no-cloud-run)).

1. **Espelhe a imagem.** O Cloud Run não consegue importar as imagens oficiais `n8nio/n8n`, que
   misturam camadas gzip e zstd (`ContainerImageImportFailed`), então a produção roda uma cópia em
   gzip no Artifact Registry. Essa cópia não é gerada pelo CI nem passa pelo gate `trivy image` do
   CI:

   ```bash
   N8N_VERSION=3.4.4
   N8N_MIRROR="${REGION}-docker.pkg.dev/${PROJECT_ID}/$(terraform output -raw artifact_registry_repository)/n8n:${N8N_VERSION}"
   gcloud auth configure-docker "${REGION}-docker.pkg.dev"
   echo "FROM docker.io/n8nio/n8n:${N8N_VERSION}" | docker buildx build --platform linux/amd64 \
     --output "type=image,name=${N8N_MIRROR},push=true,compression=gzip,force-compression=true" -
   echo "$N8N_MIRROR"
   ```

   Escaneie o espelho antes de usá-lo, com o gate em camadas da
   [decisão 11](decisions.pt-BR.md#11-a-imagem-do-n8n-é-um-espelho-da-oficial-com-um-gate-do-trivy-em-camadas).
   Achados CRITICAL com correção barram a atualização:
   `trivy image --exit-code 1 --severity CRITICAL --ignore-unfixed "$N8N_MIRROR"` (só ignore isso numa
   emergência documentada em que a versão nova reduz estritamente a exposição). Depois liste os
   achados HIGH com correção para triagem:
   `trivy image --severity HIGH,CRITICAL --ignore-unfixed "$N8N_MIRROR"`. Eles não barram quando
   todos vêm da imagem oficial, a versão não piora a que está rodando e os controles compensatórios
   continuam valendo. Registre as novas contagens na decisão 11 quando a linha de base aceita
   mudar.

   Defina `n8n_image` no `n8n.auto.tfvars` com o espelho impresso. O módulo define a URL base dos
   webhooks em `N8N_WEBHOOK_URL`, que o n8n 3.x lê. O n8n 1.x lê só `WEBHOOK_URL` e cairia em
   `https://<host>:5678/`, então não rode o módulo atual com uma imagem 1.x (a validação de
   `n8n_image` recusa imagens anteriores à 3.x). Um primeiro deploy
   esbarra no mesmo erro de importação na Etapa 5: crie o repositório antes
   (`terraform apply ... -target=module.cloud_run.google_artifact_registry_repository.images`) e
   envie o espelho antes da Etapa 5.
2. **Faça backup só do que você restauraria.** Crie um branch no Neon a partir do branch
   principal. Ele copia todos os bancos desse branch, inclusive o do `analytics-py`. Para voltar,
   coloque de novo a imagem anterior em `n8n_image` (para uma imagem 1.x, aplique a partir de um
   commit que ainda define `WEBHOOK_URL`) e restaure só o banco `n8n` a partir do branch de backup
   (por exemplo, `pg_dump` do `n8n` no branch de backup e depois `pg_restore --clean` no branch
   principal). Nunca resete o branch principal para o backup: isso também voltaria o histórico de
   preços e o estado dos alertas, e o dispatcher mandaria alertas antigos de novo.
3. **Pause o dispatcher durante a troca**, para que uma instância antiga e uma nova nunca
   despachem ao mesmo tempo: `gcloud scheduler jobs pause n8n-dispatch-alerts --location="$REGION"`,
   e defina `n8n_dispatch_paused = true` no `n8n.auto.tfvars` para o apply abaixo mantê-lo pausado
   (o Terraform retoma um job pausado fora dele).
4. **Aplique e acompanhe a primeira subida.** Rode `terraform apply` e acompanhe
   `gcloud run services logs read n8n --region="$REGION"`. As migrações rodam antes de
   `/healthz/readiness` responder 200, e o startup probe permite cerca de 240 s. A passagem da
   1.123.103 para a 3.4.4 levou cerca de 95 s em um teste local com 30 ms de latência no banco, e
   cerca de 60 s em produção. Se o probe desistir antes, o n8n desfaz a transação das migrações, a
   revisão nova falha e a revisão anterior continua servindo o banco intacto.
5. **Verifique e retome.** Rode os smoke tests do [n8n.pt-BR.md](n8n.pt-BR.md), depois defina
   `n8n_dispatch_paused = false` (ou remova a linha) e rode `terraform apply`, que retoma o job.
