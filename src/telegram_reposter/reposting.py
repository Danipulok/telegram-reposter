"""Each post of a chat a route reads, sent to every target of the route: what came while stopped, then new ones."""

import asyncio
from collections import deque
from contextlib import aclosing
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import structlog
from pyrogram import enums
from pyrogram.handlers import MessageHandler

from telegram_reposter.sending import REQUEST_ERRORS, Post

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator, Sequence

    import pyrogram
    from pyrogram import types

    from telegram_reposter.deliveries import Deliveries
    from telegram_reposter.sending import Sender
    from telegram_reposter.sources import ResolvedRoute
    from telegram_reposter.types import ChatIdType

__all__ = [
    "Reposting",
    "add_reposting",
]

_logger = structlog.stdlib.get_logger(__name__)

# A deleted album raises `ValueError`, which would end the catch-up holding it, and with it the tool.
#  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/methods/messages/get_media_group.py#L68-L69
_ALBUM_ERRORS: Final[tuple[type[Exception], ...]] = (*REQUEST_ERRORS, ValueError)


@dataclass(frozen=True, slots=True)
class _Held:
    """A live post that waits for the catch-up to end."""

    chat_id: ChatIdType
    message: types.Message


class Reposting:
    """Queues the posts of the chats `routes` read; a live post waits until `catch_up` queued those of the stop."""

    def __init__(
        self,
        client: pyrogram.Client,
        *,
        routes: Sequence[ResolvedRoute],
        sender: Sender,
        deliveries: Deliveries,
    ) -> None:
        self._client = client
        self._routes = routes
        self._sender = sender
        self._deliveries = deliveries
        self._read: frozenset[ChatIdType] = frozenset().union(*(resolved.chats for resolved in routes))
        # One list for every chat: a chat caught up early would otherwise send a live post before another
        #  chat's older posts to a target both feed.
        self._held: deque[_Held] | None = deque()
        # Chats whose catch-up failed: their posts move no cursor, so the next start reads what this one missed.
        self._behind: set[ChatIdType] = set()

    async def on_message(
        self,
        _client: pyrogram.Client,
        message: types.Message,
        /,
    ) -> None:
        if message.chat is None or (chat_id := message.chat.id) not in self._read or not _is_post(message):
            return

        if self._held is not None:
            held = _Held(
                chat_id=chat_id,
                message=message,
            )

            self._held.append(held)
            return

        await self._take(chat_id, message=message)

    async def catch_up(self) -> None:
        """Queue what each chat posted after its targets' cursors, oldest first, then let the live posts through."""
        self._deliveries.keep_cursors(
            {chat_id: _targets(chat_id, routes=self._routes).keys() for chat_id in self._read},
        )

        for chat_id in sorted(self._read):
            # One chat that cannot be read must not keep the others from their posts.
            try:
                await self._catch_up_chat(chat_id)
            except REQUEST_ERRORS:
                self._behind.add(chat_id)

                _logger.exception("Reposting.catch_up.error", chat_id=chat_id)

        # The handler keeps adding to the list while it is emptied, so no live post passes a held one.
        while self._held:
            held = self._held.popleft()
            await self._take(held.chat_id, message=held.message)

        self._held = None

        _logger.info("Reposting.catch_up.end", behind=sorted(self._behind))

    async def _catch_up_chat(self, chat_id: ChatIdType) -> None:
        targets = _targets(chat_id, routes=self._routes)
        if not targets:
            return

        cursors: dict[ChatIdType, int] = {}
        starts: dict[int, int] = {}
        for target, resolved in targets.items():
            cursor = self._deliveries.cursor(
                chat_id=chat_id,
                target=target,
            )

            if cursor is not None:
                cursors[target] = cursor
                continue

            # Targets new to the chat with one `initial_posts` share one read of its history.
            initial_posts = resolved.route.initial_posts
            if initial_posts not in starts:
                starts[initial_posts] = await _start_after(
                    self._client,
                    chat_id=chat_id,
                    initial_posts=initial_posts,
                )

            cursors[target] = starts[initial_posts]
            self._deliveries.move_cursor(
                chat_id=chat_id,
                target=target,
                message_id=cursors[target],
            )

        async with aclosing(
            _posts(
                self._client,
                chat_id=chat_id,
                after_id=min(cursors.values()),
            )
        ) as posts:
            async for message_ids in posts:
                self._put(
                    chat_id,
                    message_ids=message_ids,
                    targets={target: targets[target] for target, cursor in cursors.items() if message_ids[0] > cursor},
                )

    async def _take(
        self,
        chat_id: ChatIdType,
        *,
        message: types.Message,
    ) -> None:
        # `kurigram` hands a message over twice in a burst, and an album item by item: the first queued stops the rest.
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/client.py#L1004-L1026
        targets = _targets(chat_id, routes=self._routes)
        if all(
            self._sender.is_handled(
                chat_id=chat_id,
                message_id=message.id,
                target=target,
            )
            for target in targets
        ):
            return

        message_ids: list[int] = [message.id]
        if message.media_group_id is not None:
            try:
                message_ids = await _album_ids(
                    self._client,
                    chat_id=chat_id,
                    message_id=message.id,
                )

            # The album's next item reads it again.
            except _ALBUM_ERRORS:
                _logger.exception(
                    "Reposting._take.error",
                    chat_id=chat_id,
                    message_ids=[message.id],
                )

                return

        self._put(
            chat_id,
            message_ids=message_ids,
            targets=targets,
        )

    def _put(
        self,
        chat_id: ChatIdType,
        *,
        message_ids: Sequence[int],
        targets: dict[ChatIdType, ResolvedRoute],
    ) -> None:
        for target, resolved in targets.items():
            if self._sender.is_handled(
                chat_id=chat_id,
                message_id=message_ids[0],
                target=target,
            ):
                continue

            self._sender.put(
                Post(
                    chat_id=chat_id,
                    message_ids=tuple(message_ids),
                    target=target,
                    route=resolved.route,
                    moves_cursor=chat_id not in self._behind,
                )
            )


