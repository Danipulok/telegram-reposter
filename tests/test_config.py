import re
from pathlib import Path
from typing import Final

import pytest
from inline_snapshot import snapshot

from telegram_reposter.config import ConfigError, load_config

_EXAMPLE: Final[Path] = Path(__file__).resolve().parents[1] / "config.example.yaml"


def _write(
    tmp_path: Path,
    *,
    text: str,
) -> Path:
    path: Path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return path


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
                },
            ],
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
            "routes.1: Value error, replace_words and replace_patterns need `mode: copy`,"
            " since a forward keeps the text as it is",
            id="replacing-on-a-forwarding-route",
        ),
        pytest.param(
            "session: main\nroutes:\n"
            "  - {name: news, sources: {chats: [-1001]}, targets: [-1002], replace_patterns: {'a': 'b'}}\n",
            "routes.1: Value error, replace_words and replace_patterns need `mode: copy`,"
            " since a forward keeps the text as it is",
            id="replacing-patterns-on-a-forwarding-route",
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

    assert config.model_dump() == {
        "session": "main",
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
            },
            {
                "name": "art",
                "sources": {"chats": frozenset(), "folders": frozenset({"Art"})},
                "targets": (-1009876543212,),
                "mode": "copy",
                "initial_posts": 3,
                "skip_tags": frozenset(),
                "skip_patterns": (),
                "skip_link_patterns": (),
                "only_patterns": (),
                "replace_words": {"@art_source": "@my_art"},
                "replace_patterns": {re.compile(r"(?m)^Source: .*\n?"): ""},
            },
        ),
    }
