import dataclasses
import random
from typing import Final
from unittest.mock import MagicMock

import pytest
from inline_snapshot import snapshot
from pyrogram import enums, raw, types
from pyrogram.types.messages_and_media.message import Str

from telegram_reposter.config import Mode, Rich, Route, Sources
from telegram_reposter.deliveries import Deliveries, Status
from telegram_reposter.explaining import explain
from telegram_reposter.sources import ResolvedRoute
from telegram_reposter.types import ChatIdType
from tests.builders.rich import (
    build_caption,
    build_fetched_rich_message,
    build_partial_rich_message,
    build_post,
    build_rich_post,
)

_SOURCE_ID: Final[int] = -1001

_LINK: Final[str] = "https://t.me/source/7"


def _route(
    name: str,
    *,
    targets: tuple[int, ...],
    mode: Mode = Mode.FORWARD,
    skip_tags: frozenset[str] = frozenset(),
    replace_words: dict[str, str] | None = None,
) -> ResolvedRoute:
    chats = frozenset({_SOURCE_ID})

    return ResolvedRoute(
        route=Route(
            name=name,
            sources=Sources(chats=chats),
            targets=targets,
            mode=mode,
            skip_tags=skip_tags,
            replace_words=replace_words or {},
        ),
        chats=chats,
    )


def _post(
    text: str,
    *,
    message_id: int = 7,
    media_group_id: int | None = None,
    media: raw.base.MessageMedia | None = None,
    protected: bool = False,
) -> types.Message:
    source = raw.types.Message(
        id=message_id,
        peer_id=raw.types.PeerChannel(channel_id=1),
        date=0,
        message=text,
        media=media,
    )

    return types.Message(
        id=message_id,
        chat=types.Chat(
            id=_SOURCE_ID,
            type=enums.ChatType.CHANNEL,
            has_protected_content=protected,
        ),
        text=Str(text),  # type: ignore[no-untyped-call]
        media_group_id=media_group_id,
        raw=source,
    )


async def _explain(
    client: MagicMock,
    *,
    routes: list[ResolvedRoute],
    deliveries: Deliveries,
    link: str = _LINK,
) -> str:
    return await explain(
        client,
        link=link,
        routes=routes,
        deliveries=deliveries,
        chance=random.Random(0),
    )


async def test_each_target_gets_the_route_run_picks_what_it_does_and_where_the_post_stands(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
) -> None:
    post = _post("Big sale #ad\nToday only")
    client.get_messages.return_value = post
    history[_SOURCE_ID] = [
        post,
        _post(
            "Newer",
            message_id=8,
        ),
    ]

    routes = [
        _route(
            "ads",
            targets=(-2001,),
            skip_tags=frozenset({"ad"}),
        ),
        _route(
            "news",
            targets=(-2001, -2002),
            mode=Mode.COPY,
            replace_words={"sale": "deal"},
        ),
        _route(
            "quiet",
            targets=(-2003,),
            skip_tags=frozenset({"ad"}),
        ),
        _route(
            "mirror",
            targets=(-2004,),
        ),
        _route(
            "plain",
            targets=(-2001, -2005),
            mode=Mode.COPY,
        ),
    ]

    # The newest post and the newest two, of which this post is the second.
    for name, target, initial_posts in [("latest", -2006, 1), ("recent", -2007, 2)]:
        starting = _route(
            name,
            targets=(target,),
        )

        resolved = ResolvedRoute(
            route=starting.route.model_copy(update={"initial_posts": initial_posts}),
            chats=starting.chats,
        )

        routes.append(resolved)

    deliveries.record(
        chat_id=_SOURCE_ID,
        message_ids=[7],
        target=-2001,
        status=Status.SENT,
    )

    deliveries.move_cursor(
        chat_id=_SOURCE_ID,
        target=-2002,
        message_id=10,
    )

    deliveries.record(
        chat_id=_SOURCE_ID,
        message_ids=[7],
        target=-2004,
        status=Status.FAILED,
    )

    deliveries.move_cursor(
        chat_id=_SOURCE_ID,
        target=-2005,
        message_id=6,
    )

    text = await _explain(
        client,
        routes=routes,
        deliveries=deliveries,
    )

    assert text == snapshot("""\
to -2001, route 'news': sends it anew:
    Big deal #ad
    Today only
  route 'ads' leaves it out by skip_tags #ad
  delivery: sent

to -2002, route 'news': sends it anew:
    Big deal #ad
    Today only
  delivery: never handled, and no start will read it: this target read the chat past it

to -2003, route 'quiet': leaves it out by skip_tags #ad
  delivery: not handled yet, but as things stand this target's first start skips every post already there

to -2004, route 'mirror': forwards it
  delivery: failed

to -2005, route 'plain': copies it as it is
  delivery: not handled yet

to -2006, route 'latest': forwards it
  delivery: not handled yet, but as things stand this target's first start skips every post older than the newest 1

to -2007, route 'recent': forwards it
  delivery: not handled yet\
""")

    client.get_messages.assert_awaited_once_with(message_ids=_LINK)


