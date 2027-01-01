import dataclasses
import json
import re
from pathlib import Path
from typing import Any, Final

import pytest
from inline_snapshot import snapshot

from telegram_reposter.config import ConfigError, load_config
from telegram_reposter.formatted import parsed_html

_EXAMPLE: Final[Path] = Path(__file__).resolve().parents[1] / "config.example.yaml"


def _write(
    tmp_path: Path,
    *,
    text: str,
) -> Path:
    path: Path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _html(html: str) -> dict[str, Any]:
    """`html` parsed, as a config's dump holds it; `dataclasses.asdict` types its values as `Any`."""
    return dataclasses.asdict(parsed_html(html))


def test_a_config_loads_with_its_defaults(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        text="""
session: main
routes:
  - name: news
    sources:
      chats: [-1001]
      folders: [ニュース]
    targets: [-1002]
  - name: art
    sources:
      chats: [-1003]
    targets: [-1004, -1005]
""",
    )

    config = load_config(path)

    assert config.model_dump(mode="json") == snapshot(
        {
            "session": "main",
            "routes": [
                {
                    "name": "news",
                    "sources": {"chats": [-1001], "folders": ["ニュース"]},
                    "targets": [-1002],
                    "mode": "forward",
                    "initial_posts": 0,
                    "skip_tags": [],
                    "skip_patterns": [],
                    "skip_link_patterns": [],
                    "only_patterns": [],
                    "replace_words": {},
                    "replace_patterns": {},
                    "template": None,
                    "rich": "whole",
                },
                {
                    "name": "art",
                    "sources": {"chats": [-1003], "folders": []},
                    "targets": [-1004, -1005],
                    "mode": "forward",
                    "initial_posts": 0,
                    "skip_tags": [],
                    "skip_patterns": [],
                    "skip_link_patterns": [],
                    "only_patterns": [],
                    "replace_words": {},
                    "replace_patterns": {},
                    "template": None,
                    "rich": "whole",
                },
            ],
            "postgres": None,
            "chats": {},
        }
    )


