import asyncio
import importlib.util
import logging
import re
import sqlite3
import sys
import time
from collections.abc import AsyncGenerator, Collection, Generator, Mapping
from importlib.metadata import version
from pathlib import Path
from types import MappingProxyType, SimpleNamespace, TracebackType
from typing import TYPE_CHECKING, Final
from unittest.mock import AsyncMock, MagicMock

import pyrogram
import pytest
import structlog
from inline_snapshot import snapshot
from pyrogram.dispatcher import Dispatcher
from pyrogram.errors import (
    ApiIdInvalid,
    AuthKeyDuplicated,
    AuthKeyInvalid,
    AuthKeyUnregistered,
    BadMsgNotification,
    SessionExpired,
    SessionRevoked,
    UserDeactivatedBan,
)
from pyrogram.handlers import MessageHandler
from pyrogram.session import Session
from pyrogram.session.session import AuthKeyNotFound
from structlog.testing import capture_logs

from telegram_reposter import cli, sources
from telegram_reposter.client import TelegramApp

if TYPE_CHECKING:
    from pyrogram.errors.rpc_error import RPCError

_ENVIRONMENT: Final[Mapping[str, str]] = MappingProxyType(
    {
        "TELEGRAM_API_ID": "94575",
        "TELEGRAM_API_HASH": "0123abcd",
    }
)


@pytest.mark.parametrize(
    "environment",
    [
        pytest.param({"TELEGRAM_API_HASH": "0123abcd"}, id="no-api-id"),
        pytest.param({"TELEGRAM_API_ID": "94575"}, id="no-api-hash"),
        pytest.param({"TELEGRAM_API_ID": "", "TELEGRAM_API_HASH": "0123abcd"}, id="empty-api-id"),
        pytest.param({"TELEGRAM_API_ID": "94575", "TELEGRAM_API_HASH": ""}, id="empty-api-hash"),
    ],
)
def test_run_needs_the_app_from_the_environment(
    tmp_path: Path,
    *,
    environment: Mapping[str, str],
) -> None:
    with pytest.raises(
        SystemExit,
        match=r"^telegram-reposter: Set TELEGRAM_API_ID and TELEGRAM_API_HASH to your app's api_id and api_hash, from https://my\.telegram\.org/apps\.$",
    ):
        cli.command(
            ["run", str(tmp_path / "config.yaml")],
            environment=environment,
        )


@pytest.mark.parametrize(
    "api_id",
    [
        pytest.param("your api_id", id="placeholder"),
        # A digit to `str.isdigit`, but not a number to `int`.
        pytest.param("²", id="superscript"),
        # A number to `str.isdecimal` and to `int`, in another script.
        pytest.param("٣", id="arabic-indic-digit"),
        pytest.param("0", id="zero"),
        pytest.param("2147483648", id="past-32-bits"),
    ],
)
def test_run_needs_a_numeric_api_id(
    tmp_path: Path,
    *,
    api_id: str,
) -> None:
    environment = {**_ENVIRONMENT, "TELEGRAM_API_ID": api_id}

    with pytest.raises(SystemExit, match=r"^telegram-reposter: TELEGRAM_API_ID is the number your app has"):
        cli.command(
            ["run", str(tmp_path / "config.yaml")],
            environment=environment,
        )


async def _dialogs(*, from_archive: bool) -> AsyncGenerator[SimpleNamespace]:
    if from_archive:
        return

    for chat in (-1001, -1002, -1003):
        yield SimpleNamespace(
            chat=pyrogram.types.Chat(
                id=chat,
                type=pyrogram.enums.ChatType.CHANNEL,
            )
        )


def _client() -> MagicMock:
    client = MagicMock(spec=pyrogram.Client)
    client.get_dialogs.side_effect = _dialogs

    # `Client` sets its dispatcher in `__init__`, so the spec has none.
    client.dispatcher = MagicMock(spec=Dispatcher)
    client.dispatcher.update_parsers = dict.fromkeys(Dispatcher.NEW_MESSAGE_UPDATES, AsyncMock())
    client.updates_watchdog_task = MagicMock(spec=asyncio.Task)

    # `Client` sets its session once connected, so the spec has none.
    client.session = MagicMock(spec=Session)
    # `Session` sets its reader once started, so the spec has none.
    client.session.recv_task = MagicMock(spec=asyncio.Task)
    return client


