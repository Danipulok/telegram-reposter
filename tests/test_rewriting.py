import random
from typing import Any, Final
from unittest.mock import MagicMock

import pytest
from inline_snapshot import snapshot
from pyrogram import enums, raw, types

from telegram_reposter.config import Mode, Rich, Route, Sources
from telegram_reposter.formatted import FormattedText
from telegram_reposter.rewriting import rewritten
from telegram_reposter.sending import Item
from tests.builders.rich import build_caption, build_photo, build_post, build_rich_post
from tests.builders.tree import build_tree

_PHOTO: Final[raw.types.MessageMediaPhoto] = raw.types.MessageMediaPhoto(
    photo=raw.types.Photo(
        id=1,
        access_hash=2,
        file_reference=b"",
        date=0,
        sizes=[],
        dc_id=2,
    ),
)


_BOLD_SIGNATURE: Final[dict[str, Any]] = {"text": "{text}\n\n{signature}", "signatures": ["<b>Mine</b>"]}

_ORIGIN: Final[dict[str, Any]] = {"text": "{author}{text}{origin}"}

_CHANNEL: Final[types.Chat] = types.Chat(
    id=-1001234567890,
    type=enums.ChatType.CHANNEL,
    title="News",
)

_GROUP: Final[types.Chat] = types.Chat(
    id=-1009876543210,
    type=enums.ChatType.SUPERGROUP,
    title="Chat",
)

_ANN: Final[types.User] = types.User(
    id=42,
    first_name="Ann",
    last_name="Lee",
)

# A deleted account has no name.
_DELETED: Final[types.User] = types.User(
    id=43,
    is_deleted=True,
)

_DOCUMENT: Final[raw.types.MessageMediaDocument] = raw.types.MessageMediaDocument(
    document=raw.types.Document(
        id=3,
        access_hash=4,
        file_reference=b"",
        date=0,
        mime_type="application/pdf",
        size=1,
        dc_id=2,
        attributes=[],
    ),
)

_PREVIEW: Final[raw.types.MessageMediaWebPage] = raw.types.MessageMediaWebPage(
    webpage=raw.types.WebPageEmpty(id=5),
)


def _route(
    *,
    words: dict[str, str] | None = None,
    patterns: dict[str, str] | None = None,
    template: dict[str, Any] | None = None,
    rich: Rich = Rich.WHOLE,
) -> Route:
    return Route.model_validate(
        {
            "name": "news",
            "sources": Sources(),
            "targets": (-2001,),
            "mode": Mode.COPY,
            "replace_words": words or {},
            "replace_patterns": patterns or {},
            "template": template,
            "rich": rich,
        },
    )


def _message(
    text: str,
    *,
    entities: list[raw.base.MessageEntity] | None = None,
    media: raw.base.MessageMedia | None = None,
    invert_media: bool = False,
    noforwards: bool = False,
) -> types.Message:
    source = raw.types.Message(
        id=7,
        peer_id=raw.types.PeerChannel(channel_id=1),
        date=0,
        message=text,
        entities=entities,
        media=media,
        invert_media=invert_media,
        noforwards=noforwards,
    )

    return types.Message(
        id=7,
        has_protected_content=noforwards,
        raw=source,
    )


def _posted(
    *,
    chat: types.Chat | None = None,
    from_user: types.User | None = None,
    sender_chat: types.Chat | None = None,
    forward_origin: types.MessageOrigin | None = None,
) -> types.Message:
    """A post saying "Hello", sent in `chat` by `from_user` or as `sender_chat`, or forwarded from `forward_origin`."""
    message = _message("Hello")
    message.chat = chat
    message.from_user = from_user
    message.sender_chat = sender_chat
    message.forward_origin = forward_origin

    return message


def _rich() -> types.Message:
    """A rich message, a post built of blocks such as headings and lists."""
    source = raw.types.Message(
        id=7,
        peer_id=raw.types.PeerChannel(channel_id=1),
        date=0,
        message="Heading",
        rich_message=raw.types.RichMessage(
            blocks=[],
            photos=[],
            documents=[],
        ),
    )

    return types.Message(
        id=7,
        raw=source,
    )


