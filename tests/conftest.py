from collections.abc import Generator
from itertools import count
from pathlib import Path
from unittest.mock import MagicMock

import pyrogram
import pytest
from pyrogram import raw

from telegram_reposter.deliveries import Deliveries


@pytest.fixture
def client() -> MagicMock:
    """A client whose peer of a chat holds the chat id as its `channel_id`."""
    double = MagicMock(spec=pyrogram.Client)
    double.sleep_threshold = 60
    double.resolve_peer.side_effect = lambda chat_id: raw.types.InputPeerChannel(
        channel_id=chat_id,
        access_hash=0,
    )

    double.rnd_id = count().__next__

    return double


@pytest.fixture
def store_file(tmp_path: Path) -> Path:
    return tmp_path / "account.deliveries.sqlite"


@pytest.fixture
def deliveries(store_file: Path) -> Generator[Deliveries]:
    with Deliveries.open(store_file) as store:
        yield store
