set shell := ["bash", "-uc"]

# On Windows `just` runs the first `bash` on `PATH`, which can be `System32\bash.exe`, the
#  WSL launcher; `sh` comes only with Git for Windows:
#  https://github.com/casey/just/blob/debd90f78f42da6b74bfd405435ed4c9fe5d84dd/src/command_ext.rs#L51-L97
set windows-shell := ["sh", "-uc"]

export UV_NO_SYNC := if env("CI", "") != "" { "true" } else { "false" }
export UV_LOCKED := if env("CI", "") != "" { "true" } else { "false" }

code_dirs := "src tests benchmarks"
git_cliff := "uvx git-cliff@2.14.2"
chrome := env("CHROME", "google-chrome")
checkout_url := "file://" + replace(justfile_directory(), " ", "%20")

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
[doc("Install only what the documentation site needs")]
install-docs:
    uv sync --only-group docs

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
    git ls-files -z -- '*.md' | xargs -0 lychee --no-progress --include-fragments --remap '^https://raw\.githubusercontent\.com/Danipulok/telegram-reposter/main/(.*)$ {{ checkout_url }}/$1'

[group("check")]
[doc("Run every check CI runs except the links and the images, which need the network or Docker")]
ci: lint typecheck test docs-build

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

[group("docs")]
[doc("Render `docs/assets/banner.png` and `docs/assets/logo.png` from `scripts/banner/` with headless Chrome (`CHROME` names another binary); the fonts load from Google Fonts")]
docs-banner:
    "{{ chrome }}" --headless=new --disable-gpu --hide-scrollbars --default-background-color=00000000 --window-size=256,256 --virtual-time-budget=8000 --screenshot="{{ justfile_directory() }}/docs/assets/logo.png" "{{ checkout_url }}/scripts/banner/logo.html"
    "{{ chrome }}" --headless=new --disable-gpu --hide-scrollbars --window-size=1280,640 --virtual-time-budget=8000 --screenshot="{{ justfile_directory() }}/docs/assets/banner.png" "{{ checkout_url }}/scripts/banner/banner.html"

[group("docs")]
[doc("Build the documentation site into `site/`, failing on a broken page, anchor or menu entry")]
docs-build:
    uv run zensical build --clean --strict
    @if grep -rnoE 'href="[^":]*\.md(#[^"]*)?"' site; then echo 'docs-build: the link above points at a page that was not built; fix its path in the page or in `nav` of `zensical.toml`' >&2; exit 1; fi

[group("docs")]
[doc("Serve the documentation site at `http://localhost:8000`, rebuilt on every change")]
docs-serve:
    uv run zensical serve

# The build context's `.git` is a pointer file in a linked worktree, so the version is passed in.
[group("docker")]
[doc("Build the container image from this tree, and check it starts and holds the PostgreSQL driver")]
image:
    docker build --build-arg VERSION="$(uvx --from hatch==1.16.5 hatch version)" --tag telegram-reposter:local .
    docker run --rm telegram-reposter:local --version
    docker run --rm --entrypoint python telegram-reposter:local -c 'import psycopg'

# Compose reads the two credentials before it builds, so it is given stand-ins.
[group("docker")]
[doc("Build the image as `compose.yaml` does, from the git URL at a pushed commit, and check it starts and holds the PostgreSQL driver")]
[positional-arguments]
image-git ref:
    REPOSTER_REF="$1" TELEGRAM_API_ID=0 TELEGRAM_API_HASH=0 docker compose build
    docker run --rm telegram-reposter:local --version
    docker run --rm --entrypoint python telegram-reposter:local -c 'import psycopg'

[group("release")]
[doc("Print the notes of the commits since the last release (a pre-release does not count)")]
changelog:
    {{ git_cliff }} --unreleased

# Two tags on one commit give `hatch-vcs` either version, so a tag build names its own and checks the wheel reports it.
[group("release")]
[doc("Build the wheel and the sdist into `dist/`, and check the wheel starts; with a tag, build that tag's version")]
[positional-arguments]
dist tag="":
    #!/usr/bin/env bash
    set -euo pipefail
    if [[ -n "$1" ]]; then
        export SETUPTOOLS_SCM_PRETEND_VERSION="${1#v}"
    fi

    uv build --clear
    built=$(uv run --isolated --no-project --with dist/*.whl telegram-reposter --version)
    echo "$built"
    if [[ -n "$1" && "$built" != "${1#v}" ]]; then
        echo "dist: the wheel reports $built, but the tag is $1" >&2
        exit 1
    fi

[group("release")]
[doc("Create the GitHub release of a pushed tag, with its notes and `dist/`")]
[positional-arguments]
release-github tag:
    #!/usr/bin/env bash
    set -euo pipefail
    stable='^v[0-9]+\.[0-9]+\.[0-9]+$'
    prerelease=true
    if [[ "$1" =~ $stable ]]; then
        prerelease=false
    fi

    # A pre-release never counts as the previous release, so a release candidate's notes also run from the last full release.
    previous=$(git tag --merged "$1" --sort=-v:refname | grep -E "$stable" | grep -vxF "$1" | head -n 1 || true)

    if [[ -n "$previous" ]]; then
        notes=$({{ git_cliff }} "$previous..$1" --tag "$1" --strip all)
    else
        # A first release has no range to name; `--latest` alone would read the newest tag in the clone, not this one.
        notes=$({{ git_cliff }} --latest --tag-pattern "^$(sed 's/[][\.^$*+?(){}|]/\\&/g' <<< "$1")\$" --strip all)
    fi

    gh release create "$1" dist/* --verify-tag --prerelease="$prerelease" --notes "$notes"

[group("release")]
[doc("Upload `dist/` to PyPI; in CI it signs in through trusted publishing")]
publish:
    uv publish
