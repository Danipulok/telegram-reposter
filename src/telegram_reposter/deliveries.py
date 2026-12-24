"""Which source message went to which target, kept in a SQLite file so it outlives a restart."""

import sqlite3
from contextlib import closing, contextmanager
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Self

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence
    from pathlib import Path

    from telegram_reposter.types import ChatIdType

__all__ = [
    "Deliveries",
    "Status",
]

_SCHEMA: Final[str] = """
CREATE TABLE IF NOT EXISTS deliveries (
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    target_id INTEGER NOT NULL,
    status TEXT NOT NULL,
    PRIMARY KEY (chat_id, message_id, target_id)
) STRICT, WITHOUT ROWID
"""


class Status(StrEnum):
    """Where a message stands in a target; `sending` is also a send whose answer never came."""

    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"


class Deliveries:
    """One row per source message and target; any row means the message was handled for that target."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    @classmethod
    @contextmanager
    def open(cls, path: Path) -> Generator[Self]:
        """The store in the file at `path`, created on first use."""
        # Each statement commits on its own, so a crash keeps every row written before it.
        #  https://www.sqlite.org/atomiccommit.html
        with closing(sqlite3.connect(path, autocommit=True)) as connection:
            # A commit then skips the wait for the disk, which stalled every update for 4ms per post;
            #  a power loss may undo the last commits and send those posts again, a process crash undoes none.
            #  https://www.sqlite.org/pragma.html#pragma_synchronous
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = NORMAL")
            connection.execute(_SCHEMA)
            yield cls(connection)

    def is_handled(
        self,
        *,
        chat_id: ChatIdType,
        message_id: int,
        target: ChatIdType,
    ) -> bool:
        row = self._connection.execute(
            "SELECT 1 FROM deliveries WHERE chat_id = ? AND message_id = ? AND target_id = ?",
            (chat_id, message_id, target),
        ).fetchone()

        return row is not None

    def record(
        self,
        *,
        chat_id: ChatIdType,
        message_ids: Sequence[int],
        target: ChatIdType,
        status: Status,
    ) -> None:
        self._connection.executemany(
            "INSERT INTO deliveries VALUES (?, ?, ?, ?)"
            " ON CONFLICT (chat_id, message_id, target_id) DO UPDATE SET status = excluded.status",
            [(chat_id, message_id, target, status) for message_id in message_ids],
        )

    def forget(
        self,
        *,
        chat_id: ChatIdType,
        message_ids: Sequence[int],
        target: ChatIdType,
    ) -> None:
        """Drop the rows, so the messages count as never handled for `target`."""
        self._connection.executemany(
            "DELETE FROM deliveries WHERE chat_id = ? AND message_id = ? AND target_id = ?",
            [(chat_id, message_id, target) for message_id in message_ids],
        )
