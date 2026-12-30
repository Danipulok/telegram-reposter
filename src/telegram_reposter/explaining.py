"""What `run` does with one post, told per target without sending anything."""

import unicodedata
from typing import TYPE_CHECKING

from pyrogram import raw

from telegram_reposter.config import Mode
from telegram_reposter.reposting import album, chosen, fed_targets, is_post, start_after, verdicts
from telegram_reposter.rewriting import is_flattened, is_protected, is_sendable, rewritten
from telegram_reposter.rich import whole

if TYPE_CHECKING:
    import random
    from collections.abc import Sequence

    import pyrogram
    from pyrogram import types

    from telegram_reposter.deliveries import Deliveries
    from telegram_reposter.reposting import Verdict
    from telegram_reposter.sending import Item
    from telegram_reposter.sources import ResolvedRoute
    from telegram_reposter.types import ChatIdType

__all__ = [
    "explain",
]


async def explain(
    client: pyrogram.Client,
    *,
    link: str,
    routes: Sequence[ResolvedRoute],
    deliveries: Deliveries,
    chance: random.Random,
) -> str:
    """Per target a route reading the post at `link` sends to: the route, what it does, and where the post stands."""
    # Telegram marks a link to one item of an album with `?single`, which `kurigram` does not read.
    #  https://core.telegram.org/api/links#message-links
    message = await client.get_messages(message_ids=link.removesuffix("?single"))
    if message is None or message.chat is None or (chat_id := message.chat.id) is None or not is_post(message):
        return f"{link}: no post there"

    targets = fed_targets(chat_id, routes=routes)
    if not targets:
        return f"{link}: no route reads chat {chat_id}"

    messages: list[types.Message] = [
        await whole(
            client,
            chat_id=chat_id,
            message=message,
        )
    ]

    if message.media_group_id is not None:
        messages = await album(
            client,
            chat_id=chat_id,
            message_id=message.id,
        )

    said = verdicts(
        chat_id,
        messages=messages,
        routes=routes,
        targets=targets,
    )

    # Targets of one first-start window share its cutoff, so the chat's history is read once per window.
    starts: dict[int, str] = {}
    paragraphs: list[str] = []
    for target in targets:
        winner = chosen(target, verdicts=said)
        action = _action(
            winner,
            messages=messages,
            chance=chance,
        )

        delivery = _recorded(
            deliveries,
            chat_id=chat_id,
            message_id=messages[0].id,
            target=target,
        )

        if delivery is None:
            initial_posts = targets[target].route.initial_posts
            if initial_posts not in starts:
                starts[initial_posts] = await _first_start(
                    client,
                    chat_id=chat_id,
                    message_id=messages[0].id,
                    initial_posts=initial_posts,
                )

            delivery = starts[initial_posts]

        others = "".join(
            f"\n  route {verdict.resolved.route.name!r} leaves it out by {verdict.rule}"
            for verdict in said
            if verdict is not winner and verdict.rule is not None and target in verdict.resolved.route.targets
        )

        paragraphs.append(
            f"to {target}, route {winner.resolved.route.name!r}: {action}{others}\n  delivery: {delivery}"
        )

    return "\n\n".join(paragraphs)


def _action(
    verdict: Verdict,
    *,
    messages: Sequence[types.Message],
    chance: random.Random,
) -> str:
    if verdict.rule is not None:
        return f"leaves it out by {verdict.rule}"

    items = rewritten(
        verdict.resolved.route,
        messages=messages,
        chance=chance,
    )

    protected = is_protected(messages)
    if not items and not protected:
        return "forwards it" if verdict.resolved.route.mode is Mode.FORWARD else "copies it as it is"

    if _leaves_no_text(items):
        return "cannot send it: the route leaves no text to send"

    if items and items[0].rich is not None:
        return f"sends it anew as a rich message:\n{_block(items[0].text.text, indent=4)}"

    sendable: bool = bool(items) and (
        is_sendable(messages)
        or is_flattened(
            verdict.resolved.route,
            messages=messages,
        )
    )

    # `rewritten` gives nothing for a protected post it cannot send anew, which then goes the forwarding way and fails.
    if not sendable:
        reason = "its chat restricts forwarding" if protected else "the route changes it"
        return f"cannot send it: {reason}, and its media cannot be sent as a new message"

    texts = (
        _block(items[0].text.text, indent=4)
        if len(items) == 1
        else "\n".join(
            f"    item {number}:\n{_block(item.text.text, indent=8)}" for number, item in enumerate(items, start=1)
        )
    )

    return f"sends it anew:\n{texts}"


def _block(
    text: str,
    *,
    indent: int,
) -> str:
    margin: str = " " * indent
    # A post's text could hold terminal escapes, which would rewrite what the terminal shows.
    shown = "".join(
        character if character == "\n" or unicodedata.category(character) != "Cc" else ascii(character)[1:-1]
        for character in text or "(no text)"
    )

    return margin + shown.replace("\n", f"\n{margin}")


def _leaves_no_text(items: Sequence[Item]) -> bool:
    if items and items[0].rich is not None:
        return not items[0].rich.blocks

    # Telegram refuses a new message with no text and no media.
    #  https://core.telegram.org/method/messages.sendMessage
    return len(items) == 1 and _is_text(items[0].media) and not items[0].text.text.strip()


def _is_text(media: raw.base.MessageMedia | None) -> bool:
    return media is None or isinstance(media, raw.types.MessageMediaWebPage)


def _recorded(
    deliveries: Deliveries,
    *,
    chat_id: ChatIdType,
    message_id: int,
    target: ChatIdType,
) -> str | None:
    """Where the post stands for a target that has read the chat, `None` for one that has not."""
    status = deliveries.status(
        chat_id=chat_id,
        message_id=message_id,
        target=target,
    )

    if status is not None:
        return status

    cursor = deliveries.cursor(
        chat_id=chat_id,
        target=target,
    )

    if cursor is None:
        return None

    if message_id <= cursor:
        return "never handled, and no start will read it: this target read the chat past it"

    return "not handled yet"


async def _first_start(
    client: pyrogram.Client,
    *,
    chat_id: ChatIdType,
    message_id: int,
    initial_posts: int,
) -> str:
    """Where the post stands for a target whose first start is still to come."""
    start = await start_after(
        client,
        chat_id=chat_id,
        initial_posts=initial_posts,
    )

    if message_id > start:
        return "not handled yet"

    skipped = "every post already there" if initial_posts == 0 else f"every post older than the newest {initial_posts}"
    return f"not handled yet, but as things stand this target's first start skips {skipped}"
