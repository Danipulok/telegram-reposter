import re
from typing import Final, Protocol

import pytest
from pyrogram import raw
from pyrogram.raw.core import List

from telegram_reposter.blocks import reworded, words
from telegram_reposter.formatted import FormattedText, parsed_html
from tests.builders.tree import build_tree

_SOURCE: Final[re.Pattern[str]] = re.compile("Source")

_EMOJI: Final[raw.types.TextCustomEmoji] = raw.types.TextCustomEmoji(
    document_id=9,
    alt="🔥",
)

_IMAGE: Final[raw.types.TextImage] = raw.types.TextImage(
    document_id=3,
    w=1,
    h=1,
)

_ANCHOR: Final[raw.types.TextAnchor] = raw.types.TextAnchor(
    text=raw.types.TextEmpty(),
    name="top",
)


def _mirrored(text: FormattedText, /) -> FormattedText:
    return text.replaced(
        _SOURCE,
        replacement=lambda _match: FormattedText(text="Mirror"),
    )


def _paragraphs(texts: list[raw.base.RichText]) -> raw.types.RichMessage:
    return raw.types.RichMessage(
        blocks=[raw.types.PageBlockParagraph(text=text) for text in texts],
        photos=[],
        documents=[],
    )


def _plain(text: str) -> raw.types.TextPlain:
    return raw.types.TextPlain(text=text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            raw.types.TextConcat(
                texts=[
                    _plain("Source "),
                    _EMOJI,
                    _plain(" "),
                    _IMAGE,
                    raw.types.TextMath(source="x^2"),
                ],
            ),
            raw.types.TextConcat(
                texts=[
                    _plain("Mirror "),
                    _EMOJI,
                    _plain(" "),
                    _IMAGE,
                    raw.types.TextMath(source="x^2"),
                ],
            ),
            id="emoji-image-and-math-kept",
        ),
        pytest.param(
            raw.types.TextUrl(
                text=raw.types.TextItalic(text=_plain("Source site")),
                url="https://example.com",
                webpage_id=77,
            ),
            raw.types.TextUrl(
                text=raw.types.TextItalic(text=_plain("Mirror site")),
                url="https://example.com",
                webpage_id=77,
            ),
            id="link-keeps-its-preview",
        ),
        pytest.param(
            raw.types.TextConcat(
                texts=[
                    _ANCHOR,
                    _plain("Source"),
                ],
            ),
            raw.types.TextConcat(
                texts=[
                    _ANCHOR,
                    _plain("Mirror"),
                ],
            ),
            id="empty-anchor-kept",
        ),
    ],
)
def test_a_changed_field_keeps_what_the_route_does_not_touch(
    *,
    text: raw.base.RichText,
    expected: raw.base.RichText,
) -> None:
    assert build_tree(reworded(_paragraphs([text]), rewording=_mirrored)) == build_tree(_paragraphs([expected]))


def test_two_styled_words_side_by_side_each_keep_only_their_own_words() -> None:
    text = raw.types.TextConcat(
        texts=[
            raw.types.TextBold(text=_plain("one")),
            _plain(" mid "),
            raw.types.TextItalic(text=_plain("Source")),
        ],
    )

    expected = raw.types.TextConcat(
        texts=[
            raw.types.TextBold(text=_plain("one")),
            _plain(" mid "),
            raw.types.TextItalic(text=_plain("Mirror")),
        ],
    )

    assert build_tree(reworded(_paragraphs([text]), rewording=_mirrored)) == build_tree(_paragraphs([expected]))


@pytest.mark.parametrize(
    "kind",
    [
        pytest.param(raw.types.TextMention, id="mention"),
        pytest.param(raw.types.TextHashtag, id="hashtag"),
        pytest.param(raw.types.TextCashtag, id="cashtag"),
        pytest.param(raw.types.TextBotCommand, id="bot-command"),
        pytest.param(raw.types.TextAutoUrl, id="auto-url"),
        pytest.param(raw.types.TextAutoEmail, id="auto-email"),
        pytest.param(raw.types.TextAutoPhone, id="auto-phone"),
        pytest.param(raw.types.TextBankCard, id="bank-card"),
        pytest.param(raw.types.TextTonAddress, id="ton-address"),
    ],
)
def test_a_node_telegram_finds_itself_goes_as_its_words(kind: type[raw.types.TextHashtag]) -> None:
    text = raw.types.TextConcat(texts=[kind(text=_plain("x")), _plain(" Source")])

    assert build_tree(reworded(_paragraphs([text]), rewording=_mirrored)) == build_tree(
        _paragraphs([_plain("x Mirror")])
    )


