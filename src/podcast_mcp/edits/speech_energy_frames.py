"""Sample-grid removal cells, owned-frame extraction helpers, and room-vs-voice framing."""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Literal, NamedTuple, TypeVar

import numpy as np

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.join_speech import JoinSpeechConfig
from podcast_mcp.edits.voiced_runs import (
    HOP_SEC,
    PROBE_SEC,
    carries_quiet_speech_pitch,
    carries_speech_pitch,
)
from podcast_mcp.engines.clips_ops import (
    clip_clear_of_range,
    clips_for_track,
    remove_timeline_range_from_clips,
)
from podcast_mcp.engines.lane_window import (
    Placement,
    SampleRun,
    lane_clip_placements,
)
from podcast_mcp.engines.level_profile import (
    LEVEL_FRAME_SEC,
    VOICE_FLOOR_OVER_ROOM_DB,
    LevelProfile,
    room_floor_db,
    speech_level_db,
)
from podcast_mcp.engines.pcm_cache import RMS_SAMPLE_RATE, TrackRmsCache, TrackRmsCacheSet
from podcast_mcp.engines.sample_grid import Piece, PieceCells, lay_out
from podcast_mcp.models import Clip, EpisodeProject, Track
from podcast_mcp.util.batch_scope import frozen
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, bool_runs, percentile_linear
from podcast_mcp.util.intervals import (
    HalfOpenIntervalIndex,
    intersect_intervals,
    merge_intervals,
    subtract_intervals,
)

# The lower quartile of the peer's own windows is its room: a quiet room dips now and then, and
# a sound that fills a minority of its own frames does not move the reference up with it.
_OWN_ROOM_PERCENTILE = 25.0

# A ringing room falls at least this fast, frame to frame (0.3 dB over a 10 ms frame, a decay
# time near 2 s); a remark or a steady sound that follows the owner's word falls slower.
_TAIL_DECAY_PER_FRAME = 10 ** (-0.03)

# Three pitch probes (``PROBE_SEC`` long, a ``HOP_SEC`` apart) need this many level frames; a run
# under it holds no pitch for the pitch test to read.
_PITCH_READABLE_FRAMES = round((PROBE_SEC + 2 * HOP_SEC) / LEVEL_FRAME_SEC)

# 1 us safety pad around ``clip_clear_of_range``'s 1e-9 edge tolerance so float64
# piece-vs-clip rounding never misses a boundary piece in the HalfOpenIntervalIndex.
_CLEAR_INDEX_PAD_SEC = 1e-6

_T = TypeVar("_T")


def peer_cache_entry(
    kind: str,
    project: EpisodeProject,
    caches: TrackRmsCacheSet | None,
    extra: Hashable,
    make: Callable[[], _T],
) -> _T:
    """Memoize a read-only peer voice lookup within the active ``frozen_state``."""
    return frozen(
        ("speech_energy", kind, id(project), id(caches), extra),
        make,
        keep=(project, caches),
    )


def track_timeline_extent(project: EpisodeProject, track_id: str) -> float | None:
    """Latest timeline end of ``track_id``'s clips, or its media duration when unclipped."""

    def _build() -> float | None:
        track = project.track_by_id(track_id)
        return max(
            (clip.timeline_end for clip in clips_for_track(project, track_id)),
            default=track.media.duration_sec if track and track.media else None,
        )

    return frozen(("speech_energy", "extent", id(project), track_id), _build, keep=project)


@dataclass(frozen=True)
class _RemovedCells:
    """The peer's samples a removal deletes, as cells of its reader's sample grid."""

    rate: int
    offset: float
    origin: int
    sole: list[tuple[int, int]]
    """Removed cells only removed audio plays in."""
    shared: list[tuple[int, int]]
    """Removed cells a retained recording plays in as well."""
    runs: list[SampleRun]
    """The removed audio itself, one run per recording piece."""

    def seconds(self, cell: int) -> float:
        return self.offset + (cell - self.origin) / self.rate

    def spans(self, cells: list[tuple[int, int]]) -> list[tuple[float, float]]:
        return [(self.seconds(a), self.seconds(b)) for a, b in cells]

    def removed_audio(
        self,
        project: EpisodeProject,
        peer_track_id: str,
        caches: TrackRmsCacheSet | None,
        *,
        read_samples_fn: Callable[[Sequence[SampleRun], int, int, int], np.ndarray],
        profile_fn: Callable[[EpisodeProject, str, TrackRmsCacheSet | None], LevelProfile],
    ) -> TrackRmsCacheSet:
        """``caches`` with the peer's lane replaced by only the audio the removal deletes.

        The lane keeps the peer's own level profile: the removed audio is read against
        the whole recording's levels, not its own.
        """
        first = min(a for a, _ in self.shared)
        last = max(b for _, b in self.shared)
        only = TrackRmsCache(
            samples=read_samples_fn(self.runs, first, last - first, self.rate),
            sample_rate=self.rate,
            timeline_offset_sec=self.seconds(first),
            recording_profile=profile_fn(project, peer_track_id, caches),
        )
        return TrackRmsCacheSet(caches={**(caches.caches if caches else {}), peer_track_id: only})


