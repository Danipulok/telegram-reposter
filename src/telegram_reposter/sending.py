"""Each target's posts, sent one by one in the order they came, so a wait on one target holds no other."""

import asyncio
import copy
import dataclasses
import itertools
import tempfile
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final, Self, cast

import structlog
from pyrogram import raw
from pyrogram.errors import BadMsgNotification, FileReferenceExpired, FloodPremiumWait, FloodWait, SlowmodeWait
from pyrogram.errors.rpc_error import RPCError

from telegram_reposter.blocks import mentioned, sendable
from telegram_reposter.config import Mode
from telegram_reposter.deliveries import Status, StoreError
from telegram_reposter.formatted import FormattedText

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Collection, Mapping

    import pyrogram
    from pyrogram import types

    from telegram_reposter.config import Route
    from telegram_reposter.deliveries import Deliveries
    from telegram_reposter.types import ChatIdType

__all__ = [
    "REQUEST_ERRORS",
    "Item",
    "Limits",
    "Post",
    "Sender",
    "is_sendable_anew",
    "read_limits",
]

_logger = structlog.stdlib.get_logger(__name__)

type _RequestType = (
    raw.functions.messages.ForwardMessages
    | raw.functions.messages.SendMessage
    | raw.functions.messages.SendMedia
    | raw.functions.messages.SendMultiMedia
)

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

_NOTHING: Final[FormattedText] = FormattedText(text="")

# A document with none of these is a file, shown as one.
_PLAYED_ATTRIBUTES: Final[tuple[type[raw.base.DocumentAttribute], ...]] = (
    raw.types.DocumentAttributeVideo,
    raw.types.DocumentAttributeAudio,
    raw.types.DocumentAttributeAnimated,
    raw.types.DocumentAttributeSticker,
)

# Taken where the app config lacks a key or cannot be read, as Telegram's spec says to; its example gives the caption
#  ones: https://core.telegram.org/api/config#client-configuration
#  It lists no message ones, so both tiers get the smaller one seen live, which only cuts a Premium text sooner.
_DEFAULT_LIMITS: Final[dict[str, int]] = {
    "caption_length_limit_default": 1024,
    "caption_length_limit_premium": 4096,
    "message_length_limit_default": 4096,
    "message_length_limit_premium": 4096,
}

# Telegram answers a request sent again with the same `random_id` with the message it already made, so after a lost
#  connection a post is sent again as it was: seen live for a text, a forward, a photo and an album 18 minutes later,
#  past the about 17 minutes six tries take when `kurigram` retries each one 10 times inside `invoke`.
_RECONNECT_SECONDS: Final[int] = 10
_RECONNECT_TRIES: Final[int] = 6


@dataclass(frozen=True, slots=True)
class Limits:
    """The longest caption and text message the account may send, in characters."""

    caption: int
    message: int


async def read_limits(client: pyrogram.Client) -> Limits:
    """The limits of the account `client` is logged in as, larger with Telegram Premium.

    `help.getConfig` gives the limit of a message without Premium even to a Premium account, so they are read from the
    app config: https://core.telegram.org/api/config#client-configuration
    """
    tier = "premium" if client.me is not None and client.me.is_premium else "default"
    numbers: dict[str, int] = {}

    try:
        app = await client.invoke(raw.functions.help.GetAppConfig(hash=0))

    except REQUEST_ERRORS:
        _logger.exception("read_limits.error")

    else:
        if isinstance(app, raw.types.help.AppConfig) and isinstance(app.config, raw.types.JsonObject):
            numbers = {
                entry.key: int(entry.value.value)
                for entry in app.config.value
                if isinstance(entry.value, raw.types.JsonNumber)
            }

    caption_key = f"caption_length_limit_{tier}"
    message_key = f"message_length_limit_{tier}"
    for key in (caption_key, message_key):
        if key not in numbers:
            numbers[key] = _DEFAULT_LIMITS[key]

            _logger.warning(
                "read_limits.fall_back",
                key=key,
                value=numbers[key],
            )

    return Limits(
        caption=numbers[caption_key],
        message=numbers[message_key],
    )


@dataclass(frozen=True, slots=True)
class Item:
    """One message of a post to send anew: the source's media, and its text as the route makes it.

    `download_from` is the source message, or a rich message's file id, when its chat restricts forwarding, so its photo
    or document is downloaded and uploaded again. Items of one `group` go out as one message, an album when they are
    several; a post's own items are all one group, a rich message sent as ordinary messages is one group per message.
    A `rich` item is a rich message sent again as its blocks, `text` then holding their words.
    """

    media: raw.base.MessageMedia | None
    text: FormattedText
    invert_media: bool
    download_from: types.Message | str | None = None
    group: int = 0
    rich: raw.types.RichMessage | None = None