@pytest.mark.parametrize(
    ("text", "error"),
    [
        pytest.param(
            "session: main\nroutes:\n  - {name: news, sources: {chats: [-1001]}, targets: [-1002], extra: 1}\n",
            "routes.1.extra: Extra inputs are not permitted",
            id="unknown-key",
        ),
        pytest.param(
            "session: main\nroutes:\n"
            "  - {name: news, sources: {chats: [-1001]}, targets: [-1002], initial_posts: -1}\n",
            "routes.1.initial_posts: Input should be greater than or equal to 0",
            id="negative-initial-posts",
        ),
        pytest.param(
            "session: main\nroutes:\n"
            "  - {name: news, sources: {chats: [-1001]}, targets: [-1002], skip_patterns: ['sale', '(promo']}\n",
            "routes.1.skip_patterns.2: Input should be a valid regular expression",
            id="broken-pattern",
        ),
        pytest.param(
            "session: main\nroutes:\n"
            "  - {name: news, sources: {chats: [-1001]}, targets: [-1002], replace_words: {'@src': '@mine'}}\n",
            "routes.1: Value error, replace_words, replace_patterns, template and rich need `mode: copy`,"
            " since a forward keeps the post as it is",
            id="replacing-on-a-forwarding-route",
        ),
        pytest.param(
            "session: main\nroutes:\n"
            "  - {name: news, sources: {chats: [-1001]}, targets: [-1002], replace_patterns: {'a': 'b'}}\n",
            "routes.1: Value error, replace_words, replace_patterns, template and rich need `mode: copy`,"
            " since a forward keeps the post as it is",
            id="replacing-patterns-on-a-forwarding-route",
        ),
        pytest.param(
            "session: main\nroutes:\n"
            "  - {name: news, sources: {chats: [-1001]}, targets: [-1002], template: {text: '{text}'}}\n",
            "routes.1: Value error, replace_words, replace_patterns, template and rich need `mode: copy`,"
            " since a forward keeps the post as it is",
            id="template-on-a-forwarding-route",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: news, sources: {chats: [-1001]}, targets: [-1002], rich: messages}\n",
            "routes.1: Value error, replace_words, replace_patterns, template and rich need `mode: copy`,"
            " since a forward keeps the post as it is",
            id="rich-on-a-forwarding-route",
        ),
        pytest.param(
            "session: main\nroutes:\n"
            "  - {name: news, sources: {chats: [-1001]}, targets: [-1002], mode: copy, rich: blocks}\n",
            "routes.1.rich: Input should be 'whole', 'messages' or 'albums'",
            id="unknown-rich-layout",
        ),
        pytest.param(
            "session: main\nroutes:\n"
            "  - {name: news, sources: {chats: [-1001]}, targets: [-1002], mode: copy, replace_words: {'': x}}\n",
            "routes.1.replace_words..[key]: String should have at least 1 character",
            id="empty-word",
        ),
        pytest.param(
            "session: main\nroutes:\n"
            "  - {name: news, sources: {chats: [-1001]}, targets: [-1002], mode: copy,"
            " replace_patterns: {'(a)': '\\g<2>'}}\n",
            "routes.1.replace_patterns: Value error, (a): invalid group reference 2 at position 3",
            id="replacement-naming-a-missing-group",
        ),
        pytest.param(
            "session: main\nroutes:\n"
            "  - {name: news, sources: {chats: [-1001]}, targets: [-1002], mode: copy,"
            " replace_patterns: {'(?P<src>a)': '\\g<name>'}}\n",
            "routes.1.replace_patterns: Value error, (?P<src>a): unknown group name 'name'",
            id="replacement-naming-an-unknown-group-name",
        ),
        pytest.param(
            "session: ../main\nroutes: []\n",
            "session: String should match pattern '^[\\w-]+$'",
            id="session-path",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: news, sources: {chats: [-1001]}, targets: [-1002]}\n"
            "  - {sources: {chats: [-1003]}, targets: [news]}\n",
            "routes.2.name: Field required\n"
            "{path}: routes.2.targets.1: Input should be a valid integer, unable to parse string as an integer",
            id="two-errors-in-the-second-route",
        ),
        pytest.param(
            "session: main\nroutes:\n  - name: news\n    sources: {chats: [-1001]}\n    targets: [-1002]\n"
            "    name: art\n    sources: {folders: [Art]}\n    targets: [-1003]\n",
            'name is set twice\n  in "{path}", line 6, column 5',
            id="second-route-without-its-dash",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: news, sources: {chats: [-1001]}, targets: [-1002]}\n  -\n",
            "routes.2: Input should be a valid dictionary or instance of Route",
            id="stray-dash",
        ),
        pytest.param(
            "session: main\nroutes:\n  name: news\n  sources: {chats: [-1001]}\n  targets: [-1002]\n",
            "routes: Input should be a valid tuple",
            id="routes-not-a-list",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: news, sources: {chats: [-1001]}, targets: [-1002]}\n"
            "  - {name: echo, sources: {chats: [-1002, -1003]}, targets: [-1003]}\n"
            "  - {name: none, sources: {}, targets: [-1003]}\n"
            "  - {name: art, sources: {chats: [-1002], folders: [Art]}, targets: [-1003]}\n",
            "Value error, a route has nothing to read when it lists no folder and every chat it lists is a target:"
            " 'echo', 'none'",
            id="routes-with-nothing-to-read",
        ),
        pytest.param(
            "session: main\nroutes:\n  - name: news\n    sources: {chats: [-1001]}\n    targets: [-1002]\n"
            "    mode: copy\n    template:\n      text: {{text}}\n",
            'a value that starts with { or [ needs quotes, and a placeholder has one pair of braces, such as "{text}"\n'
            '  in "{path}", line 8, column 14',
            id="placeholder-without-quotes",
        ),
        pytest.param(
            "session: 2026-02-30\nroutes: []\n",
            "day 30 must be in range 1..28 for month 2 in year 2026; put the value in quotes if it is no date\n"
            '  in "{path}", line 1, column 10',
            id="impossible-date",
        ),
        pytest.param(
            "",
            "Input should be a valid dictionary or instance of Config",
            id="empty-file",
        ),
        pytest.param(
            "session: [main\n",
            "while parsing a flow sequence\n"
            '  in "{path}", line 1, column 10\n'
            "expected ',' or ']', but got '<stream end>'\n"
            '  in "{path}", line 2, column 1',
            id="broken-yaml",
        ),
    ],
)
def test_a_wrong_config_is_refused_one_line_per_problem(
    tmp_path: Path,
    *,
    text: str,
    error: str,
) -> None:
    path = _write(
        tmp_path,
        text=text,
    )

    with pytest.raises(ConfigError) as raised:
        load_config(path)

    assert str(raised.value) == f"{path}: {error}".replace("{path}", str(path))


