"""The MTProto client of the account."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import pyrogram

from telegram_reposter.session import CommittingStorage

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "SLEEP_THRESHOLD",
    "TelegramApp",
    "build_client",
]

# A flood wait of up to a minute is slept through, so the request it holds up still goes. `kurigram`'s default
#  of 10 s raises instead, so a request at start or a forward held up by a longer wait would fail.
#  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/session/session.py#L98
SLEEP_THRESHOLD: Final[int] = 60

# Updates are handled one at a time. With `kurigram`'s default of up to 32 workers, a burst of posts
#  shared one rate limit, each forward slept through ten 2 s flood waits until `kurigram` gave up
#  with `TimeoutError`, and the rest landed out of order.
#  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/client.py#L321
#  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/session/session.py#L715-L780
_WORKERS: Final[int] = 1


@dataclass(frozen=True, slots=True)
class TelegramApp:
    """The application a user account logs in through, registered at https://my.telegram.org/apps."""

    api_id: int
    api_hash: str


def build_client(
    session: str,
    *,
    app: TelegramApp,
    workdir: Path,
) -> pyrogram.Client:
    """A client for the account whose session file is `<workdir>/<session>.session`."""
    return pyrogram.Client(
        name=session,
        api_id=app.api_id,
        api_hash=app.api_hash,
        sleep_threshold=SLEEP_THRESHOLD,
        workers=_WORKERS,
        # `kurigram` parses every new message of every chat before any handler filter, and for a reply,
        #  a topic post, a story or a sticker it asks Telegram for what it points at; a flood wait on that
        #  request dropped the source post. A forward needs only the chat and message ids.
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/types/messages_and_media/message.py#L2445-L2452
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/types/messages_and_media/message.py#L1582-L1591
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/types/messages_and_media/story.py#L284-L289
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/types/messages_and_media/sticker.py#L207-L212
        fetch_replies=False,
        fetch_topics=False,
        fetch_stories=False,
        fetch_stickers=False,
        storage_engine=CommittingStorage(
            session,
            workdir=workdir,
        ),
    )
