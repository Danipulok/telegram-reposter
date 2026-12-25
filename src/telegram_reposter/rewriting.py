"""What a copying route sends anew: the post with its words and patterns replaced, then wrapped in its template."""

import functools
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from pyrogram import enums, raw, types

from telegram_reposter.config import PLACEHOLDER
from telegram_reposter.formatted import FormattedText
from telegram_reposter.sending import is_sendable_anew

if TYPE_CHECKING:
    import random
    from collections.abc import Sequence

    from telegram_reposter.config import Route, Template

__all__ = [
    "Item",
    "is_protected",
    "is_sendable",
    "rewritten",
]

# A chat's id is the channel's own id with this added and the sign turned.
#  https://core.telegram.org/api/bots/ids
_CHANNEL_ID_SHIFT: Final[int] = 1_000_000_000_000

_GROUPS: Final[frozenset[enums.ChatType]] = frozenset(
    {
        enums.ChatType.GROUP,
        enums.ChatType.SUPERGROUP,
        enums.ChatType.FORUM,
    }
)

_NOTHING: Final[FormattedText] = FormattedText(text="")


@dataclass(frozen=True, slots=True)
class Item:
    """One message of a post to send anew: the source's media, and its text as the route makes it.

    `download_from` is the source message when its chat restricts forwarding, so its photo or document is downloaded
    and uploaded again.
    """

    media: raw.base.MessageMedia | None
    text: FormattedText
    invert_media: bool
    download_from: types.Message | None = None


def rewritten(
    route: Route,
    *,
    messages: Sequence[types.Message],
    chance: random.Random,
) -> tuple[Item, ...]:
    """`messages` as `route` sends them anew; nothing when it changes no text or formatting of a post that can be
    forwarded, or the post is protected and cannot be sent anew.

    A template goes on the first message with text, the first one when none has, and only on a post that can be sent
    anew; any other is copied as it is.
    """
    protected = is_protected(messages)

    if not protected and not route.replace_words and not route.replace_patterns and route.template is None:
        return ()

    sources = _sources(messages)
    sendable = is_sendable(messages)

    # A protected post that cannot be sent anew goes the forwarding way, where Telegram refuses it.
    #  https://core.telegram.org/method/messages.forwardMessages
    if protected and not sendable:
        return ()

    texts = [_replaced(route, source=source) for source in sources]
    if route.template is not None and sendable:
        first = next((index for index, text in enumerate(texts) if text.text), 0)
        texts[first] = _templated(
            route.template,
            text=texts[first],
            message=messages[0],
            chance=chance,
        )

    if not protected and all(
        text.text == source.message and text.entities == tuple(source.entities or ())
        for text, source in zip(texts, sources, strict=True)
    ):
        return ()

    return tuple(
        Item(
            media=source.media,
            text=text,
            invert_media=bool(source.invert_media),
            download_from=message if protected else None,
        )
        for text, source, message in zip(texts, sources, messages, strict=True)
    )


def is_protected(messages: Sequence[types.Message]) -> bool:
    """Whether the post's chat restricts forwarding it."""
    # A channel that restricts forwarding sets it on itself, and its posts read `noforwards=False`; a bot sets it on
    #  each message.
    chat = messages[0].chat
    return bool(chat is not None and chat.has_protected_content) or any(
        message.has_protected_content for message in messages
    )


def is_sendable(messages: Sequence[types.Message]) -> bool:
    """Whether a `Sender` can send every message of the post anew."""
    return all(is_sendable_anew(source) for source in _sources(messages))


def _sources(messages: Sequence[types.Message]) -> list[raw.types.Message]:
    # `kurigram` keeps the message it parsed from, typed as optional though it sets it on every message it reads.
    #  https://github.com/kurigram-org/kurigram/blob/b44c9ba7cf5c44fa666921ea7b365c047ee1b92e/pyrogram/types/messages_and_media/message.py#L1058
    return [message.raw for message in messages]  # type: ignore[misc]


def _replaced(
    route: Route,
    *,
    source: raw.types.Message,
) -> FormattedText:
    text = FormattedText.from_telegram(
        source.message,
        entities=source.entities or [],
    )

    for old, new in route.replace_words.items():
        text = text.replaced(
            re.compile(re.escape(old)),
            replacement=functools.partial(
                _constant,
                value=FormattedText(text=new),
            ),
        )

    for pattern, template in route.replace_patterns.items():
        text = text.replaced(
            pattern,
            replacement=functools.partial(
                _expanded,
                template=template,
            ),
        )

    return text


def _constant(
    _match: re.Match[str],
    /,
    *,
    value: FormattedText,
) -> FormattedText:
    return value


def _expanded(
    match: re.Match[str],
    /,
    *,
    template: str,
) -> FormattedText:
    return FormattedText(text=match.expand(template))


def _templated(
    template: Template,
    *,
    text: FormattedText,
    message: types.Message,
    chance: random.Random,
) -> FormattedText:
    values = {
        "text": text.stripped(),
        "signature": chance.choice(template.signatures) if template.signatures else _NOTHING,
        "origin": _filled(template.origin, value=_origin(message)),
        "author": _filled(template.author, value=_author(message)),
    }

    return template.text.replaced(
        PLACEHOLDER,
        replacement=lambda match: values[match[1]],
    ).stripped()


def _filled(
    wording: FormattedText,
    *,
    value: FormattedText | None,
) -> FormattedText:
    """`wording` with its placeholder filled by `value`, or nothing where `value` names nobody (a deleted account)."""
    if value is None or not value.text:
        return _NOTHING

    return wording.replaced(
        PLACEHOLDER,
        replacement=functools.partial(
            _constant,
            value=value,
        ),
    )


def _origin(message: types.Message) -> FormattedText | None:
    """The chat or user `message` was forwarded from: a channel linked to its post, a user mentioned.

    `kurigram` types each part of an origin as optional, so one it could not name names nothing.
    """
    origin = message.forward_origin
    if isinstance(origin, types.MessageOriginChannel) and (chat := origin.chat) is not None and chat.id is not None:
        link = raw.types.MessageEntityTextUrl(
            offset=0,
            length=0,
            url=f"https://t.me/c/{-chat.id - _CHANNEL_ID_SHIFT}/{origin.message_id}",
        )

        return FormattedText.covered(chat.title or "", entity=link)

    if isinstance(origin, types.MessageOriginUser) and origin.sender_user is not None:
        # The sender names the user through the source message, which works for a user the account never met.
        mention = raw.types.MessageEntityMentionName(
            offset=0,
            length=0,
            user_id=origin.sender_user.id,
        )

        return FormattedText.covered(origin.sender_user.full_name or "", entity=mention)

    if isinstance(origin, types.MessageOriginChat) and origin.sender_chat is not None:
        return FormattedText(text=origin.sender_chat.title or "")

    if isinstance(origin, types.MessageOriginHiddenUser | types.MessageOriginImport) and origin.sender_user_name:
        return FormattedText(text=origin.sender_user_name)

    return None


def _author(message: types.Message) -> FormattedText | None:
    """Who wrote a group's message; `None` for the chat's own post, such as an anonymous admin's."""
    chat = message.chat
    if chat is None or chat.type not in _GROUPS:
        return None

    if message.from_user is not None:
        return FormattedText(text=message.from_user.full_name or "")

    if message.sender_chat is not None and message.sender_chat.id != chat.id:
        return FormattedText(text=message.sender_chat.title or "")

    return None
