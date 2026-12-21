import asyncio
from collections import Counter
from typing import TYPE_CHECKING, Final
from unittest.mock import AsyncMock, MagicMock, call

import pyrogram
import pytest
from inline_snapshot import snapshot
from pyrogram import enums, raw, types
from pyrogram.dispatcher import Dispatcher
from pyrogram.errors import (
    AuthKeyDuplicated,
    AuthKeyUnregistered,
    BadMsgNotification,
    ChatWriteForbidden,
    SessionRevoked,
    SlowmodeWait,
    UserDeactivatedBan,
)
from pyrogram.handlers import MessageHandler
from pyrogram.storage import Storage
from structlog.testing import capture_logs

from telegram_reposter.config import Route, Sources
from telegram_reposter.reposting import add_reposting, end_run
from telegram_reposter.sources import ResolvedRoute
from telegram_reposter.types import ChatIdType

if TYPE_CHECKING:
    from pyrogram.errors.rpc_error import RPCError
    from structlog.typing import EventDict

_SOURCE_ID: Final[int] = -1001
_OTHER_SOURCE_ID: Final[int] = -1002
_PARSED: Final[tuple[str, type]] = ("parsed", MessageHandler)


def _route(
    name: str,
    *,
    chats: frozenset[int],
    targets: tuple[int, ...],
) -> ResolvedRoute:
    return ResolvedRoute(
        route=Route(
            name=name,
            sources=Sources(chats=chats),
            targets=targets,
        ),
        chats=chats,
    )


_NEWS: Final[ResolvedRoute] = _route(
    "news",
    chats=frozenset({_SOURCE_ID}),
    targets=(-2001, -2002),
)
# Reads the channel `raw.types.PeerChannel(channel_id=1)` names.
_READ_CHANNEL: Final[ResolvedRoute] = _route(
    "read-channel",
    chats=frozenset({-1000000000001}),
    targets=(-2001,),
)


def _message(
    chat_id: int | None,
    *,
    message_id: int = 7,
    service: enums.MessageServiceType | None = None,
    scheduled: bool = False,
    migrate_to_chat_id: int | None = None,
) -> types.Message:
    return types.Message(
        id=message_id,
        chat=None
        if chat_id is None
        else types.Chat(
            id=chat_id,
            type=enums.ChatType.CHANNEL,
        ),
        service=service,
        scheduled=scheduled,
        migrate_to_chat_id=migrate_to_chat_id,
    )


@pytest.fixture
def client() -> MagicMock:
    client = MagicMock(spec=pyrogram.Client)
    # `Client` sets its dispatcher in `__init__`, so the spec has none.
    client.dispatcher = MagicMock(spec=Dispatcher)
    client.dispatcher.update_parsers = dict.fromkeys(Dispatcher.NEW_MESSAGE_UPDATES, AsyncMock(return_value=_PARSED))
    return client


def _handler(
    client: MagicMock,
    *,
    routes: list[ResolvedRoute],
    stopped: asyncio.Future[None] | None = None,
) -> MessageHandler:
    add_reposting(
        client,
        routes=routes,
        stopped=asyncio.get_running_loop().create_future() if stopped is None else stopped,
    )

    handler = client.add_handler.call_args.args[0]
    assert isinstance(handler, MessageHandler)
    return handler


async def test_a_new_post_goes_to_every_target_of_every_route_reading_its_chat(client: MagicMock) -> None:
    other = _route(
        "other",
        chats=frozenset({_OTHER_SOURCE_ID}),
        targets=(-2003,),
    )
    both = _route(
        "both",
        chats=frozenset({_SOURCE_ID, _OTHER_SOURCE_ID}),
        targets=(-2004,),
    )
    handler = _handler(client, routes=[_NEWS, other, both])

    await handler.callback(client, _message(_SOURCE_ID))

    assert client.forward_messages.await_args_list == [
        call(chat_id=-2001, from_chat_id=_SOURCE_ID, message_ids=7),
        call(chat_id=-2002, from_chat_id=_SOURCE_ID, message_ids=7),
        call(chat_id=-2004, from_chat_id=_SOURCE_ID, message_ids=7),
    ]


