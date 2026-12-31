from typing import TypedDict
from unittest.mock import MagicMock

import pytest
from inline_snapshot import snapshot
from pyrogram import raw

from telegram_reposter.config import Rich
from telegram_reposter.flattening import flattened
from telegram_reposter.sending import Item
from tests.builders.rich import (
    build_caption,
    build_every_block_post,
    build_file_post,
    build_lone_file_post,
    build_photo,
    build_post,
    build_rich_post,
)


def _file(item: Item) -> str | None:
    """The item's file as its kind and id, marked when it hides under a spoiler."""
    media = item.media
    if isinstance(media, raw.types.MessageMediaPhoto) and isinstance(media.photo, raw.types.Photo):
        return f"photo {media.photo.id}{' spoiler' if media.spoiler else ''}"

    if isinstance(media, raw.types.MessageMediaDocument) and isinstance(media.document, raw.types.Document):
        return f"document {media.document.id}{' spoiler' if media.spoiler else ''}"

    return None


class _Sent(TypedDict):
    group: int
    file: str | None
    text: str
    entities: list[str]


def _entity(entity: raw.base.MessageEntity) -> str:
    """The entity as its type and span, with a quote's collapse and a code block's language."""
    collapsed = " collapsed" if getattr(entity, "collapsed", False) else ""
    language = f" {entity.language}" if isinstance(entity, raw.types.MessageEntityPre) else ""
    return f"{type(entity).__name__} {entity.offset}+{entity.length}{collapsed}{language}"


def _dumped(items: tuple[Item, ...]) -> list[_Sent]:
    """Each item as the test reads it: its message, its file, its words and their formatting."""
    return [
        {
            "group": item.group,
            "file": _file(item),
            "text": item.text.text,
            "entities": [_entity(entity) for entity in item.text.entities],
        }
        for item in items
    ]


@pytest.mark.parametrize(
    ("layout", "sent"),
    [
        pytest.param(
            Rich.MESSAGES,
            snapshot(
                [
                    {
                        "group": 0,
                        "file": None,
                        "text": """\
About the art
• Source
• Join\
""",
                        "entities": [
                            "MessageEntityBold 0+13",
                            "MessageEntityBlockquote 14+15 collapsed",
                            "MessageEntityBold 25+4",
                        ],
                    },
                    {
                        "group": 1,
                        "file": "photo 11",
                        "text": """\
Shed skin
Molting time\
""",
                        "entities": ["MessageEntityItalic 10+12"],
                    },
                    {"group": 1, "file": "photo 12", "text": "", "entities": []},
                    {"group": 2, "file": None, "text": "Art by Ann", "entities": []},
                ]
            ),
            id="messages",
        ),
        pytest.param(
            Rich.ALBUMS,
            snapshot(
                [
                    {
                        "group": 0,
                        "file": "photo 11",
                        "text": """\
About the art
• Source
• Join

Shed skin
Molting time

Art by Ann\
""",
                        "entities": [
                            "MessageEntityBold 0+13",
                            "MessageEntityBlockquote 14+15 collapsed",
                            "MessageEntityBold 25+4",
                            "MessageEntityItalic 41+12",
                        ],
                    },
                    {"group": 0, "file": "photo 12", "text": "", "entities": []},
                ]
            ),
            id="albums",
        ),
    ],
)
async def test_a_rich_post_is_flattened_into_ordinary_messages(
    client: MagicMock,
    *,
    layout: Rich,
    sent: list[_Sent],
) -> None:
    items = flattened(
        await build_rich_post(client),
        layout=layout,
        protected=False,
    )

    assert _dumped(items) == sent


