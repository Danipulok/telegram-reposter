import asyncio
import random
import re
from collections import Counter
from collections.abc import AsyncGenerator, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Final
from unittest.mock import MagicMock, _Call, call

import pytest
from inline_snapshot import snapshot
from pyrogram import enums, raw, types
from pyrogram.errors import ChatWriteForbidden, FloodWait
from pyrogram.handlers import MessageHandler
from pyrogram.types.messages_and_media.message import Str
from structlog.testing import capture_logs

from telegram_reposter.config import Mode, Route, Sources
from telegram_reposter.deliveries import Deliveries, Status
from telegram_reposter.reposting import add_reposting
from telegram_reposter.sending import Limits, Sender
from telegram_reposter.sources import ResolvedRoute
from telegram_reposter.types import ChatIdType
from tests.builders.rich import build_fetched_rich_message, build_partial_rich_message

if TYPE_CHECKING:
    from tests.conftest import StoreOpener

_SOURCE_ID: Final[int] = -1001
_OTHER_SOURCE_ID: Final[int] = -1002

_LIMITS: Final[Limits] = Limits(
    caption=1024,
    message=4096,
)

_SKIPPING_ADS: Final[ResolvedRoute] = ResolvedRoute(
    route=Route(
        name="news",
        sources=Sources(chats=frozenset({_SOURCE_ID})),
        targets=(-2001, -2002),
        skip_tags=frozenset({"ad"}),
    ),
    chats=frozenset({_SOURCE_ID}),
)


