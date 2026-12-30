from __future__ import annotations

import functools
import re
import unicodedata
from itertools import count


def is_utf8(text: str) -> bool:
    """Whether *text* can be stored as UTF-8 without replacement."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def collapse_whitespace(text: str) -> str:
    """Collapse each whitespace run to one space and trim both ends; case is preserved."""
    return re.sub(r"\s+", " ", text).strip()


def normalize_text(text: str) -> str:
    """Case-insensitive comparison form: lowercase plus ``collapse_whitespace``."""
    return collapse_whitespace(text.lower())


_APOSTROPHES = str.maketrans("\u2018\u2019\u02bc", "'''")


def straight_apostrophes(text: str) -> str:
    """*text* with ``'`` for each curly apostrophe, which phones and word processors type."""
    return text.translate(_APOSTROPHES)


# After these an 's is short for "is", "has" or "us", so "it's" is not a form of "it".
_NOT_OWNERS = frozenset(
    {
        "it",
        "he",
        "she",
        "that",
        "this",
        "there",
        "here",
        "let",
        "what",
        "who",
        "where",
        "when",
        "why",
        "how",
    }
)


def possessive_end(word: str) -> str:
    """The ``'s`` that *word* ends with, as it is written there, or nothing."""
    owner, end = word[:-2], word[-2:]
    owns = owner and owner.lower() not in _NOT_OWNERS
    return end if owns and straight_apostrophes(end).lower() == "'s" else ""


def with_possessive_end(text: str, end: str) -> str:
    """*text* with the ``'s`` of the word it replaces, unless it has one itself."""
    has_one = possessive_end(text) or straight_apostrophes(text).endswith("'")
    return text if has_one else text + end


@functools.lru_cache(maxsize=8192)
def lexicon_form(text: str) -> str:
    """Comparison form for matching ASR words against a word lexicon.

    Lowercase, an accent as one letter with its base, with leading and trailing punctuation
    stripped from each whitespace-separated token. Inner hyphens and apostrophes stay, a curly one as ``'``, and tokens
    that were only punctuation drop out: ``"Um."`` -> ``"um"``, ``"-huh."`` ->
    ``"huh"``, ``"Uh-huh,"`` -> ``"uh-huh"``, ``"You  know"`` -> ``"you know"``.
    """
    tokens = (
        _strip_edge_punctuation(token)
        for token in straight_apostrophes(unicodedata.normalize("NFC", text.lower())).split()
    )
    return " ".join(token for token in tokens if token)


def _strip_edge_punctuation(token: str) -> str:
    start, end = 0, len(token)
    while start < end and unicodedata.category(token[start]).startswith("P"):
        start += 1
    while end > start and unicodedata.category(token[end - 1]).startswith("P"):
        end -= 1
    return token[start:end]


def name_key(name: str) -> str:
    """What is equal for two spellings of one person's name: ``AVA`` and ``ava``, and an accent
    that is a letter's own or a sign after it, as in the file names of a Mac."""
    return unicodedata.normalize("NFC", name.strip().casefold())


def free_name(name: str, taken: set[str]) -> str:
    """*name*, with a number where *taken* has its :func:`name_key`. It is taken after that."""
    numbers = (name if n == 1 else f"{name} {n}" for n in count(1))
    free = next(one for one in numbers if name_key(one) not in taken)
    taken.add(name_key(free))
    return free


def has_meaningful_text(text: str) -> bool:
    """Whether *text* contains more than whitespace or invisible controls.

    Unicode control (``Cc``) and format (``Cf``) characters can make a string
    non-empty without contributing transcript content.
    """
    return any(
        not char.isspace() and unicodedata.category(char) not in {"Cc", "Cf"} for char in text
    )


