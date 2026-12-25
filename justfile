set shell := ["bash", "-uc"]

# On Windows `just` runs the first `bash` on `PATH`, which can be `System32\bash.exe`, the
#  WSL launcher; `sh` comes only with Git for Windows:
#  https://github.com/casey/just/blob/debd90f78f42da6b74bfd405435ed4c9fe5d84dd/src/command_ext.rs#L51-L97
set windows-shell := ["sh", "-uc"]

export UV_NO_SYNC := if env("CI", "") != "" { "true" } else { "false" }
export UV_LOCKED := if env("CI", "") != "" { "true" } else { "false" }

code_dirs := "src tests benchmarks"

[doc("Show the recipes")]
default:
    @just --list

[group("setup")]
[doc("Install the default groups")]
install:
    uv sync

[group("setup")]
[doc("Install only what the lint job needs")]
install-lint:
    uv sync --only-group lint

[group("setup")]
[doc("Install what the typecheck job needs: the project and the imports of the tests and benchmarks")]
install-typecheck:
    uv sync --no-default-groups --group typecheck --group benchmarks

[group("setup")]
[doc("Install only what the test job needs")]
install-tests:
    uv sync --no-default-groups --group tests

[group("setup")]
[doc("Install only what the benchmark job needs")]
install-benchmarks:
    uv sync --no-default-groups --group benchmarks

[group("setup")]
[doc("Re-lock dependencies")]
lock:
    UV_LOCKED=false uv lock

# `codespell` reads tracked files only, so an untracked local file cannot fail the gate; `uv.lock` holds hashes.
[group("check")]
[doc("Check the formatting, lint, the spelling, the Markdown and the workflows")]
lint:
    uv run ruff format --check .
    uv run ruff check .
    git ls-files -z -- ':!uv.lock' | xargs -0 uv run codespell
    git ls-files -z -- '*.md' | xargs -0 uv run pymarkdown scan
    uv run zizmor .github

[group("check")]
[doc("Auto-fix lint findings, then reformat")]
format:
    uv run ruff check --fix-only .
    uv run ruff format .

[group("check")]
[doc("Type-check every code directory")]
typecheck:
    uv run mypy {{ code_dirs }}

[group("check")]
[doc("Check every link in the tracked Markdown files")]
links:
    git ls-files -z -- '*.md' | xargs -0 lychee --no-progress --include-fragments

[group("check")]
[doc("Run every check CI runs except the links, which need the network")]
ci: lint typecheck test

[group("test")]
[doc("Run the test suite, for example: `just test -k folders`")]
[positional-arguments]
test *args:
    uv run pytest "$@"

# Locally this measures the wall clock; in CI, `CodSpeedHQ/action` runs it and counts instructions.
[group("test")]
[doc("Run the benchmarks of `benchmarks/`")]
bench:
    uv run pytest --codspeed benchmarks

[group("schema")]
[doc("Write the JSON Schema of the config file; the test suite fails while it is stale")]
schema:
    uv run python -m telegram_reposter.schema > schema/config.schema.json.new || { rm schema/config.schema.json.new; exit 1; }
    mv schema/config.schema.json.new schema/config.schema.json