def _covered(item: Item) -> list[str]:
    """Each entity of the item as its type and the text it covers."""
    units = item.text.text.encode("utf-16-le")
    return [
        f"{type(entity).__name__}: {units[2 * entity.offset : 2 * (entity.offset + entity.length)].decode('utf-16-le')}"
        for entity in item.text.entities
    ]


@pytest.mark.parametrize(
    ("route", "text", "entities", "rewritten_text", "covered"),
    [
        pytest.param(
            _route(words={"Source": "Mirror"}),
            "🙂 Source is here",
            [
                raw.types.MessageEntityBold(
                    offset=3,
                    length=6,
                ),
                raw.types.MessageEntityItalic(
                    offset=13,
                    length=4,
                ),
            ],
            "🙂 Mirror is here",
            ["MessageEntityBold: Mirror", "MessageEntityItalic: here"],
            id="word-in-bold-after-an-emoji",
        ),
        pytest.param(
            _route(words={"@src": "@mine"}),
            "🔥 via @src",
            [
                raw.types.MessageEntityBold(
                    offset=0,
                    length=11,
                )
            ],
            "🔥 via @mine",
            ["MessageEntityBold: 🔥 via @mine"],
            id="emoji-inside-bold",
        ),
        pytest.param(
            _route(words={"Source": "Mirror"}),
            "Source",
            [
                raw.types.MessageEntityTextUrl(
                    offset=0,
                    length=6,
                    url="https://site.example",
                )
            ],
            "Mirror",
            ["MessageEntityTextUrl: Mirror"],
            id="word-behind-a-link",
        ),
        pytest.param(
            _route(patterns={r"(?m)^Via: .*$": ""}),
            "Read me\nVia: Channel",
            [
                raw.types.MessageEntityBold(
                    offset=0,
                    length=4,
                ),
                raw.types.MessageEntityTextUrl(
                    offset=13,
                    length=7,
                    url="x",
                ),
            ],
            "Read me\n",
            ["MessageEntityBold: Read"],
            id="pattern-across-a-link-removes-it",
        ),
        pytest.param(
            _route(patterns={r"(\d+)\$": r"$\1"}),
            "cost 5$ now",
            [
                raw.types.MessageEntityItalic(
                    offset=5,
                    length=1,
                )
            ],
            "cost $5 now",
            ["MessageEntityItalic: $5"],
            id="formatting-a-match-cuts-covers-the-replacement",
        ),
        pytest.param(
            _route(words={"long name": "x"}),
            "a long name and more",
            [raw.types.MessageEntityBold(offset=0, length=1), raw.types.MessageEntityBold(offset=16, length=4)],
            "a x and more",
            ["MessageEntityBold: a", "MessageEntityBold: more"],
            id="formatting-after-a-match-shifts",
        ),
        pytest.param(
            _route(words={"a": "xyz"}),
            "a a B",
            [
                raw.types.MessageEntityBold(
                    offset=4,
                    length=1,
                )
            ],
            "xyz xyz B",
            ["MessageEntityBold: B"],
            id="formatting-after-two-matches-shifts-by-both",
        ),
        pytest.param(
            _route(patterns={r"\[": "<<", r"\]": ">>"}),
            "[Source]",
            [
                raw.types.MessageEntityBold(
                    offset=1,
                    length=6,
                )
            ],
            "<<Source>>",
            ["MessageEntityBold: Source"],
            id="formatting-touching-a-match-stays-outside-it",
        ),
        pytest.param(
            _route(
                words={"x": ""},
                patterns={r"Via\s+here": "Fresh"},
            ),
            "Via x here",
            [
                raw.types.MessageEntityBold(
                    offset=4,
                    length=1,
                )
            ],
            "Fresh",
            [],
            id="formatting-a-word-removed-stays-gone-after-later-matches",
        ),
        pytest.param(
            _route(
                words={"cat": "dog"},
                patterns={"dog": "wolf"},
            ),
            "cat",
            [],
            "wolf",
            [],
            id="words-before-patterns",
        ),
        pytest.param(
            _route(patterns={"a": "b", "b": "c"}),
            "a",
            [],
            "c",
            [],
            id="patterns-in-file-order",
        ),
        pytest.param(
            _route(words={"a.b": r"\1"}),
            "a.b axb",
            [],
            r"\1 axb",
            [],
            id="word-and-its-replacement-are-literal",
        ),
    ],
)
def test_a_replaced_part_keeps_the_formatting_around_it(
    *,
    route: Route,
    text: str,
    entities: list[raw.base.MessageEntity],
    rewritten_text: str,
    covered: list[str],
) -> None:
    items = rewritten(
        route,
        messages=[_message(text, entities=entities)],
        chance=random.Random(0),
    )

    assert [item.text.text for item in items] == [rewritten_text]
    assert [_covered(item) for item in items] == [covered]


