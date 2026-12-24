import asyncio
import sqlite3
from collections import Counter
from collections.abc import Generator
from contextlib import closing
from pathlib import Path
from typing import Final
from unittest.mock import MagicMock, call

import pyrogram
import pytest
from inline_snapshot import snapshot
from pyrogram import enums, types
from pyrogram.errors import BadMsgNotification, ChatWriteForbidden
from pyrogram.handlers import MessageHandler
from structlog.testing import capture_logs

from telegram_reposter.config import Mode, Route, Sources
from telegram_reposter.deliveries import Deliveries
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
    mode: Mode = Mode.FORWARD,
) -> ResolvedRoute:
    return ResolvedRoute(
        route=Route(
            name=name,
            sources=Sources(chats=chats),
            targets=targets,
            mode=mode,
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
    media_group_id: int | None = None,
    service: enums.MessageServiceType | None = None,
    scheduled: bool = False,
) -> types.Message:
    return types.Message(
        id=message_id,
        chat=None
        if chat_id is None
        else types.Chat(
            id=chat_id,
            type=enums.ChatType.CHANNEL,
        ),
        media_group_id=media_group_id,
        service=service,
        scheduled=scheduled,
    )


@pytest.fixture
def client() -> MagicMock:
    double = MagicMock(spec=pyrogram.Client)
    double.sleep_threshold = 60
    return double


@pytest.fixture
def store_file(tmp_path: Path) -> Path:
    return tmp_path / "account.deliveries.sqlite"


@pytest.fixture
def deliveries(store_file: Path) -> Generator[Deliveries]:
    with Deliveries.open(store_file) as store:
        yield store


def _handler(
    client: MagicMock,
    *,
    routes: list[ResolvedRoute],
    deliveries: Deliveries,
) -> MessageHandler:
    add_reposting(
        client,
        routes=routes,
        deliveries=deliveries,
    )

    handler = client.add_handler.call_args.args[0]
    assert isinstance(handler, MessageHandler)
    return handler


async def test_a_new_post_goes_to_every_target_of_every_route_reading_its_chat(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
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

    handler = _handler(
        client,
        routes=[_NEWS, other, both],
        deliveries=deliveries,
    )

    await handler.callback(client, _message(_SOURCE_ID))

    assert client.forward_messages.await_args_list == [
        call(chat_id=-2001, from_chat_id=_SOURCE_ID, message_ids=[7], hide_sender_name=False),
        call(chat_id=-2002, from_chat_id=_SOURCE_ID, message_ids=[7], hide_sender_name=False),
        call(chat_id=-2004, from_chat_id=_SOURCE_ID, message_ids=[7], hide_sender_name=False),
    ]


async def test_a_copy_route_sends_the_post_without_its_author_and_logs_its_mode(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    copy = _route(
        "copy",
        chats=frozenset({_SOURCE_ID}),
        targets=(-2003,),
        mode=Mode.COPY,
    )

    handler = _handler(
        client,
        routes=[_NEWS, copy],
        deliveries=deliveries,
    )

    with capture_logs() as logs:
        await handler.callback(client, _message(_SOURCE_ID))

    assert client.forward_messages.await_args_list == [
        call(chat_id=-2001, from_chat_id=_SOURCE_ID, message_ids=[7], hide_sender_name=False),
        call(chat_id=-2002, from_chat_id=_SOURCE_ID, message_ids=[7], hide_sender_name=False),
        call(chat_id=-2003, from_chat_id=_SOURCE_ID, message_ids=[7], hide_sender_name=True),
    ]

    assert [(log["event"], log["target"], log["mode"]) for log in logs] == [
        ("_repost.send", -2001, "forward"),
        ("_repost.send", -2002, "forward"),
        ("_repost.send", -2003, "copy"),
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
    deliveries: Deliveries,
    *,
    chat_id: int | None,
) -> None:
    handler = _handler(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
    )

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
    deliveries: Deliveries,
    *,
    chat_type: enums.ChatType,
    sent: bool,
) -> None:
    handler = _handler(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
    )

    message = _message(_SOURCE_ID)
    assert message.chat is not None
    message.chat.type = chat_type
    message.automatic_forward = True

    await handler.callback(client, message)

    assert client.forward_messages.await_count == (2 if sent else 0)


def _sent(client: MagicMock) -> dict[ChatIdType, Counter[int]]:
    """How many times each message of each source chat was forwarded."""
    sent: dict[ChatIdType, Counter[int]] = {}
    for sent_call in client.forward_messages.await_args_list:
        sent.setdefault(sent_call.kwargs["from_chat_id"], Counter()).update(sent_call.kwargs["message_ids"])

    return sent


async def test_a_message_handed_over_again_is_sent_once_also_after_a_restart(
    client: MagicMock,
    deliveries: Deliveries,
    store_file: Path,
) -> None:
    other = _route(
        "other",
        chats=frozenset({_OTHER_SOURCE_ID}),
        targets=(-2003,),
    )

    handler = _handler(
        client,
        routes=[_NEWS, other],
        deliveries=deliveries,
    )

    # One id in two chats, and two ids in one chat, are different posts; the burst repeats 7.
    for chat_id, message_id in [(_SOURCE_ID, 7), (_OTHER_SOURCE_ID, 7), (_SOURCE_ID, 8), (_SOURCE_ID, 7)]:
        await handler.callback(client, _message(chat_id, message_id=message_id))

    with Deliveries.open(store_file) as restarted:
        handler = _handler(
            client,
            routes=[_NEWS, other],
            deliveries=restarted,
        )

        await handler.callback(client, _message(_SOURCE_ID, message_id=7))
        await handler.callback(client, _message(_SOURCE_ID, message_id=9))

    assert _sent(client) == {
        _SOURCE_ID: {7: 2, 8: 2, 9: 2},
        _OTHER_SOURCE_ID: {7: 1},
    }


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
    ],
)
async def test_only_published_posts_are_handled(
    client: MagicMock,
    deliveries: Deliveries,
    *,
    message: types.Message,
    handled: bool,
) -> None:
    handler = _handler(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
    )

    assert handler.filters is not None
    assert await handler.filters(client, message) is handled