def test_the_blocks_read_are_left_as_they_were() -> None:
    rich_message = _paragraphs([_plain("Source")])

    reworded(rich_message, rewording=_mirrored)

    assert build_tree(rich_message) == build_tree(_paragraphs([_plain("Source")]))


def test_a_post_whose_words_the_route_does_not_change_is_not_sent_anew() -> None:
    rich_message = _paragraphs([raw.types.TextConcat(texts=[_ANCHOR, _plain("Top")])])

    assert reworded(rich_message, rewording=_mirrored) is None


def test_the_words_explain_shows_give_an_emoji_as_its_alt_and_leave_out_images_and_math() -> None:
    rich_message = _paragraphs(
        [
            raw.types.TextConcat(
                texts=[
                    _plain("Molting "),
                    _EMOJI,
                    raw.types.TextMath(source="x^2"),
                ],
            ),
            raw.types.TextEmpty(),
            _plain("time"),
        ]
    )

    assert words(rich_message) == FormattedText(text="Molting 🔥\ntime")


def test_the_words_explain_shows_put_a_quote_after_the_title_of_its_details_and_before_its_credit() -> None:
    rich_message = raw.types.RichMessage(
        blocks=List(
            [
                raw.types.PageBlockDetails(
                    blocks=List(
                        [
                            raw.types.PageBlockBlockquoteBlocks(
                                blocks=List([raw.types.PageBlockParagraph(text=_plain("The quote"))]),
                                caption=_plain("Its author"),
                            ),
                        ],
                    ),
                    title=_plain("About"),
                ),
            ],
        ),
        photos=[],
        documents=[],
    )

    assert words(rich_message) == FormattedText(text="About\nThe quote\nIts author")


def test_a_word_across_two_styles_keeps_both_and_the_words_after_it_keep_theirs() -> None:
    rich_message = _paragraphs(
        [
            raw.types.TextConcat(
                texts=[
                    raw.types.TextBold(text=_plain("x Sour")),
                    raw.types.TextItalic(text=_plain("ce y")),
                ],
            ),
        ]
    )

    expected = raw.types.TextConcat(
        texts=[
            raw.types.TextBold(
                text=raw.types.TextConcat(
                    texts=[
                        _plain("x "),
                        raw.types.TextItalic(text=_plain("Mirror")),
                    ],
                ),
            ),
            raw.types.TextItalic(text=_plain(" y")),
        ],
    )

    assert build_tree(reworded(rich_message, rewording=_mirrored)) == build_tree(_paragraphs([expected]))


def _source_paragraph() -> raw.types.PageBlockParagraph:
    return raw.types.PageBlockParagraph(text=_plain("Source"))


