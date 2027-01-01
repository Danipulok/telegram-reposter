"""The YAML config: one account and the routes it serves."""

import copy
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Final, Self, override

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, GetPydanticSchema, ValidationError, model_validator
from pydantic_core import core_schema
from pyrogram import raw

from telegram_reposter.formatted import FormattedText, parsed_html
from telegram_reposter.types import ChatIdType, FolderNameType, RouteNameType

if TYPE_CHECKING:
    from collections.abc import Hashable, Sequence
    from pathlib import Path

    from _typeshed import Incomplete
    from pydantic_core import ErrorDetails

__all__ = [
    "PLACEHOLDER",
    "Config",
    "ConfigError",
    "Mode",
    "Rich",
    "Route",
    "Sources",
    "Template",
    "load_config",
]

# A text in Telegram's HTML style, parsed once as the config loads.
type _HtmlType = Annotated[
    FormattedText,
    GetPydanticSchema(
        lambda _source, _handler: core_schema.no_info_after_validator_function(
            parsed_html,
            core_schema.str_schema(),
            serialization=core_schema.simple_ser_schema("any"),
        ),
    ),
]

PLACEHOLDER: Final[re.Pattern[str]] = re.compile(r"\{(\w+)\}")


class ConfigError(Exception):
    """A config or account setting the user has to fix before the reposter can start."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Sources(_Model):
    """Chats by id, and the account's folders by name; a folder adds the chats in it."""

    chats: frozenset[ChatIdType] = frozenset()
    folders: frozenset[FolderNameType] = frozenset()


class Mode(StrEnum):
    """How a route sends a post: a forward keeps its "Forwarded from" header, a copy is the account's own message."""

    FORWARD = "forward"
    COPY = "copy"


class Rich(StrEnum):
    """How a route sends a rich message: whole, its blocks as ordinary messages in order, or its photos and videos as
    albums under its whole text."""

    WHOLE = "whole"
    MESSAGES = "messages"
    ALBUMS = "albums"


def _bare_tags(tags: frozenset[str]) -> frozenset[str]:
    return frozenset(tag.removeprefix("#").casefold() for tag in tags)


def _valid_replacements(replacements: dict[re.Pattern[str], str]) -> dict[re.Pattern[str], str]:
    # A replacement naming a group its pattern lacks would fail on the first post the pattern matches.
    for pattern, replacement in replacements.items():
        try:
            pattern.sub(replacement, "")

        # Neither is a `ValueError`, so pydantic would let them through without the route: `re.error` for a bad
        #  reference, `IndexError` for an unknown group name.
        except (re.error, IndexError) as er:
            msg = f"{pattern.pattern}: {er}"
            raise ValueError(msg) from er

    return replacements


class Template(_Model):
    """The HTML a copy is wrapped in, its placeholders filled per post."""

    text: _HtmlType
    signatures: tuple[_HtmlType, ...] = ()
    origin: _HtmlType = Field(
        default="\n\n↓ from {chat}",
        validate_default=True,
    )

    author: _HtmlType = Field(
        default="<b>{name}</b>\n",
        validate_default=True,
    )

    @model_validator(mode="after")
    def _known_placeholders(self) -> Self:
        names = _placeholders(self.text)
        if "text" not in names:
            msg: str = "text needs {text}, or every post would lose its own text"
            raise ValueError(msg)

        _refuse_unknown(
            "text",
            piece=self.text,
            known={"text", "signature", "origin", "author"},
        )

        _refuse_unknown(
            "origin",
            piece=self.origin,
            known={"chat"},
        )

        _refuse_unknown(
            "author",
            piece=self.author,
            known={"name"},
        )

        for signature in self.signatures:
            _refuse_unknown(
                "signatures",
                piece=signature,
                known=set(),
            )

        if ("signature" in names) != bool(self.signatures):
            msg = "{signature} in text and a non-empty signatures go together"
            raise ValueError(msg)

        return self


def _placeholders(piece: FormattedText) -> set[str]:
    return {match[1] for match in PLACEHOLDER.finditer(piece.text)}


def _refuse_unknown(
    key: str,
    *,
    piece: FormattedText,
    known: set[str],
) -> None:
    if unknown := _placeholders(piece) - known:
        msg = f"{key} has {', '.join(f'{{{name}}}' for name in sorted(unknown))}, which names nothing"
        raise ValueError(msg)

    for entity in piece.entities:
        if isinstance(entity, raw.types.MessageEntityTextUrl) and PLACEHOLDER.search(entity.url):
            msg = f"{key} has a placeholder in a link's address, where nothing fills it"
            raise ValueError(msg)


