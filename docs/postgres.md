# PostgreSQL

Keep the deliveries on a PostgreSQL server instead of the file beside the config. Use it to back them up with a server you already run, or to read them with SQL.

The login stays in `<session>.session` beside the config either way, so keep that file.

## 1. Install the extra

The `postgres` extra adds the `psycopg` driver. Run the command that matches your install, over it; it keeps your config, session file and deliveries.

=== ":lucide-package: Release"

    ```sh
    uv tool install --python 3.14 'telegram-reposter[postgres]'
    ```

=== ":lucide-git-branch: Git"

    For an install from the newest code on `main`. Needs [`git`](https://git-scm.com/downloads).

    ```sh
    uv tool install --python 3.14 --exclude-newer "7 days" 'telegram-reposter[postgres] @ git+https://github.com/Danipulok/telegram-reposter'
    ```

=== ":lucide-container: Docker"

    The image already comes with the extra. Nothing to install.

## 2. Point the config at the server

Write the server as a [connection string](https://www.postgresql.org/docs/current/libpq-connect.html#LIBPQ-CONNSTRING):

```yaml title="config.yaml"
postgres: postgresql://reposter@db.example.com/reposter?sslmode=verify-full&sslrootcert=/etc/ssl/certs/ca-certificates.crt
```

Keep the password out of the config:

| You run it | Put the password in |
| --- | --- |
| In a terminal | A [password file](https://www.postgresql.org/docs/current/libpq-pgpass.html), or `PGPASSWORD`, which the driver reads |
| As a [service](service/README.md) | The password file: the service does not see your shell's `PGPASSWORD`, and reads the file since it runs as you |
| In [Docker](docker.md) | A password file in `data`, readable only by you, named in the string: `?passfile=/data/pgpass&...` |

??? note "What `sslmode` and `sslrootcert` do"
    They make it refuse to connect without TLS, and check the server's certificate against the authorities in that file, so nobody between you and the server can pose as it.

    | System | The list of authorities |
    | --- | --- |
    | Debian, Ubuntu | `/etc/ssl/certs/ca-certificates.crt` |
    | macOS | `/etc/ssl/cert.pem` |
    | [Docker](docker.md), on any system | `/etc/ssl/certs/ca-certificates.crt` |
    | A server whose certificate comes from your own authority | The path of that authority's certificate |
    | A server on the same machine | Neither setting is needed |

    `sslrootcert=system` fails here: the driver the extra installs brings its own OpenSSL, which does not read the system's list. More in [SSL support](https://www.postgresql.org/docs/current/libpq-ssl.html#LIBPQ-SSL-PROTECTION).

!!! warning "No pooler in transaction mode"
    Connect to the server itself, or to a pooler in session mode. The reposter holds a session lock so that two runs cannot use one schema. A pooler in transaction mode, such as PgBouncer's `pool_mode = transaction`, [does not keep](https://www.pgbouncer.org/features.html) that lock, so both could start.

`check` does not read `postgres`. `run` and `explain` do, and stop with one line if it is no connection string.

## What it keeps

Two tables, in a schema named after `session`:

| Table | One row per | Columns |
| --- | --- | --- |
| `deliveries` | Message and target, so an album has one row per item | `chat_id`, `message_id`, `target_id`, and `status`: `sending`, `sent`, `failed` or `skipped`, as [Explain a post](explain.md) describes them |
| `cursors` | Chat and target | `chat_id`, `target_id`, and `message_id`: the newest post read in that chat for that target |

## Who owns the schema

It creates the schema at the first start. The server user needs the right to do that, unless the schema already exists and the user owns it:

```sql
GRANT CREATE ON DATABASE reposter TO reposter;
```

A schema of that name made by another user, or a table in it another user owns, stops it with one line. So it never reads a history it did not write.

??? example "Hand a schema over to another user"
    1. Stop every `run` on that schema, so none is left holding a post it can no longer record.
    2. Run these as a superuser, such as `postgres`. The tables keep their owner when the schema changes hands, and a plain owner may give an object only to a role it belongs to:

        ```sql
        ALTER SCHEMA "<session>" OWNER TO reposter;
        ALTER TABLE "<session>".deliveries OWNER TO reposter;
        ALTER TABLE "<session>".cursors OWNER TO reposter;
        ```

??? warning "Who else can change what it sends"
    The start checks only who owns the schema and its tables. A superuser, a member of `reposter`, and any role granted a right on a table can still change what it sends, the last through a trigger too. After a handover, check all three in `psql`:

    - `\dp "<session>".*` shows the rights on the tables. Each line other than `reposter=` names a role with a grant; a line starting with `=` is a grant to every role, `PUBLIC`.
    - This query shows the members of `reposter`, which `\dp` does not show:

        ```sql
        SELECT member::regrole FROM pg_auth_members WHERE roleid = 'reposter'::regrole;
        ```

    - `\d "<session>".*` shows a trigger, under `Triggers:`.

    Then take back what you find, writing `PUBLIC` for the `=` line:

    ```sql
    REVOKE ALL ON ALL TABLES IN SCHEMA "<session>" FROM <role>;
    REVOKE reposter FROM <member>;
    DROP TRIGGER <trigger> ON "<session>".deliveries;
    ```

## One schema per account

Each account on one server needs its own `session` name, of at most 63 bytes: the longest schema name the server keeps by default. A second start on a schema already in use stops with `another telegram-reposter uses the PostgreSQL schema '<session>'`.

??? note "A machine that dropped off the network"
    | Connection | Its schema is free again |
    | --- | --- |
    | Direct, to a server that [supports `tcp_user_timeout`](https://www.postgresql.org/docs/current/runtime-config-connection.html#GUC-TCP-USER-TIMEOUT), such as one on Linux | Within about two minutes |
    | Direct, to a Windows server, lost while a reply is on its way | When the server's system gives up on the connection |
    | Through a pooler | When the pooler's own keepalive says |

## Rename a session

A new `session` name starts an empty schema. To keep what the old one knew:

1. Stop it.
2. Set `session` in the config to the new name.
3. Rename `<session>.session` beside the config to the new name, so it needs no new login.
4. Rename the schema, in double quotes:

    ```sql
    ALTER SCHEMA "old-name" RENAME TO "new-name";
    ```

## Switch between the file and PostgreSQL

Nothing moves over either way, so each chat is read as new at the next start, as [`initial_posts`](configuration.md#how-initial_posts-counts) says, as long as the schema or file it switches to is new.

| Switch | Steps |
| --- | --- |
| To PostgreSQL | Add `postgres` to the config. If an earlier switch left the schema, drop it first, or it would send again every post sent since. |
| Back to the file | Stop it, take `postgres` out of the config, and delete `<session>.deliveries.sqlite` with its `-wal` and `-shm` files if there are any. The old file still holds how far each chat was read when PostgreSQL took over, so it would send again every post sent since. |

Going back, `initial_posts: 0` leaves out the posts that came while it was stopped. Above `0`, the newest posts are sent again, even those PostgreSQL already sent.

## When it stops

| Case | What happens |
| --- | --- |
| The server cannot be reached, or the connection is lost while it runs | It stops with one line starting with `telegram-reposter: PostgreSQL:`. It does not reconnect; the next start reads again what it had not recorded. |
| A query runs more than a minute, or waits that long on a lock another session holds, such as an `ALTER TABLE` left open in `psql` | The same. |
