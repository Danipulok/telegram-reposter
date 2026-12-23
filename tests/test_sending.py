import asyncio
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final
from unittest.mock import MagicMock

import pytest
from inline_snapshot import snapshot
from pyrogram import raw
from pyrogram.errors import BadMsgNotification, ChatWriteForbidden, FloodPremiumWait, FloodWait, SlowmodeWait
from structlog.testing import capture_logs

from telegram_reposter.config import Mode, Route, Sources
from telegram_reposter.deliveries import Deliveries, Status
from telegram_reposter.rewriting import Item
from telegram_reposter.sending import Post, Sender
from telegram_reposter.types import ChatIdType

if TYPE_CHECKING:
    from pyrogram.errors.rpc_error import RPCError

type _AnewQueryType = (
    raw.functions.messages.SendMessage | raw.functions.messages.SendMedia | raw.functions.messages.SendMultiMedia
)

_SOURCE_ID: Final[int] = -1001

_NEWS: Final[Route] = Route(
    name="news",
    sources=Sources(chats=frozenset({_SOURCE_ID})),
    targets=(-2001, -2002),
)

_COPY: Final[Route] = Route(
    name="copy",
    sources=Sources(chats=frozenset({_SOURCE_ID})),
    targets=(-2001,),
    mode=Mode.COPY,
)

_PHOTO: Final[raw.types.Photo] = raw.types.Photo(
    id=11,
    access_hash=12,
    file_reference=b"photo",
    date=0,
    sizes=[],
    dc_id=2,
)

_VIDEO: Final[raw.types.Document] = raw.types.Document(
    id=21,
    access_hash=22,
    file_reference=b"video",
    date=0,
    mime_type="video/mp4",
    size=1,
    dc_id=2,
    attributes=[],
)

_INPUT_PHOTO: Final[raw.types.InputPhoto] = raw.types.InputPhoto(
    id=11,
    access_hash=12,
    file_reference=b"photo",
)

_BOLD: Final[raw.types.MessageEntityBold] = raw.types.MessageEntityBold(
    offset=0,
    length=6,
)


def _post(
    message_id: int,
    *,
    target: ChatIdType,
) -> Post:
    return Post(
        chat_id=_SOURCE_ID,
        message_ids=(message_id,),
        target=target,
        route=_NEWS,
    )


def _chat_id(peer: raw.base.InputPeer) -> ChatIdType:
    assert isinstance(peer, raw.types.InputPeerChannel)
    return peer.channel_id


@dataclass(frozen=True, slots=True)
class _Forward:
    """One forward the client sent."""

    target: ChatIdType
    message_ids: list[int]


def _forwarded(client: MagicMock) -> list[_Forward]:
    """Each forward the client sent, in order."""
    forwarded: list[_Forward] = []
    for sent_call in client.invoke.await_args_list:
        query = sent_call.args[0]
        assert isinstance(query, raw.functions.messages.ForwardMessages)

        forward = _Forward(
            target=_chat_id(query.to_peer),
            message_ids=query.id,
        )

        forwarded.append(forward)

    return forwarded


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
    client.invoke.side_effect = [error, None]

    with capture_logs() as logs:
        async with Sender.open(client, deliveries=deliveries) as sender:
            sender.put(_post(7, target=-2001))
            sender.put(_post(7, target=-2002))

    assert _statuses(store_file) == {-2001: {7: status}, -2002: {7: "sent"}}
    assert logs == snapshot(
        [
            {
                "chat_id": -1001,
                "message_ids": [7],
                "route": "news",
                "target": -2001,
                "mode": "forward",
                "exc_info": True,
                "event": "Sender._attempt.error",
                "log_level": "error",
            },
            {
                "chat_id": -1001,
                "message_ids": [7],
                "route": "news",
                "target": -2002,
                "mode": "forward",
                "event": "Sender._attempt.send",
                "log_level": "info",
            },
        ]
    )


