"""Dialogue clip facts: align units, the reference track, manifest locks and timeline shifts."""

from __future__ import annotations

from podcast_mcp.edits import align_lag_steps
from podcast_mcp.edits.align_plan import ClipAlignPlan, guessed
from podcast_mcp.edits.align_speech import transcript_for_clip
from podcast_mcp.engines.alignment_key import (
    ingest_alignment_entry,
    ingest_alignment_key,
    speaker_key_unique,
)
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.off_record import RECORD_SOURCE_ID
from podcast_mcp.engines.session_timeline import shift_at
from podcast_mcp.engines.transcript_align import WordToken
from podcast_mcp.models import Clip, EpisodeProject, SpeakerIngestAlignment, Track, TrackRole

DURATION_EPS_SEC = 0.05  # same_length only when durations match within probe noise
MIN_OVERLAP_SEC = 1e-3  # clips that meet at a cut overlap by a rounding


def resolve_align_bound_sec(
    configured: float | None,
    *,
    durations: list[float],
    fallback: float = 120.0,
) -> float:
    """Search bound: ``<=0`` or None → longest dialogue duration."""
    if configured is not None and float(configured) > 0:
        return float(configured)
    positive = [float(d) for d in durations if d is not None and float(d) > 0]
    return max(positive) if positive else fallback


def durations_match(
    a: float | None,
    b: float | None,
    *,
    eps: float = DURATION_EPS_SEC,
) -> bool:
    """True when file lengths match within probe noise (near-exact)."""
    if a is None or b is None:
        return False
    return abs(float(a) - float(b)) <= eps


def _is_host(track: Track) -> bool:
    return "host" in ((track.label or "").lower(), (track.speaker or "").lower())


def pick_reference_track(tracks: list[Track]) -> Track:
    for t in tracks:
        if _is_host(t):
            return t
    with_dur = [(t, float(t.media.duration_sec or 0.0) if t.media else 0.0) for t in tracks]
    with_dur.sort(key=lambda x: x[1], reverse=True)
    return with_dur[0][0]


def reference_for(tracks: list[Track], reference_id: str | None) -> Track:
    """The named track, else :func:`pick_reference_track`."""
    return next((t for t in tracks if t.id == reference_id), None) or pick_reference_track(tracks)


def _equal_duration_units(
    project: EpisodeProject, units: list[tuple[Track, Clip, list[WordToken], float]]
) -> tuple[list[str], float] | None:
    """Tracks whose files share one length, whatever the record room added to them since."""
    own = {i: project.equivalent_source_ids(i, None) for i in {unit[0].id for unit in units}}
    plays_own = {t.id for t, clip, _tok, _d in units if clip.source_id in own[t.id]}
    units = [
        (track, clip, tokens, length)
        for track, clip, tokens, length in units
        if track.id not in plays_own
        or clip.source_id in own[track.id]
        or not RECORD_SOURCE_ID.match(clip.source_id or "")
    ]
    track_ids = sorted({t.id for t, _c, _tok, _d in units})
    if len(track_ids) < 2:
        return None
    durs = [d for _t, _c, _tok, d in units]
    if not all(durations_match(durs[0], d) for d in durs[1:]):
        return None
    return track_ids, durs[0]


def ingest_alignment_meta_key(
    project: EpisodeProject, track: Track, clip: Clip, *, multi_clip: bool
) -> str:
    """Key ingest and align write: per clip for a multi-clip track or a shared speaker label."""
    per_clip = multi_clip or not speaker_key_unique(project, track)
    return ingest_alignment_key(track, clip, per_clip=per_clip)


def _manifest_pinned(project: EpisodeProject, track: Track, clip: Clip) -> bool:
    """True when ingest pinned this clip's offset (its own key, else a unique speaker key)."""
    entry = ingest_alignment_entry(project, track, clip)
    return entry is not None and entry.align_method == "manual"


def fixed_reference(project: EpisodeProject, track: Track, *, realign: bool) -> bool:
    """Whether ``track``, once the reference, stays it even when it drifts or steps.

    A Host does. So does a lane the ingest manifest pins: it cannot follow another reference.
    """
    if _is_host(track):
        return True
    clips = clips_for_track(project, track.id)
    return not realign and any(_manifest_pinned(project, track, clip) for clip in clips)


def _lock_plan(
    project: EpisodeProject,
    track: Track,
    clip: Clip,
    *,
    same_len: bool,
    pre_aligned: bool,
    ref_clips: list[Clip],
    realign: bool,
) -> ClipAlignPlan | None:
    """Lock for a pinned clip, a room recording or an equal-duration set (None → score).

    ``realign`` lifts every lock but one: the scorer compares with one reference file, so
    beside several files of a room session it can't tell more than the session's clock.
    """
    together = recorded_together(clip, ref_clips)
    if realign:
        several = len({ref.source_id for ref in ref_clips}) > 1
        return room_place_plan(project, track, clip, ref_clips) if together and several else None
    if _manifest_pinned(project, track, clip):
        return ClipAlignPlan(
            track_id=track.id,
            clip_id=clip.id,
            offset_sec=_base_shift(clip) - _reference_shift_at(clip, ref_clips),
            method="manual",
            detail=(
                "ingest manifest offset pinned (session_offset_sec); "
                "locked - set align.realign to re-align"
            ),
            same_length_prior=same_len,
        )
    if together and (in_place := room_place_plan(project, track, clip, ref_clips)):
        return in_place
    if same_len and pre_aligned:
        return ClipAlignPlan(
            track_id=track.id,
            clip_id=clip.id,
            offset_sec=0.0,
            method="hold",
            detail=(
                "every dialogue stem has the same file duration (likely pre-aligned); "
                "locked at identity - set align.realign to re-align"
            ),
            same_length_prior=True,
        )
    return None


