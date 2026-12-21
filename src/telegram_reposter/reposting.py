"""Each new post of a chat a route reads, sent to every target of that route."""

import asyncio
from collections import deque
from typing import TYPE_CHECKING, Final, Protocol, cast

import structlog
from pyrogram import enums, filters, raw, utils
from pyrogram.dispatcher import Dispatcher
from pyrogram.errors import (
    AuthKeyDuplicated,
    BadMsgNotification,
    SlowmodeWait,
    Unauthorized,
)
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
    "LOGIN_ERRORS",
    "REQUEST_ERRORS",
    "add_reposting",
    "end_run",
]

_logger = structlog.stdlib.get_logger(__name__)

type _NewMessageUpdateType = (
    raw.types.UpdateNewMessage
    | raw.types.UpdateNewChannelMessage
    | raw.types.UpdateNewScheduledMessage
    | raw.types.UpdateNewEphemeralMessage
)


# Besides a refusal (`RPCError`), `kurigram` raises `OSError` on a lost connection or, as `TimeoutError`,
#  once its own retries run out, and `BadMsgNotification` for a request the server could not take.
#  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/session/session.py#L715-L780
REQUEST_ERRORS: Final[tuple[type[Exception], ...]] = (
    RPCError,
    OSError,
    BadMsgNotification,
)

# The login ended or the account is banned or deleted, so every later request fails the same way. A login two
#  connections use at once ends as `AUTH_KEY_DUPLICATED`, a 406 error rather than an `Unauthorized` one.
#  https://core.telegram.org/api/errors#406-not-acceptable
LOGIN_ERRORS: Final[tuple[type[RPCError], ...]] = (
    Unauthorized,
    AuthKeyDuplicated,
)

# `kurigram` hands over each new message of a private chat or basic group by asking Telegram for
#  everything since the one before it, so in a burst a later message arrives once more.
#  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/client.py#L1004-L1026
_REMEMBERED_MESSAGES: Final[int] = 1000


class _Parser(Protocol):
    """An update parser of `kurigram`'s dispatcher: the parsed update and the type of handler it goes to."""

    # `kurigram` calls a parser with three positional arguments.
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/dispatcher.py#L489-L492
    async def __call__(  # noqa: PLR0917
        self,
        update: _NewMessageUpdateType,
        users: dict[int, raw.base.User],
        chats: dict[int, raw.base.Chat],
        /,
    ) -> tuple[types.Message | None, type]: ...


def add_reposting(
    client: pyrogram.Client,
    *,
    routes: Sequence[ResolvedRoute],
    stopped: asyncio.Future[None],
) -> None:
    """Forward each new post of the chats `routes` read to their targets, from the next update on.

    The first `LOGIN_ERRORS` error of an update, a parse or a forward is set on `stopped`, and nothing more is sent
    once `stopped` is done.
    """
    read: frozenset[ChatIdType] = frozenset().union(*(resolved.chats for resolved in routes))
    handled: deque[tuple[ChatIdType, int]] = deque(maxlen=_REMEMBERED_MESSAGES)

    _parse_only_read(
        client,
        read=read,
        stopped=stopped,
    )
    _log_failed_updates(
        client,
        stopped=stopped,
    )

    async def on_message(
        _client: pyrogram.Client,
        message: types.Message,
        /,
    ) -> None:
        if message.chat is None or (chat_id := message.chat.id) is None:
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
            stopped=stopped,
        )

    # A post the account schedules arrives at once, numbered in the chat's schedule queue, not its history.
    #  https://core.telegram.org/api/scheduled-messages
    client.add_handler(
        MessageHandler(
            on_message,
            (~filters.service | filters.migrate_to_chat_id) & ~filters.scheduled,
        )
    )


