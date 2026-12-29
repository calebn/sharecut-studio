"""The stretch of the show that a clip export was asked for, found again in a later edit.

A saved clip moves with the cuts and is exported where it is now. A typed range is only seconds:
when other sound plays there now, nobody asked for that.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.models.social import SocialClipCandidate
from podcast_mcp.util.coded_error import CodedValueError

_SAME_SEC = 1e-3
_Piece = tuple[str, str | None, float, float, float]


def _saved(project: EpisodeProject, clip_id: str) -> SocialClipCandidate | None:
    return next((c for c in project.social_clip_candidates if c.id == clip_id), None)


def _heard_at(clip: Clip, at: float) -> float:
    """How far into its recording a clip is at a time that it plays, its edges included."""
    if at >= clip.timeline_end - _SAME_SEC:
        return clip.source_end - (clip.timeline_end - at)
    source = clip.timeline_to_source(at)
    return clip.source_start + at - clip.timeline_start if source is None else source


def _playing(project: EpisodeProject, start: float, end: float) -> list[_Piece]:
    """What plays between the two: the tracks' recordings and how far into them each is."""
    pieces: list[_Piece] = []
    before: Clip | None = None
    for clip in sorted(project.clips, key=lambda c: (c.track_id, c.timeline_start)):
        first, last = max(start, clip.timeline_start), min(end, clip.timeline_end)
        if last - first <= _SAME_SEC:
            continue
        heard = _heard_at(clip, first)
        if pieces and before is not None:
            track_id, source_id, begun, until, late = pieces[-1]
            if (track_id, source_id) == (clip.track_id, clip.source_id) and (
                abs(until - first) <= _SAME_SEC
                and abs(_heard_at(before, until) - heard) <= _SAME_SEC
            ):  # split, and nothing taken out
                pieces[-1] = (track_id, source_id, begun, last, late)
                before = clip
                continue
        pieces.append((clip.track_id, clip.source_id, first, last, first - heard))
        before = clip
    return pieces


def _same(a: list[_Piece], b: list[_Piece]) -> bool:
    return len(a) == len(b) and all(
        x[:2] == y[:2] and all(abs(p - q) <= _SAME_SEC for p, q in zip(x[2:], y[2:], strict=True))
        for x, y in zip(a, b, strict=True)
    )


@dataclass(frozen=True)
class AskedRange:
    start_sec: float
    end_sec: float
    #: The clip whose own range this is.
    saved_clip_id: str | None
    playing: tuple[_Piece, ...]

    @classmethod
    def of(cls, project: EpisodeProject, clip_id: str, start: float, end: float) -> AskedRange:
        clip = _saved(project, clip_id)
        saved = clip is not None and (
            abs(clip.start - start) <= _SAME_SEC and abs(clip.end - end) <= _SAME_SEC
        )
        return cls(start, end, clip_id if saved else None, tuple(_playing(project, start, end)))

    def record(self) -> Mapping[str, Any]:
        """As JSON, for a request that waits for the host."""
        return {**asdict(self), "playing": [list(piece) for piece in self.playing]}

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> AskedRange:
        playing = tuple(
            (str(track), None if source is None else str(source), float(a), float(b), float(lag))
            for track, source, a, b, lag in record["playing"]
        )
        saved = record["saved_clip_id"]
        return cls(
            float(record["start_sec"]),
            float(record["end_sec"]),
            None if saved is None else str(saved),
            playing,
        )

    def now(self, project: EpisodeProject) -> tuple[float, float]:
        """Where it is in ``project``, a later state of the one it was asked in."""
        if self.saved_clip_id is not None:
            clip = _saved(project, self.saved_clip_id)
            if clip is None:
                raise CodedValueError(
                    "This clip was removed from the episode, so it can't be exported.",
                    code="social_clip_not_found",
                )
            return clip.start, clip.end
        if not _same(list(self.playing), _playing(project, self.start_sec, self.end_sec)):
            raise CodedValueError(
                "Someone edited the episode, and other sound plays in that range now. "
                "Pick the range again.",
                code="project_changed",
            )
        return self.start_sec, self.end_sec