#: What breaks a line or has no place in an XML file, with the blanks around it.
_NOT_IN_A_NAME = re.compile("\\s*[\\x00-\\x1f\\x7f-\\x9f\\u2028\\u2029\\ufffe\\uffff]+\\s*")
#: Letters and signs that show nothing by themselves, though Unicode doesn't call them invisible.
_BLANK_LETTERS = re.compile("[\\u034f\\u115f\\u1160\\u2800\\u3164\\uffa0\\ufe00-\\ufe0f]")


def plain_name(name: str) -> str:
    """*name* on one line and trimmed, or empty when nothing of it would show.

    A line break or a control character in it becomes a space. Marks that belong to a name, such
    as those for text from right to left, stay.
    """
    line = _NOT_IN_A_NAME.sub(" ", name).strip()
    return line if has_meaningful_text(_BLANK_LETTERS.sub("", line)) else ""


def count_noun(n: int, noun: str) -> str:
    """`1 issue` / `2 issues` / `0 issues` (regular English plural: appends `s` unless *n* == 1)."""
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def size_text(count: int) -> str:
    """A byte count as people read it: ``850 KB``, ``12 MB``, ``4.5 GB``."""
    if count < 1_000_000:
        return f"{count // 1000} KB"
    if count < 1_000_000_000:
        return f"{count / 1_000_000:.0f} MB"
    return f"{count / 1_000_000_000:.1f} GB"


def sizes_apart(more: int, less: int) -> tuple[str, str]:
    """Two byte counts for a sentence that only makes sense when they read differently.

    As ``size_text``, but ``5.02 GB`` and ``4.98 GB`` where both would be ``5.0 GB``.
    """
    unit, scale, digits = "KB", 1000, 0
    if more >= 1_000_000_000:
        unit, scale, digits = "GB", 1_000_000_000, 1
    elif more >= 1_000_000:
        unit, scale = "MB", 1_000_000

    def said(count: int, digits: int) -> str:
        return f"{count / scale:.{digits}f} {unit}"

    plain = size_text(more), size_text(less)
    if more == less or (plain[0] != plain[1] and said(more, digits) != said(less, digits)):
        return plain
    while said(more, digits) == said(less, digits):
        digits += 1
    return said(more, digits), said(less, digits)


def size_of_text(done: int, total: int) -> str:
    """How much of a file is done, in the unit of the whole: ``12 of 40 GB``, ``1.2 of 4.5 GB``."""
    unit, scale = "KB", 1000
    if total >= 1_000_000_000:
        unit, scale = "GB", 1_000_000_000
    elif total >= 1_000_000:
        unit, scale = "MB", 1_000_000
    digits = 1 if unit == "GB" and total < 10 * scale else 0
    return f"{done / scale:.{digits}f} of {total / scale:.{digits}f} {unit}"


MINUS_SIGN = "\u2212"


def signed_number(value: float) -> str:
    """``str(value)`` with a real minus sign (U+2212) for copy a person reads or hears.

    ``-16.0`` -> ``"\u221216.0"``: a screen reader says "minus 16", not "dash 16".
    Negative zero prints as ``"0.0"``.
    """
    text = str(abs(value)) if value == 0 else str(value)
    return MINUS_SIGN + text[1:] if text.startswith("-") else text


def truncate_at_word(text: str, max_len: int) -> str:
    """Truncate without splitting a word; append … when shortened."""
    text = text.strip()
    if max_len <= 0 or len(text) <= max_len:
        return text
    if max_len <= 1:
        return "…"
    cut = cut_at_word(text, max_len - 1).rstrip(".,;:!?-")
    return (cut or text[: max_len - 1]).rstrip() + "…"


def cut_at_word(text: str, room: int) -> str:
    """The first *room* characters of a longer *text*, without a part of a word.

    One long word, or a language with no spaces, is cut between two letters instead.
    """
    cut = text[:room]
    whole = cut.rpartition(" ")[0]
    if 2 * len(whole) >= room:
        return whole
    while cut and unicodedata.category(text[len(cut)]).startswith("M"):
        cut = cut[:-1]
    return cut