def _statuses(store_file: Path) -> dict[ChatIdType, dict[int, str]]:
    """The status of each message the store file holds, by target."""
    with closing(sqlite3.connect(store_file)) as connection:
        rows = connection.execute("SELECT message_id, target_id, status FROM deliveries").fetchall()

    statuses: dict[ChatIdType, dict[int, str]] = {}
    for message_id, target, status in rows:
        statuses.setdefault(target, {})[message_id] = status

    return statuses


@pytest.mark.parametrize(
    ("error", "status"),
    [
        pytest.param(ChatWriteForbidden(), "failed", id="refused"),
        # A timeout or a lost connection may come after the post arrived.
        pytest.param(TimeoutError("Request timed out"), "sending", id="timed-out"),
        pytest.param(ConnectionResetError(104, "Connection reset by peer"), "sending", id="connection-lost"),
        # `kurigram` leaves `BadMsgNotification` unannotated.
        pytest.param(BadMsgNotification(48), "failed", id="not-taken"),  # type: ignore[no-untyped-call]
    ],
)
async def test_a_failing_target_is_logged_recorded_and_the_next_one_still_served(
    client: MagicMock,
    deliveries: Deliveries,
    store_file: Path,
    *,
    error: Exception,
    status: str,
) -> None:
    handler = _handler(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
    )

    client.forward_messages.side_effect = [error, None]

    with capture_logs() as logs:
        await handler.callback(client, _message(_SOURCE_ID))

    # Handed over again, the post goes to neither target a second time.
    await handler.callback(client, _message(_SOURCE_ID))

    assert client.forward_messages.await_count == 2
    assert _statuses(store_file) == {-2001: {7: status}, -2002: {7: "sent"}}
    assert logs == snapshot(
        [
            {
                "chat_id": -1001,
                "message_ids": [7],
                "route": "news",
                "target": -2001,
                "mode": Mode.FORWARD,
                "exc_info": True,
                "event": "_repost.error",
                "log_level": "error",
            },
            {
                "chat_id": -1001,
                "message_ids": [7],
                "route": "news",
                "target": -2002,
                "mode": Mode.FORWARD,
                "event": "_repost.send",
                "log_level": "info",
            },
        ]
    )


