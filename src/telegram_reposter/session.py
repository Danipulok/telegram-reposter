"""The session file of the account."""

import contextlib
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Final, override

import structlog
from pyrogram.storage import SQLiteStorage, UpdateState

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable

__all__ = [
    "CommittingStorage",
]

_logger = structlog.stdlib.get_logger(__name__)

# Read and written by its owner only: the file holds the account's login key.
_FILE_MODE: Final[int] = 0o600


class CommittingStorage(SQLiteStorage):
    """A `kurigram` session file only its owner can read, whose every write is committed as it lands."""

    def __init__(
        self,
        name: str,
        *,
        workdir: Path,
    ) -> None:
        # In WAL mode a reader, such as a backup, never blocks a commit; in the default mode a commit
        #  waits `kurigram`'s 1 s for the reader, then raises `database is locked`.
        #  https://sqlite.org/wal.html#concurrency
        super().__init__(
            name,
            workdir=workdir,
            use_wal=True,
        )

        self._files: tuple[Path, ...] = tuple(Path(f"{self.database}{suffix}") for suffix in ("", "-wal", "-shm"))

    @override
    async def open(self) -> None:
        # `kurigram` leaves `open` unannotated.
        await super().open()  # type: ignore[no-untyped-call]

        # SQLite creates the file and its `-wal` and `-shm` files with the umask's mode, often readable by every
        #  local user; once the file is `0600`, the `-wal` and `-shm` files SQLite makes later get the same mode.
        #  https://github.com/sqlite/sqlite/blob/2f98790dd224128726c92a5771334d50fbab5f3a/src/os_unix.c#L6477-L6533
        #  https://github.com/sqlite/sqlite/blob/2f98790dd224128726c92a5771334d50fbab5f3a/src/os_unix.c#L5051-L5054
        for path in self._files:
            path.chmod(_FILE_MODE)

        # Python's default, `FULL`, syncs the disk at every commit, which takes milliseconds inside the event loop for
        #  every update of every chat; in WAL mode `NORMAL` keeps a commit through a crash of the process.
        #  https://www.sqlite.org/pragma.html#pragma_synchronous
        self.conn.execute("PRAGMA synchronous = NORMAL")

    # These four writers of `kurigram` 2.2.28 leave their transaction open until the next `save()`,
    #  which runs only at the first start, at stop and at gap recovery; a crash loses what they wrote.
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/storage/sqlite_storage.py#L343-L420
    @contextlib.contextmanager
    def _committed(self) -> Generator[None]:
        # `kurigram` writes the session before it hands an update over, so a failed write, on a full disk for one,
        #  would drop the update; the ids a forward needs were stored at start, so the update goes on without it.
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/client.py#L918-L940
        try:
            with self.conn:
                yield
        except sqlite3.Error as er:
            _logger.warning("CommittingStorage._committed.error", error=er)

    @override
    async def update_peers(self, peers: Iterable[tuple[int, int, str, str | None]]) -> None:
        with self._committed():
            await super().update_peers(peers)

    @override
    async def update_usernames(self, usernames: Iterable[tuple[int, list[str | None]]]) -> None:
        with self._committed():
            await super().update_usernames(usernames)

    @override
    async def set_update_state(self, update_state: UpdateState | Iterable[UpdateState]) -> None:
        with self._committed():
            await super().set_update_state(update_state)

    @override
    async def delete_update_state(self, state_id: int | Iterable[int]) -> None:
        with self._committed():
            # `kurigram` leaves this one unannotated.
            await super().delete_update_state(state_id)  # type: ignore[no-untyped-call]

    # `kurigram` saves at stop before it sends the posts already received, so a failed save would drop them.
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/methods/auth/terminate.py#L53-L54
    @override
    async def save(self) -> None:
        with self._committed():
            # `kurigram` leaves `save` unannotated.
            await super().save()  # type: ignore[no-untyped-call]