@pytest.mark.parametrize(
    ("layout", "sent"),
    [
        pytest.param(
            Rich.MESSAGES,
            snapshot(
                [
                    {
                        "group": 0,
                        "file": None,
                        "text": """\
News

x = 1

a^2

Hidden
Ann

Loud

Prices
Tea | 2

☑ Read
☐ Write

Quoted
Bob\
""",
                        "entities": [
                            "MessageEntityBold 0+4",
                            "MessageEntityPre 6+5 python",
                            "MessageEntityCode 13+3",
                            "MessageEntityBlockquote 18+10 collapsed",
                            "MessageEntityBlockquote 30+4",
                            "MessageEntityBlockquote 68+10",
                        ],
                    },
                    {"group": 1, "file": "photo 13", "text": "", "entities": []},
                    {"group": 2, "file": "photo 14 spoiler", "text": "Secret", "entities": []},
                    {"group": 3, "file": "document 21", "text": "Notes", "entities": []},
                    {"group": 4, "file": None, "text": "Here", "entities": []},
                    {"group": 5, "file": "document 25 spoiler", "text": "Clip", "entities": []},
                    {
                        "group": 6,
                        "file": None,
                        "text": """\
More
Inside
Show\
""",
                        "entities": ["MessageEntityBold 0+4", "MessageEntityBlockquote 5+11 collapsed"],
                    },
                    {"group": 7, "file": "photo 42", "text": "", "entities": []},
                    {"group": 8, "file": "photo 31", "text": "", "entities": []},
                    {"group": 8, "file": "photo 32", "text": "", "entities": []},
                    {"group": 8, "file": "photo 33", "text": "", "entities": []},
                    {"group": 8, "file": "photo 34", "text": "", "entities": []},
                    {"group": 8, "file": "photo 35", "text": "", "entities": []},
                    {"group": 8, "file": "photo 36", "text": "", "entities": []},
                    {"group": 8, "file": "photo 37", "text": "", "entities": []},
                    {"group": 8, "file": "photo 38", "text": "", "entities": []},
                    {"group": 8, "file": "photo 39", "text": "", "entities": []},
                    {"group": 8, "file": "photo 40", "text": "", "entities": []},
                    {"group": 9, "file": "photo 41", "text": "", "entities": []},
                ]
            ),
            id="messages",
        ),
        pytest.param(
            Rich.ALBUMS,
            snapshot(
                [
                    {
                        "group": 0,
                        "file": "photo 13",
                        "text": """\
News

x = 1

a^2

Hidden
Ann

Loud

Prices
Tea | 2

☑ Read
☐ Write

Quoted
Bob

Secret

Notes

Here

Clip

More
Inside
Show\
""",
                        "entities": [
                            "MessageEntityBold 0+4",
                            "MessageEntityPre 6+5 python",
                            "MessageEntityCode 13+3",
                            "MessageEntityBlockquote 18+10 collapsed",
                            "MessageEntityBlockquote 30+4",
                            "MessageEntityBlockquote 68+10",
                            "MessageEntityBold 107+4",
                            "MessageEntityBlockquote 112+11 collapsed",
                        ],
                    },
                    {"group": 0, "file": "photo 14 spoiler", "text": "", "entities": []},
                    {"group": 0, "file": "document 25 spoiler", "text": "", "entities": []},
                    {"group": 0, "file": "photo 42", "text": "", "entities": []},
                    {"group": 0, "file": "photo 31", "text": "", "entities": []},
                    {"group": 0, "file": "photo 32", "text": "", "entities": []},
                    {"group": 0, "file": "photo 33", "text": "", "entities": []},
                    {"group": 0, "file": "photo 34", "text": "", "entities": []},
                    {"group": 0, "file": "photo 35", "text": "", "entities": []},
                    {"group": 0, "file": "photo 36", "text": "", "entities": []},
                    {"group": 1, "file": "photo 37", "text": "", "entities": []},
                    {"group": 1, "file": "photo 38", "text": "", "entities": []},
                    {"group": 1, "file": "photo 39", "text": "", "entities": []},
                    {"group": 1, "file": "photo 40", "text": "", "entities": []},
                    {"group": 1, "file": "photo 41", "text": "", "entities": []},
                    {"group": 2, "file": "document 21", "text": "", "entities": []},
                ]
            ),
            id="albums",
        ),
    ],
)
async def test_every_kind_of_block_is_flattened_into_what_an_ordinary_message_shows(
    client: MagicMock,
    *,
    layout: Rich,
    sent: list[_Sent],
) -> None:
    items = flattened(
        await build_every_block_post(client),
        layout=layout,
        protected=False,
    )

    assert _dumped(items) == sent


@pytest.mark.parametrize(
    ("layout", "sent"),
    [
        pytest.param(
            Rich.MESSAGES,
            snapshot(
                [
                    {
                        "group": 0,
                        "file": None,
                        "text": """\
Files

• Plan\
""",
                        "entities": [],
                    },
                    {"group": 1, "file": "document 22", "text": "", "entities": []},
                    {"group": 2, "file": "document 24", "text": "", "entities": []},
                    {
                        "group": 3,
                        "file": "document 23",
                        "text": """\
Data
Ann\
""",
                        "entities": [],
                    },
                ]
            ),
            id="messages",
        ),
        pytest.param(
            Rich.ALBUMS,
            snapshot(
                [
                    {
                        "group": 0,
                        "file": None,
                        "text": """\
Files

• Plan

Data
Ann\
""",
                        "entities": [],
                    },
                    {"group": 1, "file": "document 22", "text": "", "entities": []},
                    {"group": 2, "file": "document 24", "text": "", "entities": []},
                    {"group": 3, "file": "document 23", "text": "", "entities": []},
                ]
            ),
            id="albums",
        ),
    ],
)
async def test_the_files_of_a_rich_post_with_no_photo_or_video_are_each_sent_alone(
    client: MagicMock,
    *,
    layout: Rich,
    sent: list[_Sent],
) -> None:
    items = flattened(
        await build_file_post(client),
        layout=layout,
        protected=False,
    )

    assert _dumped(items) == sent


