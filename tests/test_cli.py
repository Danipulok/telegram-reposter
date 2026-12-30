import asyncio
import io
import logging
import re
import sqlite3
import sys
from collections.abc import AsyncGenerator, Collection, Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Final
from unittest.mock import AsyncMock, MagicMock

import psycopg
import pyrogram
import pytest
from inline_snapshot import snapshot
from pyrogram import raw
from pyrogram.dispatcher import Dispatcher
from pyrogram.errors import (
    ApiIdInvalid,
    AuthKeyInvalid,
    AuthKeyUnregistered,
    BadMsgNotification,
    SessionExpired,
    SessionRevoked,
)
from pyrogram.handlers import MessageHandler, RawUpdateHandler
from structlog.testing import capture_logs

from telegram_reposter import cli, following, sources
from telegram_reposter.client import TelegramApp
from telegram_reposter.config import Mode
from telegram_reposter.deliveries import SqliteDeliveries
from telegram_reposter.reposting import Reposting
from telegram_reposter.sources import ResolvedRoute
from telegram_reposter.types import ChatIdType

_ENVIRONMENT: Final[Mapping[str, str]] = MappingProxyType(
    {
        "TELEGRAM_API_ID": "94575",
        "TELEGRAM_API_HASH": "0123abcd",
    }
)

# Far longer than the change takes, so a watch that never reads the folders fails instead of hanging.
_FOLLOW_WAIT: Final[float] = 5.0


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


def test_run_needs_a_numeric_api_id(tmp_path: Path) -> None:
    environment = {**_ENVIRONMENT, "TELEGRAM_API_ID": "your api_id"}

    with pytest.raises(
        SystemExit,
        match=r"^telegram-reposter: TELEGRAM_API_ID is 'your api_id', not a number: copy the api_id of your app",
    ):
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


def _answer[ReturnT](
    query: raw.core.TLObject[ReturnT],
    *,
    sleep_threshold: int | None = None,  # noqa: ARG001
) -> raw.types.help.AppConfig | None:
    """The app config with the limits of an account without Premium, and nothing for any other request."""
    if not isinstance(query, raw.functions.help.GetAppConfig):
        return None

    limits = [
        raw.types.JsonObjectValue(
            key=key,
            value=raw.types.JsonNumber(value=value),
        )
        for key, value in (("caption_length_limit_default", 1024), ("message_length_limit_default", 4096))
    ]

    return raw.types.help.AppConfig(
        hash=1,
        config=raw.types.JsonObject(value=limits),
    )


@pytest.fixture
def client(client: MagicMock) -> MagicMock:
    """The shared client double, with three channels in its dialogs, the app config and a dispatcher to stop."""
    client.get_dialogs.side_effect = _dialogs
    client.invoke.side_effect = _answer
    client.me = None
    client.dispatcher = MagicMock(spec=Dispatcher)

    return client


@dataclass(frozen=True, slots=True)
class _Build:
    """One `build_client` call."""

    session: str
    app: TelegramApp
    workdir: Path


def _use_client(
    monkeypatch: pytest.MonkeyPatch,
    *,
    client: MagicMock,
) -> list[_Build]:
    built: list[_Build] = []

    def record_build(
        session: str,
        *,
        app: TelegramApp,
        workdir: Path,
    ) -> MagicMock:
        build = _Build(
            session=session,
            app=app,
            workdir=workdir,
        )

        built.append(build)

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


def _channel_post(
    chat_id: ChatIdType,
    *,
    message_id: int,
) -> pyrogram.types.Message:
    return pyrogram.types.Message(
        id=message_id,
        chat=pyrogram.types.Chat(
            id=chat_id,
            type=pyrogram.enums.ChatType.CHANNEL,
        ),
    )


def _message_handler(client: MagicMock) -> MessageHandler:
    [handler] = [
        handler_call.args[0]
        for handler_call in client.add_handler.call_args_list
        if isinstance(handler_call.args[0], MessageHandler)
    ]

    return handler


