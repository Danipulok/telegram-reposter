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
    from telegram_reposter.rewriting import Item
    from telegram_reposter.types import ChatIdType

__all__ = [
    "REQUEST_ERRORS",
    "Post",
    "Sender",
    "is_sendable_anew",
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

# `ValueError` is a post with media that cannot be sent anew, such as paid media.
_SEND_ERRORS: Final[tuple[type[Exception], ...]] = (*REQUEST_ERRORS, ValueError)


@dataclass(frozen=True, slots=True)
class Post:
    """A source message, or the ids of one album, bound for one target the way `route` sends it.

    Once settled it moves the target's cursor in its chat, unless `moves_cursor` is off because older posts of the chat
    were not read. A `skipped` post, which a filter of `route` left out, is settled without a request. A post
    with `anew` items, whose text or formatting the replacements or the template of `route` changed, is sent as new
    messages instead of a forward.
    """

    chat_id: ChatIdType
    message_ids: tuple[int, ...]
    target: ChatIdType
    route: Route
    moves_cursor: bool = True
    skipped: bool = False
    anew: tuple[Item, ...] = ()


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
                await self._send(post)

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

        except _SEND_ERRORS:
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

    async def _send(self, post: Post) -> None:
        # `invoke` sleeps a flood wait of up to `sleep_threshold` while holding the turn of every target;
        #  `sleep_threshold=0` raises every wait instead, so only its target parks.
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/session/session.py#L741-L753
        await self._client.invoke(
            await self._anew(post) if post.anew else await self._forward(post),
            sleep_threshold=0,
        )

    async def _forward(self, post: Post) -> raw.functions.messages.ForwardMessages:
        return raw.functions.messages.ForwardMessages(
            # `resolve_peer` returns `None` only for a `None` id.
            #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/methods/advanced/resolve_peer.py#L119-L120
            from_peer=await self._client.resolve_peer(post.chat_id),  # type: ignore[arg-type]
            id=list(post.message_ids),
            random_id=[self._client.rnd_id() for _ in post.message_ids],
            to_peer=await self._client.resolve_peer(post.target),  # type: ignore[arg-type]
            # A forward without its author is Telegram's own copy: text, formatting, media and the album stay.
            #  https://core.telegram.org/method/messages.forwardMessages
            drop_author=post.route.mode is Mode.COPY,
        )

    async def _anew(
        self,
        post: Post,
    ) -> raw.functions.messages.SendMessage | raw.functions.messages.SendMedia | raw.functions.messages.SendMultiMedia:
        # `resolve_peer` returns `None` only for a `None` id, as in `_forward`.
        peer: raw.base.InputPeer = await self._client.resolve_peer(post.target)  # type: ignore[assignment]
        source: raw.base.InputPeer = await self._client.resolve_peer(post.chat_id)  # type: ignore[assignment]
        if len(post.anew) > 1:
            album: list[raw.types.InputSingleMedia] = []
            for message_id, item in zip(post.message_ids, post.anew, strict=True):
                single = raw.types.InputSingleMedia(
                    media=_input_media(item.media),
                    random_id=self._client.rnd_id(),
                    message=item.text,
                    entities=_entities(
                        item,
                        source=source,
                        message_id=message_id,
                    ),
                )

                album.append(single)

            return raw.functions.messages.SendMultiMedia(
                peer=peer,
                multi_media=album,
                invert_media=post.anew[0].invert_media,
            )

        item = post.anew[0]
        if item.media is None or isinstance(item.media, raw.types.MessageMediaWebPage):
            return raw.functions.messages.SendMessage(
                peer=peer,
                message=item.text,
                random_id=self._client.rnd_id(),
                # Telegram builds the preview again from the first link of the text.
                no_webpage=item.media is None,
                invert_media=item.invert_media,
                entities=_entities(
                    item,
                    source=source,
                    message_id=post.message_ids[0],
                ),
            )

        return raw.functions.messages.SendMedia(
            peer=peer,
            media=_input_media(item.media),
            message=item.text,
            random_id=self._client.rnd_id(),
            invert_media=item.invert_media,
            entities=_entities(
                item,
                source=source,
                message_id=post.message_ids[0],
            ),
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


def is_sendable_anew(message: raw.types.Message) -> bool:
    """Whether a `Sender` can send `message` anew: no rich message, no media but a photo, a document or a preview."""
    media = message.media
    return message.rich_message is None and (
        media is None
        or isinstance(media, raw.types.MessageMediaWebPage)
        or (isinstance(media, raw.types.MessageMediaPhoto) and isinstance(media.photo, raw.types.Photo))
        or (isinstance(media, raw.types.MessageMediaDocument) and isinstance(media.document, raw.types.Document))
    )


def _input_media(media: raw.base.MessageMedia | None) -> raw.types.InputMediaPhoto | raw.types.InputMediaDocument:
    """The source's photo or document to send again, with its spoiler, self-destruct timer and a live photo's video."""
    if isinstance(media, raw.types.MessageMediaPhoto) and isinstance(media.photo, raw.types.Photo):
        return raw.types.InputMediaPhoto(
            id=_input_photo(media.photo),
            spoiler=media.spoiler,
            live_photo=media.live_photo,
            ttl_seconds=media.ttl_seconds,
            video=_input_document(media.video) if isinstance(media.video, raw.types.Document) else None,
        )

    if isinstance(media, raw.types.MessageMediaDocument) and isinstance(media.document, raw.types.Document):
        return raw.types.InputMediaDocument(
            id=_input_document(media.document),
            spoiler=media.spoiler,
            video_cover=_input_photo(media.video_cover) if isinstance(media.video_cover, raw.types.Photo) else None,
            video_timestamp=media.video_timestamp,
            ttl_seconds=media.ttl_seconds,
        )

    msg = f"{type(media).__name__} cannot be sent anew"
    raise ValueError(msg)


def _input_photo(photo: raw.types.Photo) -> raw.types.InputPhoto:
    return raw.types.InputPhoto(
        id=photo.id,
        access_hash=photo.access_hash,
        file_reference=photo.file_reference,
    )


def _input_document(document: raw.types.Document) -> raw.types.InputDocument:
    return raw.types.InputDocument(
        id=document.id,
        access_hash=document.access_hash,
        file_reference=document.file_reference,
    )


def _entities(
    item: Item,
    *,
    source: raw.base.InputPeer,
    message_id: int,
) -> list[raw.base.MessageEntity]:
    """The item's entities as a new message takes them: a mention of a user with no username names the user anew.

    Sent as received, Telegram drops such a mention without an error. The user is named through the source message,
    which works for a user the account has never met.
    https://core.telegram.org/constructor/messageEntityMentionName
    https://core.telegram.org/api/min
    """
    entities: list[raw.base.MessageEntity] = []
    for entity in item.entities:
        if not isinstance(entity, raw.types.MessageEntityMentionName):
            entities.append(entity)
            continue

        user = raw.types.InputUserFromMessage(
            peer=source,
            msg_id=message_id,
            user_id=entity.user_id,
        )

        mention = raw.types.InputMessageEntityMentionName(
            offset=entity.offset,
            length=entity.length,
            user_id=user,
        )

        entities.append(mention)

    return entities
