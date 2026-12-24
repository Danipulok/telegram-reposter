"""The words and patterns a route replaces in a copied post, each formatting kept on the text it covered."""

import copy
import functools
import itertools
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pyrogram import raw, types

    from telegram_reposter.config import Route

__all__ = [
    "Item",
    "rewritten",
]


@dataclass(frozen=True, slots=True)
class Item:
    """One message of a post to send anew: the source's media, and its text and entities after the replacements."""

    media: raw.base.MessageMedia | None
    text: str
    entities: tuple[raw.base.MessageEntity, ...]
    invert_media: bool


@dataclass(frozen=True, slots=True)
class _Edit:
    """A match from `start` to `end` of the text, replaced by `length` characters."""

    start: int
    end: int
    length: int


@dataclass(frozen=True, slots=True)
class _Span:
    """The text an entity covers, from `start` to `end` in characters."""

    entity: raw.base.MessageEntity
    start: int
    end: int


def rewritten(
    route: Route,
    *,
    messages: Sequence[types.Message],
) -> tuple[Item, ...]:
    """`messages` after the replacements of `route`, or nothing when they change no text or the post is protected."""
    if not route.replace_words and not route.replace_patterns:
        return ()

    # `kurigram` keeps the message it parsed from, typed as optional though it sets it on every message it reads.
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/types/messages_and_media/message.py#L1058
    sources: list[raw.types.Message] = [message.raw for message in messages]  # type: ignore[misc]
    # A protected post goes the forwarding way, where Telegram refuses it, never out as a new message.
    #  https://core.telegram.org/method/messages.forwardMessages
    if any(source.noforwards for source in sources):
        return ()

    items = [_rewrite(route, source=source) for source in sources]
    if all(item.text == source.message for item, source in zip(items, sources, strict=True)):
        return ()

    return tuple(items)


def _rewrite(
    route: Route,
    *,
    source: raw.types.Message,
) -> Item:
    text = source.message
    entities: list[raw.base.MessageEntity] = source.entities or []
    points = {unit: point for point, unit in enumerate(_units(text))}
    spans = [
        _Span(
            entity=entity,
            start=points[entity.offset],
            end=points[entity.offset + entity.length],
        )
        for entity in entities
    ]

    # A word is a pattern matching it literally, and a `\` in its replacement stays a `\`.
    words = {re.compile(re.escape(old)): new.replace("\\", "\\\\") for old, new in route.replace_words.items()}

    for pattern, template in itertools.chain(words.items(), route.replace_patterns.items()):
        edits: list[_Edit] = []
        text = pattern.sub(
            functools.partial(
                _expand,
                template=template,
                edits=edits,
            ),
            text,
        )

        # An entity a replacement emptied is dropped at once, so a later match around its place cannot widen it again.
        spans = [
            _Span(
                entity=span.entity,
                start=_moved(
                    span.start,
                    edits=edits,
                    is_end=False,
                ),
                end=_moved(
                    span.end,
                    edits=edits,
                    is_end=True,
                ),
            )
            for span in spans
            if span.start != span.end
        ]

    units = _units(text)
    kept: list[raw.base.MessageEntity] = []
    for span in spans:
        # The last replacement removed all the text the entity covered.
        if span.start == span.end:
            continue

        shifted = copy.copy(span.entity)
        shifted.offset = units[span.start]
        shifted.length = units[span.end] - units[span.start]
        kept.append(shifted)

    return Item(
        media=source.media,
        text=text,
        entities=tuple(kept),
        invert_media=bool(source.invert_media),
    )


def _expand(
    match: re.Match[str],
    *,
    template: str,
    edits: list[_Edit],
) -> str:
    replacement = match.expand(template)
    edit = _Edit(
        start=match.start(),
        end=match.end(),
        length=len(replacement),
    )

    edits.append(edit)
    return replacement


def _moved(
    position: int,
    *,
    edits: Sequence[_Edit],
    is_end: bool,
) -> int:
    """Where an entity's start or end lands once `edits` are made.

    Inside a match, a start goes to the start of the replacement and an end to its end, so an entity a match cuts
    or holds covers the whole replacement, and is empty only when the replacement is.
    """
    shift: int = 0
    for edit in edits:
        if position < edit.start or (is_end and position == edit.start):
            return position + shift

        if position > edit.end or (not is_end and position == edit.end):
            shift += edit.length - (edit.end - edit.start)
            continue

        return edit.start + shift + (edit.length if is_end else 0)

    return position + shift


def _units(text: str) -> list[int]:
    """The UTF-16 offset of each character of `text`, and of its end: Telegram counts entities in UTF-16 units.

    https://core.telegram.org/api/entities#entity-length
    """
    return [0, *itertools.accumulate(len(character.encode("utf-16-le")) // 2 for character in text)]
