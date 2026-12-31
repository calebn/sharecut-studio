from __future__ import annotations

import itertools
from collections.abc import Iterable, Iterator, Sequence
from typing import Literal

from podcast_mcp.edits.program_remap import new_shot_ids
from podcast_mcp.edits.timeline_moves import TimelineMove, edited_spans, keep_for_history
from podcast_mcp.engines.camera_frame import (
    CONTINUITY_TOL_SEC,
    PAD_SOURCE_PREFIXES,
    CameraFrame,
    CameraSpan,
)
from podcast_mcp.engines.mix_silences import HeardWord, MixSilences
from podcast_mcp.engines.session_timeline import SessionTimeline, SourceSpanMapper
from podcast_mcp.engines.utterance_runs import (
    UTTERANCE_GAP_SEC,
    TranscriptWordRun,
    recording_span_mapper,
    transcript_word_runs,
)
from podcast_mcp.engines.video_director import redirect_window
from podcast_mcp.engines.video_director_types import (
    AudioSeam,
    CameraAngle,
    DirectorConfig,
    DirectorShot,
    SpeechTurn,
    TimeSpan,
)
from podcast_mcp.models import Director, EpisodeProject, Shot, TimelineComment
from podcast_mcp.models.video import Aspect, FrameBox
from podcast_mcp.util.intervals import merge_intervals
from podcast_mcp.util.timebase import SourceSec, TimelineSec
from podcast_mcp.util.tracks import dialogue_track_ids, mixed_dialogue_track_ids

ShotReason = Literal[
    "active_speaker",
    "cut_lead",
    "interjection_hold",
    "seam_cover",
    "monologue_cutaway",
    "hole_hold",
    "hole_fallback",
    "no_camera_slate",
    "manual_pin",
    "live_switch",
    "layout_override",
    "default_wide",
    "hold_primary",
]
LockedBy = Literal["pin", "reviewed", "comment"]

ENGINE_REASON: dict[str, ShotReason] = {
    "primary speaker": "active_speaker",
    "cut lead 120ms": "cut_lead",
    "seam cover": "seam_cover",
    "long shot cutaway": "monologue_cutaway",
    "hole hold <= 0.5s": "hole_hold",
    "hole fallback": "hole_fallback",
    "no synced camera media": "no_camera_slate",
    "default wide": "default_wide",
    "hold primary angle": "hold_primary",
}
_STORED_REASON: dict[str, str] = {code: literal for literal, code in ENGINE_REASON.items()}
_KEPT = "k:"
_EPS = 1e-6


def director_config(d: Director) -> DirectorConfig:
    return DirectorConfig(
        min_shot_sec=d.min_shot_sec,
        max_shot_sec=d.max_shot_sec,
        interjection_max_sec=d.interjection_sec,
        cut_lead_sec=d.lead_in_sec,
        window_sec=d.recut_window_sec,
    )


def duration_of(project: EpisodeProject) -> float:
    return max((c.timeline_end for c in project.clips), default=0.0)


def _comment_hits(comment: TimelineComment, shot: Shot) -> bool:
    if comment.timeline_spans:
        return any(r.start < shot.end and r.end > shot.start for r in comment.timeline_spans)
    end = comment.timeline_end
    if end is None or end <= comment.timeline_start:
        return shot.start <= comment.timeline_start < shot.end
    return comment.timeline_start < shot.end and end > shot.start


def comment_holds(project: EpisodeProject) -> dict[str, str]:
    open_comments = [c for c in project.review.comments if not c.resolved]
    out: dict[str, str] = {}
    for shot in project.timeline.program.shots:
        hit = next((c for c in open_comments if _comment_hits(c, shot)), None)
        if hit is not None:
            out[shot.id] = hit.id
    return out


def locks(project: EpisodeProject) -> dict[str, LockedBy]:
    held_by_comment = comment_holds(project)
    out: dict[str, LockedBy] = {}
    for shot in project.timeline.program.shots:
        if shot.source == "pinned":
            out[shot.id] = "pin"
        elif shot.reviewed:
            out[shot.id] = "reviewed"
        elif shot.id in held_by_comment:
            out[shot.id] = "comment"
    return out


