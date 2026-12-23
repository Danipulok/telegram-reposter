from collections.abc import Sequence
from typing import Final

import pytest
from pyrogram import enums, types
from pyrogram.types.messages_and_media.message import Str

from telegram_reposter.config import Route
from telegram_reposter.filters import refusal

# An emoji is two UTF-16 units, so an entity after it starts one past its index in a Python `str`.
_PROMO_LINK: Final[str] = "🔥 see https://shop.example/a?utm_campaign=promo now"


def _route(
    *,
    skip_tags: Sequence[str] = (),
    skip_patterns: Sequence[str] = (),
    skip_link_patterns: Sequence[str] = (),
    only_patterns: Sequence[str] = (),
) -> Route:
    return Route.model_validate(
        {
            "name": "news",
            "sources": {"chats": [-1001]},
            "targets": [-2001],
            "skip_tags": skip_tags,
            "skip_patterns": skip_patterns,
            "skip_link_patterns": skip_link_patterns,
            "only_patterns": only_patterns,
        }
    )


def _post(
    text: str | None,
    *,
    entities: Sequence[types.MessageEntity] = (),
    caption: bool = False,
) -> types.Message:
    # `kurigram` hands text over as a `Str`, which slices it the way Telegram counts entity offsets.
    body = None if text is None else Str(text).init(list(entities))  # type: ignore[no-untyped-call]
    return types.Message(
        id=7,
        text=None if caption else body,
        entities=None if caption else list(entities),
        caption=body if caption else None,
        caption_entities=list(entities) if caption else None,
    )


def _entity(
    kind: enums.MessageEntityType,
    *,
    offset: int,
    length: int,
    url: str | None = None,
) -> types.MessageEntity:
    return types.MessageEntity(
        type=kind,
        offset=offset,
        length=length,
        url=url,
    )


@pytest.mark.parametrize(
    ("route", "messages", "rule"),
    [
        pytest.param(_route(), [_post("#ad buy now")], None, id="no-filters"),
        pytest.param(_route(skip_tags=["ad"]), [_post("Buy now #Ad")], "skip_tags #ad", id="tag-in-any-case"),
        pytest.param(_route(skip_tags=["#AD"]), [_post("#ad")], "skip_tags #ad", id="tag-listed-with-hash"),
        pytest.param(_route(skip_tags=["ad"]), [_post("#adventure")], None, id="longer-tag"),
        pytest.param(_route(skip_tags=["ad"]), [_post("ad")], None, id="word-without-hash"),
        pytest.param(
            _route(skip_patterns=[r"(?i)\bsale\b"]),
            [_post("Big SALE", caption=True)],
            r"skip_patterns (?i)\bsale\b",
            id="pattern-in-caption",
        ),
        pytest.param(
            _route(skip_link_patterns=[r"^https://shop\.example/"]),
            [
                _post(
                    _PROMO_LINK,
                    entities=[
                        _entity(
                            enums.MessageEntityType.URL,
                            offset=7,
                            length=41,
                        )
                    ],
                )
            ],
            r"skip_link_patterns ^https://shop\.example/",
            id="plain-link-after-emoji",
        ),
        pytest.param(
            _route(skip_link_patterns=[r"utm_campaign=promo\b"]),
            [
                _post(
                    "Read more",
                    entities=[
                        _entity(
                            enums.MessageEntityType.TEXT_LINK,
                            offset=0,
                            length=4,
                            url="https://shop.example/?utm_campaign=promo",
                        )
                    ],
                )
            ],
            r"skip_link_patterns utm_campaign=promo\b",
            id="link-behind-text",
        ),
        pytest.param(
            _route(skip_link_patterns=["shop"]),
            [_post("shop at the market")],
            None,
            id="link-pattern-in-plain-text",
        ),
        pytest.param(_route(only_patterns=["release"]), [_post("A new post")], "only_patterns", id="only-not-matched"),
        pytest.param(_route(only_patterns=["release"]), [_post(None)], "only_patterns", id="only-and-no-text"),
        pytest.param(_route(only_patterns=["release", "update"]), [_post("An update")], None, id="only-matched"),
        pytest.param(
            _route(skip_tags=["ad"]),
            [_post(None), _post("#ad", caption=True)],
            "skip_tags #ad",
            id="album-caption-on-second-item",
        ),
        pytest.param(
            _route(skip_patterns=["today$"]),
            [_post("Big sale today", caption=True), _post(None), _post(None)],
            "skip_patterns today$",
            id="anchored-pattern-on-album-of-three",
        ),
        pytest.param(
            _route(skip_tags=["news"]),
            [_post("see https://site.example/page#news")],
            None,
            id="tag-in-a-link-anchor",
        ),
        pytest.param(
            _route(skip_tags=["news"]),
            [_post("see https://site.example/#news")],
            None,
            id="tag-after-a-slash-in-a-link",
        ),
        pytest.param(
            _route(skip_link_patterns=["shop"]),
            [
                _post(None),
                _post(
                    "https://shop.example",
                    entities=[
                        _entity(
                            enums.MessageEntityType.URL,
                            offset=0,
                            length=20,
                        )
                    ],
                    caption=True,
                ),
            ],
            "skip_link_patterns shop",
            id="link-in-caption-of-second-item",
        ),
    ],
)
def test_a_route_leaves_out_a_post_by_its_first_matching_rule(
    *,
    route: Route,
    messages: list[types.Message],
    rule: str | None,
) -> None:
    assert refusal(route, messages=messages) == rule
