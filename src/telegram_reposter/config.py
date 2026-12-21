"""The YAML config: one account and the routes it serves."""

import json
import re
from collections.abc import Hashable
from typing import TYPE_CHECKING, Annotated, Self, override

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, model_validator
from pyrogram import utils

from telegram_reposter.types import ChatIdType, FolderNameType, RouteNameType

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from _typeshed import Incomplete
    from pydantic_core import ErrorDetails

__all__ = [
    "Config",
    "ConfigError",
    "Route",
    "Sources",
    "load_config",
]


class ConfigError(Exception):
    """A config or account setting the user has to fix before the reposter can start."""


def _check_chat_id(chat_id: ChatIdType) -> ChatIdType:
    try:
        peer_type = utils.get_peer_type(chat_id)
    # An id no chat can have, such as `0`.
    except ValueError:
        msg = f"{chat_id} is not a chat id"
        raise ValueError(msg) from None

    if peer_type == "secret_chat":
        msg = f"{chat_id} is a secret chat, which cannot forward or be forwarded to"
        raise ValueError(msg)

    return chat_id


type _ChatIdType = Annotated[ChatIdType, AfterValidator(_check_chat_id)]


def _check_session(session: str) -> str:
    if not re.fullmatch(r"[\w-]+", session):
        msg: str = "use only letters, digits, _ or -"
        raise ValueError(msg)

    return session


class _StrictModel(BaseModel):
    model_config = ConfigDict(
        strict=True,
        extra="forbid",
    )


class Sources(_StrictModel):
    """Chats by id, and the account's folders by name; a folder adds the chats in it."""

    chats: frozenset[_ChatIdType] = frozenset()
    folders: frozenset[Annotated[FolderNameType, Field(min_length=1)]] = frozenset()

    @model_validator(mode="after")
    def _check_not_empty(self) -> Self:
        if not self.chats and not self.folders:
            msg: str = "a route reads at least one chat or folder"
            raise ValueError(msg)

        return self


class Route(_StrictModel):
    name: Annotated[RouteNameType, Field(min_length=1)]
    sources: Sources
    targets: tuple[_ChatIdType, ...]

    # Checked here, not by `Field(min_length=1)`: a target failing its own check would also be reported as no targets.
    @model_validator(mode="after")
    def _check_targets(self) -> Self:
        if not self.targets:
            msg: str = "a route sends to at least one target"
            raise ValueError(msg)

        return self


class Config(_StrictModel):
    session: Annotated[str, AfterValidator(_check_session)]
    routes: tuple[Route, ...]

    # Checked here, not by `Field(min_length=1)`: a route failing its own checks would also be reported as no routes.
    @model_validator(mode="after")
    def _check_routes(self) -> Self:
        if not self.routes:
            msg: str = "the config has no routes"
            raise ValueError(msg)

        names = [route.name for route in self.routes]
        problems: list[str] = [
            f"{_label(index, names=names)} reads {chat}, which {_label(sender_index, names=names)} sends to"
            for index, route in enumerate(self.routes)
            for chat in sorted(route.sources.chats)
            for sender_index, sender in enumerate(self.routes)
            if chat in sender.targets
        ]

        if repeated := sorted({name for name in names if names.count(name) > 1}):
            problems.insert(0, f"route names repeat: {', '.join(repeated)}")

        # One line each: `load_config` splits the message into lines.
        if problems:
            raise ValueError("\n".join(problems))

        return self


class _Loader(yaml.SafeLoader):
    """YAML that refuses a key set twice, and reads a date, or a number not in plain decimal, as the text written."""

    @override
    def construct_mapping(
        self,
        node: yaml.MappingNode,
        deep: bool = False,
    ) -> dict[Hashable, Incomplete]:
        seen: set[Hashable] = set()
        for key_node, _value_node in node.value:
            # A `<<` merge key copies another mapping in, and its keys may be set again on purpose.
            if key_node.tag == "tag:yaml.org,2002:merge":
                continue

            key = self.construct_object(key_node, deep=deep)
            # An unhashable key, such as a list, is left to PyYAML, which refuses it.
            if not isinstance(key, Hashable):
                continue

            if key in seen:
                msg = f"{key} is set twice"
                raise yaml.constructor.ConstructorError(None, None, msg, key_node.start_mark)

            seen.add(key)

        return super().construct_mapping(node, deep=deep)


