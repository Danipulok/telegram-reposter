"""How long one new post takes from the handler through its send, once the catch-up is over, with no network or disk."""

import asyncio
import random
from contextlib import AsyncExitStack
from itertools import count
from pathlib import Path
from typing import TYPE_CHECKING, Final
from unittest.mock import MagicMock

import pyrogram
from pyrogram import enums, raw, types
from pyrogram.handlers import MessageHandler

from telegram_reposter.config import Route, Sources
from telegram_reposter.deliveries import SqliteDeliveries
from telegram_reposter.reposting import add_reposting
from telegram_reposter.sending import Limits, Sender
from telegram_reposter.sources import ResolvedRoute
from telegram_reposter.types import ChatIdType

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from pytest_codspeed import BenchmarkFixture

_ROUTE_COUNT: Final[int] = 100

# SQLite's name for a database that lives in memory only: https://www.sqlite.org/inmemorydb.html
_IN_MEMORY: Final[Path] = Path(":memory:")

_LIMITS: Final[Limits] = Limits(
    caption=1024,
    message=4096,
)


async def _same_peer(peer_id: ChatIdType) -> ChatIdType:
    return peer_id


async def _no_history(
    _chat_id: ChatIdType,
    **_options: int | bool,
) -> AsyncGenerator[types.Message]:
    messages: tuple[types.Message, ...] = ()
    for message in messages:
        yield message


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
    sent = asyncio.Event()

    async def invoke(
        _query: raw.functions.messages.ForwardMessages,
        **_options: int,
    ) -> None:
        sent.set()

    client = MagicMock(spec=pyrogram.Client)
    client.invoke = invoke
    client.resolve_peer = _same_peer
    client.rnd_id = count().__next__
    client.get_chat_history = _no_history

    chat = types.Chat(
        id=chat_id,
        type=enums.ChatType.CHANNEL,
    )

    # Each round is a new post, as a post handed over again is skipped before any work.
    message_ids = count(1)

    # The store's statements run in memory, since a file would add the disk's own time to the handler's.
    with SqliteDeliveries.open(_IN_MEMORY) as deliveries, asyncio.Runner() as runner:
        running = AsyncExitStack()

        async def start() -> MessageHandler:
            sender = await running.enter_async_context(
                Sender.open(
                    client,
                    deliveries=deliveries,
                    limits=_LIMITS,
                )
            )

            reposting = add_reposting(
                client,
                routes=routes,
                sender=sender,
                deliveries=deliveries,
                chance=random.Random(0),
            )

            await reposting.catch_up()

            handler = client.add_handler.call_args.args[0]
            assert isinstance(handler, MessageHandler)
            return handler

        handler = runner.run(start())

        # The sender settles the post before this round resumes, since it does not wait between the two.
        async def handle_and_send(post: types.Message) -> None:
            sent.clear()
            await handler.callback(client, post)
            await sent.wait()

        def handle_a_new_post() -> None:
            post = types.Message(
                id=next(message_ids),
                chat=chat,
            )

            runner.run(handle_and_send(post))

        benchmark(handle_a_new_post)
        runner.run(running.aclose())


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
