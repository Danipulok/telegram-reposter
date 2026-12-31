"""A rich message as ordinary messages, for a route that sends it so: its words formatted, its files as media."""

import dataclasses
import itertools
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from pyrogram import raw, types
from pyrogram.file_id import FileId

from telegram_reposter.config import Rich
from telegram_reposter.formatted import FormattedText
from telegram_reposter.rich import inline
from telegram_reposter.sending import Item

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence

__all__ = [
    "flattened",
]

# Telegram groups at most ten photos and videos into one album.
#  https://core.telegram.org/api/files#albums-grouped-media
_ALBUM_SIZE: Final[int] = 10

# The field each file block keeps its file in.
_FILE_FIELDS: Final[dict[type[types.RichBlock], str]] = {
    types.RichBlockPhoto: "photo",
    types.RichBlockVideo: "video",
    types.RichBlockAnimation: "animation",
    types.RichBlockAudio: "audio",
    types.RichBlockDocument: "document",
    types.RichBlockVoiceNote: "voice_note",
}

_ALBUM_BLOCKS: Final[tuple[type[types.RichBlock], ...]] = (types.RichBlockPhoto, types.RichBlockVideo)

_NOTHING: Final[FormattedText] = FormattedText(text="")

_BOLD: Final[raw.types.MessageEntityBold] = raw.types.MessageEntityBold(
    offset=0,
    length=0,
)

_CODE: Final[raw.types.MessageEntityCode] = raw.types.MessageEntityCode(
    offset=0,
    length=0,
)


@dataclass(frozen=True, slots=True)
class _File:
    """One file of the rich message as a new message sends it, with the words that go under it."""

    media: raw.types.MessageMediaPhoto | raw.types.MessageMediaDocument
    file_id: str
    caption: FormattedText
    in_album: bool


type _GroupType = list[FormattedText | _File]


def flattened(
    message: types.Message,
    *,
    layout: Rich,
    protected: bool,
) -> tuple[Item, ...]:
    """The items of `message`'s rich content as `layout` sends them, one group per new message; a `protected` post's
    files are downloaded and uploaded again."""
    # `kurigram` sets both on every message it reads, though it types them as optional.
    rich_message: types.RichMessage = message.rich_message  # type: ignore[assignment]
    source: raw.types.Message = message.raw  # type: ignore[assignment]

    files = _Files(source.rich_message)  # type: ignore[arg-type]
    groups = _messages(rich_message, files=files) if layout is Rich.MESSAGES else _albums(rich_message, files=files)

    return tuple(
        Item(
            media=None if isinstance(piece, FormattedText) else piece.media,
            text=piece if isinstance(piece, FormattedText) else piece.caption,
            invert_media=False,
            download_from=piece.file_id if protected and isinstance(piece, _File) else None,
            group=index,
        )
        for index, group in enumerate(groups)
        for piece in group
    )


class _Files:
    """The photos and documents of a rich message, found by the id each file block names."""

    def __init__(self, rich_message: raw.types.RichMessage) -> None:
        self._photos = {photo.id: photo for photo in rich_message.photos}
        self._documents = {document.id: document for document in rich_message.documents}

    def find(
        self,
        block: types.RichBlock,
        *,
        caption: FormattedText,
    ) -> _File:
        file_id: str = getattr(block, _FILE_FIELDS[type(block)]).file_id
        media_id = FileId.decode(file_id).media_id
        spoiler = bool(getattr(block, "has_spoiler", False))
        media: raw.types.MessageMediaPhoto | raw.types.MessageMediaDocument = (
            raw.types.MessageMediaPhoto(
                photo=self._photos[media_id],
                spoiler=spoiler,
            )
            if isinstance(block, types.RichBlockPhoto)
            else raw.types.MessageMediaDocument(
                document=self._documents[media_id],
                spoiler=spoiler,
            )
        )

        return _File(
            media=media,
            file_id=file_id,
            caption=caption,
            in_album=isinstance(block, _ALBUM_BLOCKS),
        )