@pytest.mark.parametrize(
    "wait",
    [
        pytest.param(FloodWait(value=0), id="flood-wait"),
        pytest.param(FloodPremiumWait(value=0), id="flood-premium-wait"),
        pytest.param(SlowmodeWait(value=0), id="slow-mode"),
    ],
)
async def test_a_post_a_target_makes_wait_is_sent_again_before_the_later_ones(
    client: MagicMock,
    deliveries: Deliveries,
    store_file: Path,
    *,
    wait: RPCError,
) -> None:
    answers: list[RPCError | None] = [wait, None, None]
    all_answered = asyncio.Event()

    async def answer(
        _query: raw.functions.messages.ForwardMessages,
        *,
        sleep_threshold: int,
    ) -> None:
        assert sleep_threshold == 0

        error = answers.pop(0)
        if not answers:
            all_answered.set()

        if error is not None:
            raise error

    client.invoke.side_effect = answer

    # The other target's row of the same post outlives the wait.
    deliveries.record(
        chat_id=_SOURCE_ID,
        message_ids=(7,),
        target=-2002,
        status=Status.SENT,
    )

    with capture_logs() as logs:
        async with asyncio.timeout(1), Sender.open(client, deliveries=deliveries) as sender:
            sender.put(_post(7, target=-2001))
            sender.put(_post(8, target=-2001))

            # A stop now would drop the post instead of waiting.
            await all_answered.wait()

    assert _forwarded(client) == [
        _Forward(
            target=-2001,
            message_ids=[7],
        ),
        _Forward(
            target=-2001,
            message_ids=[7],
        ),
        _Forward(
            target=-2001,
            message_ids=[8],
        ),
    ]

    assert _statuses(store_file) == {-2001: {7: "sent", 8: "sent"}, -2002: {7: "sent"}}
    assert [(log["event"], log["message_ids"]) for log in logs] == [
        ("Sender._deliver.retry", [7]),
        ("Sender._attempt.send", [7]),
        ("Sender._attempt.send", [8]),
    ]


async def test_a_target_waiting_holds_no_other_and_a_stop_drops_only_its_posts(
    client: MagicMock,
    deliveries: Deliveries,
    store_file: Path,
) -> None:
    # Ten minutes: the stop below would time the test out if it waited them.
    answers: list[RPCError | None] = [FloodWait(value=600), None, None]
    other_target_served = asyncio.Event()

    async def answer(
        _query: raw.functions.messages.ForwardMessages,
        *,
        sleep_threshold: int,
    ) -> None:
        assert sleep_threshold == 0

        error = answers.pop(0)
        if not answers:
            other_target_served.set()

        if error is not None:
            raise error

    client.invoke.side_effect = answer

    with capture_logs() as logs:
        async with asyncio.timeout(1), Sender.open(client, deliveries=deliveries) as sender:
            sender.put(_post(7, target=-2001))
            sender.put(_post(8, target=-2001))
            sender.put(_post(7, target=-2002))
            sender.put(_post(8, target=-2002))

            await other_target_served.wait()

    # The parked 7 is dropped at the stop, and 8 behind it with no request, since its target still waits.
    assert _forwarded(client) == [
        _Forward(
            target=-2001,
            message_ids=[7],
        ),
        _Forward(
            target=-2002,
            message_ids=[7],
        ),
        _Forward(
            target=-2002,
            message_ids=[8],
        ),
    ]

    assert _statuses(store_file) == {-2002: {7: "sent", 8: "sent"}}
    assert [(log["event"], log["target"], log["message_ids"]) for log in logs] == [
        ("Sender._deliver.retry", -2001, [7]),
        ("Sender._attempt.send", -2002, [7]),
        ("Sender._attempt.send", -2002, [8]),
        ("Sender._deliver.drop", -2001, [7]),
        ("Sender._deliver.drop", -2001, [8]),
    ]


