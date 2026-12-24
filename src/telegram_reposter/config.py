"""The YAML config: one account and the routes it serves."""

import re
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Final, Self, override

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, GetPydanticSchema, ValidationError, model_validator
from pydantic_core import core_schema
from pyrogram import raw

from telegram_reposter.formatted import FormattedText, parsed_html
from telegram_reposter.types import ChatIdType, FolderNameType, RouteNameType

if TYPE_CHECKING:
    from collections.abc import Hashable
    from pathlib import Path

    from _typeshed import Incomplete
    from pydantic_core import ErrorDetails

__all__ = [
    "PLACEHOLDER",
    "Config",
    "ConfigError",
    "Mode",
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
    origin: _HtmlType = parsed_html("\n\n↓ from {chat}")
    author: _HtmlType = parsed_html("<b>{name}</b>\n")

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

    @model_validator(mode="after")
    def _rewrite_only_copies(self) -> Self:
        if (self.replace_words or self.replace_patterns or self.template is not None) and self.mode is Mode.FORWARD:
            msg: str = (
                "replace_words, replace_patterns and template need `mode: copy`,"
                " since a forward keeps the text as it is"
            )

            raise ValueError(msg)

        return self


class Config(_Model):
    # The session file is `<session>.session` beside the config, so the name holds no path.
    session: Annotated[str, Field(pattern=r"^[\w-]+$")]
    routes: tuple[Route, ...]


class _Loader(yaml.SafeLoader):
    """YAML that refuses a key set twice, which PyYAML would replace with the last one.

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
            if key_node.value in seen:
                msg = f"{key_node.value} is set twice"
                raise yaml.constructor.ConstructorError(None, None, msg, key_node.start_mark)

            seen.add(key_node.value)

        return super().construct_mapping(node, deep=deep)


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
        return Config.model_validate(raw)
    except ValidationError as er:
        msg = "\n".join(f"{path}: {_describe(error)}" for error in er.errors(include_url=False))
        raise ConfigError(msg) from er


def _describe(error: ErrorDetails) -> str:
    # A position in a list is counted from 1, as a person counts the routes in the file.
    location = ".".join(str(part + 1) if isinstance(part, int) else part for part in error["loc"])
    return f"{location}: {error['msg']}" if location else error["msg"]
