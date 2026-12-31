import datetime as dt
from typing import cast
from unittest.mock import MagicMock

import pyrogram
import pytest
from inline_snapshot import snapshot
from pyrogram import errors, raw, types
from structlog.testing import capture_logs

from telegram_reposter.rich import formatted, inline, whole
from tests.builders.rich import build_fetched_rich_message, build_partial_rich_message, build_post, build_rich_text
from tests.builders.tree import build_tree


def _paragraph(text: str | list[str | types.RichText]) -> types.RichBlockParagraph:
    return types.RichBlockParagraph(text=build_rich_text(text))


def test_the_words_of_a_rich_text_keep_the_formatting_an_ordinary_message_has() -> None:
    text = inline(
        build_rich_text(
            [
                types.RichTextBold(text=types.RichTextItalic(text=build_rich_text("Hot"))),
                " ",
                types.RichTextUnderline(text=build_rich_text("tea")),
                types.RichTextStrikethrough(text=build_rich_text("old")),
                types.RichTextSpoiler(text=build_rich_text("end")),
                types.RichTextCode(text=build_rich_text("x")),
                types.RichTextUrl(
                    text=build_rich_text("site"),
                    url="https://example.com",
                ),
                types.RichTextTextMention(
                    text=build_rich_text("Ann"),
                    user=types.User(id=42),
                ),
                # `kurigram` parses a mention of a user the answer does not carry with no user.
                types.RichTextTextMention(
                    text=build_rich_text("Gone"),
                    user=cast("types.User", None),
                ),
                types.RichTextCustomEmoji(
                    custom_emoji_id="5",
                    alternative_text="🙂",
                ),
                types.RichTextSubscript(text=build_rich_text("2")),
            ]
        )
    )

    assert text.text == snapshot("Hot teaoldendxsiteAnnGone🙂2")
    assert [repr(entity).removeprefix("pyrogram.raw.types.") for entity in text.entities] == snapshot(
        [
            "MessageEntityItalic(offset=0, length=3)",
            "MessageEntityBold(offset=0, length=3)",
            "MessageEntityUnderline(offset=4, length=3)",
            "MessageEntityStrike(offset=7, length=3)",
            "MessageEntitySpoiler(offset=10, length=3)",
            "MessageEntityCode(offset=13, length=1)",
            "MessageEntityTextUrl(offset=14, length=4, url='https://example.com')",
            "MessageEntityMentionName(offset=18, length=3, user_id=42)",
            "MessageEntityCustomEmoji(offset=25, length=2, document_id=5)",
        ]
    )


def test_the_words_of_a_slideshow_and_details_come_out_in_reading_order() -> None:
    rich_message = types.RichMessage(
        blocks=[
            types.RichBlockSlideshow(
                blocks=[
                    types.RichBlockPhoto(
                        photo=types.Photo(
                            file_id="a",
                            file_unique_id="a",
                            width=1,
                            height=1,
                            file_size=1,
                            date=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
                        )
                    )
                ],
                caption=types.RichBlockCaption(text=types.RichTextItalic(text=build_rich_text("Molting time"))),
            ),
            types.RichBlockDetails(
                summary=build_rich_text("About the art:"),
                blocks=[
                    types.RichBlockList(
                        items=[
                            types.RichBlockListItem(
                                label="•",
                                blocks=[
                                    _paragraph(
                                        [
                                            "Source: ",
                                            types.RichTextUrl(
                                                text=build_rich_text("post"),
                                                url="https://src.example/1",
                                            ),
                                        ]
                                    )
                                ],
                            ),
                        ]
                    ),
                ],
            ),
            types.RichBlockTable(
                cells=[
                    [
                        types.RichBlockTableCell(text=build_rich_text("Fandom")),
                        types.RichBlockTableCell(text=build_rich_text("#tag")),
                    ]
                ],
                caption=build_rich_text(
                    [
                        "Tags ",
                        types.RichTextUrl(
                            text=build_rich_text("here"),
                            url="https://src.example/4",
                        ),
                    ],
                ),
            ),
            types.RichBlockButtons(
                buttons=[
                    types.RichMessageButton(
                        text=build_rich_text("Open"),
                        url="https://src.example/2",
                    ),
                    types.RichMessageButton(text=build_rich_text("Gallery")),
                ],
            ),
            _paragraph(
                [
                    "Offer: ",
                    types.RichTextButton(
                        button=types.RichMessageButton(
                            text=build_rich_text("Buy now"),
                            url="https://src.example/3",
                        ),
                    ),
                ]
            ),
            types.RichBlockDivider(),  # type: ignore[no-untyped-call]
            _paragraph(
                [
                    "Math ",
                    types.RichTextMathematicalExpression(expression="x^2"),
                    " ",
                    types.RichTextCustomEmoji(
                        custom_emoji_id="1",
                        alternative_text="🔥",
                    ),
                ]
            ),
            types.RichBlockMathematicalExpression(expression="e=mc^2"),
            types.RichBlockBlockQuotation(
                blocks=[_paragraph("Quote")],
                credit=build_rich_text("Ann"),
            ),
        ]
    )

    text = formatted(rich_message)

    assert (
        text.text,
        [
            (entity.offset, entity.length, entity.url)
            for entity in text.entities
            if isinstance(entity, raw.types.MessageEntityTextUrl)
        ],
    ) == snapshot(
        (
            """\
Molting time
About the art:
Source: post
Fandom
#tag
Tags here
Open
Gallery
Offer: Buy now
Math x^2 🔥
e=mc^2
Quote
Ann\
""",
            [
                (36, 4, "https://src.example/1"),
                (58, 4, "https://src.example/4"),
                (63, 4, "https://src.example/2"),
                (83, 7, "https://src.example/3"),
            ],
        )
    )


