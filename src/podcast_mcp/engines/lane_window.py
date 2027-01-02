"""What a lane plays on the session clock: each clip's placement and the samples under a window."""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import NamedTuple, overload

import numpy as np

from podcast_mcp.engines.align import MonoWindowReader, load_mono_window
from podcast_mcp.engines.clip_sources import resolve_clip_audio_path
from podcast_mcp.engines.media_probe import probe_media
from podcast_mcp.engines.mute_regions import (
    IgnoredWordRegions,
    mute_spans_for_source_window,
    sample_mute_envelopes,
)
from podcast_mcp.engines.sample_grid import Piece, lay_out, stretch
from podcast_mcp.engines.split_lanes import given_spans
from podcast_mcp.models import Clip, ClipMuteRegion, EpisodeProject, Track
from podcast_mcp.models.words_revision import words_revision
from podcast_mcp.util.batch_scope import frozen, frozen_reader, scoped, scoped_get
from podcast_mcp.util.intervals import merge_intervals, subtract_intervals
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.workspace_paths import resolve_under_workspace

CLOCK_EPS_SEC = 1e-6


@dataclass(frozen=True)
class Placement:
    """One stretch of a recording on the session clock: its audio plays from ``src_start``
    at ``tl_start`` until ``tl_end``. ``media`` is ``None`` when the file the render would
    play cannot be named."""

    track_id: str
    source_id: str | None
    media: Path | None
    tl_start: float
    tl_end: float
    src_start: float
    excluded_word_spans: tuple[tuple[float, float], ...] = ()
    scale: float = 1.0  # session seconds per source second (clock drift, #5589)

    @property
    def src_end(self) -> float:
        return self.src_start + (self.tl_end - self.tl_start) / self.scale

    def to_session(self, source_sec: float) -> float:
        return self.tl_start + (source_sec - self.src_start) * self.scale

    def to_source(self, session_sec: float) -> float:
        return self.src_start + (session_sec - self.tl_start) / self.scale

    def plays_with(self, other: Placement) -> bool:
        """Whether both play the same source of the same recording."""
        return (
            self.source_id == other.source_id
            and self.media is not None
            and other.media is not None
            and same_recording(self.media, other.media)
        )

    def abuts(self, other: Placement) -> bool:
        """Whether ``other`` plays on from where this ends, in both clocks."""
        return (
            self.track_id == other.track_id
            and self.source_id == other.source_id
            and self.scale == other.scale
            and abs(self.tl_end - other.tl_start) < CLOCK_EPS_SEC
            and abs(self.src_end - other.src_start) < CLOCK_EPS_SEC
            and self.plays_with(other)
        )


def _ignored_regions_key(
    project: EpisodeProject,
) -> tuple[str, int, int, tuple[tuple[str, str | None, int, int, int], ...]]:
    transcript_fp = tuple(
        (t.track_id, t.source_id, id(t), id(t.words), len(t.words)) for t in project.transcripts
    )
    return ("pinned_ignored_word_regions", id(project), words_revision(), transcript_fp)


def pin_ignored_word_regions(project: EpisodeProject) -> IgnoredWordRegions:
    """Pin one read-only IgnoredWordRegions for ``project`` inside the active batch_scope.

    Only call on passes that never mutate ``project.transcripts`` or word attributes
    (such as ``propose_tighten_edits``). Callers that mutate words in place inside a
    ``batch_scope`` (such as property sweeps) do not pin and always read fresh regions.
    """
    key = _ignored_regions_key(project)
    owner, regions = scoped(key, lambda: (project, IgnoredWordRegions(project)))
    return regions if owner is project else IgnoredWordRegions(project)


def _ignored_word_regions(project: EpisodeProject) -> IgnoredWordRegions:
    """Return the pinned ``IgnoredWordRegions`` when opted in for this revision, else fresh."""
    pinned = scoped_get(_ignored_regions_key(project))
    if pinned is not None:
        owner, regions = pinned
        if owner is project:
            return regions
    return IgnoredWordRegions(project)


def lane_clip_placements(project: EpisodeProject, track: Track) -> list[tuple[Clip, Placement]]:
    """Each placement a lane plays with the clip it belongs to, in timeline order.

    A timed clip yields one pair per step-free piece, all with the same clip.

    A lane with no clips plays its media from the start of the session, as ingest places
    an un-clipped track. The media a clip plays is resolved as the render resolves it.
    Inside a :func:`~podcast_mcp.util.batch_scope.frozen_state` block (a cut's read-only
    proof) a repeat call for the same project and track shares the first result.
    """
    return list(
        frozen(
            ("lane_clip_placements", id(project), track.id),
            lambda: _lane_clip_placements(project, track),
            keep=project,
        )
    )


