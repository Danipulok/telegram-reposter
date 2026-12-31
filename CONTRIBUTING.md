# Contributing

## Setup

Install the tools and run the checks as the [contributing page](docs/contributing.md) of the docs says. `just ci` runs the lint, type and test checks, the lint covering the Markdown and workflow files too. CI also runs the tests on every supported Python, the benchmarks and a check of every link, so run `just bench` too when you change `src/`, and `just links` when you change a link. `just --list` names each recipe, and `just format` applies the fixes that can be applied automatically.

The tests need no Telegram account. If your change touches what gets sent, also run it once from a channel you own into a chat you own, and say in the pull request what arrived.

## Commits

Each commit is one change that passes `just ci` on its own. Messages follow [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/) with a scope, on one line: `fix(sending): keep the caption of the last album item`.

## Pull requests

Open the pull request against `main`. Say what changes for someone using the tool, and how you checked it.

## License

By contributing, you agree that your contribution is licensed under the [GNU Affero General Public License, version 3 or later](LICENSE), as the README says.