async def test_a_message_with_no_chat_is_not_sent(client: MagicMock) -> None:
    handler = _handler(client, routes=[_NEWS])

    await handler.callback(client, _message(None))

    client.forward_messages.assert_not_awaited()


def _new_message(peer: raw.base.Peer | None) -> raw.types.UpdateNewMessage:
    return raw.types.UpdateNewMessage(
        message=raw.types.MessageEmpty(id=7)
        if peer is None
        else raw.types.Message(
            id=7,
            peer_id=peer,
            date=0,
            message="",
        ),
        pts=1,
        pts_count=1,
    )


@pytest.mark.parametrize(
    ("peer", "parsed"),
    [
        pytest.param(raw.types.PeerChannel(channel_id=1), True, id="read-channel"),
        pytest.param(raw.types.PeerChannel(channel_id=9), False, id="unread-channel"),
        pytest.param(raw.types.PeerUser(user_id=1001), False, id="unread-private-chat"),
        pytest.param(None, False, id="empty-message"),
    ],
)
async def test_only_a_message_of_a_read_chat_is_parsed(
    client: MagicMock,
    *,
    peer: raw.base.Peer | None,
    parsed: bool,
) -> None:
    parse_message = client.dispatcher.update_parsers[raw.types.UpdateNewMessage]
    # The read channel is the second route's, so every route's chats are read, not the first one's alone.
    _handler(
        client,
        routes=[_NEWS, _READ_CHANNEL],
    )

    results = [
        await client.dispatcher.update_parsers[update_type](_new_message(peer), {}, {})
        for update_type in Dispatcher.NEW_MESSAGE_UPDATES
    ]

    assert results == [_PARSED if parsed else (None, type(None))] * len(Dispatcher.NEW_MESSAGE_UPDATES)
    assert parse_message.await_count == (len(Dispatcher.NEW_MESSAGE_UPDATES) if parsed else 0)


async def test_an_ephemeral_message_of_a_read_chat_is_not_parsed(client: MagicMock) -> None:
    parse_message = client.dispatcher.update_parsers[raw.types.UpdateNewMessage]
    _handler(client, routes=[_READ_CHANNEL])
    update = raw.types.UpdateNewEphemeralMessage(
        message=raw.types.EphemeralMessage(
            id=31,
            from_id=raw.types.PeerUser(user_id=5),
            receiver_id=1,
            date=0,
            message="",
            peer_id=raw.types.PeerChannel(channel_id=1),
        ),
    )

    result = await client.dispatcher.update_parsers[raw.types.UpdateNewEphemeralMessage](update, {}, {})

    assert result == (None, type(None))
    parse_message.assert_not_awaited()


async def test_the_dispatcher_of_a_real_client_skips_an_unread_chat() -> None:
    # The other tests set the parsers themselves, so a `kurigram` that keys them another way would pass them.
    client = pyrogram.Client(
        "account",
        api_id=1,
        api_hash="0123abcd",
        in_memory=True,
    )
    add_reposting(
        client,
        routes=[_READ_CHANNEL],
        stopped=asyncio.get_running_loop().create_future(),
    )

    results = [
        # `kurigram` types its parsers as keyed by tuples of types, then keys them by each type.
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/dispatcher.py#L384-L386
        await client.dispatcher.update_parsers[update_type](  # type: ignore[index]
            _new_message(raw.types.PeerChannel(channel_id=9)),
            {},
            {},
        )
        for update_type in Dispatcher.NEW_MESSAGE_UPDATES
    ]

    assert results == [(None, type(None))] * len(Dispatcher.NEW_MESSAGE_UPDATES)


