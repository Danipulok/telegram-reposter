import asyncio
from collections import Counter
from typing import Final
from unittest.mock import AsyncMock, MagicMock, call

import pyrogram
import pytest
from inline_snapshot import snapshot
from pyrogram import enums, types
from pyrogram.errors import BadMsgNotification, ChatWriteForbidden, SlowmodeWait
from pyrogram.handlers import MessageHandler
from structlog.testing import capture_logs

from telegram_reposter.config import Route, Sources
from telegram_reposter.reposting import add_reposting
from telegram_reposter.sources import ResolvedRoute
from telegram_reposter.types import ChatIdType

_SOURCE_ID: Final[int] = -1001
_OTHER_SOURCE_ID: Final[int] = -1002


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
    return MagicMock(spec=pyrogram.Client)


def _handler(
    client: MagicMock,
    *,
    routes: list[ResolvedRoute],
) -> MessageHandler:
    add_reposting(client, routes=routes)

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


@pytest.mark.parametrize(
    "chat_id",
    [
        pytest.param(-1009, id="unread-chat"),
        pytest.param(None, id="no-chat"),
    ],
)
async def test_a_message_outside_every_route_is_not_sent(
    client: MagicMock,
    *,
    chat_id: int | None,
) -> None:
    handler = _handler(client, routes=[_NEWS])

    await handler.callback(client, _message(chat_id))

    client.forward_messages.assert_not_awaited()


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

    # Messages of a chat no route reads leave the remembered ones in place.
    for message_id in range(1000):
        await handler.callback(client, _message(-1009, message_id=message_id))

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

    await handler.callback(client, _message(_SOURCE_ID))

    sleep.assert_awaited_once_with(60)
    assert client.forward_messages.await_args_list == [
        call(chat_id=-2001, from_chat_id=_SOURCE_ID, message_ids=7),
        call(chat_id=-2001, from_chat_id=_SOURCE_ID, message_ids=7),
        call(chat_id=-2002, from_chat_id=_SOURCE_ID, message_ids=7),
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
        pytest.param([SlowmodeWait(value="60"), ChatWriteForbidden()], id="refused-after-slow-mode"),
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
