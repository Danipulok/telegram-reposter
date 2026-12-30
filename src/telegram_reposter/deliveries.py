"""Which source message went to which target, and how far each target read each chat."""

import abc
import sqlite3
from contextlib import closing, contextmanager
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Self, override

if TYPE_CHECKING:
    from collections.abc import Collection, Generator, Mapping, Sequence
    from pathlib import Path

    from telegram_reposter.types import ChatIdType

__all__ = [
    "Deliveries",
    "SqliteDeliveries",
    "Status",
    "StoreError",
]

_SQLITE_TABLES: Final[tuple[str, ...]] = (
    """
    CREATE TABLE IF NOT EXISTS deliveries (
        chat_id INTEGER NOT NULL,
        message_id INTEGER NOT NULL,
        target_id INTEGER NOT NULL,
        status TEXT NOT NULL,
        PRIMARY KEY (chat_id, message_id, target_id)
    ) STRICT, WITHOUT ROWID
    """,
    """
    CREATE TABLE IF NOT EXISTS cursors (
        chat_id INTEGER NOT NULL,
        target_id INTEGER NOT NULL,
        message_id INTEGER NOT NULL,
        PRIMARY KEY (chat_id, target_id)
    ) STRICT, WITHOUT ROWID
    """,
)


class Status(StrEnum):
    """Where a message stands in a target; `sending` is also a send whose answer never came."""

    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    SKIPPED = "skipped"


class StoreError(Exception):
    """The store cannot be opened or reached; the message is one line for the user."""


class Deliveries(abc.ABC):
    """One row per source message and target, any row meaning it was handled there; one cursor per chat and target."""

    def is_handled(
        self,
        *,
        chat_id: ChatIdType,
        message_id: int,
        target: ChatIdType,
    ) -> bool:
        status = self.status(
            chat_id=chat_id,
            message_id=message_id,
            target=target,
        )

        return status is not None

    @abc.abstractmethod
    def status(
        self,
        *,
        chat_id: ChatIdType,
        message_id: int,
        target: ChatIdType,
    ) -> Status | None:
        """Where the message stands in `target`, or `None` when it was never handled there."""

    @abc.abstractmethod
    def record(
        self,
        *,
        chat_id: ChatIdType,
        message_ids: Sequence[int],
        target: ChatIdType,
        status: Status,
    ) -> None: ...

    @abc.abstractmethod
    def forget(
        self,
        *,
        chat_id: ChatIdType,
        message_ids: Sequence[int],
        target: ChatIdType,
    ) -> None:
        """Drop the rows, so the messages count as never handled for `target`."""

    @abc.abstractmethod
    def cursor(
        self,
        *,
        chat_id: ChatIdType,
        target: ChatIdType,
    ) -> int | None:
        """The id of the chat's message `target` read up to, or `None` when it never read the chat."""

    @abc.abstractmethod
    def move_cursor(
        self,
        *,
        chat_id: ChatIdType,
        target: ChatIdType,
        message_id: int,
    ) -> None:
        """Mark the chat read up to `message_id` for `target`; a cursor never moves back."""

    @abc.abstractmethod
    def keep_cursors(self, targets: Mapping[ChatIdType, Collection[ChatIdType]]) -> None:
        """Keep only the cursors of each chat to its `targets`, so a pair put back later reads as new."""


class SqliteDeliveries(Deliveries):
    """The store in one SQLite file."""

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
            for statement in _SQLITE_TABLES:
                connection.execute(statement)

            yield cls(connection)

    @override
    def status(
        self,
        *,
        chat_id: ChatIdType,
        message_id: int,
        target: ChatIdType,
    ) -> Status | None:
        row = self._connection.execute(
            "SELECT status FROM deliveries WHERE chat_id = ? AND message_id = ? AND target_id = ?",
            (chat_id, message_id, target),
        ).fetchone()

        return None if row is None else Status(row[0])

    @override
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

    @override
    def forget(
        self,
        *,
        chat_id: ChatIdType,
        message_ids: Sequence[int],
        target: ChatIdType,
    ) -> None:
        self._connection.executemany(
            "DELETE FROM deliveries WHERE chat_id = ? AND message_id = ? AND target_id = ?",
            [(chat_id, message_id, target) for message_id in message_ids],
        )

    @override
    def cursor(
        self,
        *,
        chat_id: ChatIdType,
        target: ChatIdType,
    ) -> int | None:
        row = self._connection.execute(
            "SELECT message_id FROM cursors WHERE chat_id = ? AND target_id = ?",
            (chat_id, target),
        ).fetchone()

        return None if row is None else row[0]

    @override
    def move_cursor(
        self,
        *,
        chat_id: ChatIdType,
        target: ChatIdType,
        message_id: int,
    ) -> None:
        self._connection.execute(
            "INSERT INTO cursors VALUES (?, ?, ?)"
            " ON CONFLICT (chat_id, target_id) DO UPDATE SET message_id = max(message_id, excluded.message_id)",
            (chat_id, target, message_id),
        )

    @override
    def keep_cursors(self, targets: Mapping[ChatIdType, Collection[ChatIdType]]) -> None:
        stored = self._connection.execute("SELECT chat_id, target_id FROM cursors").fetchall()
        self._connection.executemany(
            "DELETE FROM cursors WHERE chat_id = ? AND target_id = ?",
            [(chat_id, target) for chat_id, target in stored if target not in targets.get(chat_id, ())],
        )
