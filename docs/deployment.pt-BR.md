# Deploy em produção (bootstrap do Terraform em duas etapas)

> English: [deployment.md](deployment.md)

Como provisionar a stack inteira em um projeto GCP novo e publicá-la via GitHub Actions sem chaves.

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
[Workflow de alertas no n8n](n8n.pt-BR.md#workflow-de-alertas-no-n8n) e
[Bot de comandos do Telegram no n8n](n8n.pt-BR.md#bot-de-comandos-do-telegram-no-n8n).

Um deploy saudável fica assim no console do Cloud Run: os dois serviços em `us-central1`,
escalando entre os picos de uso nos últimos 7 dias.

![Visão geral do Cloud Run com analytics-py e collector-go saudáveis em us-central1](assets/cloud-run-services.png)
