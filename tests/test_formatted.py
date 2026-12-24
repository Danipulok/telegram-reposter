import pytest
from pyrogram import raw

from telegram_reposter.formatted import FormattedText


def _bold(
    offset: int,
    *,
    length: int,
) -> raw.types.MessageEntityBold:
    return raw.types.MessageEntityBold(
        offset=offset,
        length=length,
    )


@pytest.mark.parametrize(
    ("text", "limit", "pieces"),
    [
        pytest.param("aaa bbb", 7, ["aaa bbb"], id="within-the-limit"),
        pytest.param("aaa bbb\nccc ddd", 12, ["aaa bbb", "ccc ddd"], id="at-the-line-break"),
        pytest.param("aaa\nbbb\nccc ddd", 9, ["aaa\nbbb", "ccc ddd"], id="at-the-last-line-break"),
        pytest.param("aaa bbb ccc", 9, ["aaa bbb", "ccc"], id="at-the-last-space"),
        pytest.param("abcdefghij", 4, ["abcd", "efgh", "ij"], id="at-the-limit"),
        pytest.param("abcde", 4, ["abcd", "e"], id="one-over-the-limit"),
        pytest.param("  aaa \n\n  bbb  ", 4, ["aaa", "bbb"], id="whitespace-around-and-between-dropped"),
        pytest.param("   ", 4, [""], id="no-text-is-one-empty-piece"),
    ],
)
def test_a_text_is_cut_at_a_line_break_else_a_space_else_the_limit(
    text: str,
    limit: int,
    pieces: list[str],
) -> None:
    formatted = FormattedText(text=text)

    assert [piece.text for piece in formatted.split(limit)] == pieces


def test_formatting_across_a_cut_covers_its_part_of_each_piece() -> None:
    # Bold over "bbb ccc", across the cut; the emoji counts two UTF-16 units before it.
    formatted = FormattedText.from_telegram(
        "😀 aaa bbb\nccc ddd",
        entities=[_bold(7, length=7)],
    )

    assert [(piece.text, piece.entities) for piece in formatted.split(10)] == [
        ("😀 aaa bbb", (_bold(7, length=3),)),
        ("ccc ddd", (_bold(0, length=3),)),
    ]
