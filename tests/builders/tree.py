"""A raw Telegram tree as plain values, so two trees compare by class as well as by field."""

from typing import Any

from pyrogram.raw.core import TLObject

__all__ = [
    "build_tree",
]

type _TreeType = dict[str, _TreeType] | list[_TreeType] | str | int | float | bytes | None


def build_tree[AnswerT](node: TLObject[AnswerT] | None, /) -> _TreeType:
    """`node` as dicts naming each node's class under `"_"`, since `==` on nodes compares their fields alone, so
    `TextEmpty() == []` holds."""
    return _tree(node)


# A request node answers with its own type, which the tree leaves out.
def _tree(value: _TreeType | TLObject[Any]) -> _TreeType:
    # `kurigram` hands its lists over as `List`, a `list` that is also a `TLObject`.
    if isinstance(value, list):
        return [_tree(item) for item in value]

    if isinstance(value, TLObject):
        return {"_": type(value).__name__, **{slot: _tree(getattr(value, slot)) for slot in value.__slots__}}

    return value