def test_run_reads_the_folders_again_after_the_catch_up_when_one_changes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    client: MagicMock,
) -> None:
    config = _write_config(tmp_path)
    _use_client(
        monkeypatch,
        client=client,
    )

    async def one_chat(
        _client: pyrogram.Client,
        *,
        names: Collection[str],
    ) -> dict[str, frozenset[int]]:
        return dict.fromkeys(names, frozenset({-1001}))

    monkeypatch.setattr(sources, "read_folder_chats", one_chat)
    monkeypatch.setattr(following, "read_folder_chats", _two_chats)

    followed = asyncio.Event()
    follow = Reposting.follow

    async def follow_then_tell(
        reposting: Reposting,
        routes: Sequence[ResolvedRoute],
        /,
    ) -> None:
        await follow(reposting, routes)
        followed.set()

    monkeypatch.setattr(Reposting, "follow", follow_then_tell)

    async def change_a_folder_then_wait() -> None:
        [handler] = [
            handler_call.args[0]
            for handler_call in client.add_handler.call_args_list
            if isinstance(handler_call.args[0], RawUpdateHandler)
        ]

        await handler.callback(client, raw.types.UpdateDialogFilters(), {}, {})

        async with asyncio.timeout(_FOLLOW_WAIT):
            await followed.wait()

    monkeypatch.setattr(pyrogram, "idle", AsyncMock(side_effect=change_a_folder_then_wait))

    with capture_logs() as logs:
        cli.command(
            ["run", str(config)],
            environment=_ENVIRONMENT,
        )

    events = [log["event"] for log in logs]

    assert events.index("Reposting.catch_up.end") < events.index("Reposting.follow.change")
    assert [log for log in logs if log["event"] == "Reposting.follow.change"] == [
        {
            "added": [-1002],
            "removed": [],
            "event": "Reposting.follow.change",
            "log_level": "info",
        },
    ]


def test_run_forwards_the_routes_with_the_session_beside_the_config(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    client: MagicMock,
) -> None:
    config = _write_config(tmp_path)
    built = _use_client(
        monkeypatch,
        client=client,
    )
    monkeypatch.setattr(sources, "read_folder_chats", _two_chats)

    post = _channel_post(-1002, message_id=7)

    async def hand_over_a_post(*, clear_handlers: bool) -> None:
        assert not clear_handlers

        await _message_handler(client).callback(client, post)

    caught_up = asyncio.Event()
    catch_up = Reposting.catch_up

    async def catch_up_then_tell(reposting: Reposting) -> None:
        await catch_up(reposting)
        caught_up.set()

    monkeypatch.setattr(Reposting, "catch_up", catch_up_then_tell)

    # Until the catch-up ends, the handler holds every post.
    idle = AsyncMock(side_effect=caught_up.wait)
    monkeypatch.setattr(pyrogram, "idle", idle)

    # A post `kurigram` received before the stop reaches the handler only once the stop began.
    client.dispatcher.stop.side_effect = hand_over_a_post

    with capture_logs() as logs:
        cli.command(
            ["run", str(config)],
            environment=_ENVIRONMENT,
        )

    app = TelegramApp(
        api_id=94575,
        api_hash="0123abcd",
    )

    assert built == [
        _Build(
            session="account",
            app=app,
            workdir=tmp_path,
        ),
    ]

    idle.assert_awaited_once()
    client.__aexit__.assert_awaited_once()

    # A group gives an update to its first handler that takes it, so the folder handler has a group of its own.
    groups = {
        type(handler_call.args[0]): handler_call.kwargs.get("group", 0)
        for handler_call in client.add_handler.call_args_list
    }

    assert groups[RawUpdateHandler] != groups[MessageHandler]

    # The chat named in the route and the second chat of its folder.
    assert logs == snapshot(
        [
            {"routes": {"news": 2}, "event": "_serve.ready", "log_level": "info"},
            {"behind": [], "event": "Reposting.catch_up.end", "log_level": "info"},
            {
                "chat_id": -1002,
                "message_ids": [7],
                "route": "news",
                "target": -1003,
                "mode": Mode.FORWARD,
                "event": "Sender._attempt.send",
                "log_level": "info",
            },
        ]
    )

    [config_call, sent_call] = client.invoke.await_args_list
    assert isinstance(config_call.args[0], raw.functions.help.GetAppConfig)

    forward = sent_call.args[0]
    assert isinstance(forward, pyrogram.raw.functions.messages.ForwardMessages)
    assert (forward.to_peer, forward.from_peer, forward.id) == (
        raw.types.InputPeerChannel(
            channel_id=-1003,
            access_hash=0,
        ),
        raw.types.InputPeerChannel(
            channel_id=-1002,
            access_hash=0,
        ),
        [7],
    )

    assert (tmp_path / "account.deliveries.sqlite").is_file()