def test_a_missing_config_is_refused(tmp_path: Path) -> None:
    path: Path = tmp_path / "missing.yaml"

    with pytest.raises(ConfigError, match=re.escape(f"{path}: No such file or directory")):
        load_config(path)


def test_a_config_not_in_utf8_is_refused(tmp_path: Path) -> None:
    path: Path = tmp_path / "config.yaml"
    path.write_bytes("folders: [ニュース]".encode("shift_jis"))

    with pytest.raises(ConfigError) as raised:
        load_config(path)

    assert str(raised.value) == f'{path}: unacceptable character #x0083: invalid start byte\n  in "{path}", position 10'


def test_the_example_config_loads() -> None:
    config = load_config(_EXAMPLE)

    rewritten = {
        "mode": "copy",
        "initial_posts": 0,
        "skip_tags": frozenset({"ad", "promo"}),
        "skip_patterns": (),
        "skip_link_patterns": (),
        "only_patterns": (),
        "replace_words": {"@art_source": "@my_art"},
        "replace_patterns": {re.compile(r"(?m)^Source: .*\n?"): ""},
        "template": None,
        "rich": "whole",
    }

    assert config.model_dump() == {
        "session": "main",
        "postgres": None,
        "routes": (
            {
                "name": "news",
                "sources": {"chats": frozenset({-1001234567890, -1001234567891}), "folders": frozenset()},
                "targets": (-1009876543210, -1009876543211),
                "mode": "forward",
                "initial_posts": 0,
                "skip_tags": frozenset({"ad", "promo"}),
                "skip_patterns": (),
                "skip_link_patterns": (re.compile(r"(?i)\butm_campaign=promo\b"),),
                "only_patterns": (),
                "replace_words": {},
                "replace_patterns": {},
                "template": None,
                "rich": "whole",
            },
            {
                **rewritten,
                "name": "art",
                "sources": {"chats": frozenset(), "folders": frozenset({"Art"})},
                "targets": (-1009876543212,),
                "initial_posts": 3,
                "template": {
                    "text": _html("{text}\n\n{signature}{origin}"),
                    "signatures": (_html("<b>My Art</b>"), _html("<b>My Art</b>, <i>every day</i>")),
                    "origin": _html("\n\n↓ from {chat}"),
                    "author": _html("<b>{name}</b>\n"),
                },
            },
            {
                **rewritten,
                "name": "hub-anime",
                "sources": {"chats": frozenset({-1001234567892}), "folders": frozenset()},
                "targets": (-1009876543213,),
            },
            {
                **rewritten,
                "name": "hub-games",
                "sources": {"chats": frozenset({-1001234567893}), "folders": frozenset()},
                "targets": (-1009876543214,),
                "skip_tags": frozenset({"ad"}),
            },
        ),
        "chats": {
            "news": -1001234567890,
            "news_mirror": -1001234567891,
            "news_feed": -1009876543210,
            "news_backup": -1009876543211,
            "art_feed": -1009876543212,
            "anime": -1001234567892,
            "anime_feed": -1009876543213,
            "games": -1001234567893,
            "games_feed": -1009876543214,
        },
    }


