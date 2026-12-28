"""Source-time 60 s grid piece partitioning and timeline/source projection helpers (VID-11)."""

from __future__ import annotations

import itertools
import math
from bisect import bisect_left, bisect_right
from fractions import Fraction

from podcast_mcp.engines import video_export_presets as _vp
from podcast_mcp.engines.camera_frame import CameraSpan
from podcast_mcp.engines.off_record import spoken_transcripts
from podcast_mcp.engines.session_timeline import SessionTimeline, SourceSec
from podcast_mcp.models import EpisodeProject

_PIECE_EPS = 1e-9


def camera_lead_track_id(project: EpisodeProject, camera_id: str | None = None) -> str:
    """Resolve the dialogue track id driving timeline-to-source mapping for *camera_id*."""
    clip_tracks = {clip.track_id for clip in project.timeline.clips}
    if camera_id is not None:
        cam = next((c for c in project.timeline.cameras if c.id == camera_id), None)
        if (
            cam is not None
            and cam.follows_track_id
            and (cam.follows_track_id in clip_tracks or not clip_tracks)
        ):
            return cam.follows_track_id
    for cam in project.timeline.cameras:
        if cam.follows_track_id and cam.follows_track_id in clip_tracks:
            return cam.follows_track_id
    return next((c.track_id for c in project.timeline.clips), "")


def _add_subdivided_gaps(
    cuts: set[float],
    a: float,
    b: float,
    chunk_duration_sec: float,
) -> None:
    pos = a
    while b - pos > chunk_duration_sec + _PIECE_EPS:
        nxt = min(b, pos + chunk_duration_sec)
        if nxt > pos + _PIECE_EPS and nxt < b - _PIECE_EPS:
            cuts.add(round(nxt, 9))
        pos = nxt


def _add_source_grid_crossings(
    cuts: set[float],
    tl_a: float,
    tl_b: float,
    src_a: float,
    src_b: float,
    scale: float,
    chunk_duration_sec: float,
) -> None:
    if scale <= _PIECE_EPS or src_b <= src_a + _PIECE_EPS:
        _add_subdivided_gaps(cuts, tl_a, tl_b, chunk_duration_sec)
        return
    first_k = math.floor((src_a + _PIECE_EPS) / chunk_duration_sec) + 1
    last_k = math.ceil((src_b - _PIECE_EPS) / chunk_duration_sec) - 1
    prev_tl = tl_a
    for k in range(max(1, first_k), last_k + 1):
        tl_pt = tl_a + (k * chunk_duration_sec - src_a) * scale
        if tl_a + _PIECE_EPS < tl_pt < tl_b - _PIECE_EPS:
            rounded = round(tl_pt, 9)
            _add_subdivided_gaps(cuts, prev_tl, rounded, chunk_duration_sec)
            cuts.add(rounded)
            prev_tl = rounded
    _add_subdivided_gaps(cuts, prev_tl, tl_b, chunk_duration_sec)


def _source_block(sec: float, chunk_duration_sec: float) -> int:
    return math.floor(max(0.0, sec) / chunk_duration_sec)