def _parse_only_read(
    client: pyrogram.Client,
    *,
    read: frozenset[ChatIdType],
    stopped: asyncio.Future[None],
) -> None:
    """Have `client` parse a new message only in a chat of `read`, logging a failed parse with the message's ids."""
    # `kurigram` keys its parsers by each update type, after first building them keyed by tuples of types.
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/dispatcher.py#L384-L386
    parsers = cast("dict[type[raw.base.Update], _Parser]", client.dispatcher.update_parsers)
    parse_message = parsers[raw.types.UpdateNewMessage]

    # `kurigram` parses each new message of every chat before any handler filter, and may ask Telegram for its
    #  sender there; a failed request then dropped the post with only `kurigram`'s own traceback. A message of a
    #  chat no route reads is not parsed, and a failed parse of a read one is logged with its ids. It takes
    #  three positional arguments, as `_Parser` says.
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/dispatcher.py#L491-L505
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/types/messages_and_media/message.py#L1644-L1650
    async def parse_read_message(  # noqa: PLR0917
        update: _NewMessageUpdateType,
        users: dict[int, raw.base.User],
        chats: dict[int, raw.base.Chat],
        /,
    ) -> tuple[types.Message | None, type]:
        # A bot's ephemeral message, which only this account sees, has no id to forward: `kurigram` gives it `0`.
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/types/messages_and_media/message.py#L2307-L2309
        if isinstance(update, raw.types.UpdateNewEphemeralMessage):
            return None, type(None)

        message = update.message
        peer = message.peer_id
        if peer is None or (chat_id := utils.get_peer_id(peer)) not in read:
            return None, type(None)

        try:
            return await parse_message(update, users, chats)
        except LOGIN_ERRORS as er:
            end_run(stopped, error=er)
            return None, type(None)
        except REQUEST_ERRORS:
            _logger.exception(
                "parse_read_message.error",
                chat_id=chat_id,
                message_id=message.id,
            )
            return None, type(None)

    for update_type in Dispatcher.NEW_MESSAGE_UPDATES:
        parsers[update_type] = parse_read_message


def _log_failed_updates(
    client: pyrogram.Client,
    *,
    stopped: asyncio.Future[None],
) -> None:
    """Have `client` log a batch of updates it fails to take, and set a `LOGIN_ERRORS` error on `stopped`."""
    kurigram_handle_updates = client.handle_updates

    # Before it hands updates over, `kurigram` asks Telegram for a private chat's or basic group's new message, and
    #  for the senders of a channel or supergroup message it does not know, whether a route reads that chat or not;
    #  it goes on past a timeout or a few refusals of the second request. Any other error ended the batch with only
    #  asyncio's "Task exception was never retrieved", so its posts were lost with no line of ours.
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/client.py#L956-L989
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/client.py#L1004-L1026
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/session/session.py#L526
    async def handle_updates(updates: raw.base.Updates) -> None:
        try:
            # `kurigram` leaves `handle_updates` unannotated.
            await kurigram_handle_updates(updates)  # type: ignore[no-untyped-call]
        except LOGIN_ERRORS as er:
            end_run(stopped, error=er)
        except REQUEST_ERRORS:
            _logger.exception("handle_updates.error")

    # The session calls `handle_updates` through the client, so the one on the client is what runs.
    client.handle_updates = handle_updates  # type: ignore[method-assign]


def end_run(
    stopped: asyncio.Future[None],
    *,
    error: Exception,
) -> None:
    """Set the first `error` that stops the run on `stopped`; the later ones say the same."""
    if not stopped.done():
        stopped.set_exception(error)


async def _repost(
    client: pyrogram.Client,
    *,
    chat_id: ChatIdType,
    message_id: int,
    routes: Sequence[ResolvedRoute],
    stopped: asyncio.Future[None],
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

            # Every request fails the same way once the run stops for good, so neither a post still queued nor
            #  the rest of the targets of the one in flight is tried.
            if stopped.done():
                target_log.warning("_repost.skip")
                return

            try:
                await _forward(
                    client,
                    target=target,
                    chat_id=chat_id,
                    message_id=message_id,
                    log=target_log,
                )

            except LOGIN_ERRORS as er:
                end_run(stopped, error=er)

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
    log: structlog.stdlib.BoundLogger,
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

        log.info("_forward.wait", seconds=er.seconds)
        await asyncio.sleep(er.seconds)
        await client.forward_messages(
            chat_id=target,
            from_chat_id=chat_id,
            message_ids=message_id,
        )
