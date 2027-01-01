"""A text and its Telegram formatting, which keeps each formatting on the text it covered as parts are replaced."""

import copy
import itertools
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, Self

from pyrogram import raw
from pyrogram.parser import utils
from pyrogram.parser.html import Parser

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = [
    "FormattedText",
    "Replacement",
    "Span",
    "parsed_html",
]


class Replacement(Protocol):
    def __call__(self, match: re.Match[str], /) -> FormattedText: ...


@dataclass(frozen=True, slots=True)
class Span:
    """The text an entity covers, from `start` to `end` in characters."""

    entity: raw.base.MessageEntity
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class _Edit:
    """A match from `start` to `end` of the text, replaced by `length` characters."""

    start: int
    end: int
    length: int


@dataclass(frozen=True, slots=True)
class FormattedText:
    """A text and its entities, each placed in characters here, where Telegram counts UTF-16 units."""

    text: str
    spans: tuple[Span, ...] = ()

    @classmethod
    def from_telegram(
        cls,
        text: str,
        *,
        entities: Sequence[raw.base.MessageEntity],
    ) -> Self:
        points = {unit: point for point, unit in enumerate(_units(text))}
        spans = tuple(
            Span(
                entity=entity,
                start=points[entity.offset],
                end=points[entity.offset + entity.length],
            )
            for entity in entities
        )

        return cls(
            text=text,
            spans=spans,
        )

    @classmethod
    def joined(
        cls,
        parts: Sequence[FormattedText],
        *,
        separator: str = "",
    ) -> Self:
        """`parts` one after another with `separator` between them, each keeping its formatting."""
        spans: list[Span] = []
        start: int = 0
        for index, part in enumerate(parts):
            if index:
                start += len(separator)

            spans.extend(
                Span(
                    entity=span.entity,
                    start=span.start + start,
                    end=span.end + start,
                )
                for span in part.spans
            )

            start += len(part.text)

        return cls(
            text=separator.join(part.text for part in parts),
            spans=tuple(spans),
        )

    def covering(self, entity: raw.base.MessageEntity) -> Self:
        """This text with `entity` over all of it, whatever its own offset and length say."""
        span = Span(
            entity=entity,
            start=0,
            end=len(self.text),
        )

        return type(self)(
            text=self.text,
            spans=(*self.spans, span),
        )

    @property
    def entities(self) -> tuple[raw.base.MessageEntity, ...]:
        """The entities as Telegram takes them, in order, each a copy; one covering no text is left out."""
        units = _units(self.text)
        entities: list[raw.base.MessageEntity] = []
        for span in sorted(self.spans, key=lambda span: span.start):
            if span.start == span.end:
                continue

            entity = copy.copy(span.entity)
            entity.offset = units[span.start]
            entity.length = units[span.end] - units[span.start]
            entities.append(entity)

        return tuple(entities)

    def replaced(
        self,
        pattern: re.Pattern[str],
        *,
        replacement: Replacement,
    ) -> Self:
        """Each match of `pattern` replaced by what `replacement` makes of it, its own formatting included.

        Formatting the text had around or across a match covers the whole replacement; formatting wholly inside
        a match goes with it.
        """
        pieces: list[str] = []
        edits: list[_Edit] = []
        inserted: list[Span] = []
        end: int = 0
        shift: int = 0

        for match in pattern.finditer(self.text):
            value = replacement(match)
            start: int = match.start() + shift
            inserted.extend(
                Span(
                    entity=span.entity,
                    start=start + span.start,
                    end=start + span.end,
                )
                for span in value.spans
            )

            edit = _Edit(
                start=match.start(),
                end=match.end(),
                length=len(value.text),
            )

            edits.append(edit)
            pieces.extend((self.text[end : match.start()], value.text))
            shift += len(value.text) - (match.end() - match.start())
            end = match.end()

        pieces.append(self.text[end:])

        # An entity an earlier replacement emptied is dropped, so a match around its place cannot widen it again.
        moved = [
            Span(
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
            for span in self.spans
            if span.start != span.end
        ]

        return type(self)(
            text="".join(pieces),
            spans=(*moved, *inserted),
        )

    def stripped(self) -> Self:
        """Without leading and trailing whitespace, which Telegram would strip, each entity cut to what is left."""
        return self._sliced(
            start=0,
            end=len(self.text),
        )

    def parted(self, separator: str) -> tuple[Self, ...]:
        """The pieces around each `separator`, each stripped, each keeping the formatting over it."""
        pieces: list[Self] = []
        start: int = 0
        for match in re.finditer(re.escape(separator), self.text):
            piece = self._sliced(
                start=start,
                end=match.start(),
            )

            pieces.append(piece)
            start = match.end()

        piece = self._sliced(
            start=start,
            end=len(self.text),
        )

        pieces.append(piece)

        return tuple(pieces)

    def split(self, limit: int) -> tuple[Self, ...]:
        """Pieces of at most `limit` characters, each stripped, each keeping the formatting over it; one for no text.

        A piece ends at the last line break within the limit, else at the last space, else at the limit itself.
        """
        pieces: list[Self] = []
        start: int = len(self.text) - len(self.text.lstrip())
        last: int = len(self.text.rstrip())

        while last - start > limit:
            end = self.text.rfind("\n", start + 1, start + limit + 1)
            if end == -1:
                end = self.text.rfind(" ", start + 1, start + limit + 1)

            if end == -1:
                end = start + limit

            piece = self._sliced(
                start=start,
                end=end,
            )

            pieces.append(piece)
            # The break between two pieces starts neither.
            start = len(self.text) - len(self.text[end:].lstrip())

        piece = self._sliced(
            start=start,
            end=last,
        )

        pieces.append(piece)

        return tuple(pieces)

    def _sliced(
        self,
        *,
        start: int,
        end: int,
    ) -> Self:
        """The text from `start` to `end` without the whitespace around it, each entity cut to what is left."""
        piece = self.text[start:end]
        text = piece.strip()
        lead: int = start + len(piece) - len(piece.lstrip())
        spans = tuple(
            Span(
                entity=span.entity,
                start=min(max(span.start - lead, 0), len(text)),
                end=min(max(span.end - lead, 0), len(text)),
            )
            for span in self.spans
        )

        return type(self)(
            text=text,
            spans=spans,
        )


def parsed_html(html: str) -> FormattedText:
    """`html` in Telegram's HTML style, as `kurigram` reads it, its whitespace kept.

    https://core.telegram.org/bots/api#html-style
    `kurigram`'s own `parse` strips the ends, so a wording opening with a line break would lose it.
    https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/parser/html.py#L156-L159
    """
    # The client is kept for `tg://user` links, which are refused below.
    parser = Parser(None)  # type: ignore[arg-type]
    parser.feed(utils.add_surrogates(html))
    parser.close()

    # `kurigram` only logs an unclosed tag, and drops its formatting.
    if parser.tag_entities:
        msg = f"{html!r}: {', '.join(f'<{tag}>' for tag in parser.tag_entities)} is not closed"
        raise ValueError(msg)

    if any(isinstance(entity, raw.types.InputMessageEntityMentionName) for entity in parser.entities):
        msg = f"{html!r}: a tg://user link names a user this account may never have met"
        raise ValueError(msg)

    return FormattedText.from_telegram(
        utils.remove_surrogates(parser.text),
        entities=parser.entities,
    )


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