async def test_a_protected_rich_post_downloads_each_of_its_files(client: MagicMock) -> None:
    items = flattened(
        await build_rich_post(client),
        layout=Rich.MESSAGES,
        protected=True,
    )

    assert [item.download_from is not None for item in items] == [False, True, True, False]


async def test_the_one_file_of_a_rich_post_with_no_photo_or_video_goes_under_its_words(client: MagicMock) -> None:
    items = flattened(
        await build_lone_file_post(client),
        layout=Rich.ALBUMS,
        protected=False,
    )

    assert _dumped(items) == [{"group": 0, "file": "document 25", "text": "Notes\n\nPlan", "entities": []}]


def _sound(
    document_id: int,
    *,
    attribute: raw.base.DocumentAttribute,
) -> raw.types.Document:
    return raw.types.Document(
        id=document_id,
        access_hash=1,
        file_reference=b"ref",
        date=0,
        mime_type="audio/ogg",
        size=1,
        dc_id=2,
        attributes=[attribute],
    )


async def test_an_animation_an_audio_file_and_a_voice_note_each_go_with_their_caption(client: MagicMock) -> None:
    animation = raw.types.Document(
        id=51,
        access_hash=1,
        file_reference=b"ref",
        date=0,
        mime_type="video/mp4",
        size=1,
        dc_id=2,
        attributes=[
            raw.types.DocumentAttributeAnimated(),
            raw.types.DocumentAttributeVideo(
                duration=1,
                w=1,
                h=1,
            ),
        ],
    )

    message = await build_post(
        client,
        source=raw.types.RichMessage(
            blocks=[
                raw.types.PageBlockVideo(
                    video_id=51,
                    caption=build_caption(raw.types.TextPlain(text="Loop")),
                ),
                raw.types.PageBlockAudio(
                    audio_id=52,
                    caption=build_caption(raw.types.TextPlain(text="Song")),
                ),
                # `kurigram` reads a video block holding a voice file as a voice note.
                #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/types/messages_and_media/rich_block.py#L286-L318
                raw.types.PageBlockVideo(
                    video_id=53,
                    caption=build_caption(raw.types.TextPlain(text="Voice")),
                ),
            ],
            photos=[],
            documents=[
                animation,
                _sound(52, attribute=raw.types.DocumentAttributeAudio(duration=1)),
                _sound(
                    53,
                    attribute=raw.types.DocumentAttributeAudio(
                        duration=1,
                        voice=True,
                    ),
                ),
            ],
        ),
    )

    items = flattened(
        message,
        layout=Rich.MESSAGES,
        protected=False,
    )

    assert _dumped(items) == [
        {"group": 0, "file": "document 51", "text": "Loop", "entities": []},
        {"group": 1, "file": "document 52", "text": "Song", "entities": []},
        {"group": 2, "file": "document 53", "text": "Voice", "entities": []},
    ]


def _page_button(
    text: str,
    *,
    kind: raw.base.InlineButtonType,
) -> raw.types.PageButton:
    return raw.types.PageButton(
        text=raw.types.TextPlain(text=text),
        type=kind,
    )


async def test_a_button_keeps_its_words_and_the_link_it_opens(client: MagicMock) -> None:
    message = await build_post(
        client,
        source=raw.types.RichMessage(
            blocks=[
                raw.types.PageBlockParagraph(
                    text=raw.types.TextConcat(
                        texts=[
                            raw.types.TextPlain(text="Concert. "),
                            raw.types.TextButton(
                                text=raw.types.TextPlain(text="Tickets"),
                                type=raw.types.InlineButtonTypeUrl(url="https://example.com/tickets"),
                            ),
                        ],
                    ),
                ),
                raw.types.PageBlockButtonRow(
                    buttons=[
                        _page_button("Map", kind=raw.types.InlineButtonTypeUrl(url="https://example.com/map")),
                        _page_button("Like", kind=raw.types.InlineButtonTypeCallback(data=b"like")),
                    ],
                ),
            ],
            photos=[],
            documents=[],
        ),
    )

    (item,) = flattened(
        message,
        layout=Rich.MESSAGES,
        protected=False,
    )

    links = [
        (_entity(entity), entity.url if isinstance(entity, raw.types.MessageEntityTextUrl) else None)
        for entity in item.text.entities
    ]

    assert (item.text.text, links) == snapshot(
        (
            """\
Concert. Tickets

Map
Like\
""",
            [
                ("MessageEntityTextUrl 9+7", "https://example.com/tickets"),
                ("MessageEntityTextUrl 18+3", "https://example.com/map"),
            ],
        )
    )