async def test_a_read_message_that_fails_to_parse_is_logged(client: MagicMock) -> None:
    client.dispatcher.update_parsers[raw.types.UpdateNewMessage].side_effect = TimeoutError()
    _handler(
        client,
        routes=[_READ_CHANNEL],
    )

    with capture_logs() as logs:
        result = await client.dispatcher.update_parsers[raw.types.UpdateNewMessage](
            _new_message(raw.types.PeerChannel(channel_id=1)),
            {},
            {},
        )

    assert result == (None, type(None))
    assert logs == snapshot(
        [
            {
                "chat_id": -1000000000001,
                "message_id": 7,
                "exc_info": True,
                "event": "parse_read_message.error",
                "log_level": "error",
            }
        ]
    )


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(AuthKeyUnregistered, id="login-ended"),
        pytest.param(AuthKeyDuplicated, id="login-used-twice"),
    ],
)
async def test_an_ended_login_while_parsing_is_handed_over(
    client: MagicMock,
    *,
    error: type[RPCError],
) -> None:
    client.dispatcher.update_parsers[raw.types.UpdateNewMessage].side_effect = error()
    stopped: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    _handler(
        client,
        routes=[_READ_CHANNEL],
        stopped=stopped,
    )

    with capture_logs() as logs:
        result = await client.dispatcher.update_parsers[raw.types.UpdateNewMessage](
            _new_message(raw.types.PeerChannel(channel_id=1)),
            {},
            {},
        )

    assert result == (None, type(None))
    assert logs == []
    with pytest.raises(error):
        stopped.result()


async def _take_a_private_message(
    stopped: asyncio.Future[None],
    *,
    error: Exception,
) -> list[EventDict]:
    """The log lines of a real client taking a private chat's new message, its request failing on `error`."""
    # A real client, as the session calls `handle_updates` through it; `kurigram` asks Telegram for a private
    #  chat's new message before handing it over.
    client = pyrogram.Client(
        "account",
        api_id=1,
        api_hash="0123abcd",
        in_memory=True,
    )

    client.storage = AsyncMock(spec=Storage)
    client.invoke = AsyncMock(side_effect=error)  # type: ignore[method-assign]
    add_reposting(
        client,
        routes=[_READ_CHANNEL],
        stopped=stopped,
    )

    with capture_logs() as logs:
        # `kurigram` leaves `handle_updates` unannotated.
        await client.handle_updates(  # type: ignore[no-untyped-call]
            raw.types.UpdateShortMessage(
                id=10,
                user_id=1001,
                message="hello",
                pts=2,
                pts_count=1,
                date=1,
            )
        )

    return logs


async def test_a_batch_of_updates_that_fails_to_be_taken_is_logged() -> None:
    stopped: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    logs = await _take_a_private_message(
        stopped,
        error=TimeoutError(),
    )

    assert logs == [{"exc_info": True, "event": "handle_updates.error", "log_level": "error"}]
    assert not stopped.done()


async def test_an_error_outside_a_request_while_taking_updates_is_not_swallowed() -> None:
    stopped: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    with pytest.raises(KeyError):
        await _take_a_private_message(
            stopped,
            error=KeyError(1001),
        )


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(AuthKeyUnregistered, id="login-ended"),
        pytest.param(AuthKeyDuplicated, id="login-used-twice"),
    ],
)
async def test_an_ended_login_while_taking_updates_is_handed_over(*, error: type[RPCError]) -> None:
    stopped: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    logs = await _take_a_private_message(
        stopped,
        error=error(),
    )

    assert logs == []
    with pytest.raises(error):
        stopped.result()


async def test_an_error_outside_a_request_while_parsing_is_not_swallowed(client: MagicMock) -> None:
    client.dispatcher.update_parsers[raw.types.UpdateNewMessage].side_effect = KeyError(1)
    _handler(
        client,
        routes=[_READ_CHANNEL],
    )

    with pytest.raises(KeyError):
        await client.dispatcher.update_parsers[raw.types.UpdateNewMessage](
            _new_message(raw.types.PeerChannel(channel_id=1)),
            {},
            {},
        )


@pytest.mark.parametrize(
    ("chat_type", "sent"),
    [
        pytest.param(enums.ChatType.SUPERGROUP, False, id="discussion-group-copy"),
        pytest.param(enums.ChatType.FORUM, False, id="discussion-group-with-topics-copy"),
        pytest.param(enums.ChatType.PRIVATE, True, id="saved-in-saved-messages"),
    ],
)
async def test_a_channel_post_copied_into_its_discussion_group_is_not_sent(
    client: MagicMock,
    *,
    chat_type: enums.ChatType,
    sent: bool,
) -> None:
    handler = _handler(client, routes=[_NEWS])

    message = _message(_SOURCE_ID)
    assert message.chat is not None
    message.chat.type = chat_type
    message.automatic_forward = True

    await handler.callback(client, message)

    assert client.forward_messages.await_count == (2 if sent else 0)