def _cameras(
    timeline: SessionTimeline, project: EpisodeProject, lo: float, hi: float
) -> list[CameraAngle]:
    return [
        CameraAngle(
            cam.id,
            role="wide" if cam.wide else "speaker",
            follows_track_id=cam.follows_track_id,
            synced=True,
            priority=index,
            available_spans=tuple(
                TimeSpan(span.timeline_start, span.timeline_end)
                for span in timeline.camera_spans(cam, lo, hi)
                if isinstance(span, CameraSpan) and span.how != "hold"
            ),
        )
        for index, cam in enumerate(project.timeline.cameras)
    ]


def _turns(
    timeline: SessionTimeline, project: EpisodeProject, lo: float, hi: float
) -> list[SpeechTurn]:
    """Who is heard when: a word that the mix leaves silent puts nobody on screen."""
    mappers: dict[tuple[str, str | None], SourceSpanMapper] = {}
    silences = MixSilences(timeline)
    turns: list[SpeechTurn] = []
    for run in transcript_word_runs(project):
        key = (run.track_id, run.source_id)
        if key not in mappers:
            mappers[key] = recording_span_mapper(timeline, *key)
        a, b = SourceSec(run.words[0].start), SourceSec(run.words[-1].end)
        spans = [(x, y) for x, y in mappers[key](a, b) if y > lo and x < hi and y > x]
        turns.extend(
            SpeechTurn(run.track_id, start, end, first_word_sec=start)
            for start, end in _heard_spans(run, spans, mappers[key], silences)
            if end > lo and start < hi
        )
    turns.extend(_untranscribed_turns(timeline, project, lo, hi))
    return sorted(turns, key=lambda t: (t.start_sec, t.track_id))


def _heard_spans(
    run: TranscriptWordRun,
    spans: list[tuple[TimelineSec, TimelineSec]],
    mapper: SourceSpanMapper,
    silences: MixSilences,
) -> Sequence[tuple[float, float]]:
    """*spans*, where *run* plays, without its silent words. A short pause that leaves is no end."""
    if not spans or not (
        any(word.ignored for word in run.words)
        or any(silences.any_between(run.track_id, a, b) for a, b in spans)
    ):
        return spans
    heard = [
        (float(a), float(b))
        for word in run.words
        for a, b in mapper(SourceSec(word.start), SourceSec(word.end))
        if b > a and not silences.covers(run.track_id, HeardWord(word, a, b))
    ]
    return merge_intervals(heard, gap=UTTERANCE_GAP_SEC)


def _lane_clips(timeline: SessionTimeline, track_id: str) -> Iterator[tuple[float, float, bool]]:
    clips = sorted(
        (
            sp
            for sp in timeline.lane_clip_spans(track_id)
            if not (sp.clip.source_id or "").startswith(PAD_SOURCE_PREFIXES)
            and sp.timeline_end - sp.timeline_start > _EPS
        ),
        key=lambda sp: (sp.timeline_start, sp.timeline_end),
    )
    prev = None
    for sp in clips:
        seam = prev is not None and not (
            prev.clip.source_id == sp.clip.source_id
            and abs((prev.timeline_end - prev.source_end) - (sp.timeline_start - sp.source_start))
            <= CONTINUITY_TOL_SEC
        )
        yield float(sp.timeline_start), float(sp.timeline_end), seam
        prev = sp


def _untranscribed_turns(
    timeline: SessionTimeline, project: EpisodeProject, lo: float, hi: float
) -> list[SpeechTurn]:
    return [
        SpeechTurn(track_id, a, b, first_word_sec=a)
        for track_id in mixed_dialogue_track_ids(project)
        if not ((tr := project.transcript_for_track(track_id)) and tr.words)
        for a, b, _ in _lane_clips(timeline, track_id)
        if b > lo and a < hi
    ]


def _seams(
    timeline: SessionTimeline,
    project: EpisodeProject,
    spans: Sequence[tuple[float, float]],
    duration: float,
) -> list[AudioSeam]:
    joins = (
        a
        for track_id in dialogue_track_ids(project)
        for a, _, seam in _lane_clips(timeline, track_id)
        if seam and not _rolls_on(timeline, project, track_id, a)
    )
    edges = {round(t, 6) for t in itertools.chain(joins, *spans) if 0.0 < t < duration}
    return [AudioSeam(t, kind="cut") for t in sorted(edges)]


def _rolls_on(timeline: SessionTimeline, project: EpisodeProject, track_id: str, at: float) -> bool:
    """Whether the picture of *track_id* has no jump at a join: the microphone began a new file.

    A camera on its last frame isn't rolling.
    """
    frames = [
        timeline.camera_frame_at(camera, at)
        for camera in project.timeline.cameras
        if camera.follows_track_id == track_id
    ]
    shown = [frame for frame in frames if isinstance(frame, CameraFrame) and frame.how != "hold"]
    return bool(shown) and not any(frame.seam for frame in shown)


