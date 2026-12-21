"""The `telegram-reposter` command."""

import argparse
import asyncio
import importlib.util
import logging
import os
import sqlite3
import sys
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pyrogram
import structlog
from pyrogram import raw
from pyrogram.errors import (
    AuthKeyDuplicated,
    AuthKeyInvalid,
    AuthKeyUnregistered,
    SessionExpired,
    SessionRevoked,
)

from telegram_reposter.client import TelegramApp, build_client
from telegram_reposter.config import ConfigError, load_config
from telegram_reposter.reposting import LOGIN_ERRORS, REQUEST_ERRORS, add_reposting, end_run
from telegram_reposter.sources import resolve_routes

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from pyrogram.errors.rpc_error import RPCError

    from telegram_reposter.config import Route

__all__ = [
    "command",
    "main",
]

_logger = structlog.stdlib.get_logger(__name__)

_API_ID_VARIABLE: Final[str] = "TELEGRAM_API_ID"
_API_HASH_VARIABLE: Final[str] = "TELEGRAM_API_HASH"

# Telegram sends an app's `api_id` as a signed 32-bit `int`, and `kurigram` takes `0` for no app.
#  https://core.telegram.org/method/initConnection
#  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/client.py#L1056-L1060
_API_IDS: Final[range] = range(1, 2**31)

# Telegram ended the login: logged out from another device, expired, or used by two connections at once. A new
#  login fixes it, while a banned or deleted account, also `Unauthorized`, gets Telegram's own text.
#  https://core.telegram.org/api/errors#401-unauthorized
#  https://core.telegram.org/api/errors#406-not-acceptable
_LOGIN_ENDED: Final[tuple[type[RPCError], ...]] = (
    AuthKeyDuplicated,
    AuthKeyInvalid,
    AuthKeyUnregistered,
    SessionExpired,
    SessionRevoked,
)

_TIME_FORMAT: Final[str] = "%Y-%m-%d %H:%M:%S %Z"

# The exit status of a process stopped by `SIGINT`, 128 + 2.
_INTERRUPTED: Final[int] = 130

_LOG_IN_AGAIN: Final[str] = "delete this file and run it once in a terminal to log in again"

_CHECK_EVERY: Final[float] = 300
_FAILED_CHECKS: Final[int] = 3
_NOT_ANSWERING: Final[str] = f"Telegram did not answer {_FAILED_CHECKS} checks in a row; start it again"

_ENVIRONMENT_HELP: Final[str] = (
    f"Set {_API_ID_VARIABLE} and {_API_HASH_VARIABLE} to your app's api_id and api_hash, from https://my.telegram.org/apps."
)


def main() -> None:
    """The entry point of the `telegram-reposter` script."""
    # The one read of the environment; everything below takes it as an argument.
    environment: Mapping[str, str] = os.environ  # noqa: TID251

    # `structlog`'s own colour rule, read off stderr: none with `NO_COLOR`, nor on Windows without `colorama`,
    #  where `structlog` raises; else colour with `FORCE_COLOR` or on a terminal.
    #  https://no-color.org
    #  https://github.com/hynek/structlog/blob/8174a86a2f14b5bd295eded733ff5fffc12aa173/src/structlog/_config.py#L34-L55
    #  https://github.com/hynek/structlog/blob/8174a86a2f14b5bd295eded733ff5fffc12aa173/src/structlog/dev.py#L86-L95
    force_colors: bool = bool(environment.get("FORCE_COLOR"))
    colors: bool = (
        not environment.get("NO_COLOR")
        and (sys.platform != "win32" or importlib.util.find_spec("colorama") is not None)
        and (force_colors or sys.stderr.isatty())
    )
    structlog.configure(
        # Logs go to stderr, as `kurigram`'s do; stdout keeps the login prompts.
        logger_factory=structlog.PrintLoggerFactory(sys.stderr),
        processors=[
            _for_stderr(
                processor,
                colors=colors,
                force_colors=force_colors,
            )
            for processor in structlog.get_config()["processors"]
        ],
    )
    # `kurigram` logs through `logging`, which with no setup prints a warning with no time and drops a reconnect,
    #  logged at INFO.
    #  https://docs.python.org/3/library/logging.html#logging.lastResort
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/session/session.py#L414
    logging.basicConfig(
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt=_TIME_FORMAT,
        level=logging.INFO,
    )

    command(
        sys.argv[1:],
        environment=environment,
    )