def _sent(client: MagicMock) -> Counter[tuple[ChatIdType, int]]:
    """How many times each `(chat id, message id)` was forwarded."""
    return Counter(
        (sent_call.kwargs["from_chat_id"], sent_call.kwargs["message_ids"])
        for sent_call in client.forward_messages.await_args_list
    )


async def test_a_message_handed_over_again_is_sent_once_while_remembered(client: MagicMock) -> None:
    other = _route(
        "other",
        chats=frozenset({_OTHER_SOURCE_ID}),
        targets=(-2003,),
    )
    handler = _handler(client, routes=[_NEWS, other])

    # One id in two chats, and two ids in one chat, are different posts; the burst repeats 7.
    for chat_id, message_id in [(_SOURCE_ID, 7), (_OTHER_SOURCE_ID, 7), (_SOURCE_ID, 8), (_SOURCE_ID, 7)]:
        await handler.callback(client, _message(chat_id, message_id=message_id))

    await handler.callback(client, _message(_SOURCE_ID, message_id=7))

    assert _sent(client)[_SOURCE_ID, 7] == 2

    # Three posts are remembered; 997 more fill the 1000 places, and 7 is still the oldest of them.
    for message_id in range(100, 1097):
        await handler.callback(client, _message(_OTHER_SOURCE_ID, message_id=message_id))

    await handler.callback(client, _message(_SOURCE_ID, message_id=7))

    assert _sent(client)[_SOURCE_ID, 7] == 2

    # One more post pushes 7 out of memory, so it is sent again.
    await handler.callback(client, _message(_OTHER_SOURCE_ID, message_id=1097))
    await handler.callback(client, _message(_SOURCE_ID, message_id=7))

    sent = _sent(client)

    assert sent[_SOURCE_ID, 7] == 4
    assert sent[_OTHER_SOURCE_ID, 7] == 1
    assert sent[_SOURCE_ID, 8] == 2
    assert sent.total() == 4 + 1 + 2 + 998


async def test_a_target_in_slow_mode_gets_the_post_after_the_wait(
    monkeypatch: pytest.MonkeyPatch,
    client: MagicMock,
) -> None:
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    handler = _handler(client, routes=[_NEWS])
    client.forward_messages.side_effect = [SlowmodeWait(value="60"), None, None]

    with capture_logs() as logs:
        await handler.callback(client, _message(_SOURCE_ID))

    sleep.assert_awaited_once_with(60)
    assert client.forward_messages.await_args_list == [
        call(chat_id=-2001, from_chat_id=_SOURCE_ID, message_ids=7),
        call(chat_id=-2001, from_chat_id=_SOURCE_ID, message_ids=7),
        call(chat_id=-2002, from_chat_id=_SOURCE_ID, message_ids=7),
    ]
    assert logs == [
        {
            "chat_id": _SOURCE_ID,
            "message_id": 7,
            "route": "news",
            "target": -2001,
            "seconds": 60,
            "event": "_forward.wait",
            "log_level": "info",
        },
        {
            "chat_id": _SOURCE_ID,
            "message_id": 7,
            "route": "news",
            "target": -2001,
            "event": "_repost.send",
            "log_level": "info",
        },
        {
            "chat_id": _SOURCE_ID,
            "message_id": 7,
            "route": "news",
            "target": -2002,
            "event": "_repost.send",
            "log_level": "info",
        },
    ]