async def test_a_link_to_an_album_item_explains_the_whole_album_and_reads_the_cursor_by_its_first_message(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    first = _post(
        "One",
        message_id=7,
        media_group_id=1,
    )

    second = _post(
        "",
        message_id=8,
        media_group_id=1,
    )

    client.get_messages.return_value = second
    client.get_media_group.return_value = [first, second]

    # The catch-up reads an album after a cursor by its first message, so this one is behind it.
    deliveries.move_cursor(
        chat_id=_SOURCE_ID,
        target=-2001,
        message_id=7,
    )

    route = _route(
        "news",
        targets=(-2001,),
        mode=Mode.COPY,
        replace_words={"One": "First"},
    )

    # Telegram's own link to one item of an album.
    text = await _explain(
        client,
        routes=[route],
        deliveries=deliveries,
        link="https://t.me/source/8?single",
    )

    client.get_messages.assert_awaited_once_with(message_ids="https://t.me/source/8")

    assert text == snapshot("""\
to -2001, route 'news': sends it anew:
    item 1:
        First
    item 2:
        (no text)
  delivery: never handled, and no start will read it: this target read the chat past it\
""")


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        pytest.param(None, "https://t.me/source/7: no post there", id="no-message"),
        pytest.param(
            types.Message(
                id=7,
                chat=types.Chat(
                    id=_SOURCE_ID,
                    type=enums.ChatType.CHANNEL,
                ),
                service=enums.MessageServiceType.PINNED_MESSAGE,
            ),
            "https://t.me/source/7: no post there",
            id="service-message",
        ),
        pytest.param(
            types.Message(
                id=7,
                chat=types.Chat(
                    id=-1009,
                    type=enums.ChatType.CHANNEL,
                ),
            ),
            "https://t.me/source/7: no route reads chat -1009",
            id="chat-no-route-reads",
        ),
    ],
)
async def test_a_link_run_would_not_send_says_why(
    client: MagicMock,
    deliveries: Deliveries,
    *,
    message: types.Message | None,
    expected: str,
) -> None:
    client.get_messages.return_value = message

    text = await _explain(
        client,
        routes=[_route("news", targets=(-2001,))],
        deliveries=deliveries,
    )

    assert text == expected


@pytest.mark.parametrize(
    ("route", "post", "expected"),
    [
        pytest.param(
            _route("news", targets=(-2001,)),
            _post(
                "Big sale",
                media=raw.types.MessageMediaGeo(geo=raw.types.GeoPointEmpty()),
                protected=True,
            ),
            "its chat restricts forwarding",
            id="protected-location",
        ),
        pytest.param(
            _route(
                "news",
                targets=(-2001,),
                mode=Mode.COPY,
                replace_words={"sale": "deal"},
            ),
            _post(
                "Big sale",
                media=raw.types.MessageMediaPaidMedia(
                    stars_amount=1,
                    extended_media=[],
                ),
            ),
            "the route changes it",
            id="changed-paid-media",
        ),
    ],
)
async def test_a_post_run_cannot_send_says_why(
    client: MagicMock,
    deliveries: Deliveries,
    *,
    route: ResolvedRoute,
    post: types.Message,
    expected: str,
) -> None:
    client.get_messages.return_value = post

    text = await _explain(
        client,
        routes=[route],
        deliveries=deliveries,
    )

    assert text == (
        f"to -2001, route 'news': cannot send it: {expected}, and its media cannot be sent as a new message\n"
        "  delivery: not handled yet"
    )