def _for_stderr(
    processor: structlog.typing.Processor,
    *,
    colors: bool,
    force_colors: bool,
) -> structlog.typing.Processor:
    """`processor`, one of `structlog`'s defaults, set for log lines on stderr that name their time zone."""
    # `structlog` stamps local time with no zone, so a log line cannot be placed in time on its own, and colours a
    #  line by whether stdout is a terminal, whatever stderr is.
    #  https://github.com/hynek/structlog/blob/8174a86a2f14b5bd295eded733ff5fffc12aa173/src/structlog/_config.py#L42-L55
    if isinstance(processor, structlog.processors.TimeStamper):
        return structlog.processors.TimeStamper(
            fmt=_TIME_FORMAT,
            utc=False,
        )

    if isinstance(processor, structlog.dev.ConsoleRenderer):
        return structlog.dev.ConsoleRenderer(
            colors=colors,
            force_colors=force_colors,
        )

    return processor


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
        help="forward each new post of the config's routes until stopped",
        epilog=_ENVIRONMENT_HELP,
    )
    run_parser.add_argument(
        "config",
        type=Path,
        help="the YAML config; the account's session file is kept beside it",
    )

    parsed = parser.parse_args(arguments)

    if not environment.get(_API_ID_VARIABLE) or not environment.get(_API_HASH_VARIABLE):
        sys.exit(f"telegram-reposter: {_ENVIRONMENT_HELP}")

    api_id: str = environment[_API_ID_VARIABLE]
    # `isdecimal` also takes digits of other scripts, such as `٣`, which `int` reads.
    if not (api_id.isascii() and api_id.isdecimal()) or int(api_id) not in _API_IDS:
        sys.exit(f"telegram-reposter: {_API_ID_VARIABLE} is the number your app has at https://my.telegram.org/apps")

    app = TelegramApp(
        api_id=int(api_id),
        api_hash=environment[_API_HASH_VARIABLE],
    )

    try:
        asyncio.run(
            _start(
                parsed.config,
                app=app,
            )
        )
    except ConfigError as er:
        sys.exit("\n".join(f"telegram-reposter: {line}" for line in str(er).splitlines()))
    # A refusal or a lost connection at start, Telegram not answering the run's checks, or a `LOGIN_ERRORS` error while
    #  running; each forward catches the rest.
    except REQUEST_ERRORS as er:
        # `kurigram` raises a bare `ConnectionError()` once it gives up connecting.
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/connection/connection.py#L123
        sys.exit(f"telegram-reposter: {str(er) or f'could not reach Telegram ({type(er).__name__})'}")
    # The first start asks for the phone number and login code on the terminal, and the prompt has no line end.
    except EOFError:
        sys.exit("\ntelegram-reposter: the first start logs in, so run it once in a terminal")
    # A second Ctrl+C, while the first one is still stopping the client.
    except KeyboardInterrupt:
        sys.exit(_INTERRUPTED)


async def _start(
    config_path: Path,
    *,
    app: TelegramApp,
) -> None:
    config = load_config(config_path)
    client = build_client(
        config.session,
        app=app,
        workdir=config_path.parent,
    )
    session_file: Path = config_path.parent / f"{config.session}.session"

    try:
        await _run(
            client,
            routes=config.routes,
        )
    except _LOGIN_ENDED as er:
        msg = f"{session_file}: Telegram ended this login ({er.ID}); {_LOG_IN_AGAIN}"
        raise ConfigError(msg) from er
    except sqlite3.Error as er:
        msg = f"{session_file}: {er}{_session_hint(er)}"
        raise ConfigError(msg) from er


async def _run(
    client: pyrogram.Client,
    *,
    routes: Sequence[Route],
) -> None:
    """Forward the posts `routes` read until Ctrl+C, an ended login, or Telegram no longer answering."""
    stopped: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    try:
        async with client:
            # `kurigram`'s own check after a quiet spell ends on its first failed request, and its stop raises that
            #  error again; `_check_telegram` asks the same and stops the run instead.
            #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/client.py#L533-L549
            #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/methods/auth/terminate.py#L66-L74
            client.updates_watchdog_task.cancel()

            resolved_routes = await resolve_routes(client, routes=routes)
            add_reposting(
                client,
                routes=resolved_routes,
                stopped=stopped,
            )

            _logger.info(
                "_run.ready",
                routes={resolved.route.name: len(resolved.chats) for resolved in resolved_routes},
            )
            # `kurigram` leaves `idle` unannotated.
            idle = asyncio.ensure_future(pyrogram.idle())  # type: ignore[no-untyped-call]
            check = asyncio.create_task(
                _check_telegram(
                    client,
                    stopped=stopped,
                )
            )

            await asyncio.wait({idle, stopped}, return_when=asyncio.FIRST_COMPLETED)

            check.cancel()
            await asyncio.wait({check})
            if not check.cancelled():
                check.result()

            if not idle.done():
                idle.cancel()
                await idle
    # The error the run stopped on is the cause, while a request that fails after it, such as one waiting for a
    #  session that never starts again, says only that it timed out. Also set by a post the stop still sends,
    #  after Ctrl+C.
    finally:
        if stopped.done():
            stopped.result()


async def _check_telegram(
    client: pyrogram.Client,
    *,
    stopped: asyncio.Future[None],
) -> None:
    """Ask Telegram for the update state every `_CHECK_EVERY` seconds, and stop the run once it stops answering."""
    failed: int = 0
    while True:
        await asyncio.sleep(_CHECK_EVERY)

        try:
            await client.invoke(raw.functions.updates.GetState())
        except LOGIN_ERRORS as er:
            end_run(stopped, error=er)
            return
        except REQUEST_ERRORS as er:
            failed += 1
            _logger.warning(
                "_check_telegram.error",
                failed=failed,
                error=er,
            )

            if failed == _FAILED_CHECKS:
                end_run(stopped, error=ConnectionError(_NOT_ANSWERING))
                return
        else:
            failed = 0


def _session_hint(error: sqlite3.Error) -> str:
    """What to do about `error` on the session file, appended to its line."""
    # The low 8 bits of an extended code, such as `SQLITE_READONLY_DIRECTORY`, are its primary code; an error
    #  the `sqlite3` module raises itself, such as on a closed connection, has no code.
    #  https://www.sqlite.org/rescode.html#primary_result_codes_versus_extended_result_codes
    code: int = getattr(error, "sqlite_errorcode", 0) & 0xFF
    # Not a session file, or an empty one with no tables.
    if code in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_ERROR}:
        return f"; {_LOG_IN_AGAIN}"

    if code in {sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN}:
        return "; the file and its folder must be writable"

    # A lock another program holds passes once it lets go.
    return ""
