"""The `telegram-reposter` command."""

import argparse
import asyncio
import logging
import os
import random
import sqlite3
import sys
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pyrogram
import structlog
from pyrogram.errors import Unauthorized

from telegram_reposter.client import TelegramApp, build_client
from telegram_reposter.config import ConfigError, load_config
from telegram_reposter.deliveries import Deliveries, SqliteDeliveries, StoreError
from telegram_reposter.explaining import explain
from telegram_reposter.following import add_folder_watch
from telegram_reposter.reposting import add_reposting
from telegram_reposter.sending import REQUEST_ERRORS, Sender, read_limits
from telegram_reposter.sources import resolve_routes

if TYPE_CHECKING:
    from collections.abc import Awaitable, Generator, Mapping, Sequence

    from telegram_reposter.config import Config
    from telegram_reposter.following import FolderWatch
    from telegram_reposter.reposting import Reposting
    from telegram_reposter.sources import ResolvedRoute

__all__ = [
    "command",
    "main",
]

_logger = structlog.stdlib.get_logger(__name__)

_API_ID_VARIABLE: Final[str] = "TELEGRAM_API_ID"
_API_HASH_VARIABLE: Final[str] = "TELEGRAM_API_HASH"

# The exit status of a process stopped by `SIGINT`, 128 + 2.
_INTERRUPTED: Final[int] = 130

_ENVIRONMENT_HELP: Final[str] = (
    f"Set {_API_ID_VARIABLE} and {_API_HASH_VARIABLE} to your app's api_id and api_hash, from https://my.telegram.org/apps."
)


def main() -> None:
    """The entry point of the `telegram-reposter` script."""
    # `kurigram` logs a reconnect at INFO, which `logging` drops with no setup.
    #  https://docs.python.org/3/library/logging.html#logging.lastResort
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/session/session.py#L414
    logging.basicConfig(
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        level=logging.INFO,
    )

    # The one read of the environment; everything below takes it as an argument.
    command(
        sys.argv[1:],
        environment=os.environ,  # noqa: TID251
    )


def command(
    arguments: Sequence[str],
    *,
    environment: Mapping[str, str],
) -> None:
    """Parse `arguments` and run the command they name."""
    parser = argparse.ArgumentParser(
        prog="telegram-reposter",
        description="Forward new Telegram posts into other chats from your own account.",
        epilog=_ENVIRONMENT_HELP,
    )
    parser.add_argument(
        "--version",
        action="version",
        version=version("telegram-reposter"),
    )

    commands = parser.add_subparsers(
        dest="command",
        metavar="COMMAND",
        required=True,
    )

    run_parser = commands.add_parser(
        "run",
        help="send each new post of the config's routes until stopped",
        epilog=_ENVIRONMENT_HELP,
    )
    run_parser.add_argument(
        "config",
        type=Path,
        help="the YAML config; the account's session file is kept beside it",
    )

    check_parser = commands.add_parser(
        "check",
        help="check a config without logging in, and count its routes",
    )

    check_parser.add_argument(
        "config",
        type=Path,
        help="the YAML config",
    )

    explain_parser = commands.add_parser(
        "explain",
        help="say what run does with one post, and send nothing",
        epilog=_ENVIRONMENT_HELP,
    )

    explain_parser.add_argument(
        "config",
        type=Path,
        help="the YAML config; the account's session file is kept beside it",
    )

    explain_parser.add_argument(
        "link",
        help="the post's link, such as https://t.me/channel/123",
    )

    parsed = parser.parse_args(arguments)

    if parsed.command == "check":
        _check(parsed.config)
        return

    if not environment.get(_API_ID_VARIABLE) or not environment.get(_API_HASH_VARIABLE):
        sys.exit(f"telegram-reposter: {_ENVIRONMENT_HELP}")

    try:
        api_id = int(environment[_API_ID_VARIABLE])
    except ValueError:
        sys.exit(
            f"telegram-reposter: {_API_ID_VARIABLE} is {environment[_API_ID_VARIABLE]!r}, not a number:"
            " copy the api_id of your app from https://my.telegram.org/apps"
        )

    app = TelegramApp(
        api_id=api_id,
        api_hash=environment[_API_HASH_VARIABLE],
    )

    try:
        asyncio.run(
            _run(
                parsed.config,
                app=app,
                link=parsed.link if parsed.command == "explain" else None,
            )
        )
    except (ConfigError, StoreError) as er:
        sys.exit(_error_lines(er))
    # Only the start lets a refusal or a lost connection out: once running, each forward catches its own.
    except REQUEST_ERRORS as er:
        # `kurigram` raises a bare `ConnectionError()` once it gives up connecting.
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/connection/connection.py#L123
        sys.exit(f"telegram-reposter: {str(er) or f'could not reach Telegram ({type(er).__name__})'}")
    # `kurigram` keeps the session file locked while it runs, and another program can lock the deliveries file.
    except sqlite3.OperationalError as er:
        if er.sqlite_errorcode != sqlite3.SQLITE_BUSY:
            raise

        sys.exit(
            f"telegram-reposter: the session or deliveries file of {parsed.config} is locked by another"
            " telegram-reposter or another program; stop it first"
        )
    # The first start asks for the phone number and login code on the terminal; the prompt has no line end.
    except EOFError:
        sys.exit("\ntelegram-reposter: the first start logs in, so run it once in a terminal")
    # Ctrl+C before `pyrogram.idle` takes over the signal: at a login prompt, or while the chats are read.
    except KeyboardInterrupt:
        sys.exit(_INTERRUPTED)


