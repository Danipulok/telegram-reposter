"""A rich message's own blocks with a route's words replaced, to send again as a rich message."""

import copy
import dataclasses
from typing import TYPE_CHECKING, Final, Protocol, cast

from pyrogram import raw
from pyrogram.raw.core import TLObject

from telegram_reposter.formatted import FormattedText

if TYPE_CHECKING:
    from collections.abc import Sequence

    from telegram_reposter.formatted import Span

__all__ = [
    "Rewording",
    "mention_users",
    "mentioned",
    "reworded",
    "sendable",
    "words",
]

# `TLObject` takes the answer type of a request; a node of a message answers nothing.
type _NodeType = TLObject[None]

# A node holding no words of the text, such as an inline image, stands in the text as this one character.
_STAND_IN: Final[str] = "\ufffc"

_NOTHING: Final[FormattedText] = FormattedText(text="")


class _Style(Protocol):
    def __call__(self, *, text: raw.base.RichText) -> raw.base.RichText: ...


# The formatting a template can have, each as the node a rich message writes it with.
_STYLES: Final[dict[type[raw.base.MessageEntity], _Style]] = {
    raw.types.MessageEntityBold: raw.types.TextBold,
    raw.types.MessageEntityItalic: raw.types.TextItalic,
    raw.types.MessageEntityUnderline: raw.types.TextUnderline,
    raw.types.MessageEntityStrike: raw.types.TextStrike,
    raw.types.MessageEntitySpoiler: raw.types.TextSpoiler,
    raw.types.MessageEntityCode: raw.types.TextFixed,
    raw.types.MessageEntityPre: raw.types.TextFixed,
}


class Rewording(Protocol):
    def __call__(self, text: FormattedText, /) -> FormattedText: ...


class _Node(raw.types.MessageEntityUnknown):
    """A node of the source riding on the text it covers, so a replacement moves it as it moves any formatting."""

    __slots__ = ("_node",)

    def __init__(self, node: raw.base.RichText) -> None:
        super().__init__(
            offset=0,
            length=0,
        )

        self._node = node

    @property
    def node(self) -> raw.base.RichText:
        return self._node


def reworded(
    rich_message: raw.types.RichMessage,
    *,
    rewording: Rewording,
    frames: Sequence[FormattedText] = (_NOTHING, _NOTHING),
) -> raw.types.RichMessage | None:
    """`rich_message` with `rewording` applied to the words of each block, its blocks put between each two of `frames`,
    and each of `frames` with words as a paragraph; `None` when that changes no words and adds nothing."""
    blocks = copy.deepcopy(rich_message.blocks)
    changed = _reworded_blocks(blocks, rewording=rewording)

    first, *rest = frames
    framed = _framed(first)
    for frame in rest:
        framed.extend((*blocks, *_framed(frame)))

    if not changed and framed == blocks:
        return None

    result = copy.copy(rich_message)
    result.blocks = framed
    return result


def _framed(frame: FormattedText) -> list[raw.base.PageBlock]:
    return [raw.types.PageBlockParagraph(text=_written(frame))] if frame.text else []


def sendable(blocks: Sequence[raw.base.PageBlock]) -> list[raw.base.PageBlock]:
    """`blocks` as a new message takes them: each map inside them given as the point it shows."""
    return [cast("raw.base.PageBlock", _sendable(block)) for block in blocks]


def _sendable(node: _NodeType) -> _NodeType:
    # A live send of a map read from a message was refused with `RICH_MESSAGE_BLOCK_INVALID`, the same map given as
    #  `InputPageBlockMap` was sent.
    if isinstance(node, raw.types.PageBlockMap) and isinstance(node.geo, raw.types.GeoPoint):
        return raw.types.InputPageBlockMap(
            geo=raw.types.InputGeoPoint(
                lat=node.geo.lat,
                long=node.geo.long,
                accuracy_radius=node.geo.accuracy_radius,
            ),
            zoom=node.zoom,
            w=node.w,
            h=node.h,
            caption=node.caption,
        )

    result = copy.copy(node)
    for slot in node.__slots__:
        value = getattr(node, slot)
        if isinstance(value, list):
            setattr(result, slot, [_sendable(item) if isinstance(item, TLObject) else item for item in value])

    return result


def mentioned(rich_message: raw.types.RichMessage) -> list[int]:
    """The id of each user a node of `rich_message` mentions by name, once each, in reading order."""
    found: list[int] = []
    for mention in _mentions(rich_message):
        if mention.user_id not in found:
            found.append(mention.user_id)

    return found