def _collect_track_piece_cuts(
    timeline: SessionTimeline,
    track_id: str,
    duration_sec: float,
    chunk_duration_sec: float,
) -> set[float]:
    cuts = {0.0, round(duration_sec, 9)}
    spans = sorted(
        (
            sp
            for sp in timeline.lane_clip_spans(track_id)
            if float(sp.timeline_end) > _PIECE_EPS
            and float(sp.timeline_start) < duration_sec - _PIECE_EPS
        ),
        key=lambda sp: (float(sp.timeline_start), float(sp.timeline_end)),
    )
    cursor = 0.0
    prev_src_end: float | None = None
    for sp in spans:
        tl_a = max(0.0, float(sp.timeline_start))
        tl_b = min(duration_sec, float(sp.timeline_end))
        if tl_b <= tl_a + _PIECE_EPS:
            continue
        if tl_a > cursor + _PIECE_EPS:
            _add_subdivided_gaps(cuts, cursor, tl_a, chunk_duration_sec)
            if prev_src_end is not None and (
                _source_block(prev_src_end - _PIECE_EPS, chunk_duration_sec)
                != _source_block(float(sp.source_start) + _PIECE_EPS, chunk_duration_sec)
                or float(sp.source_start) < prev_src_end - _PIECE_EPS
            ):
                cuts.add(round(tl_a, 9))
        elif (
            prev_src_end is not None
            and (
                _source_block(prev_src_end - _PIECE_EPS, chunk_duration_sec)
                != _source_block(float(sp.source_start) + _PIECE_EPS, chunk_duration_sec)
                or float(sp.source_start) < prev_src_end - _PIECE_EPS
            )
            and _PIECE_EPS < tl_a < duration_sec - _PIECE_EPS
        ):
            cuts.add(round(tl_a, 9))
        trim_in = max(0.0, tl_a - float(sp.timeline_start)) / sp.clip.time_scale
        trim_out = max(0.0, float(sp.timeline_end) - tl_b) / sp.clip.time_scale
        src_a = float(sp.source_start) + trim_in
        src_b = float(sp.source_end) - trim_out
        _add_source_grid_crossings(
            cuts, tl_a, tl_b, src_a, src_b, sp.clip.time_scale, chunk_duration_sec
        )
        cursor = max(cursor, tl_b)
        prev_src_end = src_b
    if cursor < duration_sec - _PIECE_EPS:
        _add_subdivided_gaps(cuts, cursor, duration_sec, chunk_duration_sec)
    return cuts


def _collect_camera_piece_cuts(
    timeline: SessionTimeline,
    camera_id: str,
    duration_sec: float,
    chunk_duration_sec: float,
) -> set[float]:
    cuts = {0.0, round(duration_sec, 9)}
    spans = timeline.camera_spans(camera_id, 0.0, duration_sec)
    if not spans:
        _add_subdivided_gaps(cuts, 0.0, duration_sec, chunk_duration_sec)
        return cuts
    cursor = 0.0
    for sp in spans:
        tl_a = max(cursor, float(sp.timeline_start))
        tl_b = min(duration_sec, float(sp.timeline_end))
        if tl_b <= tl_a + _PIECE_EPS:
            continue
        if tl_a > cursor + _PIECE_EPS:
            _add_subdivided_gaps(cuts, cursor, tl_a, chunk_duration_sec)
        if isinstance(sp, CameraSpan) and sp.how != "hold" and sp.scale > _PIECE_EPS:
            src_a = float(sp.pts_at(tl_a))
            src_b = float(sp.pts_at(tl_b))
            _add_source_grid_crossings(
                cuts, tl_a, tl_b, src_a, src_b, 1.0 / sp.scale, chunk_duration_sec
            )
        else:
            _add_subdivided_gaps(cuts, tl_a, tl_b, chunk_duration_sec)
        cursor = max(cursor, tl_b)
    if cursor < duration_sec - _PIECE_EPS:
        _add_subdivided_gaps(cuts, cursor, duration_sec, chunk_duration_sec)
    return cuts


def partition_export_pieces(
    project: EpisodeProject,
    duration_sec: float,
    fps: _vp.FrameRate,
    *,
    chunk_duration_sec: float = _vp.DEFAULT_CHUNK_DURATION_SEC,
) -> tuple[tuple[int, float, float, int], ...]:
    """Partition ``[0.0, duration_sec)`` on a fixed source-time grid of about 60 s."""
    if duration_sec <= _PIECE_EPS or not project.timeline.cameras:
        return ()
    # A grid step is a whole number of frames, so a cut leaves the later pieces' lengths alone.
    step = max(1, round(Fraction(str(chunk_duration_sec)) * fps.fraction))
    chunk_duration_sec = float(step / fps.fraction)
    lead_track = camera_lead_track_id(project)
    timeline = SessionTimeline(project)
    if lead_track and timeline.lane_clip_spans(lead_track):
        cuts = _collect_track_piece_cuts(timeline, lead_track, duration_sec, chunk_duration_sec)
    else:
        cuts = _collect_camera_piece_cuts(
            timeline, project.timeline.cameras[0].id, duration_sec, chunk_duration_sec
        )
    bounded = sorted(cuts)
    enforced = set(bounded)
    for a, b in itertools.pairwise(bounded):
        if b - a > chunk_duration_sec + _PIECE_EPS:
            _add_subdivided_gaps(enforced, a, b, chunk_duration_sec)
    # Round where each piece starts, not how long it is, or the rounding adds up over an episode.
    # Of two joins on one frame the later wins, so a piece too short to show joins the one before.
    joins = {round(Fraction(str(at)) * fps.fraction): at for at in sorted(enforced)}
    joins[0] = 0.0
    if len(joins) == 1:
        return ((0, 0.0, duration_sec, 1),)
    return tuple(
        (index, start, end, last - first)
        for index, ((first, start), (last, end)) in enumerate(itertools.pairwise(joins.items()))
    )