def _check(config_path: Path) -> None:
    try:
        config = load_config(config_path)
    except ConfigError as er:
        sys.exit(_error_lines(er))

    count = len(config.routes)
    sys.stdout.write(f"{config_path}: no problems, {count} {'route' if count == 1 else 'routes'}\n")


def _error_lines(error: ConfigError | StoreError) -> str:
    return "\n".join(f"telegram-reposter: {line}" for line in str(error).splitlines())


async def _run(
    config_path: Path,
    *,
    app: TelegramApp,
    link: str | None,
) -> None:
    """Send the routes' posts until stopped, or with `link` only say what that would do with the post there."""
    config = load_config(config_path)
    client = build_client(
        config.session,
        app=app,
        workdir=config_path.parent,
    )
    session_file: Path = config_path.parent / f"{config.session}.session"

    try:
        with _open_deliveries(config, folder=config_path.parent) as deliveries:
            async with client:
                routes = await resolve_routes(client, routes=config.routes)

                work = (
                    _serve(
                        client,
                        routes=routes,
                        deliveries=deliveries,
                    )
                    if link is None
                    else _explain(
                        client,
                        link=link,
                        routes=routes,
                        deliveries=deliveries,
                    )
                )

                await _unwrap_store_error(work)

    # Logged out from another device, expired, or the account was banned.
    except Unauthorized as er:
        msg = f"{session_file}: Telegram ended this login ({er.ID}); delete it to log in again"
        raise ConfigError(msg) from er


async def _unwrap_store_error(work: Awaitable[None]) -> None:
    # A lost store server ends a worker's task group, so it comes as a group.
    try:
        await work
    except* StoreError as er:
        error: BaseException = er
        while isinstance(error, BaseExceptionGroup):
            error = error.exceptions[0]

        raise error from None


@contextmanager
def _open_deliveries(
    config: Config,
    *,
    folder: Path,
) -> Generator[Deliveries]:
    if config.postgres is None:
        with SqliteDeliveries.open(folder / f"{config.session}.deliveries.sqlite") as deliveries:
            yield deliveries

        return

    # `psycopg` comes with the `postgres` extra, which a SQLite user does not install.
    try:
        from telegram_reposter.postgres import PostgresDeliveries  # noqa: PLC0415
    except ModuleNotFoundError as er:
        msg: str = (
            "the postgres key needs the PostgreSQL driver: uv tool install --python 3.14 --exclude-newer '7 days'"
            " 'telegram-reposter[postgres] @ git+https://github.com/Danipulok/telegram-reposter'"
        )

        raise StoreError(msg) from er

    with PostgresDeliveries.open(
        config.postgres,
        schema=config.session,
    ) as deliveries:
        yield deliveries


async def _explain(
    client: pyrogram.Client,
    *,
    link: str,
    routes: Sequence[ResolvedRoute],
    deliveries: Deliveries,
) -> None:
    try:
        text = await explain(
            client,
            link=link,
            routes=routes,
            deliveries=deliveries,
            chance=random.Random(),
        )
    # `kurigram` refuses a link it cannot read with a bare `ValueError`.
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/methods/messages/get_messages.py#L219
    except ValueError:
        sys.exit(f"telegram-reposter: {link} is not a link to a post, such as https://t.me/channel/123")

    # A redirected stdout on Windows takes the locale code page, which has no emoji: `UnicodeEncodeError`.
    #  https://docs.python.org/3.14/library/sys.html#sys.stdout
    sys.stdout.buffer.write(f"{text}\n".encode())


async def _serve(
    client: pyrogram.Client,
    *,
    routes: Sequence[ResolvedRoute],
    deliveries: Deliveries,
) -> None:
    limits = await read_limits(client)
    async with Sender.open(
        client,
        deliveries=deliveries,
        limits=limits,
    ) as sender:
        reposting = add_reposting(
            client,
            routes=routes,
            sender=sender,
            deliveries=deliveries,
            chance=random.Random(),
        )

        watch = add_folder_watch(
            client,
            routes=[resolved.route for resolved in routes],
            reposting=reposting,
        )

        _logger.info(
            "_serve.ready",
            routes={resolved.route.name: len(resolved.chats) for resolved in routes},
        )
        # Only `idle` turns Ctrl+C and `SIGTERM` into a clean stop, so the catch-up runs beside it.
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/methods/utilities/idle.py#L83
        async with asyncio.TaskGroup() as tasks:
            catching_up = tasks.create_task(
                _keep_up(
                    reposting,
                    watch=watch,
                )
            )

            # `kurigram` leaves `idle` unannotated.
            await pyrogram.idle()  # type: ignore[no-untyped-call]

            # What it did not queue yet has no row and moved no cursor, so the next start reads it, unless its chat
            #  was new at this start.
            catching_up.cancel()

        # The posts `kurigram` received but did not hand over yet are queued before the queues close;
        #  leaving `async with client` would hand them over only after.
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/dispatcher.py#L415-L439
        await client.dispatcher.stop(clear_handlers=False)


async def _keep_up(
    reposting: Reposting,
    *,
    watch: FolderWatch,
) -> None:
    await reposting.catch_up()
    await watch.run()