# PyYAML turns `2024-01-01` into a `date`, `on` or `No` into a yes or no and `1.5` into a decimal, so a session
#  or folder named so would change its text, and reads `0777` as octal `511` and `1:30` as base 60 `90`, so an id
#  would change its number. No key takes a yes or no or a decimal. A number is decimal digits, with any `_` after
#  the first digit dropped; any other form stays text, refused where a number is needed.
#  https://github.com/yaml/pyyaml/blob/575f0e87bcc3b95f4df8da4aaddb0bef4e4553fc/lib/yaml/resolver.py#L170-L193
#  https://github.com/yaml/pyyaml/blob/575f0e87bcc3b95f4df8da4aaddb0bef4e4553fc/lib/yaml/resolver.py#L207-L214
_Loader.yaml_implicit_resolvers = {
    first: [
        (tag, pattern)
        for tag, pattern in resolvers
        if tag
        not in {
            "tag:yaml.org,2002:timestamp",
            "tag:yaml.org,2002:int",
            "tag:yaml.org,2002:bool",
            "tag:yaml.org,2002:float",
        }
    ]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:int",
    re.compile(r"^[-+]?(?:0|[1-9][0-9_]*)$"),
    list("-+0123456789"),
)


def load_config(path: Path) -> Config:
    """Read the YAML config at `path`; a `ConfigError` holds one line per problem."""
    try:
        raw = yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)  # noqa: S506
    except OSError as er:
        msg = f"{path}: {er.strerror}"
        raise ConfigError(msg) from er
    except UnicodeDecodeError as er:
        msg = f"{path}: not UTF-8 text"
        raise ConfigError(msg) from er
    except yaml.YAMLError as er:
        msg = f"{path}: {_describe_yaml(er)}"
        raise ConfigError(msg) from er

    if raw is None:
        msg = f"{path}: the config is empty"
        raise ConfigError(msg)

    if not isinstance(raw, dict):
        msg = f"{path}: the config must have the keys session and routes"
        raise ConfigError(msg)

    try:
        # A YAML set has no JSON form, so it goes in as text and is checked as text.
        text = json.dumps(raw, default=str)
    # A YAML alias that refers to itself, or a key such as `!!binary` that JSON has no form for.
    except (TypeError, ValueError) as er:
        msg = f"{path}: the config holds a value that is not plain text, numbers or lists: {er}"
        raise ConfigError(msg) from er

    try:
        # Strict JSON mode takes a YAML list for a `tuple` or `frozenset`, which strict Python mode refuses
        #  (`Input should be a valid tuple`), while still refusing a quoted chat id for an `int`.
        return Config.model_validate_json(text)
    except ValidationError as er:
        routes = raw.get("routes")
        names: list[str] = [
            route["name"] if isinstance(route, dict) and isinstance(route.get("name"), str) else ""
            for route in (routes if isinstance(routes, list) else [])
        ]
        msg = "\n".join(
            f"{path}: {line}"
            for error in er.errors(include_url=False)
            for line in _describe(error, names=names).splitlines()
        )
        raise ConfigError(msg) from er


def _describe(
    error: ErrorDetails,
    *,
    names: Sequence[str],
) -> str:
    """One line for `error`, naming a route as `_label` does."""
    message = error["msg"].removeprefix("Value error, ")

    match error["loc"]:
        case ("routes", int(index), *rest):
            label = _label(index, names=names)
            key = ".".join(str(part + 1) if isinstance(part, int) else part for part in rest)
            parts = [label, key] if key else [label]

        case location:
            parts = [".".join(str(part) for part in location)] if location else []

    return ": ".join([*parts, message])


def _label(
    index: int,
    *,
    names: Sequence[str],
) -> str:
    """The route at `index` of `names`, by a name no other route has, else by its number, counting from 1."""
    name = names[index]
    return f"route {name!r}" if name and names.count(name) == 1 else f"route {index + 1}"


def _describe_yaml(error: yaml.YAMLError) -> str:
    if isinstance(error, yaml.MarkedYAMLError) and error.problem_mark is not None:
        return f"line {error.problem_mark.line + 1}, column {error.problem_mark.column + 1}: {error.problem}"

    return " ".join(str(error).split())
