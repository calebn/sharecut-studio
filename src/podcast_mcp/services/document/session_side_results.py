"""Shapes of the cached session-suggestion preview windows (#1811).

``PlayService`` writes ``SessionWindowMeta`` beside each rendered window and returns
``SessionWindowSide``, the same keys plus the WAV path. A ``NotRequired`` key is omitted
for the current side, which carries only its window bounds.
"""

from pathlib import Path
from typing import Any, NotRequired

from typing_extensions import TypedDict


class SessionWindowMeta(TypedDict):
    start_s: float
    end_s: float
    take_index: NotRequired[int | None]
    delta_s: NotRequired[float]
    removed_s: NotRequired[float]
    span_s: NotRequired[float]
    speech: NotRequired[dict[str, Any] | None]
    speech_message: NotRequired[str | None]


class SessionWindowSide(SessionWindowMeta):
    wav: Path
