# Run as a service

A service runs `telegram-reposter run` in the background. This folder holds one for Linux with systemd: [`linux/telegram-reposter@.service`](linux/telegram-reposter@.service).

| When | The service |
| --- | --- |
| You log in | starts it |
| It fails | starts it again 30 seconds later |
| You have several configs | runs one copy per config, named after the config file |

## 1. Put the config in place

Put it in `~/.config/telegram-reposter/`, such as `~/.config/telegram-reposter/news.yaml`.

| Rule | Why |
| --- | --- |
| The file name has only Latin letters, digits, `_` or `-`, and ends in `.yaml` | The unit adds `.yaml` to the service name to find it. |
| Each config in that folder has its own `session` name | A second copy on one session file stops with one line saying another `telegram-reposter` uses it. |

!!! tip "Already running it from another folder?"
    Move it first, as [Move a config you already run](#move-a-config-you-already-run) says.

## 2. Log in once

```sh
telegram-reposter run ~/.config/telegram-reposter/news.yaml
```

It asks for the login as [Run](../run.md) says. The session file lands beside the config the service reads. Stop it with `Ctrl+C` once `Reposting.catch_up.end` shows.

## 3. Save the credentials

```sh
tmp=$(mktemp ~/.config/telegram-reposter/env.XXXXXX)
printf 'TELEGRAM_API_ID=%s\nTELEGRAM_API_HASH=%s\n' 'your api_id' 'your api_hash' > "$tmp" && mv "$tmp" ~/.config/telegram-reposter/env
```

The service does not see your shell's `export`, so it reads them from `~/.config/telegram-reposter/env`. Only you can read that file.

Every config's service reads this one file. Skip this step when it already holds them, such as for a second config.

??? note "Change the credentials"
    Run the same lines. They write a new private file of their own and swap it in only once the write succeeded, so a service that starts meanwhile never reads half a file.

    A service already running reads the new ones only after a restart:

    ```sh
    systemctl --user restart telegram-reposter@news
    ```

## 4. Install and start the unit

```sh
mkdir -p ~/.config/systemd/user
curl -fsSL -o ~/.config/systemd/user/telegram-reposter@.service https://raw.githubusercontent.com/Danipulok/telegram-reposter/main/docs/service/linux/telegram-reposter@.service
systemctl --user daemon-reload
systemctl --user enable --now telegram-reposter@news
```

This starts it for `news.yaml`.

!!! tip "Keep it running while you are logged out"
    Run `loginctl enable-linger` once. It also starts the service at boot.

??? note "`telegram-reposter` is not in `~/.local/bin`"
    The unit runs the command from `~/.local/bin`, where `uv tool install` puts it. Find yours with `command -v telegram-reposter`, then change `ExecStart` in the copy.

## Read the log

```sh
journalctl --user -u telegram-reposter@news -f
```

## Stop it

```sh
systemctl --user stop telegram-reposter@news
```

It stops as `Ctrl+C` does. If it is still sending after 90 seconds, it is killed.

??? warning "A kill can lose a post"
    A post whose messages were going out at that moment is not sent again. Its target can miss it, or its last messages.

### Give it longer to stop

```sh
systemctl --user edit telegram-reposter@news
```

Under `[Service]`, set `TimeoutStopSec=` to the seconds it may take:

```ini
[Service]
TimeoutStopSec=300
```

??? note "Where downloaded files go"
    To copy a post of a chat that restricts forwarding, it downloads the files to `~/.cache/telegram-reposter/news/`. That folder is emptied whenever it starts or stops, so a kill leaves none behind.

## Move a config you already run

Bring its login and its delivery history along from the folder you run it from. Otherwise it logs in again and reads each chat as new.

1. Stop it there.
2. Fix any clash between your configs:

    | Clash | What to do | Why |
    | --- | --- | --- |
    | Two configs use the same `session` name, such as the example's `main` | Change it in one of them. Rename that config's `<session>.session` and `<session>.deliveries.sqlite` (and their `-wal` and `-shm` files, if there are any) to the new name. | Otherwise one overwrites the other. |
    | Same `session` name, this config with `postgres`, the other on another database or without `postgres` | Rename this config's schema, as [PostgreSQL](../postgres.md#rename-a-session) says. | The schema takes the place of the `.deliveries.sqlite` file. |
    | Same `session` name, both with `postgres`, on the same database | Copy the shared schema under the new name, as below. | Otherwise the other config loses what it knew. |
    | Two configs have the same file name, such as `config.yaml` in two folders | Give each a name of its own as you move it. | The folder holds one file per name, and the service is named after the file. |

    ??? example "Copy a shared PostgreSQL schema"
        Stop the other config too until the copy is done, or a post it sends meanwhile is missing from the copy and the moved config sends it again. Connect as the user in the config's `postgres` value:

        ```sql
        BEGIN ISOLATION LEVEL REPEATABLE READ;
        CREATE SCHEMA "new-name";
        CREATE TABLE "new-name".deliveries (LIKE "old-name".deliveries INCLUDING ALL);
        INSERT INTO "new-name".deliveries SELECT * FROM "old-name".deliveries;
        CREATE TABLE "new-name".cursors (LIKE "old-name".cursors INCLUDING ALL);
        INSERT INTO "new-name".cursors SELECT * FROM "old-name".cursors;
        COMMIT;
        ```

        From then on each config keeps its own history. If both send one chat to one target, each sends every new post there, so take that route out of one of them first.

3. Move each config into `~/.config/telegram-reposter/` under a name [step 1](#1-put-the-config-in-place) allows, so a `config.yml` becomes `config.yaml`. Move its `<session>.session` and `<session>.deliveries.sqlite` (and their `-wal` and `-shm` files, if there are any) with it.
4. Go on with [step 2: Log in once](#2-log-in-once).