def _as_cells(spans: list[tuple[float, float]]) -> list[tuple[int, int]]:
    return [(int(a), int(b)) for a, b in spans]


def _piece_clip(clip: Clip, placement: Placement) -> Clip:
    """``clip`` as the one step-free stretch ``placement`` plays; an untimed clip is its own."""
    if clip.timing is None:
        return clip
    return clip.model_copy(
        update={
            "source_start": placement.src_start,
            "source_end": placement.src_end,
            "timeline_start": placement.tl_start,
            "timing": clip.timing.drift_only(),
        }
    )


def _removal_pieces_and_cells(
    project: EpisodeProject,
    track: Track | None,
    pairs: Sequence[tuple[Clip, Placement]],
    rate: int,
    end: float,
    limit: float | None,
    all_finite: bool,
) -> tuple[
    list[Piece],
    list[PieceCells],
    HalfOpenIntervalIndex | None,
    HalfOpenIntervalIndex | None,
]:
    def _build() -> tuple[
        list[Piece],
        list[PieceCells],
        HalfOpenIntervalIndex | None,
        HalfOpenIntervalIndex | None,
    ]:
        if all_finite:
            built_pieces = [
                Piece(p.src_start, p.src_end, p.tl_start, p.tl_end, p.scale) for _, p in pairs
            ]
        else:
            fallback_end = end if limit is None else limit
            built_pieces = [
                Piece(p.src_start, p.src_end, p.tl_start, p.tl_end, p.scale)
                if math.isfinite(p.tl_end)
                else Piece.of(
                    clip.model_copy(
                        update={
                            "source_end": clip.source_start
                            + max(0.0, fallback_end - clip.timeline_start)
                        }
                    )
                )
                for clip, p in pairs
            ]
        built_cells = lay_out(built_pieces, rate)
        if track is not None and all_finite:
            piece_idx = HalfOpenIntervalIndex.build(
                (p.timeline_start, p.timeline_end) for p in built_pieces
            )
            cell_idx = HalfOpenIntervalIndex.build(
                (float(c.dest), float(c.stop)) for c in built_cells
            )
            return built_pieces, built_cells, piece_idx, cell_idx
        return built_pieces, built_cells, None, None

    if track is not None and all_finite:
        return frozen(
            ("lane_removal_pieces_cells", id(project), track.id, rate),
            _build,
            keep=project,
        )
    return _build()


def _collect_kept_cells(
    pieces: Sequence[Piece],
    cells: Sequence[PieceCells],
    clipped_kept: Mapping[int, list[tuple[int, int]]],
    cell_index: HalfOpenIntervalIndex | None,
    rate: int,
    in_lo: float,
    in_hi: float,
) -> list[tuple[float, float]]:
    kept_cells: list[tuple[float, float]] = []
    if cell_index is not None:
        for index, kept_list in clipped_kept.items():
            cell = cells[index]
            kept_cells.extend((cell.timeline_of(a), cell.timeline_of(b)) for a, b in kept_list)
        for index in cell_index.overlapping_ordinals(in_lo, in_hi):
            if index not in clipped_kept:
                piece, cell = pieces[index], cells[index]
                kept_cells.append(
                    (
                        cell.timeline_of(round(piece.source_start * rate)),
                        cell.timeline_of(round(piece.source_end * rate)),
                    )
                )
        return kept_cells
    for index, (piece, cell) in enumerate(zip(pieces, cells, strict=True)):
        if index in clipped_kept:
            kept_cells.extend(
                (cell.timeline_of(a), cell.timeline_of(b)) for a, b in clipped_kept[index]
            )
        elif cell.stop > in_lo and cell.dest < in_hi:
            kept_cells.append(
                (
                    cell.timeline_of(round(piece.source_start * rate)),
                    cell.timeline_of(round(piece.source_end * rate)),
                )
            )
    return kept_cells


