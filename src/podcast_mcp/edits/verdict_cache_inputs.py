"""Pure clip, word, and disk input helpers for :mod:`podcast_mcp.edits.verdict_cache`."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterator, Sequence
from itertools import accumulate
from typing import TYPE_CHECKING, Any, NamedTuple

from podcast_mcp.models import ClipJoinMode, FadeCurve
from podcast_mcp.util.fingerprint import file_stamp

if TYPE_CHECKING:
    from podcast_mcp.models import Clip, EpisodeProject, TranscriptWord


class _WordIndex(NamedTuple):
    words: list[TranscriptWord]
    starts: list[float]
    end_reach: list[float]

    @classmethod
    def build(cls, words: Sequence[TranscriptWord]) -> _WordIndex:
        ordered = sorted(words, key=lambda word: word.start)
        return cls(
            ordered,
            [word.start for word in ordered],
            list(accumulate((word.end for word in ordered), max)),
        )

    def overlapping(self, first: float, last: float) -> Iterator[TranscriptWord]:
        start = bisect_left(self.end_reach, first)
        stop = bisect_right(self.starts, last)
        return (word for word in self.words[start:stop] if word.end >= first)


def _words_near(project: EpisodeProject) -> Callable[[str, str | None, float, float], Any]:
    """A lookup of a source's words overlapping [first, last], bisected on the sorted words."""
    index: dict[tuple[str, str | None], _WordIndex | None] = {}

    def near(track_id: str, source_id: str | None, first: float, last: float) -> list[Any] | None:
        if (track_id, source_id) not in index:
            transcript = project.transcript_for_source(track_id, source_id)
            index[track_id, source_id] = _WordIndex.build(transcript.words) if transcript else None
        found = index[track_id, source_id]
        if found is None:
            return None
        return [word.model_dump(mode="json") for word in found.overlapping(first, last)]

    return near


def _outside_ramps(
    clip: Any, near: Callable[..., Any], opens: bool, closes: bool
) -> list[Any] | None:
    """The fade ends of a clip lying outside the window, on the source clock, with their words."""

    def edge(at: float, fade_ms: int) -> list[Any]:
        return [at, fade_ms, near(clip.track_id, clip.source_id, *_ramp_word_range(at, fade_ms))]

    ramp_in, ramp_out = _outside_ramp_edges(clip, opens, closes)
    if not (ramp_in or ramp_out):
        return None
    in_curve = [] if clip.fade_in_curve is FadeCurve.LINEAR else [clip.fade_in_curve.value]
    out_curve = [] if clip.fade_out_curve is FadeCurve.LINEAR else [clip.fade_out_curve.value]
    return [
        clip.track_id,
        clip.source_id,
        [*edge(clip.source_start, clip.fade_in_ms), clip.join_in_mode.value, *in_curve]
        if ramp_in
        else None,
        [*edge(clip.source_end, clip.fade_out_ms), *out_curve] if ramp_out else None,
        *([clip.gain_db] if clip.gain_db else []),
    ]


def _outside_ramp_edges(clip: Clip, opens: bool, closes: bool) -> tuple[bool, bool]:
    # A non-fade join is hashed with the in-edge: it is a ramp the check assesses too.
    return (
        opens and (bool(clip.fade_in_ms) or clip.join_in_mode != ClipJoinMode.FADE),
        closes and bool(clip.fade_out_ms),
    )


def _ramp_word_range(at: float, fade_ms: int) -> tuple[float, float]:
    return at - fade_ms / 1000 - 1, at + fade_ms / 1000 + 1


def _disk_stamps(project: EpisodeProject) -> list[list[str]]:
    """Files the speaker-bleed check reads besides the audio: profiles and transcript context."""
    workspace = project.workspace_path()
    files = sorted((project.artifacts_dir() / "speaker_profiles").glob("*.json"))
    files += [workspace / "show_glossary.yaml", workspace / "transcript_context.yaml"]
    return [[str(f), repr(file_stamp(f).revision) if f.is_file() else ""] for f in files]