class Route(_Model):
    name: RouteNameType
    sources: Sources
    targets: tuple[ChatIdType, ...]
    mode: Mode = Mode.FORWARD
    initial_posts: Annotated[int, Field(ge=0)] = 0
    skip_tags: Annotated[frozenset[str], AfterValidator(_bare_tags)] = frozenset()
    skip_patterns: tuple[re.Pattern[str], ...] = ()
    skip_link_patterns: tuple[re.Pattern[str], ...] = ()
    only_patterns: tuple[re.Pattern[str], ...] = ()
    replace_words: dict[Annotated[str, Field(min_length=1)], str] = Field(default_factory=dict)
    replace_patterns: Annotated[dict[re.Pattern[str], str], AfterValidator(_valid_replacements)] = Field(
        default_factory=dict,
    )

    template: Template | None = None
    rich: Rich = Rich.WHOLE

    @model_validator(mode="after")
    def _rewrite_only_copies(self) -> Self:
        if (
            self.replace_words or self.replace_patterns or self.template is not None or self.rich is not Rich.WHOLE
        ) and self.mode is Mode.FORWARD:
            msg: str = (
                "replace_words, replace_patterns, template and rich need `mode: copy`,"
                " since a forward keeps the post as it is"
            )

            raise ValueError(msg)

        return self


class Config(_Model):
    # The session file is `<session>.session` beside the config, so the name holds no path.
    session: Annotated[str, Field(pattern=r"^[\w-]+$")]
    routes: tuple[Route, ...]

    # A libpq connection string; without it the deliveries stay in a SQLite file beside the config.
    postgres: str | None = None

    # Nothing reads it: it is where the user names chat ids as YAML anchors before the routes use them.
    chats: dict[str, ChatIdType] = Field(default_factory=dict)

    # `resolve_routes` finds the same after a login, together with what only Telegram knows: folders and chats left.
    @model_validator(mode="after")
    def _every_route_reads(self) -> Self:
        targets = {target for route in self.routes for target in route.targets}
        idle = [route.name for route in self.routes if not route.sources.folders and route.sources.chats <= targets]

        if idle:
            msg = (
                "a route has nothing to read when it lists no folder and every chat it lists is a target:"
                f" {', '.join(map(repr, idle))}"
            )

            raise ValueError(msg)

        return self


class _Loader(yaml.SafeLoader):
    """YAML that refuses a key set twice, which PyYAML would replace with the last one, and says where a value fails.

    A route copied without its `- ` merges into the route above it, and that route is lost.
    """

    @override
    def construct_mapping(
        self,
        node: yaml.MappingNode,
        deep: bool = False,
    ) -> dict[Hashable, Incomplete]:
        seen: set[str] = set()
        for key_node, _value_node in node.value:
            if not isinstance(key_node, yaml.ScalarNode):
                msg: str = (
                    "a value that starts with { or [ needs quotes,"
                    ' and a placeholder has one pair of braces, such as "{text}"'
                )

                raise yaml.constructor.ConstructorError(None, None, msg, key_node.start_mark)

            if key_node.value in seen:
                msg = f"{key_node.value} is set twice"
                raise yaml.constructor.ConstructorError(None, None, msg, key_node.start_mark)

            seen.add(key_node.value)

        return super().construct_mapping(node, deep=deep)

    @override
    def construct_object(
        self,
        node: yaml.Node,
        deep: bool = False,
    ) -> Incomplete:
        try:
            return super().construct_object(node, deep=deep)
        # An unquoted value shaped like a date that does not exist, such as `2026-02-30`, raises a bare `ValueError`.
        #  https://github.com/yaml/pyyaml/blob/49e3d3a50246d84656b8670c10a5256119be9de8/lib/yaml/constructor.py#L353
        except ValueError as er:
            msg = f"{er}; put the value in quotes if it is no date"
            raise yaml.constructor.ConstructorError(None, None, msg, node.start_mark) from er


