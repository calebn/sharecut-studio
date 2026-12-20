from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from podcast_mcp.util.coded_error import CodedError

TextSource = Literal["asr", "person", "agent", "auto", "unknown"]
WrittenSource = Literal["person", "agent", "auto"]
DELIBERATE_TEXT_SOURCES: frozenset[str] = frozenset({"person", "agent", "unknown"})
_PRECEDENCE: tuple[TextSource, ...] = ("person", "agent", "unknown")


class TextSourceProtectedError(CodedError, ValueError):
    code = "text_source_protected"


def next_text_source(
    old_sources: Sequence[TextSource],
    *,
    source: WrittenSource,
    same_text: bool,
    override_deliberate: bool = False,
) -> TextSource:
    if source != "auto":
        return source
    if same_text and len(old_sources) == 1:
        return old_sources[0]
    held = next((s for s in _PRECEDENCE if s in old_sources), None)
    if held is None:
        return "auto"
    if override_deliberate:
        return held
    raise TextSourceProtectedError(
        "That wording was written by a person or agent, so an automatic pass cannot replace it."
    )
