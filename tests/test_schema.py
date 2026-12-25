import json
from pathlib import Path
from typing import Final

import jsonschema
import pytest
import yaml

from telegram_reposter.config import ConfigError, load_config
from telegram_reposter.schema import config_schema

_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
_SCHEMA: Final[Path] = _ROOT / "schema" / "config.schema.json"
_EXAMPLE: Final[Path] = _ROOT / "config.example.yaml"


def _validator() -> jsonschema.Draft202012Validator:
    schema = json.loads(_SCHEMA.read_text(encoding="utf-8"))
    return jsonschema.Draft202012Validator(schema)


def test_the_committed_schema_is_current() -> None:
    committed = json.loads(_SCHEMA.read_text(encoding="utf-8"))

    assert committed == config_schema(), "schema/config.schema.json is stale: run `just schema`"


def test_the_schema_leaves_python_patterns_unchecked() -> None:
    # An editor runs a pattern as ECMAScript, which refuses Python's `(?i)` and reads `\\w` as Latin only.
    text = _SCHEMA.read_text(encoding="utf-8")

    assert '"format": "regex"' not in text
    assert '"pattern"' not in text


def test_the_example_config_matches_the_schema() -> None:
    _validator().validate(yaml.safe_load(_EXAMPLE.read_text(encoding="utf-8")))


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            """
session: main
defaults:
  mode: copy
  sources: {folders: [Art]}
presets:
  first:
    template: {text: "{text}{signature}", signatures: [A]}
  second:
    template: {signatures: [B]}
routes:
  - name: art
    use: [first, second]
    targets: [-1002]
""",
            id="layers-split-a-route",
        ),
        pytest.param(
            """
session: main
presets:
  signed:
    mode: copy
    template: {text: "{text}!"}
    replace_words: {a: b}
routes:
  - name: art
    use: [signed]
    template: null
    replace_words: null
    sources: {chats: [-1001]}
    targets: [-1002]
""",
            id="null-takes-back-a-mapping",
        ),
        pytest.param(
            """
session: main
routes:
  - name: feed
    targets: [-1002]
    each:
      art: {sources: {chats: [-1001]}}
      news: {sources: {folders: [News]}}
""",
            id="family",
        ),
        pytest.param(
            """
session: главный
defaults:
presets:
routes:
  - name: feed
    sources: {folders: [News]}
    each:
      art:
      news: {targets: [-1003]}
    targets: [-1002]
""",
            id="empty-layers",
        ),
        pytest.param(
            """
session: main
presets:
  quiet:
routes:
  - name: feed
    use: [quiet]
    sources: {folders: [News]}
    targets: [-1002]
""",
            id="empty-preset",
        ),
        pytest.param(
            """
session: main
presets:
  art: {sources: {folders: [Art]}}
routes:
  - name: feed
    use: [art]
    sources: null
    targets: [-1002]
    each:
      a: {sources: {chats: [-1001]}}
""",
            id="sources-null-then-family",
        ),
        pytest.param(
            """
session: main
routes:
  - name: feed
    sources: {chats: [-1001, -1001], folders: [Art, Art]}
    skip_tags: [ad, ad]
    targets: [-1002]
""",
            id="repeated-items",
        ),
    ],
)
def test_a_config_the_reposter_loads_matches_the_schema(
    tmp_path: Path,
    *,
    text: str,
) -> None:
    path: Path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    load_config(path)

    _validator().validate(yaml.safe_load(text))


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            """
routes:
  - {name: art, sources: {chats: [-1001]}, targets: [-1002]}
""",
            id="no-session",
        ),
        pytest.param(
            """
session: main
routes:
  - {sources: {chats: [-1001]}, targets: [-1002]}
""",
            id="route-without-name",
        ),
        pytest.param(
            """
session: main
defaults: {name: art}
routes:
  - {name: art, sources: {chats: [-1001]}, targets: [-1002]}
""",
            id="name-in-defaults",
        ),
        pytest.param(
            """
session: main
presets:
  p: {target: [-1002]}
routes:
  - {name: art, use: [p], sources: {chats: [-1001]}, targets: [-1002]}
""",
            id="unknown-key-in-a-preset",
        ),
        pytest.param(
            """
session: main
presets:
  p: {mode: copy}
routes:
  - {name: art, use: [p, p], sources: {chats: [-1001]}, targets: [-1002]}
""",
            id="preset-used-twice",
        ),
        pytest.param(
            """
session: main
presets:
  1: {mode: copy}
routes:
  - {name: art, use: ["1"], sources: {chats: [-1001]}, targets: [-1002]}
""",
            id="numeric-preset-name",
        ),
        pytest.param(
            """
session: main
routes:
  - {name: art, sources: {chats: [-1001]}, targets: [-1002], mode: copy, replace_words: {2024: "2025"}}
""",
            id="numeric-replaced-word",
        ),
        pytest.param(
            """
session: main
routes:
  - {name: art, sources: {chats: [-1001]}, targets: [-1002], mode: copy, replace_words: {"": b}}
""",
            id="empty-replaced-word",
        ),
        pytest.param(
            """
session: main
routes:
  - {name: art, sources: {chats: [-1001]}, targets: [-1002], mode: copy, replace_patterns: {2024: "2025"}}
""",
            id="numeric-replaced-pattern",
        ),
        pytest.param(
            """
session: main
chats:
  1: -1001
routes:
  - {name: art, sources: {chats: [-1001]}, targets: [-1002]}
""",
            id="numeric-chat-name",
        ),
        pytest.param(
            """
session: main
routes:
  - {name: art, targets: [-1002], each: {}}
""",
            id="empty-family",
        ),
        pytest.param(
            """
session: main
routes:
  - {name: art, sources: {chats: [-1001]}, targets: [-1002], target: [-1003]}
""",
            id="unknown-key-in-a-route",
        ),
        pytest.param(
            """
session: main
routes:
  - {name: art, targets: [-1002], each: {a: {sources: {chats: [-1001]}, target: [-1003]}}}
""",
            id="unknown-key-in-a-family-member",
        ),
        pytest.param(
            """
session: main
defaults:
  targets: [-1002]
routes:
  - {name: art, sources: {chats: [-1001]}, targets: null}
""",
            id="null-over-a-list",
        ),
        pytest.param(
            """
session: main
presets:
  "1": {mode: copy}
routes:
  - {name: art, use: [1], sources: {chats: [-1001]}, targets: [-1002]}
""",
            id="number-in-use",
        ),
    ],
)
def test_a_config_the_reposter_refuses_fails_the_schema(
    tmp_path: Path,
    *,
    text: str,
) -> None:
    path: Path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")

    with pytest.raises(ConfigError):
        load_config(path)

    with pytest.raises(jsonschema.ValidationError):
        _validator().validate(yaml.safe_load(text))