def _removal_cells(
    project: EpisodeProject,
    peer_track_id: str,
    start: float,
    end: float,
    caches: TrackRmsCacheSet | None,
    *,
    removal_span: tuple[float, float] | None,
    defaults: EffectiveConfig,
    clip_clear_of_range_fn: Callable[[Clip, float, float], bool] = clip_clear_of_range,
) -> _RemovedCells:
    """The peer's samples a removal of ``removal_span`` deletes inside ``[start, end)``.

    The lane is laid out on the reader's sample grid (``engines.sample_grid``) and the
    removal is applied to each clip as the forward consumer applies it, so a sample is
    removed exactly when no remaining piece covers it. A cell can hold several recordings
    (an overlay); it is shared when one of them is retained.
    """
    track = project.track_by_id(peer_track_id)
    cache = caches.get(peer_track_id) if caches else None
    rate = cache.sample_rate if cache else RMS_SAMPLE_RATE
    offset = cache.timeline_offset_sec if cache else 0.0
    origin = round(offset * rate)
    removal_start, removal_end = removal_span if removal_span is not None else (start, end)
    if removal_end <= removal_start:
        return _RemovedCells(rate, offset, origin, [], [], [])
    pairs = lane_clip_placements(project, track) if track else []
    limit = track.media.duration_sec if track and track.media else None
    all_finite = all(math.isfinite(placement.tl_end) for _, placement in pairs)
    pieces, cells, piece_index, cell_index = _removal_pieces_and_cells(
        project, track, pairs, rate, end, limit, all_finite
    )
    gone_cells: list[tuple[float, float]] = []
    runs: list[SampleRun] = []
    clipped_kept: dict[int, list[tuple[int, int]]] = {}
    candidate_indices: Iterable[int] = (
        sorted(
            piece_index.overlapping_ordinals(
                removal_start - _CLEAR_INDEX_PAD_SEC,
                removal_end + _CLEAR_INDEX_PAD_SEC,
            )
        )
        if clip_clear_of_range_fn is clip_clear_of_range and piece_index is not None
        else range(len(pairs))
    )
    for index in candidate_indices:
        clip, placement = pairs[index]
        piece, cell = pieces[index], cells[index]
        if clip_clear_of_range_fn is clip_clear_of_range and (
            clip.timeline_end <= removal_start or clip.timeline_start >= removal_end
        ):
            continue
        piece_clip = (
            _piece_clip(clip, placement)
            if math.isfinite(placement.tl_end)
            else clip.model_copy(update={"source_end": piece.source_end})
        )
        if clip_clear_of_range_fn(piece_clip, removal_start, removal_end):
            continue
        bounds = [
            (removed_piece.source_start, removed_piece.source_end)
            for removed_piece in remove_timeline_range_from_clips(
                [piece_clip], removal_start, removal_end, defaults=defaults
            )
        ]
        kept = [(round(a * rate), round(b * rate)) for a, b in bounds]
        clipped_kept[index] = kept
        gone = subtract_intervals([(cell.first, cell.first + cell.source_count)], kept)
        on_timeline = [(cell.timeline_of(int(a)), cell.timeline_of(int(b))) for a, b in gone]
        gone_cells.extend(on_timeline)
        for (a, _), (t0, t1) in zip(gone, on_timeline, strict=True):
            runs.append(SampleRun(placement.media, t0, int(a), t1 - t0, cell.scale))
    window = (
        -math.inf if start == removal_start else round((start - offset) * rate) + origin,
        math.inf if end == removal_end else round((end - offset) * rate) + origin,
    )
    inside = intersect_intervals(merge_intervals(gone_cells), [window])
    if not inside:
        return _RemovedCells(rate, offset, origin, [], [], runs)
    kept_cells = _collect_kept_cells(
        pieces, cells, clipped_kept, cell_index, rate, inside[0][0], inside[-1][1]
    )
    shared = intersect_intervals(inside, kept_cells)
    sole = subtract_intervals(inside, shared)
    return _RemovedCells(rate, offset, origin, _as_cells(sole), _as_cells(shared), runs)


class _PeerFrames(NamedTuple):
    levels: np.ndarray
    own: np.ndarray
    pitchless: Callable[[], np.ndarray]
    """Which independent frames lie in a run that carries no speech pitch (read on demand)."""


