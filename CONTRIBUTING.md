# Contributing to SpawnOps

> Português: [CONTRIBUTING.pt-BR.md](CONTRIBUTING.pt-BR.md)

SpawnOps is a portfolio project with one maintainer. Bug reports, small fixes and documentation
improvements are welcome. By taking part, you agree to follow the
[code of conduct](CODE_OF_CONDUCT.md).

## Before you write code

| You want to | Start here |
| --- | --- |
| Report a security problem | The private form in the [security policy](SECURITY.md), never a public issue |
| Report a bug | A [bug report](https://github.com/Jos3Vitor34/spawn-ops/issues/new?template=bug_report.yml) |
| Fix a bug, a typo or a broken link | A pull request. Small ones do not need an issue |
| Add or change a behavior, an API contract or the architecture | A [feature request](https://github.com/Jos3Vitor34/spawn-ops/issues/new?template=feature_request.yml), and wait for an answer |
| Update a dependency | Nothing to do: Dependabot opens those pull requests every month |

New behavior is designed before it is coded: the design goes into [`specs/`](specs/), and the
contracts there decide what the code must do. A pull request that skips this step will probably be
asked to go back to it.

## Set up

[docs/local-development.md](docs/local-development.md) shows how to run both services against a local
PostgreSQL and Pub/Sub emulator. You do not need a Google Cloud account.

## Make the change

1. Fork the repository and create a branch from an up-to-date `main`, named `<type>/<short-name>`,
   for example `fix/gog-price-parsing`.
2. For a new behavior or a bug fix, write the test first and check that it fails for the right
   reason.
3. Write code, comments, log messages and commits in English. Commits follow
   [Conventional Commits](https://www.conventionalcommits.org/), for example
   `fix(collector-go): reject negative GOG prices`.
4. When you change a guide that has a `.pt-BR.md` twin, update both files. If you do not write
   Portuguese, say so in the pull request.

These rules come from the [project constitution](.specify/memory/constitution.md) and have no
exceptions:

- Prices are integer cents with an ISO 4217 currency. No floating point, and no comparison between
  currencies.
- `collector-go` never calls `analytics-py`. It publishes to Pub/Sub.
- No credentials in the repository, not even expired ones.
- Nothing stays always on: every Cloud Run service scales to zero.

## Run the quality gates

Run the gates of the areas that you touched. The commands for Go, Python, Terraform and the
repository scanners are in
[docs/local-development.md](docs/local-development.md#quality-gates). CI runs the same gates again
and requires at least 85% test coverage in both languages.

## Open the pull request

- Fill in the template, including the line for each constitution principle. "Not affected" is a valid
  answer.
- Keep one subject per pull request.
- Workflows on pull requests from forks wait for the maintainer's approval, so CI does not start right
  away.
- A merge needs a green `CI success` check and no high or critical CodeQL alert. The maintainer does
  the merge, and every merge to `main` goes to production.

AI assistants are welcome, and this project uses them too. You are responsible for what you submit:
read it, test it and be ready to explain it.

## License

Contributions are licensed under the [Apache License 2.0](LICENSE), like the rest of the project.