def test_a_block_whose_every_word_goes_is_left_out_and_any_other_block_stays() -> None:
    def removed(text: FormattedText, /) -> FormattedText:
        return text.replaced(
            _SOURCE,
            replacement=lambda _match: FormattedText(text=""),
        )

    def details(blocks: list[raw.base.PageBlock]) -> raw.types.PageBlockDetails:
        return raw.types.PageBlockDetails(
            blocks=List(blocks),
            title=_plain("About"),
        )

    def buttons(words: list[str]) -> raw.types.PageBlockButtonRow:
        return raw.types.PageBlockButtonRow(
            buttons=List(
                [
                    raw.types.PageButton(
                        text=_plain(word),
                        type=raw.types.InlineButtonTypeUrl(url="https://example.com"),
                    )
                    for word in words
                ],
            ),
        )

    # Telegram refuses an empty footer, list, list item, details or quote of blocks;
    #  a live send of each was refused with `RICH_MESSAGE_CONTENT_REQUIRED`;
    #  an emptied item of words would be a bare bullet, an emptied button a blank box.
    #  An emptied cell stays, or the cells after it would move into its column; a blank the source had stays.
    rich_message = raw.types.RichMessage(
        blocks=List(
            [
                raw.types.PageBlockParagraph(text=_plain("Art")),
                raw.types.PageBlockParagraph(text=raw.types.TextEmpty()),
                raw.types.PageBlockFooter(text=_plain("Source ")),
                raw.types.PageBlockBlockquote(
                    text=_plain("Quote"),
                    caption=_plain("Source"),
                ),
                raw.types.PageBlockList(items=List([raw.types.PageListItemText(text=_plain("Source"))])),
                raw.types.PageBlockOrderedList(
                    items=List(
                        [
                            raw.types.PageListOrderedItemText(
                                text=_plain("Kept"),
                                num="1",
                            ),
                            raw.types.PageListOrderedItemText(
                                text=_plain("Source"),
                                num="2",
                            ),
                        ],
                    ),
                ),
                details([raw.types.PageBlockHeading1(text=_plain("Source")), raw.types.PageBlockDivider()]),
                raw.types.PageBlockList(
                    items=List(
                        [
                            raw.types.PageListItemBlocks(blocks=List([_source_paragraph()])),
                            raw.types.PageListItemText(text=_plain("Kept")),
                        ],
                    ),
                ),
                raw.types.PageBlockList(items=List([raw.types.PageListItemBlocks(blocks=List([_source_paragraph()]))])),
                raw.types.PageBlockOrderedList(
                    items=List(
                        [
                            raw.types.PageListOrderedItemBlocks(
                                blocks=List([_source_paragraph()]),
                                num="1",
                            ),
                        ],
                    ),
                ),
                details([_source_paragraph()]),
                raw.types.PageBlockBlockquoteBlocks(
                    blocks=List([_source_paragraph()]),
                    caption=raw.types.TextEmpty(),
                ),
                raw.types.PageBlockTable(
                    title=_plain("Plan"),
                    rows=List([]),
                ),
                buttons(["Source", "Site"]),
                buttons(["Source"]),
                buttons([""]),
                raw.types.PageBlockTable(
                    title=_plain("Price"),
                    rows=List(
                        [
                            raw.types.PageTableRow(
                                cells=List(
                                    [
                                        raw.types.PageTableCell(text=_plain("Source")),
                                        raw.types.PageTableCell(text=_plain("2")),
                                    ]
                                ),
                            ),
                        ],
                    ),
                ),
            ],
        ),
        photos=[],
        documents=[],
    )

    expected = raw.types.RichMessage(
        blocks=[
            raw.types.PageBlockParagraph(text=_plain("Art")),
            raw.types.PageBlockParagraph(text=raw.types.TextEmpty()),
            raw.types.PageBlockBlockquote(
                text=_plain("Quote"),
                caption=raw.types.TextEmpty(),
            ),
            raw.types.PageBlockOrderedList(
                items=List(
                    [
                        raw.types.PageListOrderedItemText(
                            text=_plain("Kept"),
                            num="1",
                        ),
                    ],
                ),
            ),
            details([raw.types.PageBlockDivider()]),
            raw.types.PageBlockList(items=List([raw.types.PageListItemText(text=_plain("Kept"))])),
            raw.types.PageBlockTable(
                title=_plain("Plan"),
                rows=List([]),
            ),
            buttons(["Site"]),
            buttons([""]),
            raw.types.PageBlockTable(
                title=_plain("Price"),
                rows=List(
                    [
                        raw.types.PageTableRow(
                            cells=List(
                                [
                                    raw.types.PageTableCell(text=raw.types.TextEmpty()),
                                    raw.types.PageTableCell(text=_plain("2")),
                                ]
                            ),
                        ),
                    ],
                ),
            ),
        ],
        photos=[],
        documents=[],
    )

    assert build_tree(reworded(rich_message, rewording=removed)) == build_tree(expected)


def test_a_custom_emoji_and_a_mention_put_before_the_blocks_become_their_nodes() -> None:
    before = FormattedText.from_telegram(
        "🔥 by Ann",
        entities=[
            raw.types.MessageEntityCustomEmoji(
                offset=0,
                length=2,
                document_id=9,
            ),
            raw.types.MessageEntityMentionName(
                offset=6,
                length=3,
                user_id=5,
            ),
        ],
    )

    rich_message = reworded(
        _paragraphs([_plain("Molting time")]),
        rewording=_mirrored,
        frames=(before, FormattedText(text="")),
    )

    expected = raw.types.TextConcat(
        texts=[
            _EMOJI,
            _plain(" by "),
            raw.types.TextMentionName(
                text=_plain("Ann"),
                user_id=5,
            ),
        ],
    )

    assert build_tree(rich_message) == build_tree(_paragraphs([expected, _plain("Molting time")]))


