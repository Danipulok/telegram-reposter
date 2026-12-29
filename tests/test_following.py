import asyncio
from collections import deque
from collections.abc import Collection, Mapping, Sequence
from typing import Final
from unittest.mock import AsyncMock, MagicMock

import pyrogram
import pytest
from pyrogram import raw
from structlog.testing import capture_logs

from telegram_reposter import following
from telegram_reposter.config import ConfigError, Route, Sources
from telegram_reposter.following import FolderWatch
from telegram_reposter.reposting import Reposting
from telegram_reposter.sources import ResolvedRoute

type _FolderChatsType = Mapping[str, frozenset[int]]

_NEWS: Final[Route] = Route(
    name="news",
    sources=Sources(folders=frozenset({"News"})),
    targets=(-2001,),
)

_ONE: Final[_FolderChatsType] = {"News": frozenset({-1001})}
_TWO: Final[_FolderChatsType] = {"News": frozenset({-1001, -1002})}

_READING: Final[frozenset[int]] = frozenset({-1003})

_FOREVER: Final[float] = 3600.0


class _Folders:
    """`read_folder_chats` answering each read with the next of `answers`, then never answering again.

    With `watch`, each answer comes with a folder update, so the folders are read again.
    """

    def __init__(
        self,
        answers: Sequence[_FolderChatsType | Exception],
        *,
        watch: FolderWatch | None = None,
    ) -> None:
        self._answers = deque(answers)
        self._watch = watch
        self._reads: int = 0
        self._ended = asyncio.Event()

    @property
    def reads(self) -> int:
        return self._reads

    async def ended(self) -> None:
        await self._ended.wait()

    async def read(
        self,
        client: pyrogram.Client,
        *,
        names: Collection[str],
    ) -> _FolderChatsType:
        assert set(names) == {"News"}

        self._reads += 1

        if not self._answers:
            self._ended.set()
            await asyncio.Event().wait()

        if self._watch is not None:
            await self._watch.on_update(client, raw.types.UpdateDialogFilters(), {}, {})

        answer = self._answers.popleft()
        if isinstance(answer, Exception):
            raise answer

        return answer


def _resolved(folder_chats: _FolderChatsType) -> tuple[ResolvedRoute, ...]:
    return (
        ResolvedRoute(
            route=_NEWS,
            chats=folder_chats["News"],
        ),
    )


def _watch(
    monkeypatch: pytest.MonkeyPatch,
    *,
    follow: AsyncMock,
    routes: Sequence[Route] = (_NEWS,),
    reread_routes: AsyncMock | None = None,
) -> FolderWatch:
    reposting = MagicMock(
        spec=Reposting,
        follow=follow,
        read=_READING,
    )

    async def resolve(
        _client: pyrogram.Client,
        *,
        routes: Sequence[Route],
        folder_chats: _FolderChatsType,
        reading: frozenset[int],
    ) -> tuple[ResolvedRoute, ...]:
        assert routes == [_NEWS]
        assert reading == reposting.read

        return _resolved(folder_chats)

    reread: AsyncMock = reread_routes or AsyncMock()
    if reread.side_effect is None:
        reread.side_effect = resolve

    monkeypatch.setattr(following, "reread_routes", reread)

    async def read_what_follows(resolved_routes: Sequence[ResolvedRoute]) -> None:
        reposting.read = frozenset().union(*(resolved.chats for resolved in resolved_routes))

    follow.side_effect = read_what_follows

    return FolderWatch(
        MagicMock(spec=pyrogram.Client),
        routes=list(routes),
        reposting=reposting,
    )


async def _run_until_ended(
    watch: FolderWatch,
    *,
    folders: _Folders,
    every: float = _FOREVER,
) -> None:
    async with asyncio.TaskGroup() as tasks:
        running = tasks.create_task(watch.run(every=every))
        await folders.ended()
        running.cancel()


@pytest.mark.parametrize(
    "update",
    [
        pytest.param(raw.types.UpdateDialogFilter(id=2), id="one-folder"),
        pytest.param(raw.types.UpdateDialogFilters(), id="folder-order"),
    ],
)
async def test_a_folder_update_hands_reposting_the_routes_read_again(
    monkeypatch: pytest.MonkeyPatch,
    *,
    update: raw.base.Update,
) -> None:
    follow = AsyncMock()
    watch = _watch(
        monkeypatch,
        follow=follow,
    )

    folders = _Folders(
        [_ONE],
        watch=watch,
    )

    monkeypatch.setattr(following, "read_folder_chats", folders.read)

    await watch.on_update(MagicMock(spec=pyrogram.Client), update, {}, {})
    await _run_until_ended(watch, folders=folders)

    follow.assert_awaited_once_with(_resolved(_ONE))


async def test_the_folders_are_read_again_on_the_tick_with_no_update(monkeypatch: pytest.MonkeyPatch) -> None:
    follow = AsyncMock()
    watch = _watch(
        monkeypatch,
        follow=follow,
    )

    folders = _Folders([_ONE])
    monkeypatch.setattr(following, "read_folder_chats", folders.read)

    await _run_until_ended(
        watch,
        folders=folders,
        every=0.0,
    )

    follow.assert_awaited_once_with(_resolved(_ONE))


