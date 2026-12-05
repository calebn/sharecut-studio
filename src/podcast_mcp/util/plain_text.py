from __future__ import annotations

import unicodedata
from typing import Annotated

from pydantic import AfterValidator

from podcast_mcp.util.coded_error import CodedValueError

_DISALLOWED_FORMAT_CHARS: frozenset[str] = frozenset(
    "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e"
    "\u2060\u2061\u2062\u2063\u2064\u2066\u2067\u2068\u2069\ufeff"
)


def is_disallowed_plain_text_char(char: str, *, allow_newlines: bool = True) -> bool:
    """Whether *char* is a disallowed control, bidi override, or invisible format character.

    Preserves ZWJ (``\\u200d``) and ZWNJ (``\\u200c``) so Persian, Indic, and ZWJ emoji
    text remain valid.
    """
    code = ord(char)
    if 0xE0000 <= code <= 0xE007F or char in _DISALLOWED_FORMAT_CHARS:
        return True
    if unicodedata.category(char) == "Cc":
        if allow_newlines and char in "\n\r\t":
            return False
        return char != "\t"
    return not allow_newlines and char in "\n\r\u2028\u2029"


def require_plain_text(text: str) -> str:
    """Refuse control characters, bidi overrides, and invisible format characters.

    A newline, return, or tab is fine, and so are ZWJ/ZWNJ joiners.
    """
    if any(is_disallowed_plain_text_char(c, allow_newlines=True) for c in text):
        raise CodedValueError("text must not contain control characters", code="invalid_request")
    return text


def require_plain_term(term: str) -> str:
    """Validate a trimmed single-line term (tabs inside stay; newlines and invisible controls fail)."""
    term = term.strip()
    require_plain_text(term)
    if any(c in "\n\r\u2028\u2029" for c in term):
        raise CodedValueError("a term must be a single line", code="invalid_request")
    return term


PlainText = Annotated[str, AfterValidator(require_plain_text)]
PlainTerm = Annotated[str, AfterValidator(require_plain_term)]
