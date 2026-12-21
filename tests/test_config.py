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
                },
                {
                    "name": "art",
                    "sources": {"chats": [-1003], "folders": []},
                    "targets": [-1004, -1005],
                },
            ],
        }
    )


@pytest.mark.parametrize(
    ("text", "error"),
    [
        pytest.param(
            "session: main\nroutes:\n  - {name: news, sources: {}, targets: [-1002]}\n",
            "route 'news': sources: a route reads at least one chat or folder",
            id="no-sources",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: news, sources: {chats: [-1001]}, targets: []}\n",
            "route 'news': a route sends to at least one target",
            id="no-targets",
        ),
        pytest.param(
            "session: main\nroutes:\n"
            "  - {name: news, sources: {chats: [-1001]}, targets: [-1002]}\n"
            "  - {name: art, sources: {chats: [-1003]}, targets: [-1004]}\n"
            "  - {name: news, sources: {chats: [-1005]}, targets: [-1006]}\n"
            "  - {name: art, sources: {chats: [-1007]}, targets: [-1008]}\n",
            "route names repeat: art, news",
            id="repeated-name",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: news, sources: {chats: [77, -1001]}, targets: [77, -1001]}\n",
            "route 'news' reads -1001, which route 'news' sends to\n"
            "{path}: route 'news' reads 77, which route 'news' sends to",
            id="reads-own-targets",
        ),
        pytest.param(
            "session: main\nroutes:\n"
            "  - {name: news, sources: {chats: [-1001]}, targets: [-1002]}\n"
            "  - {name: back, sources: {chats: [-1002]}, targets: [-1001]}\n",
            "route 'news' reads -1001, which route 'back' sends to\n"
            "{path}: route 'back' reads -1002, which route 'news' sends to",
            id="reads-another-routes-target",
        ),
        pytest.param(
            "session: main\nroutes:\n"
            "  - {name: news, sources: {chats: [-1001]}, targets: [-1002]}\n"
            "  - {name: news, sources: {chats: [-1003]}, targets: [-1001]}\n",
            "route names repeat: news\n{path}: route 1 reads -1001, which route 2 sends to",
            id="repeated-name-and-reads-a-target",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: news, sources: {chats: ['-1001']}, targets: [-1002]}\n",
            "route 'news': sources.chats.1: Input should be a valid integer",
            id="quoted-chat-id",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: news, sources: {chats: [-1001]}, targets: [-01002]}\n",
            "route 'news': targets.1: Input should be a valid integer",
            id="octal-number",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: news, sources: {chats: [-1001]}, targets: [-1:30]}\n",
            "route 'news': targets.1: Input should be a valid integer",
            id="sexagesimal-number",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: news, sources: {chats: [-1001]}, targets: [-1002], mode: copy}\n",
            "route 'news': mode: Extra inputs are not permitted",
            id="unknown-key",
        ),
        pytest.param(
            "session: main\nroutes: []\n",
            "the config has no routes",
            id="no-routes",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: news, sources: {chats: [-1001]}, targets: [0]}\n",
            "route 'news': targets.1: 0 is not a chat id",
            id="impossible-target-id",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: news, sources: {chats: [0]}, targets: [-1002]}\n",
            "route 'news': sources.chats.1: 0 is not a chat id",
            id="impossible-chat-id",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: news, sources: {chats: [-1001]}, targets: [-2000000000005]}\n",
            "route 'news': targets.1: -2000000000005 is a secret chat, which cannot forward or be forwarded to",
            id="secret-chat-id",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: '', sources: {chats: [-1001]}, targets: [-1002]}\n",
            "route 1: name: String should have at least 1 character",
            id="empty-route-name",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: news, sources: {folders: ['']}, targets: [-1002]}\n",
            "route 'news': sources.folders.1: String should have at least 1 character",
            id="empty-folder-name",
        ),
        pytest.param(
            "session: main/../other\nroutes:\n  - {name: news, sources: {chats: [-1001]}, targets: [-1002]}\n",
            "session: use only letters, digits, _ or -",
            id="session-path",
        ),
        pytest.param(
            "session: ''\nroutes:\n  - {name: news, sources: {chats: [-1001]}, targets: [-1002]}\n",
            "session: use only letters, digits, _ or -",
            id="session-empty",
        ),
        pytest.param(
            "session: main.v2\nroutes:\n  - {name: news, sources: {chats: [-1001]}, targets: [-1002]}\n",
            "session: use only letters, digits, _ or -",
            id="session-dot",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: news, sources: {chats: !!set {-1001: null}}, targets: [-1002]}\n",
            "route 'news': sources.chats: Input should be a valid array",
            id="yaml-set",
        ),
        pytest.param(
            "session: main\n!!binary aGk=: x\nroutes: []\n",
            "the config holds a value that is not plain text, numbers or lists:"
            " keys must be str, int, float, bool or None, not bytes",
            id="binary-key",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: '', sources: {chats: [-1001]}, targets: [0]}\n",
            "route 1: name: String should have at least 1 character\n{path}: route 1: targets.1: 0 is not a chat id",
            id="two-errors",
        ),
        pytest.param(
            "session: main\nroutes:\n"
            "  - {name: news, sources: {chats: [-1001]}, targets: [-1002]}\n"
            "  - {name: art, sources: {chats: [-1003]}, targets: []}\n",
            "route 'art': a route sends to at least one target",
            id="second-route-by-name",
        ),
        pytest.param(
            "session: main\nroutes:\n"
            "  - {name: news, sources: {chats: [-1001]}, targets: [-1002]}\n"
            "  - {name: news, sources: {chats: [-1003]}, targets: []}\n",
            "route 2: a route sends to at least one target",
            id="repeated-name-by-number",
        ),
        pytest.param(
            "session: main\nroutes:\n  - {name: 7, sources: {chats: [-1001]}, targets: [-1002]}\n",
            "route 1: name: Input should be a valid string",
            id="route-name-a-number",
        ),
        pytest.param(
            "session: main\nroutes:\n  - name: news\n    sources: {chats: [-1001]}\n    targets: [-1002]\n"
            "    targets: [-1003]\n",
            "line 6, column 5: targets is set twice",
            id="repeated-key",
        ),
        pytest.param(
            "session: &name [*name]\nroutes: []\n",
            "the config holds a value that is not plain text, numbers or lists: Circular reference detected",
            id="alias-to-itself",
        ),
        pytest.param(
            "session: main\nroutes:\n  - ? [a, b]\n    : x\n",
            "line 3, column 7: found unhashable key",
            id="list-as-key",
        ),
        pytest.param(
            "",
            "the config is empty",
            id="empty-file",
        ),
        pytest.param(
            "- session: main\n",
            "the config must have the keys session and routes",
            id="a-list",
        ),
        pytest.param(
            "session: main\nroutes: [\n",
            "line 3, column 1: expected the node content, but found '<stream end>'",
            id="unclosed-list",
        ),
        pytest.param(
            "session: [main\n",
            "line 2, column 1: expected ',' or ']', but got '<stream end>'",
            id="broken-yaml",
        ),
        pytest.param(
            "session: \x07\n",
            'unacceptable character #x0007: special characters are not allowed in "<unicode string>", position 9',
            id="control-character",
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

    assert str(raised.value) == f"{path}: not UTF-8 text"


def test_the_example_config_loads() -> None:
    config = load_config(_EXAMPLE)

    assert config.model_dump(mode="json") == snapshot(
        {
            "session": "main",
            "routes": [
                {
                    "name": "news",
                    "sources": {"chats": [-1001234567891, -1001234567890], "folders": []},
                    "targets": [-1009876543210, -1009876543211],
                },
                {"name": "art", "sources": {"chats": [], "folders": ["Art"]}, "targets": [-1009876543212]},
            ],
        }
    )


def test_a_name_yaml_reads_as_a_date_is_kept_as_written(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        text=(
            "session: 2026-01-01\nroutes:\n"
            "  - {name: news, sources: {folders: [2024-01-01T10:00:00Z]}, targets: [-1002]}\n"
        ),
    )

    config = load_config(path)

    assert config.session == "2026-01-01"
    assert config.routes[0].sources.folders == {"2024-01-01T10:00:00Z"}


def test_a_name_yaml_reads_as_a_yes_or_no_or_a_decimal_is_kept_as_written(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        text="session: yes\nroutes:\n  - {name: on, sources: {folders: [Off, No, 1.5, .inf]}, targets: [-1002]}\n",
    )

    config = load_config(path)

    assert config.model_dump() == {
        "session": "yes",
        "routes": (
            {
                "name": "on",
                "sources": {"chats": frozenset(), "folders": frozenset({"Off", "No", "1.5", ".inf"})},
                "targets": (-1002,),
            },
        ),
    }


def test_a_merge_key_may_set_a_key_again(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        text="""
session: main
routes:
  - &news {name: news, sources: {chats: [-1001]}, targets: [-1002]}
  - <<: *news
    name: art
    targets: [-1003]
""",
    )

    assert [(route.name, route.targets) for route in load_config(path).routes] == [
        ("news", (-1002,)),
        ("art", (-1003,)),
    ]


def test_a_target_set_twice_is_kept(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        text="session: main\nroutes:\n  - {name: news, sources: {chats: [-1001]}, targets: [-1002, -1002]}\n",
    )

    assert load_config(path).routes[0].targets == (-1002, -1002)


def test_a_number_with_a_plus_sign_is_read_as_a_number(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        text="session: main\nroutes:\n  - {name: news, sources: {chats: [+1001]}, targets: [-1002]}\n",
    )

    assert load_config(path).routes[0].sources.chats == frozenset({1001})


def test_a_number_with_underscores_keeps_its_digits(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        text="session: main\nroutes:\n  - {name: news, sources: {chats: [-100_1]}, targets: [-1_002]}\n",
    )

    route = load_config(path).routes[0]

    assert (route.sources.chats, route.targets) == (frozenset({-1001}), (-1002,))
