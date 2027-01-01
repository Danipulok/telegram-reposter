"""The words of a rich message's blocks, and the message read whole, each mention inside it naming its user."""

import copy
from typing import TYPE_CHECKING, Final, Protocol

import structlog
from pyrogram import raw, types
from pyrogram.types.object import Object

from telegram_reposter.blocks import mention_users
from telegram_reposter.formatted import FormattedText
from telegram_reposter.sending import REQUEST_ERRORS

if TYPE_CHECKING:
    from collections.abc import Generator

    import pyrogram

    from telegram_reposter.types import ChatIdType

__all__ = [
    "formatted",
    "inline",
    "whole",
]

_logger = structlog.get_logger(__name__)

type _FieldValueType = Object | list[_FieldValueType] | None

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


class _Style(Protocol):
    def __call__(
        self,
        *,
        offset: int,
        length: int,
    ) -> raw.base.MessageEntity: ...


# The styles an ordinary message also has, each as the entity Telegram covers its words with.
_STYLES: Final[dict[type[types.RichText], _Style]] = {
    types.RichTextBold: raw.types.MessageEntityBold,
    types.RichTextItalic: raw.types.MessageEntityItalic,
    types.RichTextUnderline: raw.types.MessageEntityUnderline,
    types.RichTextStrikethrough: raw.types.MessageEntityStrike,
    types.RichTextSpoiler: raw.types.MessageEntitySpoiler,
    types.RichTextCode: raw.types.MessageEntityCode,
}


def formatted(rich_message: types.RichMessage) -> FormattedText:
    """The words of every block of `rich_message`, one block a line, each link keeping its address."""
    return _lines([_block(block) for block in rich_message.blocks])


async def whole(
    client: pyrogram.Client,
    *,
    chat_id: ChatIdType,
    message: types.Message,
) -> types.Message:
    """`message` with every block of its rich content, read again when Telegram sent only the first part, and each
    mention by name inside the blocks naming its user."""
    rich_message = message.rich_message
    if rich_message is None:
        return message

    complete = (
        await _fetched(
            client,
            chat_id=chat_id,
            message=message,
        )
        if rich_message.is_partial
        else message
    )

    return await _named(
        client,
        message=complete,
    )


async def _fetched(
    client: pyrogram.Client,
    *,
    chat_id: ChatIdType,
    message: types.Message,
) -> types.Message:
    log = _logger.bind(
        chat_id=chat_id,
        message_id=message.id,
    )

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
        log.exception("_fetched.error")

        return message

    # Telegram answers with a list holding the message asked for, its rich message whole; it documents no method page,
    #  so this is what a live read of a 120-paragraph post printed: `full: blocks=120 part=False`.
    match answer.messages:  # type: ignore[union-attr]
        case [raw.types.Message(rich_message=raw.types.RichMessage() as source) as full]:
            complete = copy.copy(message)
            complete.raw = full
            complete.rich_message = await types.RichMessage._parse(  # noqa: SLF001
                client,
                source,
                {user.id: user for user in answer.users},  # type: ignore[union-attr]
                {chat.id: chat for chat in answer.chats},  # type: ignore[union-attr]
            )

            return complete

    log.error("_fetched.error")

    return message


async def _named(
    client: pyrogram.Client,
    *,
    message: types.Message,
) -> types.Message:
    # `kurigram` parses the text of a block without the message's users, so a mention inside one names no user.
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/types/messages_and_media/rich_block.py#L127
    source = getattr(message.raw, "rich_message", None)
    if not isinstance(source, raw.types.RichMessage):
        return message

    users = mention_users(source)
    if not users:
        return message

    rich_message = await types.RichMessage._parse(client, source, {}, {})  # noqa: SLF001
    for mention in _mentions(rich_message):
        user_id = users.get(inline(mention.text).text)
        if user_id is not None:
            mention.user = types.User(id=user_id)

    named = copy.copy(message)
    named.rich_message = rich_message
    return named


def _mentions(node: Object) -> Generator[types.RichTextTextMention]:
    if isinstance(node, types.RichTextTextMention):
        yield node

    for value in vars(node).values():
        yield from _nested_mentions(value)


# A table's cells are a list of rows, each row a plain list.
def _nested_mentions(value: _FieldValueType) -> Generator[types.RichTextTextMention]:
    if isinstance(value, list):
        for child in value:
            yield from _nested_mentions(child)

        return

    if isinstance(value, Object):
        yield from _mentions(value)


def _block(block: types.RichBlock | types.RichMessageButton) -> FormattedText:
    if isinstance(block, types.RichMessageButton):
        return inline(block)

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
            parts.append(inline(value))
            continue

        parts.extend(_block(child) for child in _flattened(value))

    return _lines(parts)


def inline(text: types.RichText | types.RichMessageButton | str | list[types.RichText] | None) -> FormattedText:
    """The words of `text` with the formatting an ordinary message also has: styles, links, mentions, custom emoji."""
    if text is None:
        return _NOTHING

    if isinstance(text, str):
        return FormattedText(text=text)

    if isinstance(text, list):
        return FormattedText.joined([inline(part) for part in text])

    words = (getattr(text, field, None) for field in _WORD_FIELDS)
    inner = inline(next((word for word in words if word is not None), None))
    entity = _entity(text)
    return inner if entity is None else inner.covering(entity)


def _link(url: str | None) -> raw.types.MessageEntityTextUrl | None:
    if url is None:
        return None

    return raw.types.MessageEntityTextUrl(
        offset=0,
        length=0,
        url=url,
    )


def _entity(text: types.RichText | types.RichMessageButton) -> raw.base.MessageEntity | None:
    if isinstance(text, types.RichMessageButton):
        return _link(text.url)

    # A link Telegram found in the text carries its words as the address, styled ones as a node:
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/types/messages_and_media/rich_text.py#L189-L193
    if isinstance(text, types.RichTextUrl) and text.url is not None:
        return _link(text.url if isinstance(text.url, str) else inline(text.url).text)

    if isinstance(text, types.RichTextTextMention) and text.user is not None:
        return raw.types.MessageEntityMentionName(
            offset=0,
            length=0,
            user_id=text.user.id,
        )

    if isinstance(text, types.RichTextCustomEmoji):
        return raw.types.MessageEntityCustomEmoji(
            offset=0,
            length=0,
            document_id=int(text.custom_emoji_id),
        )

    style = _STYLES.get(type(text))
    if style is None:
        return None

    return style(
        offset=0,
        length=0,
    )


def _flattened(value: types.RichBlock | list[types.RichBlock] | list[list[types.RichBlock]]) -> list[types.RichBlock]:
    if not isinstance(value, list):
        return [value]

    return [block for item in value for block in _flattened(item)]


def _lines(parts: list[FormattedText]) -> FormattedText:
    return FormattedText.joined(
        [part for part in parts if part.text],
        separator="\n",
    )
