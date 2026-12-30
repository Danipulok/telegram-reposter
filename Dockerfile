# Both stages run the interpreter at `/usr/local/bin/python3.14`, so the virtual environment moves between them.
FROM ghcr.io/astral-sh/uv:0.14.0-python3.14-trixie@sha256:aacd0adc5a22550481e9f2d0d74bf221b55f4d6180c65a6f9fe137314ed130ba AS build

# Set by `just image`; without it, the version is read from `.git`, which a build from the git URL keeps.
ARG VERSION

ENV UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /build

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-default-groups --extra postgres --no-install-project

COPY README.md LICENSE ./
COPY src ./src
COPY .git ./.git
# Git sees every file not copied above as deleted, so the version came out dirty: tag `v9.9.9` built as `9.9.10.dev0+ga4952b400.d20261230`.
RUN if [ -z "$VERSION" ]; then git ls-files -z --deleted | xargs -0 --no-run-if-empty git update-index --skip-worktree; fi
RUN SETUPTOOLS_SCM_PRETEND_VERSION="$VERSION" uv sync --locked --no-default-groups --extra postgres --no-editable


FROM python:3.14-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0

COPY --from=build /build/.venv /build/.venv
ENV PATH="/build/.venv/bin:$PATH"

# Any user can run it: `compose.yaml` sets the owner of the mounted folder.
USER 1000:1000
WORKDIR /data

# A kill after `stop_grace_period` skips Python's temporary file cleanup, and a restart keeps `/tmp`, so it is emptied at every start.
#  https://github.com/docker/docs/blob/5103ce13ce3cd0bf242f0bc278d2fe2f50e21e60/content/manuals/engine/storage/drivers/_index.md?plain=1#L95-L96
ENTRYPOINT ["sh", "-c", "find /tmp -mindepth 1 -delete; exec telegram-reposter \"$@\"", "telegram-reposter"]
CMD ["run", "config.yaml"]