def test_a_post_the_replacements_do_not_change_is_left_as_it_is() -> None:
    route = _route(words={"Source": "Mirror"})

    items = rewritten(
        route,
        messages=[_message("Nothing to change", media=_PHOTO), _message("")],
        chance=random.Random(0),
    )

    assert items == ()


def _protected_by_its_chat() -> types.Message:
    message = _message("Source", media=_PHOTO)
    message.chat = types.Chat(
        id=-1001234567890,
        type=enums.ChatType.CHANNEL,
        has_protected_content=True,
    )

    return message


@pytest.mark.parametrize(
    "message",
    [
        pytest.param(
            _message(
                "Source",
                media=_PHOTO,
                noforwards=True,
            ),
            id="message",
        ),
        pytest.param(_protected_by_its_chat(), id="chat"),
    ],
)
def test_a_protected_post_is_sent_anew_from_its_download_even_unchanged(message: types.Message) -> None:
    items = rewritten(
        _route(),
        messages=[message],
        chance=random.Random(0),
    )

    assert items == (
        Item(
            media=_PHOTO,
            text=FormattedText(text="Source"),
            invert_media=False,
            download_from=message,
        ),
    )


def test_an_album_one_of_whose_messages_is_protected_downloads_every_file() -> None:
    first = _message("Source", media=_PHOTO)
    second = _message(
        "",
        media=_PHOTO,
        noforwards=True,
    )

    items = rewritten(
        _route(),
        messages=[first, second],
        chance=random.Random(0),
    )

    assert [item.download_from for item in items] == [first, second]


def test_a_protected_post_gets_its_template() -> None:
    items = rewritten(
        _route(template=_BOLD_SIGNATURE),
        messages=[_message("Source", noforwards=True)],
        chance=random.Random(0),
    )

    assert [item.text.text for item in items] == ["Source\n\nMine"]


def test_a_protected_post_that_cannot_be_sent_anew_is_left_to_the_forward() -> None:
    items = rewritten(
        _route(words={"Source": "Mirror"}),
        messages=[
            _message(
                "Source",
                media=raw.types.MessageMediaGeo(
                    geo=raw.types.GeoPoint(
                        long=1.0,
                        lat=2.0,
                        access_hash=3,
                    ),
                ),
                noforwards=True,
            ),
        ],
        chance=random.Random(0),
    )

    assert items == ()


def test_an_album_is_sent_anew_whole_with_its_media_when_one_caption_changes() -> None:
    route = _route(words={"Source": "Mirror"})

    items = rewritten(
        route,
        messages=[
            _message(
                "Source",
                media=_PHOTO,
                invert_media=True,
            ),
            _message("", media=_PHOTO),
        ],
        chance=random.Random(0),
    )

    # A chat that lets posts be forwarded keeps its files where they are, with nothing to download.
    assert [(item.media, item.text.text, item.invert_media, item.download_from) for item in items] == [
        (_PHOTO, "Mirror", True, None),
        (_PHOTO, "", False, None),
    ]