@pytest.mark.parametrize(
    ("template", "error"),
    [
        pytest.param(
            {"text": "Hello"},
            "routes.1.template: Value error, text needs {text}, or every post would lose its own text",
            id="no-text",
        ),
        pytest.param(
            {"text": "{text} {when}"},
            "routes.1.template: Value error, text has {when}, which names nothing",
            id="unknown-placeholder",
        ),
        pytest.param(
            {"text": "{text}", "origin": "from {name}"},
            "routes.1.template: Value error, origin has {name}, which names nothing",
            id="origin-naming-the-author",
        ),
        pytest.param(
            {"text": "{text}", "author": "{chat}"},
            "routes.1.template: Value error, author has {chat}, which names nothing",
            id="author-naming-the-origin",
        ),
        pytest.param(
            {"text": "{text}{signature}", "signatures": ["Bye", "{text}"]},
            "routes.1.template: Value error, signatures has {text}, which names nothing",
            id="placeholder-in-a-signature",
        ),
        pytest.param(
            {"text": "{text}{signature}"},
            "routes.1.template: Value error, {signature} in text and a non-empty signatures go together",
            id="signature-without-signatures",
        ),
        pytest.param(
            {"text": "{text}", "signatures": ["Bye"]},
            "routes.1.template: Value error, {signature} in text and a non-empty signatures go together",
            id="signatures-without-their-place",
        ),
        pytest.param(
            {"text": "<b>{text}"},
            "routes.1.template.text: Value error, '<b>{text}': <b> is not closed",
            id="unclosed-tag",
        ),
        pytest.param(
            {"text": '<a href="tg://user?id=1">you</a> {text}'},
            "routes.1.template.text: Value error, '<a href=\"tg://user?id=1\">you</a> {text}':"
            " a tg://user link names a user this account may never have met",
            id="link-to-a-user",
        ),
        pytest.param(
            {"text": "{text}", "origin": '<a href="{chat}">source</a>'},
            "routes.1.template: Value error, origin has a placeholder in a link's address, where nothing fills it",
            id="placeholder-in-a-link-address",
        ),
    ],
)
def test_a_wrong_template_is_refused(
    tmp_path: Path,
    *,
    template: dict[str, str | list[str]],
    error: str,
) -> None:
    route = {
        "name": "news",
        "sources": {"chats": [-1001]},
        "targets": [-1002],
        "mode": "copy",
        "template": template,
    }

    # YAML reads JSON, which spells the template out without YAML's quoting.
    path = _write(
        tmp_path,
        text=json.dumps({"session": "main", "routes": [route]}),
    )

    with pytest.raises(ConfigError) as raised:
        load_config(path)

    assert str(raised.value) == f"{path}: {error}"


def test_a_route_stacks_defaults_and_presets_in_order(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        text="""
session: main
defaults:
  mode: copy
  skip_tags: [ad]
  sources: {folders: [Art]}
presets:
  first:
    skip_tags: [promo]
    replace_words: {x: y}
    template: {text: "{text}{signature}", signatures: [A]}
  second:
    template: {signatures: [B]}
routes:
  - name: art
    use: [first, second]
    sources: {chats: [-1001]}
    targets: [-1002]
    replace_words: {a: b}
""",
    )

    config = load_config(path)

    # A template's entities have no JSON form, so this dump stays in Python.
    assert config.model_dump()["routes"] == (
        {
            "name": "art",
            "sources": {"chats": frozenset({-1001}), "folders": frozenset({"Art"})},
            "targets": (-1002,),
            "mode": "copy",
            "initial_posts": 0,
            "skip_tags": frozenset({"promo"}),
            "skip_patterns": (),
            "skip_link_patterns": (),
            "only_patterns": (),
            "replace_words": {"x": "y", "a": "b"},
            "replace_patterns": {},
            "template": {
                "text": _html("{text}{signature}"),
                "signatures": (_html("B"),),
                "origin": _html("\n\n↓ from {chat}"),
                "author": _html("<b>{name}</b>\n"),
            },
            "rich": "whole",
        },
    )


