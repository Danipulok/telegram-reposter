from collections.abc import AsyncGenerator, Collection
from dataclasses import dataclass
from typing import Final
from unittest.mock import MagicMock

import pyrogram
import pytest
from structlog.testing import capture_logs

from telegram_reposter import sources
from telegram_reposter.config import ConfigError, Route, Sources
from telegram_reposter.sources import ResolvedRoute, reread_routes, resolve_routes
from telegram_reposter.types import ChatIdType

_NEWS: Final[Route] = Route(
    name="news",
    sources=Sources(chats=frozenset({-1001})),
    targets=(-1002,),
)


@dataclass(frozen=True, slots=True)
class _RawChat:
    left: bool


@dataclass(frozen=True, slots=True)
class _Chat:
    id: ChatIdType
    is_banned: bool | None = None
    is_deactivated: bool | None = None
    has_protected_content: bool | None = None
    raw: _RawChat | None = None


@dataclass(frozen=True, slots=True)
class _Dialog:
    chat: _Chat


class _Account:
    """The chats the account is in: its main list, and its archive."""

    def __init__(
        self,
        member: Collection[ChatIdType | _Chat],
        *,
        archived: Collection[ChatIdType] = (),
    ) -> None:
        self._dialogs: dict[bool, Collection[ChatIdType | _Chat]] = {
            False: member,
            True: archived,
        }

        self._client = MagicMock(spec=pyrogram.Client)
        self._client.get_dialogs.side_effect = self._get_dialogs

    @property
    def client(self) -> MagicMock:
        return self._client

    async def _get_dialogs(self, *, from_archive: bool) -> AsyncGenerator[_Dialog]:
        for chat in self._dialogs[from_archive]:
            yield _Dialog(chat=chat if isinstance(chat, _Chat) else _Chat(id=chat))


async def _no_folders(
    _client: pyrogram.Client,
    *,
    names: Collection[str],
) -> dict[str, frozenset[int]]:
    return {name: frozenset() for name in names}


async def test_a_route_reads_its_chats_and_its_folders_chats_it_is_in_but_no_routes_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[set[str]] = []

    async def read_folder_chats(
        _client: pyrogram.Client,
        *,
        names: Collection[str],
    ) -> dict[str, frozenset[int]]:
        asked.append(set(names))
        return {
            "News": frozenset({-1001, -1002, -1009}),
            "Art": frozenset({-1003, -1004, -1007, -1008, 777}),
        }

    monkeypatch.setattr(sources, "read_folder_chats", read_folder_chats)

    news = Route(
        name="news",
        sources=Sources(
            chats=frozenset({-1000}),
            folders=frozenset({"News"}),
        ),
        targets=(-1009,),
    )
    art = Route(
        name="art",
        sources=Sources(folders=frozenset({"Art", "News"})),
        targets=(-1008,),
    )
    plain = Route(
        name="plain",
        sources=Sources(chats=frozenset({-1005})),
        targets=(-1006,),
    )
    account = _Account(
        member={-1000, -1001, -1002, -1003, -1005, -1006, _Chat(-1007, has_protected_content=True), -1008, -1009, 777}
    )

    resolved = await resolve_routes(account.client, routes=[news, art, plain])

    # `-1009` is the news route's target, so the art route, which reads the News folder too, skips it;
    #  the account has left `-1004`, which the Art folder still lists; `-1007` restricts forwarding and is read
    #  all the same; `777` is a private chat.
    assert resolved == (
        ResolvedRoute(route=news, chats=frozenset({-1000, -1001, -1002})),
        ResolvedRoute(route=art, chats=frozenset({-1001, -1002, -1003, -1007, 777})),
        ResolvedRoute(route=plain, chats=frozenset({-1005})),
    )

    # The folders are read once, for every route at the same time.
    assert asked == [{"News", "Art"}]


async def test_a_chat_in_the_archive_counts_as_one_the_account_is_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sources, "read_folder_chats", _no_folders)
    account = _Account(
        member={-1001},
        archived={-1002},
    )

    resolved = await resolve_routes(account.client, routes=[_NEWS])

    assert resolved == (
        ResolvedRoute(
            route=_NEWS,
            chats=frozenset({-1001}),
        ),
    )


async def test_a_chat_the_account_is_not_in_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sources, "read_folder_chats", _no_folders)
    account = _Account(member=())

    with pytest.raises(
        ConfigError,
        match=(
            r"^the account has no chat with these ids: -1002, -1001; join each group and channel,"
            r" and open a chat with each person or bot, first$"
        ),
    ):
        await resolve_routes(account.client, routes=[_NEWS])


