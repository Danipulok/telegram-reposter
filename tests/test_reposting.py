import asyncio
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Final
from unittest.mock import MagicMock, _Call, call

import pytest
from inline_snapshot import snapshot
from pyrogram import enums, raw, types
from pyrogram.errors import ChatWriteForbidden
from pyrogram.handlers import MessageHandler
from structlog.testing import capture_logs

from telegram_reposter.config import Mode, Route, Sources
from telegram_reposter.deliveries import Deliveries
from telegram_reposter.reposting import add_reposting
from telegram_reposter.sending import Sender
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


def _handler(
    client: MagicMock,
    *,
    routes: list[ResolvedRoute],
    sender: Sender,
) -> MessageHandler:
    add_reposting(
        client,
        routes=routes,
        sender=sender,
    )

    handler = client.add_handler.call_args.args[0]
    assert isinstance(handler, MessageHandler)
    return handler


async def _hand_over(
    client: MagicMock,
    *,
    routes: list[ResolvedRoute],
    deliveries: Deliveries,
    messages: Sequence[types.Message],
) -> None:
    """Hand `messages` to the handler one by one, then stop, which sends what they queued."""
    async with Sender.open(client, deliveries=deliveries) as sender:
        handler = _handler(
            client,
            routes=routes,
            sender=sender,
        )

        for message in messages:
            await handler.callback(client, message)


def _chat_id(peer: raw.base.InputPeer) -> ChatIdType:
    assert isinstance(peer, raw.types.InputPeerChannel)
    return peer.channel_id


def _queries(client: MagicMock) -> list[raw.functions.messages.ForwardMessages]:
    """Each forward the client sent, in order."""
    queries: list[raw.functions.messages.ForwardMessages] = []
    for sent_call in client.invoke.await_args_list:
        query = sent_call.args[0]
        assert isinstance(query, raw.functions.messages.ForwardMessages)

        queries.append(query)

    return queries


