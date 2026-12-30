import datetime as dt
from unittest.mock import MagicMock

import pyrogram
import pytest
from inline_snapshot import snapshot
from pyrogram import errors, raw, types
from structlog.testing import capture_logs

from telegram_reposter.rich import formatted, whole
from tests.builders.rich import build_fetched_rich_message, build_partial_rich_message, build_rich_text
from tests.builders.tree import build_tree


def _paragraph(text: str | list[str | types.RichText]) -> types.RichBlockParagraph:
    return types.RichBlockParagraph(text=build_rich_text(text))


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
            [(36, 4, "https://src.example/1"), (58, 4, "https://src.example/4")],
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
    client.invoke.return_value = build_fetched_rich_message(["first", "second"])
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
    assert [log["event"] for log in logs] == ["whole.error"]