def _fail_the_watchdog(
    client: MagicMock,
    *,
    error: Exception,
) -> list[asyncio.Task[None] | None]:
    """Have `client`'s update watchdog end on `error` once started; the list gets its task at the stop."""
    at_the_stop: list[asyncio.Task[None] | None] = []

    async def fail() -> None:
        raise error

    async def start() -> MagicMock:
        client.updates_watchdog_task = asyncio.create_task(fail())
        return client

    async def stop(*_: Exception | None) -> None:
        at_the_stop.append(client.updates_watchdog_task)

    client.__aenter__.side_effect = start
    client.__aexit__.side_effect = stop
    return at_the_stop


def _use_client(
    monkeypatch: pytest.MonkeyPatch,
    *,
    client: MagicMock,
) -> list[tuple[str, TelegramApp, Path]]:
    built: list[tuple[str, TelegramApp, Path]] = []

    def record_build(
        session: str,
        *,
        app: TelegramApp,
        workdir: Path,
    ) -> MagicMock:
        built.append((session, app, workdir))
        return client

    monkeypatch.setattr(cli, "build_client", record_build)
    return built


def _write_config(tmp_path: Path) -> Path:
    config: Path = tmp_path / "config.yaml"
    config.write_text(
        "session: account\nroutes:\n  - {name: news, sources: {chats: [-1001], folders: [News]}, targets: [-1003]}\n",
        encoding="utf-8",
    )
    return config


async def _two_chats(
    _client: pyrogram.Client,
    *,
    names: Collection[str],
) -> dict[str, frozenset[int]]:
    return dict.fromkeys(names, frozenset({-1001, -1002}))