def shot_source_or_gap_windows(
    project: EpisodeProject,
    timeline: SessionTimeline,
    camera_id: str,
    tl_start: float,
    tl_end: float,
    piece_start: float,
) -> tuple[tuple[float, float, bool], ...]:
    """Map ``[tl_start, tl_end)`` to ``(start, end, is_gap)`` source or piece-relative windows."""
    track_id = camera_lead_track_id(project, camera_id)
    if not track_id:
        return ((round(tl_start, 6), round(tl_end, 6), False),)
    all_spans = timeline.lane_clip_spans(track_id)
    if not all_spans:
        return ((round(tl_start, 6), round(tl_end, 6), False),)
    spans = sorted(
        (
            sp
            for sp in all_spans
            if float(sp.timeline_end) > tl_start + _PIECE_EPS
            and float(sp.timeline_start) < tl_end - _PIECE_EPS
        ),
        key=lambda sp: (float(sp.timeline_start), float(sp.timeline_end)),
    )
    out: list[tuple[float, float, bool]] = []
    cursor = tl_start
    for sp in spans:
        tl_a = max(cursor, float(sp.timeline_start))
        tl_b = min(tl_end, float(sp.timeline_end))
        if tl_b <= tl_a + _PIECE_EPS:
            continue
        if tl_a > cursor + _PIECE_EPS:
            out.append((round(cursor - piece_start, 6), round(tl_a - piece_start, 6), True))
        trim_in = max(0.0, tl_a - float(sp.timeline_start)) / sp.clip.time_scale
        trim_out = max(0.0, float(sp.timeline_end) - tl_b) / sp.clip.time_scale
        src_a = float(sp.source_start) + trim_in
        src_b = float(sp.source_end) - trim_out
        out.append((round(src_a, 6), round(src_b, 6), False))
        cursor = tl_b
    if cursor < tl_end - _PIECE_EPS:
        out.append((round(cursor - piece_start, 6), round(tl_end - piece_start, 6), True))
    return tuple(out)


class CaptionWords:
    """The words that captions can show, with their timeline seconds.

    A long show has about 120 pieces and 20,000 words, so an export maps the words once
    and each piece takes its own.
    """

    def __init__(self, timeline: SessionTimeline, project: EpisodeProject) -> None:
        rows: list[tuple[float, float, str, str]] = []
        for track in spoken_transcripts(project):
            active = [w for w in track.words if not w.suppressed and not w.ignored]
            if not active:
                continue
            mapped = timeline.map_source_spans(
                track.track_id,
                [(SourceSec(w.start), SourceSec(w.end)) for w in active],
            )
            for word, intervals in zip(active, mapped, strict=True):
                rows.extend((float(a), float(b), track.track_id, word.text) for a, b in intervals)
        rows.sort()
        self._rows = rows
        self._starts = [row[0] for row in rows]
        # Words of several tracks overlap, so the ends alone are not in order.
        self._ends_so_far = list(itertools.accumulate((row[1] for row in rows), max))

    def in_piece(self, piece_start: float, piece_end: float) -> list[tuple[str, float, float, str]]:
        """Sorted ``(track_id, start, end, text)`` rows within ``[0.0, piece_end - piece_start]``."""
        first = bisect_right(self._ends_so_far, piece_start + _PIECE_EPS)
        stop = bisect_left(self._starts, piece_end - _PIECE_EPS)
        dur = piece_end - piece_start
        out: list[tuple[str, float, float, str]] = []
        for tl_a, tl_b, track_id, text in self._rows[first:stop]:
            if tl_b > piece_start + _PIECE_EPS:
                rel_a = round(max(0.0, tl_a - piece_start), 6)
                rel_b = round(min(dur, tl_b - piece_start), 6)
                if rel_b > rel_a + _PIECE_EPS:
                    out.append((track_id, rel_a, rel_b, text))
        return sorted(out)
