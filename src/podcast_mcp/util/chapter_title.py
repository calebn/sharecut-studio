from __future__ import annotations

import json
import unicodedata
from collections.abc import Sequence


def _is_edge_blank(char: str) -> bool:
    r"""Match ``/^[\s\p{Cc}\p{Cf}]+$/u`` across Unicode scalar values.

    ``U+13439..U+1343F`` gained category ``Cf`` in Unicode 15.0 (newer than Python 3.11).
    """
    return (
        char.isspace()
        or unicodedata.category(char) in ("Cc", "Cf")
        or 0x13439 <= ord(char) <= 0x1343F
    )


def chapter_title(text: str) -> str:
    """Trim leading and trailing whitespace, controls, and invisible format characters."""
    start = 0
    end = len(text)
    while start < end and _is_edge_blank(text[start]):
        start += 1
    while end > start and _is_edge_blank(text[end - 1]):
        end -= 1
    return text[start:end]


def dropped_chapters_sentence(titles: Sequence[str]) -> str:
    """Format removed chapter titles consistently across CLI and suggested-action receipts."""
    if not titles:
        return ""
    names = ", ".join(
        json.dumps(title, ensure_ascii=False) if chapter_title(title) else "A chapter"
        for title in titles
    )
    return f"Removed {'chapter' if len(titles) == 1 else 'chapters'}: {names}."
