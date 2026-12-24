"""Each target's posts, sent one by one in the order they came, so a wait on one target holds no other."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Self

import structlog
from pyrogram import raw
from pyrogram.errors import BadMsgNotification, FloodPremiumWait, FloodWait, SlowmodeWait
from pyrogram.errors.rpc_error import RPCError

from telegram_reposter.config import Mode
from telegram_reposter.deliveries import Status

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    import pyrogram

    from telegram_reposter.config import Route
    from telegram_reposter.deliveries import Deliveries
    from telegram_reposter.types import ChatIdType

__all__ = [
    "REQUEST_ERRORS",
    "Post",
    "Sender",
]

_logger = structlog.stdlib.get_logger(__name__)

# `kurigram` raises `OSError` on a lost connection, `TimeoutError` once its retries run out, and
#  `BadMsgNotification` for a request the server could not take.
#  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/session/session.py#L715-L780
REQUEST_ERRORS: Final[tuple[type[Exception], ...]] = (
    RPCError,
    OSError,
    BadMsgNotification,
)


@dataclass(frozen=True, slots=True)
class Post:
    """A source message, or the ids of one album, bound for one target the way `route` sends it.

    Once settled it moves the target's cursor in its chat, unless `moves_cursor` is off because older posts of the chat
    were not read. A `skipped` post, which a filter of `route` left out, is settled without a request.
    """

    chat_id: ChatIdType
    message_ids: tuple[int, ...]
    target: ChatIdType
    route: Route
    moves_cursor: bool = True
    skipped: bool = False


@dataclass(frozen=True, slots=True)
class _Key:
    """One message of a queued post, bound for one target."""

    chat_id: ChatIdType
    message_id: int
    target: ChatIdType


def _keys(post: Post) -> list[_Key]:
    return [
        _Key(
            chat_id=post.chat_id,
            message_id=message_id,
            target=post.target,
        )
        for message_id in post.message_ids
    ]


class Sender:
    """One queue and worker per target; the account sends one post at a time, and a wait parks only its target."""

    def __init__(
        self,
        client: pyrogram.Client,
        *,
        deliveries: Deliveries,
        workers: asyncio.TaskGroup,
    ) -> None:
        self._client = client
        self._deliveries = deliveries
        self._workers = workers
        self._queues: dict[ChatIdType, asyncio.Queue[Post]] = {}
        self._queued: set[_Key] = set()
        self._turn = asyncio.Lock()
        self._stopping = asyncio.Event()
        self._waiting_at_stop: set[ChatIdType] = set()

    @classmethod
    @asynccontextmanager
    async def open(
        cls,
        client: pyrogram.Client,
        *,
        deliveries: Deliveries,
    ) -> AsyncGenerator[Self]:
        """A sender whose exit sends what is queued, and drops only the posts a target makes wait."""
        async with asyncio.TaskGroup() as workers:
            sender = cls(
                client,
                deliveries=deliveries,
                workers=workers,
            )

            yield sender
            sender._close()

    def is_handled(
        self,
        *,
        chat_id: ChatIdType,
        message_id: int,
        target: ChatIdType,
    ) -> bool:
        """Whether the message is queued for the target, or has a row in the store."""
        key = _Key(
            chat_id=chat_id,
            message_id=message_id,
            target=target,
        )

        return key in self._queued or self._deliveries.is_handled(
            chat_id=chat_id,
            message_id=message_id,
            target=target,
        )

    def put(self, post: Post) -> None:
        """Queue `post` behind the earlier posts of its target."""
        queue = self._queues.get(post.target)
        if queue is None:
            queue = self._queues[post.target] = asyncio.Queue()
            self._workers.create_task(self._serve(queue))

        queue.put_nowait(post)
        self._queued.update(_keys(post))

    async def _serve(self, queue: asyncio.Queue[Post]) -> None:
        while True:
            try:
                post = await queue.get()

            # Closed and empty: the sender is stopping.
            except asyncio.QueueShutDown:
                return

            await self._deliver(post)
            self._queued.difference_update(_keys(post))

    def _close(self) -> None:
        """Let each worker send what its queue holds, then end; a parked post is dropped."""
        self._stopping.set()
        for queue in self._queues.values():
            queue.shutdown()

    async def _deliver(self, post: Post) -> None:
        log = _logger.bind(
            chat_id=post.chat_id,
            message_ids=list(post.message_ids),
            route=post.route.name,
            target=post.target,
            mode=post.route.mode,
        )

        # The target still waits, so a request would only be refused.
        if post.target in self._waiting_at_stop:
            log.warning("Sender._deliver.drop")
            return

        # Settled in turn, so the cursor never passes an older post of the target still waiting.
        if post.skipped:
            self._settle(post, status=Status.SKIPPED)
            return

        while (seconds := await self._attempt(post, log=log)) is not None:
            # Nothing was sent, so the row goes: a crash while parked leaves the post free to be sent later.
            self._deliveries.forget(
                chat_id=post.chat_id,
                message_ids=post.message_ids,
                target=post.target,
            )

            log.warning("Sender._deliver.retry", seconds=seconds)
            if await self._parked_until_stop(seconds=seconds):
                self._waiting_at_stop.add(post.target)

                log.warning("Sender._deliver.drop", seconds=seconds)
                return

    async def _attempt(
        self,
        post: Post,
        *,
        log: structlog.stdlib.BoundLogger,
    ) -> int | None:
        """Send `post` once; the seconds its target asks to wait, or `None` once the post is settled."""
        try:
            async with self._turn:
                self._record(post, status=Status.SENDING)
                await self._forward(post)

        # Telegram names the seconds in every such error: https://core.telegram.org/api/errors#420-flood
        except (FloodWait, FloodPremiumWait, SlowmodeWait) as er:
            return er.seconds or 0

        # A timeout comes after the request went out, so the post may be there: it stays `sending`,
        #  never sent twice.
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/session/session.py#L679-L696
        except OSError:
            self._settle(post, status=Status.SENDING)

            log.exception("Sender._attempt.error")
            return None

        except REQUEST_ERRORS:
            self._settle(post, status=Status.FAILED)

            log.exception("Sender._attempt.error")
            return None

        self._settle(post, status=Status.SENT)

        log.info("Sender._attempt.send")
        return None

    async def _parked_until_stop(self, *, seconds: int) -> bool:
        """Wait `seconds`; whether the sender began to stop first."""
        try:
            async with asyncio.timeout(seconds):
                await self._stopping.wait()

        except TimeoutError:
            return False

        return True

    async def _forward(self, post: Post) -> None:
        await self._client.invoke(
            raw.functions.messages.ForwardMessages(
                # `resolve_peer` returns `None` only for a `None` id.
                #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/methods/advanced/resolve_peer.py#L119-L120
                from_peer=await self._client.resolve_peer(post.chat_id),  # type: ignore[arg-type]
                id=list(post.message_ids),
                random_id=[self._client.rnd_id() for _ in post.message_ids],
                to_peer=await self._client.resolve_peer(post.target),  # type: ignore[arg-type]
                # A forward without its author is Telegram's own copy: text, formatting, media and the album stay.
                #  https://core.telegram.org/method/messages.forwardMessages
                drop_author=post.route.mode is Mode.COPY,
            ),
            # `forward_messages` sleeps a flood wait of up to `sleep_threshold` while holding the turn of every target;
            #  `sleep_threshold=0` raises every wait instead, so only its target parks.
            #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/session/session.py#L741-L753
            sleep_threshold=0,
        )

    def _record(
        self,
        post: Post,
        *,
        status: Status,
    ) -> None:
        self._deliveries.record(
            chat_id=post.chat_id,
            message_ids=post.message_ids,
            target=post.target,
            status=status,
        )

    def _settle(
        self,
        post: Post,
        *,
        status: Status,
    ) -> None:
        self._record(post, status=status)

        if post.moves_cursor:
            self._deliveries.move_cursor(
                chat_id=post.chat_id,
                target=post.target,
                message_id=max(post.message_ids),
            )