def test_run_forwards_the_routes_with_the_session_beside_the_config(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    config = _write_config(tmp_path)
    client = _client()
    built = _use_client(
        monkeypatch,
        client=client,
    )
    monkeypatch.setattr(sources, "read_folder_chats", _two_chats)
    idle = AsyncMock()
    monkeypatch.setattr(pyrogram, "idle", idle)

    with capture_logs() as logs:
        cli.command(
            ["run", str(config)],
            environment=_ENVIRONMENT,
        )

    app = TelegramApp(
        api_id=94575,
        api_hash="0123abcd",
    )
    assert built == [("account", app, tmp_path)]

    idle.assert_awaited_once()
    client.__aexit__.assert_awaited_once()

    # The chat named in the route and the second chat of its folder.
    assert logs == snapshot([{"routes": {"news": 2}, "event": "_run.ready", "log_level": "info"}])

    handler = client.add_handler.call_args.args[0]
    assert isinstance(handler, MessageHandler)

    post = pyrogram.types.Message(
        id=7,
        chat=pyrogram.types.Chat(
            id=-1002,
            type=pyrogram.enums.ChatType.CHANNEL,
        ),
    )

    with capture_logs():
        asyncio.run(handler.callback(client, post))

    client.forward_messages.assert_awaited_once_with(
        chat_id=-1003,
        from_chat_id=-1002,
        message_ids=7,
    )


@pytest.mark.parametrize(
    ("error", "message"),
    [
        pytest.param(
            AuthKeyUnregistered(),
            "{session}: Telegram ended this login (AUTH_KEY_UNREGISTERED);"
            " delete this file and run it once in a terminal to log in again",
            id="login-ended",
        ),
        pytest.param(
            AuthKeyDuplicated(),
            "{session}: Telegram ended this login (AUTH_KEY_DUPLICATED);"
            " delete this file and run it once in a terminal to log in again",
            id="login-used-twice",
        ),
        pytest.param(
            UserDeactivatedBan(),
            "Telegram says: [401 USER_DEACTIVATED_BAN] - The current user has been deleted/deactivated"
            " by Telegram's antispam system.",
            id="account-banned",
        ),
    ],
)
def test_a_login_lost_while_running_stops_with_one_line(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    error: RPCError,
    message: str,
) -> None:
    client = _client()
    client.forward_messages.side_effect = error
    _use_client(
        monkeypatch,
        client=client,
    )
    monkeypatch.setattr(sources, "read_folder_chats", _two_chats)

    stopped = asyncio.Event()

    async def idle_until_cancelled() -> None:
        handler = client.add_handler.call_args.args[0]
        post = pyrogram.types.Message(
            id=7,
            chat=pyrogram.types.Chat(
                id=-1001,
                type=pyrogram.enums.ChatType.CHANNEL,
            ),
        )
        await handler.callback(client, post)
        # `pyrogram.idle` returns once cancelled, as the first Ctrl+C does; the timeout fails a run left waiting.
        try:
            async with asyncio.timeout(5):
                await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.set()

    monkeypatch.setattr(pyrogram, "idle", idle_until_cancelled)
    stopped_before_the_client: list[bool] = []
    client.__aexit__.side_effect = lambda *_: stopped_before_the_client.append(stopped.is_set())

    with capture_logs(), pytest.raises(SystemExit) as raised:
        cli.command(
            ["run", str(_write_config(tmp_path))],
            environment=_ENVIRONMENT,
        )

    assert raised.value.code == "telegram-reposter: " + message.format(session=tmp_path / "account.session")
    assert stopped_before_the_client == [True]


@pytest.mark.parametrize(
    ("error", "message"),
    [
        pytest.param(
            AuthKeyUnregistered(),
            "{session}: Telegram ended this login (AUTH_KEY_UNREGISTERED);"
            " delete this file and run it once in a terminal to log in again",
            id="login-ended",
        ),
        pytest.param(
            AuthKeyDuplicated(),
            "{session}: Telegram ended this login (AUTH_KEY_DUPLICATED);"
            " delete this file and run it once in a terminal to log in again",
            id="login-used-twice",
        ),
        pytest.param(
            UserDeactivatedBan(),
            "Telegram says: [401 USER_DEACTIVATED_BAN] - The current user has been deleted/deactivated"
            " by Telegram's antispam system.",
            id="account-banned",
        ),
    ],
)
def test_a_login_the_watchdog_finds_ended_stops_with_one_line(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    error: RPCError,
    message: str,
) -> None:
    client = _client()
    at_the_stop = _fail_the_watchdog(
        client,
        error=error,
    )
    _use_client(
        monkeypatch,
        client=client,
    )
    monkeypatch.setattr(sources, "read_folder_chats", _two_chats)

    # `pyrogram.idle` returns once cancelled; a run left waiting ends on the timeout instead.
    cancelled: list[bool] = []

    async def idle_until_cancelled() -> None:
        try:
            async with asyncio.timeout(5):
                await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)

    monkeypatch.setattr(pyrogram, "idle", idle_until_cancelled)

    with capture_logs(), pytest.raises(SystemExit) as raised:
        cli.command(
            ["run", str(_write_config(tmp_path))],
            environment=_ENVIRONMENT,
        )

    assert raised.value.code == "telegram-reposter: " + message.format(session=tmp_path / "account.session")
    assert cancelled == [True]
    assert at_the_stop == [None]