@dataclass(frozen=True, slots=True, kw_only=True)
class _Route:
    """A route as merged from its layers, with the entry of the file it came from and the layer behind each key."""

    values: Incomplete
    entry: int
    layers: tuple[str, ...]
    setters: dict[tuple[Hashable, ...], str]

    def source(self, location: Sequence[Hashable]) -> str | None:
        """Which layer set the key at `location`, else the layers that set a key inside it, else `None`."""
        key = tuple(location)
        for end in range(len(key), 0, -1):
            if (label := self.setters.get(key[:end])) is not None:
                return f"set by {label}"

        inside = {label for path, label in self.setters.items() if path[: len(key)] == key}
        labels = [layer for layer in self.layers if layer in inside]
        if not labels:
            return None

        return f"set by {labels[0]}" if len(labels) == 1 else f"merged from {', '.join(labels)}"


@dataclass(frozen=True, slots=True, kw_only=True)
class _Expansion:
    config: Incomplete
    routes: tuple[_Route, ...]


def load_config(path: Path) -> Config:
    """Read the YAML config at `path`; a `ConfigError` holds one line per problem."""
    try:
        with path.open("rb") as file:
            raw = yaml.load(file, Loader=_Loader)  # noqa: S506
    except OSError as er:
        msg = f"{path}: {er.strerror}"
        raise ConfigError(msg) from er
    except yaml.YAMLError as er:
        msg = f"{path}: {er}"
        raise ConfigError(msg) from er

    try:
        expansion = _expanded(raw, path=path)
    # Two layers each holding a mapping that contains itself merge without end.
    except RecursionError as er:
        msg = f"{path}: a YAML anchor is used inside the mapping it names"
        raise ConfigError(msg) from er

    try:
        return Config.model_validate(expansion.config)
    except ValidationError as er:
        msg = "\n".join(
            f"{path}: {_describe(error, routes=expansion.routes)}" for error in er.errors(include_url=False)
        )

        raise ConfigError(msg) from er


def _expanded(
    raw: Incomplete,
    *,
    path: Path,
) -> _Expansion:
    """`raw` with `defaults` and `presets` merged into every route, and each `each` entry made into its routes."""
    if not isinstance(raw, dict):
        return _Expansion(
            config=raw,
            routes=(),
        )

    config = dict(raw)
    problems: list[str] = []
    defaults = _layer(
        config.pop("defaults", None),
        where="defaults",
        problems=problems,
    )

    presets: dict[Hashable, dict[Hashable, Incomplete]] = {}
    named = config.pop("presets", None)
    if named is not None and not isinstance(named, dict):
        problems.append("presets: should be a mapping of preset names to route keys")

    if isinstance(named, dict):
        presets = {
            name: _layer(
                preset,
                where=f"presets.{name}",
                problems=problems,
            )
            for name, preset in named.items()
        }

    routes: list[_Route] = []
    entries = config.get("routes")
    if isinstance(entries, list):
        for index, entry in enumerate(entries):
            routes += _routes_of(
                entry,
                index=index,
                defaults=defaults,
                presets=presets,
                problems=problems,
            )

        config["routes"] = [route.values for route in routes]

    if problems:
        msg = "\n".join(f"{path}: {problem}" for problem in problems)
        raise ConfigError(msg)

    return _Expansion(
        config=config,
        routes=tuple(routes),
    )


def _layer(
    raw: Incomplete,
    *,
    where: str,
    problems: list[str],
) -> dict[Hashable, Incomplete]:
    if raw is None:
        return {}

    if not isinstance(raw, dict):
        problems.append(f"{where}: should be a mapping of route keys")
        return {}

    for key in raw:
        if key in {"name", "use", "each"}:
            problems.append(f"{where}.{key}: only a route can set this key")
            continue

        if key not in Route.model_fields:
            problems.append(f"{where}.{key}: no route has this key")

    return raw


def _routes_of(
    entry: Incomplete,
    *,
    index: int,
    defaults: dict[Hashable, Incomplete],
    presets: dict[Hashable, dict[Hashable, Incomplete]],
    problems: list[str],
) -> list[_Route]:
    if not isinstance(entry, dict):
        route = _Route(
            values=entry,
            entry=index,
            layers=("the route",),
            setters={},
        )

        return [route]

    where = f"routes.{index + 1}"
    own = dict(entry)
    use = own.pop("use", [])
    if not isinstance(use, list) or not all(isinstance(name, str) for name in use):
        problems.append(f"{where}.use: should be a list of preset names")
        use = []

    layers: dict[str, dict[Hashable, Incomplete]] = {"defaults": defaults} if defaults else {}
    for position, name in enumerate(use):
        if name in use[:position]:
            problems.append(f"{where}.use: names the preset {name} twice")
            continue

        if name not in presets:
            problems.append(f"{where}.use: no preset is named {name}")
            continue

        layers[f"preset {name}"] = presets[name]

    layers["the route"] = own
    if "each" not in own:
        return [
            _merged(
                layers,
                entry=index,
                name=own.get("name"),
                problems=problems,
            )
        ]

    family = own.pop("each")
    if not isinstance(family, dict) or not family:
        problems.append(f"{where}.each: should be a mapping of names to what each of their routes sets")
        return []

    family_name = own.get("name")
    routes: list[_Route] = []
    for key, member in family.items():
        member_layer = _layer(
            member,
            where=f"{where}.each.{key}",
            problems=problems,
        )

        route = _merged(
            {**layers, f"each.{key}": member_layer},
            entry=index,
            name=f"{family_name}-{key}" if isinstance(family_name, str) else family_name,
            problems=problems,
        )

        routes.append(route)

    return routes