# Hashed by identity: a set of queued posts then holds each one, whatever its items hold.
@dataclass(frozen=True, slots=True, eq=False)
class Post:
    """A source message, or the ids of one album, bound for one target the way `route` sends it.

    Once settled it moves the target's cursor in its chat, unless `moves_cursor` is off because older posts of the chat
    were not read. A `skipped` post, which a filter of `route` left out, is settled without a request. A post
    with `anew` items, whose text or formatting the replacements or the template of `route` changed or whose chat
    restricts forwarding, is sent as new messages instead of a forward.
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


@dataclass(slots=True)
class _Progress:
    """How far a post got: its items with each protected file uploaded again, its requests, built on the first attempt
    once every item is uploaded, how many of them went out, how many times the connection was lost, and whether it was
    lost while a request was out, so that request may have arrived."""

    items: list[Item] = field(default_factory=list)
    requests: list[_RequestType] | None = None
    sent: int = 0
    lost: int = 0
    unconfirmed: bool = False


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
        limits: Limits,
        workers: asyncio.TaskGroup,
    ) -> None:
        self._client = client
        self._deliveries = deliveries
        self._limits = limits
        self._workers = workers
        self._queues: dict[ChatIdType, asyncio.Queue[Post]] = {}
        self._queued: set[_Key] = set()
        self._unsettled: set[Post] = set()
        # Queued posts whose chat was since taken out of their target: they move no cursor once settled.
        self._taken_out: set[Post] = set()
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
        limits: Limits,
    ) -> AsyncGenerator[Self]:
        """A sender whose exit sends what is queued, and drops only the posts a target makes wait."""
        async with asyncio.TaskGroup() as workers:
            sender = cls(
                client,
                deliveries=deliveries,
                limits=limits,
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

        if key in self._queued:
            return True

        try:
            return self._deliveries.is_handled(
                chat_id=chat_id,
                message_id=message_id,
                target=target,
            )
        # A handler's error is only logged by `kurigram`, so the run would go on and a later send would move the cursor
        #  past this post; failing a worker ends the run instead.
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/dispatcher.py#L535-L542
        except StoreError as er:
            self._workers.create_task(_fail(er))
            raise

    def put(self, post: Post) -> None:
        """Queue `post` behind the earlier posts of its target."""
        queue = self._queues.get(post.target)
        if queue is None:
            queue = self._queues[post.target] = asyncio.Queue()
            self._workers.create_task(self._serve(queue))

        queue.put_nowait(post)
        self._queued.update(_keys(post))
        self._unsettled.add(post)

    def stop_cursors(self, targets: Mapping[ChatIdType, Collection[ChatIdType]]) -> None:
        """Keep the posts queued so far for each chat to its `targets` from moving their cursors once settled."""
        self._taken_out.update(post for post in self._unsettled if post.target in targets.get(post.chat_id, ()))

    async def _serve(self, queue: asyncio.Queue[Post]) -> None:
        while True:
            try:
                post = await queue.get()

            # Closed and empty: the sender is stopping.
            except asyncio.QueueShutDown:
                return

            await self._deliver(post)
            self._queued.difference_update(_keys(post))
            self._unsettled.discard(post)
            self._taken_out.discard(post)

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
            # A post sent anew is a copy, also on a forwarding route, which copies a protected chat's posts.
            mode=Mode.COPY if post.anew else post.route.mode,
        )

        # The target still waits, so a request would only be refused.
        if post.target in self._waiting_at_stop:
            log.warning("Sender._deliver.drop")
            return

        # Settled in turn, so the cursor never passes an older post of the target still waiting.
        if post.skipped:
            self._settle(post, status=Status.SKIPPED)
            return

        progress = _Progress()
        while (
            seconds := await self._attempt(
                post,
                progress=progress,
                log=log,
            )
        ) is not None:
            # While nothing was sent the row goes, so a crash while parked leaves the post free to be sent later;
            #  once a part went out, or may have, it stays, so the rest is never sent apart from it.
            if not progress.sent and not progress.unconfirmed:
                self._deliveries.forget(
                    chat_id=post.chat_id,
                    message_ids=post.message_ids,
                    target=post.target,
                )

            log.warning(
                "Sender._deliver.retry",
                seconds=seconds,
                sent=progress.sent,
            )

            if not await self._parked_until_stop(seconds=seconds):
                continue

            self._waiting_at_stop.add(post.target)
            if progress.sent:
                log.warning(
                    "Sender._deliver.drop_partial",
                    seconds=seconds,
                    sent=progress.sent,
                )

                return

            log.warning("Sender._deliver.drop", seconds=seconds)
            return

    async def _attempt(
        self,
        post: Post,
        *,
        progress: _Progress,
        log: structlog.stdlib.BoundLogger,
    ) -> int | None:
        """Send what is left of `post`; the seconds its target asks to wait, or `None` once the post is settled."""
        try:
            # Outside the turn, so a large file moving for this target holds no other target's text or forward.
            await self._upload(post, progress=progress)

            async with self._turn:
                self._record(post, status=Status.SENDING)
                await self._send(post, progress=progress)

        # Telegram names the seconds in every such error: https://core.telegram.org/api/errors#420-flood
        except (FloodWait, FloodPremiumWait, SlowmodeWait) as er:
            return er.seconds or 0

        # Once the requests are built, a timeout comes after one went out, so the post may be there: it is sent again
        #  with the same `random_id`s, and once the tries run out it stays `sending`, never sent twice.
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/session/session.py#L679-L696
        except OSError:
            progress.lost += 1
            progress.unconfirmed = progress.requests is not None
            if progress.lost < _RECONNECT_TRIES:
                log.warning("Sender._attempt.lost", exc_info=True)
                return _RECONNECT_SECONDS

            self._settle(post, status=Status.SENDING if progress.unconfirmed else Status.FAILED)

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

    async def _upload(
        self,
        post: Post,
        *,
        progress: _Progress,
    ) -> None:
        """Take the items of `post` one by one from the first not taken yet, each protected file uploaded again."""
        for item in post.anew[len(progress.items) :]:
            uploaded = await self._uploaded(
                item,
                chat_id=post.chat_id,
                target=post.target,
            )

            progress.items.append(uploaded)

    async def _uploaded(
        self,
        item: Item,
        *,
        chat_id: ChatIdType,
        target: ChatIdType,
    ) -> Item:
        """`item` with its file downloaded into a directory of its own, removed once the upload ends, and uploaded
        again, where its chat, `chat_id`, restricts forwarding."""
        media = item.media
        if item.download_from is None or not isinstance(
            media,
            raw.types.MessageMediaPhoto | raw.types.MessageMediaDocument,
        ):
            return item

        with tempfile.TemporaryDirectory() as directory:
            # A name of our own, since the sender's may hold a character Windows refuses, such as `?`; the reader
            #  sees the name the document's attributes carry.
            #  https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-file
            path = await self._downloaded(
                item.download_from,
                media=media,
                chat_id=chat_id,
                file_name=str(Path(directory) / "file"),
            )

            file = await self._client.save_file(path)

        uploaded = await self._client.invoke(
            raw.functions.messages.UploadMedia(
                # `resolve_peer` returns `None` only for a `None` id, as in `_forward`.
                peer=await self._client.resolve_peer(target),  # type: ignore[arg-type]
                media=_input_upload(media, file=file),
            ),
            sleep_threshold=0,
        )

        return dataclasses.replace(item, media=_swapped(media, uploaded=uploaded))

    async def _downloaded(
        self,
        message: types.Message | str,
        *,
        media: raw.types.MessageMediaPhoto | raw.types.MessageMediaDocument,
        chat_id: ChatIdType,
        file_name: str,
    ) -> str:
        """The path `message`'s file, `media`, is downloaded to, read again from the chat `chat_id` once its reference
        expired."""
        try:
            path = await self._client.download_media(
                message,
                file_name=file_name,
            )

        # A file reference expires after a while, so a post that waited long in the queue reads its message again.
        #  https://core.telegram.org/api/file-references
        except FileReferenceExpired:
            # A rich message's file is known only by its id, which carries the expired reference too.
            if isinstance(message, str):
                raise

            fresh = await self._client.get_messages(
                chat_id=chat_id,
                message_ids=message.id,
            )

            # A deleted message reads back as a `MessageEmpty`, with no `media`, and an edit may have swapped the file,
            #  which the copy would carry with the queued file's attributes, so either fails the post.
            #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/types/messages_and_media/message.py#L2495-L2502
            #  https://core.telegram.org/method/messages.editMessage
            if fresh is None or _file_id(getattr(fresh.raw, "media", None)) != _file_id(media):
                raise

            path = await self._client.download_media(
                fresh,
                file_name=file_name,
            )

        # A list comes only of paid media, never sent anew, and `None` only of a download its progress callback
        #  stops, and none is passed.
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/client.py#L1317-L1323
        return cast("str", path)

    async def _send(
        self,
        post: Post,
        *,
        progress: _Progress,
    ) -> None:
        """Send the requests of `post` in order, from the first one not sent yet."""
        if progress.requests is None:
            progress.requests = (
                await self._anew(post, items=progress.items) if post.anew else [await self._forward(post)]
            )

        for request in progress.requests[progress.sent :]:
            # `invoke` sleeps a flood wait of up to `sleep_threshold` while holding the turn of every target;
            #  `sleep_threshold=0` raises every wait instead, so only its target parks.
            #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/session/session.py#L741-L753
            await self._client.invoke(
                request,
                sleep_threshold=0,
            )

            progress.sent += 1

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
        *,
        items: list[Item],
    ) -> list[_RequestType]:
        """The new messages of `post`, group by group: its media with their captions, then each caption too long for
        its media, then a text too long for one message, cut into pieces."""
        # `resolve_peer` returns `None` only for a `None` id, as in `_forward`.
        peer: raw.base.InputPeer = await self._client.resolve_peer(post.target)  # type: ignore[assignment]
        source: raw.base.InputPeer = await self._client.resolve_peer(post.chat_id)  # type: ignore[assignment]

        # A rich message sent as ordinary messages is one source message cut into several items.
        message_ids = post.message_ids if len(post.message_ids) == len(items) else (post.message_ids[0],) * len(items)

        requests: list[_RequestType] = []
        for _, grouped in itertools.groupby(
            zip(message_ids, items, strict=True),
            key=lambda pair: pair[1].group,
        ):
            group = list(grouped)
            requests.extend(
                self._group(
                    [item for _, item in group],
                    message_ids=[message_id for message_id, _ in group],
                    peer=peer,
                    source=source,
                )
            )

        return requests

    def _group(
        self,
        items: list[Item],
        *,
        message_ids: list[int],
        peer: raw.base.InputPeer,
        source: raw.base.InputPeer,
    ) -> list[_RequestType]:
        first = items[0]
        if first.rich is not None:
            return [
                raw.functions.messages.SendMessage(
                    peer=peer,
                    message="",
                    random_id=self._client.rnd_id(),
                    rich_message=_input_rich(
                        first.rich,
                        source=source,
                        message_id=message_ids[0],
                    ),
                ),
            ]

        if len(items) == 1 and (first.media is None or isinstance(first.media, raw.types.MessageMediaWebPage)):
            return [
                raw.functions.messages.SendMessage(
                    peer=peer,
                    message=piece.text,
                    random_id=self._client.rnd_id(),
                    # Telegram builds the preview again from the first link of the text, shown once.
                    no_webpage=first.media is None or index > 0,
                    invert_media=first.invert_media,
                    entities=_entities(
                        piece,
                        source=source,
                        message_id=message_ids[0],
                    ),
                )
                for index, piece in enumerate(first.text.split(self._limits.message))
            ]

        captions = [item.text if len(item.text.text) <= self._limits.caption else _NOTHING for item in items]
        requests: list[_RequestType] = [
            self._media(
                items,
                message_ids=message_ids,
                peer=peer,
                source=source,
                captions=captions,
            ),
        ]

        for message_id, item, caption in zip(message_ids, items, captions, strict=True):
            if caption is not item.text:
                requests.extend(
                    raw.functions.messages.SendMessage(
                        peer=peer,
                        message=piece.text,
                        random_id=self._client.rnd_id(),
                        no_webpage=True,
                        entities=_entities(
                            piece,
                            source=source,
                            message_id=message_id,
                        ),
                    )
                    for piece in item.text.split(self._limits.message)
                )

        return requests

    def _media(
        self,
        items: list[Item],
        *,
        message_ids: list[int],
        peer: raw.base.InputPeer,
        source: raw.base.InputPeer,
        captions: list[FormattedText],
    ) -> raw.functions.messages.SendMedia | raw.functions.messages.SendMultiMedia:
        if len(items) > 1:
            album: list[raw.types.InputSingleMedia] = []
            for message_id, item, caption in zip(message_ids, items, captions, strict=True):
                single = raw.types.InputSingleMedia(
                    media=_input_media(item.media),
                    random_id=self._client.rnd_id(),
                    message=caption.text,
                    entities=_entities(
                        caption,
                        source=source,
                        message_id=message_id,
                    ),
                )

                album.append(single)

            return raw.functions.messages.SendMultiMedia(
                peer=peer,
                multi_media=album,
                invert_media=items[0].invert_media,
            )

        item = items[0]
        return raw.functions.messages.SendMedia(
            peer=peer,
            media=_input_media(item.media),
            message=captions[0].text,
            random_id=self._client.rnd_id(),
            invert_media=item.invert_media,
            entities=_entities(
                captions[0],
                source=source,
                message_id=message_ids[0],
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

        if post.moves_cursor and post not in self._taken_out:
            self._deliveries.move_cursor(
                chat_id=post.chat_id,
                target=post.target,
                message_id=max(post.message_ids),
            )


async def _fail(error: StoreError) -> None:
    raise error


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


def _input_upload(
    media: raw.types.MessageMediaPhoto | raw.types.MessageMediaDocument,
    *,
    file: raw.base.InputFile,
) -> raw.types.InputMediaUploadedPhoto | raw.types.InputMediaUploadedDocument:
    """A downloaded file to upload as the photo or document `media` holds, with the document's kind and name."""
    if isinstance(media, raw.types.MessageMediaPhoto):
        return raw.types.InputMediaUploadedPhoto(file=file)

    if isinstance(media.document, raw.types.Document):
        attributes = media.document.attributes
        # Without these flags Telegram turns a silent video into a GIF and a video or GIF sent as a file into a player.
        #  https://core.telegram.org/constructor/inputMediaUploadedDocument
        return raw.types.InputMediaUploadedDocument(
            file=file,
            mime_type=media.document.mime_type,
            attributes=attributes,
            nosound_video=not any(
                isinstance(attribute, raw.types.DocumentAttributeAnimated) for attribute in attributes
            ),
            force_file=not any(isinstance(attribute, _PLAYED_ATTRIBUTES) for attribute in attributes),
        )

    msg = f"{type(media.document).__name__} cannot be uploaded again"
    raise ValueError(msg)


