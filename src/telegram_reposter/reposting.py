"""Each new post of a chat a route reads, sent to every target of that route."""

import asyncio
from collections import deque
from typing import TYPE_CHECKING, Final

import structlog
from pyrogram import enums, filters
from pyrogram.errors import BadMsgNotification, SlowmodeWait
from pyrogram.errors.rpc_error import RPCError
from pyrogram.handlers import MessageHandler

from telegram_reposter.client import SLEEP_THRESHOLD

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pyrogram
    from pyrogram import types

    from telegram_reposter.sources import ResolvedRoute
    from telegram_reposter.types import ChatIdType

__all__ = [
    "REQUEST_ERRORS",
    "add_reposting",
]

_logger = structlog.stdlib.get_logger(__name__)

# Besides a refusal (`RPCError`), `kurigram` raises `OSError` on a lost connection or, as `TimeoutError`,
#  once its own retries run out, and `BadMsgNotification` for a request the server could not take.
#  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/session/session.py#L715-L780
REQUEST_ERRORS: Final[tuple[type[Exception], ...]] = (
    RPCError,
    OSError,
    BadMsgNotification,
)

# `kurigram` hands over each new message of a private chat or basic group by asking Telegram for
#  everything since the one before it, so in a burst a later message arrives once more.
#  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/client.py#L1004-L1026
_REMEMBERED_MESSAGES: Final[int] = 1000


def add_reposting(
    client: pyrogram.Client,
    *,
    routes: Sequence[ResolvedRoute],
) -> None:
    """Forward each new post of the chats `routes` read to their targets, from the next update on."""
    read: frozenset[ChatIdType] = frozenset().union(*(resolved.chats for resolved in routes))
    handled: deque[tuple[ChatIdType, int]] = deque(maxlen=_REMEMBERED_MESSAGES)

    async def on_message(
        _client: pyrogram.Client,
        message: types.Message,
        /,
    ) -> None:
        if message.chat is None or (chat_id := message.chat.id) is None or chat_id not in read:
            return

        # Telegram moves a group that grows or goes public into a new supergroup, whose id no route reads,
        #  and the group's last message says so.
        #  https://core.telegram.org/api/channel#migration
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/types/messages_and_media/message.py#L1239-L1241
        if message.migrate_to_chat_id is not None:
            _logger.warning(
                "on_message.upgrade",
                chat_id=chat_id,
                new_chat_id=message.migrate_to_chat_id,
            )
            return

        # Telegram copies each channel post into the channel's discussion group, and the post is read from
        #  the channel. A post saved in Saved Messages, a private chat, carries the same mark and is kept.
        #  https://core.telegram.org/api/discussion
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/types/messages_and_media/message.py#L1976-L1984
        if message.automatic_forward and message.chat.type is not enums.ChatType.PRIVATE:
            return

        key = (chat_id, message.id)
        if key in handled:
            return

        handled.append(key)
        await _repost(
            client,
            chat_id=chat_id,
            message_id=message.id,
            routes=routes,
        )

    # A post the account schedules arrives at once, numbered in the chat's schedule queue, not its history.
    #  https://core.telegram.org/api/scheduled-messages
    client.add_handler(
        MessageHandler(
            on_message,
            (~filters.service | filters.migrate_to_chat_id) & ~filters.scheduled,
        )
    )


async def _repost(
    client: pyrogram.Client,
    *,
    chat_id: ChatIdType,
    message_id: int,
    routes: Sequence[ResolvedRoute],
) -> None:
    log = _logger.bind(
        chat_id=chat_id,
        message_id=message_id,
    )

    # Two routes reading one chat may share a target, which still gets the post once.
    served: set[ChatIdType] = set()
    for resolved in routes:
        if chat_id not in resolved.chats:
            continue

        for target in resolved.route.targets:
            if target in served:
                continue

            served.add(target)
            target_log = log.bind(
                route=resolved.route.name,
                target=target,
            )

            try:
                await _forward(
                    client,
                    target=target,
                    chat_id=chat_id,
                    message_id=message_id,
                )

            # One target refusing or timing out leaves the rest of the targets still to be served.
            except REQUEST_ERRORS:
                target_log.exception("_repost.error")

            else:
                target_log.info("_repost.send")


async def _forward(
    client: pyrogram.Client,
    *,
    target: ChatIdType,
    chat_id: ChatIdType,
    message_id: int,
) -> None:
    try:
        await client.forward_messages(
            chat_id=target,
            from_chat_id=chat_id,
            message_ids=message_id,
        )

    # `kurigram` sleeps through a flood wait itself, but raises a target group's slow mode at once.
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/session/session.py#L740-L745
    except SlowmodeWait as er:
        if er.seconds is None or er.seconds > SLEEP_THRESHOLD:
            raise

        await asyncio.sleep(er.seconds)
        await client.forward_messages(
            chat_id=target,
            from_chat_id=chat_id,
            message_ids=message_id,
        )