@pytest.fixture
def client() -> MagicMock:
    double = MagicMock(spec=pyrogram.Client)
    double.resolve_peer.return_value = raw.types.InputPeerChannel(
        channel_id=1001,
        access_hash=0,
    )

    return double


async def test_a_partial_rich_message_is_read_again_whole(client: MagicMock) -> None:
    fetched = build_fetched_rich_message(["first", "second"])
    client.invoke.return_value = fetched
    partial = build_partial_rich_message(["first"])

    message = await whole(
        client,
        chat_id=-1001,
        message=partial,
    )

    assert client.invoke.await_args is not None
    assert build_tree(client.invoke.await_args.args[0]) == build_tree(
        raw.functions.messages.GetRichMessage(
            peer=raw.types.InputPeerChannel(
                channel_id=1001,
                access_hash=0,
            ),
            id=9,
        )
    )

    assert message.rich_message is not None
    assert formatted(message.rich_message).text == "first\nsecond"

    # The post read is the same object every route gets.
    assert partial.rich_message is not None
    assert formatted(partial.rich_message).text == "first"

    # A rich message sent as ordinary messages takes its files from the raw message.
    assert message.raw is fetched.messages[0]


async def test_a_complete_rich_message_is_not_read_again(client: MagicMock) -> None:
    message = types.Message(
        id=9,
        chat=types.Chat(id=-1001),
        rich_message=types.RichMessage(blocks=[_paragraph("only")]),
    )

    assert (
        await whole(
            client,
            chat_id=-1001,
            message=message,
        )
        is message
    )

    client.invoke.assert_not_awaited()


async def test_a_partial_rich_message_that_cannot_be_read_again_keeps_its_first_part(client: MagicMock) -> None:
    client.invoke.side_effect = errors.ChannelPrivate()
    partial = build_partial_rich_message(["first"])

    with capture_logs() as logs:
        message = await whole(
            client,
            chat_id=-1001,
            message=partial,
        )

    assert message is partial
    assert [log["event"] for log in logs] == ["_fetched.error"]


@pytest.mark.parametrize(
    "messages",
    [
        pytest.param([], id="no-message"),
        pytest.param([raw.types.MessageEmpty(id=9)], id="deleted"),
        pytest.param(
            [
                raw.types.Message(
                    id=9,
                    peer_id=raw.types.PeerChannel(channel_id=1001),
                    date=0,
                    message="",
                )
            ],
            id="no-rich-message",
        ),
    ],
)
async def test_a_partial_rich_message_read_again_as_nothing_rich_keeps_its_first_part(
    client: MagicMock,
    *,
    messages: list[raw.base.Message],
) -> None:
    client.invoke.return_value = raw.types.messages.Messages(
        messages=messages,
        topics=[],
        chats=[],
        users=[],
    )

    partial = build_partial_rich_message(["first"])

    with capture_logs() as logs:
        message = await whole(
            client,
            chat_id=-1001,
            message=partial,
        )

    assert message is partial
    assert [log["event"] for log in logs] == ["_fetched.error"]


async def test_a_mention_inside_a_block_names_the_user_the_raw_block_names(client: MagicMock) -> None:
    def mention(
        words: str,
        *,
        user_id: int,
    ) -> raw.types.TextMentionName:
        return raw.types.TextMentionName(
            text=raw.types.TextPlain(text=words),
            user_id=user_id,
        )

    post = await build_post(
        client,
        source=raw.types.RichMessage(
            blocks=[
                raw.types.PageBlockDetails(
                    blocks=[
                        raw.types.PageBlockParagraph(
                            text=raw.types.TextConcat(
                                texts=[
                                    mention("Bob", user_id=43),
                                    raw.types.TextPlain(text=" and "),
                                    mention("Ann", user_id=42),
                                ],
                            ),
                        ),
                    ],
                    title=mention("Ann", user_id=42),
                ),
                raw.types.PageBlockTable(
                    title=raw.types.TextEmpty(),
                    rows=[
                        raw.types.PageTableRow(
                            cells=[
                                raw.types.PageTableCell(
                                    text=raw.types.TextConcat(
                                        texts=[raw.types.TextConcat(texts=[mention("Eve", user_id=46)])],
                                    ),
                                ),
                            ],
                        ),
                    ],
                ),
                # Two users sharing these words cannot be told apart, so both stay plain words.
                raw.types.PageBlockParagraph(
                    text=raw.types.TextConcat(texts=[mention("Max", user_id=44), mention("Max", user_id=45)]),
                ),
            ],
            photos=[],
            documents=[],
        ),
    )

    message = await whole(
        client,
        chat_id=-1001,
        message=post,
    )

    assert message.rich_message is not None

    text = formatted(message.rich_message)

    assert [
        (text.text[entity.offset : entity.offset + entity.length], entity.user_id)
        for entity in text.entities
        if isinstance(entity, raw.types.MessageEntityMentionName)
    ] == [("Ann", 42), ("Bob", 43), ("Ann", 42), ("Eve", 46)]

    assert post.rich_message is not message.rich_message