def test_a_null_takes_back_what_an_earlier_layer_set(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        text="""
session: main
presets:
  signed:
    mode: copy
    template: {text: "{text}!"}
    replace_words: {a: b}
    sources: {folders: [Art]}
routes:
  - name: art
    use: [signed]
    template: null
    replace_words: null
    sources: {folders: [], chats: [-1001]}
    targets: [-1002]
""",
    )

    config = load_config(path)

    assert config.model_dump(mode="json")["routes"] == snapshot(
        [
            {
                "name": "art",
                "sources": {"chats": [-1001], "folders": []},
                "targets": [-1002],
                "mode": "copy",
                "initial_posts": 0,
                "skip_tags": [],
                "skip_patterns": [],
                "skip_link_patterns": [],
                "only_patterns": [],
                "replace_words": {},
                "replace_patterns": {},
                "template": None,
                "rich": "whole",
            }
        ]
    )


def test_a_route_keeps_rich_messages_whole_under_defaults_that_flatten_them(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        text="""
session: main
defaults: {mode: copy, rich: albums}
routes:
  - {name: flat, sources: {chats: [-1001]}, targets: [-1002]}
  - {name: whole, sources: {chats: [-1001]}, targets: [-1002], rich: whole}
  - {name: forwarded, sources: {chats: [-1001]}, targets: [-1002], mode: forward, rich: whole}
""",
    )

    config = load_config(path)

    assert {route.name: (route.mode, route.rich) for route in config.routes} == snapshot(
        {"flat": ("copy", "albums"), "whole": ("copy", "whole"), "forwarded": ("forward", "whole")}
    )


def test_a_route_adding_to_a_preset_mapping_leaves_other_routes_alone(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        text="""
session: main
presets:
  p: {mode: copy, replace_words: {a: b}}
routes:
  - {name: one, use: [p], sources: {chats: [-1001]}, targets: [-1002], replace_words: {c: d}}
  - {name: two, use: [p], sources: {chats: [-1001]}, targets: [-1002]}
""",
    )

    config = load_config(path)

    assert {route.name: route.model_dump(mode="json")["replace_words"] for route in config.routes} == snapshot(
        {"one": {"a": "b", "c": "d"}, "two": {"a": "b"}}
    )


def test_a_family_makes_one_route_per_key(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        text="""
session: main
routes:
  - name: hub
    skip_tags: [ad]
    targets: [-1009]
    each:
      anime:
        sources: {chats: [-1001]}
      games:
        sources: {chats: [-1002]}
        targets: [-1010]
        skip_tags: []
""",
    )

    config = load_config(path)

    assert config.model_dump(mode="json")["routes"] == snapshot(
        [
            {
                "name": "hub-anime",
                "sources": {"chats": [-1001], "folders": []},
                "targets": [-1009],
                "mode": "forward",
                "initial_posts": 0,
                "skip_tags": ["ad"],
                "skip_patterns": [],
                "skip_link_patterns": [],
                "only_patterns": [],
                "replace_words": {},
                "replace_patterns": {},
                "template": None,
                "rich": "whole",
            },
            {
                "name": "hub-games",
                "sources": {"chats": [-1002], "folders": []},
                "targets": [-1010],
                "mode": "forward",
                "initial_posts": 0,
                "skip_tags": [],
                "skip_patterns": [],
                "skip_link_patterns": [],
                "only_patterns": [],
                "replace_words": {},
                "replace_patterns": {},
                "template": None,
                "rich": "whole",
            },
        ]
    )


