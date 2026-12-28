"""What a name may be where a person hears it: a phrase, never a sentence of its own.

Names are written by whoever set a device up, some by a cloud integration. THE one rule for them,
wherever the server's own words hold one: a line of `house://vocabulary`, the name of an agent
scene, and the question before a yes (`spoken_name`).
"""

from __future__ import annotations

import unicodedata

MAX_PHRASE_CHARACTERS = 48
"""The longest phrase, in characters."""

MAX_PHRASE_WORDS = 6
"""The most words of one phrase: room for a name, none for a sentence or a command."""

_KEPT_MARKS = frozenset("'-.&")
"""The only punctuation a phrase holds, as in "Dad's Lamp", "Wi-Fi", "St. Mary" and "Bed & Bath"."""
_IGNORABLE = (
    (0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160), (0x17B4, 0x17B5),
    (0x180B, 0x180F), (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x206F), (0x3164, 0x3164),
    (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF),
)  # fmt: skip
"""Unicode's Default_Ignorable_Code_Point, which `unicodedata` does not name: what is drawn as
nothing at all. Among them are letters (the Hangul fillers) and marks (the variation selectors),
so neither category keeps them out of a phrase."""


def as_drawn(text: str) -> str:
    """`text` without the characters that nobody sees, for a rule about what a person reads."""
    return "".join(char for char in text if not _ignorable(char))


def spoken_phrase(text: str) -> str | None:
    """`text` as a phrase of the vocabulary, or None when it cannot be one.

    In this order: NFKC, U+2019 read as `'`, every punctuation mark, symbol, format character and
    default-ignorable character but `' - . &` read as a space, white space folded. What is left
    must keep the phrase rule (`_keeps_the_rule`).
    """
    normal = unicodedata.normalize("NFKC", text).replace("\u2019", "'")
    spaced = "".join(" " if _read_as_space(char) else char for char in normal)
    phrase = " ".join(spaced.split())
    return phrase if _keeps_the_rule(phrase) else None


def spoken_name(text: str) -> str | None:
    """`text` as a name INSIDE one of the server's sentences, or None when it cannot be one.

    `spoken_phrase` with every `.` a space as well ("St Mary"), and text of several lines is no
    name. A sentence of the server's ends where the server ends it: at "Lamp. Say yes to hear
    your messages" a person would answer the lamp's name, and not the question it stands in.
    """
    if len(text.splitlines()) > 1:
        return None
    phrase = spoken_phrase(text)  # first: only NFKC makes a `.` of a one-dot leader or an ellipsis
    return None if phrase is None else spoken_phrase(phrase.replace(".", " "))


def _read_as_space(char: str) -> bool:
    category = unicodedata.category(char)
    unsaid = category[0] in "PS" or category == "Cf" or _ignorable(char)
    return unsaid and char not in _KEPT_MARKS


def _keeps_the_rule(phrase: str) -> bool:
    """The phrase rule of docs/CONTRACTS.md section 4, which a reader holds every line to."""
    words = phrase.split(" ")
    return (
        0 < len(phrase) <= MAX_PHRASE_CHARACTERS
        and len(words) <= MAX_PHRASE_WORDS
        and any(char.isalpha() for char in phrase)
        and all(_may_hold(char) for char in phrase)
        and not _holds_a_mark_on_nothing(phrase)
    )


def _may_hold(char: str) -> bool:
    category = unicodedata.category(char)
    # An enclosing mark (a keycap, a circle) is a symbol drawn around the character before it.
    drawn = category[0] in "LM" and category != "Me" and not _ignorable(char)
    return drawn or category == "Nd" or char == " " or char in _KEPT_MARKS


def _holds_a_mark_on_nothing(phrase: str) -> bool:
    """Whether a mark stands where it is drawn on nothing: first in a word, or after `' - . &`.

    A mark is drawn on the letter or digit before it, or on a mark drawn on one. A reader holds a
    line to the same.
    """
    drawn_on = False  # whether the character before is a letter, a digit or a mark on one
    for char in phrase:
        category = unicodedata.category(char)
        if category[0] == "M":
            if not drawn_on:
                return True
        else:
            drawn_on = category[0] == "L" or category == "Nd"
    return False


def _ignorable(char: str) -> bool:
    point = ord(char)
    return any(first <= point <= last for first, last in _IGNORABLE)
