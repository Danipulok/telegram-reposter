"""Rich messages as `kurigram` hands them over in part, and as `messages.getRichMessage` returns them whole."""

from typing import TYPE_CHECKING, cast

from pyrogram import enums, raw, types

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pyrogram

__all__ = [
    "build_caption",
    "build_every_block_post",
    "build_fetched_rich_message",
    "build_file_post",
    "build_lone_file_post",
    "build_partial_rich_message",
    "build_photo",
    "build_post",
    "build_rich_post",
    "build_rich_text",
]


def build_rich_text(text: str | types.RichText | list[str | types.RichText]) -> types.RichText:
    """`text` as `kurigram` parses it: plain text a `str`, several parts a list, though it annotates `RichText`."""
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/types/messages_and_media/rich_text.py#L102-L106
    return cast("types.RichText", text)


def build_partial_rich_message(
    texts: Sequence[str],
    *,
    chat_id: int = -1001,
    message_id: int = 9,
) -> types.Message:
    """A post of `chat_id` whose rich content arrived in part: one paragraph per item of `texts`."""
    return types.Message(
        id=message_id,
        chat=types.Chat(
            id=chat_id,
            type=enums.ChatType.CHANNEL,
        ),
        rich_message=types.RichMessage(
            blocks=[types.RichBlockParagraph(text=build_rich_text(text)) for text in texts],
            is_partial=True,
        ),
    )


def build_fetched_rich_message(
    texts: Sequence[str],
    *,
    message_id: int = 9,
) -> raw.types.messages.Messages:
    """The answer of `messages.getRichMessage`: the post whole, one paragraph per item of `texts`."""
    message = raw.types.Message(
        id=message_id,
        peer_id=raw.types.PeerChannel(channel_id=1001),
        date=0,
        message="",
        rich_message=raw.types.RichMessage(
            blocks=[raw.types.PageBlockParagraph(text=raw.types.TextPlain(text=text)) for text in texts],
            photos=[],
            documents=[],
        ),
    )

    return raw.types.messages.Messages(
        messages=[message],
        topics=[],
        chats=[],
        users=[],
    )


def build_photo(photo_id: int) -> raw.types.Photo:
    return raw.types.Photo(
        id=photo_id,
        access_hash=photo_id * 10,
        file_reference=b"ref",
        date=0,
        sizes=[
            raw.types.PhotoSize(
                type="x",
                w=1,
                h=1,
                size=1,
            ),
        ],
        dc_id=2,
    )


def _document(document_id: int) -> raw.types.Document:
    return raw.types.Document(
        id=document_id,
        access_hash=document_id * 10,
        file_reference=b"ref",
        date=0,
        mime_type="application/pdf",
        size=1,
        dc_id=2,
        attributes=[raw.types.DocumentAttributeFilename(file_name="notes.pdf")],
    )


def build_caption(
    text: raw.base.RichText,
    *,
    credit: raw.base.RichText | None = None,
) -> raw.types.PageCaption:
    return raw.types.PageCaption(
        text=text,
        credit=credit or raw.types.TextEmpty(),
    )


async def build_post(
    client: pyrogram.Client,
    *,
    source: raw.types.RichMessage,
) -> types.Message:
    """A channel's post whose rich content is `source`, parsed as `kurigram` parses it."""
    message = raw.types.Message(
        id=9,
        peer_id=raw.types.PeerChannel(channel_id=1001),
        date=0,
        message="",
        rich_message=source,
    )

    return types.Message(
        id=9,
        chat=types.Chat(
            id=-1001,
            type=enums.ChatType.CHANNEL,
        ),
        rich_message=await types.RichMessage._parse(client, source, {}, {}),  # noqa: SLF001
        raw=message,
    )