def mention_users(rich_message: raw.types.RichMessage) -> dict[str, int]:
    """The user each mention by name in `rich_message` names, by its words; words two users share are left out."""
    users: dict[str, set[int]] = {}
    for mention in _mentions(rich_message):
        users.setdefault(_read(mention.text).text, set()).add(mention.user_id)

    return {words: min(ids) for words, ids in users.items() if len(ids) == 1}


def _mentions(rich_message: raw.types.RichMessage) -> list[raw.types.TextMentionName]:
    found: list[raw.types.TextMentionName] = []
    stack: list[_NodeType] = list(reversed(rich_message.blocks))
    while stack:
        node = stack.pop()
        if isinstance(node, raw.types.TextMentionName):
            found.append(node)

        stack.extend(reversed(_children(node)))

    return found


def words(rich_message: raw.types.RichMessage) -> FormattedText:
    """The words of every field of `rich_message`, one a line, as `explain` shows them."""
    lines: list[str] = []
    stack: list[_NodeType] = list(reversed(rich_message.blocks))
    while stack:
        node = stack.pop()
        if isinstance(node, raw.base.RichText):
            lines.append(_read(node).text.replace(_STAND_IN, ""))
            continue

        children = _children(node)
        texts = [child for child in children if isinstance(child, raw.base.RichText)]
        others = [child for child in children if not isinstance(child, raw.base.RichText)]

        # A quote's credit reads after the blocks it credits, as the quote shows it.
        ordered = [*others, *texts] if isinstance(node, raw.types.PageBlockBlockquoteBlocks) else [*texts, *others]
        stack.extend(reversed(ordered))

    return FormattedText(text="\n".join(line for line in lines if line))


def _reworded(
    node: _NodeType,
    *,
    rewording: Rewording,
) -> bool:
    """Whether `rewording` changed the words of `node` or of a block inside it, each changed in place and each block
    it left blank taken out."""
    changed: bool = False
    for slot in node.__slots__:
        value = getattr(node, slot)
        if isinstance(value, raw.base.RichText):
            text = _read(value)
            if text.text:
                new = rewording(text)
                setattr(node, slot, _written(new))
                changed = changed or new != text

            continue

        if isinstance(value, list):
            changed = _reworded_blocks(value, rewording=rewording) or changed
            continue

        if isinstance(value, TLObject):
            changed = _reworded(value, rewording=rewording) or changed

    return changed


def _reworded_blocks[NodeT: _NodeType](
    nodes: list[NodeT],
    *,
    rewording: Rewording,
) -> bool:
    """Whether `rewording` changed the words of `nodes`, each changed in place and each block left blank taken out."""
    changed: bool = False
    kept: list[NodeT] = []
    for node in nodes:
        if not isinstance(node, TLObject) or isinstance(node, raw.base.RichText):
            kept.append(node)
            continue

        was_blank = _blank(node)
        was_empty = _empty_lists(node)
        changed = _reworded(node, rewording=rewording) or changed

        # Telegram refuses an empty footer, heading, quote or code block with `RICH_MESSAGE_CONTENT_REQUIRED`;
        #  a live send of each was refused. A list item or a button of words left empty would show bare.
        worded = isinstance(
            node,
            (raw.base.PageBlock, raw.types.PageListItemText, raw.types.PageListOrderedItemText, raw.types.PageButton),
        )

        if worded and _blank(node) and not was_blank:
            continue

        # It refuses a list, a list item, details or a quote of blocks left with no blocks the same way.
        if _empty_lists(node) > was_empty:
            continue

        kept.append(node)

    nodes[:] = kept
    return changed


def _blank(node: _NodeType) -> bool:
    """Whether `node` holds nothing but words, and none of them but spaces; a button counts its words alone."""
    if isinstance(node, raw.types.PageButton):
        return not _read(node.text).text.strip()

    children = _children(node)
    texts = [child for child in children if isinstance(child, raw.base.RichText)]
    return len(texts) == len(children) and not any(_read(text).text.strip() for text in texts)


def _empty_lists(node: _NodeType) -> int:
    values = [getattr(node, slot) for slot in node.__slots__]
    return sum(1 for value in values if isinstance(value, list) and not value)


def _children(node: _NodeType) -> list[_NodeType]:
    found: list[_NodeType] = []
    for slot in node.__slots__:
        value = getattr(node, slot)

        # Telegram's answer holds its lists as `List`, a `list` that is also a `TLObject`.
        if isinstance(value, list):
            found.extend(item for item in value if isinstance(item, TLObject))
            continue

        if isinstance(value, TLObject):
            found.append(value)

    return found