def room_place_plan(
    project: EpisodeProject, track: Track, clip: Clip, ref_clips: list[Clip]
) -> ClipAlignPlan | None:
    """Keep *clip* where the record room, or whoever put it beside a room recording, put it.

    None when neither it nor the reference beside it comes from the room, or when an earlier
    run already went by words and pauses. Those tell less than the session's clock, and they
    compare one file with another: someone who came in late, or whose file starts anew after
    a dropout, starts at zero in each. Bleed still corrects the last milliseconds.
    """
    beside = beside_reference(clip, ref_clips)[0] or next(iter(_same_kind(clip, ref_clips)), None)
    if beside is None or (_room_session(clip) is None and _room_session(beside) is None):
        return None
    entry = ingest_alignment_entry(project, track, clip)
    if entry is not None and guessed(entry.align_method) and _at_shift(clip, entry):
        return None
    place = _base_shift(clip) - _reference_shift_at(clip, ref_clips)
    return ClipAlignPlan(
        track_id=track.id,
        clip_id=clip.id,
        offset_sec=place,
        method="hold",
        detail="recorded in the record room; locked where the session clock put it",
        room_offset_sec=place,
    )


def _at_shift(clip: Clip, entry: SpeakerIngestAlignment) -> bool:
    return abs(_base_shift(clip) - entry.source_to_timeline_shift_sec) <= DURATION_EPS_SEC


def recorded_together(clip: Clip, ref_clips: list[Clip]) -> bool:
    """Whether the reference has a file of the same room session, so one clock placed both."""
    session = _room_session(clip)
    return session is not None and any(_room_session(ref) == session for ref in ref_clips)


def _room_session(clip: Clip) -> str | None:
    found = RECORD_SOURCE_ID.match(clip.source_id or "")
    return found.group(1) if found else None


def _base_shift(clip: Clip) -> float:
    """Timeline-minus-source shift at the clip's first source second (its only one when untimed)."""
    return shift_at(clip, clip.source_start)


def _unstepped(clip: Clip) -> bool:
    """The clip carries no latency steps (it may carry a drift rate)."""
    return clip.timing is None or not clip.timing.steps


def _played_shift(clip: Clip) -> float:
    """The shift a bleed measurement sees: the clip's base shift, or its pieces' mean when timed."""
    return _base_shift(clip) if clip.timing is None else align_lag_steps.lane_shift([clip])


def _reference_shift(ref_clips: list[Clip]) -> float:
    """Timeline-minus-source shift of the first reference clip (ingest lead-in)."""
    return _base_shift(ref_clips[0]) if ref_clips else 0.0


def beside_reference(clip: Clip, ref_clips: list[Clip]) -> tuple[Clip | None, float]:
    """The reference clip that plays longest at the same time as *clip*, and how long all do."""
    best: Clip | None = None
    best_overlap = total = 0.0
    for ref in _same_kind(clip, ref_clips):
        overlap = min(ref.timeline_end, clip.timeline_end) - max(
            ref.timeline_start, clip.timeline_start
        )
        if overlap > MIN_OVERLAP_SEC:
            total += overlap
            if overlap > best_overlap:
                best, best_overlap = ref, overlap
    return best, total


def _same_kind(clip: Clip, ref_clips: list[Clip]) -> list[Clip]:
    """The reference's own recording for a clip of a track's own: a pickup has another clock."""
    return [ref for ref in ref_clips if ref.source_id == clip.source_id] or ref_clips


def _reference_shift_at(clip: Clip, ref_clips: list[Clip]) -> float:
    """Shift of the reference clip overlapping ``clip`` most on the timeline, else the first."""
    best, _overlap = beside_reference(clip, ref_clips)
    return _base_shift(best) if best else _reference_shift(_same_kind(clip, ref_clips))


def _co_timed(clip: Clip, ref_clips: list[Clip]) -> bool:
    """True when the reference clip ``clip`` overlaps most shares its source-to-timeline shift."""
    if not ref_clips:
        return False
    return abs(_base_shift(clip) - _reference_shift_at(clip, ref_clips)) < 1e-6


def dialogue_align_units(
    project: EpisodeProject,
) -> list[tuple[Track, Clip, list[WordToken], float]]:
    """(track, clip, tokens, duration) for each dialogue clip that has media."""
    units: list[tuple[Track, Clip, list[WordToken], float]] = []
    for track in project.tracks:
        if track.role != TrackRole.DIALOGUE:
            continue
        clips = [c for c in project.clips if c.track_id == track.id]
        if not clips and track.media and not track.timeline_empty:
            dur = float(track.media.duration_sec or 0.0)
            clips = [
                Clip(
                    id=f"clip_{track.id}",
                    track_id=track.id,
                    source_start=0.0,
                    source_end=dur,
                    timeline_start=0.0,
                )
            ]
        for clip in clips:
            tokens = transcript_for_clip(project, track.id, clip.source_id)
            file_dur: float | None = None
            if clip.source_id:
                src = project.source_by_id(clip.source_id)
                if src and src.duration_sec is not None:
                    file_dur = float(src.duration_sec)
            if file_dur is None and track.media and track.media.duration_sec is not None:
                file_dur = float(track.media.duration_sec)
            if file_dur is None:
                file_dur = float(clip.source_end - clip.source_start)
            units.append((track, clip, tokens, file_dur))
    return units


def _linear_view(clip: Clip) -> Clip:
    """The clip's timeline window as one linear range of source: no timing, same start and length."""
    if clip.timing is None:
        return clip
    window = clip.timeline_end - clip.timeline_start
    return clip.model_copy(update={"timing": None, "source_end": clip.source_start + window})