async def test_an_update_of_no_folder_does_not_read_the_folders(monkeypatch: pytest.MonkeyPatch) -> None:
    follow = AsyncMock()
    watch = _watch(
        monkeypatch,
        follow=follow,
    )

    folders = _Folders([_ONE, _ONE])
    monkeypatch.setattr(following, "read_folder_chats", folders.read)
    followed = asyncio.Event()

    async def update_then_go_on(_routes: Sequence[ResolvedRoute]) -> None:
        await watch.on_update(MagicMock(spec=pyrogram.Client), raw.types.UpdateConfig(), {}, {})
        followed.set()

    follow.side_effect = update_then_go_on
    await watch.on_update(MagicMock(spec=pyrogram.Client), raw.types.UpdateDialogFilters(), {}, {})

    async with asyncio.TaskGroup() as tasks:
        running = tasks.create_task(watch.run(every=_FOREVER))
        await followed.wait()
        reads = folders.reads
        running.cancel()

    assert reads == 1


async def test_unchanged_folders_whose_chats_are_all_read_read_no_chats_of_the_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reread_routes = AsyncMock()
    follow = AsyncMock()
    watch = _watch(
        monkeypatch,
        follow=follow,
        reread_routes=reread_routes,
    )

    folders = _Folders(
        [_ONE, _ONE, _TWO],
        watch=watch,
    )

    monkeypatch.setattr(following, "read_folder_chats", folders.read)

    await watch.on_update(MagicMock(spec=pyrogram.Client), raw.types.UpdateDialogFilters(), {}, {})
    await _run_until_ended(watch, folders=folders)

    assert [call.kwargs["folder_chats"] for call in reread_routes.await_args_list] == [_ONE, _TWO]
    assert [call.kwargs["reading"] for call in reread_routes.await_args_list] == [_READING, _ONE["News"]]
    assert [call.args for call in follow.await_args_list] == [
        (_resolved(_ONE),),
        (_resolved(_TWO),),
    ]


async def test_unchanged_folders_listing_a_target_read_no_chats_of_the_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with_target: _FolderChatsType = {"News": frozenset({-1001, -2001})}

    reread_routes = AsyncMock(side_effect=[_resolved(_ONE), _resolved(_ONE)])
    watch = _watch(
        monkeypatch,
        follow=AsyncMock(),
        reread_routes=reread_routes,
    )

    folders = _Folders(
        [with_target, with_target],
        watch=watch,
    )

    monkeypatch.setattr(following, "read_folder_chats", folders.read)

    await watch.on_update(MagicMock(spec=pyrogram.Client), raw.types.UpdateDialogFilters(), {}, {})
    await _run_until_ended(watch, folders=folders)

    assert reread_routes.await_count == 1


async def test_a_folder_chat_the_account_s_chats_missed_is_looked_for_again_on_the_next_wake(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missed = (
        ResolvedRoute(
            route=_NEWS,
            chats=frozenset(),
        ),
    )

    reread_routes = AsyncMock(side_effect=[missed, _resolved(_ONE)])
    follow = AsyncMock()
    watch = _watch(
        monkeypatch,
        follow=follow,
        reread_routes=reread_routes,
    )

    folders = _Folders(
        [_ONE, _ONE],
        watch=watch,
    )

    monkeypatch.setattr(following, "read_folder_chats", folders.read)

    await watch.on_update(MagicMock(spec=pyrogram.Client), raw.types.UpdateDialogFilters(), {}, {})
    await _run_until_ended(watch, folders=folders)

    assert [call.args for call in follow.await_args_list] == [
        (missed,),
        (_resolved(_ONE),),
    ]


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ConfigError("the folder News is shared"), id="folder-unreadable"),
        pytest.param(OSError("connection lost"), id="request-failed"),
    ],
)
async def test_the_routes_in_use_stay_when_the_folders_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
    *,
    error: Exception,
) -> None:
    follow = AsyncMock()
    watch = _watch(
        monkeypatch,
        follow=follow,
    )

    folders = _Folders(
        [error, _ONE],
        watch=watch,
    )

    monkeypatch.setattr(following, "read_folder_chats", folders.read)

    await watch.on_update(MagicMock(spec=pyrogram.Client), raw.types.UpdateDialogFilters(), {}, {})
    with capture_logs() as logs:
        await _run_until_ended(watch, folders=folders)

    assert [log["event"] for log in logs if log["log_level"] == "error"] == ["FolderWatch._reread.error"]
    follow.assert_awaited_once_with(_resolved(_ONE))


async def test_the_routes_in_use_stay_when_the_chats_cannot_be_read_and_are_read_on_the_next_wake(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    follow = AsyncMock()
    watch = _watch(
        monkeypatch,
        follow=follow,
        reread_routes=AsyncMock(side_effect=[OSError("connection lost"), _resolved(_ONE)]),
    )

    folders = _Folders(
        [_ONE, _ONE],
        watch=watch,
    )

    monkeypatch.setattr(following, "read_folder_chats", folders.read)

    await watch.on_update(MagicMock(spec=pyrogram.Client), raw.types.UpdateDialogFilters(), {}, {})
    with capture_logs() as logs:
        await _run_until_ended(watch, folders=folders)

    assert [log["event"] for log in logs if log["log_level"] == "error"] == ["FolderWatch._reread.error"]
    follow.assert_awaited_once_with(_resolved(_ONE))


async def test_routes_reading_no_folder_are_never_read_again(monkeypatch: pytest.MonkeyPatch) -> None:
    plain = Route(
        name="plain",
        sources=Sources(chats=frozenset({-1001})),
        targets=(-2001,),
    )

    follow = AsyncMock()
    watch = _watch(
        monkeypatch,
        follow=follow,
        routes=[plain],
    )

    await watch.run(every=0.0)

    follow.assert_not_awaited()
