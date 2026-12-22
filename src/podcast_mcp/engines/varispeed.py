"""Where a drifting clip plays in a render: its source span and its varispeed (#5589).

A clip whose recorder's clock drifted plays ``time_scale`` timeline seconds per source second.
The render builds its body (source audio, mutes, room tone) on the source clock, as for any
clip, and plays that body through one ``VarispeedAudio`` that stretches it to its timeline span.
"""

from __future__ import annotations

from typing import Any

from podcast_mcp.engines.audio import VARISPEED_PHASE_SHIFT, Audio, VarispeedAudio
from podcast_mcp.models.clip_timing import ClipTiming


def source_frames(frames: int, scale: float) -> int:
    """The source frames that play over ``frames`` timeline frames at ``scale``."""
    return frames if scale == 1 else round(frames / scale)


def timing_hash_payload(timing: ClipTiming, *, stable: bool) -> dict[str, Any]:
    """A timed clip's hash entries: its steps and drift rate, and unless ``stable`` the resampler."""
    payload: dict[str, Any] = {
        "timing": [{"at": s.at, "delta_sec": s.delta_sec} for s in timing.steps]
    }
    if timing.drift_ppm:
        payload["drift_ppm"] = timing.drift_ppm
        if not stable:
            payload["varispeed_phase_shift"] = VARISPEED_PHASE_SHIFT
    return payload


def drift_body(body: Audio, scale: float, timeline_sec: float, source_sec: float) -> Audio:
    """``body``, ``source_sec`` of source, played over exactly ``timeline_sec``.

    Without drift the body is returned as it is, so a clip without drift renders the graph it
    always did. The rate is the body's own timeline length over its source length rather than
    ``scale``: on a track grid both are whole frames, so the stretched body fills its cell.
    """
    if scale == 1:
        return body
    return VarispeedAudio(body, timeline_sec / source_sec, timeline_sec)
