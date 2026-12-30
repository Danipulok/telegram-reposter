import uuid
from collections.abc import AsyncGenerator, Generator
from contextlib import AbstractContextManager
from functools import partial
from itertools import count
from pathlib import Path
from typing import Final, Protocol
from unittest.mock import MagicMock

import pyrogram
import pytest
from docker.errors import DockerException
from pyrogram import raw, types
from testcontainers.community.postgres import PostgresContainer

from telegram_reposter.deliveries import Deliveries, SqliteDeliveries
from telegram_reposter.postgres import PostgresDeliveries
from telegram_reposter.types import ChatIdType

_POSTGRES_IMAGE: Final[str] = "postgres:18-alpine"


class StoreOpener(Protocol):
    """Opens one store anew on each call, so a second call is a restart."""

    def __call__(self) -> AbstractContextManager[Deliveries]: ...


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--require-postgres",
        action="store_true",
        help="fail the PostgreSQL tests instead of skipping them when no server can start in Docker",
    )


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
    with SqliteDeliveries.open(store_file) as store:
        yield store


@pytest.fixture(scope="session")
def postgres_server(request: pytest.FixtureRequest) -> Generator[str]:
    """The connection string of a PostgreSQL server in Docker, for the whole run."""
    try:
        container = PostgresContainer(_POSTGRES_IMAGE, driver=None).start()
    except DockerException as er:
        if request.config.getoption("--require-postgres"):
            raise

        pytest.skip(f"no PostgreSQL server in Docker: {er}")

    try:
        yield container.get_connection_url()
    finally:
        container.stop()


@pytest.fixture
def postgres_schema() -> str:
    """A schema no other test uses, so tests share the server and none sees another's rows."""
    return f"test_{uuid.uuid7().hex}"


@pytest.fixture
def open_sqlite(store_file: Path) -> StoreOpener:
    return partial(SqliteDeliveries.open, store_file)


@pytest.fixture
def open_postgres(
    postgres_server: str,
    postgres_schema: str,
) -> StoreOpener:
    return partial(
        PostgresDeliveries.open,
        postgres_server,
        schema=postgres_schema,
    )


@pytest.fixture(
    params=[
        pytest.param("open_sqlite", id="sqlite"),
        pytest.param("open_postgres", id="postgres"),
    ],
)
def open_store(request: pytest.FixtureRequest) -> StoreOpener:
    """Each store in turn: a test taking it runs once per store."""
    opener: StoreOpener = request.getfixturevalue(request.param)
    return opener
