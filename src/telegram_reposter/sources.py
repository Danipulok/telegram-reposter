"""The chats each route reads, resolved once at start."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from telegram_reposter.config import ConfigError
from telegram_reposter.folders import read_folder_chats

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pyrogram

    from telegram_reposter.config import Route
    from telegram_reposter.types import ChatIdType

__all__ = [
    "ResolvedRoute",
    "resolve_routes",
]


@dataclass(frozen=True, slots=True)
class ResolvedRoute:
    """A route with the chats it reads: its own chats and its folders' chats, never a target of any route."""

    route: Route
    chats: frozenset[ChatIdType]


@dataclass(frozen=True, slots=True)
class _Membership:
    """The chats the account is a member of, and those of them that restrict forwarding."""

    member: frozenset[ChatIdType]
    protected: frozenset[ChatIdType]


async def resolve_routes(
    client: pyrogram.Client,
    *,
    routes: Sequence[Route],
) -> tuple[ResolvedRoute, ...]:
    """Resolve every route's chats, reading the account's folders once for all of them."""
    membership = await _member_chats(client)
    if missing := sorted(
        {chat for route in routes for chat in (*route.sources.chats, *route.targets)} - membership.member,
    ):
        msg = (
            f"the account has no chat with these ids: {', '.join(map(str, missing))}; join each group and channel,"
            " and open a chat with each person or bot, first"
        )
        raise ConfigError(msg)

    if restricted := sorted({chat for route in routes for chat in route.sources.chats} & membership.protected):
        msg = f"these chats restrict forwarding, so their posts cannot be sent: {', '.join(map(str, restricted))}"
        raise ConfigError(msg)

    folder_chats = await read_folder_chats(
        client,
        names={name for route in routes for name in route.sources.folders},
    )
    targets = {target for route in routes for target in route.targets}

    # A folder may still list a chat the account has left, or one that restricts forwarding.
    readable: frozenset[ChatIdType] = membership.member - membership.protected
    resolved = tuple(
        ResolvedRoute(
            route=route,
            chats=route.sources.chats.union(*(folder_chats[name] & readable for name in route.sources.folders))
            - targets,
        )
        for route in routes
    )

    if empty := [resolved_route.route.name for resolved_route in resolved if not resolved_route.chats]:
        msg = "\n".join(
            f"route {name!r} has nothing to read: it lists no chat or folder, or every chat it lists is a target,"
            " one the account left, or one that restricts forwarding"
            for name in empty
        )
        raise ConfigError(msg)

    return resolved


async def _member_chats(client: pyrogram.Client) -> _Membership:
    # The session file keeps a chat the account has left, so only the account's dialogs say where it
    #  is a member; reading them also stores the access hash every request to a chat needs. A dialog
    #  stays for a basic group the account left (`left`) and a chat it was removed or banned from.
    #  https://core.telegram.org/constructor/chat
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/types/user_and_chats/chat.py#L975-L983
    member: set[ChatIdType] = set()
    protected: set[ChatIdType] = set()
    for from_archive in (False, True):
        async for dialog in client.get_dialogs(from_archive=from_archive):
            chat = dialog.chat
            if chat.id is None or chat.is_banned or chat.is_deactivated or getattr(chat.raw, "left", False):
                continue

            member.add(chat.id)
            if chat.has_protected_content:
                protected.add(chat.id)

    return _Membership(
        member=frozenset(member),
        protected=frozenset(protected),
    )