def test_explain_prints_what_run_does_with_the_post_and_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    client: MagicMock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = _write_config(tmp_path)
    _use_client(
        monkeypatch,
        client=client,
    )

    monkeypatch.setattr(sources, "read_folder_chats", _two_chats)

    client.get_messages.return_value = _channel_post(-1002, message_id=7)

    cli.command(
        ["explain", str(config), "https://t.me/c/2/7"],
        environment=_ENVIRONMENT,
    )

    assert capsys.readouterr().out == snapshot("""\
to -1003, route 'news': forwards it
  delivery: not handled yet
""")

    client.get_messages.assert_awaited_once_with(message_ids="https://t.me/c/2/7")
    client.invoke.assert_not_awaited()
    client.add_handler.assert_not_called()


def test_explain_prints_an_emoji_to_a_stdout_in_a_code_page_without_it(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    client: MagicMock,
) -> None:
    config = _write_config(tmp_path)
    written = io.BytesIO()
    stdout = io.TextIOWrapper(
        written,
        encoding="cp1252",
    )

    _use_client(
        monkeypatch,
        client=client,
    )

    monkeypatch.setattr(sources, "read_folder_chats", _two_chats)
    monkeypatch.setattr(cli, "explain", AsyncMock(return_value="Big sale \U0001f525"))
    monkeypatch.setattr(sys, "stdout", stdout)

    cli.command(
        ["explain", str(config), "https://t.me/c/2/7"],
        environment=_ENVIRONMENT,
    )

    assert written.getvalue().decode() == "Big sale \U0001f525\n"


def test_explain_refuses_what_is_no_link_to_a_post(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    client: MagicMock,
) -> None:
    _use_client(
        monkeypatch,
        client=client,
    )

    monkeypatch.setattr(sources, "read_folder_chats", _two_chats)

    client.get_messages.side_effect = ValueError("Invalid message link.")

    with pytest.raises(SystemExit) as raised:
        cli.command(
            ["explain", str(_write_config(tmp_path)), "https://example.com/7"],
            environment=_ENVIRONMENT,
        )

    assert raised.value.code == snapshot(
        "telegram-reposter: https://example.com/7 is not a link to a post, such as https://t.me/channel/123"
    )

    client.__aexit__.assert_awaited_once()