def _merged(
    layers: dict[str, dict[Hashable, Incomplete]],
    *,
    entry: int,
    name: Incomplete,
    problems: list[str],
) -> _Route:
    values: dict[Hashable, Incomplete] = {}
    setters: dict[tuple[Hashable, ...], str] = {}
    for label, layer in layers.items():
        refused = _merge(
            values,
            layer=layer,
            label=label,
            setters=setters,
            path=(),
        )

        for location in refused:
            dotted = ".".join([_heading(entry, name=name), *map(str, location)])
            problems.append(f"{dotted}: null takes back only a mapping; {label} sets it, write [] to empty a list")

    if isinstance(name, str):
        values["name"] = name

    return _Route(
        values=values,
        entry=entry,
        layers=tuple(layers),
        setters=setters,
    )


def _merge(
    values: dict[Hashable, Incomplete],
    *,
    layer: dict[Hashable, Incomplete],
    label: str,
    setters: dict[tuple[Hashable, ...], str],
    path: tuple[Hashable, ...],
) -> list[tuple[Hashable, ...]]:
    """Merge `layer` into `values` key by key and return where a `null` fell on a list or a value."""
    refused: list[tuple[Hashable, ...]] = []
    for key, value in layer.items():
        location = (*path, key)
        current = values.get(key)
        if isinstance(value, dict) and isinstance(current, dict):
            if (earlier := setters.pop(location, None)) is not None:
                setters.update({(*location, child): earlier for child in current})

            refused += _merge(
                current,
                layer=value,
                label=label,
                setters=setters,
                path=location,
            )

            continue

        if isinstance(current, dict):
            setters.pop(location, None)
            _forget(
                setters,
                mapping=current,
                path=location,
            )

        if value is None and isinstance(current, dict):
            del values[key]
            continue

        # A filter lost to an unquoted `#` reads as `null`, so it must not empty a list in silence.
        if value is None and current is not None:
            refused.append(location)
            continue

        values[key] = copy.deepcopy(value)
        setters[location] = label

    return refused


def _forget(
    setters: dict[tuple[Hashable, ...], str],
    *,
    mapping: dict[Hashable, Incomplete],
    path: tuple[Hashable, ...],
) -> None:
    """Drop the setter of every path inside `mapping`, which sits at `path`."""
    for key, value in mapping.items():
        location = (*path, key)
        setters.pop(location, None)
        if isinstance(value, dict):
            _forget(
                setters,
                mapping=value,
                path=location,
            )


def _describe(
    error: ErrorDetails,
    *,
    routes: Sequence[_Route],
) -> str:
    match error["loc"]:
        case ("routes", int() as index, *rest) if routes:
            route = routes[index]
        case location:
            return _line(location, message=error["msg"])

    if len(route.layers) == 1:
        return _line(("routes", route.entry, *rest), message=error["msg"])

    heading = _heading(route.entry, name=route.values.get("name"))
    line = f"{'.'.join([heading, *_parts(rest)])}: {error['msg']}"

    source = route.source(rest)
    return line if source is None else f"{line} ({source})"


def _line(
    location: Sequence[str | int],
    *,
    message: str,
) -> str:
    return f"{'.'.join(_parts(location))}: {message}" if location else message


def _heading(
    entry: int,
    *,
    name: Incomplete,
) -> str:
    return f"routes.{entry + 1} ({name})" if isinstance(name, str) else f"routes.{entry + 1}"


def _parts(location: Sequence[str | int]) -> list[str]:
    # A position in a list is counted from 1, as a person counts the routes in the file.
    return [str(part + 1) if isinstance(part, int) else part for part in location]
