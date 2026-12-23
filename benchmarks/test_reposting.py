"""How long the handler takes over one new post, without the network or the disk."""

import asyncio
from itertools import count
from pathlib import Path
from typing import TYPE_CHECKING, Final
from unittest.mock import MagicMock

import pyrogram
from pyrogram import enums, types
from pyrogram.handlers import MessageHandler

from telegram_reposter.config import Route, Sources
from telegram_reposter.deliveries import Deliveries
from telegram_reposter.reposting import add_reposting
from telegram_reposter.sources import ResolvedRoute
from telegram_reposter.types import ChatIdType

if TYPE_CHECKING:
    from pytest_codspeed import BenchmarkFixture

_ROUTE_COUNT: Final[int] = 100

# SQLite's name for a database that lives in memory only: https://www.sqlite.org/inmemorydb.html
_IN_MEMORY: Final[Path] = Path(":memory:")


async def _forward_messages(**_request: ChatIdType | list[int]) -> None:
    return None


def _route(chat_id: ChatIdType) -> ResolvedRoute:
    return ResolvedRoute(
        route=Route(
            name=f"route{-chat_id}",
            sources=Sources(chats=frozenset({chat_id})),
            targets=(chat_id - 1000,),
        ),
        chats=frozenset({chat_id}),
    )


def _measure_new_posts(
    benchmark: BenchmarkFixture,
    *,
    routes: list[ResolvedRoute],
    chat_id: ChatIdType,
) -> None:
    client = MagicMock(spec=pyrogram.Client)
    client.forward_messages = _forward_messages

    chat = types.Chat(
        id=chat_id,
        type=enums.ChatType.CHANNEL,
    )

    # Each round is a new post, as a post handed over again is skipped before any work.
    message_ids = count(1)

    # The store's statements run in memory, since a file would add the disk's own time to the handler's.
    with Deliveries.open(_IN_MEMORY) as deliveries, asyncio.Runner() as runner:
        add_reposting(
            client,
            routes=routes,
            deliveries=deliveries,
        )

        handler = client.add_handler.call_args.args[0]
        assert isinstance(handler, MessageHandler)

        def handle_a_new_post() -> None:
            post = types.Message(
                id=next(message_ids),
                chat=chat,
            )

            runner.run(handler.callback(client, post))

        benchmark(handle_a_new_post)


def test_a_post_of_a_chat_one_route_reads(benchmark: BenchmarkFixture) -> None:
    _measure_new_posts(
        benchmark,
        routes=[_route(-1001)],
        chat_id=-1001,
    )


def test_a_post_of_a_chat_one_of_many_routes_reads(benchmark: BenchmarkFixture) -> None:
    _measure_new_posts(
        benchmark,
        routes=[_route(-1001 - index) for index in range(_ROUTE_COUNT)],
        chat_id=-1001 - _ROUTE_COUNT // 2,
    )