@pytest.mark.parametrize(
    ("template", "message", "templated_text", "covered"),
    [
        pytest.param(
            {"text": "<i>{text}</i>\n\n{signature}", "signatures": ["<b>Mine</b>"]},
            _message(
                "Hello world",
                entities=[
                    raw.types.MessageEntityBold(
                        offset=6,
                        length=5,
                    )
                ],
            ),
            "Hello world\n\nMine",
            ["MessageEntityItalic: Hello world", "MessageEntityBold: world", "MessageEntityBold: Mine"],
            id="formatting-around-the-text-and-in-the-signature",
        ),
        pytest.param(
            _BOLD_SIGNATURE,
            _message("", media=_PHOTO),
            "Mine",
            ["MessageEntityBold: Mine"],
            id="caption-of-only-the-signature-stripped",
        ),
        pytest.param(
            {"text": "{text}\n{signature}", "signatures": ['<a href="https://t.me/mine">Mine</a>']},
            _message("Hello"),
            "Hello\nMine",
            ["MessageEntityTextUrl: Mine"],
            id="link-in-the-signature",
        ),
        pytest.param(
            _BOLD_SIGNATURE,
            _message("Hello", media=_DOCUMENT),
            "Hello\n\nMine",
            ["MessageEntityBold: Mine"],
            id="file",
        ),
        pytest.param(
            _BOLD_SIGNATURE,
            _message("See https://example.com", media=_PREVIEW),
            "See https://example.com\n\nMine",
            ["MessageEntityBold: Mine"],
            id="link-preview",
        ),
        pytest.param(
            _ORIGIN,
            _posted(
                forward_origin=types.MessageOriginChannel(
                    chat=_CHANNEL,
                    message_id=5,
                ),
            ),
            "Hello\n\n↓ from News",
            ["MessageEntityTextUrl: News"],
            id="forwarded-from-a-channel",
        ),
        pytest.param(
            _ORIGIN,
            _posted(
                forward_origin=types.MessageOriginUser(sender_user=_ANN),
            ),
            "Hello\n\n↓ from Ann Lee",
            ["MessageEntityMentionName: Ann Lee"],
            id="forwarded-from-a-user",
        ),
        pytest.param(
            _ORIGIN,
            _posted(
                forward_origin=types.MessageOriginHiddenUser(sender_user_name="Bob"),
            ),
            "Hello\n\n↓ from Bob",
            [],
            id="forwarded-from-a-hidden-user",
        ),
        pytest.param(
            _ORIGIN,
            _posted(
                chat=_GROUP,
                from_user=_ANN,
            ),
            "Ann Lee\nHello",
            ["MessageEntityBold: Ann Lee"],
            id="written-in-a-group",
        ),
        pytest.param(
            _ORIGIN,
            _posted(
                forward_origin=types.MessageOriginChat(sender_chat=_GROUP),
            ),
            "Hello\n\n↓ from Chat",
            [],
            id="forwarded-from-a-group",
        ),
        pytest.param(
            _ORIGIN,
            _posted(
                chat=types.Chat(
                    id=-9876,
                    type=enums.ChatType.GROUP,
                ),
                from_user=_ANN,
            ),
            "Ann Lee\nHello",
            ["MessageEntityBold: Ann Lee"],
            id="written-in-a-basic-group",
        ),
        pytest.param(
            _ORIGIN,
            _posted(
                chat=types.Chat(
                    id=-1009876543211,
                    type=enums.ChatType.FORUM,
                ),
                from_user=_ANN,
            ),
            "Ann Lee\nHello",
            ["MessageEntityBold: Ann Lee"],
            id="written-in-a-group-with-topics",
        ),
        pytest.param(
            _ORIGIN,
            _posted(
                chat=_GROUP,
                sender_chat=_CHANNEL,
            ),
            "News\nHello",
            ["MessageEntityBold: News"],
            id="written-in-a-group-as-a-channel",
        ),
    ],
)
def test_a_template_wraps_the_text_and_fills_what_the_post_names(
    *,
    template: dict[str, Any],
    message: types.Message,
    templated_text: str,
    covered: list[str],
) -> None:
    items = rewritten(
        _route(template=template),
        messages=[message],
        chance=random.Random(0),
    )

    assert [item.text.text for item in items] == [templated_text]
    assert [_covered(item) for item in items] == [covered]


