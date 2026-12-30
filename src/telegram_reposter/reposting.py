"""Each post a route reads goes to its targets unless a filter leaves it out: what came while stopped, then new ones."""

import asyncio
from collections import deque
from contextlib import aclosing
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import structlog
from pyrogram import enums
from pyrogram.handlers import MessageHandler

from telegram_reposter.filters import refusal
from telegram_reposter.rewriting import rewritten
from telegram_reposter.rich import whole
from telegram_reposter.sending import REQUEST_ERRORS, Post

if TYPE_CHECKING:
    import random
    from collections.abc import AsyncGenerator, AsyncIterator, Collection, Iterable, Sequence

    import pyrogram
    from pyrogram import types

    from telegram_reposter.deliveries import Deliveries
    from telegram_reposter.sending import Sender
    from telegram_reposter.sources import ResolvedRoute
    from telegram_reposter.types import ChatIdType

__all__ = [
    "Reposting",
    "Verdict",
    "add_reposting",
    "album",
    "chosen",
    "fed_targets",
    "is_post",
    "start_after",
    "verdicts",
]

_logger = structlog.stdlib.get_logger(__name__)

# A deleted album raises `ValueError`, which would end the catch-up holding it, and with it the tool.
#  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/methods/messages/get_media_group.py#L68-L69
_ALBUM_ERRORS: Final[tuple[type[Exception], ...]] = (*REQUEST_ERRORS, ValueError)


@dataclass(frozen=True, slots=True)
class _Held:
    """A live post that waits for the catch-up to end, with its items once read."""

    chat_id: ChatIdType
    message: types.Message
    messages: Sequence[types.Message] | None = None


@dataclass(frozen=True, slots=True)
class Verdict:
    """What one route reading the chat says of a post: the rule that leaves it out, or `None` when it takes it."""

    resolved: ResolvedRoute
    rule: str | None