def _messages(
    rich_message: types.RichMessage,
    *,
    files: _Files,
) -> list[_GroupType]:
    """The blocks in reading order: words joined into one message until a file, each file under its own caption, the
    photos and videos of a slideshow or collage as albums, and the files inside any other block after its words."""
    groups: list[_GroupType] = []
    words: list[FormattedText] = []
    for block in rich_message.blocks:
        if type(block) in _FILE_FIELDS:
            groups.extend(_text_group(words))
            groups.append([files.find(block, caption=_caption(block))])
            continue

        if isinstance(block, (types.RichBlockSlideshow, types.RichBlockCollage)):
            gallery = [files.find(child, caption=_caption(child)) for child in _file_blocks(block)]
            if not gallery:
                words.append(_text(block))
                continue

            groups.extend(_text_group(words))
            loose = [_text(child) for child in block.blocks if type(child) not in _FILE_FIELDS]
            gallery[0] = dataclasses.replace(
                gallery[0],
                caption=_lines([gallery[0].caption, *loose, _caption(block)]),
            )

            groups.extend(_file_groups(gallery))
            continue

        words.append(_text(block))
        inner = [files.find(child, caption=_NOTHING) for child in _file_blocks(block)]
        if inner:
            groups.extend(_text_group(words))
            groups.extend(_file_groups(inner))

    groups.extend(_text_group(words))
    return groups


def _albums(
    rich_message: types.RichMessage,
    *,
    files: _Files,
) -> list[_GroupType]:
    """Every photo and video as albums under the whole text, then every other file; a lone other file goes under the
    text itself."""
    text = _paragraphs([_text(block) for block in rich_message.blocks])
    found = [files.find(child, caption=_NOTHING) for block in rich_message.blocks for child in _file_blocks(block)]

    album = [file for file in found if file.in_album]
    others = [file for file in found if not file.in_album]
    alone: list[_GroupType] = [[file] for file in others]
    if not album and len(others) == 1:
        return [[dataclasses.replace(others[0], caption=text)]]

    if not album:
        return [*_text_group([text]), *alone]

    album[0] = dataclasses.replace(
        album[0],
        caption=text,
    )

    return [*_chunks(album), *alone]


def _text_group(words: list[FormattedText]) -> list[_GroupType]:
    """The words gathered so far as one message, emptying `words`; nothing when they hold no text."""
    text = _paragraphs(words)
    words.clear()
    return [[text]] if text.text else []


def _file_groups(found: list[_File]) -> list[_GroupType]:
    """Photos and videos in a row as albums, each other file alone."""
    groups: list[_GroupType] = []
    for in_album, grouped in itertools.groupby(found, key=lambda file: file.in_album):
        run = list(grouped)
        groups.extend(_chunks(run) if in_album else ([file] for file in run))

    return groups


def _chunks(found: list[_File]) -> Generator[_GroupType]:
    for start in range(0, len(found), _ALBUM_SIZE):
        yield list(found[start : start + _ALBUM_SIZE])


def _file_blocks(block: types.RichBlock) -> Generator[types.RichBlock]:
    """`block` when it holds a file, else the file blocks inside it, in reading order."""
    if type(block) in _FILE_FIELDS:
        yield block
        return

    children: Sequence[types.RichBlock] = [
        *(getattr(block, "blocks", None) or []),
        *(getattr(block, "items", None) or []),
    ]

    for child in children:
        yield from _file_blocks(child)