@pytest.mark.parametrize(
    "message",
    [
        pytest.param(_message("Hello"), id="nothing-to-name"),
        pytest.param(
            _posted(
                chat=_CHANNEL,
                from_user=_ANN,
            ),
            id="posted-in-a-channel",
        ),
        pytest.param(
            _posted(
                chat=_GROUP,
                sender_chat=_GROUP,
            ),
            id="written-by-an-anonymous-admin",
        ),
        pytest.param(
            _posted(
                chat=_GROUP,
                from_user=_DELETED,
            ),
            id="written-by-a-deleted-account",
        ),
        pytest.param(
            _posted(
                forward_origin=types.MessageOriginUser(sender_user=_DELETED),
            ),
            id="forwarded-from-a-deleted-account",
        ),
    ],
)
def test_a_post_the_template_adds_nothing_to_is_copied_as_it_is(message: types.Message) -> None:
    items = rewritten(
        _route(template=_ORIGIN),
        messages=[message],
        chance=random.Random(0),
    )

    assert items == ()


def test_the_whitespace_a_template_leaves_around_nothing_is_dropped() -> None:
    items = rewritten(
        _route(template={"text": "{text}\n\n{origin}"}),
        messages=[_message("Hello")],
        chance=random.Random(0),
    )

    assert items == ()


def test_a_line_a_replacement_removes_leaves_no_gap_before_the_signature() -> None:
    (item,) = rewritten(
        _route(
            patterns={r"(?m)^Source: .*$": ""},
            template=_BOLD_SIGNATURE,
        ),
        messages=[_message("Hi\nSource: x")],
        chance=random.Random(0),
    )

    assert item.text.text == "Hi\n\nMine"


def test_a_template_that_only_changes_the_formatting_sends_the_post_anew() -> None:
    (item,) = rewritten(
        _route(template={"text": "<b>{text}</b>"}),
        messages=[_message("Hello")],
        chance=random.Random(0),
    )

    assert _covered(item) == ["MessageEntityBold: Hello"]


def test_a_forward_from_a_channel_links_its_post() -> None:
    message = _posted(
        forward_origin=types.MessageOriginChannel(
            chat=_CHANNEL,
            message_id=5,
        ),
    )

    (item,) = rewritten(
        _route(template=_ORIGIN),
        messages=[message],
        chance=random.Random(0),
    )

    assert item.text.entities == (
        raw.types.MessageEntityTextUrl(
            offset=14,
            length=4,
            url="https://t.me/c/1234567890/5",
        ),
    )


def test_a_forward_from_a_user_mentions_them() -> None:
    message = _posted(
        forward_origin=types.MessageOriginUser(sender_user=_ANN),
    )

    (item,) = rewritten(
        _route(template=_ORIGIN),
        messages=[message],
        chance=random.Random(0),
    )

    assert item.text.entities == (
        raw.types.MessageEntityMentionName(
            offset=14,
            length=7,
            user_id=42,
        ),
    )


def test_each_post_gets_one_of_the_signatures_at_random() -> None:
    route = _route(template={"text": "{text} {signature}", "signatures": ["A", "B"]})
    chance = random.Random(0)

    texts = {
        item.text.text
        for _ in range(20)
        for item in rewritten(
            route,
            messages=[_message("Hello")],
            chance=chance,
        )
    }

    assert texts == {"Hello A", "Hello B"}


def test_an_album_gets_the_template_on_its_caption() -> None:
    items = rewritten(
        _route(template=_BOLD_SIGNATURE),
        messages=[_message("", media=_PHOTO), _message("Hello", media=_PHOTO)],
        chance=random.Random(0),
    )

    assert [item.text.text for item in items] == ["", "Hello\n\nMine"]