def _gap(n: int, a: float, b: float) -> DirectorShot:
    return DirectorShot(f"gap-{n}", a, b, kind="no_camera", reason="no synced camera media")


def _engine_shots(
    project: EpisodeProject, duration: float, lock_map: dict[str, LockedBy]
) -> list[DirectorShot]:
    out: list[DirectorShot] = []
    cursor = 0.0
    for shot in sorted(project.timeline.program.shots, key=lambda s: (s.start, s.end)):
        end = min(shot.end, duration)
        if end - shot.start <= _EPS:
            continue
        if shot.start - cursor > _EPS:
            out.append(_gap(len(out), cursor, shot.start))
        reason = shot.reason or ""
        out.append(
            DirectorShot(
                _KEPT + shot.id,
                shot.start,
                end,
                "camera",
                shot.cam,
                origin=shot.source,
                reviewed=shot.reviewed,
                commented=lock_map.get(shot.id) == "comment",
                reason=_STORED_REASON.get(reason, reason),
            )
        )
        cursor = max(cursor, end)
    if duration - cursor > _EPS:
        out.append(_gap(len(out), cursor, duration))
    return out


def crops_there(
    shots: Iterable[Shot], camera_id: str, start: float, end: float
) -> dict[Aspect, FrameBox] | None:
    """The crops of the shot that showed this camera there for longest, as the same person sat in
    the same place. A new shot, or a pin, has nothing else of an old one."""
    over = [(min(end, s.end) - max(start, s.start), s) for s in shots if s.cam == camera_id]
    longest, shot = max(over, key=lambda row: row[0], default=(0.0, None))
    return dict(shot.framing) if shot and shot.framing and longest > _EPS else None


def write_plan(project: EpisodeProject, plan: Sequence[DirectorShot], known: set[str]) -> None:
    program = project.timeline.program
    stored = {s.id: s for s in program.shots if _KEPT + s.id in known}
    ids = new_shot_ids(program.shots)
    shots = [s for s in program.shots if s.id not in stored]
    grid = {round(t, 6): t for s in stored.values() for t in (s.start, s.end)}
    kept = {sh.shot_id.removeprefix(_KEPT) for sh in plan if sh.shot_id.startswith(_KEPT)}
    framed = list(stored.values()) if any(s.framing for s in stored.values()) else []
    dropped = {(s.cam, s.start, s.end): s for s in stored.values() if s.id not in kept}
    for sh in plan:
        if sh.camera_id is None:
            continue
        start, end = grid.get(sh.start_sec, sh.start_sec), grid.get(sh.end_sec, sh.end_sec)
        old = stored.get(sh.shot_id.removeprefix(_KEPT)) if sh.shot_id.startswith(_KEPT) else None
        if old is not None and old.cam == sh.camera_id:
            same = (old.start, old.end) == (start, end)
            shots.append(old if same else old.model_copy(update={"start": start, "end": end}))
            continue
        reason = ENGINE_REASON.get(sh.reason)  # a part of a shot whose pin is gone has none
        twin = dropped.get((sh.camera_id, start, end))
        if twin is not None:
            shots.append(twin.model_copy(update={"reason": reason}))
            continue
        shots.append(
            Shot(
                id=next(ids),
                start=start,
                end=end,
                cam=sh.camera_id,
                reason=reason,
                framing=crops_there(framed, sh.camera_id, start, end),
            )
        )
    shots.sort(key=lambda s: (s.start, s.end))
    if shots != program.shots:
        program.shots = shots


def _slice(
    shots: Sequence[DirectorShot], lo: float, hi: float, duration: float
) -> list[DirectorShot]:
    inside = [s for s in shots if s.end_sec > lo and s.start_sec < hi]
    left = min((s.start_sec for s in inside), default=lo)
    right = max((s.end_sec for s in inside), default=hi)
    head = [_gap(-1, 0.0, left)] if left > _EPS else []
    tail = [_gap(-2, right, duration)] if duration - right > _EPS else []
    return [*head, *inside, *tail]


def _snap(t: float, shots: Sequence[Shot], shortest: float) -> float:
    inside = next((s for s in shots if s.start < t < s.end), None)
    if inside is None:
        return t
    if t - inside.start < shortest:
        return inside.start
    return inside.end if inside.end - t < shortest else t


