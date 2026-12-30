"""Configuration, outcome types, and transcript-word voice checks for speech energy guard."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.join_speech import JoinSpeechConfig
from podcast_mcp.edits.voiced_runs import FRAME_SEC, HOP_SEC
from podcast_mcp.edits.word_onset import overlapping_speech_words
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.pcm_cache import TrackRmsCacheSet
from podcast_mcp.engines.session_timeline import (
    map_timeline_spans_over_clips,
    source_span_on_timeline,
)
from podcast_mcp.models import CutSpeechWord, EpisodeProject
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.intervals import intersect_intervals, merge_intervals

ConflictAction = Literal["skip", "review"]
CONFLICT_ACTIONS: tuple[ConflictAction, ...] = ("review", "skip")


@dataclass(frozen=True)
class SpeechEnergyGuardResult:
    """Outcome of checking other tracks over a proposed source cut."""

    blocking_track_ids: tuple[str, ...]
    action: ConflictAction | None
    """None when the cut is safe for session ripple."""

    cut_rms_db: float | None = None
    other_rms_db: dict[str, float] = field(default_factory=dict)

    @property
    def blocked(self) -> bool:
        return bool(self.blocking_track_ids)


@dataclass(frozen=True)
class PeerSpeechLevels:
    """Own-sound evidence over timeline spans: which peer tracks are speaking there."""

    owner_rms_db: float | None
    peer_rms_db: dict[str, float]
    speaking: tuple[str, ...]
    unread: dict[str, list[tuple[float, float]]] = field(default_factory=dict)
    """Per peer, the spans where its own sound could not be read, so it shows nothing."""


def _guard_cfg(defaults: EffectiveConfig) -> dict[str, Any]:
    return dict((defaults.get("tighten") or {}).get("speech_energy_guard") or {})


def speech_energy_guard_enabled(defaults: EffectiveConfig) -> bool:
    return bool(_guard_cfg(defaults).get("enabled", True))


def validate_speech_energy_on_conflict(defaults: EffectiveConfig) -> ConflictAction:
    """The validated ``tighten.speech_energy_guard.on_conflict``: ``review`` or ``skip``.

    An unknown value raises ``ValueError`` naming the valid ones. ``merge_pipeline_config``
    calls this when a config loads, so a bad value never reaches a run; it must not be called
    from the cut-scope path, whose ``ValueError`` handler would report it as unavailable.
    """
    raw = _guard_cfg(defaults).get("on_conflict", "review")
    mode = str(raw).strip().lower()
    for valid in CONFLICT_ACTIONS:
        if mode == valid:
            return valid
    raise CodedValueError(
        "unknown tighten.speech_energy_guard.on_conflict: "
        f"{raw!r}; valid values: {', '.join(CONFLICT_ACTIONS)}",
        code="pipeline_config_value_invalid",
    )


def speech_energy_on_conflict(defaults: EffectiveConfig) -> ConflictAction:
    return _guard_cfg(defaults).get("on_conflict", "review")


def guard_min_overlap_sec(defaults: EffectiveConfig) -> float:
    """Shortest overlap with a removed span that counts as cutting speech."""
    return float(_guard_cfg(defaults).get("min_overlap_sec", 0.03))


class PeerSpeechBlocked(ValueError):
    """``on_conflict: skip`` and peers are speaking over the cut."""

    def __init__(self, peers: tuple[str, ...]) -> None:
        super().__init__(
            f"cut blocked: other track(s) speaking in window ({', '.join(peers)}); "
            "leave in or review it"
        )
        self.peers = peers


def _word_voice_sounds_with_reader(
    project: EpisodeProject,
    track_id: str,
    word_spans: Sequence[tuple[float, float]],
    cut_spans: Sequence[tuple[float, float]],
    *,
    caches: TrackRmsCacheSet | None = None,
    defaults: EffectiveConfig,
    frame_levels_fn: Callable[..., np.ndarray | None],
) -> bool:
    """Whether a word's own voice on ``track_id`` sounds inside its cut spans."""

    def levels(start: float, end: float) -> np.ndarray | None:
        return frame_levels_fn(
            project,
            track_id,
            start,
            end,
            frame_sec=FRAME_SEC,
            hop_sec=HOP_SEC,
            caches=caches,
            defaults=defaults,
        )

    if not cut_spans:
        return False

    peaks = []
    for span in merge_intervals(word_spans, gap=0.0):
        word = levels(*span)
        if word is None:
            return True
        peaks.append(float(word.max()))
    threshold = max(peaks) - JoinSpeechConfig().speech_dynamic_db
    for span in cut_spans:
        inside = levels(*span)
        if inside is None or (inside >= threshold).any():
            return True
    return False


def _speech_words_with_reader(
    project: EpisodeProject,
    track_id: str,
    parts: Sequence[tuple[float, float]],
    min_overlap: float,
    *,
    voiced: bool,
    caches: TrackRmsCacheSet | None = None,
    defaults: EffectiveConfig,
    frame_levels_fn: Callable[..., np.ndarray | None],
) -> list[CutSpeechWord]:
    """``track_id``'s unsuppressed, unignored words overlapping timeline ``parts``."""
    if not parts:
        return []
    min_start = min(start for start, _ in parts)
    max_end = max(end for _, end in parts)
    words: list[CutSpeechWord] = []
    for clip in clips_for_track(project, track_id):
        if clip.timeline_end <= min_start or clip.timeline_start >= max_end:
            continue
        sources_by_part = [
            sources
            for start, end in parts
            if clip.timeline_end > start
            and clip.timeline_start < end
            and (sources := map_timeline_spans_over_clips([clip], [(start, end)], merge_gap=0.0))
        ]
        if not sources_by_part:
            continue
        transcript = project.transcript_for_source(clip.track_id, clip.source_id)
        if transcript is None:
            continue
        for word, w_start, w_end in overlapping_speech_words(transcript, sources_by_part):
            overlap = max(
                sum(max(0.0, min(w_end, hi) - max(w_start, lo)) for lo, hi in sources)
                for sources in sources_by_part
            )
            if overlap <= 0 or overlap < min(min_overlap, w_end - w_start) - 1e-9:
                continue
            spans = source_span_on_timeline(clip, w_start, w_end)
            if not spans:
                continue
            word_span = (spans[0][0], spans[-1][1])
            if voiced:
                cut_spans = [
                    overlap_span
                    for part in parts
                    for overlap_span in intersect_intervals(spans, [part])
                ]
                if not _word_voice_sounds_with_reader(
                    project,
                    track_id,
                    spans,
                    cut_spans,
                    caches=caches,
                    defaults=defaults,
                    frame_levels_fn=frame_levels_fn,
                ):
                    continue
            words.append(
                CutSpeechWord(
                    text=word.text,
                    timeline_start=word_span[0],
                    timeline_end=word_span[1],
                )
            )
    return sorted(words, key=lambda w: w.timeline_start)