def test_an_album_with_no_caption_gets_the_template_on_its_first_item() -> None:
    items = rewritten(
        _route(template=_BOLD_SIGNATURE),
        messages=[_message("", media=_PHOTO), _message("", media=_PHOTO)],
        chance=random.Random(0),
    )

    assert [item.text.text for item in items] == ["Mine", ""]


@pytest.mark.parametrize(
    "message",
    [
        pytest.param(
            _message(
                "Vote",
                media=raw.types.MessageMediaPoll(
                    poll=raw.types.Poll(
                        id=1,
                        question=raw.types.TextWithEntities(
                            text="Which?",
                            entities=[],
                        ),
                        answers=[],
                        hash=0,
                    ),
                    results=raw.types.PollResults(),
                ),
            ),
            id="poll",
        ),
        pytest.param(_rich(), id="rich-message"),
    ],
)
def test_a_post_that_cannot_be_sent_anew_is_copied_without_its_template(message: types.Message) -> None:
    items = rewritten(
        _route(template=_BOLD_SIGNATURE),
        messages=[message],
        chance=random.Random(0),
    )

    assert items == ()


def test_the_replacements_still_apply_where_the_template_cannot() -> None:
    message = _message(
        "Source",
        media=raw.types.MessageMediaGeo(
            geo=raw.types.GeoPoint(
                long=1.0,
                lat=2.0,
                access_hash=3,
            ),
        ),
    )

    items = rewritten(
        _route(
            words={"Source": "Mirror"},
            template=_BOLD_SIGNATURE,
        ),
        messages=[message],
        chance=random.Random(0),
    )

    assert [item.text.text for item in items] == ["Mirror"]


async def test_a_rich_post_sent_as_ordinary_messages_gets_its_replacements_and_template(client: MagicMock) -> None:
    items = rewritten(
        _route(
            words={"Source": "Mirror"},
            template={"text": "{text}\n\nMine"},
            rich=Rich.MESSAGES,
        ),
        messages=[await build_rich_post(client)],
        chance=random.Random(0),
    )

    assert [(item.group, item.text.text) for item in items] == snapshot(
        [
            (
                0,
                """\
About the art
• Mirror
• Join

Mine\
""",
            ),
            (
                1,
                """\
Shed skin
Molting time\
""",
            ),
            (1, ""),
            (2, "Art by Ann"),
        ]
    )


async def test_words_of_a_rich_post_a_pattern_removes_whole_are_not_sent_as_an_empty_message(client: MagicMock) -> None:
    items = rewritten(
        _route(
            patterns={"(?m)^Art by .*": ""},
            rich=Rich.MESSAGES,
        ),
        messages=[await build_rich_post(client)],
        chance=random.Random(0),
    )

    assert [(item.group, item.media is None, item.text.text) for item in items] == snapshot(
        [
            (
                0,
                True,
                """\
About the art
• Source
• Join\
""",
            ),
            (
                1,
                False,
                """\
Shed skin
Molting time\
""",
            ),
            (1, False, ""),
        ]
    )


async def test_paragraphs_between_files_a_replacement_leaves_blank_are_not_sent_and_take_no_template(
    client: MagicMock,
) -> None:
    message = await build_post(
        client,
        source=raw.types.RichMessage(
            blocks=[
                raw.types.PageBlockPhoto(
                    photo_id=11,
                    caption=build_caption(raw.types.TextEmpty()),
                ),
                raw.types.PageBlockParagraph(text=raw.types.TextPlain(text="Ad")),
                raw.types.PageBlockParagraph(text=raw.types.TextPlain(text="Ad")),
                raw.types.PageBlockPhoto(
                    photo_id=12,
                    caption=build_caption(raw.types.TextEmpty()),
                ),
                raw.types.PageBlockParagraph(text=raw.types.TextPlain(text="Bye")),
            ],
            photos=[build_photo(11), build_photo(12)],
            documents=[],
        ),
    )

    items = rewritten(
        _route(
            words={"Ad": ""},
            template={"text": "{text} Mine"},
            rich=Rich.MESSAGES,
        ),
        messages=[message],
        chance=random.Random(0),
    )

    assert [(item.media is None, item.text.text) for item in items] == [(False, ""), (False, ""), (True, "Bye Mine")]