@pytest.mark.parametrize(
    ("error", "message"),
    [
        pytest.param(
            AuthKeyUnregistered(),
            "{session}: Telegram ended this login (AUTH_KEY_UNREGISTERED);"
            " delete this file and run it once in a terminal to log in again",
            id="login-ended",
        ),
        pytest.param(
            AuthKeyDuplicated(),
            "{session}: Telegram ended this login (AUTH_KEY_DUPLICATED);"
            " delete this file and run it once in a terminal to log in again",
            id="login-used-twice",
        ),
        pytest.param(
            # `kurigram` leaves `BadMsgNotification` unannotated.
            BadMsgNotification(64),  # type: ignore[no-untyped-call]
            "Telegram refused to reconnect ([64] Invalid container.); start it again",
            id="refused",
        ),
    ],
)
def test_a_reconnect_that_fails_for_good_stops_with_one_line(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    error: Exception,
    message: str,
) -> None:
    client = _client()
    client.session.restart.side_effect = error
    _use_client(
        monkeypatch,
        client=client,
    )
    monkeypatch.setattr(sources, "read_folder_chats", _two_chats)

    # The session reconnects in a task nobody awaits, as `kurigram` does, while the run idles; `pyrogram.idle`
    #  returns once cancelled, and a run left waiting ends on the timeout instead.
    reconnects: list[asyncio.Task[None]] = []
    cancelled: list[bool] = []

    async def reconnect_then_idle() -> None:
        reconnects.append(asyncio.create_task(client.session.restart()))

        try:
            async with asyncio.timeout(5):
                await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)

    monkeypatch.setattr(pyrogram, "idle", reconnect_then_idle)

    with capture_logs(), pytest.raises(SystemExit) as raised:
        cli.command(
            ["run", str(_write_config(tmp_path))],
            environment=_ENVIRONMENT,
        )

    assert raised.value.code == "telegram-reposter: " + message.format(session=tmp_path / "account.session")
    assert cancelled == [True]
    # The error went to the run, not to asyncio's "Task exception was never retrieved".
    assert reconnects[0].result() is None


def _read_with(
    client: MagicMock,
    *,
    errors: list[Exception | None],
) -> list[asyncio.Task[None]]:
    """Have `client`'s session start a reader as it starts, as `kurigram` does; the list gets every reader.

    Each reader ends on the next of `errors`, or reads on for `None`.
    """
    readers: list[asyncio.Task[None]] = []

    async def read() -> None:
        if (error := errors.pop(0)) is not None:
            raise error

        await asyncio.Event().wait()

    async def start() -> MagicMock:
        client.session.recv_task = asyncio.create_task(client.session.recv_worker())
        readers.append(client.session.recv_task)
        return client

    client.session.recv_worker = read
    client.__aenter__.side_effect = start
    return readers


def _reconnect(
    client: MagicMock,
    *,
    readers: list[asyncio.Task[None]],
) -> None:
    """Start the reader of a reconnect in a task nobody awaits, as `kurigram` does."""
    readers.append(asyncio.create_task(client.session.recv_worker()))


@pytest.mark.parametrize(
    "errors",
    [
        pytest.param([AuthKeyNotFound(), None], id="reader-of-the-start"),
        pytest.param([None, AuthKeyNotFound()], id="reader-of-a-reconnect"),
    ],
)
def test_a_key_telegram_no_longer_knows_stops_with_the_session_file_line(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    *,
    errors: list[Exception | None],
) -> None:
    client = _client()
    readers = _read_with(
        client,
        errors=errors,
    )
    _use_client(
        monkeypatch,
        client=client,
    )
    monkeypatch.setattr(sources, "read_folder_chats", _two_chats)

    # `pyrogram.idle` returns once cancelled, and a run left waiting ends on the timeout instead.
    cancelled: list[bool] = []

    async def reconnect_then_idle() -> None:
        _reconnect(
            client,
            readers=readers,
        )

        try:
            async with asyncio.timeout(5):
                await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)

    monkeypatch.setattr(pyrogram, "idle", reconnect_then_idle)

    with capture_logs(), pytest.raises(SystemExit) as raised:
        cli.command(
            ["run", str(_write_config(tmp_path))],
            environment=_ENVIRONMENT,
        )

    assert raised.value.code == (
        f"telegram-reposter: {tmp_path / 'account.session'}: Telegram no longer knows this login"
        " (transport error -404); delete this file and run it once in a terminal to log in again"
    )
    assert cancelled == [True]
    # A reader still running is cancelled as the loop closes, and its callback must not fail then.
    assert [record.getMessage() for record in caplog.records if record.name == "asyncio"] == []