async def build_every_block_post(client: pyrogram.Client) -> types.Message:
    """A post of every kind of block an ordinary message can show in some way, a video under a spoiler, a slideshow
    inside hidden details, and eleven photos in a collage."""
    plain = raw.types.TextPlain
    collage = list(range(31, 42))
    source = raw.types.RichMessage(
        blocks=[
            raw.types.PageBlockHeading1(text=plain(text="News")),
            raw.types.PageBlockPreformatted(
                text=plain(text="x = 1"),
                language="python",
            ),
            raw.types.PageBlockMath(source="a^2"),
            raw.types.PageBlockBlockquote(
                text=plain(text="Hidden"),
                caption=plain(text="Ann"),
                collapsed=True,
            ),
            raw.types.PageBlockPullquote(
                text=plain(text="Loud"),
                caption=raw.types.TextEmpty(),
            ),
            raw.types.PageBlockTable(
                title=plain(text="Prices"),
                rows=[
                    raw.types.PageTableRow(
                        cells=[
                            raw.types.PageTableCell(text=plain(text="Tea")),
                            raw.types.PageTableCell(text=plain(text="2")),
                        ],
                    ),
                ],
            ),
            raw.types.PageBlockList(
                items=[
                    raw.types.PageListItemBlocks(
                        blocks=[raw.types.PageBlockParagraph(text=plain(text="Read"))],
                        checkbox=True,
                        checked=True,
                    ),
                    raw.types.PageListItemBlocks(
                        blocks=[raw.types.PageBlockParagraph(text=plain(text="Write"))],
                        checkbox=True,
                    ),
                ],
            ),
            raw.types.PageBlockBlockquoteBlocks(
                blocks=[
                    raw.types.PageBlockParagraph(text=plain(text="Quoted")),
                    raw.types.PageBlockPhoto(
                        photo_id=13,
                        caption=build_caption(raw.types.TextEmpty()),
                    ),
                ],
                caption=plain(text="Bob"),
            ),
            raw.types.PageBlockPhoto(
                photo_id=14,
                caption=build_caption(plain(text="Secret")),
                spoiler=True,
            ),
            raw.types.PageBlockDocument(
                document_id=21,
                caption=build_caption(plain(text="Notes")),
            ),
            raw.types.PageBlockMap(
                geo=raw.types.GeoPoint(
                    long=1.0,
                    lat=2.0,
                    access_hash=3,
                ),
                zoom=1,
                w=1,
                h=1,
                caption=build_caption(plain(text="Here")),
            ),
            raw.types.PageBlockVideo(
                video_id=25,
                caption=build_caption(plain(text="Clip")),
                spoiler=True,
            ),
            raw.types.PageBlockDetails(
                blocks=[
                    raw.types.PageBlockSlideshow(
                        items=[
                            raw.types.PageBlockPhoto(
                                photo_id=42,
                                caption=build_caption(plain(text="Inside")),
                            ),
                        ],
                        caption=build_caption(plain(text="Show")),
                    ),
                ],
                title=plain(text="More"),
            ),
            raw.types.PageBlockCollage(
                items=[
                    raw.types.PageBlockPhoto(
                        photo_id=photo_id,
                        caption=build_caption(raw.types.TextEmpty()),
                    )
                    for photo_id in collage
                ],
                caption=build_caption(raw.types.TextEmpty()),
            ),
        ],
        photos=[build_photo(photo_id) for photo_id in [13, 14, 42, *collage]],
        documents=[
            _document(21),
            raw.types.Document(
                id=25,
                access_hash=250,
                file_reference=b"ref",
                date=0,
                mime_type="video/mp4",
                size=1,
                dc_id=2,
                attributes=[
                    raw.types.DocumentAttributeVideo(
                        duration=1,
                        w=1,
                        h=1,
                    ),
                ],
            ),
        ],
    )

    return await build_post(
        client,
        source=source,
    )


async def build_file_post(client: pyrogram.Client) -> types.Message:
    """A post of a list item holding two files, then a third file with a credited caption, and no photo or video."""
    plain = raw.types.TextPlain
    source = raw.types.RichMessage(
        blocks=[
            raw.types.PageBlockParagraph(text=plain(text="Files")),
            raw.types.PageBlockList(
                items=[
                    raw.types.PageListItemBlocks(
                        blocks=[
                            raw.types.PageBlockParagraph(text=plain(text="Plan")),
                            raw.types.PageBlockDocument(
                                document_id=22,
                                caption=build_caption(raw.types.TextEmpty()),
                            ),
                            raw.types.PageBlockDocument(
                                document_id=24,
                                caption=build_caption(raw.types.TextEmpty()),
                            ),
                        ],
                    ),
                ],
            ),
            raw.types.PageBlockDocument(
                document_id=23,
                caption=build_caption(
                    plain(text="Data"),
                    credit=plain(text="Ann"),
                ),
            ),
        ],
        photos=[],
        documents=[_document(22), _document(23), _document(24)],
    )

    return await build_post(
        client,
        source=source,
    )


async def build_rich_post(client: pyrogram.Client) -> types.Message:
    """A post of a details block over a list, a slideshow of two photos with a caption, the first with its own, and a
    paragraph."""
    source = raw.types.RichMessage(
        blocks=[
            raw.types.PageBlockDetails(
                blocks=[
                    raw.types.PageBlockList(
                        items=[
                            raw.types.PageListItemText(text=raw.types.TextPlain(text="Source")),
                            raw.types.PageListItemText(
                                text=raw.types.TextBold(text=raw.types.TextPlain(text="Join")),
                            ),
                        ],
                    ),
                ],
                title=raw.types.TextPlain(text="About the art"),
            ),
            raw.types.PageBlockSlideshow(
                items=[
                    raw.types.PageBlockPhoto(
                        photo_id=11,
                        caption=build_caption(raw.types.TextPlain(text="Shed skin")),
                    ),
                    raw.types.PageBlockPhoto(
                        photo_id=12,
                        caption=build_caption(raw.types.TextEmpty()),
                    ),
                ],
                caption=build_caption(raw.types.TextItalic(text=raw.types.TextPlain(text="Molting time"))),
            ),
            raw.types.PageBlockParagraph(text=raw.types.TextPlain(text="Art by Ann")),
        ],
        photos=[build_photo(11), build_photo(12)],
        documents=[],
    )

    return await build_post(
        client,
        source=source,
    )


async def build_lone_file_post(client: pyrogram.Client) -> types.Message:
    """A post of a paragraph and one document, with no photo or video."""
    source = raw.types.RichMessage(
        blocks=[
            raw.types.PageBlockParagraph(text=raw.types.TextPlain(text="Notes")),
            raw.types.PageBlockDocument(
                document_id=25,
                caption=build_caption(raw.types.TextPlain(text="Plan")),
            ),
        ],
        photos=[],
        documents=[_document(25)],
    )

    return await build_post(
        client,
        source=source,
    )