def _route(
    name: str,
    *,
    chats: frozenset[int],
    targets: tuple[int, ...],
    mode: Mode = Mode.FORWARD,
    initial_posts: int = 0,
) -> ResolvedRoute:
    return ResolvedRoute(
        route=Route(
            name=name,
            sources=Sources(chats=chats),
            targets=targets,
            mode=mode,
            initial_posts=initial_posts,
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


async def _hand_over(
    client: MagicMock,
    *,
    routes: list[ResolvedRoute],
    deliveries: Deliveries,
    messages: Sequence[types.Message] = (),
    held: Sequence[types.Message] = (),
) -> None:
    """Hand `held` to the handler, catch up, hand `messages` over one by one, then stop, which sends what is queued."""
    async with Sender.open(
        client,
        deliveries=deliveries,
        limits=_LIMITS,
    ) as sender:
        reposting = add_reposting(
            client,
            routes=routes,
            sender=sender,
            deliveries=deliveries,
            chance=random.Random(0),
        )

        handler = client.add_handler.call_args.args[0]
        assert isinstance(handler, MessageHandler)

        for message in held:
            await handler.callback(client, message)

        await reposting.catch_up()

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

    assert [(log["target"], log["mode"]) for log in logs if log["event"] == "Sender._attempt.send"] == [
        (-2001, "forward"),
        (-2002, "forward"),
        (-2003, "copy"),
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
    open_store: StoreOpener,
) -> None:
    # A real chat id passes 32 bits, so a store column too narrow for it fails here.
    real_chat_id: int = -1001234567890
    other = _route(
        "other",
        chats=frozenset({real_chat_id}),
        targets=(-1009876543210,),
    )

    # One id in two chats, and two ids in one chat, are different posts; the burst repeats 7.
    with open_store() as deliveries:
        await _hand_over(
            client,
            routes=[_NEWS, other],
            deliveries=deliveries,
            messages=[
                _message(_SOURCE_ID, message_id=7),
                _message(real_chat_id, message_id=7),
                _message(_SOURCE_ID, message_id=8),
                _message(_SOURCE_ID, message_id=7),
            ],
        )

    with open_store() as restarted:
        await _hand_over(
            client,
            routes=[_NEWS, other],
            deliveries=restarted,
            messages=[
                _message(_SOURCE_ID, message_id=7),
                _message(real_chat_id, message_id=7),
                _message(_SOURCE_ID, message_id=9),
            ],
        )

    assert _sent(client) == {
        _SOURCE_ID: {7: 2, 8: 2, 9: 2},
        real_chat_id: {7: 1},
    }


@pytest.mark.parametrize(
    ("message", "sent"),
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
async def test_only_published_posts_are_sent(
    client: MagicMock,
    deliveries: Deliveries,
    *,
    message: types.Message,
    sent: bool,
) -> None:
    await _hand_over(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
        messages=[message],
    )

    assert len(_forwards(client)) == (2 if sent else 0)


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


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(TimeoutError("Request timed out"), id="timed-out"),
        pytest.param(ValueError("The message doesn't belong to a media group"), id="deleted"),
    ],
)
async def test_an_album_whose_read_fails_is_read_again_at_its_next_item(
    client: MagicMock,
    deliveries: Deliveries,
    *,
    error: Exception,
) -> None:
    items = _albums(client, albums={1: [7, 8, 9]})
    client.get_media_group.side_effect = [error, [items[7], items[8], items[9]]]

    with capture_logs() as logs:
        await _hand_over(
            client,
            routes=[_NEWS],
            deliveries=deliveries,
            messages=[items[7], items[8], items[9]],
        )

    assert [log for log in logs if log["event"] == "Reposting._take.error"] == snapshot(
        [
            {
                "chat_id": -1001,
                "message_ids": [7],
                "exc_info": True,
                "event": "Reposting._take.error",
                "log_level": "error",
            }
        ]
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

    assert [log["event"] for log in logs] == ["Reposting.catch_up.end", "Reposting._take.error"]
    client.invoke.assert_not_awaited()


_OTHER: Final[ResolvedRoute] = _route(
    "other",
    chats=frozenset({_OTHER_SOURCE_ID}),
    targets=(-2003,),
)


def _posts(
    chat_id: int,
    *,
    message_ids: Sequence[int],
    media_group_id: int | None = None,
) -> list[types.Message]:
    return [
        _message(
            chat_id,
            message_id=message_id,
            media_group_id=media_group_id,
        )
        for message_id in message_ids
    ]


_PINNED: Final[types.Message] = _message(
    _SOURCE_ID,
    message_id=10,
    service=enums.MessageServiceType.PINNED_MESSAGE,
)


async def test_the_posts_made_while_stopped_are_sent_in_order_after_the_last_one_sent(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
) -> None:
    await _hand_over(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
        messages=_posts(_SOURCE_ID, message_ids=[7]),
    )

    history[_SOURCE_ID] = [
        *_posts(_SOURCE_ID, message_ids=[7]),
        *_posts(
            _SOURCE_ID,
            message_ids=[8, 9],
            media_group_id=1,
        ),
        _PINNED,
        *_posts(_SOURCE_ID, message_ids=[11]),
    ]

    await _hand_over(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
    )

    assert _by_target(client) == {
        -2001: [[7], [8, 9], [11]],
        -2002: [[7], [8, 9], [11]],
    }

    # Both targets, new at the first start, share one read for where they start; the second start reads only
    #  what came after the post sent last.
    assert client.get_chat_history.call_args_list == [
        call(_SOURCE_ID),
        call(
            _SOURCE_ID,
            min_id=1,
            reverse=True,
        ),
        call(
            _SOURCE_ID,
            min_id=8,
            reverse=True,
        ),
    ]


@pytest.mark.parametrize(
    ("initial_posts", "sent"),
    [
        pytest.param(0, [], id="none"),
        pytest.param(1, [[11]], id="an-album-just-before"),
        pytest.param(2, [[8, 9], [11]], id="an-album-counts-once"),
        pytest.param(5, [[5], [8, 9], [11]], id="more-than-the-chat-has"),
    ],
)
async def test_a_target_new_to_a_chat_gets_the_newest_initial_posts_of_its_route(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
    *,
    initial_posts: int,
    sent: list[list[int]],
) -> None:
    history[_SOURCE_ID] = [
        *_posts(_SOURCE_ID, message_ids=[5]),
        *_posts(
            _SOURCE_ID,
            message_ids=[8, 9],
            media_group_id=1,
        ),
        _PINNED,
        *_posts(_SOURCE_ID, message_ids=[11]),
    ]

    # A target that read the chat before, up to 4, gets everything after it.
    deliveries.move_cursor(
        chat_id=_SOURCE_ID,
        target=-2003,
        message_id=4,
    )

    await _hand_over(
        client,
        routes=[
            _route(
                "new",
                chats=frozenset({_SOURCE_ID}),
                targets=(-2001,),
                initial_posts=initial_posts,
            ),
            _route(
                "known",
                chats=frozenset({_SOURCE_ID}),
                targets=(-2003,),
            ),
            _route(
                "new-with-none",
                chats=frozenset({_SOURCE_ID}),
                targets=(-2002,),
            ),
        ],
        deliveries=deliveries,
    )

    assert _by_target(client).get(-2001, []) == sent
    assert -2002 not in _by_target(client)
    assert _by_target(client)[-2003] == [[5], [8, 9], [11]]


async def test_a_chat_only_a_route_with_no_targets_reads_keeps_the_others_going(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
) -> None:
    history[_OTHER_SOURCE_ID] = _posts(_OTHER_SOURCE_ID, message_ids=[3])

    await _hand_over(
        client,
        routes=[
            _NEWS,
            _route(
                "paused",
                chats=frozenset({_OTHER_SOURCE_ID}),
                targets=(),
            ),
        ],
        deliveries=deliveries,
        messages=_posts(_SOURCE_ID, message_ids=[5]),
    )

    assert _by_target(client) == {-2001: [[5]], -2002: [[5]]}


async def test_a_chat_with_no_new_post_at_its_first_read_is_not_read_as_new_again(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
) -> None:
    history[_SOURCE_ID] = _posts(
        _SOURCE_ID,
        message_ids=[3, 4],
        media_group_id=1,
    )

    await _hand_over(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
    )

    history[_SOURCE_ID] += _posts(_SOURCE_ID, message_ids=[5])

    await _hand_over(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
    )

    assert _by_target(client) == {-2001: [[5]], -2002: [[5]]}


async def test_a_post_dropped_at_a_stop_is_sent_at_the_next_start(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
) -> None:
    waited: set[ChatIdType] = set()

    async def wait_once_at_the_first_target(
        query: raw.functions.messages.ForwardMessages,
        *,
        sleep_threshold: int,
    ) -> None:
        assert sleep_threshold == 0

        target = _chat_id(query.to_peer)
        if target == -2001 and target not in waited:
            waited.add(target)

            # Ten minutes, so the stop comes first and drops the post.
            raise FloodWait(value=600)

    client.invoke.side_effect = wait_once_at_the_first_target

    await _hand_over(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
        messages=_posts(_SOURCE_ID, message_ids=[7]),
    )

    history[_SOURCE_ID] = _posts(_SOURCE_ID, message_ids=[7])

    await _hand_over(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
    )

    # The first forward to -2001 was the one refused.
    assert _by_target(client) == {-2001: [[7], [7]], -2002: [[7]]}


async def test_a_live_post_waits_behind_the_posts_every_chat_made_while_stopped(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
) -> None:
    both = _route(
        "both",
        chats=frozenset({_SOURCE_ID, _OTHER_SOURCE_ID}),
        targets=(-2003,),
    )

    for chat_id in (_SOURCE_ID, _OTHER_SOURCE_ID):
        deliveries.move_cursor(
            chat_id=chat_id,
            target=-2003,
            message_id=1,
        )

    history[_SOURCE_ID] = _posts(_SOURCE_ID, message_ids=[2, 3])
    history[_OTHER_SOURCE_ID] = _posts(_OTHER_SOURCE_ID, message_ids=[4])

    # 5 and 6 came after their chats were read, and 3 also came live while its chat was read.
    await _hand_over(
        client,
        routes=[both],
        deliveries=deliveries,
        held=[
            *_posts(_OTHER_SOURCE_ID, message_ids=[5]),
            *_posts(_SOURCE_ID, message_ids=[3]),
            *_posts(_SOURCE_ID, message_ids=[6]),
        ],
    )

    assert [(_chat_id(query.from_peer), query.id) for query in _queries(client)] == [
        (_OTHER_SOURCE_ID, [4]),
        (_SOURCE_ID, [2]),
        (_SOURCE_ID, [3]),
        (_OTHER_SOURCE_ID, [5]),
        (_SOURCE_ID, [6]),
    ]


async def test_a_chat_that_cannot_be_read_keeps_what_it_posted_while_stopped_for_the_next_start(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
) -> None:
    history[_SOURCE_ID] = _posts(_SOURCE_ID, message_ids=[1])
    history[_OTHER_SOURCE_ID] = _posts(_OTHER_SOURCE_ID, message_ids=[1])

    await _hand_over(
        client,
        routes=[_NEWS, _OTHER],
        deliveries=deliveries,
    )

    history[_SOURCE_ID] += _posts(_SOURCE_ID, message_ids=[3])
    history[_OTHER_SOURCE_ID] += _posts(_OTHER_SOURCE_ID, message_ids=[2])
    read = client.get_chat_history.side_effect

    async def refuse_the_news_chat(
        chat_id: ChatIdType,
        *,
        min_id: int = 0,
        reverse: bool = False,
    ) -> AsyncGenerator[types.Message]:
        if chat_id == _SOURCE_ID:
            raise FloodWait(value=600)

        async for message in read(
            chat_id,
            min_id=min_id,
            reverse=reverse,
        ):
            yield message

    client.get_chat_history.side_effect = refuse_the_news_chat

    with capture_logs() as logs:
        await _hand_over(
            client,
            routes=[_NEWS, _OTHER],
            deliveries=deliveries,
            messages=_posts(_SOURCE_ID, message_ids=[10]),
        )

    assert [
        (log["event"], log.get("chat_id"), log.get("behind")) for log in logs if log["event"].startswith("Reposting.")
    ] == [
        ("Reposting.catch_up.error", _SOURCE_ID, None),
        ("Reposting.catch_up.end", None, [_SOURCE_ID]),
    ]

    history[_SOURCE_ID] += _posts(_SOURCE_ID, message_ids=[10])
    client.get_chat_history.side_effect = read

    await _hand_over(
        client,
        routes=[_NEWS, _OTHER],
        deliveries=deliveries,
    )

    assert _by_target(client) == {
        -2001: [[10], [3]],
        -2002: [[10], [3]],
        -2003: [[2]],
    }


async def test_a_chat_taken_out_of_a_target_and_put_back_is_read_there_as_new(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
) -> None:
    history[_SOURCE_ID] = _posts(_SOURCE_ID, message_ids=[1])

    await _hand_over(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
        messages=_posts(_SOURCE_ID, message_ids=[2]),
    )

    await _hand_over(
        client,
        routes=[_OTHER],
        deliveries=deliveries,
    )

    history[_SOURCE_ID] += _posts(_SOURCE_ID, message_ids=[2, 3, 4])

    await _hand_over(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
    )

    assert _by_target(client) == {-2001: [[2]], -2002: [[2]]}


def _advert(message_id: int) -> types.Message:
    message = _message(_SOURCE_ID, message_id=message_id)
    message.text = Str("Half price today #ad")  # type: ignore[no-untyped-call]
    return message


@pytest.mark.parametrize(
    ("route", "rule"),
    [
        pytest.param(_SKIPPING_ADS, "skip_tags #ad", id="skip-tags"),
        pytest.param(
            replace(
                _NEWS,
                route=_NEWS.route.model_copy(update={"only_patterns": (re.compile("release"),)}),
            ),
            "only_patterns",
            id="only-patterns",
        ),
    ],
)
async def test_a_post_a_route_leaves_out_is_logged_once_sent_nowhere_and_not_read_again(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
    *,
    route: ResolvedRoute,
    rule: str,
) -> None:
    items = _albums(client, albums={1: [9, 10]})
    items[10].caption = _advert(10).text
    post = _advert(7)

    with capture_logs() as logs:
        await _hand_over(
            client,
            routes=[route],
            deliveries=deliveries,
            messages=[post, post, items[9], items[10]],
        )

    assert [
        (log["message_ids"], log["route"], log["rule"]) for log in logs if log["event"] == "Reposting._put.skip"
    ] == [
        ([7], "news", rule),
        ([9, 10], "news", rule),
    ]

    client.get_media_group.assert_awaited_once()

    history[_SOURCE_ID] = [post, items[9], items[10]]

    with capture_logs() as logs:
        await _hand_over(
            client,
            routes=[route],
            deliveries=deliveries,
            messages=[post],
        )

    client.invoke.assert_not_awaited()
    assert [log for log in logs if log["event"] == "Reposting._put.skip"] == []
    assert client.get_chat_history.call_args_list[-1] == call(
        _SOURCE_ID,
        min_id=11,
        reverse=True,
    )


@pytest.mark.parametrize("caught_up", [pytest.param(False, id="live"), pytest.param(True, id="caught-up")])
async def test_a_rich_post_sent_in_part_is_filtered_by_its_whole_text(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
    *,
    caught_up: bool,
) -> None:
    post = build_partial_rich_message(["Half price"])
    client.invoke.return_value = build_fetched_rich_message(["Half price", "today #ad"])

    if caught_up:
        history[_SOURCE_ID] = [post]
        for target in _SKIPPING_ADS.route.targets:
            deliveries.move_cursor(
                chat_id=_SOURCE_ID,
                target=target,
                message_id=8,
            )

    with capture_logs() as logs:
        await _hand_over(
            client,
            routes=[_SKIPPING_ADS],
            deliveries=deliveries,
            messages=[] if caught_up else [post],
        )

    assert [(log["message_ids"], log["rule"]) for log in logs if log["event"] == "Reposting._put.skip"] == [
        ([9], "skip_tags #ad"),
    ]


@pytest.mark.parametrize("caught_up", [pytest.param(False, id="live"), pytest.param(True, id="caught-up")])
async def test_a_target_shared_with_a_route_that_skips_gets_the_post_the_way_of_the_route_that_takes_it(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
    *,
    caught_up: bool,
) -> None:
    routes = [
        _SKIPPING_ADS,
        _route(
            "all",
            chats=frozenset({_SOURCE_ID}),
            targets=(-2002, -2003),
            mode=Mode.COPY,
        ),
    ]

    post = _advert(7)
    for target in (-2001, -2002, -2003):
        deliveries.move_cursor(
            chat_id=_SOURCE_ID,
            target=target,
            message_id=6,
        )

    if caught_up:
        history[_SOURCE_ID] = [post]

    await _hand_over(
        client,
        routes=routes,
        deliveries=deliveries,
        messages=[] if caught_up else [post],
    )

    assert _forwards(client) == [
        call(chat_id=-2002, from_chat_id=_SOURCE_ID, message_ids=[7], hide_sender_name=True),
        call(chat_id=-2003, from_chat_id=_SOURCE_ID, message_ids=[7], hide_sender_name=True),
    ]


async def test_a_skip_behind_a_post_dropped_at_a_stop_leaves_the_cursor_before_that_post(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    async def wait_at_the_first_target(
        query: raw.functions.messages.ForwardMessages,
        *,
        sleep_threshold: int,
    ) -> None:
        assert sleep_threshold == 0

        # Ten minutes, so the stop comes first and drops the post.
        if _chat_id(query.to_peer) == -2001:
            raise FloodWait(value=600)

    client.invoke.side_effect = wait_at_the_first_target

    await _hand_over(
        client,
        routes=[_SKIPPING_ADS],
        deliveries=deliveries,
        messages=[_message(_SOURCE_ID, message_id=7), _advert(8)],
    )

    cursors = {
        target: deliveries.cursor(
            chat_id=_SOURCE_ID,
            target=target,
        )
        for target in (-2001, -2002)
    }

    assert cursors == {-2001: 0, -2002: 8}


async def test_a_route_that_does_not_read_the_chat_has_no_say_in_how_a_shared_target_gets_the_post(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    routes = [
        _route(
            "elsewhere",
            chats=frozenset({_OTHER_SOURCE_ID}),
            targets=(-2001,),
        ),
        _route(
            "copies",
            chats=frozenset({_SOURCE_ID}),
            targets=(-2001,),
            mode=Mode.COPY,
        ),
    ]

    await _hand_over(
        client,
        routes=routes,
        deliveries=deliveries,
        messages=[_message(_SOURCE_ID)],
    )

    assert _forwards(client) == [
        call(
            chat_id=-2001,
            from_chat_id=_SOURCE_ID,
            message_ids=[7],
            hide_sender_name=True,
        ),
    ]


async def test_a_post_handed_over_again_goes_only_to_the_targets_that_do_not_have_it(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    deliveries.record(
        chat_id=_SOURCE_ID,
        message_ids=[7],
        target=-2001,
        status=Status.SENT,
    )

    await _hand_over(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
        messages=[_message(_SOURCE_ID)],
    )

    assert _by_target(client) == {-2002: [[7]]}


async def test_a_route_whose_targets_all_have_the_post_does_not_log_its_skip_again(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    for target in (-2001, -2002):
        deliveries.record(
            chat_id=_SOURCE_ID,
            message_ids=[8],
            target=target,
            status=Status.SKIPPED,
        )

    archive = _route(
        "archive",
        chats=frozenset({_SOURCE_ID}),
        targets=(-2003,),
    )

    with capture_logs() as logs:
        await _hand_over(
            client,
            routes=[_SKIPPING_ADS, archive],
            deliveries=deliveries,
            messages=[_advert(8)],
        )

    assert [log for log in logs if log["event"] == "Reposting._put.skip"] == []
    assert _by_target(client) == {-2003: [[8]]}


def _with_text(
    message_id: int,
    *,
    text: str,
    entities: list[raw.base.MessageEntity] | None = None,
) -> types.Message:
    message = _message(_SOURCE_ID, message_id=message_id)
    message.raw = raw.types.Message(
        id=message_id,
        peer_id=raw.types.PeerChannel(channel_id=1),
        date=0,
        message=text,
        entities=entities,
    )

    return message


async def test_a_copy_whose_text_a_route_replaces_is_sent_anew_and_any_other_is_forwarded(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    mirror = ResolvedRoute(
        route=Route(
            name="mirror",
            sources=Sources(chats=frozenset({_SOURCE_ID})),
            targets=(-2001,),
            mode=Mode.COPY,
            replace_words={"Source": "Mirror"},
        ),
        chats=frozenset({_SOURCE_ID}),
    )

    await _hand_over(
        client,
        routes=[mirror],
        deliveries=deliveries,
        messages=[_with_text(7, text="From Source"), _with_text(8, text="Nothing to change")],
    )

    first, second = (sent_call.args[0] for sent_call in client.invoke.await_args_list)

    assert isinstance(first, raw.functions.messages.SendMessage)
    assert (first.message, _chat_id(first.peer)) == ("From Mirror", -2001)

    assert isinstance(second, raw.functions.messages.ForwardMessages)
    assert (second.id, second.drop_author) == ([8], True)


async def test_a_protected_post_on_a_forwarding_route_is_sent_anew_to_every_target(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    message = _with_text(7, text="Source")
    message.has_protected_content = True

    await _hand_over(
        client,
        routes=[_NEWS],
        deliveries=deliveries,
        messages=[message],
    )

    sent = [sent_call.args[0] for sent_call in client.invoke.await_args_list]

    assert [(type(query), _chat_id(query.peer), query.message) for query in sent] == [
        (raw.functions.messages.SendMessage, -2001, "Source"),
        (raw.functions.messages.SendMessage, -2002, "Source"),
    ]


async def test_a_post_sent_anew_to_two_targets_keeps_its_formatting_at_both(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    mirror = ResolvedRoute(
        route=Route(
            name="mirror",
            sources=Sources(chats=frozenset({_SOURCE_ID})),
            targets=(-2001, -2002),
            mode=Mode.COPY,
            replace_words={"Source": "Me"},
        ),
        chats=frozenset({_SOURCE_ID}),
    )

    italic = raw.types.MessageEntityItalic(
        offset=12,
        length=3,
    )

    await _hand_over(
        client,
        routes=[mirror],
        deliveries=deliveries,
        messages=[
            _with_text(
                7,
                text="From Source now",
                entities=[italic],
            )
        ],
    )

    shifted = raw.types.MessageEntityItalic(
        offset=8,
        length=3,
    )

    sent = [sent_call.args[0] for sent_call in client.invoke.await_args_list]

    assert [(query.message, query.entities) for query in sent] == [
        ("From Me now", [shifted]),
        ("From Me now", [shifted]),
    ]


async def test_the_posts_of_a_template_route_get_different_signatures(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    signed = ResolvedRoute(
        route=Route.model_validate(
            {
                "name": "signed",
                "sources": Sources(chats=frozenset({_SOURCE_ID})),
                "targets": (-2001,),
                "mode": Mode.COPY,
                "template": {"text": "{text} {signature}", "signatures": ["A", "B"]},
            },
        ),
        chats=frozenset({_SOURCE_ID}),
    )

    await _hand_over(
        client,
        routes=[signed],
        deliveries=deliveries,
        messages=[_with_text(message_id, text="Hello") for message_id in range(7, 27)],
    )

    texts = {sent_call.args[0].message for sent_call in client.invoke.await_args_list}

    assert texts == {"Hello A", "Hello B"}


async def _follow(
    client: MagicMock,
    *,
    routes: list[ResolvedRoute],
    changes: Sequence[list[ResolvedRoute]],
    deliveries: Deliveries,
    messages: Sequence[types.Message] = (),
) -> None:
    """Catch up on `routes`, hand each of `changes` over in turn, then hand `messages` over and stop."""
    async with Sender.open(
        client,
        deliveries=deliveries,
        limits=_LIMITS,
    ) as sender:
        reposting = add_reposting(
            client,
            routes=routes,
            sender=sender,
            deliveries=deliveries,
            chance=random.Random(0),
        )

        handler = client.add_handler.call_args.args[0]
        await reposting.catch_up()

        for change in changes:
            await reposting.follow(change)

        for message in messages:
            await handler.callback(client, message)


def _news_reading(
    chats: frozenset[int],
    *,
    initial_posts: int = 1,
) -> ResolvedRoute:
    return _route(
        "news",
        chats=chats,
        targets=(-2001,),
        initial_posts=initial_posts,
    )


async def test_a_chat_added_while_running_gets_its_newest_initial_posts_then_its_new_ones(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
) -> None:
    history[_OTHER_SOURCE_ID] = _posts(_OTHER_SOURCE_ID, message_ids=[5, 6])

    await _follow(
        client,
        routes=[_news_reading(frozenset({_SOURCE_ID}))],
        changes=[[_news_reading(frozenset({_SOURCE_ID, _OTHER_SOURCE_ID}))]],
        deliveries=deliveries,
        messages=_posts(_OTHER_SOURCE_ID, message_ids=[7]),
    )

    assert _by_target(client) == {-2001: [[6], [7]]}

    # The start reads the first chat; the change reads only the chat it added.
    assert [history_call.args[0] for history_call in client.get_chat_history.call_args_list] == [
        _SOURCE_ID,
        _SOURCE_ID,
        _OTHER_SOURCE_ID,
        _OTHER_SOURCE_ID,
    ]


async def test_routes_handed_over_again_unchanged_log_no_change(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    news = _news_reading(frozenset({_SOURCE_ID}))

    with capture_logs() as logs:
        await _follow(
            client,
            routes=[news],
            changes=[[news]],
            deliveries=deliveries,
        )

    assert [log for log in logs if log["event"] == "Reposting.follow.change"] == []


async def test_a_chat_taken_out_while_running_is_no_longer_read(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    await _follow(
        client,
        routes=[_news_reading(frozenset({_SOURCE_ID, _OTHER_SOURCE_ID}))],
        changes=[[_news_reading(frozenset({_OTHER_SOURCE_ID}))]],
        deliveries=deliveries,
        messages=[
            *_posts(_SOURCE_ID, message_ids=[7]),
            *_posts(_OTHER_SOURCE_ID, message_ids=[8]),
        ],
    )

    assert _sent(client) == {_OTHER_SOURCE_ID: Counter([8])}


async def test_a_chat_taken_out_while_its_post_is_sent_gets_only_its_newest_posts_when_put_back_at_the_next_start(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
) -> None:
    history[_SOURCE_ID] = _posts(_SOURCE_ID, message_ids=[3])
    both = _news_reading(frozenset({_SOURCE_ID, _OTHER_SOURCE_ID}))
    sending = asyncio.Event()
    taken_out = asyncio.Event()

    async def send_once_taken_out(
        query: raw.functions.messages.ForwardMessages,
        *,
        sleep_threshold: int,
    ) -> None:
        assert (_chat_id(query.from_peer), sleep_threshold) == (_SOURCE_ID, 0)

        sending.set()
        await taken_out.wait()

    client.invoke.side_effect = send_once_taken_out

    async with Sender.open(
        client,
        deliveries=deliveries,
        limits=_LIMITS,
    ) as sender:
        reposting = add_reposting(
            client,
            routes=[both],
            sender=sender,
            deliveries=deliveries,
            chance=random.Random(0),
        )

        await reposting.catch_up()
        await sending.wait()
        await reposting.follow([_news_reading(frozenset({_OTHER_SOURCE_ID}))])

        taken_out.set()

    client.invoke.side_effect = None
    history[_SOURCE_ID] += _posts(_SOURCE_ID, message_ids=[4, 5, 6])

    await _hand_over(
        client,
        routes=[both],
        deliveries=deliveries,
    )

    assert _by_target(client) == {-2001: [[3], [6]]}


async def test_a_chat_a_second_route_starts_reading_while_running_gets_that_route_s_initial_posts(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
) -> None:
    history[_SOURCE_ID] = _posts(_SOURCE_ID, message_ids=[3])
    first = _route(
        "first",
        chats=frozenset({_SOURCE_ID}),
        targets=(-2001,),
    )

    await _follow(
        client,
        routes=[
            first,
            _route(
                "second",
                chats=frozenset({_OTHER_SOURCE_ID}),
                targets=(-2002,),
                initial_posts=1,
            ),
        ],
        changes=[
            [
                first,
                _route(
                    "second",
                    chats=frozenset({_SOURCE_ID, _OTHER_SOURCE_ID}),
                    targets=(-2002,),
                    initial_posts=1,
                ),
            ],
        ],
        deliveries=deliveries,
    )

    assert _by_target(client) == {-2002: [[3]]}


async def test_a_chat_read_by_one_route_and_added_to_or_taken_from_another_is_logged_as_a_change(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    first = _route(
        "first",
        chats=frozenset({_SOURCE_ID}),
        targets=(-2001,),
    )

    second = _route(
        "second",
        chats=frozenset({_OTHER_SOURCE_ID}),
        targets=(-2002,),
    )

    second_with_both = _route(
        "second",
        chats=frozenset({_SOURCE_ID, _OTHER_SOURCE_ID}),
        targets=(-2002,),
    )

    with capture_logs() as logs:
        await _follow(
            client,
            routes=[first, second],
            changes=[[first, second_with_both], [first, second]],
            deliveries=deliveries,
        )

    changes = [(log["added"], log["removed"]) for log in logs if log["event"] == "Reposting.follow.change"]

    assert changes == [([_SOURCE_ID], []), ([], [_SOURCE_ID])]


async def test_a_live_post_waits_behind_the_initial_posts_of_a_chat_added_while_running(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
) -> None:
    history[_OTHER_SOURCE_ID] = _posts(_OTHER_SOURCE_ID, message_ids=[5, 6])
    reading = client.get_chat_history.side_effect

    async def get_chat_history(
        chat_id: ChatIdType,
        *,
        min_id: int = 0,
        reverse: bool = False,
    ) -> AsyncGenerator[types.Message]:
        # 7 comes live while the added chat's posts are read.
        if reverse:
            handler = client.add_handler.call_args.args[0]
            await handler.callback(client, *_posts(_OTHER_SOURCE_ID, message_ids=[7]))

        async for message in reading(
            chat_id,
            min_id=min_id,
            reverse=reverse,
        ):
            yield message

    client.get_chat_history.side_effect = get_chat_history

    await _follow(
        client,
        routes=[_news_reading(frozenset({_SOURCE_ID}))],
        changes=[[_news_reading(frozenset({_SOURCE_ID, _OTHER_SOURCE_ID}), initial_posts=2)]],
        deliveries=deliveries,
    )

    assert _by_target(client) == {-2001: [[5], [6], [7]]}


async def test_an_album_whose_chat_is_taken_out_while_it_is_read_is_not_sent(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    items = _albums(client, albums={1: [7, 8]})

    async with Sender.open(
        client,
        deliveries=deliveries,
        limits=_LIMITS,
    ) as sender:
        reposting = add_reposting(
            client,
            routes=[_news_reading(frozenset({_SOURCE_ID, _OTHER_SOURCE_ID}))],
            sender=sender,
            deliveries=deliveries,
            chance=random.Random(0),
        )

        async def take_the_chat_out_then_read(
            *,
            chat_id: int,
            message_id: int,
        ) -> list[types.Message]:
            assert (chat_id, message_id) == (_SOURCE_ID, 7)

            await reposting.follow([_news_reading(frozenset({_OTHER_SOURCE_ID}))])
            return list(items.values())

        client.get_media_group.side_effect = take_the_chat_out_then_read

        await reposting.catch_up()

        handler = client.add_handler.call_args.args[0]
        await handler.callback(client, items[7])

    assert _forwards(client) == []


async def test_an_album_read_while_a_chat_added_by_a_change_catches_up_waits_behind_its_initial_posts(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
) -> None:
    items = _albums(client, albums={1: [7, 8]})
    history[_SOURCE_ID] = _posts(_SOURCE_ID, message_ids=[5])
    news = _news_reading(frozenset({_SOURCE_ID}))
    second = _route(
        "second",
        chats=frozenset({_SOURCE_ID, _OTHER_SOURCE_ID}),
        targets=(-2002,),
        initial_posts=2,
    )

    read = client.get_chat_history.side_effect
    album_read = asyncio.Event()
    catching_up = asyncio.Event()
    album_taken = asyncio.Event()

    async def let_the_album_in_then_read(
        chat_id: ChatIdType,
        *,
        min_id: int = 0,
        reverse: bool = False,
    ) -> AsyncGenerator[types.Message]:
        if chat_id == _OTHER_SOURCE_ID:
            catching_up.set()
            await album_taken.wait()

        async for message in read(
            chat_id,
            min_id=min_id,
            reverse=reverse,
        ):
            yield message

    async def read_once_catching_up(
        *,
        chat_id: int,
        message_id: int,
    ) -> list[types.Message]:
        assert (chat_id, message_id) == (_SOURCE_ID, 7)

        album_read.set()
        await catching_up.wait()
        return [items[7], items[8]]

    async with Sender.open(
        client,
        deliveries=deliveries,
        limits=_LIMITS,
    ) as sender:
        reposting = add_reposting(
            client,
            routes=[news],
            sender=sender,
            deliveries=deliveries,
            chance=random.Random(0),
        )

        handler = client.add_handler.call_args.args[0]
        await reposting.catch_up()

        history[_SOURCE_ID] += [*_posts(_SOURCE_ID, message_ids=[6]), items[7], items[8]]
        client.get_chat_history.side_effect = let_the_album_in_then_read
        client.get_media_group.side_effect = read_once_catching_up

        async def take_the_album() -> None:
            await handler.callback(client, items[7])
            album_taken.set()

        async with asyncio.TaskGroup() as group:
            group.create_task(take_the_album())
            await album_read.wait()
            await reposting.follow([news, second])

    assert _by_target(client) == {
        -2001: [[5], [6], [7, 8]],
        -2002: [[6], [7, 8]],
    }


async def test_an_album_of_an_untouched_chat_read_while_a_change_catches_up_is_sent_after_it(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
) -> None:
    items = _albums(client, albums={1: [7, 8]})
    history[_OTHER_SOURCE_ID] = _posts(_OTHER_SOURCE_ID, message_ids=[5])
    read = client.get_chat_history.side_effect
    album_read = asyncio.Event()
    catching_up = asyncio.Event()
    album_taken = asyncio.Event()

    async def let_the_album_in_then_read(
        chat_id: ChatIdType,
        *,
        min_id: int = 0,
        reverse: bool = False,
    ) -> AsyncGenerator[types.Message]:
        catching_up.set()
        await album_taken.wait()

        async for message in read(
            chat_id,
            min_id=min_id,
            reverse=reverse,
        ):
            yield message

    async def read_once_catching_up(
        *,
        chat_id: int,
        message_id: int,
    ) -> list[types.Message]:
        assert (chat_id, message_id) == (_SOURCE_ID, 7)

        album_read.set()
        await catching_up.wait()
        return [items[7], items[8]]

    async with Sender.open(
        client,
        deliveries=deliveries,
        limits=_LIMITS,
    ) as sender:
        reposting = add_reposting(
            client,
            routes=[_news_reading(frozenset({_SOURCE_ID}))],
            sender=sender,
            deliveries=deliveries,
            chance=random.Random(0),
        )

        handler = client.add_handler.call_args.args[0]
        await reposting.catch_up()

        client.get_chat_history.side_effect = let_the_album_in_then_read
        client.get_media_group.side_effect = read_once_catching_up

        async def take_the_album() -> None:
            await handler.callback(client, items[7])
            album_taken.set()

        async with asyncio.TaskGroup() as group:
            group.create_task(take_the_album())
            await album_read.wait()
            await reposting.follow([_news_reading(frozenset({_SOURCE_ID, _OTHER_SOURCE_ID}))])

    assert _by_target(client) == {-2001: [[5], [7, 8]]}


async def test_an_album_coming_item_by_item_during_a_catch_up_is_read_once(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
) -> None:
    items = _albums(client, albums={1: [7, 8, 9]})
    history[_OTHER_SOURCE_ID] = _posts(_OTHER_SOURCE_ID, message_ids=[5])
    read = client.get_chat_history.side_effect

    async def hand_the_album_over_then_read(
        chat_id: ChatIdType,
        *,
        min_id: int = 0,
        reverse: bool = False,
    ) -> AsyncGenerator[types.Message]:
        if reverse and chat_id == _OTHER_SOURCE_ID:
            handler = client.add_handler.call_args.args[0]
            for item in items.values():
                await handler.callback(client, item)

        async for message in read(
            chat_id,
            min_id=min_id,
            reverse=reverse,
        ):
            yield message

    client.get_chat_history.side_effect = hand_the_album_over_then_read

    await _follow(
        client,
        routes=[_news_reading(frozenset({_SOURCE_ID}))],
        changes=[[_news_reading(frozenset({_SOURCE_ID, _OTHER_SOURCE_ID}))]],
        deliveries=deliveries,
    )

    assert (_by_target(client), client.get_media_group.await_count) == ({-2001: [[5], [7, 8, 9]]}, 1)


async def test_an_album_held_behind_a_catch_up_is_sent_without_being_read_again(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
) -> None:
    items = _albums(client, albums={1: [7, 8]})
    history[_OTHER_SOURCE_ID] = _posts(_OTHER_SOURCE_ID, message_ids=[5])
    read = client.get_chat_history.side_effect
    album_read = asyncio.Event()
    catching_up = asyncio.Event()
    album_taken = asyncio.Event()
    album_reads: list[int] = []

    async def let_the_album_in_then_read(
        chat_id: ChatIdType,
        *,
        min_id: int = 0,
        reverse: bool = False,
    ) -> AsyncGenerator[types.Message]:
        catching_up.set()
        await album_taken.wait()

        async for message in read(
            chat_id,
            min_id=min_id,
            reverse=reverse,
        ):
            yield message

    async def read_once_then_time_out(
        *,
        chat_id: int,
        message_id: int,
    ) -> list[types.Message]:
        album_reads.append(message_id)
        if len(album_reads) > 1:
            msg: str = "Request timed out"
            raise TimeoutError(msg)

        assert chat_id == _SOURCE_ID

        album_read.set()
        await catching_up.wait()
        return [items[7], items[8]]

    async with Sender.open(
        client,
        deliveries=deliveries,
        limits=_LIMITS,
    ) as sender:
        reposting = add_reposting(
            client,
            routes=[_news_reading(frozenset({_SOURCE_ID}))],
            sender=sender,
            deliveries=deliveries,
            chance=random.Random(0),
        )

        handler = client.add_handler.call_args.args[0]
        await reposting.catch_up()

        client.get_chat_history.side_effect = let_the_album_in_then_read
        client.get_media_group.side_effect = read_once_then_time_out

        async def take_the_album() -> None:
            await handler.callback(client, items[7])
            album_taken.set()

        async with asyncio.TaskGroup() as group:
            group.create_task(take_the_album())
            await album_read.wait()
            await reposting.follow([_news_reading(frozenset({_SOURCE_ID, _OTHER_SOURCE_ID}))])

    assert (_by_target(client), album_reads) == ({-2001: [[5], [7, 8]]}, [7])


async def test_a_chat_put_back_unread_while_its_old_post_is_sent_gets_only_its_newest_posts_at_the_next_start(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
) -> None:
    history[_SOURCE_ID] = _posts(_SOURCE_ID, message_ids=[3])
    both = _news_reading(frozenset({_SOURCE_ID, _OTHER_SOURCE_ID}))
    read = client.get_chat_history.side_effect
    sending = asyncio.Event()
    put_back = asyncio.Event()

    async def send_once_put_back(
        query: raw.functions.messages.ForwardMessages,
        *,
        sleep_threshold: int,
    ) -> None:
        assert (_chat_id(query.from_peer), sleep_threshold) == (_SOURCE_ID, 0)

        sending.set()
        await put_back.wait()

    client.invoke.side_effect = send_once_put_back

    async with Sender.open(
        client,
        deliveries=deliveries,
        limits=_LIMITS,
    ) as sender:
        reposting = add_reposting(
            client,
            routes=[both],
            sender=sender,
            deliveries=deliveries,
            chance=random.Random(0),
        )

        await reposting.catch_up()
        await sending.wait()
        await reposting.follow([_news_reading(frozenset({_OTHER_SOURCE_ID}))])

        history[_SOURCE_ID] += _posts(_SOURCE_ID, message_ids=[4, 5, 6])
        client.get_chat_history.side_effect = FloodWait(value=600)

        await reposting.follow([both])

        put_back.set()

    client.invoke.side_effect = None
    client.get_chat_history.side_effect = read

    await _hand_over(
        client,
        routes=[both],
        deliveries=deliveries,
    )

    assert _by_target(client) == {-2001: [[3], [6]]}


@pytest.mark.parametrize(
    ("refused_reads", "sent"),
    [
        pytest.param(frozenset({False}), [[7]], id="newest-posts"),
        pytest.param(frozenset({True}), [[6], [7]], id="posts-after-them"),
    ],
)
async def test_a_chat_put_back_that_could_not_be_read_is_read_from_where_its_catch_up_began_at_the_next_start(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
    *,
    refused_reads: frozenset[bool],
    sent: list[list[int]],
) -> None:
    both = _news_reading(frozenset({_SOURCE_ID, _OTHER_SOURCE_ID}))
    read = client.get_chat_history.side_effect

    async def refuse(
        chat_id: ChatIdType,
        *,
        min_id: int = 0,
        reverse: bool = False,
    ) -> AsyncGenerator[types.Message]:
        if reverse in refused_reads:
            raise FloodWait(value=600)

        async for message in read(
            chat_id,
            min_id=min_id,
            reverse=reverse,
        ):
            yield message

    async with Sender.open(
        client,
        deliveries=deliveries,
        limits=_LIMITS,
    ) as sender:
        reposting = add_reposting(
            client,
            routes=[both],
            sender=sender,
            deliveries=deliveries,
            chance=random.Random(0),
        )

        await reposting.catch_up()
        await reposting.follow([_news_reading(frozenset({_OTHER_SOURCE_ID}))])

        history[_SOURCE_ID] = _posts(_SOURCE_ID, message_ids=[4, 5, 6])
        client.get_chat_history.side_effect = refuse

        await reposting.follow([both])

    history[_SOURCE_ID] = _posts(_SOURCE_ID, message_ids=[4, 5, 6, 7])
    client.get_chat_history.side_effect = read
    await _hand_over(
        client,
        routes=[both],
        deliveries=deliveries,
    )

    assert _by_target(client) == {-2001: sent}


async def test_a_chat_read_while_running_after_it_could_not_be_read_at_start_moves_its_cursors_again(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
) -> None:
    history[_SOURCE_ID] = _posts(_SOURCE_ID, message_ids=[1, 2])
    read = client.get_chat_history.side_effect
    refused: list[ChatIdType] = []

    async def refuse_the_first_read(
        chat_id: ChatIdType,
        *,
        min_id: int = 0,
        reverse: bool = False,
    ) -> AsyncGenerator[types.Message]:
        if not refused:
            refused.append(chat_id)
            raise FloodWait(value=600)

        async for message in read(
            chat_id,
            min_id=min_id,
            reverse=reverse,
        ):
            yield message

    client.get_chat_history.side_effect = refuse_the_first_read
    news = _news_reading(frozenset({_SOURCE_ID}))
    second = _route(
        "second",
        chats=frozenset({_SOURCE_ID}),
        targets=(-2002,),
    )

    await _follow(
        client,
        routes=[news],
        changes=[[news, second]],
        deliveries=deliveries,
        messages=_posts(_SOURCE_ID, message_ids=[3]),
    )

    assert refused == [_SOURCE_ID]
    assert {
        target: deliveries.cursor(
            chat_id=_SOURCE_ID,
            target=target,
        )
        for target in (-2001, -2002)
    } == {-2001: 3, -2002: 3}
