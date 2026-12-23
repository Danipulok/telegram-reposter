import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING

from telegram_reposter.deliveries import Deliveries, Status

if TYPE_CHECKING:
    import pytest


def test_a_row_outlives_the_store_and_a_later_status_replaces_the_earlier(tmp_path: Path) -> None:
    store_file: Path = tmp_path / "account.deliveries.sqlite"

    with Deliveries.open(store_file) as deliveries:
        deliveries.record(
            chat_id=-1001,
            message_ids=[7, 8],
            target=-2001,
            status=Status.SENDING,
        )

        deliveries.record(
            chat_id=-1001,
            message_ids=[7, 8],
            target=-2001,
            status=Status.SENT,
        )

    keys = [
        (-1001, 7, -2001),
        (-1001, 8, -2001),
        (-1001, 7, -2002),
        (-1002, 7, -2001),
    ]

    with Deliveries.open(store_file) as deliveries:
        handled = [
            deliveries.is_handled(
                chat_id=chat_id,
                message_id=message_id,
                target=target,
            )
            for chat_id, message_id, target in keys
        ]

    assert handled == [True, True, False, False]


def test_a_commit_does_not_wait_for_the_disk(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connections: list[sqlite3.Connection] = []
    connect = sqlite3.connect

    def remember_connection(
        database: Path,
        *,
        autocommit: bool,
    ) -> sqlite3.Connection:
        connection = connect(
            database,
            autocommit=autocommit,
        )

        connections.append(connection)

        return connection

    monkeypatch.setattr(sqlite3, "connect", remember_connection)

    with Deliveries.open(tmp_path / "account.deliveries.sqlite"):
        [connection] = connections
        modes = [
            connection.execute("PRAGMA journal_mode").fetchone(),
            connection.execute("PRAGMA synchronous").fetchone(),
        ]

    # `1` is `NORMAL`: https://www.sqlite.org/pragma.html#pragma_synchronous
    assert modes == [("wal",), (1,)]


def test_a_cursor_only_moves_forward_and_outlives_the_store_unless_its_pair_is_dropped(tmp_path: Path) -> None:
    store_file: Path = tmp_path / "account.deliveries.sqlite"

    with Deliveries.open(store_file) as deliveries:
        for chat_id, target, message_id in [(-1001, -2001, 9), (-1001, -2001, 5), (-1001, -2002, 3), (-1002, -2001, 4)]:
            deliveries.move_cursor(
                chat_id=chat_id,
                target=target,
                message_id=message_id,
            )

    with Deliveries.open(store_file) as deliveries:
        deliveries.keep_cursors({-1001: [-2001], -1002: [-2001], -1003: [-2001]})

        cursors = [
            deliveries.cursor(
                chat_id=chat_id,
                target=target,
            )
            for chat_id, target in [(-1001, -2001), (-1001, -2002), (-1002, -2001), (-1003, -2001)]
        ]

    assert cursors == [9, None, 4, None]