async def test_a_route_whose_folders_hold_only_targets_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    async def read_folder_chats(
        _client: pyrogram.Client,
        *,
        names: Collection[str],
    ) -> dict[str, frozenset[int]]:
        return dict.fromkeys(names, frozenset({-1002}))

    monkeypatch.setattr(sources, "read_folder_chats", read_folder_chats)
    folder_only = Route(
        name="art",
        sources=Sources(folders=frozenset({"Art"})),
        targets=(-1003,),
    )
    account = _Account(member={-1001, -1002, -1003})

    with pytest.raises(ConfigError) as raised:
        await resolve_routes(account.client, routes=[_NEWS, folder_only])

    assert (
        str(raised.value)
        == "route 'art' has nothing to read: it lists no chat or folder, or every chat it lists is a target"
        " or one the account left"
    )


async def test_a_source_chat_that_a_route_sends_to_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sources, "read_folder_chats", _no_folders)
    echo = Route(
        name="echo",
        sources=Sources(chats=frozenset({-1001, -1002})),
        targets=(-1003,),
    )

    account = _Account(member={-1001, -1002, -1003})

    resolved = await resolve_routes(account.client, routes=[_NEWS, echo])

    assert [route.chats for route in resolved] == [frozenset({-1001}), frozenset({-1001})]


@pytest.mark.parametrize(
    "left",
    [
        pytest.param(_Chat(-1001, raw=_RawChat(left=True)), id="left-basic-group"),
        pytest.param(_Chat(-1001, is_banned=True), id="removed-or-banned"),
        pytest.param(_Chat(-1001, is_deactivated=True), id="deactivated"),
    ],
)
async def test_a_dialog_of_a_chat_the_account_is_no_longer_in_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    *,
    left: _Chat,
) -> None:
    monkeypatch.setattr(sources, "read_folder_chats", _no_folders)
    account = _Account(member={left, -1002})

    with pytest.raises(ConfigError, match=r"^the account has no chat with these ids: -1001;"):
        await resolve_routes(account.client, routes=[_NEWS])


async def test_every_route_that_reads_no_chat_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sources, "read_folder_chats", _no_folders)
    routes = [
        Route(
            name=name,
            sources=Sources(folders=frozenset({"Empty"})),
            targets=(-1002,),
        )
        for name in ("art", "music")
    ]
    account = _Account(member={-1002})

    with pytest.raises(ConfigError) as raised:
        await resolve_routes(account.client, routes=routes)

    assert str(raised.value).splitlines() == [
        f"route {name!r} has nothing to read: it lists no chat or folder, or every chat it lists is a target"
        " or one the account left"
        for name in ("art", "music")
    ]


async def test_a_chat_gone_while_running_is_logged_and_the_rest_are_read() -> None:
    account = _Account(member={-1002, -1003})
    route = Route(
        name="news",
        sources=Sources(
            chats=frozenset({-1001}),
            folders=frozenset({"News"}),
        ),
        targets=(-1002,),
    )

    with capture_logs() as logs:
        resolved = await reread_routes(
            account.client,
            routes=[route],
            folder_chats={"News": frozenset({-1003, -1004})},
            reading=frozenset(),
        )

    assert resolved == (
        ResolvedRoute(
            route=route,
            chats=frozenset({-1001, -1003}),
        ),
    )

    assert logs == [
        {
            "event": "reread_routes.missing",
            "chat_ids": [-1001],
            "log_level": "warning",
        },
    ]


async def test_a_route_left_with_nothing_to_read_while_running_reads_nothing() -> None:
    account = _Account(member={-1002})
    route = Route(
        name="news",
        sources=Sources(folders=frozenset({"News"})),
        targets=(-1002,),
    )

    resolved = await reread_routes(
        account.client,
        routes=[route],
        folder_chats={"News": frozenset()},
        reading=frozenset(),
    )

    assert resolved == (
        ResolvedRoute(
            route=route,
            chats=frozenset(),
        ),
    )


async def test_a_folder_chat_already_read_stays_read_when_the_account_s_chats_miss_it() -> None:
    account = _Account(member={-1001, -1002})
    route = Route(
        name="news",
        sources=Sources(folders=frozenset({"News"})),
        targets=(-1002,),
    )

    resolved = await reread_routes(
        account.client,
        routes=[route],
        folder_chats={"News": frozenset({-1001, -1003})},
        reading=frozenset({-1003}),
    )

    assert resolved == (
        ResolvedRoute(
            route=route,
            chats=frozenset({-1001, -1003}),
        ),
    )
