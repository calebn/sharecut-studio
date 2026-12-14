from __future__ import annotations

import json
import re
from collections.abc import Sequence

_EDGE_SPACE = re.compile(r"^[\s\ufeff]+|[\s\ufeff]+\Z")


def chapter_title(text: str) -> str:
    return _EDGE_SPACE.sub("", text)


def dropped_chapters_sentence(titles: Sequence[str]) -> str:
    """Format removed chapter titles consistently across CLI and suggested-action receipts."""
    if not titles:
        return ""
    names = ", ".join(
        json.dumps(title, ensure_ascii=False) if chapter_title(title) else "A chapter"
        for title in titles
    )
    return f"Removed {'chapter' if len(titles) == 1 else 'chapters'}: {names}."
