# Run as a service

A service runs `telegram-reposter run` in the background, starts it again 30 seconds after it fails, and starts it when you log in. This folder holds one for Linux with systemd: [`linux/telegram-reposter@.service`](linux/telegram-reposter@.service). One copy of it runs per config, named after the config file.

## Linux

1. Put the config in `~/.config/telegram-reposter/` under a name of Latin letters, digits, `_` or `-` ending in `.yaml`, such as `~/.config/telegram-reposter/news.yaml`, since the unit adds `.yaml` to the service name to find it, and give each config in that folder its own `session` name, since two copies on one session file stop with `database is locked`. Already running it from another folder? Move it first, as [Move a config you already run](#move-a-config-you-already-run) says.

   Either way, run `telegram-reposter run ~/.config/telegram-reposter/news.yaml` once in a terminal to log in, as [Run](../../README.md#run) says, so the session file lands beside the config the service reads, and stop it with Ctrl+C once `Reposting.catch_up.end` shows.
2. Put the credentials in `~/.config/telegram-reposter/env`, which only you can read, since the service does not see your shell's `export`. Every config's service reads this one file, so skip this step when it already holds them, such as for a second config. To change them, run the same lines: they write a new private file of their own and swap it in only once the write succeeded, so a service that starts meanwhile never reads half a file. A service already running reads the new ones only after `systemctl --user restart telegram-reposter@news`.

   ```sh
   tmp=$(mktemp ~/.config/telegram-reposter/env.XXXXXX)
   printf 'TELEGRAM_API_ID=%s\nTELEGRAM_API_HASH=%s\n' 'your api_id' 'your api_hash' > "$tmp" && mv "$tmp" ~/.config/telegram-reposter/env
   ```

3. Install the unit and start it for `news.yaml`:

   ```sh
   mkdir -p ~/.config/systemd/user
   curl -fsSL -o ~/.config/systemd/user/telegram-reposter@.service https://raw.githubusercontent.com/Danipulok/telegram-reposter/main/docs/service/linux/telegram-reposter@.service
   systemctl --user daemon-reload
   systemctl --user enable --now telegram-reposter@news
   ```

The unit runs the command from `~/.local/bin`, where `uv tool install` puts it; if yours is elsewhere (`command -v telegram-reposter`), change `ExecStart` in the copy. To keep it running while you are logged out, and to start it at boot, run `loginctl enable-linger` once.

## Move a config you already run

Bring its login and its delivery history along from the folder you run it from, or it logs in again and reads each chat as new:

1. Stop it there.
2. If two of your configs use the same `session` name, such as the example's `main`, change it in one of them, and rename that config's `<session>.session` and `<session>.deliveries.sqlite` (and their `-wal` and `-shm` files, if there are any) to the new name, or one overwrites the other. With `postgres` in the config, its schema takes the place of the `.deliveries.sqlite` file: if the two configs use different databases, rename that config's schema, as [Keep the deliveries on a PostgreSQL server](../../README.md#keep-the-deliveries-on-a-postgresql-server) says; if they use the same one, they already share one schema, so copy it under the new name, connected as the user in the config's `postgres` value, or the other config loses what it knew:

   ```sql
   BEGIN ISOLATION LEVEL REPEATABLE READ;
   CREATE SCHEMA "new-name";
   CREATE TABLE "new-name".deliveries (LIKE "old-name".deliveries INCLUDING ALL);
   INSERT INTO "new-name".deliveries SELECT * FROM "old-name".deliveries;
   CREATE TABLE "new-name".cursors (LIKE "old-name".cursors INCLUDING ALL);
   INSERT INTO "new-name".cursors SELECT * FROM "old-name".cursors;
   COMMIT;
   ```

   Stop the other config too until the copy is done, or a post it sends meanwhile is missing from the copy and the moved config sends it again. From then on each config keeps its own history, so if both send one chat to one target, each sends every new post there: take that route out of one of them first.

3. If two of your configs have the same file name, such as `config.yaml` in two folders, give each a name of its own as you move it, since the folder holds one file per name and the service is named after the file.
4. Move each config into `~/.config/telegram-reposter/` under a name step 1 of [Linux](#linux) allows, so a `config.yml` becomes `config.yaml`, together with its `<session>.session` and `<session>.deliveries.sqlite` (and their `-wal` and `-shm` files, if there are any).

Then go on with step 1 of [Linux](#linux), from its terminal run.

## Log and stop

Read its log with `journalctl --user -u telegram-reposter@news -f`.

`systemctl --user stop telegram-reposter@news` stops it as Ctrl+C does, and kills it if it is still sending after 90 seconds. A post whose messages were going out at that moment is not sent again, so its target can miss it or its last messages. To give it longer, run `systemctl --user edit telegram-reposter@news` and set `TimeoutStopSec=` to the seconds it may take, such as `TimeoutStopSec=300`, under `[Service]`.

The files it downloads to copy a post of a chat that restricts forwarding go to `~/.cache/telegram-reposter/news/`, which is emptied whenever it starts or stops, so a kill leaves none behind.