async def test_a_template_goes_under_the_file_when_a_replacement_leaves_no_words(client: MagicMock) -> None:
    message = await build_post(
        client,
        source=raw.types.RichMessage(
            blocks=[
                raw.types.PageBlockParagraph(text=raw.types.TextPlain(text="Ad")),
                raw.types.PageBlockPhoto(
                    photo_id=11,
                    caption=build_caption(raw.types.TextEmpty()),
                ),
            ],
            photos=[build_photo(11)],
            documents=[],
        ),
    )

    items = rewritten(
        _route(
            words={"Ad": ""},
            template={"text": "{text}Mine"},
            rich=Rich.MESSAGES,
        ),
        messages=[message],
        chance=random.Random(0),
    )

    assert [(item.media is None, item.text.text) for item in items] == [(False, "Mine")]


@pytest.mark.parametrize(
    "protected",
    [
        pytest.param(False, id="open"),
        pytest.param(True, id="protected"),
    ],
)
async def test_only_a_protected_rich_post_sent_as_ordinary_messages_downloads_its_files(
    client: MagicMock,
    *,
    protected: bool,
) -> None:
    message = await build_rich_post(client)
    message.has_protected_content = protected

    items = rewritten(
        _route(rich=Rich.MESSAGES),
        messages=[message],
        chance=random.Random(0),
    )

    assert [item.download_from is not None for item in items] == [False, protected, protected, False]


async def test_a_rich_post_whose_every_word_a_pattern_removes_is_still_sent_anew(client: MagicMock) -> None:
    message = await build_post(
        client,
        source=raw.types.RichMessage(
            blocks=[raw.types.PageBlockParagraph(text=raw.types.TextPlain(text="Art by Ann"))],
            photos=[],
            documents=[],
        ),
    )

    items = rewritten(
        _route(
            patterns={"Art by .*": ""},
            rich=Rich.MESSAGES,
        ),
        messages=[message],
        chance=random.Random(0),
    )

    assert [item.text.text for item in items] == [""]


def test_an_ordinary_post_on_a_route_that_flattens_rich_posts_is_rewritten_as_usual() -> None:
    (item,) = rewritten(
        _route(
            words={"Source": "Mirror"},
            rich=Rich.MESSAGES,
        ),
        messages=[_message("Source")],
        chance=random.Random(0),
    )

    assert item.text.text == "Mirror"


async def test_a_rich_post_kept_whole_has_its_words_replaced_inside_its_blocks(client: MagicMock) -> None:
    message = await build_post(
        client,
        source=raw.types.RichMessage(
            blocks=[
                raw.types.PageBlockList(
                    items=[raw.types.PageListItemText(text=raw.types.TextPlain(text="Source notes"))],
                ),
                raw.types.PageBlockParagraph(
                    text=raw.types.TextConcat(
                        texts=[
                            raw.types.TextPlain(text="Read "),
                            raw.types.TextBold(text=raw.types.TextPlain(text="Source")),
                            raw.types.TextPlain(text=" "),
                            raw.types.TextHashtag(text=raw.types.TextPlain(text="#art")),
                        ],
                    ),
                ),
            ],
            photos=[],
            documents=[],
        ),
    )

    (item,) = rewritten(
        _route(words={"Source": "Mirror"}),
        messages=[message],
        chance=random.Random(0),
    )

    # Telegram refuses a hashtag node in a message sent to it, so it goes as its text.
    assert build_tree(item.rich) == build_tree(
        raw.types.RichMessage(
            blocks=[
                raw.types.PageBlockList(
                    items=[raw.types.PageListItemText(text=raw.types.TextPlain(text="Mirror notes"))],
                ),
                raw.types.PageBlockParagraph(
                    text=raw.types.TextConcat(
                        texts=[
                            raw.types.TextPlain(text="Read "),
                            raw.types.TextBold(text=raw.types.TextPlain(text="Mirror")),
                            raw.types.TextPlain(text=" #art"),
                        ],
                    ),
                ),
            ],
            photos=[],
            documents=[],
        )
    )


