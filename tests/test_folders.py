import re
from typing import Final
from unittest.mock import AsyncMock

import pyrogram
import pytest
from pyrogram import raw

from telegram_reposter.config import ConfigError
from telegram_reposter.folders import read_folder_chats

_OWN_ID: Final[int] = 77


def _folder(
    name: str,
    *,
    pinned: list[raw.base.InputPeer] | None = None,
    included: list[raw.base.InputPeer] | None = None,
) -> raw.types.DialogFilter:
    return raw.types.DialogFilter(
        id=len(name),
        title=raw.types.TextWithEntities(
            text=name,
            entities=[],
        ),
        pinned_peers=pinned or [],
        include_peers=included or [],
        exclude_peers=[],
    )


def _peer(channel_id: int) -> raw.types.InputPeerChannel:
    return raw.types.InputPeerChannel(
        channel_id=channel_id,
        access_hash=0,
    )


def _client(folders: list[raw.base.DialogFilter]) -> AsyncMock:
    double = AsyncMock(spec=pyrogram.Client)
    double.invoke.return_value = raw.types.messages.DialogFilters(filters=folders)
    double.get_me.return_value = pyrogram.types.User(id=_OWN_ID)
    return double


async def test_a_folder_maps_to_its_pinned_and_included_chats_of_every_kind() -> None:
    news = _folder(
        "News",
        pinned=[_peer(1)],
        included=[
            raw.types.InputPeerChat(chat_id=3),
            raw.types.InputPeerUser(
                user_id=78,
                access_hash=0,
            ),
            raw.types.InputPeerSelf(),
        ],
    )
    work = _folder(
        "Work",
        included=[_peer(9)],
    )
    client = _client([raw.types.DialogFilterDefault(), news, work])

    # A channel, a group, a private chat and Saved Messages.
    assert await read_folder_chats(client, names={"News"}) == {
        "News": frozenset({-1000000000001, -3, 78, _OWN_ID}),
    }


async def test_a_folder_without_saved_messages_does_not_ask_for_the_account() -> None:
    client = _client([_folder("News", included=[_peer(1)])])

    await read_folder_chats(client, names={"News"})

    client.get_me.assert_not_awaited()


async def test_every_named_folder_is_read() -> None:
    client = _client(
        [
            _folder("News", included=[_peer(1)]),
            _folder("Work", included=[_peer(2)]),
        ]
    )

    assert await read_folder_chats(client, names={"Work", "News"}) == {
        "News": frozenset({-1000000000001}),
        "Work": frozenset({-1000000000002}),
    }


async def test_a_shared_folder_maps_to_its_chats() -> None:
    shared = raw.types.DialogFilterChatlist(
        id=1,
        title=raw.types.TextWithEntities(
            text="News",
            entities=[],
        ),
        pinned_peers=[],
        include_peers=[_peer(1)],
    )

    assert await read_folder_chats(_client([shared]), names={"News"}) == {"News": frozenset({-1000000000001})}


async def test_no_folder_names_reads_nothing() -> None:
    client = _client([])

    assert await read_folder_chats(client, names=set()) == {}
    client.invoke.assert_not_awaited()


@pytest.mark.parametrize(
    ("folders", "error"),
    [
        pytest.param([], "the account has no folder with this name", id="missing"),
        pytest.param(
            [_folder("News"), _folder("News")],
            "the account has 2 folders with this name, and a route needs exactly one",
            id="ambiguous",
        ),
        pytest.param([_folder("news")], "the account has no folder with this name", id="other-case"),
    ],
)
async def test_a_name_needs_exactly_one_folder(
    folders: list[raw.base.DialogFilter],
    *,
    error: str,
) -> None:
    with pytest.raises(ConfigError, match=f"^folder 'News': {re.escape(error)}$"):
        await read_folder_chats(_client(folders), names={"News"})


async def test_the_first_missing_name_is_named() -> None:
    with pytest.raises(ConfigError, match=r"^folder 'Art':"):
        await read_folder_chats(_client([]), names=["News", "Art"])


@pytest.mark.parametrize(
    ("flag", "rule"),
    [
        pytest.param("contacts", "contacts", id="contacts"),
        pytest.param("non_contacts", "non-contacts", id="non-contacts"),
        pytest.param("bots", "bots", id="bots"),
        pytest.param("groups", "groups", id="groups"),
        pytest.param("broadcasts", "channels", id="channels"),
        pytest.param("exclude_muted", "exclude muted", id="exclude-muted"),
        pytest.param("exclude_read", "exclude read", id="exclude-read"),
        pytest.param("exclude_archived", "exclude archived", id="exclude-archived"),
    ],
)
async def test_a_folder_picking_chats_by_a_rule_is_refused(
    *,
    flag: str,
    rule: str,
) -> None:
    folder = _folder("News")
    setattr(folder, flag, True)

    with pytest.raises(ConfigError) as raised:
        await read_folder_chats(_client([folder]), names={"News"})

    assert str(raised.value) == (
        f"folder 'News' picks chats by type or excludes some ({rule}); turn those off in Telegram and add its chats"
        " one by one"
    )
