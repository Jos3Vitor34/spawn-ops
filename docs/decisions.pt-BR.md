# Decisões de engenharia

> English: [decisions.md](decisions.md)

Os trade-offs que moldaram o SpawnOps, em formato curto. Cada item aponta para o registro
completo de pesquisa em `specs/`, onde estão as medições e as opções rejeitadas em detalhe.

As restrições por trás de quase todas as escolhas estão na
[constituição do projeto](../.specify/memory/constitution.md): o Go cuida de todo o I/O com as
lojas, o Python cuida do domínio e da persistência, os preços são centavos inteiros, nada fica
sempre ligado e o sistema inteiro custa menos de US$ 10 por mês.

---

## 1. O coletor lê o catálogo de um arquivo no GCS, não da API nem do banco

**Contexto.** O `collector-go` precisa da lista de listagens ativas no início de cada ciclo, mas
o catálogo pertence ao `analytics-py`.

**Decisão.** Depois de toda escrita no catálogo, o `analytics-py` exporta `active-listings.json`
para um bucket privado no GCS, e o `collector-go` lê esse arquivo.

**Rejeitado.**
- Uma chamada HTTP do coletor para a API: a coleta passaria a depender de a API estar no ar (e
  aquecida) às 03:00.
- Uma consulta SQL somente leitura a partir do Go: acoplaria o código Go ao schema do Alembic.

