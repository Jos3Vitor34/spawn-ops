# Como contribuir com o SpawnOps

> English: [CONTRIBUTING.md](CONTRIBUTING.md)

O SpawnOps é um projeto de portfólio mantido por uma pessoa. Relatos de bugs, correções pequenas e
melhorias na documentação são bem-vindos. Ao participar, você concorda em seguir o
[código de conduta](CODE_OF_CONDUCT.pt-BR.md).

## Antes de escrever código

| Você quer | Comece por aqui |
| --- | --- |
| Relatar um problema de segurança | O formulário privado da [política de segurança](SECURITY.md), nunca uma issue pública |
| Relatar um bug | Um [relato de bug](https://github.com/Jos3Vitor34/spawn-ops/issues/new?template=bug_report.yml) |
| Corrigir um bug, um erro de digitação ou um link quebrado | Um pull request. Os pequenos não precisam de issue |
| Adicionar ou mudar um comportamento, um contrato da API ou a arquitetura | Um [pedido de funcionalidade](https://github.com/Jos3Vitor34/spawn-ops/issues/new?template=feature_request.yml), e espere a resposta |
| Atualizar uma dependência | Nada a fazer: o Dependabot abre esses pull requests todo mês |

Um comportamento novo é projetado antes de virar código: o design fica em [`specs/`](specs/), e os
contratos de lá definem o que o código deve fazer. Um pull request que pula essa etapa provavelmente
vai ter que voltar a ela.

## Prepare o ambiente

[docs/local-development.pt-BR.md](docs/local-development.pt-BR.md) mostra como rodar os dois serviços
com PostgreSQL e emulador do Pub/Sub locais. Você não precisa de uma conta no Google Cloud.

## Faça a mudança

1. Faça um fork do repositório e crie uma branch a partir da `main` atualizada, com o nome
   `<tipo>/<nome-curto>`, por exemplo `fix/gog-price-parsing`.
2. Para um comportamento novo ou uma correção de bug, escreva o teste primeiro e confira que ele falha
   pelo motivo certo.
3. Escreva código, comentários, mensagens de log e commits em inglês. Os commits seguem o
   [Conventional Commits](https://www.conventionalcommits.org/), por exemplo
   `fix(collector-go): reject negative GOG prices`.
4. Quando mudar um guia que tem um par `.pt-BR.md`, atualize os dois arquivos. Se você não escreve em
   inglês, avise no pull request.

Estas regras vêm da [constituição do projeto](.specify/memory/constitution.md) e não têm exceção:

- Preços são centavos inteiros com uma moeda ISO 4217. Nada de ponto flutuante nem de comparação entre
  moedas.
- O `collector-go` nunca chama o `analytics-py`. Ele publica no Pub/Sub.
- Nenhuma credencial no repositório, nem mesmo expirada.
- Nada fica sempre ligado: todo serviço do Cloud Run escala a zero.

## Rode os quality gates

Rode os gates das áreas em que você mexeu. Os comandos de Go, Python, Terraform e dos scanners do
repositório estão em
[docs/local-development.pt-BR.md](docs/local-development.pt-BR.md#quality-gates). O CI roda os mesmos
gates de novo e exige pelo menos 85% de cobertura de testes nas duas linguagens.

## Abra o pull request

- Preencha o modelo, incluindo a linha de cada princípio da constituição. "Not affected" é uma
  resposta válida.
- Trate de um assunto só por pull request.
- Os workflows de pull requests vindos de forks esperam a aprovação de quem mantém o projeto, então o
  CI não começa na hora.
- O merge exige o check `CI success` verde e nenhum alerta alto ou crítico do CodeQL. Quem mantém o
  projeto faz o merge, e todo merge na `main` vai para produção.

Assistentes de IA são bem-vindos, e este projeto também os usa. A responsabilidade pelo que você envia
é sua: leia, teste e esteja pronto para explicar.

## Licença

As contribuições são licenciadas sob a [Apache License 2.0](LICENSE), como o resto do projeto.