def test_a_stop_during_the_catch_up_sends_what_it_queued_and_leaves_the_rest_for_the_next_start(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    client: MagicMock,
) -> None:
    config = _write_config(tmp_path)
    _use_client(
        monkeypatch,
        client=client,
    )

    monkeypatch.setattr(sources, "read_folder_chats", _two_chats)

    # Both chats were read before, so the catch-up reads only what came after.
    with SqliteDeliveries.open(tmp_path / "account.deliveries.sqlite") as deliveries:
        for chat_id in (-1001, -1002):
            deliveries.move_cursor(
                chat_id=chat_id,
                target=-1003,
                message_id=0,
            )

    reading = asyncio.Event()

    async def read_two_posts_then_hang(
        chat_id: ChatIdType,
        *,
        min_id: int,
        reverse: bool,
    ) -> AsyncGenerator[pyrogram.types.Message]:
        assert (chat_id, min_id, reverse) == (-1002, 1, True)

        for message_id in (3, 4):
            yield _channel_post(-1002, message_id=message_id)

        reading.set()
        await asyncio.Event().wait()

    client.get_chat_history.side_effect = read_two_posts_then_hang

    async def hand_over_a_post(*, clear_handlers: bool) -> None:
        assert not clear_handlers

        await _message_handler(client).callback(client, _channel_post(-1001, message_id=9))

    client.dispatcher.stop.side_effect = hand_over_a_post

    # The stop comes while the catch-up waits for the next page of history.
    monkeypatch.setattr(pyrogram, "idle", AsyncMock(side_effect=reading.wait))

    cli.command(
        ["run", str(config)],
        environment=_ENVIRONMENT,
    )

    # 3 was queued; 4 was read but not yet queued, and 9 waited behind the catch-up.
    [config_call, sent_call] = client.invoke.await_args_list
    assert isinstance(config_call.args[0], raw.functions.help.GetAppConfig)

    forward = sent_call.args[0]
    assert isinstance(forward, pyrogram.raw.functions.messages.ForwardMessages)
    assert (forward.from_peer, forward.id) == (
        raw.types.InputPeerChannel(
            channel_id=-1002,
            access_hash=0,
        ),
        [3],
    )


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

    # `kurigram`'s own lines, a reconnect at INFO among them, carry the time.
    logging.getLogger("pyrogram.session.session").info("Restarting session due to - %s", "OSError")

    assert re.fullmatch(
        r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} \[INFO\] pyrogram\.session\.session:"
        r" Restarting session due to - OSError\n",
        capsys.readouterr().err,
    )


