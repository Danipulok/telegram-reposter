"""The chats each route reads, resolved at start and again when the account's folders change."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

import structlog

from telegram_reposter.config import ConfigError
from telegram_reposter.folders import read_folder_chats

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    import pyrogram

    from telegram_reposter.config import Route
    from telegram_reposter.types import ChatIdType, FolderNameType

__all__ = [
    "ResolvedRoute",
    "folder_names",
    "reread_routes",
    "resolve_routes",
]

_logger = structlog.stdlib.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ResolvedRoute:
    """A route with the chats it reads: its own chats and its folders' chats, never a target of any route."""

    route: Route
    chats: frozenset[ChatIdType]


async def resolve_routes(
    client: pyrogram.Client,
    *,
    routes: Sequence[Route],
) -> tuple[ResolvedRoute, ...]:
    """Resolve every route's chats at start, refusing a chat the account is not in and a route with nothing to read."""
    member = await _member_chats(client)
    if missing := _missing(routes, member=member):
        msg = (
            f"the account has no chat with these ids: {', '.join(map(str, missing))}; join each group and channel,"
            " and open a chat with each person or bot, first"
        )
        raise ConfigError(msg)

    resolved = _resolved(
        routes,
        member=member,
        folder_chats=await read_folder_chats(
            client,
            names=folder_names(routes),
        ),
    )

    if empty := [resolved_route.route.name for resolved_route in resolved if not resolved_route.chats]:
        msg = "\n".join(
            f"route {name!r} has nothing to read: it lists no chat or folder, or every chat it lists is a target"
            " or one the account left"
            for name in empty
        )
        raise ConfigError(msg)

    return resolved


async def reread_routes(
    client: pyrogram.Client,
    *,
    routes: Sequence[Route],
    folder_chats: Mapping[FolderNameType, frozenset[ChatIdType]],
    reading: frozenset[ChatIdType],
) -> tuple[ResolvedRoute, ...]:
    """Resolve every route's chats while running, from `folder_chats` just read: what is gone is logged, not refused."""
    member = await _member_chats(client)
    if missing := _missing(routes, member=member):
        _logger.warning("reread_routes.missing", chat_ids=missing)

    # The dialogs are paged from the last one's date, so a chat that gets a post meanwhile moves above the
    #  page being read and is skipped; one already being read is kept.
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/methods/chats/get_dialogs.py#L131-L133
    return _resolved(
        routes,
        member=member | reading,
        folder_chats=folder_chats,
    )


def folder_names(routes: Sequence[Route]) -> set[FolderNameType]:
    """The names of the folders `routes` read."""
    return {name for route in routes for name in route.sources.folders}


def _missing(
    routes: Sequence[Route],
    *,
    member: frozenset[ChatIdType],
) -> list[ChatIdType]:
    return sorted({chat for route in routes for chat in (*route.sources.chats, *route.targets)} - member)


def _resolved(
    routes: Sequence[Route],
    *,
    member: frozenset[ChatIdType],
    folder_chats: Mapping[FolderNameType, frozenset[ChatIdType]],
) -> tuple[ResolvedRoute, ...]:
    targets = {target for route in routes for target in route.targets}

    # A folder may still list a chat the account has left.
    return tuple(
        ResolvedRoute(
            route=route,
            chats=route.sources.chats.union(*(folder_chats[name] & member for name in route.sources.folders)) - targets,
        )
        for route in routes
    )


async def _member_chats(client: pyrogram.Client) -> frozenset[ChatIdType]:
    # The session file keeps a chat the account has left, so only the account's dialogs say where it
    #  is a member; reading them also stores the access hash every request to a chat needs. A dialog
    #  stays for a basic group the account left (`left`) and a chat it was removed or banned from.
    #  https://core.telegram.org/constructor/chat
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/types/user_and_chats/chat.py#L975-L983
    member: set[ChatIdType] = set()
    for from_archive in (False, True):
        async for dialog in client.get_dialogs(from_archive=from_archive):
            chat = dialog.chat
            if chat.id is None or chat.is_banned or chat.is_deactivated or getattr(chat.raw, "left", False):
                continue

            member.add(chat.id)

    return frozenset(member)
