"""Reading the account's folders again while running, so a chat added to one is read and a chat taken out is not."""

import asyncio
from typing import TYPE_CHECKING, Final

import structlog
from pyrogram import raw
from pyrogram.handlers import RawUpdateHandler

from telegram_reposter.config import ConfigError
from telegram_reposter.folders import read_folder_chats
from telegram_reposter.sending import REQUEST_ERRORS
from telegram_reposter.sources import folder_names, reread_routes

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    import pyrogram

    from telegram_reposter.config import Route
    from telegram_reposter.reposting import Reposting
    from telegram_reposter.types import ChatIdType, FolderNameType

__all__ = [
    "FolderWatch",
    "add_folder_watch",
]

_logger = structlog.stdlib.get_logger(__name__)

# A folder update carries no `pts`, so Telegram never sends one again that came while the connection was down.
#  https://core.telegram.org/api/folders#folders
_REREAD_EVERY: Final[float] = 600.0

# `kurigram` hands an update to the first handler of a group that takes it, so the message handler's group
#  would lose a message to this one.
#  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/dispatcher.py#L494-L544
_HANDLER_GROUP: Final[int] = 1

_READ_ERRORS: Final[tuple[type[Exception], ...]] = (ConfigError, *REQUEST_ERRORS)

_FOLDER_UPDATES: Final[tuple[type[raw.base.Update], ...]] = (
    raw.types.UpdateDialogFilter,
    raw.types.UpdateDialogFilters,
)


class FolderWatch:
    """Hands `Reposting` the routes again when the chats of their folders change, or one of them is not read yet."""

    def __init__(
        self,
        client: pyrogram.Client,
        *,
        routes: Sequence[Route],
        reposting: Reposting,
    ) -> None:
        self._client = client
        self._routes = routes
        self._reposting = reposting
        self._changed = asyncio.Event()
        self._settled: Mapping[FolderNameType, frozenset[ChatIdType]] | None = None

    async def on_update(
        self,
        _client: pyrogram.Client,
        update: raw.base.Update,
        _users: Mapping[int, raw.base.User],
        _chats: Mapping[int, raw.base.Chat],
        /,
    ) -> None:
        if isinstance(update, _FOLDER_UPDATES):
            self._changed.set()

    async def run(self, *, every: float = _REREAD_EVERY) -> None:
        """Read the folders on each folder update and every `every` seconds; never returns while a route reads one."""
        if not folder_names(self._routes):
            return

        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self._tick(every))

            while True:
                await self._changed.wait()
                self._changed.clear()

                await self._reread()

    async def _tick(self, every: float) -> None:
        while True:
            await asyncio.sleep(every)
            self._changed.set()

    async def _reread(self) -> None:
        try:
            folder_chats = await read_folder_chats(
                self._client,
                names=folder_names(self._routes),
            )
        except _READ_ERRORS:
            _logger.exception("FolderWatch._reread.error")
            return

        if folder_chats == self._settled:
            return

        try:
            routes = await reread_routes(
                self._client,
                routes=self._routes,
                folder_chats=folder_chats,
                reading=self._reposting.read,
            )
        except _READ_ERRORS:
            _logger.exception("FolderWatch._reread.error")
            return

        await self._reposting.follow(routes)

        # A chat the paged read of the account's chats skipped is not read yet, so the next wake looks again.
        listed = frozenset().union(*folder_chats.values())
        targets = {target for route in self._routes for target in route.targets}
        self._settled = folder_chats if listed <= self._reposting.read | targets else None


def add_folder_watch(
    client: pyrogram.Client,
    *,
    routes: Sequence[Route],
    reposting: Reposting,
) -> FolderWatch:
    """Note each folder update from the next one on, for `FolderWatch.run` to read the folders again."""
    watch = FolderWatch(
        client,
        routes=routes,
        reposting=reposting,
    )

    client.add_handler(
        RawUpdateHandler(watch.on_update),
        group=_HANDLER_GROUP,
    )

    return watch