async def test_a_target_that_refuses_after_its_slow_mode_is_logged(
    monkeypatch: pytest.MonkeyPatch,
    client: MagicMock,
) -> None:
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    handler = _handler(client, routes=[_NEWS])
    client.forward_messages.side_effect = [SlowmodeWait(value="60"), ChatWriteForbidden(), None]

    with capture_logs() as logs:
        await handler.callback(client, _message(_SOURCE_ID))

    assert logs == [
        {
            "chat_id": _SOURCE_ID,
            "message_id": 7,
            "route": "news",
            "target": -2001,
            "seconds": 60,
            "event": "_forward.wait",
            "log_level": "info",
        },
        {
            "chat_id": _SOURCE_ID,
            "message_id": 7,
            "route": "news",
            "target": -2001,
            "exc_info": True,
            "event": "_repost.error",
            "log_level": "error",
        },
        {
            "chat_id": _SOURCE_ID,
            "message_id": 7,
            "route": "news",
            "target": -2002,
            "event": "_repost.send",
            "log_level": "info",
        },
    ]


@pytest.mark.parametrize(
    ("message", "handled"),
    [
        pytest.param(_message(_SOURCE_ID), True, id="post"),
        pytest.param(
            _message(_SOURCE_ID, service=enums.MessageServiceType.PINNED_MESSAGE),
            False,
            id="service-message",
        ),
        pytest.param(_message(_SOURCE_ID, scheduled=True), False, id="scheduled-post"),
        pytest.param(
            _message(
                _SOURCE_ID,
                service=enums.MessageServiceType.MIGRATE_TO_CHAT_ID,
                migrate_to_chat_id=-1005,
            ),
            True,
            id="group-upgraded",
        ),
    ],
)
async def test_only_published_posts_are_handled(
    client: MagicMock,
    *,
    message: types.Message,
    handled: bool,
) -> None:
    handler = _handler(client, routes=[_NEWS])

    assert handler.filters is not None
    assert await handler.filters(client, message) is handled


@pytest.mark.parametrize(
    "errors",
    [
        pytest.param([ChatWriteForbidden()], id="refused"),
        pytest.param([TimeoutError("Request timed out")], id="timed-out"),
        pytest.param([ConnectionResetError(104, "Connection reset by peer")], id="connection-lost"),
        # `kurigram` leaves `BadMsgNotification` unannotated.
        pytest.param([BadMsgNotification(48)], id="not-taken"),  # type: ignore[no-untyped-call]
        pytest.param([SlowmodeWait(value="61")], id="slow-mode-over-a-minute"),
        # `kurigram` leaves the wait out of an error it cannot read one from.
        pytest.param([SlowmodeWait()], id="slow-mode-with-no-wait"),
    ],
)
async def test_a_failing_target_is_logged_and_the_next_one_still_served(
    monkeypatch: pytest.MonkeyPatch,
    client: MagicMock,
    *,
    errors: list[Exception],
) -> None:
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    handler = _handler(client, routes=[_NEWS])
    client.forward_messages.side_effect = [*errors, None]

    with capture_logs() as logs:
        await handler.callback(client, _message(_SOURCE_ID))

    assert client.forward_messages.await_count == len(errors) + 1
    assert logs == snapshot(
        [
            {
                "chat_id": -1001,
                "message_id": 7,
                "route": "news",
                "target": -2001,
                "exc_info": True,
                "event": "_repost.error",
                "log_level": "error",
            },
            {
                "chat_id": -1001,
                "message_id": 7,
                "route": "news",
                "target": -2002,
                "event": "_repost.send",
                "log_level": "info",
            },
        ]
    )


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(AuthKeyUnregistered, id="login-ended"),
        pytest.param(SessionRevoked, id="session-revoked"),
        pytest.param(UserDeactivatedBan, id="account-banned"),
        pytest.param(AuthKeyDuplicated, id="login-used-twice"),
    ],
)
async def test_a_lost_login_stops_the_post_and_the_ones_after_it(
    client: MagicMock,
    *,
    error: type[RPCError],
) -> None:
    stopped: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    handler = _handler(
        client,
        routes=[_NEWS],
        stopped=stopped,
    )
    client.forward_messages.side_effect = error()

    with capture_logs() as logs:
        await handler.callback(client, _message(_SOURCE_ID))
        await handler.callback(client, _message(_SOURCE_ID, message_id=8))

    client.forward_messages.assert_awaited_once()
    assert logs == [
        {
            "event": "_repost.skip",
            "log_level": "warning",
            "chat_id": _SOURCE_ID,
            "message_id": 7,
            "route": "news",
            "target": -2002,
        },
        {
            "event": "_repost.skip",
            "log_level": "warning",
            "chat_id": _SOURCE_ID,
            "message_id": 8,
            "route": "news",
            "target": -2001,
        },
    ]

    with pytest.raises(error):
        stopped.result()


