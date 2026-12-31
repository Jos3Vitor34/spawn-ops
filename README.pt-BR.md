# SpawnOps — Radar de Preços de Jogos

[![CI](https://github.com/Jos3Vitor34/spawn-ops/actions/workflows/ci.yml/badge.svg)](https://github.com/Jos3Vitor34/spawn-ops/actions/workflows/ci.yml)
[![Deploy](https://github.com/Jos3Vitor34/spawn-ops/actions/workflows/deploy.yml/badge.svg)](https://github.com/Jos3Vitor34/spawn-ops/actions/workflows/deploy.yml)
[![CodeQL](https://github.com/Jos3Vitor34/spawn-ops/actions/workflows/codeql.yml/badge.svg)](https://github.com/Jos3Vitor34/spawn-ops/actions/workflows/codeql.yml)
[![Cobertura de Go e Python: no mínimo 85%, exigida no CI](https://img.shields.io/badge/Go_%7C_Python_coverage-%E2%89%A5_85%25_(CI_gate)-brightgreen)](.github/workflows/ci.yml)
[![Licença: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Go 1.26+](https://img.shields.io/badge/Go-1.26+-00ADD8?logo=go&logoColor=white)](services/collector-go/)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)](services/analytics-py/)
[![Terraform](https://img.shields.io/badge/Terraform-IaC-7B42BC?logo=terraform&logoColor=white)](infra/terraform/)
[![GCP Serverless](https://img.shields.io/badge/GCP-Serverless-4285F4?logo=googlecloud&logoColor=white)](infra/terraform/)

> English: [README.md](README.md)

**O SpawnOps acompanha preços de jogos na Steam, GOG e Epic Games Store, encontra promoções reais e
avisa no Discord e no Telegram. Ele roda em uma stack 100% serverless e orientada a eventos no
Google Cloud (Go, Python, Pub/Sub, Cloud Run, Terraform) por menos de US$ 10 por mês.**

Uma etiqueta de "-70%" não diz se aquele é o menor preço já registrado nem se outra loja vende o
mesmo jogo mais barato. O SpawnOps responde às duas perguntas.

Ele mantém um histórico de preços exato em centavos inteiros por moeda, detecta três tipos de
promoção (menor preço histórico, preço-alvo atingido, grande desconto), nunca envia o mesmo alerta
duas vezes e compara o mesmo jogo entre lojas sob demanda, tanto por uma API pública quanto por um
bot do Telegram restrito ao dono (`/price`, `/watch`).

<table>
  <tr>
    <td align="center"><img src="docs/assets/discord-alert.png" alt="Alertas de promoção de Red Dead Redemption 2 e Cyberpunk 2077 como embeds no Discord" height="560"><br><sub>Discord</sub></td>
    <td align="center"><img src="docs/assets/telegram-alert.png" alt="Os mesmos alertas de promoção como mensagens no Telegram" height="560"><br><sub>Telegram</sub></td>
  </tr>
</table>

<sub>Os mesmos alertas nos dois canais, de uma execução real em 2026-12-02. A linha de comparação
entre lojas mostra o Cyberpunk 2077 a R$ 59,97 na Steam e a R$ 59,95 na GOG.</sub>

<p align="center"><img src="docs/assets/telegram-price-command.gif" alt="O comando /price cyberpunk 2077 no Telegram: cerca de 6 segundos depois do envio, uma única resposta lista os preços por loja em BRL e USD, com links" width="420"></p>

<sub>O `/price` no bot do Telegram do dono, gravado em tempo real em 2026-12-26, quando o bot ainda rodava
no n8n. O n8n já estava acordado e os preços vieram do cache de 20 minutos, então a resposta levou cerca
de 6 s. O serviço em Go que o substituiu envia a mesma resposta (veja
[Lições da produção](#lições-da-produção)).</sub>

## Teste ao vivo

A API pública roda em produção no Cloud Run. Compare um jogo entre lojas (os preços são centavos
inteiros e nunca são convertidos entre moedas):

```bash
curl -s "https://analytics-py-eckzrbtrta-uc.a.run.app/api/v1/prices/compare?q=Cyberpunk%202077&currency=BRL" \
  | jq -r '.offers_by_currency.BRL[] | select(.title == "Cyberpunk 2077")
           | "\(.storefront)\t\(.final_price_cents)\t\(.discount_percent)% off"'
```

```text
gog	5995	70% off
epic	5997	70% off
steam	5997	70% off
```

<sub>Capturado em 2026-12-26; os preços mudam. Sem o `select`, a resposta também traz DLCs,
trilhas sonoras e edições, ordenadas depois dos títulos exatos (veja
[Limitações conhecidas](#limitações-conhecidas)).</sub>

- Documentação OpenAPI interativa: [`/docs`](https://analytics-py-eckzrbtrta-uc.a.run.app/docs)
- Promoções atuais por moeda: [`/api/v1/deals`](https://analytics-py-eckzrbtrta-uc.a.run.app/api/v1/deals)
- Jogos monitorados: [`/api/v1/games`](https://analytics-py-eckzrbtrta-uc.a.run.app/api/v1/games)

Todos os serviços escalam a zero, então a primeira requisição depois de um período ocioso pode
levar 10–20 s (cold start). O endpoint de comparação tem rate limit de 10 requisições por minuto
por chamador e cache de 20 minutos.

## Destaques de engenharia

- **Orientado a eventos, sem acoplamento síncrono na ingestão.** O coletor em Go lê o catálogo de
  um manifesto no GCS e publica `PriceCollectedEvent`s no Pub/Sub. O Pub/Sub os entrega por push,
  com tokens OIDC assinados pelo Google, ao serviço Python, e um tópico de dead-letter segura as
  mensagens problemáticas. O coletor nunca chama a API.
- **Corretude financeira.** Os preços são centavos inteiros de ponta a ponta (`int64` no Go,
  `StrictInt` no Pydantic, `INTEGER` no PostgreSQL, formatação com inteiros e strings nas mensagens). As strings
  decimais da GOG são convertidas com aritmética exata de strings. As moedas nunca são comparadas
  nem misturadas.
- **Efeito exatamente uma vez sobre entrega pelo menos uma vez.** Cada preço leva um `event_id`
  UUID v4 com restrição `UNIQUE` e `ON CONFLICT DO NOTHING`, e a supressão de alertas impede que
  snapshots repetidos alertem de novo.
- **Busca entre lojas resiliente.** Um fan-out paralelo com orçamento de 4 s por loja devolve
  resultados parciais em vez de falhar. Rate limiters por domínio, cache de 20 minutos e rate
  limit por chamador protegem as lojas.
- **Segurança sem chaves.** O GitHub Actions faz o deploy via Workload Identity Federation (sem
  chaves de service account). Os endpoints internos exigem IAM do Cloud Run ou OIDC verificado, os
  secrets ficam no Secret Manager e as URLs das lojas passam por uma allowlist estrita de hosts.
- **FinOps desde o design.** Tudo escala a zero, inclusive o n8n (veja a fatura medida em
  [Custo em produção](#custo-em-produção)): ele roda no Cloud Run com cobrança por requisição, acordado
  por uma chamada OIDC do Cloud Scheduler. O pipeline de deploy falha se um dos três serviços que ele
  publica ficar com mínimo de instâncias diferente de zero, e o Terraform fixa o n8n em 0.
- **Monitoramento como código.** O Terraform declara quatro alertas do Cloud Monitoring (fila de
  dead-letter, respostas 5xx, execuções do Scheduler com falha e 7 horas sem preço publicado), cada um
  com o runbook na notificação, mais
  [um dashboard de operação](docs/architecture.pt-BR.md#monitoramento).
- **Quality gates.** O projeto foi feito com testes primeiro, com cerca de 17 mil linhas de teste
  para cerca de 9 mil linhas de código dos serviços. O CI roda `go test -race`, `mypy --strict`,
  gates de cobertura de 85% para Go e Python (de 94% a 97% em dezembro de 2026), testes dos módulos
  Terraform (`terraform test`) e os scanners govulncheck, pip-audit, gitleaks e Trivy. O CodeQL
  analisa os três serviços e os workflows.
- **Testes de contrato nos dois lados.** O publicador em Go e o consumidor em Python são testados
  contra o mesmo schema de evento do Pub/Sub, então uma mudança de contrato que chegue a só um deles
  quebra o CI. A API pública é comparada com o contrato OpenAPI nos dois sentidos.

## Arquitetura

```mermaid
flowchart TD
    SCHED["Cloud Scheduler<br/>0 */6 * * * (OIDC)"] -->|POST /internal/collect| COL
    GCS[("GCS<br/>active-listings.json")] -->|lê o catálogo| COL
    COL["collector-go<br/>Go 1.27, Cloud Run min=0, max=2, concurrency=8"] -->|HTTPS com rate limit| STORES["Steam / GOG / Epic<br/>BRL + USD"]
    COL -->|PriceCollectedEvent v1.0| TOPIC[["Pub/Sub: raw-game-prices"]]
    TOPIC -->|push com OIDC| ANA["analytics-py<br/>Python 3.12, FastAPI, Cloud Run min=0"]
    TOPIC -.->|após 5 tentativas com falha| DLQ[["raw-game-prices-dlq"]]
    ANA --> NEON[("Neon serverless<br/>PostgreSQL 16")]
    ANA -->|exporta após escritas no catálogo| GCS
    DSCHED["Cloud Scheduler<br/>15 */6 * * * (OIDC)"] -->|POST /webhook/spawnops-dispatch-alerts| N8N
    N8N["n8n no Cloud Run (min=0, max=1)<br/>deal-alert-dispatcher"] -->|"GET /api/v1/alerts/pending"| ANA
    N8N -->|"1 entrega/s"| DISCORD["Discord"]
    N8N -->|"1 entrega/s"| TELEGRAM["Telegram"]
    N8N -->|ack por canal| ANA
    ANA -->|"GET /internal/v1/search em cache miss (OIDC, run.invoker)"| COL
    TELEGRAM -->|"POST /webhook/telegram (secret token)"| BOT
    BOT["telegram-bot-go<br/>Go 1.27, Cloud Run min=0, max=1"] -->|"/price, /watch"| ANA
    BOT -->|resposta| TELEGRAM
    N8N --> N8NDB[("Neon<br/>banco n8n")]
```

Como as fronteiras, os invariantes, os custos e o modelo de segurança se encaixam:
[docs/architecture.pt-BR.md](docs/architecture.pt-BR.md).

![O workflow deal-alert-dispatcher no editor do n8n: webhook, verificação do OIDC do Google, um ramo 401 e um loop cadenciado que envia cada entrega ao Discord ou ao Telegram e informa o status](docs/assets/n8n-deal-alert-dispatcher.png)

<sub>O workflow de alertas de produção no n8n 3.x no Cloud Run. Ele só roda para uma chamada do Cloud
Scheduler com token OIDC do Google verificado, envia cada entrega pendente ao Discord ou ao Telegram,
uma por segundo, e confirma cada uma por canal.</sub>

## Trade-offs de design

| Decisão | Em vez de | Custo aceito |
| --- | --- | --- |
| [Push do Pub/Sub, com idempotência garantida por um `UNIQUE (event_id)` no PostgreSQL](docs/decisions.pt-BR.md#2-push-do-pubsub-com-idempotência-garantida-pelo-banco) | Um lock no Redis (sempre ligado) ou deduplicação em memória (perdida ao escalar a zero) | Um lock de linha serializa os snapshots de cada listing |
| [PostgreSQL serverless no Neon](docs/decisions.pt-BR.md#4-postgresql-serverless-no-neon-em-vez-do-cloud-sql) | Cloud SQL, cerca de US$ 9–15 por mês porque nunca desliga | A primeira consulta depois de um período ocioso é mais lenta |
| [Cache de comparação em uma tabela do PostgreSQL](docs/decisions.pt-BR.md#6-o-cache-da-comparação-é-uma-tabela-no-postgresql) | Memorystore para Redis, cerca de US$ 35 por mês | Um cache hit custa uma consulta ao banco (menos de 50 ms) |
| [Dois caminhos síncronos limitados, só para fluxos interativos](docs/decisions.pt-BR.md#5-duas-exceções-síncronas-limitadas-criadas-por-emenda-à-constituição) | Request/reply via Pub/Sub, lento demais para chamadas interativas | Dependências em tempo de execução nos fluxos interativos, limitadas por timeouts estritos (4 s/loja em cache miss; 20 s/15 s no bot) |

[docs/decisions.pt-BR.md](docs/decisions.pt-BR.md) traz as onze, com as opções rejeitadas e links
para a pesquisa por trás delas.

## Custo em produção

De 1 a 26 de dezembro de 2026, a produção usou R$ 10,64 de Google Cloud a preço de tabela: R$ 9,05
de Cloud Run, R$ 0,87 de Secret Manager e R$ 0,72 de Artifact Registry, um ritmo de cerca de R$ 13
por mês. Isso inclui tudo o que rodou nesses 26 dias: os três serviços do Cloud Run
(`collector-go`, `analytics-py` e n8n), a coleta agendada a cada 6 horas, as comparações sob
demanda, o despacho de alertas e o upgrade do n8n para a 3.x. Os descontos do free tier e os
créditos cobriram tudo, então o custo líquido foi R$ 0,00. O n8n não acrescenta custo fixo: ele só é cobrado enquanto atende um despacho do Cloud
Scheduler (15 minutos depois de cada coleta, 120 por mês), e o banco
dele divide o free tier do Neon que já existia (estimativa por componente em
[docs/architecture.pt-BR.md](docs/architecture.pt-BR.md#finops-serverless-abaixo-de-us-10mês)).
Um orçamento mensal de R$ 60 envia alertas em 50%, 90% e 100% do gasto bruto. Os créditos ficam
de fora, então o crédito de teste gratuito não esconde o uso real. O Terraform gerencia o
orçamento como `google_billing_budget` em
[`infra/terraform/environments/prod/budget.tf`](infra/terraform/environments/prod/budget.tf).
Os alertas e o dashboard usam só métricas gratuitas da GCP. O Google pretende cobrar por alertas a
partir de 2027-09-01, no mínimo, o que somaria no máximo cerca de US$ 1,75 por mês.

<p align="center"><img src="docs/assets/gcp-billing.png" alt="Relatório de faturamento do Google Cloud por serviço de 1–26 de dezembro de 2026: custo de uso de R$ 9,05 no Cloud Run, R$ 0,87 no Secret Manager, R$ 0,72 no Artifact Registry e R$ 0,00 no Cloud Logging, Cloud Storage e Pub/Sub; as economias levam todos os subtotais a R$ 0,00" width="800"></p>

## Stack tecnológica

| Camada | Tecnologias |
| --- | --- |
| Linguagens | Go 1.27 (`go.mod` ≥ 1.26), Python 3.12, HCL (Terraform), SQL |
| Serviço coletor (`collector-go`) | Biblioteca padrão do Go (`net/http`, `log/slog`), `golang.org/x/time/rate` (rate limiting por loja), `golang.org/x/sync/errgroup` (worker pools limitados), `google/uuid` |
| Bot do Telegram (`telegram-bot-go`) | Só a biblioteca padrão do Go |
| API de análise (`analytics-py`) | FastAPI, Uvicorn, Pydantic v2, SQLAlchemy 2.1 (async) + asyncpg, Alembic, structlog, httpx |
| Dados | PostgreSQL 16 (Neon serverless em produção), Google Cloud Storage (manifesto do catálogo) |
| Mensageria | Google Cloud Pub/Sub (assinatura push com OIDC, tópico de dead-letter) |
| Nuvem (GCP) | Cloud Run (scale-to-zero), Cloud Scheduler, Pub/Sub, Cloud Storage, Secret Manager, Artifact Registry, Cloud Monitoring, IAM, Workload Identity Federation |
| Automação e notificações | n8n 3.x no Cloud Run (imagem oficial espelhada no Artifact Registry e escaneada com o Trivy antes de cada upgrade, workflows disparados por webhook), Discord, Telegram Bot API |
| Infraestrutura como código | Terraform ≥ 1.9 (provider `google` `~> 8.12`), módulos reutilizáveis |
| Contêineres | Builds Docker multi-stage (imagem distroless não-root para Go, `python:3.12-slim` para Python), Docker Compose para desenvolvimento local (PostgreSQL + emulador do Pub/Sub) |
| CI/CD | GitHub Actions (deploy sem chaves via WIF), uv (gerenciamento de dependências Python) |
| Testes e qualidade | pytest, pytest-asyncio, pytest-cov, `go test -race` (cobertura ≥ 85% nas duas linguagens), `terraform test`, Ruff, mypy `--strict`, `go vet`, golangci-lint |
| Varredura de segurança | CodeQL, govulncheck, pip-audit, gitleaks, Trivy (sistema de arquivos, IaC e imagens de contêiner) |
| Processo | Desenvolvimento orientado a especificação ([Spec Kit](https://github.com/github/spec-kit)), TDD, Conventional Commits |

Manifestos de dependências: [`services/analytics-py/pyproject.toml`](services/analytics-py/pyproject.toml)
(versões fixadas no `uv.lock`) e [`services/collector-go/go.mod`](services/collector-go/go.mod)
(checksums no `go.sum`). O [`services/telegram-bot-go/go.mod`](services/telegram-bot-go/go.mod) não tem
dependências.

## Estrutura do repositório

```text
services/collector-go/     Coletor em Go (cmd/collector, internal/{adapter,catalog,collector,config,domain,httpserver,publisher,search})
services/telegram-bot-go/  Bot do Telegram em Go (cmd/telegram-bot, internal/{analytics,command,config,dedup,format,httpserver,telegram})
services/analytics-py/     Serviço FastAPI (src/spawnops_analytics/{api,core,db,schemas,services}, alembic/, tests/)
workflows/n8n/             deal-alert-dispatcher.json (vem não publicado)
infra/terraform/           modules/{iam-wif,storage-secrets,pubsub,cloud-run,scheduler,monitoring} + environments/prod
.github/workflows/         ci.yml (todos os gates + scanners), deploy.yml (deploy sem chaves via WIF)
specs/001-game-price-radar/ spec, plan, research, modelo de dados, contratos, tasks e quickstart da Fase 1
specs/002-multistore-price-comparison/ artefatos de design da Fase 2 (mesma estrutura)
specs/003-n8n-cloud-run/   artefatos de design do n8n serverless no Cloud Run (sem modelo de dados)
specs/004-monitoring-as-code/ artefatos de design dos alertas e do dashboard do Cloud Monitoring
specs/005-telegram-bot-go/ artefatos de design do bot do Telegram em Go (sem modelo de dados)
docs/                      Guias de arquitetura, API, desenvolvimento local, n8n e deploy (EN + PT-BR)
docker-compose.yml         PostgreSQL 16 + emulador do Pub/Sub para desenvolvimento local e testes de integração
.env.example               Configurações locais dos serviços (copie para .env.local)
```

## Início rápido (local)

Você precisa do Docker com Compose e do [`uv`](https://docs.astral.sh/uv/), que instala o Python
3.12 se ele faltar. No Windows, rode os comandos no Git Bash.

```bash
git clone https://github.com/Jos3Vitor34/spawn-ops.git
cd spawn-ops
cp .env.example .env.local              # padrões só para uso local, sem credenciais reais
docker compose up -d --wait             # PostgreSQL 16 + emulador do Pub/Sub
set -a; . ./.env.local; set +a          # exporta as configurações para este terminal

cd services/analytics-py
uv sync
uv run alembic upgrade head
uv run uvicorn spawnops_analytics.main:app --host 127.0.0.1 --port 8000
```

Abra <http://127.0.0.1:8000/docs> para ver o Swagger UI. Para subir o coletor em Go (Go 1.26+),
rodar uma coleta real pelo emulador do Pub/Sub e rodar os quality gates, siga
[docs/local-development.pt-BR.md](docs/local-development.pt-BR.md).

## Documentação

| Guia | Conteúdo |
| --- | --- |
| [Arquitetura](docs/architecture.pt-BR.md) | Fluxo de dados, fronteiras poliglotas, bot do Telegram, invariantes financeiros, monitoramento, orçamento FinOps, modelo de segurança |
| [Decisões de engenharia](docs/decisions.pt-BR.md) | Onze trade-offs (contexto, decisão, opções rejeitadas, custo aceito) com links para os registros de pesquisa |
| [API](docs/api.pt-BR.md) | Endpoints e autenticação, allowlist de URLs das lojas, novas tentativas de entrega, comparação entre lojas |
| [Desenvolvimento local](docs/local-development.pt-BR.md) | Ambiente, como rodar os serviços, quality gates |
| [Workflow do n8n](docs/n8n.pt-BR.md) | n8n no Cloud Run, o dispatcher de alertas e o smoke test dele |
| [Deploy](docs/deployment.pt-BR.md) | Bootstrap do Terraform em etapas (incluindo o n8n e a conta de dono), secrets, variables do GitHub, verificação da produção, configuração e triagem dos alertas, registro do webhook do Telegram |
| [Changelog](CHANGELOG.md) | O que cada versão adicionou, mudou e corrigiu (em inglês) |
| [Como contribuir](CONTRIBUTING.pt-BR.md) | Como relatar um bug, propor uma mudança e abrir um pull request |
| [Política de segurança](SECURITY.md) | Como reportar uma vulnerabilidade |

## Lições da produção

Rodar a stack em produção revelou problemas que as suítes de teste não tinham como pegar:

- **O Cloud Run não conseguia importar a imagem oficial do n8n.** As camadas dela misturam
  compressão gzip e zstd, e o deploy falhava com `ContainerImageImportFailed`. A produção roda
  um espelho recomprimido em gzip no Artifact Registry. A imagem oficial vem com achados HIGH
  que o SpawnOps não tem como corrigir, então o espelho tem seu próprio gate do Trivy em camadas
  ([decisão 11](docs/decisions.pt-BR.md#11-a-imagem-do-n8n-é-um-espelho-da-oficial-com-um-gate-do-trivy-em-camadas)).
- **O scale-to-zero esgotava o pool de banco do n8n.** Com CPU alocada só durante as
  requisições, os jobs em segundo plano do n8n 3.x esgotavam o pool de conexões padrão enquanto a
  CPU estava limitada, e os webhooks respondiam HTTP 503 `Database is not ready`. Um pool maior
  com timeouts mais longos ([#24](https://github.com/Jos3Vitor34/spawn-ops/pull/24)) e o scheduler durável do n8n desligado, sem uso
  porque o Cloud Scheduler dispara os workflows ([#25](https://github.com/Jos3Vitor34/spawn-ops/pull/25)), tornaram os erros raros, mas não os
  eliminaram: em 22 de dezembro um despacho bateu no mesmo timeout e recebeu um 503, o único 5xx em
  produção entre 7 e 26 de dezembro. O despacho seguinte, seis horas depois, funcionou. CPU sempre
  alocada evitaria o problema, e foi rejeitada pelo custo.
- **Um comando no Telegram, duas respostas.** O n8n leva 90–100 s para subir do zero, mas o Telegram
  reenvia uma atualização quando não recebe resposta em cerca de 60 s, então o primeiro comando
  depois de um período ocioso rodava duas vezes. Gravar cada `update_id` antes de agir acabou com as
  repetições ([#32](https://github.com/Jos3Vitor34/spawn-ops/pull/32)), mas a primeira resposta ainda levava cerca de dois minutos. Num
  teste dos dois ambientes de execução do Cloud Run, o n8n subiu com mediana de 66 a 82 s, ainda lento
  demais para um chat. Por isso os comandos foram para um pequeno serviço em Go, e o n8n ficou com os
  alertas agendados, em que ninguém está esperando ([pesquisa](specs/005-telegram-bot-go/research.md)).
- **Um gatilho barato mantinha o banco acordado.** Cada vez que o n8n acorda, o compute do Neon
  fica ativo por cerca de 20 minutos, então um despacho a cada 30 minutos o mantinha ativo quase o
  dia todo. O dispatcher agora roda 15 minutos depois de cada coleta (cerca de 10 horas de compute
  por mês), e o Terraform pode pausá-lo com uma variável ([#26](https://github.com/Jos3Vitor34/spawn-ops/pull/26)).

## Limitações conhecidas

- **Três lojas.** Steam, GOG e Epic Games Store. A Nuuvem saiu do escopo porque o site responde a
  clientes que não são navegadores com um desafio anti-bot (veja a
  [decisão 10](docs/decisions.pt-BR.md#10-as-lojas-são-integradas-por-endpoints-json-públicos-e-a-nuuvem-saiu-do-escopo)).
- **A relevância é léxica.** A comparação ordena as ofertas pelo quanto o título casa com as
  palavras da busca, depois pagas antes de gratuitas, depois preço. Ela não entende abreviações
  nem sinônimos, e os resultados da busca da Steam não são filtrados por tipo de produto. Uma DLC
  cujo título contém todas as palavras da busca aparece logo depois de um título exato, e numa
  busca parcial como `cyberpunk` uma DLC mais barata pode ficar acima do jogo base.
- **Os preços do catálogo podem ter até 6 horas.** A coleta agendada roda a cada 6 horas; só o
  endpoint de comparação consulta as lojas ao vivo.
- **Cold starts.** O scale-to-zero troca a latência da primeira requisição por custo. O primeiro
  comando do Telegram depois de um período ocioso precisa subir o `telegram-bot-go`, o `analytics-py` e
  o `collector-go`. O bot espera os preços por no máximo 20 s e depois avisa que o tempo esgotou.
- **Os alertas cobrem a plataforma, não cada entrega no Discord ou no Telegram.** Uma entrega que
  esgota as tentativas é marcada como `dead_letter` no PostgreSQL, e nenhum alerta observa essa tabela.
- **O n8n roda em uma única instância.** Sem um broker de fila, o n8n guarda estado em processo,
  então o serviço fica limitado a uma instância. O Terraform provisiona o serviço, mas os
  workflows e as credenciais deles são importados e configurados no editor do n8n.
- **O rate limit por chamador usa o IP do cliente.** Quem está atrás do mesmo NAT divide o mesmo
  limite.

## Roadmap

- **Testes de carga.** Medir o endpoint de comparação com cache frio e quente, e o rate limit dele
  sob pressão.

## Desenvolvimento orientado a especificação

Este repositório segue o [Spec Kit](https://github.com/github/spec-kit). Os artefatos de design da
Fase 1 estão em [`specs/001-game-price-radar/`](specs/001-game-price-radar/), os da Fase 2 em
[`specs/002-multistore-price-comparison/`](specs/002-multistore-price-comparison/), os do n8n
serverless em [`specs/003-n8n-cloud-run/`](specs/003-n8n-cloud-run/), os do monitoramento em
[`specs/004-monitoring-as-code/`](specs/004-monitoring-as-code/) e os do bot do Telegram em
[`specs/005-telegram-bot-go/`](specs/005-telegram-bot-go/): spec, plan, decisões de pesquisa,
modelo de dados (quando há um), contratos, tasks e quickstart. As regras de governança estão na
constituição do projeto,
[`.specify/memory/constitution.md`](.specify/memory/constitution.md).

O código foi escrito com agentes de IA dentro desse processo. Um agente (Antigravity) redige os
artefatos do Spec Kit, e outro (Claude Code) implementa as tasks aprovadas com testes primeiro e
roda os quality gates. Eu defino os requisitos, aprovo cada design, faço o merge de cada pull
request depois do CI verde e opero a produção. As instruções dos agentes estão versionadas em
[`GEMINI.md`](GEMINI.md) e [`CLAUDE.md`](CLAUDE.md).

## Licença

Licenciado sob a [Apache License 2.0](LICENSE).
