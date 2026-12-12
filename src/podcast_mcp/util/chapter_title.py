from __future__ import annotations

import re

_EDGE_SPACE = re.compile(r"^[\s\ufeff]+|[\s\ufeff]+\Z")


def chapter_title(text: str) -> str:
    return _EDGE_SPACE.sub("", text)