def _file_id(media: raw.base.MessageMedia | None) -> int | None:
    if isinstance(media, raw.types.MessageMediaPhoto) and media.photo is not None:
        return media.photo.id

    if isinstance(media, raw.types.MessageMediaDocument) and media.document is not None:
        return media.document.id

    return None


def _swapped(
    media: raw.types.MessageMediaPhoto | raw.types.MessageMediaDocument,
    *,
    uploaded: raw.base.MessageMedia,
) -> raw.types.MessageMediaPhoto | raw.types.MessageMediaDocument:
    """`media` with its spoiler and timer, holding the file Telegram made of the upload."""
    swapped = copy.copy(media)
    if isinstance(swapped, raw.types.MessageMediaPhoto) and isinstance(uploaded, raw.types.MessageMediaPhoto):
        swapped.photo = uploaded.photo
        return swapped

    if isinstance(swapped, raw.types.MessageMediaDocument) and isinstance(uploaded, raw.types.MessageMediaDocument):
        swapped.document = uploaded.document
        return swapped

    msg = f"Telegram made {type(uploaded).__name__} of an upload of {type(media).__name__}"
    raise ValueError(msg)


def _input_rich(
    rich: raw.types.RichMessage,
    *,
    source: raw.base.InputPeer,
    message_id: int,
) -> raw.types.InputRichMessage:
    """`rich` as a new message takes it: each photo and file named, each mentioned user named through the source."""
    return raw.types.InputRichMessage(
        blocks=sendable(rich.blocks),
        rtl=rich.rtl,
        photos=[_input_photo(photo) for photo in rich.photos if isinstance(photo, raw.types.Photo)],
        documents=[
            _input_document(document) for document in rich.documents if isinstance(document, raw.types.Document)
        ],
        users=[
            raw.types.InputUserFromMessage(
                peer=source,
                msg_id=message_id,
                user_id=user_id,
            )
            for user_id in mentioned(rich)
        ],
    )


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
    text: FormattedText,
    *,
    source: raw.base.InputPeer,
    message_id: int,
) -> list[raw.base.MessageEntity]:
    """The entities of `text` as a new message takes them: a mention of a user with no username names the user anew.

    Sent as received, Telegram drops such a mention without an error. The user is named through the source message,
    which works for a user the account has never met.
    https://core.telegram.org/constructor/messageEntityMentionName
    https://core.telegram.org/api/min
    """
    entities: list[raw.base.MessageEntity] = []
    for entity in text.entities:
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
