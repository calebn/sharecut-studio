"""What a social clip plays, to tell whether its exported file still holds that."""

from __future__ import annotations

import json
from itertools import pairwise
from typing import Any

import numpy as np

from podcast_mcp.config.defaults import DEFAULT_MICRO_FADE_MS, EffectiveConfig, join_micro_fade_ms
from podcast_mcp.engines.audio import edge_fades
from podcast_mcp.engines.audio_identity import stable_gate_fill_payload
from podcast_mcp.engines.clips_ops import (
    MuteIndex,
    clips_for_track,
    crossfade_borrow_sec,
    slice_timeline_range_from_clips,
)
from podcast_mcp.engines.mute_regions import IgnoredWordRegions
from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.engines.track_media import full_span_clip
from podcast_mcp.engines.track_placement import played_fades
from podcast_mcp.models import Clip, EpisodeProject, SocialClipCandidate, Track, TrackRole
from podcast_mcp.util.hashing import short_digest

_PADDING_MS = 150


def clip_window(clip: SocialClipCandidate, defaults: EffectiveConfig) -> tuple[float, float]:
    """The timeline seconds an export cuts out of the mix for ``clip``."""
    set_to = (defaults.get("social_clips") or {}).get("padding_ms")
    padding = float(_PADDING_MS if set_to is None else set_to) / 1000.0
    return max(0.0, clip.start - padding), clip.end + padding


def _ms(seconds: float) -> float:
    """``seconds`` to the millisecond. No sample of a common rate lies where this rounds the other way."""
    return round(seconds + 1.3e-4, 3)


def _level(value: float) -> float:
    """``value`` as the digest holds it: a point that moved with a cut must not round the other way."""
    return round(value + 1.3e-5, 3)


_Fade = tuple[float, float, str]


def _fades(project: EpisodeProject, clips: list[Clip]) -> list[_Fade]:
    """The fades of a lane as the render plays them: where the ramp is silent, where full, its curve."""
    clips = sorted(clips, key=lambda clip: clip.timeline_start)
    mutes = MuteIndex(project)
    borrows = [
        0.0,
        *(crossfade_borrow_sec(project, left, right, mutes) for left, right in pairwise(clips)),
    ]
    found: list[_Fade] = []
    fades = played_fades(clips, borrows, DEFAULT_MICRO_FADE_MS)
    for clip, asked, borrow in zip(clips, fades, borrows, strict=True):
        start, end = clip.timeline_start, clip.timeline_end
        fade_in, fade_out = edge_fades(end - start, *asked)
        found += [
            (start, start + fade_in, clip.fade_in_curve),
            (end, end - fade_out, clip.fade_out_curve),
            (start - borrow, start + borrow, "blend"),
        ]
    return [fade for fade in found if fade[0] != fade[1]]


class ClipAudio:
    """Names what the clips of one project state play."""

    def __init__(self, project: EpisodeProject, defaults: EffectiveConfig) -> None:
        self._project = project
        self._defaults = defaults
        self._ignored = IgnoredWordRegions(project)
        self._fades: dict[str, list[_Fade]] = {}

    def digest(self, clip: SocialClipCandidate) -> str:
        """The same for the same audio, wherever in the episode it is now.

        So a cut elsewhere leaves it as it is, and so does one that only moves the passage.
        The staging gain of music doesn't count: each mix sets it from the whole episode.
        """
        start, end = clip_window(clip, self._defaults)
        lanes = [
            lane
            for track in self._project.tracks
            if not track.muted and (lane := self._lane(track, start, end))
        ]
        edge = f"edge {join_micro_fade_ms(self._defaults)}"
        return short_digest(
            edge + "".join(sorted(json.dumps(lane, sort_keys=True) for lane in lanes))
        )

    def _lane(self, track: Track, start: float, end: float) -> dict[str, Any] | None:
        project = self._project
        clips = clips_for_track(project, track.id)
        if not clips and track.media is not None and not track.timeline_empty:
            clips = [full_span_clip(track.id, track.media.duration_sec or end)]
        played = slice_timeline_range_from_clips(clips, start, end, defaults=self._defaults)
        if not played:
            return None
        chain = next((c for c in project.processing_chains if c.track_id == track.id), None)
        effects = [effect for effect in chain.effects if not effect.bypass] if chain else []
        staged = track.gain_db if track.role is TrackRole.DIALOGUE else 0.0
        return {
            "clips": [self._piece(track, clip) for clip in played],
            "fades": self._heard_fades(track.id, clips, start, end),
            "gain_db": round(staged + track.fader_db, 2),
            "effects": [effect.model_dump(mode="json") for effect in effects],
            "debleed": track.debleed.model_dump(mode="json") if track.debleed else None,
            "gate_fill": stable_gate_fill_payload(project, track),
            "volume": self._volume(track.id, start, end),
        }

    def _heard_fades(
        self, track_id: str, clips: list[Clip], start: float, end: float
    ) -> list[_Fade]:
        """Those heard between ``start`` and ``end``, wherever they begin."""
        if track_id not in self._fades:
            self._fades[track_id] = _fades(self._project, clips)
        return [
            (_ms(silent - start), _ms(full - start), curve)
            for silent, full, curve in self._fades[track_id]
            if min(silent, full) < end - SPAN_EPS_S and max(silent, full) > start + SPAN_EPS_S
        ]

    def _piece(self, track: Track, clip: Clip) -> dict[str, Any]:
        source = self._project.source_by_id(clip.source_id) if clip.source_id else track.media
        lo, hi = clip.source_start, clip.source_end
        sound = clip.model_dump(
            mode="json",
            exclude={"id", "track_id", "source_id", "mute_regions", "segment_ref"}
            | {"join_in_mode", "fade_in_ms", "fade_out_ms", "fade_in_curve", "fade_out_curve"},
        )
        times = {key: _ms(sound[key]) for key in ("source_start", "source_end", "timeline_start")}
        mutes = [
            r.model_dump(mode="json")
            | {"start_s": _ms(max(lo, r.start_s)), "end_s": _ms(min(hi, r.end_s))}
            for r in (*clip.mute_regions, *self._ignored.for_clip(clip))
            if r.start_s < hi and r.end_s > lo
        ]
        return {
            **sound,
            **times,
            "source": source.path if source else None,
            "mutes": sorted(mutes, key=str),
        }

    def _volume(self, track_id: str, start: float, end: float) -> list[tuple[float, float]]:
        envelope = self._project.volume_envelope_for(track_id)
        points = sorted((p.time, p.value) for p in envelope.points) if envelope else []
        if not points:
            return []
        times, values = zip(*points, strict=True)
        line = [
            (_ms(at - start), _level(float(np.interp(at, times, values))))
            for at in (start, *(t for t in times if start < t < end), end)
        ]
        return line if any(value != 1.0 for _at, value in line) else []