def _pitchless_independent_runs(
    project: EpisodeProject,
    peer_track_id: str,
    start: float,
    end: float,
    own: np.ndarray,
    caches: TrackRmsCacheSet | None,
    *,
    defaults: EffectiveConfig,
    window_samples_fn: Callable[..., tuple[np.ndarray, int] | None],
) -> np.ndarray:
    pitchless = np.zeros(own.size, dtype=bool)
    read = window_samples_fn(project, peer_track_id, start, end, caches=caches, defaults=defaults)
    if read is None:
        return pitchless
    samples, rate = read
    frame = max(1, round(rate * LEVEL_FRAME_SEC))
    for first, last in bool_runs(own):
        segment = samples[first * frame : last * frame]
        if carries_speech_pitch(segment, rate, interior=True) is not False:
            continue
        if carries_quiet_speech_pitch(segment, rate, interior=True) is True:
            continue
        pitchless[first:last] = True
    return pitchless


def _without_bleed_tails(levels: np.ndarray, own: np.ndarray, dominated: np.ndarray) -> np.ndarray:
    """``own`` less the decaying tail of the owner's bleed that runs on past where it dominated.

    A room rings on after the owner's word: the peer's frames fall away from the bleed level
    toward the level the run settles at, and none of those frames is the peer's. A remark
    begins with a rise, so a run that starts right after a dominated frame is tail only while
    its level keeps falling at the pace of a ringing room (over a pitch-probe window, so one
    frame's flicker does not end it),
    stays under that bleed, and sits more than :data:`VOICE_FLOOR_OVER_ROOM_DB` over the run's
    own lower quartile. A steady sound that follows the owner's word does not fall, so it is not
    tail.
    """
    size = round(PROBE_SEC / LEVEL_FRAME_SEC)
    smooth = np.convolve(10 ** (levels / 10), np.ones(size) / size)[: levels.size]
    kept = own.copy()
    for first, last in bool_runs(own):
        if first == 0 or not dominated[first - 1]:
            continue
        settled: float | None = None
        for frame in range(first, last):
            if (
                levels[frame] > levels[first - 1]
                or smooth[frame] > smooth[frame - 1] * _TAIL_DECAY_PER_FRAME
            ):
                break
            if settled is None:
                settled = float(percentile_linear(levels[first:last], _OWN_ROOM_PERCENTILE))
            if levels[frame] <= settled + VOICE_FLOOR_OVER_ROOM_DB:
                break
            kept[frame] = False
    return kept


@dataclass(frozen=True, slots=True)
class _PeerSpanReader:
    """Reads owned peer frames and lane coverage masks across sibling spans."""

    project: EpisodeProject
    peer_track_id: str
    owner_track_ids: Collection[str]
    dominance_db: float
    caches: TrackRmsCacheSet | None
    coverage: list[tuple[float, float]]
    defaults: EffectiveConfig
    owned_frames_fn: Callable[..., _PeerFrames | None]

    def read(
        self,
        lo: float,
        hi: float,
        *,
        sealed: bool = False,
        source: TrackRmsCacheSet | None = None,
    ) -> _PeerSpan | None:
        if hi - lo < LEVEL_FRAME_SEC - 1e-9:
            return None
        active_source = self.caches if source is None else source
        evidence = self.owned_frames_fn(
            self.project,
            self.peer_track_id,
            lo,
            hi,
            owner_track_ids=self.owner_track_ids,
            dominance_db=self.dominance_db,
            caches=active_source,
            half_open=sealed,
            defaults=self.defaults,
        )
        if evidence is None:
            return None
        levels, own, pitchless = evidence
        cache = active_source.get(self.peer_track_id) if active_source else None
        reference = _frame_coverage_mask(self.coverage, lo, levels.size, cache, sealed=sealed)
        if lo + levels.size * LEVEL_FRAME_SEC < hi - 1e-9:
            tail = self.owned_frames_fn(
                self.project,
                self.peer_track_id,
                hi - LEVEL_FRAME_SEC,
                hi,
                owner_track_ids=self.owner_track_ids,
                dominance_db=self.dominance_db,
                caches=active_source,
                half_open=sealed,
                defaults=self.defaults,
            )
            if tail is None:
                return None
            levels = np.concatenate((levels, tail.levels))
            own = np.concatenate((own, tail.own))
            tail_mask = _frame_coverage_mask(
                self.coverage, hi - LEVEL_FRAME_SEC, tail.levels.size, cache, sealed=sealed
            )
            reference = np.concatenate((reference, tail_mask))
            pitchless = _chained(pitchless, tail.pitchless)
        return _PeerSpan(levels, own, reference, pitchless)


