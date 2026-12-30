"""The words of a rich message's blocks, and the whole message when Telegram sent only its first part."""

import copy
from typing import TYPE_CHECKING, Final

import structlog
from pyrogram import raw, types

from telegram_reposter.formatted import FormattedText
from telegram_reposter.sending import REQUEST_ERRORS

if TYPE_CHECKING:
    import pyrogram

    from telegram_reposter.types import ChatIdType

__all__ = [
    "formatted",
    "whole",
]

_logger = structlog.get_logger(__name__)

# Every block kind keeps its words in some of these fields, in reading order; naming fields, not kinds, also reads
#  a kind a later `kurigram` adds.
_INLINE_FIELDS: Final[frozenset[str]] = frozenset({"summary", "text", "expression", "credit"})
_FIELDS: Final[tuple[str, ...]] = (
    "summary",
    "text",
    "expression",
    "blocks",
    "items",
    "cells",
    "buttons",
    "caption",
    "credit",
)

# A custom emoji keeps its words as `alternative_text`, a formula as `expression`, a button in its `button`, every other
#  kind as `text`.
_WORD_FIELDS: Final[tuple[str, ...]] = ("text", "expression", "alternative_text", "button")

_NOTHING: Final[FormattedText] = FormattedText(text="")


def formatted(rich_message: types.RichMessage) -> FormattedText:
    """The words of every block of `rich_message`, one block a line, each link keeping its address."""
    return _lines([_block(block) for block in rich_message.blocks])


async def whole(
    client: pyrogram.Client,
    *,
    chat_id: ChatIdType,
    message: types.Message,
) -> types.Message:
    """`message` with every block of its rich content, read again when Telegram sent only the first part."""
    rich_message = message.rich_message
    if rich_message is None or not rich_message.is_partial:
        return message

    try:
        answer = await client.invoke(
            raw.functions.messages.GetRichMessage(
                # `resolve_peer` returns `None` only for a `None` id.
                #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/methods/advanced/resolve_peer.py#L119-L120
                peer=await client.resolve_peer(chat_id),  # type: ignore[arg-type]
                id=message.id,
            )
        )

    # The first part still holds most of the words, so the filters read those.
    except REQUEST_ERRORS:
        _logger.exception(
            "whole.error",
            chat_id=chat_id,
            message_id=message.id,
        )

        return message

    # Telegram answers with a list holding the message asked for, its rich message whole; it documents no method page,
    #  so this is what a live read of a 120-paragraph post printed: `full: blocks=120 part=False`.
    [full] = answer.messages  # type: ignore[union-attr]
    complete = copy.copy(message)
    complete.rich_message = await types.RichMessage._parse(  # noqa: SLF001
        client,
        full.rich_message,  # type: ignore[union-attr,arg-type]
        {user.id: user for user in answer.users},  # type: ignore[union-attr]
        {chat.id: chat for chat in answer.chats},  # type: ignore[union-attr]
    )

    return complete


def _block(block: types.RichBlock) -> FormattedText:
    parts: list[FormattedText] = []
    for field in _FIELDS:
        value = getattr(block, field, None)
        if value is None:
            continue

        # A table keeps its title as text, a list when it has several parts; every other kind its caption as a block.
        if (
            field in _INLINE_FIELDS
            or not isinstance(value, (types.RichBlock, list))
            or (field == "caption" and isinstance(value, list))
        ):
            parts.append(_inline(value))
            continue

        parts.extend(_block(child) for child in _flattened(value))

    return _lines(parts)


def _inline(text: types.RichText | str | list[types.RichText] | None) -> FormattedText:
    if text is None:
        return _NOTHING

    if isinstance(text, str):
        return FormattedText(text=text)

    if isinstance(text, list):
        return FormattedText.joined([_inline(part) for part in text])

    if isinstance(text, types.RichTextUrl) and isinstance(text.url, str):
        link = raw.types.MessageEntityTextUrl(
            offset=0,
            length=0,
            url=text.url,
        )

        return _inline(text.text).covering(link)

    words = (getattr(text, field, None) for field in _WORD_FIELDS)
    return _inline(next((word for word in words if word is not None), None))


def _flattened(value: types.RichBlock | list[types.RichBlock] | list[list[types.RichBlock]]) -> list[types.RichBlock]:
    if not isinstance(value, list):
        return [value]

    return [block for item in value for block in _flattened(item)]


def _lines(parts: list[FormattedText]) -> FormattedText:
    return FormattedText.joined(
        [part for part in parts if part.text],
        separator="\n",
    )