@pytest.mark.parametrize(
    ("error", "message"),
    [
        *(
            pytest.param(
                error(),
                f"telegram-reposter: {{session_file}}: Telegram ended this login ({error.ID});"
                " delete it to log in again",
                id=f"login-ended-{error.ID}",
            )
            for error in (AuthKeyInvalid, AuthKeyUnregistered, SessionExpired, SessionRevoked)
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
def test_a_failed_start_prints_one_message(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    client: MagicMock,
    *,
    error: Exception,
    message: str,
) -> None:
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

    assert raised.value.code == message.replace("{session_file}", str(tmp_path / "account.session"))


@pytest.mark.parametrize(
    ("command", "link"),
    [
        pytest.param("run", [], id="run"),
        pytest.param("explain", ["https://t.me/c/2/7"], id="explain"),
    ],
)
def test_a_session_another_process_holds_stops_the_start_with_one_message(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    client: MagicMock,
    *,
    command: str,
    link: list[str],
) -> None:
    locked = sqlite3.OperationalError("database is locked")
    locked.sqlite_errorcode = sqlite3.SQLITE_BUSY

    client.__aenter__.side_effect = locked
    _use_client(
        monkeypatch,
        client=client,
    )

    config = _write_config(tmp_path)

    with pytest.raises(SystemExit) as raised:
        cli.command(
            [command, str(config), *link],
            environment=_ENVIRONMENT,
        )

    assert raised.value.code == (
        f"telegram-reposter: the session or deliveries file of {config} is locked by another telegram-reposter"
        " or another program; stop it first"
    )


def test_another_database_error_at_start_is_not_taken_for_a_held_session(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    client: MagicMock,
) -> None:
    broken = sqlite3.OperationalError("disk I/O error")
    broken.sqlite_errorcode = sqlite3.SQLITE_IOERR

    client.__aenter__.side_effect = broken
    _use_client(
        monkeypatch,
        client=client,
    )

    with pytest.raises(sqlite3.OperationalError, match=r"^disk I/O error$"):
        cli.command(
            ["run", str(_write_config(tmp_path))],
            environment=_ENVIRONMENT,
        )


def test_a_chat_the_account_has_none_with_stops_the_start_with_one_message(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    client: MagicMock,
) -> None:
    _use_client(
        monkeypatch,
        client=client,
    )

    config: Path = tmp_path / "config.yaml"
    config.write_text(
        "session: account\nroutes:\n  - {name: news, sources: {chats: [-1009]}, targets: [-1003]}\n",
        encoding="utf-8",
    )

    with pytest.raises(SystemExit) as raised:
        cli.command(
            ["run", str(config)],
            environment=_ENVIRONMENT,
        )

    assert raised.value.code == (
        "telegram-reposter: the account has no chat with these ids: -1009; join each group and channel,"
        " and open a chat with each person or bot, first"
    )


def test_ctrl_c_before_the_run_is_ready_exits_as_interrupted(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    client: MagicMock,
) -> None:
    _use_client(
        monkeypatch,
        client=client,
    )

    monkeypatch.setattr(sources, "read_folder_chats", AsyncMock(side_effect=KeyboardInterrupt))

    with pytest.raises(SystemExit) as raised:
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
    run       send each new post of the config's routes until stopped
    check     check a config without logging in, and count its routes
    explain   say what run does with one post, and send nothing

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


def _write_postgres_config(tmp_path: Path) -> Path:
    config: Path = tmp_path / "config.yaml"
    config.write_text(
        "session: account\npostgres: postgresql://127.0.0.1:1/reposter\n"
        "routes:\n  - {name: news, sources: {chats: [-1001]}, targets: [-1003]}\n",
        encoding="utf-8",
    )

    return config


def test_a_postgres_server_out_of_reach_stops_the_start_with_one_line_before_the_login(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    client: MagicMock,
) -> None:
    _use_client(
        monkeypatch,
        client=client,
    )

    with pytest.raises(SystemExit) as raised:
        cli.command(
            ["run", str(_write_postgres_config(tmp_path))],
            environment=_ENVIRONMENT,
        )

    client.__aenter__.assert_not_awaited()
    assert isinstance(raised.value.code, str)
    assert re.fullmatch(r"telegram-reposter: PostgreSQL: connection failed: [^\n]+", raised.value.code)


@dataclass(frozen=True, slots=True)
class _PostgresAccount:
    config: Path
    server: str
    schema: str


@pytest.fixture
def postgres_account(
    tmp_path: Path,
    postgres_server: str,
    postgres_schema: str,
) -> _PostgresAccount:
    config: Path = tmp_path / "config.yaml"
    config.write_text(
        f"session: {postgres_schema}\npostgres: {postgres_server}\n"
        "routes:\n  - {name: news, sources: {chats: [-1001]}, targets: [-1003]}\n",
        encoding="utf-8",
    )

    return _PostgresAccount(
        config=config,
        server=postgres_server,
        schema=postgres_schema,
    )


@pytest.mark.parametrize(
    "lost_at",
    [
        pytest.param(raw.functions.help.GetAppConfig, id="catching-up"),
        pytest.param(raw.functions.messages.ForwardMessages, id="sending"),
    ],
)
def test_a_postgres_server_lost_while_running_stops_the_run_with_one_line(
    monkeypatch: pytest.MonkeyPatch,
    client: MagicMock,
    postgres_account: _PostgresAccount,
    *,
    lost_at: type[raw.functions.help.GetAppConfig | raw.functions.messages.ForwardMessages],
) -> None:

    _use_client(
        monkeypatch,
        client=client,
    )

    def lose_the_server[ReturnT](
        query: raw.core.TLObject[ReturnT],
        *,
        sleep_threshold: int | None = None,
    ) -> raw.types.help.AppConfig | None:
        if isinstance(query, lost_at):
            with psycopg.connect(postgres_account.server, autocommit=True) as admin:
                admin.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = current_database()"
                    " AND pid <> pg_backend_pid() AND backend_type = 'client backend'"
                )

        return _answer(
            query,
            sleep_threshold=sleep_threshold,
        )

    client.invoke.side_effect = lose_the_server

    async def hand_over_a_post_then_wait() -> None:
        handler = _message_handler(client)
        await handler.callback(client, _channel_post(-1001, message_id=7))
        await asyncio.Event().wait()

    monkeypatch.setattr(pyrogram, "idle", hand_over_a_post_then_wait)

    with pytest.raises(SystemExit) as raised:
        cli.command(
            ["run", str(postgres_account.config)],
            environment=_ENVIRONMENT,
        )

    with psycopg.connect(postgres_account.server) as admin:
        schema = admin.execute(
            "SELECT schema_name FROM information_schema.schemata WHERE schema_name = %s",
            (postgres_account.schema,),
        ).fetchone()

    assert isinstance(raised.value.code, str)
    assert re.fullmatch(r"telegram-reposter: PostgreSQL: [^\n]+", raised.value.code)
    assert schema == (postgres_account.schema,)


def test_a_postgres_config_without_the_driver_names_the_install_command(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    client: MagicMock,
) -> None:
    _use_client(
        monkeypatch,
        client=client,
    )

    # As in an install without the `postgres` extra.
    monkeypatch.setitem(sys.modules, "psycopg", None)
    monkeypatch.delitem(sys.modules, "telegram_reposter.postgres")

    with pytest.raises(SystemExit) as raised:
        cli.command(
            ["run", str(_write_postgres_config(tmp_path))],
            environment=_ENVIRONMENT,
        )

    assert raised.value.code == (
        "telegram-reposter: the postgres key needs the PostgreSQL driver: uv tool install --python 3.14"
        " --exclude-newer '7 days' 'telegram-reposter[postgres] @ git+https://github.com/Danipulok/telegram-reposter'"
    )


def test_a_config_error_is_one_line_per_problem(tmp_path: Path) -> None:
    config: Path = tmp_path / "config.yaml"
    config.write_text(
        "session: main\nroutes:\n  - {sources: {chats: [-1001]}, targets: [news]}\n",
        encoding="utf-8",
    )

    with pytest.raises(SystemExit) as raised:
        cli.command(
            ["run", str(config)],
            environment=_ENVIRONMENT,
        )

    assert raised.value.code == (
        f"telegram-reposter: {config}: routes.1.name: Field required\n"
        f"telegram-reposter: {config}: routes.1.targets.1: Input should be a valid integer,"
        " unable to parse string as an integer"
    )


@pytest.mark.parametrize(
    ("routes", "summary"),
    [
        pytest.param(
            "  - {name: news, sources: {chats: [-1001]}, targets: [-1003]}\n",
            "no problems, 1 route",
            id="one-route",
        ),
        pytest.param(
            "  - {name: news, sources: {chats: [-1001]}, targets: [-1003]}\n"
            "  - {name: memes, sources: {folders: [Memes]}, targets: [-1004]}\n",
            "no problems, 2 routes",
            id="two-routes",
        ),
    ],
)
def test_check_counts_the_routes_without_the_app_or_a_login(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    routes: str,
    summary: str,
) -> None:
    config: Path = tmp_path / "config.yaml"
    config.write_text(
        f"session: account\nroutes:\n{routes}",
        encoding="utf-8",
    )

    cli.command(
        ["check", str(config)],
        environment={},
    )

    assert capsys.readouterr().out == f"{config}: {summary}\n"
    assert list(tmp_path.iterdir()) == [config]


def test_check_prints_each_problem_and_fails(tmp_path: Path) -> None:
    config: Path = tmp_path / "config.yaml"
    config.write_text(
        "session: main\nroutes:\n  - {sources: {chats: [-1001]}, targets: [news]}\n",
        encoding="utf-8",
    )

    with pytest.raises(SystemExit) as raised:
        cli.command(
            ["check", str(config)],
            environment={},
        )

    assert raised.value.code == (
        f"telegram-reposter: {config}: routes.1.name: Field required\n"
        f"telegram-reposter: {config}: routes.1.targets.1: Input should be a valid integer,"
        " unable to parse string as an integer"
    )