async def test_a_stop_sends_what_is_queued_and_lets_the_send_in_flight_finish(
    client: MagicMock,
    deliveries: Deliveries,
    store_file: Path,
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_send(
        query: raw.functions.messages.ForwardMessages,
        *,
        sleep_threshold: int,
    ) -> None:
        assert sleep_threshold == 0

        if query.id == [7]:
            started.set()
            await release.wait()

    client.invoke.side_effect = slow_send

    async with Sender.open(client, deliveries=deliveries) as sender:
        sender.put(_post(7, target=-2001))
        sender.put(_post(8, target=-2001))

        await started.wait()
        asyncio.get_running_loop().call_soon(release.set)

    assert _statuses(store_file) == {-2001: {7: "sent", 8: "sent"}}


async def test_a_post_is_queued_once_and_counts_as_handled_until_its_row_is_written(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    async with Sender.open(client, deliveries=deliveries) as sender:
        sender.put(_post(7, target=-2001))

        queued = sender.is_handled(
            chat_id=_SOURCE_ID,
            message_id=7,
            target=-2001,
        )

        other_target = sender.is_handled(
            chat_id=_SOURCE_ID,
            message_id=7,
            target=-2002,
        )

    sent = sender.is_handled(
        chat_id=_SOURCE_ID,
        message_id=7,
        target=-2001,
    )

    assert (queued, other_target, sent) == (True, False, True)


async def test_the_account_sends_one_post_at_a_time_across_targets(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    in_flight: int = 0
    most_in_flight: int = 0

    async def slow_send(
        _query: raw.functions.messages.ForwardMessages,
        *,
        sleep_threshold: int,
    ) -> None:
        nonlocal in_flight, most_in_flight
        assert sleep_threshold == 0

        in_flight += 1
        most_in_flight = max(most_in_flight, in_flight)
        started.set()

        await release.wait()
        in_flight -= 1

    client.invoke.side_effect = slow_send

    async with Sender.open(client, deliveries=deliveries) as sender:
        sender.put(_post(7, target=-2001))
        sender.put(_post(7, target=-2002))

        await started.wait()
        asyncio.get_running_loop().call_soon(release.set)

    assert most_in_flight == 1
    assert _forwarded(client) == [
        _Forward(
            target=-2001,
            message_ids=[7],
        ),
        _Forward(
            target=-2002,
            message_ids=[7],
        ),
    ]


def _item(
    media: raw.base.MessageMedia | None,
    *,
    text: str = "Mirror",
) -> Item:
    return Item(
        media=media,
        text=text,
        entities=(_BOLD,),
        invert_media=True,
    )


async def _send_anew(
    client: MagicMock,
    *,
    deliveries: Deliveries,
    items: tuple[Item, ...],
) -> _AnewQueryType:
    """The one request the sender made for a post with `items` to send anew."""
    post = Post(
        chat_id=_SOURCE_ID,
        message_ids=tuple(range(7, 7 + len(items))),
        target=-2001,
        route=_COPY,
        anew=items,
    )

    async with Sender.open(client, deliveries=deliveries) as sender:
        sender.put(post)

    [sent_call] = client.invoke.await_args_list
    assert sent_call.kwargs == {"sleep_threshold": 0}
    query: _AnewQueryType = sent_call.args[0]
    return query


@pytest.mark.parametrize(
    ("media", "no_webpage"),
    [
        pytest.param(None, True, id="plain-text"),
        pytest.param(
            raw.types.MessageMediaWebPage(webpage=raw.types.WebPageEmpty(id=1)),
            False,
            id="text-with-preview",
        ),
    ],
)
async def test_a_text_sent_anew_is_one_message_with_its_entities(
    client: MagicMock,
    deliveries: Deliveries,
    *,
    media: raw.base.MessageMedia | None,
    no_webpage: bool,
) -> None:
    query = await _send_anew(
        client,
        deliveries=deliveries,
        items=(_item(media),),
    )

    assert query == raw.functions.messages.SendMessage(
        peer=raw.types.InputPeerChannel(
            channel_id=-2001,
            access_hash=0,
        ),
        message="Mirror",
        random_id=0,
        no_webpage=no_webpage,
        invert_media=True,
        entities=[_BOLD],
    )


def _mention(message_id: int) -> raw.types.InputMessageEntityMentionName:
    """A mention of user 5, named through the source message `message_id`."""
    user = raw.types.InputUserFromMessage(
        peer=raw.types.InputPeerChannel(
            channel_id=_SOURCE_ID,
            access_hash=0,
        ),
        msg_id=message_id,
        user_id=5,
    )

    return raw.types.InputMessageEntityMentionName(
        offset=0,
        length=6,
        user_id=user,
    )


@pytest.mark.parametrize(
    ("media", "sent"),
    [
        pytest.param((None,), [[_mention(7)]], id="text"),
        pytest.param((raw.types.MessageMediaPhoto(photo=_PHOTO),), [[_mention(7)]], id="photo-caption"),
        pytest.param(
            (raw.types.MessageMediaPhoto(photo=_PHOTO), raw.types.MessageMediaPhoto(photo=_PHOTO)),
            [[], [_mention(8)]],
            id="second-caption-of-an-album",
        ),
    ],
)
async def test_a_mention_of_a_user_with_no_username_names_the_user_through_its_own_source_message(
    client: MagicMock,
    *,
    deliveries: Deliveries,
    media: tuple[raw.base.MessageMedia | None, ...],
    sent: list[list[raw.types.InputMessageEntityMentionName]],
) -> None:
    mention = raw.types.MessageEntityMentionName(
        offset=0,
        length=6,
        user_id=5,
    )

    items = [
        Item(
            media=medium,
            text="Mirror",
            entities=(mention,) if index == len(media) - 1 else (),
            invert_media=False,
        )
        for index, medium in enumerate(media)
    ]

    query = await _send_anew(
        client,
        deliveries=deliveries,
        items=tuple(items),
    )

    if isinstance(query, raw.functions.messages.SendMultiMedia):
        assert [single.entities for single in query.multi_media] == sent
        return

    assert [query.entities] == sent


@pytest.mark.parametrize(
    ("media", "sent"),
    [
        pytest.param(
            raw.types.MessageMediaPhoto(
                photo=_PHOTO,
                spoiler=True,
            ),
            raw.types.InputMediaPhoto(
                id=_INPUT_PHOTO,
                spoiler=True,
            ),
            id="spoilered-photo",
        ),
        pytest.param(
            raw.types.MessageMediaDocument(
                document=_VIDEO,
                video=True,
                video_cover=_PHOTO,
                video_timestamp=5,
            ),
            raw.types.InputMediaDocument(
                id=raw.types.InputDocument(
                    id=21,
                    access_hash=22,
                    file_reference=b"video",
                ),
                spoiler=None,
                video_cover=_INPUT_PHOTO,
                video_timestamp=5,
            ),
            id="video-with-its-cover-and-start",
        ),
        pytest.param(
            raw.types.MessageMediaDocument(
                document=_VIDEO,
                video=True,
                spoiler=True,
            ),
            raw.types.InputMediaDocument(
                id=raw.types.InputDocument(
                    id=21,
                    access_hash=22,
                    file_reference=b"video",
                ),
                spoiler=True,
            ),
            id="spoilered-video",
        ),
        pytest.param(
            raw.types.MessageMediaPhoto(
                photo=_PHOTO,
                ttl_seconds=10,
            ),
            raw.types.InputMediaPhoto(
                id=_INPUT_PHOTO,
                ttl_seconds=10,
            ),
            id="self-destructing-photo",
        ),
        pytest.param(
            raw.types.MessageMediaDocument(
                document=_VIDEO,
                video=True,
                ttl_seconds=10,
            ),
            raw.types.InputMediaDocument(
                id=raw.types.InputDocument(
                    id=21,
                    access_hash=22,
                    file_reference=b"video",
                ),
                ttl_seconds=10,
            ),
            id="self-destructing-video",
        ),
        pytest.param(
            raw.types.MessageMediaPhoto(
                photo=_PHOTO,
                live_photo=True,
                video=_VIDEO,
            ),
            raw.types.InputMediaPhoto(
                id=_INPUT_PHOTO,
                live_photo=True,
                video=raw.types.InputDocument(
                    id=21,
                    access_hash=22,
                    file_reference=b"video",
                ),
            ),
            id="live-photo-with-its-video",
        ),
    ],
)
async def test_media_sent_anew_keeps_its_spoiler_timer_and_video(
    client: MagicMock,
    deliveries: Deliveries,
    *,
    media: raw.base.MessageMedia,
    sent: raw.base.InputMedia,
) -> None:
    query = await _send_anew(
        client,
        deliveries=deliveries,
        items=(_item(media),),
    )

    assert query == raw.functions.messages.SendMedia(
        peer=raw.types.InputPeerChannel(
            channel_id=-2001,
            access_hash=0,
        ),
        media=sent,
        message="Mirror",
        random_id=0,
        invert_media=True,
        entities=[_BOLD],
    )


async def test_an_album_sent_anew_is_one_request_with_every_item(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    photo = raw.types.MessageMediaPhoto(photo=_PHOTO)
    video = raw.types.MessageMediaDocument(
        document=_VIDEO,
        video=True,
    )

    items = (_item(photo), _item(video, text=""))

    query = await _send_anew(
        client,
        deliveries=deliveries,
        items=items,
    )

    assert query == raw.functions.messages.SendMultiMedia(
        peer=raw.types.InputPeerChannel(
            channel_id=-2001,
            access_hash=0,
        ),
        multi_media=[
            raw.types.InputSingleMedia(
                media=raw.types.InputMediaPhoto(
                    id=_INPUT_PHOTO,
                    spoiler=None,
                ),
                random_id=0,
                message="Mirror",
                entities=[_BOLD],
            ),
            raw.types.InputSingleMedia(
                media=raw.types.InputMediaDocument(
                    id=raw.types.InputDocument(
                        id=21,
                        access_hash=22,
                        file_reference=b"video",
                    ),
                    spoiler=None,
                ),
                random_id=1,
                message="",
                entities=[_BOLD],
            ),
        ],
        invert_media=True,
    )


async def test_media_that_cannot_be_sent_anew_fails_and_is_logged(
    client: MagicMock,
    deliveries: Deliveries,
    store_file: Path,
) -> None:
    paid = raw.types.MessageMediaPaidMedia(
        stars_amount=1,
        extended_media=[],
    )

    post = Post(
        chat_id=_SOURCE_ID,
        message_ids=(7,),
        target=-2001,
        route=_COPY,
        anew=(_item(paid),),
    )

    with capture_logs() as logs:
        async with Sender.open(client, deliveries=deliveries) as sender:
            sender.put(post)

    assert _statuses(store_file) == {-2001: {7: "failed"}}
    assert [log["event"] for log in logs] == ["Sender._attempt.error"]
    client.invoke.assert_not_awaited()