def _forwards(client: MagicMock) -> list[_Call]:
    """Each forward the client sent, in the shape of a `forward_messages` call."""
    return [
        call(
            chat_id=_chat_id(query.to_peer),
            from_chat_id=_chat_id(query.from_peer),
            message_ids=query.id,
            hide_sender_name=query.drop_author,
        )
        for query in _queries(client)
    ]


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

    await _hand_over(
        client,
        routes=[_NEWS, other, both],
        deliveries=deliveries,
        messages=[_message(_SOURCE_ID)],
    )

    assert _forwards(client) == [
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

    with capture_logs() as logs:
        await _hand_over(
            client,
            routes=[_NEWS, copy],
            deliveries=deliveries,
            messages=[_message(_SOURCE_ID)],
        )

    assert _forwards(client) == [
        call(chat_id=-2001, from_chat_id=_SOURCE_ID, message_ids=[7], hide_sender_name=False),
        call(chat_id=-2002, from_chat_id=_SOURCE_ID, message_ids=[7], hide_sender_name=False),
        call(chat_id=-2003, from_chat_id=_SOURCE_ID, message_ids=[7], hide_sender_name=True),
    ]

    assert [(log["event"], log["target"], log["mode"]) for log in logs] == [
        ("Sender._attempt.send", -2001, "forward"),
        ("Sender._attempt.send", -2002, "forward"),
        ("Sender._attempt.send", -2003, "copy"),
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
    await _hand_over(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
        messages=[_message(chat_id)],
    )

    client.invoke.assert_not_awaited()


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
    message = _message(_SOURCE_ID)
    assert message.chat is not None
    message.chat.type = chat_type
    message.automatic_forward = True

    await _hand_over(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
        messages=[message],
    )

    assert len(_forwards(client)) == (2 if sent else 0)


def _by_target(client: MagicMock) -> dict[ChatIdType, list[list[int]]]:
    """The message ids of each forward, by target in the order sent there; targets take turns as they come."""
    by_target: dict[ChatIdType, list[list[int]]] = {}
    for query in _queries(client):
        by_target.setdefault(_chat_id(query.to_peer), []).append(query.id)

    return by_target


def _sent(client: MagicMock) -> dict[ChatIdType, Counter[int]]:
    """How many times each message of each source chat was forwarded."""
    sent: dict[ChatIdType, Counter[int]] = {}
    for query in _queries(client):
        sent.setdefault(_chat_id(query.from_peer), Counter()).update(query.id)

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

    # One id in two chats, and two ids in one chat, are different posts; the burst repeats 7.
    await _hand_over(
        client,
        routes=[_NEWS, other],
        deliveries=deliveries,
        messages=[
            _message(_SOURCE_ID, message_id=7),
            _message(_OTHER_SOURCE_ID, message_id=7),
            _message(_SOURCE_ID, message_id=8),
            _message(_SOURCE_ID, message_id=7),
        ],
    )

    with Deliveries.open(store_file) as restarted:
        await _hand_over(
            client,
            routes=[_NEWS, other],
            deliveries=restarted,
            messages=[
                _message(_SOURCE_ID, message_id=7),
                _message(_SOURCE_ID, message_id=9),
            ],
        )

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
    async with Sender.open(client, deliveries=deliveries) as sender:
        handler = _handler(
            client,
            routes=[_NEWS],
            sender=sender,
        )

        assert handler.filters is not None
        assert await handler.filters(client, message) is handled


async def test_an_error_outside_a_request_stops_the_tool(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    client.invoke.side_effect = [KeyError(-2001), None]

    with pytest.RaisesGroup(KeyError):
        await _hand_over(
            client,
            routes=[_NEWS],
            deliveries=deliveries,
            messages=[_message(_SOURCE_ID)],
        )

    # The target whose send crashed is not tried again; the one never reached still gets the post.
    await _hand_over(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
        messages=[_message(_SOURCE_ID)],
    )

    assert _by_target(client) == {-2001: [[7]], -2002: [[7]]}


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

    await _hand_over(
        client,
        routes=[_NEWS, shared],
        deliveries=deliveries,
        messages=[_message(_SOURCE_ID)],
    )

    assert _forwards(client) == [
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
    items = _albums(client, albums={1: [7, 8, 9]})

    await _hand_over(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
        messages=[items[7], items[8], items[9], _message(_SOURCE_ID, message_id=10)],
    )

    assert _by_target(client) == {
        -2001: [[7, 8, 9], [10]],
        -2002: [[7, 8, 9], [10]],
    }

    # Telegram reads a repeated `random_id` as a resend: https://core.telegram.org/method/messages.forwardMessages
    random_ids = [random_id for query in _queries(client) for random_id in query.random_id]
    assert len(set(random_ids)) == len(random_ids) == 8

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
    items = _albums(client, albums={1: [7, 8, 9]})
    client.invoke.side_effect = [error, None]

    await _hand_over(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
        messages=[items[7], items[8], items[9]],
    )

    assert _by_target(client) == {-2001: [[7, 8, 9]], -2002: [[7, 8, 9]]}


async def test_two_albums_whose_items_interleave_stay_apart(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    items = _albums(client, albums={1: [7, 9], 2: [8, 10]})

    await _hand_over(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
        messages=[items[7], items[8], items[9], items[10]],
    )

    assert _by_target(client) == {
        -2001: [[7, 9], [8, 10]],
        -2002: [[7, 9], [8, 10]],
    }


async def test_an_album_whose_read_fails_is_read_again_at_its_next_item(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    items = _albums(client, albums={1: [7, 8, 9]})
    client.get_media_group.side_effect = [TimeoutError("Request timed out"), [items[7], items[8], items[9]]]

    with capture_logs() as logs:
        await _hand_over(
            client,
            routes=[_NEWS],
            deliveries=deliveries,
            messages=[items[7], items[8], items[9]],
        )

    assert logs[0] == snapshot(
        {
            "chat_id": -1001,
            "message_ids": [7],
            "exc_info": True,
            "event": "on_message.error",
            "log_level": "error",
        }
    )

    assert _sent(client) == {_SOURCE_ID: {7: 2, 8: 2, 9: 2}}


async def test_an_album_read_that_does_not_return_is_cut_at_the_flood_wait_limit(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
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
            await _hand_over(
                client,
                routes=[_NEWS],
                deliveries=deliveries,
                messages=[items[7]],
            )

    assert [log["event"] for log in logs] == ["on_message.error"]
    client.invoke.assert_not_awaited()