class _PeerSpan(NamedTuple):
    levels: np.ndarray
    own: np.ndarray
    reference: np.ndarray
    pitchless: Callable[[], np.ndarray]


def _chained(
    head: Callable[[], np.ndarray], tail: Callable[[], np.ndarray]
) -> Callable[[], np.ndarray]:
    return lambda: np.concatenate((head(), tail()))


def _run_windows(levels: np.ndarray, own: np.ndarray) -> list[tuple[tuple[int, int], np.ndarray]]:
    """Each run of the peer's own frames and the level of each pitch-probe window inside it.

    A window spans :data:`~podcast_mcp.edits.voiced_runs.PROBE_SEC`, long enough that a
    low-frequency hum does not flicker its level from frame to frame. Runs shorter than a
    window are left out.
    """
    size = round(PROBE_SEC / LEVEL_FRAME_SEC)
    runs = []
    for first, last in bool_runs(own):
        if last - first >= size:
            power = np.convolve(10 ** (levels[first:last] / 10), np.ones(size) / size, "valid")
            runs.append(((first, last), 10 * np.log10(power)))
    return runs


def _mean_level_db(levels: np.ndarray) -> float:
    return 10 * math.log10(float(np.mean(10 ** (levels / 10))))


def _run_reads(levels: np.ndarray, own: np.ndarray) -> np.ndarray:
    """The level of each pitch-probe window of the peer's own runs, and the mean level of each run
    too short to read a pitch from, which is read by its mean."""
    reads = [np.empty(0)]
    for first, last in bool_runs(own):
        if last - first < _PITCH_READABLE_FRAMES:
            reads.append(np.array([_mean_level_db(levels[first:last])]))
        else:
            reads.extend(
                windows for _, windows in _run_windows(levels[first:last], own[first:last])
            )
    return np.concatenate(reads)


def _independent_frames_are_room(block: _PeerSpan, references: Sequence[_PeerSpan]) -> bool:
    """Whether every frame of ``block`` that is the peer's own is quiet room, not speech.

    Called only where the room cannot be read from the peer's reference frames, because
    the owner's bleed fills them. The peer's own frames then show its room: a run of them
    that carries no speech pitch, and no window of which rises more than
    :data:`~podcast_mcp.edits.audio_cache.VOICE_FLOOR_OVER_ROOM_DB` over the lower quartile
    of the peer's own windows, is room. A run that carries pitch or rises above that quiet may
    be a remark and is not. A run too short for three pitch probes has no pitch to read: it is
    room where its mean power stays within that margin, so the stray frames between the owner's
    words do not hold the decision open (#1361).
    """
    reads = [_run_reads(part.levels, part.own) for part in references]
    if not any(read.size for read in reads):
        return False
    ceiling = (
        room_floor_db(np.concatenate(reads), percentile=_OWN_ROOM_PERCENTILE)
        + VOICE_FLOOR_OVER_ROOM_DB
    )
    pitchless = block.pitchless()
    room_like = np.zeros(block.own.size, dtype=bool)
    for first, last in bool_runs(block.own):
        if last - first < _PITCH_READABLE_FRAMES:
            room_like[first:last] = _mean_level_db(block.levels[first:last]) <= ceiling
            continue
        windows = _run_windows(block.levels[first:last], block.own[first:last])
        if bool(pitchless[first:last].all()) and all(w.max() <= ceiling for _, w in windows):
            room_like[first:last] = True
    return not bool((block.own & ~room_like).any())


def _sustained_reaches(levels: np.ndarray, own: np.ndarray, threshold: float) -> bool:
    """Whether the peer's own frames hold ``threshold`` for a pitch-probe window, not one frame.

    A room's level flickers frame to frame by an amount that grows with how low and steady
    its sound is, so a single frame over a margin read from the room's quiet is the room's
    own peak, not a voice. A run shorter than a window is read by its mean power.
    """
    judged = _run_windows(levels, own)
    if any(bool((windows >= threshold).any()) for _, windows in judged):
        return True
    windowed = {span for span, _ in judged}
    return any(
        _mean_level_db(levels[first:last]) >= threshold
        for first, last in bool_runs(own)
        if (first, last) not in windowed
    )