@pytest.mark.parametrize(
    ("html", "node"),
    [
        pytest.param("<b>Mine</b>", raw.types.TextBold, id="bold"),
        pytest.param("<i>Mine</i>", raw.types.TextItalic, id="italic"),
        pytest.param("<u>Mine</u>", raw.types.TextUnderline, id="underline"),
        pytest.param("<s>Mine</s>", raw.types.TextStrike, id="strike"),
        pytest.param("<tg-spoiler>Mine</tg-spoiler>", raw.types.TextSpoiler, id="spoiler"),
        pytest.param("<code>Mine</code>", raw.types.TextFixed, id="code"),
        pytest.param("<pre>Mine</pre>", raw.types.TextFixed, id="pre"),
    ],
)
def test_a_style_put_before_the_blocks_becomes_its_node(
    *,
    html: str,
    node: type[raw.types.TextBold],
) -> None:
    rich_message = reworded(
        _paragraphs([_plain("Molting time")]),
        rewording=_mirrored,
        frames=(parsed_html(html), FormattedText(text="")),
    )

    assert build_tree(rich_message) == build_tree(_paragraphs([node(text=_plain("Mine")), _plain("Molting time")]))


class _Block(Protocol):
    def __call__(self, word: str) -> raw.base.PageBlock: ...


@pytest.mark.parametrize(
    "block",
    [
        pytest.param(
            lambda word: raw.types.PageBlockBlockquote(
                text=_plain(word),
                caption=_plain("Ann"),
            ),
            id="quote",
        ),
        pytest.param(
            lambda word: raw.types.PageBlockPhoto(
                photo_id=1,
                caption=raw.types.PageCaption(
                    text=_plain(word),
                    credit=_plain("Ann"),
                ),
            ),
            id="photo-caption",
        ),
    ],
)
def test_the_words_of_a_credited_block_are_replaced_and_its_credit_kept(block: _Block) -> None:
    rich_message = raw.types.RichMessage(
        blocks=[block("Source")],
        photos=[],
        documents=[],
    )

    expected = raw.types.RichMessage(
        blocks=[block("Mirror")],
        photos=[],
        documents=[],
    )

    assert build_tree(reworded(rich_message, rewording=_mirrored)) == build_tree(expected)


def test_a_list_inside_a_block_as_telegram_reads_it_has_its_words_replaced() -> None:
    def details(word: str) -> raw.types.PageBlockDetails:
        # Telegram's answer holds `List`, a `list` that is also a `TLObject`.
        return raw.types.PageBlockDetails(
            blocks=List([raw.types.PageBlockList(items=List([raw.types.PageListItemText(text=_plain(word))]))]),
            title=_plain("About the art"),
        )

    rich_message = raw.types.RichMessage(
        blocks=List([details("Source")]),
        photos=[],
        documents=[],
    )

    assert build_tree(reworded(rich_message, rewording=_mirrored)) == build_tree(
        raw.types.RichMessage(
            blocks=[details("Mirror")],
            photos=[],
            documents=[],
        )
    )


def test_a_match_holding_a_custom_emoji_leaves_the_replacement_in_its_place() -> None:
    def shortened(text: FormattedText, /) -> FormattedText:
        return text.replaced(
            re.compile("Subscribe.*"),
            replacement=lambda _match: FormattedText(text="Read more"),
        )

    rich_message = _paragraphs([raw.types.TextConcat(texts=[_plain("Subscribe "), _EMOJI, _plain(" now")])])

    assert build_tree(reworded(rich_message, rewording=shortened)) == build_tree(_paragraphs([_plain("Read more")]))


def test_words_written_with_a_custom_emoji_match_it() -> None:
    def joined(text: FormattedText, /) -> FormattedText:
        return text.replaced(
            re.compile("🔥 Join"),
            replacement=lambda _match: FormattedText(text="Mine"),
        )

    rich_message = _paragraphs([raw.types.TextConcat(texts=[_EMOJI, _plain(" Join @src")])])

    expected = raw.types.TextConcat(texts=[_plain("Mine"), _plain(" @src")])

    assert build_tree(reworded(rich_message, rewording=joined)) == build_tree(_paragraphs([expected]))


def test_a_pattern_matching_no_words_puts_nothing_into_an_empty_field() -> None:
    def signed(text: FormattedText, /) -> FormattedText:
        return text.replaced(
            re.compile("$"),
            replacement=lambda _match: FormattedText(text=" via me"),
        )

    rich_message = _paragraphs([raw.types.TextEmpty(), _plain("Hi")])

    assert build_tree(reworded(rich_message, rewording=signed)) == build_tree(
        _paragraphs([raw.types.TextEmpty(), _plain("Hi via me")])
    )
