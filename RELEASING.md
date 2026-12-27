# Releasing

A release is one pushed tag. The version comes from the tag (`v0.2.0` builds `0.2.0`), and the `Release` workflow (`.github/workflows/release.yml`) builds the wheel and the sdist, checks that the wheel starts, attests where they were built, uploads them to PyPI and creates the GitHub release with notes made from the commit titles since the previous release.

## Once, before the first release

1. On GitHub, open Settings, then Environments, and add an environment named `pypi`. Adding yourself as a required reviewer there makes each upload wait for your click.
2. On PyPI, add a pending publisher as <https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/> shows, with these values:
   - PyPI project name: `telegram-reposter`
   - Owner: `Danipulok`
   - Repository name: `telegram-reposter`
   - Workflow name: `release.yml`
   - Environment name: `pypi`

   The first upload then creates the project, and no PyPI token is stored anywhere.

## Each release

1. Run `just changelog` on an up to date `main` and read the notes: each line is the title of a `feat`, `fix` or `perf` commit since the last release; a pre-release does not count, so the notes of `v0.2.0` also list what `v0.2.0-rc1` had.
2. Tag and push:

   ```sh
   git tag v0.2.0
   git push origin v0.2.0
   ```

   A tag that is more than `v` and three numbers, such as `v0.2.0-rc1` or `v0.2.0rc1`, makes a pre-release.

3. Watch the `Release` run on the Actions page; it ends with the release on <https://github.com/Danipulok/telegram-reposter/releases>.

## After the first release

Once the first version has been on PyPI for a week, change the install command in the README's Install section to the PyPI name, `uv tool install --python 3.14 --exclude-newer "7 days" telegram-reposter`, and drop `git` from what it asks for. Until then that command finds nothing: `--exclude-newer "7 days"` hides every upload younger than a week, the first one included.

## Trying the build

To try the build without releasing, open a pull request that changes the workflow, the `justfile`, `pyproject.toml` or `cliff.toml`, or run the `Release` workflow by hand from the Actions page: both build and check the wheel, and upload nothing.