**Trade-off aceito.** O coletor pode ler um manifesto com alguns segundos de atraso. A coleta
continua funcionando enquanto a API está em deploy ou fora do ar.
[R-001 (Fase 1)](../specs/001-game-price-radar/research.md#r-001-decoupling-active-catalog-sync-between-analytics-py-and-collector-go)

## 2. Push do Pub/Sub com idempotência garantida pelo banco

**Contexto.** O Pub/Sub entrega pelo menos uma vez, mas um preço duplicado nunca pode duplicar o
histórico nem disparar um segundo alerta.

**Decisão.** Cada preço leva um `event_id` UUID v4 gerado no momento da coleta. Uma única
transação então:
- trava a linha da listagem (`SELECT ... FOR UPDATE`);
- insere o snapshot com `ON CONFLICT (event_id) DO NOTHING`;
- avalia as regras de promoção e grava o alerta e as entregas dele.

Uma reentrega não insere nada e é confirmada. As requisições push levam tokens OIDC assinados pelo
Google, verificados quanto a assinatura, issuer, audience e service account. Mensagens
problemáticas vão para um tópico de dead-letter após 5 tentativas.

**Rejeitado.**
- Um lock no Redis: acrescentaria uma instância sempre ligada.
- Deduplicação em memória: as instâncias escalam a zero, e várias podem rodar ao mesmo tempo.

**Trade-off aceito.** Os snapshots da mesma listagem são serializados pelo lock de linha. Isso não
é gargalo com quatro coletas por dia.
[R-004 (Fase 1)](../specs/001-game-price-radar/research.md#r-004-oidc-protected-pubsub-push-idempotency--deal-engine-concurrency-analytics-py)

## 3. Centavos inteiros de ponta a ponta, com conversão exata

**Contexto.** `19.99 * 100` dá `1998.9999999999998` em ponto flutuante binário, e os cálculos de
desconto e de menor preço histórico precisam ser exatos.

**Decisão.** Os preços são unidades mínimas inteiras em todo lugar: `int64` no Go, `StrictInt` no
Pydantic, `INTEGER` no PostgreSQL, inteiros no JSON e formatação por string no JavaScript do n8n.
Strings decimais são convertidas separando no `.` e chamando `strconv.ParseInt`, nunca
`ParseFloat`. Uma `currency` ISO 4217 obrigatória acompanha cada preço, e preços nunca são
comparados entre moedas.

**Rejeitado.** Floats, e `NUMERIC` com conversão nas bordas, que deixa o arredondamento a cargo de
cada consumidor.

**Trade-off aceito.** Cada adapter precisa do seu próprio parser exato e dos seus testes. A GOG,
por exemplo, devolve `"2499 BRL"`.
[R-002 (Fase 1)](../specs/001-game-price-radar/research.md#r-002-phase-1-storefront-adapters-steam--gog-and-exact-minor-unit-normalization)

## 4. PostgreSQL serverless no Neon em vez do Cloud SQL

**Contexto.** O sistema precisa de integridade relacional (`UNIQUE`, locks de linha,
`DISTINCT ON`) a custo quase zero.

**Decisão.** Neon PostgreSQL 16 no free tier:
- o runtime se conecta pelo endpoint pooled do PgBouncer (`statement_cache_size=0`);
- as migrações do Alembic rodam pelo endpoint direto, cujo secret só a identidade de deploy
  consegue ler.

**Rejeitado.** Cloud SQL: a menor instância custa cerca de US$ 9–15 por mês por ficar sempre
ligada.

**Trade-off aceito.** Um compute do Neon frio acrescenta latência à primeira consulta depois de um
período ocioso, além do cold start do Cloud Run.
[R-005 (Fase 1)](../specs/001-game-price-radar/research.md#r-005-serverless-postgresql-neon-connection-pooling-from-cloud-run)

## 5. Duas exceções síncronas limitadas, criadas por emenda à constituição

**Contexto.** A ingestão continua estritamente assíncrona via Pub/Sub, mas os fluxos interativos
(comparação sob demanda e comandos do Telegram) precisam de respostas ao vivo em segundos, o que um
request/reply assíncrono pelo Pub/Sub não consegue entregar.

**Decisão.** Duas emendas à constituição abrem caminhos síncronos estreitos e explícitos, mantendo
`collector-go → analytics-py` estritamente proibido:
- **Comparação sob demanda (Constituição v1.2.0):** `analytics-py → GET /internal/v1/search` no
  `collector-go`, só em cache miss — somente leitura, autenticado com OIDC e `roles/run.invoker`,
  com no máximo 4 s por loja e resultados parciais quando alguma está lenta ou com throttling,
  cache de 20 minutos e rate limit por chamador. O coletor aceita todo ingress, e o IAM só libera
  as service accounts do scheduler e do analytics.
- **Bot interativo do Telegram (Constituição v2.0.0):** `telegram-bot-go → analytics-py`
  (`GET /api/v1/prices/compare` e `POST /api/v1/catalog/watch`) — timeouts limitados por
  requisição (20 s no `/price`, 15 s no `/watch`) sem retentativas internas, `OPERATOR_API_TOKEN`
  do Secret Manager no `/watch` e sem contornar o rate limit público. O bot nunca chama o
  `collector-go`, as lojas, o PostgreSQL, o Pub/Sub nem o GCS diretamente.

**Rejeitado.**
- Um Serverless VPC Connector: cerca de US$ 7–15 por mês, acima do orçamento.
- Request/reply pelo Pub/Sub: lento demais para fluxos interativos.
- Scraping a partir do Python ou direto do bot do Telegram: todo o I/O com as lojas fica no
  `collector-go`, e todo acesso ao domínio/banco fica no `analytics-py`.
- Manter os comandos interativos do Telegram no n8n: os cold starts dele em produção levavam mediana
  de 105,5 s, estourando o orçamento de 30 s e disparando reenvios do webhook do Telegram.

**Trade-off aceito.** Existem dependências síncronas nos fluxos interativos, então as duas foram
mantidas estreitas, limitadas por timeouts estritos e documentadas como emendas formais em vez de
ficarem escondidas.
[R-001 (Fase 2)](../specs/002-multistore-price-comparison/research.md#r-001-bounded-read-only-search-path-analytics-py--collector-go--cloud-run-ingressconcurrency)
· [Pesquisa (005 bot do Telegram)](../specs/005-telegram-bot-go/research.md)

## 6. O cache da comparação é uma tabela no PostgreSQL

**Contexto.** Os resultados da comparação precisam sobreviver ao scale-to-zero e ser
compartilhados por até cinco instâncias da API.

**Decisão.** Uma tabela `price_search_cache` com chave na consulta normalizada e no escopo de
moeda, com expiração preguiçosa. Só vão para o cache os resultados em que todas as lojas
responderam com sucesso. As flags `is_tracked` e `beats_historical_low` são recalculadas em toda
resposta, então um cache hit nunca mostra estado desatualizado da lista de monitoramento.

**Rejeitado.**
- Memorystore for Redis: cerca de US$ 35 por mês, sempre ligado.
- Um LRU local ao processo: perdido no cold start e não compartilhado entre instâncias.
- GCS: latência de escrita e concorrência desajeitada.

**Trade-off aceito.** Um cache hit custa uma consulta ao banco (menos de 50 ms) em vez de uma
leitura em memória.
[R-003 (Fase 2)](../specs/002-multistore-price-comparison/research.md#r-003-comparison-cache-storage-neon-postgresql-vs-redis--memorystore)

## 7. Rate limit em memória, com chave no IP do cliente que o Cloud Run acrescenta

**Contexto.** O endpoint público de comparação pode disparar requisições ao vivo às lojas, então
precisa de proteção contra abuso.

**Decisão.** Um limitador limitado por instância permite 10 requisições a cada 60 s por chamador.
Ele roda antes de qualquer chamada ao banco ou ao coletor e responde `429` com `Retry-After`. A
chave do chamador é a última entrada do `X-Forwarded-For`, que o front end do Cloud Run acrescenta.
As entradas mais à esquerda vêm do cliente e podem ser falsificadas. Chamadores IPv4 têm o
endereço como chave (endereços IPv6 mapeados de IPv4 contam como IPv4), e chamadores IPv6, o seu
`/64`, para que trocar de endereço dentro do bloco de um mesmo assinante não gere novos limites.
Os limites são configuráveis entre 1 e 100 requisições e entre 10 e 3600 s, sem mais requisições
do que segundos (no máximo 1 requisição por segundo, em média), para que nenhuma configuração
desligue o limite. Tanto as configurações da aplicação quanto o Terraform aplicam esses limites.

**Rejeitado.**
- Contadores no PostgreSQL: uma rajada abusiva passaria a martelar o banco.
- Cloud Armor: acrescenta cobranças mensais fixas de política.

**Trade-off aceito.** Cada instância aplica o próprio limite, então o teto efetivo sobe com o
número de instâncias (no máximo cinco). Quem está atrás do mesmo NAT, ou no mesmo `/64` IPv6,
divide o mesmo limite. Um cliente dual-stack recebe um limite por família de endereço.
[R-004 (Fase 2)](../specs/002-multistore-price-comparison/research.md#r-004-per-caller-rate-limiting-on-get-apiv1pricescompare)

## 8. Os alertas congelam o contexto de outras lojas

**Contexto.** Um alerta deve dizer se outra loja está mais barata, e essa informação não pode
mudar depois.

**Decisão.** Quando um alerta é criado, a mesma transação guarda em `cross_store_context` o menor
preço concorrente. Esse preço vem do mesmo jogo, na mesma moeda, entre as listagens ativas com
snapshot `available` das últimas 24 horas.

**Rejeitado.** Calcular o contexto na leitura dos alertas: o histórico mudaria com o tempo, e
toda consulta de polling pagaria por joins laterais.

**Trade-off aceito.** O contexto só é tão recente quanto a última coleta das listagens
concorrentes.
[R-005 (Fase 2)](../specs/002-multistore-price-comparison/research.md#r-005-cross-store-best-price-alert-context-fr-011)

## 9. O estado das entregas fica no PostgreSQL, e o n8n não guarda estado

**Contexto.** O n8n roda 15 minutos depois de cada coleta (a cada 6 horas) e não guarda memória entre execuções, e um canal que
falha sempre não pode bloquear alertas mais novos.

**Decisão.** Cada canal confirma a sua entrega de volta à API. Uma falha agenda `next_retry_at`
com backoff de 5 min, 30 min, 2 h e depois 6 h, e a 5ª falha leva a entrega para `dead_letter`.
O `/alerts/pending` devolve só as entregas que já estão na hora, servindo primeiro as nunca
tentadas. Uma entrega no Telegram só conta como feita quando a resposta é 2xx com `ok === true` e
um `message_id`. O texto de erro é sanitizado porque o `last_error` é de leitura pública.

**Rejeitado.** Guardar o estado das novas tentativas dentro do n8n, que não é durável nem
consultável.

**Trade-off aceito.** A latência de entrega é limitada pelo agendamento do despacho, não é em tempo
real: um alerta novo sai cerca de 15–20 minutos depois da coleta dele, e uma retentativa espera a
próxima execução, 6 horas depois (o despacho roda 4 vezes por dia para manter o Neon no free tier).
[R-006 (Fase 2)](../specs/002-multistore-price-comparison/research.md#r-006-delivery-retry-backoff-dead_letter-terminal-status--telegram-verification-fr-015fr-018)

## 10. As lojas são integradas por endpoints JSON públicos, e a Nuuvem saiu do escopo

**Contexto.** Cada loja tem a sua própria API, e algumas usam proteção anti-bot. A Nuuvem estava
planejada como uma quarta loja, só em BRL.

**Decisão.** Cada loja tem hosts de origem fixos, validação estrita de IDs (para evitar SSRF),
redirecionamentos desligados e limite de 1 MiB por resposta:
- Steam: `appdetails` e `storesearch`;
- GOG: a API de preços e o `catalog.gog.com`;
- Epic: o endpoint `store.epicgames.com/graphql`, cotando só o `BASE_GAME` com slug exato.

A Nuuvem foi lançada primeiro atrás de `NUUVEM_ENABLED=false`, porque o `www.nuuvem.com` responde
a clientes que não são navegadores com um desafio anti-bot em HTML, então o formato do JSON nunca
pôde ser verificado. Em 2026-12-03 ela saiu do escopo: o adapter desligado era código morto que não
podia ser testado contra a loja real, e acrescentava `nuuvem: skipped` a toda resposta de
comparação. As lojas suportadas agora são `steam`, `gog` e `epic`.

**Rejeitado.**
- Um navegador headless: pesado demais para um container de 256 MiB, e os cold starts passariam
  de 4 s.
- Agregadores de terceiros: acrescentam dependência de chave de API e perdem o preço exato por
  moeda.

**Trade-off aceito.** A comparação não tem nenhuma loja só brasileira. Trazer a Nuuvem de volta
exige nova pesquisa, nova spec e código novo, não só ligar uma flag.
[R-002 (Fase 2)](../specs/002-multistore-price-comparison/research.md#r-002-storefront-integration-strategy-steam-gog-nuuvem-epic-games-store)

## 11. A imagem do n8n é um espelho da oficial, com um gate do Trivy em camadas

**Contexto.** O SpawnOps gera as imagens do `collector-go`, do `analytics-py` e do `telegram-bot-go`, e
o `deploy.yml` barra qualquer uma delas com um achado HIGH ou CRITICAL que tenha correção. O n8n é diferente: a
produção roda a versão oficial `n8nio/n8n`, recomprimida em gzip só porque o Cloud Run não importa
as camadas misturadas em gzip e zstd. O SpawnOps não consegue corrigir os pacotes de Node.js e do
sistema dentro dessa imagem, e as versões oficiais saem com achados HIGH que têm correção.

**Decisão.** O operador escaneia o espelho antes de cada troca de versão do n8n. Achados CRITICAL
com correção barram a atualização, exceto numa emergência documentada em que a versão nova reduz
estritamente a exposição. Achados HIGH com correção são reportados e triados, e não barram
quando todos vêm da imagem oficial, a versão nova não piora o perfil de vulnerabilidades da que
está rodando e os controles compensatórios continuam valendo:
- `N8N_BLOCK_ENV_ACCESS_IN_NODE=true`, e o n8n roda só o workflow versionado neste
  repositório, sem código de usuário não confiável;
- o webhook dele autentica cada requisição (um token OIDC do Google);
- a service account `sa-n8n` só lê os seus 2 secrets, e o n8n tem um banco próprio.

O Terraform também recusa imagens do n8n anteriores à 3.x, porque o módulo depende do
comportamento da 3.x (`N8N_WEBHOOK_URL` e a checagem de readiness que espera os webhooks).

Linha de base aceita: a 3.4.4 tem 53 achados HIGH e 0 CRITICAL (escaneada em 2026-12-05). A imagem
1.123.103 que ela substituiu tinha 108 HIGH e 12 CRITICAL. Esta seção é atualizada sempre que a
linha de base aceita mudar.

**Rejeitado.**
- Barrar atualizações do n8n por qualquer achado HIGH: a produção ficaria presa em versões mais
  antigas e mais vulneráveis.
- Gerar o n8n no CI a partir de um Dockerfile próprio: aumenta os minutos de CI e as permissões de
  deploy no serviço `n8n`, e ainda herda os pacotes da imagem oficial, a menos que o n8n seja
  compilado a partir do código-fonte.

**Trade-off aceito.** O serviço n8n roda com achados HIGH conhecidos e triados da imagem oficial,
em vez de declarar um gate que a imagem oficial não consegue passar. As imagens próprias mantêm o
gate que barra HIGH/CRITICAL.
[R-006 (n8n no Cloud Run)](../specs/003-n8n-cloud-run/research.md#r-006-container-image-management-gzip-mirror-vulnerability-policy--terraform-ownership)