def _build_lane_clip_placements(
    project: EpisodeProject, track: Track, *, include_excluded: bool = True
) -> list[tuple[Clip, Placement]]:
    clips = _track_sorted_clips(project, track.id)
    ignored = _ignored_word_regions(project) if include_excluded else None
    sample_rates: dict[Path, int | None] = {}
    resolved_media: dict[str | None, Path | None] = {}
    if not clips:
        if track.timeline_empty or track.media is None:
            return []
        clips = [
            Clip(
                id="implicit",
                track_id=track.id,
                source_start=0.0,
                source_end=math.inf,
                timeline_start=0.0,
            )
        ]
    return [
        (clip, placement)
        for clip in clips
        for placement in _clip_placements(
            project, track, clip, ignored, sample_rates, resolved_media
        )
    ]


def _lane_clip_placements(project: EpisodeProject, track: Track) -> list[tuple[Clip, Placement]]:
    return _build_lane_clip_placements(project, track, include_excluded=True)


def _track_sorted_clips(project: EpisodeProject, track_id: str) -> list[Clip]:
    return frozen(
        ("track_sorted_clips", id(project), track_id),
        lambda: sorted(
            (c for c in project.clips if c.track_id == track_id),
            key=lambda c: c.timeline_start,
        ),
        keep=project,
    )


def _fold_abutting(pairs: Sequence[tuple[Clip, Placement]]) -> list[Placement]:
    placements: list[Placement] = []
    for _, placement in pairs:
        if placements and placements[-1].abuts(placement):
            last = placements[-1]
            placements[-1] = Placement(
                last.track_id,
                last.source_id,
                last.media,
                last.tl_start,
                placement.tl_end,
                last.src_start,
                tuple(merge_intervals((*last.excluded_word_spans, *placement.excluded_word_spans))),
                last.scale,
            )
        else:
            placements.append(placement)
    return placements


def lane_coverage_spans(project: EpisodeProject, track: Track) -> list[tuple[float, float]]:
    """Merged timeline spans covered by ``track``'s placements (matching ``lane_placements``)."""
    return frozen(
        ("lane_coverage_spans", id(project), track.id),
        lambda: merge_intervals(
            (
                (p.tl_start, p.tl_end)
                for p in _fold_abutting(
                    _build_lane_clip_placements(project, track, include_excluded=False)
                )
            ),
            gap=0.0,
        ),
        keep=project,
    )


def lane_placements(project: EpisodeProject, track: Track) -> list[Placement]:
    """The recordings a lane plays and where, in timeline order; abutting clips are one."""
    return list(
        frozen(
            ("lane_placements", id(project), track.id),
            lambda: tuple(_fold_abutting(lane_clip_placements(project, track))),
            keep=project,
        )
    )


def carried_placements(project: EpisodeProject, track: Track) -> list[Placement]:
    """:func:`lane_placements` less what another lane of the track's speaker split carries.

    The lanes of a split all play one recording, so without this every sound of it would be
    on every lane. A lane then reads like a microphone gated to its own speaker.
    """
    placements = lane_placements(project, track)
    given = given_spans(project, track.id)
    if not given:
        return placements
    return [
        replace(
            placement,
            tl_start=placement.to_session(lo),
            tl_end=placement.to_session(hi),
            src_start=lo,
        )
        for placement in placements
        for lo, hi in (
            subtract_intervals([(placement.src_start, placement.src_end)], given)
            if placement.source_id is None and placement.media is not None
            else [(placement.src_start, placement.src_end)]
        )
    ]


def _carried_merged(
    project: EpisodeProject, track: Track
) -> tuple[tuple[tuple[float, float], ...], tuple[float, ...]]:
    carried = tuple(
        merge_intervals(
            (p.tl_start, p.tl_end)
            for p in carried_placements(project, track)
            if p.tl_end > p.tl_start
        )
    )
    return carried, tuple(hi for _, hi in carried)


def carried_spans(
    project: EpisodeProject, track_id: str, spans: Sequence[tuple[float, float]], least: float
) -> list[tuple[int, tuple[float, float]]]:
    """The parts of each timeline span where ``track_id`` carries its own sound, with the
    span's index: all of it, but for a split lane where another lane has the audio
    (:func:`carried_placements`). Parts under ``least`` seconds are left out."""
    track = project.track_by_id(track_id)
    if track is None or not given_spans(project, track_id):
        return list(enumerate(spans))
    carried, ends = frozen(
        ("lane_window.carried", id(project), track.id),
        lambda: _carried_merged(project, track),
        keep=project,
    )
    out: list[tuple[int, tuple[float, float]]] = []
    n = len(carried)
    for index, (s_lo, s_hi) in enumerate(spans):
        if s_hi <= s_lo:
            continue
        j = bisect_right(ends, s_lo)
        while j < n and carried[j][0] < s_hi:
            c_lo, c_hi = carried[j]
            lo = s_lo if s_lo >= c_lo else c_lo
            hi = s_hi if s_hi <= c_hi else c_hi
            if hi > lo and hi - lo >= least:
                out.append((index, (lo, hi)))
            j += 1
    return out


