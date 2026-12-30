"""Rich messages as `kurigram` hands them over in part, and as `messages.getRichMessage` returns them whole."""

from typing import TYPE_CHECKING, cast

from pyrogram import enums, raw, types

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = [
    "build_fetched_rich_message",
    "build_partial_rich_message",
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
