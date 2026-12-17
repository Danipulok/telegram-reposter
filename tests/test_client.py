from pathlib import Path

from telegram_reposter.client import TelegramApp, build_client
from telegram_reposter.session import CommittingStorage


def test_the_client_logs_in_with_its_session_file_in_the_workdir(tmp_path: Path) -> None:
    client = build_client(
        "main",
        app=TelegramApp(
            api_id=94575,
            api_hash="0123abcd",
        ),
        workdir=tmp_path,
    )

    storage = client.storage

    assert isinstance(storage, CommittingStorage)
    assert {
        "api_id": client.api_id,
        "api_hash": client.api_hash,
        "session_file": Path(storage.database),
        "sleep_threshold": client.sleep_threshold,
        "workers": client.workers,
        "fetch_replies": client.fetch_replies,
        "fetch_topics": client.fetch_topics,
        "fetch_stories": client.fetch_stories,
        "fetch_stickers": client.fetch_stickers,
    } == {
        "api_id": 94575,
        "api_hash": "0123abcd",
        "session_file": tmp_path / "main.session",
        "sleep_threshold": 60,
        "workers": 1,
        "fetch_replies": False,
        "fetch_topics": False,
        "fetch_stories": False,
        "fetch_stickers": False,
    }
