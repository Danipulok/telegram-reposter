"""Which posts a route leaves out: by hashtag, text pattern or link address, or every post no `only_patterns` takes."""

import re
from typing import TYPE_CHECKING, Final

from pyrogram import enums, raw

from telegram_reposter.rich import formatted

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pyrogram import types

    from telegram_reposter.config import Route

__all__ = [
    "refusal",
]

_HASHTAG: Final[re.Pattern[str]] = re.compile(r"(?<![\w/])#(\w+)")


def refusal(
    route: Route,
    *,
    messages: Sequence[types.Message],
) -> str | None:
    """The rule of `route` that leaves out the post made of `messages`, or `None` when the route takes it."""
    text = "\n".join(body for message in messages if (body := _body(message)))

    tags = {tag.casefold() for tag in _HASHTAG.findall(text)}
    if matched := sorted(tags & route.skip_tags):
        return f"skip_tags #{matched[0]}"

    for pattern in route.skip_patterns:
        if pattern.search(text):
            return f"skip_patterns {pattern.pattern}"

    addresses = [address for message in messages for address in _link_addresses(message)]
    for pattern in route.skip_link_patterns:
        if any(pattern.search(address) for address in addresses):
            return f"skip_link_patterns {pattern.pattern}"

    if route.only_patterns and not any(pattern.search(text) for pattern in route.only_patterns):
        return "only_patterns"

    return None


def _body(message: types.Message) -> str:
    if message.rich_message is not None:
        return formatted(message.rich_message).text

    return message.text or message.caption or ""


def _link_addresses(message: types.Message) -> list[str]:
    if message.rich_message is not None:
        return [
            entity.url
            for entity in formatted(message.rich_message).entities
            if isinstance(entity, raw.types.MessageEntityTextUrl)
        ]

    # `kurigram` hands the text over as a `Str`, which slices in the UTF-16 units Telegram counts entities in.
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/types/messages_and_media/message.py#L56-L65
    text: str = message.text or message.caption or ""

    addresses: list[str] = []
    for entity in message.entities or message.caption_entities or []:
        if entity.type is enums.MessageEntityType.TEXT_LINK and entity.url:
            addresses.append(entity.url)

        if entity.type is enums.MessageEntityType.URL:
            addresses.append(text[entity.offset : entity.offset + entity.length])

    return addresses