class Reposting:
    """Queues the posts of the chats `routes` read; a live post waits until `catch_up` queued those of the stop."""

    def __init__(
        self,
        client: pyrogram.Client,
        *,
        routes: Sequence[ResolvedRoute],
        sender: Sender,
        deliveries: Deliveries,
        chance: random.Random,
    ) -> None:
        self._client = client
        self._routes = routes
        self._sender = sender
        self._deliveries = deliveries
        self._chance = chance
        self._read: frozenset[ChatIdType] = frozenset().union(*(resolved.chats for resolved in routes))
        # One list for every chat: a chat caught up early would otherwise send a live post before another
        #  chat's older posts to a target both feed.
        self._held: deque[_Held] | None = deque()
        # Chats whose catch-up failed: their posts move no cursor, so the next start reads what this one missed.
        self._behind: set[ChatIdType] = set()

    @property
    def read(self) -> frozenset[ChatIdType]:
        """The chats whose posts are queued."""
        return self._read

    async def on_message(
        self,
        _client: pyrogram.Client,
        message: types.Message,
        /,
    ) -> None:
        if message.chat is None or (chat_id := message.chat.id) not in self._read or not is_post(message):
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
        self._deliveries.keep_cursors(self._fed())

        await self._catch_up(self._read)

        _logger.info("Reposting.catch_up.end", behind=sorted(self._behind))

    async def follow(self, routes: Sequence[ResolvedRoute]) -> None:
        """Read what `routes` read from now on, a chat new to a target from its route's newest `initial_posts` posts.

        Runs only after `catch_up` ended, one call at a time.
        """
        before = self._fed()
        self._routes = routes
        self._read = frozenset().union(*(resolved.chats for resolved in routes))
        after = self._fed()

        if after == before:
            return

        grown = [chat_id for chat_id, targets in after.items() if targets - before.get(chat_id, frozenset())]
        taken = {chat_id: targets - after.get(chat_id, frozenset()) for chat_id, targets in before.items()}
        shrunk = [chat_id for chat_id, targets in taken.items() if targets]

        self._sender.stop_cursors(taken)
        self._deliveries.keep_cursors(after)

        _logger.info(
            "Reposting.follow.change",
            added=sorted(grown),
            removed=sorted(shrunk),
        )

        self._held = deque()
        await self._catch_up(grown)

    def _fed(self) -> dict[ChatIdType, frozenset[ChatIdType]]:
        return {chat_id: frozenset(fed_targets(chat_id, routes=self._routes)) for chat_id in self._read}

    async def _catch_up(self, chats: Collection[ChatIdType]) -> None:
        """Catch up each of `chats`, a target with no cursor there from its route's newest `initial_posts` posts."""
        for chat_id in sorted(chats):
            # One chat that cannot be read must not keep the others from their posts.
            try:
                await self._catch_up_chat(chat_id)
            except REQUEST_ERRORS:
                self._behind.add(chat_id)

                _logger.exception("Reposting.catch_up.error", chat_id=chat_id)
            else:
                self._behind.discard(chat_id)

        # The handler keeps adding to the list while it is emptied, so no live post passes a held one.
        while self._held:
            held = self._held.popleft()
            if held.messages is None:
                await self._take(held.chat_id, message=held.message)
                continue

            self._put(
                held.chat_id,
                messages=held.messages,
                targets=fed_targets(held.chat_id, routes=self._routes),
            )

        self._held = None

    async def _catch_up_chat(self, chat_id: ChatIdType) -> None:
        targets = fed_targets(chat_id, routes=self._routes)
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
                starts[initial_posts] = await start_after(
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
            async for album_items in posts:
                messages = [
                    await whole(
                        self._client,
                        chat_id=chat_id,
                        message=message,
                    )
                    for message in album_items
                ]

                self._put(
                    chat_id,
                    messages=messages,
                    targets=[target for target, cursor in cursors.items() if messages[0].id > cursor],
                )

    async def _take(
        self,
        chat_id: ChatIdType,
        *,
        message: types.Message,
    ) -> None:
        # `kurigram` hands a message over twice in a burst, and an album item by item: the first queued stops the rest.
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/client.py#L1004-L1026
        targets = fed_targets(chat_id, routes=self._routes)
        if all(
            self._sender.is_handled(
                chat_id=chat_id,
                message_id=message.id,
                target=target,
            )
            for target in targets
        ):
            return

        caught_up: bool = self._held is None
        messages: list[types.Message] = [
            await whole(
                self._client,
                chat_id=chat_id,
                message=message,
            )
        ]

        if message.media_group_id is not None:
            try:
                messages = await album(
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

        # A catch-up `follow` started while the album was read queues a target's first posts before it.
        if caught_up and self._held is not None:
            held = _Held(
                chat_id=chat_id,
                message=message,
                messages=messages,
            )

            self._held.append(held)
            return

        # `follow` may have changed the routes while the album was read.
        self._put(
            chat_id,
            messages=messages,
            targets=fed_targets(chat_id, routes=self._routes),
        )

    def _put(
        self,
        chat_id: ChatIdType,
        *,
        messages: Sequence[types.Message],
        targets: Iterable[ChatIdType],
    ) -> None:
        """Queue the post for each of `targets` not handled yet, as a skip where no route sending there takes it."""
        message_ids = tuple(message.id for message in messages)
        pending = [
            target
            for target in targets
            if not self._sender.is_handled(
                chat_id=chat_id,
                message_id=message_ids[0],
                target=target,
            )
        ]

        if not pending:
            return

        said = verdicts(
            chat_id,
            messages=messages,
            routes=self._routes,
            targets=pending,
        )

        for verdict in said:
            if verdict.rule is not None:
                _logger.info(
                    "Reposting._put.skip",
                    chat_id=chat_id,
                    message_ids=list(message_ids),
                    route=verdict.resolved.route.name,
                    rule=verdict.rule,
                )

        for target in pending:
            winner = chosen(target, verdicts=said)

            post = Post(
                chat_id=chat_id,
                message_ids=message_ids,
                target=target,
                route=winner.resolved.route,
                moves_cursor=chat_id not in self._behind,
                skipped=winner.rule is not None,
                anew=rewritten(
                    winner.resolved.route,
                    messages=messages,
                    chance=self._chance,
                ),
            )

            self._sender.put(post)


def add_reposting(
    client: pyrogram.Client,
    *,
    routes: Sequence[ResolvedRoute],
    sender: Sender,
    deliveries: Deliveries,
    chance: random.Random,
) -> Reposting:
    """Hold each new post of the chats `routes` read from the next update on, until `Reposting.catch_up` ends."""
    reposting = Reposting(
        client,
        routes=routes,
        sender=sender,
        deliveries=deliveries,
        chance=chance,
    )

    client.add_handler(MessageHandler(reposting.on_message))

    return reposting


def is_post(message: types.Message) -> bool:
    """Whether `message` is a post a route reads: no service message, scheduled post or discussion copy."""
    if message.chat is None or message.empty or message.service is not None or message.scheduled:
        return False

    # Telegram copies each channel post into its discussion group; the post is read from the channel.
    #  https://core.telegram.org/api/discussion
    return not (message.automatic_forward and message.chat.type is not enums.ChatType.PRIVATE)


async def start_after(
    client: pyrogram.Client,
    *,
    chat_id: ChatIdType,
    initial_posts: int,
) -> int:
    """The id of the newest message older than the chat's newest `initial_posts` posts, or 0 when it has fewer."""
    posts: int = 0
    async with aclosing(_group(client.get_chat_history(chat_id))) as albums:
        async for messages in albums:
            if posts == initial_posts:
                return max(message.id for message in messages)

            posts += 1

    return 0


def _posts(
    client: pyrogram.Client,
    *,
    chat_id: ChatIdType,
    after_id: int,
) -> AsyncGenerator[list[types.Message]]:
    """Every post newer than `after_id`, oldest first, an album's items as one list."""
    # `kurigram` makes `min_id` inclusive.
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/methods/messages/get_chat_history.py#L151
    return _group(
        client.get_chat_history(
            chat_id,
            min_id=after_id + 1,
            reverse=True,
        )
    )


async def _group(messages: AsyncIterator[types.Message]) -> AsyncGenerator[list[types.Message]]:
    """The posts among `messages`, in their order, an album's items as one list."""
    album: list[types.Message] = []
    album_id: int | None = None
    async for message in messages:
        if not is_post(message):
            continue

        if album and (message.media_group_id is None or message.media_group_id != album_id):
            yield album
            album = []

        album.append(message)
        album_id = message.media_group_id

    if album:
        yield album


async def album(
    client: pyrogram.Client,
    *,
    chat_id: ChatIdType,
    message_id: int,
) -> list[types.Message]:
    """Every item of the album holding the message `message_id`."""
    # `get_messages` waits out a flood wait of any length, which would stop every chat on the one worker.
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/methods/messages/get_messages.py#L242
    async with asyncio.timeout(client.sleep_threshold):
        return await client.get_media_group(
            chat_id=chat_id,
            message_id=message_id,
        )


def verdicts(
    chat_id: ChatIdType,
    *,
    messages: Sequence[types.Message],
    routes: Sequence[ResolvedRoute],
    targets: Collection[ChatIdType],
) -> list[Verdict]:
    """What each route reading `chat_id` and sending to one of `targets` says of the post made of `messages`."""
    return [
        Verdict(
            resolved=resolved,
            rule=refusal(resolved.route, messages=messages),
        )
        for resolved in routes
        if chat_id in resolved.chats and not set(targets).isdisjoint(resolved.route.targets)
    ]


def chosen(
    target: ChatIdType,
    *,
    verdicts: Sequence[Verdict],
) -> Verdict:
    """The verdict that decides `target`: the first route sending there that takes the post, else the first one."""
    senders = [verdict for verdict in verdicts if target in verdict.resolved.route.targets]
    return next((verdict for verdict in senders if verdict.rule is None), senders[0])


def fed_targets(
    chat_id: ChatIdType,
    *,
    routes: Sequence[ResolvedRoute],
) -> dict[ChatIdType, ResolvedRoute]:
    """Each target a route reading `chat_id` sends to, with the first such route."""
    # Two routes reading one chat may share a target, which still gets the post once.
    targets: dict[ChatIdType, ResolvedRoute] = {}
    for resolved in routes:
        if chat_id in resolved.chats:
            for target in resolved.route.targets:
                targets.setdefault(target, resolved)

    return targets