def _frame_coverage_mask(
    coverage: Sequence[tuple[float, float]],
    lo: float,
    size: int,
    cache: TrackRmsCache | None,
    *,
    sealed: bool,
) -> np.ndarray:
    """Boolean mask of frames inside ``coverage`` starting from ``lo``."""
    if cache:
        read_start = float(np.nextafter(lo, np.inf)) if sealed else lo
        lo = (
            cache.timeline_offset_sec
            + math.floor((read_start - cache.timeline_offset_sec) * cache.sample_rate)
            / cache.sample_rate
        )
    starts = lo + np.arange(size) * LEVEL_FRAME_SEC
    hi = lo + size * LEVEL_FRAME_SEC
    mask = np.zeros(size, dtype=bool)
    for left, right in coverage:
        if right <= lo or left >= hi:
            continue
        mask |= (starts >= left) & (starts + LEVEL_FRAME_SEC <= right)
    return mask


def _decision_blocks(
    decision_spans: Sequence[tuple[float, float]],
    *,
    admissible_span: tuple[float, float] | None,
) -> list[tuple[float, float]]:
    """Split ``decision_spans`` into <= 2 s read blocks bounded to ``LEVEL_FRAME_SEC``."""
    blocks: list[tuple[float, float]] = []
    for left, right in decision_spans:
        block_start = left
        while block_start < right - 1e-9:
            block_end = min(block_start + 2.0, right)
            read_start = (
                max(left, min(block_start, block_end - LEVEL_FRAME_SEC))
                if admissible_span is not None
                else min(block_start, block_end - LEVEL_FRAME_SEC)
            )
            blocks.append((read_start, block_end))
            block_start = block_end
    return blocks


@dataclass(frozen=True, slots=True)
class _BlockJudgeContext:
    """Nearby context and level config shared across blocks of a peer track window."""

    before: _PeerSpan | None
    after: _PeerSpan | None
    start: float
    end: float
    gain: float
    config: JoinSpeechConfig
    audible: float


def _judge_peer_block(
    ctx: _BlockJudgeContext,
    evidence: _PeerSpan,
    block_start: float,
    block_end: float,
) -> Literal["speak", "room", "unavailable"]:
    """Classify one block of peer-owned frames against its nearby voice/room references."""
    levels, own = evidence.levels, evidence.own
    if not bool(own.any()):
        return "room"
    nearby = (
        (ctx.before, ctx.after)
        if ctx.end - ctx.start <= 2.0
        else (ctx.before,)
        if block_start - ctx.start < ctx.end - block_end
        else (ctx.after,)
    )
    references = [evidence, *(part for part in nearby if part is not None)]
    upper = max(
        (
            speech + ctx.gain
            for local, mask, _, _ in references
            if (speech := speech_level_db(local[mask] - ctx.gain, min_live_sec=0.0)) is not None
        ),
        default=None,
    )
    room_parts = [local[mask] for local, _, mask, _ in references if bool(mask.any())]
    if upper is None or not room_parts:
        return "unavailable"
    room = room_floor_db(np.concatenate(room_parts))
    floor = max(upper - ctx.config.speech_dynamic_db, room + 6.0)
    if upper < room + 6.0:
        if room > upper and any(
            bool(((local > DIGITAL_SILENCE_DB + ctx.gain) & ~mask).any())
            for local, mask, _, _ in references
        ):
            return "room" if _independent_frames_are_room(evidence, references) else "speak"
        return "unavailable"
    if _sustained_reaches(levels, own, max(floor, ctx.audible)):
        return "speak"
    return "room"


def _validate_peer_query_spans(
    timeline_spans: Sequence[tuple[float, float]],
    admissible_spans: Sequence[tuple[float, float]] | None,
    removal_spans: Sequence[tuple[float, float]] | None,
) -> None:
    if admissible_spans is not None and (
        not admissible_spans
        or tuple(admissible_spans) != tuple(timeline_spans)
        or any(not math.isfinite(s) or not math.isfinite(e) or e <= s for s, e in admissible_spans)
    ):
        raise CodedValueError(
            "Peer detection support must match the exact positive query spans.",
            code="invalid_range",
        )
    if removal_spans is not None and (
        admissible_spans is None
        or not removal_spans
        or any(not math.isfinite(s) or not math.isfinite(e) or e <= s for s, e in removal_spans)
        or any(left[1] > right[0] for left, right in pairwise(removal_spans))
        or any(sum(a <= s and e <= b for a, b in removal_spans) != 1 for s, e in timeline_spans)
    ):
        raise CodedValueError(
            "Peer removal geometry must contain each sealed query in one ordered component.",
            code="invalid_range",
        )