async def test_a_rich_post_a_route_changes_is_sent_anew_as_its_blocks(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    client.get_messages.return_value = await build_rich_post(client)

    route = _route(
        "news",
        targets=(-2001,),
        mode=Mode.COPY,
        replace_words={"Source": "Mirror"},
    )

    text = await _explain(
        client,
        routes=[route],
        deliveries=deliveries,
    )

    assert text == snapshot("""\
to -2001, route 'news': sends it anew as a rich message:
    About the art
    Mirror
    Join
    Shed skin
    Molting time
    Art by Ann
  delivery: not handled yet\
""")


async def test_a_rich_post_a_route_leaves_with_no_words_cannot_be_sent(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    client.get_messages.return_value = await build_post(
        client,
        source=raw.types.RichMessage(
            blocks=[raw.types.PageBlockFooter(text=raw.types.TextPlain(text="ad"))],
            photos=[],
            documents=[],
        ),
    )

    route = _route(
        "news",
        targets=(-2001,),
        mode=Mode.COPY,
        replace_words={"ad": ""},
    )

    text = await _explain(
        client,
        routes=[route],
        deliveries=deliveries,
    )

    assert text == snapshot("""\
to -2001, route 'news': cannot send it: the route leaves no text to send
  delivery: not handled yet\
""")


async def test_a_protected_rich_post_with_nothing_to_send_anew_says_it_cannot_be_sent(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    post = await build_post(
        client,
        source=raw.types.RichMessage(
            blocks=[
                raw.types.PageBlockMap(
                    geo=raw.types.GeoPoint(
                        long=30.5,
                        lat=50.4,
                        access_hash=9,
                    ),
                    zoom=15,
                    w=400,
                    h=300,
                    caption=build_caption(raw.types.TextEmpty()),
                ),
            ],
            photos=[],
            documents=[],
        ),
    )

    post.has_protected_content = True
    client.get_messages.return_value = post

    copied = _route(
        "news",
        targets=(-2001,),
        mode=Mode.COPY,
    )

    route = dataclasses.replace(
        copied,
        route=copied.route.model_copy(update={"rich": Rich.MESSAGES}),
    )

    text = await _explain(
        client,
        routes=[route],
        deliveries=deliveries,
    )

    assert text == (
        "to -2001, route 'news': cannot send it: its chat restricts forwarding, "
        "and its media cannot be sent as a new message\n"
        "  delivery: not handled yet"
    )


async def test_a_rich_post_a_route_sends_as_ordinary_messages_is_explained_so(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    client.get_messages.return_value = await build_rich_post(client)

    copied = _route(
        "news",
        targets=(-2001,),
        mode=Mode.COPY,
        replace_words={"Source": "Mirror"},
    )

    route = dataclasses.replace(
        copied,
        route=copied.route.model_copy(update={"rich": Rich.MESSAGES}),
    )

    text = await _explain(
        client,
        routes=[route],
        deliveries=deliveries,
    )

    assert text == snapshot("""\
to -2001, route 'news': sends it anew:
    item 1:
        About the art
        • Mirror
        • Join
    item 2:
        Shed skin
        Molting time
    item 3:
        (no text)
    item 4:
        Art by Ann
  delivery: not handled yet\
""")


async def test_a_rich_post_sent_in_part_is_explained_by_its_whole_text(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    client.get_messages.return_value = build_partial_rich_message(
        ["Half price"],
        chat_id=_SOURCE_ID,
    )

    client.invoke.return_value = build_fetched_rich_message(["Half price", "today #ad"])

    text = await _explain(
        client,
        routes=[
            _route(
                "news",
                targets=(-2001,),
                skip_tags=frozenset({"ad"}),
            )
        ],
        deliveries=deliveries,
    )

    assert "skip_tags #ad" in text


@pytest.mark.parametrize(
    ("post_text", "media"),
    [
        pytest.param("Subscribe to @promo", None, id="text"),
        pytest.param(
            "Subscribe to @promo",
            raw.types.MessageMediaWebPage(webpage=raw.types.WebPageEmpty(id=1)),
            id="link-preview",
        ),
        pytest.param("#ad\nSubscribe to @promo", None, id="only-whitespace-left"),
    ],
)
async def test_a_post_the_route_leaves_with_no_text_cannot_be_sent(
    client: MagicMock,
    deliveries: Deliveries,
    *,
    post_text: str,
    media: raw.base.MessageMedia | None,
) -> None:
    client.get_messages.return_value = _post(
        post_text,
        media=media,
    )

    route = _route(
        "news",
        targets=(-2001,),
        mode=Mode.COPY,
        replace_words={"#ad": "", "Subscribe to @promo": ""},
    )

    text = await _explain(
        client,
        routes=[route],
        deliveries=deliveries,
    )

    assert text == snapshot("""\
to -2001, route 'news': cannot send it: the route leaves no text to send
  delivery: not handled yet\
""")


async def test_a_photo_whose_caption_the_route_removes_is_sent_without_one(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    photo = raw.types.Photo(
        id=1,
        access_hash=2,
        file_reference=b"",
        date=0,
        sizes=[],
        dc_id=2,
    )

    client.get_messages.return_value = _post(
        "Subscribe to @promo",
        media=raw.types.MessageMediaPhoto(photo=photo),
    )

    route = _route(
        "news",
        targets=(-2001,),
        mode=Mode.COPY,
        replace_words={"Subscribe to @promo": ""},
    )

    text = await _explain(
        client,
        routes=[route],
        deliveries=deliveries,
    )

    assert text == snapshot("""\
to -2001, route 'news': sends it anew:
    (no text)
  delivery: not handled yet\
""")


async def test_terminal_controls_in_a_post_are_shown_escaped(
    client: MagicMock,
    deliveries: Deliveries,
) -> None:
    client.get_messages.return_value = _post("Big sale\x1b[2J\tnow\nToday")

    route = _route(
        "news",
        targets=(-2001,),
        mode=Mode.COPY,
        replace_words={"sale": "deal"},
    )

    text = await _explain(
        client,
        routes=[route],
        deliveries=deliveries,
    )

    assert text == snapshot("""\
to -2001, route 'news': sends it anew:
    Big deal\\x1b[2J\\tnow
    Today
  delivery: not handled yet\
""")


async def test_targets_of_one_first_start_window_read_the_history_once(
    client: MagicMock,
    deliveries: Deliveries,
    history: dict[ChatIdType, list[types.Message]],
) -> None:
    post = _post("Big sale")
    client.get_messages.return_value = post
    history[_SOURCE_ID] = [post]

    routes = [
        _route(
            "news",
            targets=(-2001, -2002),
        ),
        _route(
            "more",
            targets=(-2003,),
        ),
    ]

    await _explain(
        client,
        routes=routes,
        deliveries=deliveries,
    )

    assert client.get_chat_history.call_count == 1