def _paragraph_post_source(text: str) -> raw.types.RichMessage:
    return raw.types.RichMessage(
        blocks=[raw.types.PageBlockParagraph(text=raw.types.TextPlain(text=text))],
        photos=[],
        documents=[],
    )


async def test_a_template_goes_around_a_rich_post_kept_whole_as_paragraphs(client: MagicMock) -> None:
    message = await build_post(
        client,
        source=_paragraph_post_source("Molting time"),
    )

    (item,) = rewritten(
        _route(template={"text": '<b>New</b> post\n{text}\n\nvia <a href="https://example.com">site</a>'}),
        messages=[message],
        chance=random.Random(0),
    )

    assert build_tree(item.rich) == build_tree(
        raw.types.RichMessage(
            blocks=[
                raw.types.PageBlockParagraph(
                    text=raw.types.TextConcat(
                        texts=[
                            raw.types.TextBold(text=raw.types.TextPlain(text="New")),
                            raw.types.TextPlain(text=" post"),
                        ],
                    ),
                ),
                raw.types.PageBlockParagraph(text=raw.types.TextPlain(text="Molting time")),
                raw.types.PageBlockParagraph(
                    text=raw.types.TextConcat(
                        texts=[
                            raw.types.TextPlain(text="via "),
                            raw.types.TextUrl(
                                text=raw.types.TextPlain(text="site"),
                                url="https://example.com",
                                webpage_id=0,
                            ),
                        ],
                    ),
                ),
            ],
            photos=[],
            documents=[],
        )
    )


async def test_a_template_with_text_twice_puts_the_blocks_twice_and_keeps_the_words_between(client: MagicMock) -> None:
    message = await build_post(
        client,
        source=_paragraph_post_source("Molting time"),
    )

    (item,) = rewritten(
        _route(template={"text": "Before\n{text}\nMiddle\n{text}\nAfter"}),
        messages=[message],
        chance=random.Random(0),
    )

    assert build_tree(item.rich) == build_tree(
        raw.types.RichMessage(
            blocks=[
                raw.types.PageBlockParagraph(text=raw.types.TextPlain(text=words))
                for words in ("Before", "Molting time", "Middle", "Molting time", "After")
            ],
            photos=[],
            documents=[],
        )
    )


async def test_a_rich_post_whose_words_the_route_does_not_find_is_copied_whole(client: MagicMock) -> None:
    message = await build_post(
        client,
        source=_paragraph_post_source("Molting time"),
    )

    items = rewritten(
        _route(words={"Source": "Mirror"}),
        messages=[message],
        chance=random.Random(0),
    )

    assert items == ()


async def test_a_protected_rich_post_goes_the_forwarding_way(client: MagicMock) -> None:
    message = await build_post(
        client,
        source=_paragraph_post_source("Source notes"),
    )

    message.has_protected_content = True

    items = rewritten(
        _route(words={"Source": "Mirror"}),
        messages=[message],
        chance=random.Random(0),
    )

    assert items == ()


@pytest.mark.parametrize(
    "rich",
    [
        pytest.param(Rich.MESSAGES, id="messages"),
        pytest.param(Rich.ALBUMS, id="albums"),
    ],
)
async def test_a_rich_post_with_no_words_and_no_files_is_copied_as_it_is(
    client: MagicMock,
    *,
    rich: Rich,
) -> None:
    message = await build_post(
        client,
        source=raw.types.RichMessage(
            blocks=[raw.types.PageBlockDivider()],
            photos=[],
            documents=[],
        ),
    )

    items = rewritten(
        _route(
            template=_BOLD_SIGNATURE,
            rich=rich,
        ),
        messages=[message],
        chance=random.Random(0),
    )

    assert items == ()
