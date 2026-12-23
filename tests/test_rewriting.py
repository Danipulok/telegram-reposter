from typing import Final

import pytest
from pyrogram import raw, types

from telegram_reposter.config import Mode, Route, Sources
from telegram_reposter.rewriting import Item, rewritten

_PHOTO: Final[raw.types.MessageMediaPhoto] = raw.types.MessageMediaPhoto(
    photo=raw.types.Photo(
        id=1,
        access_hash=2,
        file_reference=b"",
        date=0,
        sizes=[],
        dc_id=2,
    ),
)


def _route(
    *,
    words: dict[str, str] | None = None,
    patterns: dict[str, str] | None = None,
) -> Route:
    return Route.model_validate(
        {
            "name": "news",
            "sources": Sources(),
            "targets": (-2001,),
            "mode": Mode.COPY,
            "replace_words": words or {},
            "replace_patterns": patterns or {},
        },
    )


def _message(
    text: str,
    *,
    entities: list[raw.base.MessageEntity] | None = None,
    media: raw.base.MessageMedia | None = None,
    invert_media: bool = False,
    noforwards: bool = False,
) -> types.Message:
    source = raw.types.Message(
        id=7,
        peer_id=raw.types.PeerChannel(channel_id=1),
        date=0,
        message=text,
        entities=entities,
        media=media,
        invert_media=invert_media,
        noforwards=noforwards,
    )

    return types.Message(
        id=7,
        raw=source,
    )


def _covered(item: Item) -> list[str]:
    """Each entity of the item as its type and the text it covers."""
    units = item.text.encode("utf-16-le")
    return [
        f"{type(entity).__name__}: {units[2 * entity.offset : 2 * (entity.offset + entity.length)].decode('utf-16-le')}"
        for entity in item.entities
    ]


@pytest.mark.parametrize(
    ("route", "text", "entities", "rewritten_text", "covered"),
    [
        pytest.param(
            _route(words={"Source": "Mirror"}),
            "🙂 Source is here",
            [
                raw.types.MessageEntityBold(
                    offset=3,
                    length=6,
                ),
                raw.types.MessageEntityItalic(
                    offset=13,
                    length=4,
                ),
            ],
            "🙂 Mirror is here",
            ["MessageEntityBold: Mirror", "MessageEntityItalic: here"],
            id="word-in-bold-after-an-emoji",
        ),
        pytest.param(
            _route(words={"@src": "@mine"}),
            "🔥 via @src",
            [
                raw.types.MessageEntityBold(
                    offset=0,
                    length=11,
                )
            ],
            "🔥 via @mine",
            ["MessageEntityBold: 🔥 via @mine"],
            id="emoji-inside-bold",
        ),
        pytest.param(
            _route(words={"Source": "Mirror"}),
            "Source",
            [
                raw.types.MessageEntityTextUrl(
                    offset=0,
                    length=6,
                    url="https://site.example",
                )
            ],
            "Mirror",
            ["MessageEntityTextUrl: Mirror"],
            id="word-behind-a-link",
        ),
        pytest.param(
            _route(patterns={r"(?m)^Via: .*$": ""}),
            "Read me\nVia: Channel",
            [
                raw.types.MessageEntityBold(
                    offset=0,
                    length=4,
                ),
                raw.types.MessageEntityTextUrl(
                    offset=13,
                    length=7,
                    url="x",
                ),
            ],
            "Read me\n",
            ["MessageEntityBold: Read"],
            id="pattern-across-a-link-removes-it",
        ),
        pytest.param(
            _route(patterns={r"(\d+)\$": r"$\1"}),
            "cost 5$ now",
            [
                raw.types.MessageEntityItalic(
                    offset=5,
                    length=1,
                )
            ],
            "cost $5 now",
            ["MessageEntityItalic: $5"],
            id="formatting-a-match-cuts-covers-the-replacement",
        ),
        pytest.param(
            _route(words={"long name": "x"}),
            "a long name and more",
            [raw.types.MessageEntityBold(offset=0, length=1), raw.types.MessageEntityBold(offset=16, length=4)],
            "a x and more",
            ["MessageEntityBold: a", "MessageEntityBold: more"],
            id="formatting-after-a-match-shifts",
        ),
        pytest.param(
            _route(words={"a": "xyz"}),
            "a a B",
            [
                raw.types.MessageEntityBold(
                    offset=4,
                    length=1,
                )
            ],
            "xyz xyz B",
            ["MessageEntityBold: B"],
            id="formatting-after-two-matches-shifts-by-both",
        ),
        pytest.param(
            _route(patterns={r"\[": "<<", r"\]": ">>"}),
            "[Source]",
            [
                raw.types.MessageEntityBold(
                    offset=1,
                    length=6,
                )
            ],
            "<<Source>>",
            ["MessageEntityBold: Source"],
            id="formatting-touching-a-match-stays-outside-it",
        ),
        pytest.param(
            _route(
                words={"x": ""},
                patterns={r"Via\s+here": "Fresh"},
            ),
            "Via x here",
            [
                raw.types.MessageEntityBold(
                    offset=4,
                    length=1,
                )
            ],
            "Fresh",
            [],
            id="formatting-a-word-removed-stays-gone-after-later-matches",
        ),
        pytest.param(
            _route(
                words={"cat": "dog"},
                patterns={"dog": "wolf"},
            ),
            "cat",
            [],
            "wolf",
            [],
            id="words-before-patterns",
        ),
        pytest.param(
            _route(patterns={"a": "b", "b": "c"}),
            "a",
            [],
            "c",
            [],
            id="patterns-in-file-order",
        ),
        pytest.param(
            _route(words={"a.b": r"\1"}),
            "a.b axb",
            [],
            r"\1 axb",
            [],
            id="word-and-its-replacement-are-literal",
        ),
    ],
)
def test_a_replaced_part_keeps_the_formatting_around_it(
    *,
    route: Route,
    text: str,
    entities: list[raw.base.MessageEntity],
    rewritten_text: str,
    covered: list[str],
) -> None:
    items = rewritten(route, messages=[_message(text, entities=entities)])

    assert [item.text for item in items] == [rewritten_text]
    assert [_covered(item) for item in items] == [covered]


def test_a_post_the_replacements_do_not_change_is_left_as_it_is() -> None:
    route = _route(words={"Source": "Mirror"})

    assert rewritten(route, messages=[_message("Nothing to change", media=_PHOTO), _message("")]) == ()


def test_a_protected_post_is_never_sent_anew() -> None:
    route = _route(words={"Source": "Mirror"})

    assert rewritten(route, messages=[_message("Source", noforwards=True)]) == ()


def test_an_album_is_sent_anew_whole_with_its_media_when_one_caption_changes() -> None:
    route = _route(words={"Source": "Mirror"})

    items = rewritten(
        route,
        messages=[
            _message(
                "Source",
                media=_PHOTO,
                invert_media=True,
            ),
            _message("", media=_PHOTO),
        ],
    )

    assert [(item.media, item.text, item.invert_media) for item in items] == [
        (_PHOTO, "Mirror", True),
        (_PHOTO, "", False),
    ]
