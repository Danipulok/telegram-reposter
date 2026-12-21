"""The chats in the account's chat folders."""

from typing import TYPE_CHECKING

from pyrogram import raw, utils

from telegram_reposter.config import ConfigError

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    import pyrogram

    from telegram_reposter.types import ChatIdType, FolderNameType

__all__ = [
    "read_folder_chats",
]

type _FolderType = raw.types.DialogFilter | raw.types.DialogFilterChatlist


async def read_folder_chats(
    client: pyrogram.Client,
    *,
    names: Collection[FolderNameType],
) -> dict[FolderNameType, frozenset[ChatIdType]]:
    """Map each named folder of the account to the chats added to it, the account's own included.

    `kurigram`'s `get_folders` is not used: it asks for the chats of every folder, and Telegram
    answered later requests with a 30 s flood wait.
    https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/methods/chats/get_folders.py#L62-L70
    """
    if not names:
        return {}

    result = await client.invoke(raw.functions.messages.GetDialogFilters())
    folders = [
        folder
        for folder in result.filters
        if isinstance(folder, raw.types.DialogFilter | raw.types.DialogFilterChatlist)
    ]

    return {
        name: await _chat_ids(
            client,
            peers=_peers(_only_folder(folders, name=name)),
        )
        for name in sorted(names)
    }


def _only_folder(
    folders: Sequence[_FolderType],
    *,
    name: FolderNameType,
) -> _FolderType:
    matching = [folder for folder in folders if folder.title.text == name]
    if not matching:
        msg = f"folder {name!r}: the account has no folder with this name"
        raise ConfigError(msg)

    if len(matching) > 1:
        msg = f"folder {name!r}: the account has {len(matching)} folders with this name, and a route needs exactly one"
        raise ConfigError(msg)

    return matching[0]


def _peers(folder: _FolderType) -> list[raw.base.InputPeer]:
    # Chats a rule picks change as the account reads, mutes and archives, so only a folder whose
    #  chats were added one by one has a set a route can hold. A shared folder has no rules.
    if isinstance(folder, raw.types.DialogFilter):
        rules = {
            "contacts": folder.contacts,
            "non-contacts": folder.non_contacts,
            "bots": folder.bots,
            "groups": folder.groups,
            "channels": folder.broadcasts,
            "exclude muted": folder.exclude_muted,
            "exclude read": folder.exclude_read,
            "exclude archived": folder.exclude_archived,
        }

        if used := [rule for rule, enabled in rules.items() if enabled]:
            msg = (
                f"folder {folder.title.text!r} picks chats by type or excludes some ({', '.join(used)});"
                " turn those off in Telegram and add its chats one by one"
            )
            raise ConfigError(msg)

    return [*folder.pinned_peers, *folder.include_peers]


async def _chat_ids(
    client: pyrogram.Client,
    *,
    peers: Sequence[raw.base.InputPeer],
) -> frozenset[ChatIdType]:
    chats = {utils.get_peer_id(peer) for peer in peers if not isinstance(peer, raw.types.InputPeerSelf)}

    # Saved Messages is the account's own chat, and `get_peer_id` raises on its peer.
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/utils/peers.py#L88-L99
    if any(isinstance(peer, raw.types.InputPeerSelf) for peer in peers):
        chats.add((await client.get_me()).id)

    return frozenset(chats)