async def test_an_error_outside_a_request_is_not_swallowed(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    handler = _handler(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
    )

    client.forward_messages.side_effect = [KeyError(-2001), None]

    with pytest.raises(KeyError):
        await handler.callback(client, _message(_SOURCE_ID))

    # The target whose send crashed is not tried again; the one never reached still gets the post.
    await handler.callback(client, _message(_SOURCE_ID))

    assert [sent_call.kwargs["chat_id"] for sent_call in client.forward_messages.await_args_list] == [-2001, -2002]


async def test_a_target_of_two_routes_reading_one_chat_gets_the_post_once_the_first_route_s_way(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    shared = _route(
        "shared",
        chats=frozenset({_SOURCE_ID}),
        targets=(-2002, -2003),
        mode=Mode.COPY,
    )

    handler = _handler(
        client,
        routes=[_NEWS, shared],
        deliveries=deliveries,
    )

    await handler.callback(client, _message(_SOURCE_ID))

    assert client.forward_messages.await_args_list == [
        call(chat_id=-2001, from_chat_id=_SOURCE_ID, message_ids=[7], hide_sender_name=False),
        call(chat_id=-2002, from_chat_id=_SOURCE_ID, message_ids=[7], hide_sender_name=False),
        call(chat_id=-2003, from_chat_id=_SOURCE_ID, message_ids=[7], hide_sender_name=True),
    ]


def _albums(
    client: MagicMock,
    *,
    albums: dict[int, list[int]],
) -> dict[int, types.Message]:
    """The items of each album by id, with `get_media_group` answering for any of them."""
    items: dict[int, types.Message] = {
        message_id: _message(
            _SOURCE_ID,
            message_id=message_id,
            media_group_id=album,
        )
        for album, message_ids in albums.items()
        for message_id in message_ids
    }

    async def get_media_group(
        *,
        chat_id: int,
        message_id: int,
    ) -> list[types.Message]:
        assert chat_id == _SOURCE_ID

        album = items[message_id].media_group_id
        return [item for item in items.values() if item.media_group_id == album]

    client.get_media_group.side_effect = get_media_group
    return items


async def test_an_album_goes_to_every_target_in_one_forward_before_the_next_post(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    handler = _handler(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
    )

    items = _albums(client, albums={1: [7, 8, 9]})

    for message in [items[7], items[8], items[9], _message(_SOURCE_ID, message_id=10)]:
        await handler.callback(client, message)

    assert client.forward_messages.await_args_list == [
        call(chat_id=-2001, from_chat_id=_SOURCE_ID, message_ids=[7, 8, 9], hide_sender_name=False),
        call(chat_id=-2002, from_chat_id=_SOURCE_ID, message_ids=[7, 8, 9], hide_sender_name=False),
        call(chat_id=-2001, from_chat_id=_SOURCE_ID, message_ids=[10], hide_sender_name=False),
        call(chat_id=-2002, from_chat_id=_SOURCE_ID, message_ids=[10], hide_sender_name=False),
    ]

    client.get_media_group.assert_awaited_once_with(
        chat_id=_SOURCE_ID,
        message_id=7,
    )


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ChatWriteForbidden(), id="refused"),
        pytest.param(TimeoutError("Request timed out"), id="timed-out"),
    ],
)
async def test_an_album_whose_send_fails_at_a_target_is_tried_once_there(
    client: MagicMock,
    deliveries: Deliveries,
    error: Exception,
) -> None:
    handler = _handler(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
    )

    items = _albums(client, albums={1: [7, 8, 9]})
    client.forward_messages.side_effect = [error, None]

    for message_id in [7, 8, 9]:
        await handler.callback(client, items[message_id])

    assert [sent.kwargs["chat_id"] for sent in client.forward_messages.await_args_list] == [-2001, -2002]


async def test_two_albums_whose_items_interleave_stay_apart(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    handler = _handler(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
    )

    items = _albums(client, albums={1: [7, 9], 2: [8, 10]})

    for message_id in [7, 8, 9, 10]:
        await handler.callback(client, items[message_id])

    assert [sent.kwargs["message_ids"] for sent in client.forward_messages.await_args_list] == [
        [7, 9],
        [7, 9],
        [8, 10],
        [8, 10],
    ]


async def test_an_album_whose_read_fails_is_read_again_at_its_next_item(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    handler = _handler(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
    )

    items = _albums(client, albums={1: [7, 8, 9]})
    client.get_media_group.side_effect = [TimeoutError("Request timed out"), [items[7], items[8], items[9]]]

    with capture_logs() as logs:
        for message_id in [7, 8, 9]:
            await handler.callback(client, items[message_id])

    assert logs[0] == snapshot(
        {
            "chat_id": -1001,
            "message_ids": [7],
            "exc_info": True,
            "event": "_repost.error",
            "log_level": "error",
        }
    )

    assert _sent(client) == {_SOURCE_ID: {7: 2, 8: 2, 9: 2}}


async def test_an_album_read_that_does_not_return_is_cut_at_the_flood_wait_limit(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    handler = _handler(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
    )

    items = _albums(client, albums={1: [7, 8]})
    client.sleep_threshold = 0.01

    async def never_returns(
        *,
        chat_id: int,
        message_id: int,
    ) -> list[types.Message]:
        assert (chat_id, message_id) == (_SOURCE_ID, 7)

        await asyncio.Event().wait()
        return []

    client.get_media_group.side_effect = never_returns

    with capture_logs() as logs:
        async with asyncio.timeout(1):
            await handler.callback(client, items[7])

    assert [log["event"] for log in logs] == ["_repost.error"]
    client.forward_messages.assert_not_awaited()
