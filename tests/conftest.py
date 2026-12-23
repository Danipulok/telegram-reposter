from collections.abc import AsyncGenerator, Generator
from itertools import count
from pathlib import Path
from unittest.mock import MagicMock

import pyrogram
import pytest
from pyrogram import raw, types

from telegram_reposter.deliveries import Deliveries
from telegram_reposter.types import ChatIdType


@pytest.fixture
def history() -> dict[ChatIdType, list[types.Message]]:
    """The messages of each chat, which the `client` double serves as the chat's history."""
    return {}


@pytest.fixture
def client(history: dict[ChatIdType, list[types.Message]]) -> MagicMock:
    """A client whose peer of a chat holds the chat id as its `channel_id`, and whose chats hold `history`."""
    double = MagicMock(spec=pyrogram.Client)
    double.sleep_threshold = 60
    double.resolve_peer.side_effect = lambda chat_id: raw.types.InputPeerChannel(
        channel_id=chat_id,
        access_hash=0,
    )

    double.rnd_id = count().__next__

    async def get_chat_history(
        chat_id: ChatIdType,
        *,
        min_id: int = 0,
        reverse: bool = False,
    ) -> AsyncGenerator[types.Message]:
        # Newest first unless `reverse`, and `min_id` itself included, as `kurigram` reads it.
        #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/methods/messages/get_chat_history.py#L151
        messages = sorted(
            history.get(chat_id, []),
            key=lambda message: message.id,
            reverse=not reverse,
        )

        for message in messages:
            if message.id >= min_id:
                yield message

    double.get_chat_history.side_effect = get_chat_history

    return double


@pytest.fixture
def store_file(tmp_path: Path) -> Path:
    return tmp_path / "account.deliveries.sqlite"


@pytest.fixture
def deliveries(store_file: Path) -> Generator[Deliveries]:
    with Deliveries.open(store_file) as store:
        yield store
