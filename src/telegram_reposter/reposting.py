"""Each new post of a chat a route reads, sent to every target of that route."""

import asyncio
from typing import TYPE_CHECKING, Final

import structlog
from pyrogram import enums, filters
from pyrogram.errors import BadMsgNotification
from pyrogram.errors.rpc_error import RPCError
from pyrogram.handlers import MessageHandler

from telegram_reposter.config import Mode
from telegram_reposter.deliveries import Status

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    import pyrogram
    from pyrogram import types

    from telegram_reposter.deliveries import Deliveries
    from telegram_reposter.sources import ResolvedRoute
    from telegram_reposter.types import ChatIdType

__all__ = [
    "REQUEST_ERRORS",
    "add_reposting",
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


def add_reposting(
    client: pyrogram.Client,
    *,
    routes: Sequence[ResolvedRoute],
    deliveries: Deliveries,
) -> None:
    """Send each new post of the chats `routes` read to their targets, from the next update on."""
    read: frozenset[ChatIdType] = frozenset().union(*(resolved.chats for resolved in routes))

    async def on_message(
        _client: pyrogram.Client,
        message: types.Message,
        /,
    ) -> None:
        if message.chat is None or (chat_id := message.chat.id) is None or chat_id not in read:
            return

        # Telegram copies each channel post into its discussion group; the post is read from the channel.
        #  https://core.telegram.org/api/discussion
        if message.automatic_forward and message.chat.type is not enums.ChatType.PRIVATE:
            return

        # `kurigram` hands a message over twice in a burst, and an album item by item: the first row stops the rest.
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/client.py#L1004-L1026
        pending = {
            target: resolved
            for target, resolved in _targets(chat_id, routes=routes).items()
            if not deliveries.is_handled(
                chat_id=chat_id,
                message_id=message.id,
                target=target,
            )
        }

        if not pending:
            return

        message_ids: list[int] = [message.id]
        if message.media_group_id is not None:
            try:
                message_ids = await _album_ids(
                    client,
                    chat_id=chat_id,
                    message_id=message.id,
                )

            # The album's next item reads it again.
            except REQUEST_ERRORS:
                _logger.exception(
                    "_repost.error",
                    chat_id=chat_id,
                    message_ids=[message.id],
                )

                return

        await _repost(
            client,
            chat_id=chat_id,
            message_ids=message_ids,
            targets=pending,
            deliveries=deliveries,
        )

    client.add_handler(
        MessageHandler(
            on_message,
            ~filters.service & ~filters.scheduled,
        )
    )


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


async def _repost(
    client: pyrogram.Client,
    *,
    chat_id: ChatIdType,
    message_ids: Sequence[int],
    targets: Mapping[ChatIdType, ResolvedRoute],
    deliveries: Deliveries,
) -> None:
    for target, resolved in targets.items():
        log = _logger.bind(
            chat_id=chat_id,
            message_ids=message_ids,
            route=resolved.route.name,
            target=target,
            mode=resolved.route.mode,
        )

        deliveries.record(
            chat_id=chat_id,
            message_ids=message_ids,
            target=target,
            status=Status.SENDING,
        )

        # A forward without its author is Telegram's own copy: text, formatting, media and the album stay.
        #  https://core.telegram.org/method/messages.forwardMessages
        try:
            await client.forward_messages(
                chat_id=target,
                from_chat_id=chat_id,
                message_ids=message_ids,
                hide_sender_name=resolved.route.mode is Mode.COPY,
            )

        # A timeout comes after the request went out, so the post may be there: it stays `sending`, never sent twice.
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/session/session.py#L679-L696
        except OSError:
            log.exception("_repost.error")

        # One target refusing leaves the rest of the targets still to be served.
        except REQUEST_ERRORS:
            deliveries.record(
                chat_id=chat_id,
                message_ids=message_ids,
                target=target,
                status=Status.FAILED,
            )

            log.exception("_repost.error")

        else:
            deliveries.record(
                chat_id=chat_id,
                message_ids=message_ids,
                target=target,
                status=Status.SENT,
            )

            log.info("_repost.send")