async def test_a_list_item_holding_only_a_photo_leaves_no_bare_bullet(client: MagicMock) -> None:
    message = await build_post(
        client,
        source=raw.types.RichMessage(
            blocks=[
                raw.types.PageBlockParagraph(text=raw.types.TextPlain(text="Art")),
                raw.types.PageBlockList(
                    items=[
                        raw.types.PageListItemBlocks(
                            blocks=[
                                raw.types.PageBlockPhoto(
                                    photo_id=11,
                                    caption=build_caption(raw.types.TextEmpty()),
                                ),
                            ],
                        ),
                    ],
                ),
            ],
            photos=[build_photo(11)],
            documents=[],
        ),
    )

    items = flattened(
        message,
        layout=Rich.MESSAGES,
        protected=False,
    )

    assert _dumped(items) == [
        {"group": 0, "file": None, "text": "Art", "entities": []},
        {"group": 1, "file": "photo 11", "text": "", "entities": []},
    ]


async def test_a_quote_inside_hidden_details_leaves_only_the_hidden_quote(client: MagicMock) -> None:
    message = await build_post(
        client,
        source=raw.types.RichMessage(
            blocks=[
                raw.types.PageBlockDetails(
                    title=raw.types.TextPlain(text="More"),
                    blocks=[
                        raw.types.PageBlockParagraph(text=raw.types.TextPlain(text="Intro")),
                        raw.types.PageBlockBlockquote(
                            text=raw.types.TextPlain(text="Inner"),
                            caption=raw.types.TextEmpty(),
                        ),
                    ],
                ),
            ],
            photos=[],
            documents=[],
        ),
    )

    items = flattened(
        message,
        layout=Rich.MESSAGES,
        protected=False,
    )

    assert _dumped(items) == [
        {
            "group": 0,
            "file": None,
            "text": "More\nIntro\nInner",
            "entities": ["MessageEntityBold 0+4", "MessageEntityBlockquote 5+11 collapsed"],
        },
    ]


@pytest.mark.parametrize(
    ("items", "text"),
    [
        pytest.param(
            [
                raw.types.PageListOrderedItemText(text=raw.types.TextPlain(text="Boil"), num="1"),
                raw.types.PageListOrderedItemText(text=raw.types.TextPlain(text="Pour"), num="2"),
            ],
            "1. Boil\n2. Pour",
            id="number-only",
        ),
        pytest.param(
            [
                raw.types.PageListOrderedItemText(
                    text=raw.types.TextPlain(text="Boil"),
                    num="c",
                    value=3,
                    type="a",
                ),
            ],
            "c. Boil",
            id="value-and-type",
        ),
    ],
)
async def test_a_numbered_list_item_shows_its_number_with_a_dot(
    client: MagicMock,
    *,
    items: list[raw.base.PageListOrderedItem],
    text: str,
) -> None:
    message = await build_post(
        client,
        source=raw.types.RichMessage(
            blocks=[raw.types.PageBlockOrderedList(items=items)],
            photos=[],
            documents=[],
        ),
    )

    flat = flattened(
        message,
        layout=Rich.MESSAGES,
        protected=False,
    )

    assert _dumped(flat) == [{"group": 0, "file": None, "text": text, "entities": []}]


def _map(caption: str) -> raw.types.PageBlockMap:
    return raw.types.PageBlockMap(
        geo=raw.types.GeoPoint(
            long=30.5,
            lat=50.4,
            access_hash=9,
        ),
        zoom=15,
        w=400,
        h=300,
        caption=build_caption(raw.types.TextPlain(text=caption)),
    )


@pytest.mark.parametrize(
    ("blocks", "sent"),
    [
        pytest.param(
            [
                _map("Directions"),
                raw.types.PageBlockPhoto(
                    photo_id=11,
                    caption=build_caption(raw.types.TextPlain(text="Shop")),
                ),
            ],
            [{"group": 0, "file": "photo 11", "text": "Shop\nDirections\nTour", "entities": []}],
            id="map-and-photo",
        ),
        pytest.param(
            [_map("Directions")],
            [{"group": 0, "file": None, "text": "Directions\nTour", "entities": []}],
            id="map-alone",
        ),
    ],
)
async def test_a_map_inside_a_gallery_keeps_its_caption(
    client: MagicMock,
    *,
    blocks: list[raw.base.PageBlock],
    sent: list[_Sent],
) -> None:
    message = await build_post(
        client,
        source=raw.types.RichMessage(
            blocks=[
                raw.types.PageBlockCollage(
                    items=blocks,
                    caption=build_caption(raw.types.TextPlain(text="Tour")),
                ),
            ],
            photos=[build_photo(11)],
            documents=[],
        ),
    )

    items = flattened(
        message,
        layout=Rich.MESSAGES,
        protected=False,
    )

    assert _dumped(items) == sent