def primary_media(project: EpisodeProject, track: Track) -> Path | None:
    """The track's own media file, resolved as the render resolves it; ``None`` when it
    has none or it lies outside the workspace."""
    if track.media is None:
        return None
    try:
        return resolve_under_workspace(project, track.media.path)
    except (OSError, ValueError):
        return None


def _clip_placements(
    project: EpisodeProject,
    track: Track,
    clip: Clip,
    ignored: IgnoredWordRegions | None,
    sample_rates: dict[Path, int | None],
    resolved_media: dict[str | None, Path | None] | None = None,
) -> list[Placement]:
    """One placement per step-free piece the clip plays as (one for an untimed clip)."""
    if resolved_media is not None and clip.source_id in resolved_media:
        media = resolved_media[clip.source_id]
    else:
        try:
            media = resolve_clip_audio_path(project, track, clip)
        except (OSError, ValueError):
            media = None
        if resolved_media is not None:
            resolved_media[clip.source_id] = media
    ignored_regions: Sequence[ClipMuteRegion] = (
        ignored.for_clip(clip) if ignored is not None else ()
    )
    return [
        _piece_placement(
            clip, track, media, ignored_regions, sample_rates, src_start, src_end, tl_start
        )
        for src_start, src_end, tl_start in clip.virtual_pieces()
    ]


def _piece_placement(
    clip: Clip,
    track: Track,
    media: Path | None,
    ignored_regions: Sequence[ClipMuteRegion],
    sample_rates: dict[Path, int | None],
    src_start: float,
    src_end: float,
    tl_start: float,
) -> Placement:
    excluded: list[tuple[float, float]] = []
    envelopes = (
        mute_spans_for_source_window(clip, src_start, src_end, ignored_regions)
        if ignored_regions
        or any(
            r.gain_db is None and r.end_s > src_start and r.start_s < src_end
            for r in clip.mute_regions
        )
        else ()
    )
    if envelopes:
        if media is not None and media not in sample_rates:
            info = probe_media(media)
            sample_rates[media] = info.sample_rate if info is not None else None
        rate = sample_rates.get(media) if media is not None else None
        if rate is None:
            excluded = [(src_start, src_end)]
        else:
            samples = sample_mute_envelopes(
                envelopes, src_end - src_start, rate, source_start=src_start
            )
            for index, sample in enumerate(samples):
                first, last = sample.silent_span()
                if index + 1 < len(samples):
                    last = min(last, samples[index + 1].first)
                if last > first:
                    excluded.append((first / rate, last / rate))
    bounded = (
        tuple(
            merge_intervals(
                (max(lo, src_start), min(hi, src_end))
                for lo, hi in excluded
                if hi > src_start and lo < src_end
            )
        )
        if excluded
        else ()
    )
    return Placement(
        track.id,
        clip.source_id,
        media,
        tl_start,
        tl_start + (src_end - src_start) * clip.time_scale,
        src_start,
        bounded,
        clip.time_scale,
    )


class SampleRun(NamedTuple):
    """``length`` timeline samples from ``dest`` that ``media`` plays from source sample
    ``first``, stretched by ``scale``. ``media`` is ``None`` when the file cannot be named."""

    media: Path | None
    dest: int
    first: int
    length: int
    scale: float = 1.0