def test_a_reader_that_ends_on_another_error_is_left_to_kurigram(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    client = _client()
    readers = _read_with(
        client,
        errors=[RuntimeError(), RuntimeError()],
    )
    _use_client(
        monkeypatch,
        client=client,
    )
    monkeypatch.setattr(sources, "read_folder_chats", _two_chats)

    async def idle_until_the_readers_end() -> None:
        _reconnect(
            client,
            readers=readers,
        )
        await asyncio.wait(readers)
        # A task's done callbacks run on the next turn of the loop.
        await asyncio.sleep(0)

    monkeypatch.setattr(pyrogram, "idle", idle_until_the_readers_end)

    with capture_logs():
        cli.command(
            ["run", str(_write_config(tmp_path))],
            environment=_ENVIRONMENT,
        )

    assert [type(reader.exception()) for reader in readers] == [RuntimeError, RuntimeError]


def test_a_reconnect_that_fails_for_good_before_the_run_is_ready_stops_with_its_own_line(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    client = _client()
    client.session.restart.side_effect = AuthKeyUnregistered()
    _use_client(
        monkeypatch,
        client=client,
    )
    reconnects: list[asyncio.Task[None]] = []

    # The reconnect fails while the folders are read, and the next request, waiting for a session that never starts
    #  again, times out, as `kurigram` makes it.
    async def reconnect_then_time_out(
        _client: pyrogram.Client,
        *,
        names: Collection[str],
    ) -> dict[str, frozenset[int]]:
        reconnects.append(asyncio.create_task(client.session.restart()))
        await asyncio.wait({reconnects[0]})
        raise TimeoutError(names)

    monkeypatch.setattr(sources, "read_folder_chats", reconnect_then_time_out)

    with capture_logs(), pytest.raises(SystemExit) as raised:
        cli.command(
            ["run", str(_write_config(tmp_path))],
            environment=_ENVIRONMENT,
        )

    assert raised.value.code == (
        f"telegram-reposter: {tmp_path / 'account.session'}: Telegram ended this login (AUTH_KEY_UNREGISTERED);"
        " delete this file and run it once in a terminal to log in again"
    )
    assert reconnects[0].result() is None


def test_a_failed_watchdog_is_logged_and_the_stop_goes_on(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    client = _client()
    error = TimeoutError()

    at_the_stop = _fail_the_watchdog(
        client,
        error=error,
    )
    _use_client(
        monkeypatch,
        client=client,
    )
    monkeypatch.setattr(sources, "read_folder_chats", _two_chats)

    async def idle_until_the_watchdog_ends() -> None:
        await asyncio.wait({client.updates_watchdog_task})
        # The task's done callbacks run on the next turn of the loop.
        await asyncio.sleep(0)

    monkeypatch.setattr(pyrogram, "idle", idle_until_the_watchdog_ends)

    with capture_logs() as logs:
        cli.command(
            ["run", str(_write_config(tmp_path))],
            environment=_ENVIRONMENT,
        )

    assert logs[1:] == [{"error": error, "event": "_watchdog_ended.error", "log_level": "error"}]
    assert at_the_stop == [None]


def test_a_watchdog_cancelled_at_the_stop_logs_nothing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = _client()

    async def start() -> MagicMock:
        client.updates_watchdog_task = asyncio.create_task(asyncio.Event().wait())
        return client

    # As `kurigram`'s own stop does: cancel the watchdog and wait for it.
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/methods/auth/terminate.py#L66-L74
    async def stop(*_: Exception | None) -> None:
        client.updates_watchdog_task.cancel()
        await asyncio.wait({client.updates_watchdog_task})

    client.__aenter__.side_effect = start
    client.__aexit__.side_effect = stop

    _use_client(
        monkeypatch,
        client=client,
    )
    monkeypatch.setattr(sources, "read_folder_chats", _two_chats)
    monkeypatch.setattr(pyrogram, "idle", AsyncMock())

    with capture_logs() as logs:
        cli.command(
            ["run", str(_write_config(tmp_path))],
            environment=_ENVIRONMENT,
        )

    assert ([log["event"] for log in logs], caplog.records) == (["_run.ready"], [])


def test_a_stopped_while_stopping_stops_with_one_line(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    client = _client()
    client.forward_messages.side_effect = AuthKeyUnregistered()
    _use_client(
        monkeypatch,
        client=client,
    )
    monkeypatch.setattr(sources, "read_folder_chats", _two_chats)

    # Ctrl+C ends `idle`, then the stopping client still hands over a post it had received.
    async def send_a_received_post(
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _traceback: TracebackType | None,
        /,
    ) -> None:
        handler = client.add_handler.call_args.args[0]
        post = pyrogram.types.Message(
            id=7,
            chat=pyrogram.types.Chat(
                id=-1001,
                type=pyrogram.enums.ChatType.CHANNEL,
            ),
        )
        await handler.callback(client, post)

    client.__aexit__.side_effect = send_a_received_post
    monkeypatch.setattr(pyrogram, "idle", AsyncMock())

    with capture_logs(), pytest.raises(SystemExit) as raised:
        cli.command(
            ["run", str(_write_config(tmp_path))],
            environment=_ENVIRONMENT,
        )

    assert raised.value.code == (
        f"telegram-reposter: {tmp_path}/account.session: Telegram ended this login (AUTH_KEY_UNREGISTERED);"
        " delete this file and run it once in a terminal to log in again"
    )


@pytest.fixture
def _structlog_set_back() -> Generator[None]:
    """`structlog` set back to its defaults after `cli.main` sets it up."""
    yield

    structlog.reset_defaults()


@pytest.fixture
def _eastern_european_time(monkeypatch: pytest.MonkeyPatch) -> Generator[None]:
    """Local time two hours ahead of UTC, so a log line in UTC shows on a UTC machine too, such as CI's."""
    with monkeypatch.context() as patch:
        patch.setenv("TZ", "EET-2")
        time.tzset()
        yield

    time.tzset()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no `time.tzset`")
@pytest.mark.usefixtures("_eastern_european_time", "_structlog_set_back")
def test_main_reads_the_arguments_and_the_environment(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    config: Path = tmp_path / "missing.yaml"
    monkeypatch.setattr(sys, "argv", ["telegram-reposter", "run", str(config)])
    for name, value in _ENVIRONMENT.items():
        monkeypatch.setenv(name, value)

    # pytest's own handler on the root logger would make `logging.basicConfig` do nothing.
    monkeypatch.setattr(logging.root, "handlers", [])
    monkeypatch.setattr(logging.root, "level", logging.root.level)

    with pytest.raises(SystemExit, match=re.escape(f"telegram-reposter: {config}: No such file or directory")):
        cli.main()

    # Log lines go to stderr with the local time zone, as stdout keeps the login prompts.
    structlog.get_logger().info("test.send")

    assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d EET \[info\s*\] test.send\s*\n", capsys.readouterr().err)

    # `kurigram`'s own lines, a reconnect at INFO among them, carry the time and zone too.
    logging.getLogger("pyrogram.session.session").info("Restarting session due to - %s", "OSError")

    assert re.fullmatch(
        r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d EET \[INFO\] pyrogram\.session\.session:"
        r" Restarting session due to - OSError\n",
        capsys.readouterr().err,
    )


@pytest.mark.parametrize(
    ("colour_variables", "terminal", "platform", "coloured"),
    [
        pytest.param({}, True, "linux", True, id="terminal"),
        pytest.param({}, False, "linux", False, id="no-terminal"),
        pytest.param({"NO_COLOR": "1"}, True, "linux", False, id="no-color"),
        pytest.param({"FORCE_COLOR": "1"}, False, "linux", True, id="force-color"),
        pytest.param({"FORCE_COLOR": "1"}, True, "win32", False, id="windows-without-colorama"),
    ],
)
@pytest.mark.usefixtures("_structlog_set_back")
def test_log_lines_are_coloured_by_stderr_and_the_colour_variables(
    monkeypatch: pytest.MonkeyPatch,
    *,
    colour_variables: dict[str, str],
    terminal: bool,
    platform: str,
    coloured: bool,
) -> None:
    monkeypatch.setattr(sys, "argv", ["telegram-reposter", "--version"])
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    for name, value in {**_ENVIRONMENT, **colour_variables}.items():
        monkeypatch.setenv(name, value)

    # stdout, captured, is never a terminal.
    monkeypatch.setattr(sys.stderr, "isatty", lambda: terminal)
    monkeypatch.setattr(sys, "platform", platform)
    # `pytest` brings `colorama` on Windows, so it is hidden here, as on a Windows install without it.
    find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, package=None: None if name == "colorama" else find_spec(name, package),
    )

    with pytest.raises(SystemExit):
        cli.main()

    renderers = [
        (processor.colors, processor.force_colors)
        for processor in structlog.get_config()["processors"]
        if isinstance(processor, structlog.dev.ConsoleRenderer)
    ]
    assert renderers == [(coloured, "FORCE_COLOR" in colour_variables)]


def _sqlite_error(
    error: sqlite3.Error,
    *,
    code: int,
) -> sqlite3.Error:
    """`error` with the SQLite result code `sqlite3` sets on a real failure."""
    error.sqlite_errorcode = code
    return error


@pytest.mark.parametrize(
    ("error", "message"),
    [
        pytest.param(
            _sqlite_error(sqlite3.OperationalError("database is locked"), code=sqlite3.SQLITE_BUSY),
            "telegram-reposter: {tmp_path}/account.session: database is locked",
            id="session-locked",
        ),
        pytest.param(
            _sqlite_error(sqlite3.OperationalError("database table is locked"), code=sqlite3.SQLITE_LOCKED),
            "telegram-reposter: {tmp_path}/account.session: database table is locked",
            id="session-table-locked",
        ),
        pytest.param(
            _sqlite_error(
                sqlite3.OperationalError("attempt to write a readonly database"),
                code=sqlite3.SQLITE_READONLY_DIRECTORY,
            ),
            "telegram-reposter: {tmp_path}/account.session: attempt to write a readonly database;"
            " the file and its folder must be writable",
            id="session-read-only",
        ),
        pytest.param(
            _sqlite_error(sqlite3.OperationalError("unable to open database file"), code=sqlite3.SQLITE_CANTOPEN),
            "telegram-reposter: {tmp_path}/account.session: unable to open database file;"
            " the file and its folder must be writable",
            id="session-cannot-open",
        ),
        *(
            pytest.param(
                error(),
                f"telegram-reposter: {{tmp_path}}/account.session: Telegram ended this login ({error.ID});"
                " delete this file and run it once in a terminal to log in again",
                id=f"login-ended-{error.ID}",
            )
            for error in (AuthKeyDuplicated, AuthKeyInvalid, AuthKeyUnregistered, SessionExpired, SessionRevoked)
        ),
        pytest.param(
            _sqlite_error(sqlite3.OperationalError("no such table: version"), code=sqlite3.SQLITE_ERROR),
            "telegram-reposter: {tmp_path}/account.session: no such table: version;"
            " delete this file and run it once in a terminal to log in again",
            id="session-empty",
        ),
        pytest.param(
            _sqlite_error(sqlite3.DatabaseError("file is not a database"), code=sqlite3.SQLITE_NOTADB),
            "telegram-reposter: {tmp_path}/account.session: file is not a database;"
            " delete this file and run it once in a terminal to log in again",
            id="session-broken",
        ),
        pytest.param(
            _sqlite_error(sqlite3.DatabaseError("database disk image is malformed"), code=sqlite3.SQLITE_CORRUPT),
            "telegram-reposter: {tmp_path}/account.session: database disk image is malformed;"
            " delete this file and run it once in a terminal to log in again",
            id="session-corrupt",
        ),
        pytest.param(
            sqlite3.ProgrammingError("Cannot operate on a closed database."),
            "telegram-reposter: {tmp_path}/account.session: Cannot operate on a closed database.",
            id="session-error-with-no-code",
        ),
        pytest.param(
            ConnectionError(),
            "telegram-reposter: could not reach Telegram (ConnectionError)",
            id="no-network-no-text",
        ),
        pytest.param(
            ApiIdInvalid(),
            "telegram-reposter: Telegram says: [400 API_ID_INVALID] - The api_id/api_hash combination is invalid.",
            id="refused",
        ),
        pytest.param(
            TimeoutError('Waited 15s to invoke "updates.GetState"'),
            'telegram-reposter: Waited 15s to invoke "updates.GetState"',
            id="no-network",
        ),
        pytest.param(
            # `kurigram` leaves `BadMsgNotification` unannotated.
            BadMsgNotification(20),  # type: ignore[no-untyped-call]
            "telegram-reposter: [20] The message is too old, it cannot be verified by the server.",
            id="not-taken",
        ),
        pytest.param(
            EOFError(),
            "\ntelegram-reposter: the first start logs in, so run it once in a terminal",
            id="no-terminal",
        ),
    ],
)
def test_a_failed_start_is_one_line(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    error: Exception,
    message: str,
) -> None:
    client = _client()
    client.__aenter__.side_effect = error
    _use_client(
        monkeypatch,
        client=client,
    )

    with pytest.raises(SystemExit) as raised:
        cli.command(
            ["run", str(_write_config(tmp_path))],
            environment=_ENVIRONMENT,
        )

    assert raised.value.code == message.replace("{tmp_path}", str(tmp_path))


def test_a_second_ctrl_c_exits_as_interrupted(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    client = _client()
    client.__aexit__.side_effect = KeyboardInterrupt
    _use_client(
        monkeypatch,
        client=client,
    )

    monkeypatch.setattr(sources, "read_folder_chats", _two_chats)
    monkeypatch.setattr(pyrogram, "idle", AsyncMock())

    with capture_logs(), pytest.raises(SystemExit) as raised:
        cli.command(
            ["run", str(_write_config(tmp_path))],
            environment=_ENVIRONMENT,
        )

    assert raised.value.code == 130


def test_a_command_is_required() -> None:
    with pytest.raises(SystemExit) as raised:
        cli.command(
            [],
            environment=_ENVIRONMENT,
        )

    assert raised.value.code == 2


def test_version_is_the_package_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit, match="0"):
        cli.command(
            ["--version"],
            environment={},
        )

    assert capsys.readouterr().out == f"{version('telegram-reposter')}\n"


def test_help_says_what_the_command_does(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # `argparse` wraps help at the terminal's width, and colours it on Python 3.14 when the terminal can.
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("PYTHON_COLORS", "0")

    with pytest.raises(SystemExit):
        cli.command(
            ["--help"],
            environment={},
        )

    assert capsys.readouterr().out == snapshot("""\
usage: telegram-reposter [-h] [--version] COMMAND ...

Forward new Telegram posts into other chats from your own account.

positional arguments:
  COMMAND
    run       forward each new post of the config's routes until stopped

options:
  -h, --help  show this help message and exit
  --version   show program's version number and exit

Set TELEGRAM_API_ID and TELEGRAM_API_HASH to your app's api_id and api_hash,
from https://my.telegram.org/apps.
""")


def test_run_help_names_the_environment(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("PYTHON_COLORS", "0")

    with pytest.raises(SystemExit):
        cli.command(
            ["run", "--help"],
            environment={},
        )

    assert capsys.readouterr().out == snapshot("""\
usage: telegram-reposter run [-h] config

positional arguments:
  config      the YAML config; the account's session file is kept beside it

options:
  -h, --help  show this help message and exit

Set TELEGRAM_API_ID and TELEGRAM_API_HASH to your app's api_id and api_hash,
from https://my.telegram.org/apps.
""")


def test_a_config_error_is_one_line_per_problem(tmp_path: Path) -> None:
    config: Path = tmp_path / "config.yaml"
    config.write_text(
        "session: main\nroutes:\n  - {name: '', sources: {chats: [-1001]}, targets: [0]}\n",
        encoding="utf-8",
    )

    with pytest.raises(SystemExit) as raised:
        cli.command(
            ["run", str(config)],
            environment=_ENVIRONMENT,
        )

    assert raised.value.code == (
        f"telegram-reposter: {config}: route 1: name: String should have at least 1 character\n"
        f"telegram-reposter: {config}: route 1: targets.1: 0 is not a chat id"
    )