def _windows(
    project: EpisodeProject,
    spans: Sequence[tuple[float, float]],
    margin: float,
    lock_map: dict[str, LockedBy],
) -> list[tuple[float, float]]:
    duration = duration_of(project)
    free = [s for s in project.timeline.program.shots if s.id not in lock_map]
    shortest = project.timeline.program.director.min_shot_sec
    out: list[tuple[float, float]] = []
    bounded = ((max(0.0, a - margin), min(duration, b + margin)) for a, b in spans)
    for a, b in sorted((_snap(a, free, shortest), _snap(b, free, shortest)) for a, b in bounded):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        elif b > a:
            out.append((a, b))
    return out


def redirect_program(
    project: EpisodeProject,
    spans: Sequence[tuple[float, float]],
    margin: float,
    *,
    cuts: bool = True,
) -> None:
    """Cut the picture again in *spans*, whose edges are cuts in the sound unless told."""
    duration = duration_of(project)
    lock_map = locks(project)
    windows = _windows(project, spans, margin, lock_map)
    if not windows:
        return
    timeline = SessionTimeline(project, frozen=True)
    pad = project.timeline.program.director.max_shot_sec
    lo, hi = max(0.0, windows[0][0] - pad), windows[-1][1] + pad
    cameras, turns = _cameras(timeline, project, lo, hi), _turns(timeline, project, lo, hi)
    seams = _seams(timeline, project, spans if cuts else (), duration)
    config = director_config(project.timeline.program.director)
    current: Sequence[DirectorShot] = _slice(
        _engine_shots(project, duration, lock_map), lo, hi, duration
    )
    known = {sh.shot_id for sh in current}
    for a, b in windows:
        current = redirect_window(
            current,
            seam_sec=(a + b) / 2.0,
            window_sec=(b - a) / 2.0,
            duration_sec=duration,
            cameras=cameras,
            turns=turns,
            seams=seams,
            config=config,
        ).shots
    write_plan(project, current, known)


def redirect_after_edit(project: EpisodeProject, spans: list[tuple[float, float]]) -> None:
    director = project.timeline.program.director
    if director.enabled and project.timeline.cameras:
        redirect_program(project, spans, director.recut_window_sec)


def redirect_after_moves(project: EpisodeProject, moves: Sequence[TimelineMove]) -> None:
    """Keep what an edit moved for History, and in auto cut the picture again around it.

    Every edit ends with this, by hand (``project/history/session.py``) or in a pipeline step
    (``pipeline/step_publish.py``).
    """
    keep_for_history(project, moves)
    if moves and project.timeline.cameras and project.timeline.program.director.enabled:
        redirect_after_edit(project, edited_spans(moves))


def camera_media_spans(project: EpisodeProject, media_ids: set[str]) -> list[tuple[float, float]]:
    """Where cameras have a picture from the files *media_ids*."""
    return [span for spans in spans_by_file(project, media_ids).values() for span in spans]


def spans_by_file(
    project: EpisodeProject, media_ids: set[str]
) -> dict[str, list[tuple[float, float]]]:
    """Where cameras have a picture from each of the files *media_ids*."""
    timeline = SessionTimeline(project, frozen=True)
    out: dict[str, list[tuple[float, float]]] = {}
    for camera in project.timeline.cameras:
        if any(media.id in media_ids for media in camera.media):
            for span in timeline.camera_spans(camera, 0.0, duration_of(project)):
                if isinstance(span, CameraSpan) and span.media_id in media_ids:
                    out.setdefault(span.media_id, []).append(
                        (span.timeline_start, span.timeline_end)
                    )
    return out


def redirect_after_media(
    project: EpisodeProject, media_ids: set[str], before: Sequence[tuple[float, float]] = ()
) -> None:
    """In auto, cut again where camera files are now, or were (*before*), so a new one is seen."""
    director = project.timeline.program.director
    if director.enabled:
        spans = [*before, *camera_media_spans(project, media_ids)]
        redirect_program(project, spans, director.recut_window_sec, cuts=False)


def direct_full(project: EpisodeProject) -> None:
    redirect_program(project, [(0.0, duration_of(project))], 0.0)


def switch_count(shots: Sequence[Shot]) -> int:
    """How many shots the director chose: what review steps through, so every count agrees."""
    return sum(shot.source == "auto" for shot in shots)
