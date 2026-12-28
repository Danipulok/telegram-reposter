# Install

=== ":lucide-package: Release"

    You need [`uv`](https://docs.astral.sh/uv/getting-started/installation/).

    ```sh
    uv tool install --python 3.14 telegram-reposter
    ```

    Every release and its notes: [GitHub Releases](https://github.com/Danipulok/telegram-reposter/releases).

=== ":lucide-git-branch: Git"

    The newest code on `main`, before it is released. You need [`uv`](https://docs.astral.sh/uv/getting-started/installation/) and [`git`](https://git-scm.com/downloads).

    ```sh
    uv tool install --python 3.14 --exclude-newer "7 days" git+https://github.com/Danipulok/telegram-reposter
    ```

=== ":lucide-container: Docker"

    You need [Docker](https://docs.docker.com/get-started/get-docker/) with Compose. The whole setup is on [Run in Docker](docker.md).

## Update

=== ":lucide-package: uv"

    ```sh
    uv tool upgrade telegram-reposter
    ```

=== ":lucide-container: Docker"

    ```sh
    docker compose up -d --build
    ```

## Remove

=== ":lucide-package: uv"

    ```sh
    uv tool uninstall telegram-reposter
    ```

=== ":lucide-container: Docker"

    ```sh
    docker compose down --rmi all
    ```

!!! tip "Your files stay"
    Updating or removing never touches your config, your session file or `<session>.deliveries.sqlite`.