def _text(block: types.RichBlock) -> FormattedText:
    """The words of `block` as an ordinary message shows them; a file block's are its caption."""
    if isinstance(block, types.RichBlockList):
        return _lines([_list_item(item) for item in block.items])

    if isinstance(block, types.RichBlockTable):
        rows = [
            FormattedText.joined(
                [inline(cell.text) for cell in row],
                separator=" | ",
            )
            for row in block.cells
        ]

        return _lines([inline(block.caption), *rows])

    if isinstance(block, types.RichBlockBlockQuotation):
        return _quoted(
            _lines([*(_text(child) for child in block.blocks), inline(block.credit)]),
            collapsed=False,
        )

    if isinstance(block, types.RichBlockDetails):
        hidden = _quoted(
            _lines([_text(child) for child in block.blocks]),
            collapsed=True,
        )

        return _lines([inline(block.summary).covering(_BOLD), hidden])

    if isinstance(block, (types.RichBlockSlideshow, types.RichBlockCollage)):
        return _lines([*(_text(child) for child in block.blocks), _caption(block)])

    return _leaf_text(block)


def _leaf_text(block: types.RichBlock) -> FormattedText:
    """The words of a block that holds no other block."""
    if type(block) in _FILE_FIELDS or isinstance(block, types.RichBlockMap):
        return _caption(block)

    if isinstance(block, types.RichBlockSectionHeading):
        return inline(block.text).covering(_BOLD)

    if isinstance(block, (types.RichBlockPreformatted, types.RichBlockMathematicalExpression)):
        return _code(block)

    if isinstance(block, types.RichBlockButtons):
        return _lines([inline(button) for button in block.buttons])

    if isinstance(block, (types.RichBlockExpandableBlockQuotation, types.RichBlockPullQuotation)):
        return _quoted(
            _lines([inline(block.text), inline(block.credit)]),
            collapsed=isinstance(block, types.RichBlockExpandableBlockQuotation),
        )

    return inline(getattr(block, "text", None))


def _code(block: types.RichBlockPreformatted | types.RichBlockMathematicalExpression) -> FormattedText:
    if isinstance(block, types.RichBlockMathematicalExpression):
        return FormattedText(text=block.expression).covering(_CODE)

    return inline(block.text).covering(
        raw.types.MessageEntityPre(
            offset=0,
            length=0,
            language=block.language or "",
        )
    )


def _list_item(item: types.RichBlockListItem) -> FormattedText:
    body = _lines([_text(child) for child in item.blocks])
    if not body.text.strip():
        return _NOTHING

    # Telegram sends a number without its dot, and `kurigram` adds one only to a number it computes itself:
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/types/messages_and_media/rich_block.py#L619-L622
    #  https://github.com/tdlib/td/blob/9a39f2e94e80979bd874e115c1052b59135afceb/td/telegram/WebPageBlock.cpp#L4177-L4181
    label = f"{item.label}." if item.type is not None and item.value is None else item.label
    mark = ("☑" if item.is_checked else "☐") if item.has_checkbox else label
    return FormattedText.joined(
        [
            FormattedText(text=f"{mark} "),
            body,
        ]
    )


def _caption(block: types.RichBlock) -> FormattedText:
    caption: types.RichBlockCaption | None = getattr(block, "caption", None)
    if caption is None:
        return _NOTHING

    return _lines([inline(caption.text), inline(caption.credit)])


def _quoted(
    text: FormattedText,
    *,
    collapsed: bool,
) -> FormattedText:
    # Telegram keeps only the first of two quotes over the same words, so hidden details holding a quote showed open;
    #  a live send of both orders kept the first. The quote inside gives way to the one around it.
    unquoted = type(text)(
        text=text.text,
        spans=tuple(span for span in text.spans if not isinstance(span.entity, raw.types.MessageEntityBlockquote)),
    )

    return unquoted.covering(
        raw.types.MessageEntityBlockquote(
            offset=0,
            length=0,
            collapsed=collapsed,
        )
    )


def _lines(parts: Sequence[FormattedText]) -> FormattedText:
    return FormattedText.joined(
        [part for part in parts if part.text],
        separator="\n",
    )


def _paragraphs(parts: Sequence[FormattedText]) -> FormattedText:
    return FormattedText.joined(
        [part for part in parts if part.text],
        separator="\n\n",
    )
