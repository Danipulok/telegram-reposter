"""The JSON Schema of the config file as a user writes it, for an editor to complete and check.

`Config` describes the routes once `defaults`, `presets` and `each` are merged into them, so its own schema
would refuse every file using them. Here every route key may be left to another layer, a layer may write
`null` over a mapping an earlier one set, and a layer left empty is `null` too. Run as
`python -m telegram_reposter.schema` to print it.
"""

import json
import sys
from typing import TYPE_CHECKING, Final

from telegram_reposter.config import Config

if TYPE_CHECKING:
    from _typeshed import Incomplete

__all__ = ["config_schema"]

_DEFINITIONS: Final[str] = "#/$defs/"
_KEYS: Final[str] = "RouteKeys"


def config_schema() -> dict[str, Incomplete]:
    """The schema of the config file, `defaults`, `presets` and route families included."""
    schema = Config.model_json_schema()
    _match_the_loader(schema)

    definitions = schema["$defs"]
    route = definitions.pop("Route")
    keys = route["properties"]
    name = keys.pop("name")

    for key, value in keys.items():
        if _is_mapping(value, definitions=definitions):
            keys[key] = {"anyOf": [value, {"type": "null"}]}

    for definition in definitions.values():
        definition.pop("required", None)

    layer_reference = {
        "anyOf": [
            {"$ref": f"{_DEFINITIONS}{_KEYS}"},
            {"type": "null"},
        ],
    }

    definitions[_KEYS] = {
        "type": "object",
        "properties": keys,
        "additionalProperties": False,
    }

    entry_keys = {"name": name, **keys}
    entry_keys["use"] = {
        "type": "array",
        "items": {"type": "string"},
        "uniqueItems": True,
    }

    entry_keys["each"] = {
        "type": "object",
        "additionalProperties": layer_reference,
        "minProperties": 1,
    }

    definitions["Route"] = {
        "type": "object",
        "properties": entry_keys,
        "required": ["name"],
        "additionalProperties": False,
    }

    schema["properties"]["defaults"] = layer_reference
    schema["properties"]["presets"] = {
        "type": ["object", "null"],
        "propertyNames": {"type": "string"},
        "additionalProperties": layer_reference,
    }

    return {"$schema": "https://json-schema.org/draft/2020-12/schema", **schema}


def _is_mapping(
    value: dict[str, Incomplete],
    *,
    definitions: dict[str, Incomplete],
) -> bool:
    reference: str | None = value.get("$ref")
    if reference is not None:
        value = definitions[reference.removeprefix(_DEFINITIONS)]

    return bool(value.get("type") == "object")


def _match_the_loader(schema: Incomplete) -> None:
    # A JSON Schema regex is ECMAScript, which refuses Python's `(?i)` (`check-jsonschema` reported
    #  `'(?i)\\butm_campaign=promo\\b' is not a 'regex'` on the example) and reads `\w` as Latin only
    #  (`node -e 'console.log(/^[\w-]+$/.test("главный"))'` prints `false`), so a Cyrillic session name looked wrong.
    #  A `frozenset` field comes out as `uniqueItems`, while the loader keeps one copy of a repeated item.
    #  The loader refuses a key YAML reads as a number (`2024:`) in a mapping of names, which JSON Schema allows.
    if isinstance(schema, list):
        for item in schema:
            _match_the_loader(item)

    if not isinstance(schema, dict):
        return

    if schema.get("format") == "regex":
        del schema["format"]

    if schema.get("type") == "string":
        schema.pop("pattern", None)

    if schema.get("type") == "array":
        schema.pop("uniqueItems", None)

    if isinstance(schema.get("additionalProperties"), dict):
        schema.setdefault("propertyNames", {})["type"] = "string"

    for value in schema.values():
        _match_the_loader(value)


if __name__ == "__main__":
    text = json.dumps(
        config_schema(),
        indent=2,
    )

    sys.stdout.write(f"{text}\n")