def _read(node: raw.base.RichText) -> FormattedText:
    """The words of `node`, each node over them riding on them as formatting."""
    if isinstance(node, raw.types.TextPlain):
        return FormattedText(text=node.text)

    if isinstance(node, raw.types.TextEmpty):
        return _NOTHING

    if isinstance(node, raw.types.TextConcat):
        return FormattedText.joined([_read(part) for part in node.texts])

    if isinstance(node, (raw.types.TextImage, raw.types.TextCustomEmoji, raw.types.TextMath)) or _is_empty_anchor(node):
        alt = node.alt if isinstance(node, raw.types.TextCustomEmoji) else ""
        return FormattedText(text=alt or _STAND_IN).covering(_Node(node))

    inner = _read(node.text)

    # Telegram finds these itself in a message it shows, and refuses them in one sent to it with
    #  `RICH_MESSAGE_RICH_TEXT_INVALID`: a live send of a hashtag, an auto URL, a mention and a TON address node was
    #  refused each time.
    if isinstance(
        node,
        (
            raw.types.TextMention,
            raw.types.TextHashtag,
            raw.types.TextCashtag,
            raw.types.TextBotCommand,
            raw.types.TextAutoUrl,
            raw.types.TextAutoEmail,
            raw.types.TextAutoPhone,
            raw.types.TextBankCard,
            raw.types.TextTonAddress,
        ),
    ):
        return inner

    return inner.covering(_Node(node))


def _written(text: FormattedText) -> raw.base.RichText:
    """`text` as rich text nodes, its formatting nested as it covers the words."""
    # Of two spans over the same words, the later one was put over the earlier, so it goes outside.
    order = sorted(
        range(len(text.spans)),
        key=lambda index: (text.spans[index].start, -text.spans[index].end, -index),
    )

    spans = [text.spans[index] for index in order if text.spans[index].start < text.spans[index].end]
    return _nodes(
        text.text,
        spans=spans,
        start=0,
        end=len(text.text),
    )


def _nodes(
    words: str,
    *,
    spans: Sequence[Span],
    start: int,
    end: int,
) -> raw.base.RichText:
    parts: list[raw.base.RichText] = []
    position: int = start
    rest = list(spans)
    while rest:
        span = rest.pop(0)
        inside = [
            dataclasses.replace(
                child,
                end=min(child.end, span.end),
            )
            for child in rest
            if child.start < span.end
        ]

        # A span crossing the end of this one goes on after it.
        rest = sorted(
            (
                dataclasses.replace(
                    child,
                    start=max(child.start, span.end),
                )
                for child in rest
                if child.end > span.end
            ),
            key=lambda child: (child.start, -child.end),
        )

        if position < span.start:
            parts.append(raw.types.TextPlain(text=words[position : span.start]))

        inner = _nodes(
            words,
            spans=inside,
            start=span.start,
            end=span.end,
        )

        wrapped = _wrapped(
            span.entity,
            inner=inner,
            words=words[span.start : span.end],
        )

        parts.append(wrapped)
        position = span.end

    if position < end:
        parts.append(raw.types.TextPlain(text=words[position:end]))

    if not parts:
        return raw.types.TextEmpty()

    if len(parts) == 1:
        return parts[0]

    return raw.types.TextConcat(texts=parts)


def _wrapped(
    entity: raw.base.MessageEntity,
    *,
    inner: raw.base.RichText,
    words: str,
) -> raw.base.RichText:
    """`inner` inside the node `entity` stands for: the source's own node, or the one a template's style maps to."""
    if isinstance(entity, _Node):
        return _rewrapped(
            entity.node,
            inner=inner,
            words=words,
        )

    if isinstance(entity, raw.types.MessageEntityTextUrl):
        return raw.types.TextUrl(
            text=inner,
            url=entity.url,
            webpage_id=0,
        )

    if isinstance(entity, raw.types.MessageEntityMentionName):
        return raw.types.TextMentionName(
            text=inner,
            user_id=entity.user_id,
        )

    if isinstance(entity, raw.types.MessageEntityCustomEmoji):
        return raw.types.TextCustomEmoji(
            document_id=entity.document_id,
            alt=words,
        )

    style = _STYLES.get(type(entity))
    return inner if style is None else style(text=inner)


def _rewrapped(
    node: raw.base.RichText,
    *,
    inner: raw.base.RichText,
    words: str,
) -> raw.base.RichText:
    # A replacement whose match held such a node leaves its own words in the node's place.
    if isinstance(
        node,
        (
            raw.types.TextImage,
            raw.types.TextCustomEmoji,
            raw.types.TextMath,
        ),
    ) or _is_empty_anchor(node):
        return node if words == _read(node).text else inner

    # `_read` covers only the nodes above and the nodes holding a `text`.
    rewrapped = copy.copy(node)
    rewrapped.text = inner  # type: ignore[union-attr]
    return rewrapped


def _is_empty_anchor(node: raw.base.RichText) -> bool:
    return isinstance(node, raw.types.TextAnchor) and isinstance(node.text, raw.types.TextEmpty)
