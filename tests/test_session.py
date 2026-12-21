import os
import sqlite3
import stat
import sys
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Final, Protocol

import pytest
from inline_snapshot import snapshot
from pyrogram.storage import UpdateState
from structlog.testing import capture_logs

from telegram_reposter.session import CommittingStorage

_PEER_ID: Final[int] = -1001234567890
_STATE: Final[UpdateState] = UpdateState(
    id=_PEER_ID,
    pts=7,
    qts=None,
    date=1,
    seq=None,
)


class Write(Protocol):
    async def __call__(self, storage: CommittingStorage, /) -> None: ...


@pytest.fixture
async def storage(tmp_path: Path) -> AsyncGenerator[CommittingStorage]:
    """An opened session file under `tmp_path`, its schema committed."""
    storage = CommittingStorage("account", workdir=tmp_path)

    await storage.open()

    yield storage

    # `kurigram` leaves `close` unannotated.
    await storage.close()  # type: ignore[no-untyped-call]


async def _peers(storage: CommittingStorage, /) -> None:
    await storage.update_peers([(_PEER_ID, 42, "channel", None)])


async def _usernames(storage: CommittingStorage, /) -> None:
    await storage.update_usernames([(_PEER_ID, ["example"])])


async def _update_state(storage: CommittingStorage, /) -> None:
    await storage.set_update_state(_STATE)


async def _saved(storage: CommittingStorage, /) -> None:
    await storage.save()


async def _update_state_deleted(storage: CommittingStorage, /) -> None:
    await storage.set_update_state(_STATE)
    await storage.delete_update_state(_PEER_ID)


async def _update_state_deleted_only(storage: CommittingStorage, /) -> None:
    await storage.delete_update_state(_PEER_ID)


@pytest.mark.parametrize(
    ("write", "query", "expected"),
    [
        pytest.param(_peers, "SELECT id FROM peers", [(_PEER_ID,)], id="peers"),
        pytest.param(_usernames, "SELECT username FROM usernames", [("example",)], id="usernames"),
        pytest.param(_update_state, "SELECT pts FROM update_state", [(7,)], id="update-state"),
        pytest.param(_update_state_deleted, "SELECT pts FROM update_state", [], id="update-state-deleted"),
    ],
)
async def test_another_connection_reads_a_write_as_soon_as_it_returns(
    storage: CommittingStorage,
    tmp_path: Path,
    *,
    write: Write,
    query: str,
    expected: list[tuple[int | str, ...]],
) -> None:
    await write(storage)

    # Short of a commit the reader sees the file as it was before the write; once the open
    #  transaction outgrows the page cache it gets `database is locked` instead.
    reader = sqlite3.connect(tmp_path / "account.session", timeout=0)

    try:
        rows = reader.execute(query).fetchall()
    finally:
        reader.close()

    assert rows == expected


async def test_a_reader_holding_the_file_never_blocks_a_write(
    storage: CommittingStorage,
    tmp_path: Path,
) -> None:
    reader = sqlite3.connect(tmp_path / "account.session", timeout=0)

    try:
        reader.execute("BEGIN")
        reader.execute("SELECT id FROM peers").fetchall()

        await _peers(storage)
    finally:
        reader.close()


def _modes(directory: Path) -> dict[str, str]:
    return {path.name: stat.filemode(path.stat().st_mode) for path in directory.iterdir()}


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no Unix file modes")
async def test_only_the_owner_can_read_the_session_files(tmp_path: Path) -> None:
    umask = os.umask(0o022)

    try:
        for _start in range(2):
            storage = CommittingStorage("account", workdir=tmp_path)
            await storage.open()
            await _peers(storage)

            modes = _modes(tmp_path)
            await storage.close()  # type: ignore[no-untyped-call]

            assert modes == {
                "account.session": "-rw-------",
                "account.session-shm": "-rw-------",
                "account.session-wal": "-rw-------",
            }
    finally:
        os.umask(umask)


@pytest.mark.parametrize(
    "write",
    [
        pytest.param(_peers, id="peers"),
        pytest.param(_usernames, id="usernames"),
        pytest.param(_update_state, id="update-state"),
        pytest.param(_update_state_deleted_only, id="update-state-deleted"),
        pytest.param(_saved, id="save"),
    ],
)
async def test_a_failed_write_is_logged_and_the_next_one_lands(
    storage: CommittingStorage,
    tmp_path: Path,
    *,
    write: Write,
) -> None:
    # Another connection holding the write lock fails the write, as a full disk does, once `kurigram`'s 1 s wait ends.
    writer = sqlite3.connect(tmp_path / "account.session", timeout=0)
    writer.execute("BEGIN IMMEDIATE")

    try:
        with capture_logs() as logs:
            await write(storage)
    finally:
        writer.close()

    await _update_state(storage)

    reader = sqlite3.connect(tmp_path / "account.session", timeout=0)

    try:
        rows = [
            reader.execute("SELECT id FROM peers").fetchall(),
            reader.execute("SELECT pts FROM update_state").fetchall(),
        ]
    finally:
        reader.close()

    assert [{**log, "error": repr(log["error"])} for log in logs] == snapshot(
        [
            {
                "error": "OperationalError('database is locked')",
                "event": "CommittingStorage._committed.error",
                "log_level": "warning",
            }
        ]
    )
    assert rows == [[], [(7,)]]


async def test_a_commit_does_not_wait_for_the_disk(storage: CommittingStorage) -> None:
    assert storage.conn.execute("PRAGMA synchronous").fetchall() == [(1,)]