def add_reposting(
    client: pyrogram.Client,
    *,
    routes: Sequence[ResolvedRoute],
    sender: Sender,
    deliveries: Deliveries,
) -> Reposting:
    """Hold each new post of the chats `routes` read from the next update on, until `Reposting.catch_up` ends."""
    reposting = Reposting(
        client,
        routes=routes,
        sender=sender,
        deliveries=deliveries,
    )

    client.add_handler(MessageHandler(reposting.on_message))

    return reposting


def _is_post(message: types.Message) -> bool:
    if message.chat is None or message.empty or message.service is not None or message.scheduled:
        return False

    # Telegram copies each channel post into its discussion group; the post is read from the channel.
    #  https://core.telegram.org/api/discussion
    return not (message.automatic_forward and message.chat.type is not enums.ChatType.PRIVATE)


async def _start_after(
    client: pyrogram.Client,
    *,
    chat_id: ChatIdType,
    initial_posts: int,
) -> int:
    """The id of the newest message older than the chat's newest `initial_posts` posts, or 0 when it has fewer."""
    posts: int = 0
    async with aclosing(_group(client.get_chat_history(chat_id))) as albums:
        async for message_ids in albums:
            if posts == initial_posts:
                return max(message_ids)

            posts += 1

    return 0


def _posts(
    client: pyrogram.Client,
    *,
    chat_id: ChatIdType,
    after_id: int,
) -> AsyncGenerator[list[int]]:
    """The ids of every post newer than `after_id`, oldest first, an album as one list."""
    # `kurigram` makes `min_id` inclusive.
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/methods/messages/get_chat_history.py#L151
    return _group(
        client.get_chat_history(
            chat_id,
            min_id=after_id + 1,
            reverse=True,
        )
    )


async def _group(messages: AsyncIterator[types.Message]) -> AsyncGenerator[list[int]]:
    """The ids of the posts among `messages`, in their order, an album's items as one list."""
    album: list[int] = []
    album_id: int | None = None
    async for message in messages:
        if not _is_post(message):
            continue

        if album and (message.media_group_id is None or message.media_group_id != album_id):
            yield album
            album = []

        album.append(message.id)
        album_id = message.media_group_id

    if album:
        yield album


async def _album_ids(
    client: pyrogram.Client,
    *,
    chat_id: ChatIdType,
    message_id: int,
) -> list[int]:
    # `get_messages` waits out a flood wait of any length, which would stop every chat on the one worker.
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/methods/messages/get_messages.py#L242
    async with asyncio.timeout(client.sleep_threshold):
        album = await client.get_media_group(
            chat_id=chat_id,
            message_id=message_id,
        )

    return [item.id for item in album]


def _targets(
    chat_id: ChatIdType,
    *,
    routes: Sequence[ResolvedRoute],
) -> dict[ChatIdType, ResolvedRoute]:
    # Two routes reading one chat may share a target, which still gets the post once, the first route's way.
    targets: dict[ChatIdType, ResolvedRoute] = {}
    for resolved in routes:
        if chat_id in resolved.chats:
            for target in resolved.route.targets:
                targets.setdefault(target, resolved)

    return targets