async def test_a_run_stopped_during_a_send_skips_the_targets_after_it(client: MagicMock) -> None:
    stopped: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    handler = _handler(
        client,
        routes=[_NEWS],
        stopped=stopped,
    )

    # The run stops for good while a send waits, and the send then times out.
    async def forward_as_the_run_stops(**_: int) -> None:
        end_run(stopped, error=AuthKeyUnregistered())
        raise TimeoutError

    client.forward_messages.side_effect = forward_as_the_run_stops

    with capture_logs() as logs:
        await handler.callback(client, _message(_SOURCE_ID))

    client.forward_messages.assert_awaited_once()
    assert logs == [
        {
            "chat_id": _SOURCE_ID,
            "message_id": 7,
            "route": "news",
            "target": -2001,
            "exc_info": True,
            "event": "_repost.error",
            "log_level": "error",
        },
        {
            "chat_id": _SOURCE_ID,
            "message_id": 7,
            "route": "news",
            "target": -2002,
            "event": "_repost.skip",
            "log_level": "warning",
        },
    ]

    with pytest.raises(AuthKeyUnregistered):
        stopped.result()


async def test_the_first_error_that_stops_the_run_is_kept() -> None:
    stopped: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    first = AuthKeyUnregistered()

    end_run(stopped, error=first)
    end_run(stopped, error=TimeoutError())

    assert stopped.exception() is first


async def test_an_error_outside_a_request_is_not_swallowed(client: MagicMock) -> None:
    handler = _handler(client, routes=[_NEWS])
    client.forward_messages.side_effect = KeyError(-2001)

    with pytest.raises(KeyError):
        await handler.callback(client, _message(_SOURCE_ID))

    # A post whose handling crashed is not tried again when it is handed over once more.
    await handler.callback(client, _message(_SOURCE_ID))

    client.forward_messages.assert_awaited_once()


async def test_a_read_group_upgraded_to_a_supergroup_is_logged(client: MagicMock) -> None:
    handler = _handler(client, routes=[_NEWS])

    with capture_logs() as logs:
        await handler.callback(
            client,
            _message(
                _SOURCE_ID,
                service=enums.MessageServiceType.MIGRATE_TO_CHAT_ID,
                migrate_to_chat_id=-1005,
            ),
        )

    client.forward_messages.assert_not_awaited()
    assert logs == snapshot(
        [
            {
                "chat_id": -1001,
                "new_chat_id": -1005,
                "event": "on_message.upgrade",
                "log_level": "warning",
            }
        ]
    )


async def test_a_target_named_twice_gets_the_post_once(client: MagicMock) -> None:
    twice = _route(
        "twice",
        chats=frozenset({_SOURCE_ID}),
        targets=(-2002, -2002),
    )
    handler = _handler(client, routes=[twice])

    await handler.callback(client, _message(_SOURCE_ID))

    client.forward_messages.assert_awaited_once_with(
        chat_id=-2002,
        from_chat_id=_SOURCE_ID,
        message_ids=7,
    )


async def test_a_target_of_two_routes_reading_one_chat_gets_the_post_once(client: MagicMock) -> None:
    shared = _route(
        "shared",
        chats=frozenset({_SOURCE_ID}),
        targets=(-2002, -2003),
    )
    handler = _handler(client, routes=[_NEWS, shared])

    await handler.callback(client, _message(_SOURCE_ID))

    assert client.forward_messages.await_args_list == [
        call(chat_id=-2001, from_chat_id=_SOURCE_ID, message_ids=7),
        call(chat_id=-2002, from_chat_id=_SOURCE_ID, message_ids=7),
        call(chat_id=-2003, from_chat_id=_SOURCE_ID, message_ids=7),
    ]