class _SampleRunTable(Sequence[SampleRun]):
    """Indexed ``SampleRun`` tuple supporting O(log R) window lookup when ``dest`` is monotonic."""

    __slots__ = ("dests", "monotonic_dest", "prefix_max_ends", "runs")

    def __init__(self, runs: Sequence[SampleRun]) -> None:
        run_tuple = tuple(runs)
        dests = tuple(run.dest for run in run_tuple)
        monotonic = all(dests[i] <= dests[i + 1] for i in range(len(dests) - 1))
        prefix_max_ends: list[int] = []
        if run_tuple:
            max_end = run_tuple[0].dest + run_tuple[0].length
            for run in run_tuple:
                end = run.dest + run.length
                if end > max_end:
                    max_end = end
                prefix_max_ends.append(max_end)
        self.runs = run_tuple
        self.dests = dests
        self.prefix_max_ends = tuple(prefix_max_ends)
        self.monotonic_dest = monotonic

    def __len__(self) -> int:
        return len(self.runs)

    @overload
    def __getitem__(self, index: int) -> SampleRun: ...

    @overload
    def __getitem__(self, index: slice) -> tuple[SampleRun, ...]: ...

    def __getitem__(self, index: int | slice) -> SampleRun | tuple[SampleRun, ...]:
        return self.runs[index]

    def overlapping(self, first: int, end: int) -> tuple[SampleRun, ...]:
        """Return the sub-slice of runs that may intersect timeline samples ``[first, end)``."""
        if not self.runs or end <= first:
            return ()
        if not self.monotonic_dest:
            return self.runs
        lo = bisect_right(self.prefix_max_ends, first)
        hi = bisect_left(self.dests, end)
        return self.runs[lo:hi] if lo < hi else ()


def _read_run_into(run: SampleRun, first: int, out: np.ndarray, sample_rate: int) -> None:
    k0, k1 = max(run.dest, first), min(run.dest + run.length, first + out.size)
    if k1 <= k0:
        return
    if run.media is None:
        raise FileNotFoundError("a lane plays a recording that cannot be named")
    media = run.media
    reader = frozen_reader(("lane_window.reader", media), lambda: MonoWindowReader(media))
    start_sec = (run.first + (k0 - run.dest) / run.scale) / sample_rate
    duration_sec = (k1 - k0) / run.scale / sample_rate
    chunk = (
        load_mono_window(
            media,
            start_sec=start_sec,
            duration_sec=duration_sec,
            sample_rate=sample_rate,
            antialias=True,
        )
        if reader is None
        else load_mono_window(
            media,
            start_sec=start_sec,
            duration_sec=duration_sec,
            sample_rate=sample_rate,
            antialias=True,
            reader=reader,
        )
    )
    if run.scale != 1:
        chunk = stretch(chunk, k1 - k0)
    at = k0 - first
    out[at : at + chunk.size] += chunk[: out.size - at]


def read_samples(runs: Sequence[SampleRun], first: int, size: int, sample_rate: int) -> np.ndarray:
    """The ``size`` mono samples from timeline sample ``first`` that ``runs`` play, summed.

    Where nothing plays the window is silence. Raises when a run under the window cannot
    be named or read.
    """
    out = np.zeros(max(0, size), dtype=np.float32)
    if out.size == 0 or not runs:
        return out
    candidates = (
        runs.overlapping(first, first + out.size) if isinstance(runs, _SampleRunTable) else runs
    )
    for run in candidates:
        _read_run_into(run, first, out, sample_rate)
    return out


def _sample_runs(
    placements: Sequence[Placement], open_end: float | None, sample_rate: int
) -> list[SampleRun]:
    """The samples each placement plays; one with no end of its own is read up to ``open_end``."""
    cells = lay_out(
        [
            Piece(
                p.src_start,
                p.src_end if open_end is None else p.src_start + max(0.0, open_end - p.tl_start),
                p.tl_start,
                p.tl_end,
                p.scale,
            )
            for p in placements
        ],
        sample_rate,
    )
    return [
        SampleRun(p.media, cell.dest, cell.first, cell.count, cell.scale)
        for p, cell in zip(placements, cells, strict=True)
    ]


def _build_sample_run_table(
    project: EpisodeProject, track: Track, open_end: float | None, sample_rate: int
) -> _SampleRunTable:
    placements = [placement for _, placement in lane_clip_placements(project, track)]
    # Only an un-clipped lane has a placement with no end, and it is that lane's only one.
    actual_open_end = open_end if placements and math.isinf(placements[-1].tl_end) else None
    return _SampleRunTable(_sample_runs(placements, actual_open_end, sample_rate))


def lane_window(
    project: EpisodeProject, track: Track, lo: float, hi: float, sample_rate: int
) -> np.ndarray:
    """What ``track``'s lane plays over session ``[lo, hi)``, as mono samples at ``sample_rate``.

    Each clip's recording is read at the samples that back it (``engines.sample_grid``) and
    laid where they play; where the lane plays nothing the window is silence. Raises when a
    recording under the window cannot be named or read.
    """
    track_clips = _track_sorted_clips(project, track.id)
    open_end = (
        hi if not track_clips and not track.timeline_empty and track.media is not None else None
    )
    runs = frozen(
        ("lane_sample_runs", id(project), track.id, sample_rate, open_end),
        lambda: _build_sample_run_table(project, track, open_end, sample_rate),
        keep=project,
    )
    return read_samples(runs, round(lo * sample_rate), round((hi - lo) * sample_rate), sample_rate)