@pytest.mark.parametrize(
    ("text", "error"),
    [
        pytest.param(
            "session: main\nroutes:\n  - {name: news, use: [missing], sources: {chats: [-1001]}, targets: [-1002]}\n",
            "routes.1.use: no preset is named missing",
            id="unknown-preset",
        ),
        pytest.param(
            "session: main\npresets: {p: {}}\nroutes:\n"
            "  - {name: news, use: p, sources: {chats: [-1001]}, targets: [-1002]}\n",
            "routes.1.use: should be a list of preset names",
            id="use-not-a-list",
        ),
        pytest.param(
            "session: main\npresets: {p: {colour: red}}\nroutes: []\n",
            "presets.p.colour: no route has this key",
            id="unknown-key-in-a-preset",
        ),
        pytest.param(
            "session: main\npresets: {p: {name: x}}\ndefaults: {each: {a: {}}}\nroutes: []\n",
            "defaults.each: only a route can set this key\n{path}: presets.p.name: only a route can set this key",
            id="route-only-keys-in-layers",
        ),
        pytest.param(
            "session: main\ndefaults: [mode]\npresets: [p]\nroutes: []\n",
            "defaults: should be a mapping of route keys\n"
            "{path}: presets: should be a mapping of preset names to route keys",
            id="layers-not-mappings",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: hub, targets: [-1002], each: {}}\n",
            "routes.1.each: should be a mapping of names to what each of their routes sets",
            id="empty-family",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: hub, targets: [-1002], each: {a: {colour: red}}}\n",
            "routes.1.each.a.colour: no route has this key",
            id="unknown-key-in-a-family-member",
        ),
        pytest.param(
            "session: main\npresets: {p: {initial_posts: -1}}\nroutes:\n"
            "  - {name: news, use: [p], sources: {chats: [-1001]}, targets: [-1002]}\n",
            "routes.1 (news).initial_posts: Input should be greater than or equal to 0 (set by preset p)",
            id="bad-value-from-a-preset",
        ),
        pytest.param(
            "session: main\npresets: {p: {template: {text: '{text}'}}}\nroutes:\n"
            "  - {name: news, use: [p], sources: {chats: [-1001]}, targets: [-1002]}\n",
            "routes.1 (news): Value error, replace_words, replace_patterns, template and rich need `mode: copy`,"
            " since a forward keeps the post as it is (merged from preset p, the route)",
            id="whole-route-error-names-every-layer",
        ),
        pytest.param(
            "session: main\nroutes:\n"
            "  - {name: hub, targets: [-1009], each: {a: {sources: {chats: [-1001]}}, b: {sources: {chats: [x]}}}}\n"
            "  - {name: news, sources: {chats: [-1003]}, targets: [news]}\n",
            "routes.1 (hub-b).sources.chats.1: Input should be a valid integer, unable to parse string as an integer"
            " (set by each.b)\n"
            "{path}: routes.2.targets.1: Input should be a valid integer, unable to parse string as an integer",
            id="errors-count-entries-of-the-file",
        ),
        pytest.param(
            "session: main\ndefaults: {mode: forward}\nroutes:\n"
            "  - {name: news, sources: {chats: [-1001]}, targets: [-1002], skip_tags: null}\n",
            "routes.1 (news).skip_tags: Input should be a valid frozenset (set by the route)",
            id="null-with-nothing-before-it",
        ),
        pytest.param(
            "session: main\ndefaults: {skip_tags: [ad]}\nroutes:\n"
            "  - {name: news, sources: {chats: [-1001]}, targets: [-1002], skip_tags: null}\n",
            "routes.1 (news).skip_tags: null takes back only a mapping; the route sets it, write [] to empty a list",
            id="null-over-an-earlier-list",
        ),
        pytest.param(
            "session: main\npresets: {p: {template: []}}\nroutes:\n"
            "  - {name: news, use: [p], sources: {chats: [-1001]}, targets: [-1002], template: null}\n",
            "routes.1 (news).template: null takes back only a mapping; the route sets it, write [] to empty a list",
            id="null-over-a-key-that-takes-null",
        ),
        pytest.param(
            "session: main\ndefaults: {sources: {chats: [-1001]}}\nroutes:\n"
            "  - {name: news, sources: {chats: null}, targets: [-1002]}\n",
            "routes.1 (news).sources.chats: null takes back only a mapping;"
            " the route sets it, write [] to empty a list",
            id="null-over-a-list-inside-a-mapping",
        ),
        pytest.param(
            "session: main\ndefaults: {skip_tags: [ad]}\nroutes:\n"
            "  - {name: hub, sources: {chats: [-1001]}, targets: [-1002], each: {a: {}, b: {skip_tags: null}}}\n",
            "routes.1 (hub-b).skip_tags: null takes back only a mapping; each.b sets it, write [] to empty a list",
            id="null-in-a-family-member",
        ),
        pytest.param(
            "session: main\npresets: {a: {skip_tags: [ad]}, b: {skip_tags: [promo]}}\nroutes:\n"
            "  - {name: news, use: [a, b, a], sources: {chats: [-1001]}, targets: [-1002]}\n",
            "routes.1.use: names the preset a twice",
            id="use-naming-a-preset-twice",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: news, use: [x, x], sources: {chats: [-1001]}, targets: [-1002]}\n",
            "routes.1.use: no preset is named x\n{path}: routes.1.use: names the preset x twice",
            id="use-naming-an-unknown-preset-twice",
        ),
        pytest.param(
            "session: main\ndefaults: {sources: &a {chats: *a}}\nroutes:\n"
            "  - {name: news, sources: &b {chats: *b}, targets: [-1002]}\n",
            "a YAML anchor is used inside the mapping it names",
            id="anchor-inside-itself",
        ),
        pytest.param(
            "session: main\ndefaults: {mode: copy, template: {text: '{text}'}}\n"
            "presets: {p: {template: {signatures: [A]}}}\nroutes:\n"
            "  - {name: news, use: [p], sources: {chats: [-1001]}, targets: [-1002]}\n",
            "routes.1 (news).template: Value error, {signature} in text and a non-empty signatures go together"
            " (merged from defaults, preset p)",
            id="mapping-error-names-every-layer-inside-it",
        ),
        pytest.param(
            "session: main\npresets: {p: {mode: copy, template: {text: '{text}{signature}', signatures: [A]}}}\n"
            "routes:\n  - {name: news, use: [p], sources: {chats: [-1001]}, targets: [-1002],"
            " template: {text: '{text}'}}\n",
            "routes.1 (news).template: Value error, {signature} in text and a non-empty signatures go together"
            " (merged from preset p, the route)",
            id="override-inside-a-preset-mapping",
        ),
        pytest.param(
            "session: main\npresets: {a: {}, b: {}}\ncommon: &common [a]\nroutes:\n"
            "  - {name: news, use: [*common, b], sources: {chats: [-1001]}, targets: [-1002]}\n",
            "routes.1.use: should be a list of preset names",
            id="use-holding-a-list",
        ),
        pytest.param(
            "session: main\npresets: {p: {mode: copy, template: {text: '{text}'}}}\nroutes:\n"
            "  - {name: news, use: [p], sources: {chats: [-1001]}, targets: [-1002], template: {text: plain}}\n",
            "routes.1 (news).template: Value error, text needs {text}, or every post would lose its own text"
            " (set by the route)",
            id="route-rewriting-every-key-of-a-preset-mapping",
        ),
        pytest.param(
            "session: main\ndefaults: {mode: copy, template: {text: '{text}'}}\n"
            "presets: {p: {template: {signatures: [A]}}}\nroutes:\n"
            "  - {name: hub, use: [p], sources: {chats: [-1001]}, targets: [-1002], template: [],"
            " each: {a: {template: {text: 5}}}}\n",
            "routes.1 (hub-a).template.text: Input should be a valid string (set by each.a)",
            id="mapping-replaced-then-set-again",
        ),
        pytest.param(
            "session: main\ndefaults: {sources: {chats: [-1001]}}\nroutes:\n"
            "  - {name: news, targets: [-1002], sources: null}\n",
            "routes.1 (news).sources: Field required",
            id="mapping-taken-back-names-no-layer",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {targets: [-1002], sources: {chats: [-1001]}, each: {a: {}}}\n",
            "routes.1.name: Field required",
            id="family-without-a-name",
        ),
        pytest.param(
            "session: main\ndefaults: {skip_tags: [ad]}\nroutes:\n  - {name: news, sources: {chats: [-1001]}}\n",
            "routes.1 (news).targets: Field required",
            id="key-no-layer-set",
        ),
    ],
)
def test_a_wrong_layer_is_refused_naming_where_it_is(
    tmp_path: Path,
    *,
    text: str,
    error: str,
) -> None:
    path = _write(
        tmp_path,
        text=text,
    )

    with pytest.raises(ConfigError) as raised:
        load_config(path)

    assert str(raised.value) == f"{path}: {error}".replace("{path}", str(path))
