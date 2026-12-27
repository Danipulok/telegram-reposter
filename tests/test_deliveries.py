import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Final

from telegram_reposter.deliveries import SqliteDeliveries, Status

if TYPE_CHECKING:
    import pytest

    from tests.conftest import StoreOpener

# Real chat ids pass 32 bits, so a column too narrow for them fails here.
_CHAT_ID: Final[int] = -1001234567890
_OTHER_CHAT_ID: Final[int] = -1001234567891
_TARGET: Final[int] = -1009876543210
_OTHER_TARGET: Final[int] = -1009876543211


def test_a_row_outlives_the_store_and_a_later_status_replaces_the_earlier(open_store: StoreOpener) -> None:
    with open_store() as deliveries:
        deliveries.record(
            chat_id=_CHAT_ID,
            message_ids=[7, 8],
            target=_TARGET,
            status=Status.SENDING,
        )

        deliveries.record(
            chat_id=_CHAT_ID,
            message_ids=[7, 8],
            target=_TARGET,
            status=Status.SENT,
        )

    keys = [
        (_CHAT_ID, 7, _TARGET),
        (_CHAT_ID, 8, _TARGET),
        (_CHAT_ID, 7, _OTHER_TARGET),
        (_OTHER_CHAT_ID, 7, _TARGET),
    ]

    with open_store() as deliveries:
        statuses = [
            deliveries.status(
                chat_id=chat_id,
                message_id=message_id,
                target=target,
            )
            for chat_id, message_id, target in keys
        ]

    assert statuses == [Status.SENT, Status.SENT, None, None]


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

    with SqliteDeliveries.open(tmp_path / "account.deliveries.sqlite"):
        [connection] = connections
        modes = [
            connection.execute("PRAGMA journal_mode").fetchone(),
            connection.execute("PRAGMA synchronous").fetchone(),
        ]

    # `1` is `NORMAL`: https://www.sqlite.org/pragma.html#pragma_synchronous
    assert modes == [("wal",), (1,)]


def test_a_cursor_only_moves_forward_and_outlives_the_store_unless_its_pair_is_dropped(
    open_store: StoreOpener,
) -> None:
    third_chat_id: int = -1001234567892
    pairs = [(_CHAT_ID, _TARGET), (_CHAT_ID, _OTHER_TARGET), (_OTHER_CHAT_ID, _TARGET), (third_chat_id, _TARGET)]

    with open_store() as deliveries:
        moves = [
            (_CHAT_ID, _TARGET, 9),
            (_CHAT_ID, _TARGET, 5),
            (_CHAT_ID, _OTHER_TARGET, 3),
            (_OTHER_CHAT_ID, _TARGET, 4),
        ]

        for chat_id, target, message_id in moves:
            deliveries.move_cursor(
                chat_id=chat_id,
                target=target,
                message_id=message_id,
            )

    with open_store() as deliveries:
        deliveries.keep_cursors({_CHAT_ID: [_TARGET], _OTHER_CHAT_ID: [_TARGET], third_chat_id: [_TARGET]})

        cursors = [
            deliveries.cursor(
                chat_id=chat_id,
                target=target,
            )
            for chat_id, target in pairs
        ]

    assert cursors == [9, None, 4, None]


def test_forget_drops_only_the_rows_it_names(open_store: StoreOpener) -> None:
    with open_store() as deliveries:
        deliveries.record(
            chat_id=_CHAT_ID,
            message_ids=[7, 8],
            target=_TARGET,
            status=Status.SENDING,
        )

        deliveries.forget(
            chat_id=_CHAT_ID,
            message_ids=[7],
            target=_TARGET,
        )

        statuses = [
            deliveries.status(
                chat_id=_CHAT_ID,
                message_id=message_id,
                target=_TARGET,
            )
            for message_id in [7, 8]
        ]

    assert statuses == [None, Status.SENDING]
