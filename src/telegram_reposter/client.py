"""The MTProto client of the account."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import pyrogram

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "TelegramApp",
    "build_client",
]

# `kurigram` raises a flood wait above its default of 10 s instead of waiting it out; Telegram asked for 30 s at start.
#  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/session/session.py#L98
_SLEEP_THRESHOLD: Final[int] = 60

# With `kurigram`'s default of many workers, a burst of posts hit flood waits until forwards timed out, out of order.
#  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/client.py#L321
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
        workdir=workdir,
        sleep_threshold=_SLEEP_THRESHOLD,
        workers=_WORKERS,
        # A forward needs only the ids, and fetching what a reply or a sticker points at hit flood waits.
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/types/messages_and_media/message.py#L2445-L2452
        fetch_replies=False,
        fetch_topics=False,
        fetch_stories=False,
        fetch_stickers=False,
    )
