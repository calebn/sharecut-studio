"""Text and paths inside an FFmpeg filter graph."""

from __future__ import annotations

import re

from podcast_mcp.util.coded_error import CodedValueError

CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
# FFmpeg takes the escapes out twice: first of the graph, then of the filter's option.
_L1_ESCAPES: tuple[tuple[str, str], ...] = (
    ("\\", "\\\\"),
    (":", "\\:"),
    ("'", "\\'"),
    ("%", "\\%"),
)
_L2_ESCAPES: tuple[tuple[str, str], ...] = (
    ("\\", "\\\\"),
    ("'", "\\'"),
    ("[", "\\["),
    ("]", "\\]"),
    (";", "\\;"),
    (",", "\\,"),
)


def escape_ffmpeg_filter_text(text: str) -> str:
    """Apply FFmpeg 2-level filtergraph/AVOption escaping; rejects control chars/newlines."""
    if not isinstance(text, str) or CONTROL_RE.search(text):
        raise CodedValueError(
            "filter text must be a string without control characters or line breaks",
            code="invalid_arguments",
        )
    out = text
    for old, new in _L1_ESCAPES:
        out = out.replace(old, new)
    if out.endswith(" "):
        out = out[:-1] + "\\ "
    if out.startswith(" "):
        out = "\\" + out
    for old, new in _L2_ESCAPES:
        out = out.replace(old, new)
    if out.endswith(" "):
        out = out[:-1] + "\\ "
    return out
