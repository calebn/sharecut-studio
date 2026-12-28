"""Pure structural invariant checks run before committing ``episode.sharecut``."""

from __future__ import annotations

import itertools
import math

from podcast_mcp.models.comment_anchors import CommentSourceAnchor
from podcast_mcp.models.editorial import EditDecision, EditDecisionType, TimelineComment
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.social import SocialClipCandidate
from podcast_mcp.models.timeline import ChapterMarker, Clip, SourceRecording, Track
from podcast_mcp.models.video import Camera, Program
from podcast_mcp.util.coded_error import CodedValueError

MAX_REPORTED_VIOLATIONS = 10
_SHOT_OVERLAP_EPS_SEC = 1e-9


class ProjectInvariantError(CodedValueError):
    """Project state violated a structural invariant before commit."""

    code = "project_invariant_violation"


def _is_nonempty_id(value: object) -> bool:
    return (type(value) is str or isinstance(value, str)) and bool(value) and not value.isspace()


def _is_finite(value: object) -> bool:
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, int) and not isinstance(value, bool):
        return math.isfinite(value)
    return False


def _check_tracks(tracks: list[Track], violations: list[str]) -> set[str]:
    track_ids: set[str] = set()
    for idx, track in enumerate(tracks):
        if not _is_nonempty_id(track.id):
            violations.append(f"tracks[{idx}].id must be non-empty")
        elif track.id in track_ids:
            violations.append(f"tracks[{idx}]: duplicate track id {track.id!r}")
        else:
            track_ids.add(track.id)
        if not _is_finite(track.gain_db):
            violations.append(f"tracks[{idx}] ({track.id!r}): gain_db must be finite")
        if not _is_finite(track.fader_db):
            violations.append(f"tracks[{idx}] ({track.id!r}): fader_db must be finite")
    return track_ids


def _check_sources(sources: list[SourceRecording], violations: list[str]) -> set[str]:
    source_ids: set[str] = set()
    for idx, source in enumerate(sources):
        if not _is_nonempty_id(source.id):
            violations.append(f"sources[{idx}].id must be non-empty")
        elif source.id in source_ids:
            violations.append(f"sources[{idx}]: duplicate source id {source.id!r}")
        else:
            source_ids.add(source.id)
        if not _is_finite(source.offset_sec):
            violations.append(f"sources[{idx}] ({source.id!r}): offset_sec must be finite")
        if source.duration_sec is not None and (
            not _is_finite(source.duration_sec) or source.duration_sec < 0
        ):
            violations.append(
                f"sources[{idx}] ({source.id!r}): duration_sec must be finite and >= 0"
            )
    return source_ids


def _check_clips(
    clips: list[Clip],
    track_ids: set[str],
    source_ids: set[str],
    violations: list[str],
) -> None:
    clip_ids: set[str] = set()
    add_clip_id = clip_ids.add
    isfinite = math.isfinite
    append_violation = violations.append
    for idx, clip in enumerate(clips):
        clip_id = clip.id
        id_ok = (
            (bool(clip_id) and not clip_id.isspace())
            if type(clip_id) is str
            else _is_nonempty_id(clip_id)
        )
        if not id_ok:
            append_violation(f"clips[{idx}].id must be non-empty")
        elif clip_id in clip_ids:
            append_violation(f"clips[{idx}]: duplicate clip id {clip_id!r}")
        else:
            add_clip_id(clip_id)

        if clip.track_id not in track_ids:
            append_violation(f"clips[{idx}] ({clip_id!r}): unknown track_id {clip.track_id!r}")
        source_id = clip.source_id
        if source_id is not None and source_id not in source_ids:
            append_violation(f"clips[{idx}] ({clip_id!r}): unknown source_id {source_id!r}")

        source_start = clip.source_start
        start_finite = (
            isfinite(source_start) if isinstance(source_start, float) else _is_finite(source_start)
        )
        start_ok = start_finite and source_start >= 0
        if not start_ok:
            append_violation(f"clips[{idx}] ({clip_id!r}): source_start must be finite and >= 0")

        source_end = clip.source_end
        end_finite = (
            isfinite(source_end) if isinstance(source_end, float) else _is_finite(source_end)
        )
        if not end_finite or (start_ok and source_end <= source_start):
            append_violation(
                f"clips[{idx}] ({clip_id!r}): source_end must be finite and > source_start"
            )

        tl_start = clip.timeline_start
        tl_finite = isfinite(tl_start) if isinstance(tl_start, float) else _is_finite(tl_start)
        if not tl_finite or tl_start < 0:
            append_violation(f"clips[{idx}] ({clip_id!r}): timeline_start must be finite and >= 0")

        fade_in = clip.fade_in_ms
        if not (type(fade_in) is int and fade_in >= 0) and (not _is_finite(fade_in) or fade_in < 0):
            append_violation(f"clips[{idx}] ({clip_id!r}): fade_in_ms must be finite and >= 0")

        fade_out = clip.fade_out_ms
        if not (type(fade_out) is int and fade_out >= 0) and (
            not _is_finite(fade_out) or fade_out < 0
        ):
            append_violation(f"clips[{idx}] ({clip_id!r}): fade_out_ms must be finite and >= 0")

        gain_db = clip.gain_db
        if not (isfinite(gain_db) if isinstance(gain_db, float) else _is_finite(gain_db)):
            append_violation(f"clips[{idx}] ({clip_id!r}): gain_db must be finite")


def _check_chapters(chapters: list[ChapterMarker], violations: list[str]) -> None:
    for idx, chapter in enumerate(chapters):
        if not _is_finite(chapter.time) or chapter.time < 0:
            violations.append(f"chapters[{idx}]: time must be finite and >= 0")


_ALLOW_ZERO_END_DECISIONS = frozenset(
    {
        EditDecisionType.SPLIT,
        EditDecisionType.ADD_CHAPTER,
        EditDecisionType.APPLY_DUCKING,
        EditDecisionType.SET_ENVELOPE,
        EditDecisionType.COMMAND,
    }
)


def _check_edit_decisions(decisions: list[EditDecision], violations: list[str]) -> None:
    decision_ids: set[str] = set()
    add_id = decision_ids.add
    isfinite = math.isfinite
    append_violation = violations.append
    allow_equal_end = _ALLOW_ZERO_END_DECISIONS
    for idx, decision in enumerate(decisions):
        decision_id = decision.id
        id_ok = (
            (bool(decision_id) and not decision_id.isspace())
            if type(decision_id) is str
            else _is_nonempty_id(decision_id)
        )
        if not id_ok:
            append_violation(f"edit_decisions[{idx}].id must be non-empty")
        elif decision_id in decision_ids:
            append_violation(f"edit_decisions[{idx}]: duplicate edit decision id {decision_id!r}")
        else:
            add_id(decision_id)

        start = decision.start
        start_finite = isfinite(start) if isinstance(start, float) else _is_finite(start)
        start_ok = start_finite and start >= 0
        if not start_ok:
            append_violation(
                f"edit_decisions[{idx}] ({decision_id!r}): start must be finite and >= 0"
            )
        end = decision.end
        end_finite = isfinite(end) if isinstance(end, float) else _is_finite(end)
        if not end_finite:
            append_violation(f"edit_decisions[{idx}] ({decision_id!r}): end must be finite")
        elif start_ok:
            if decision.type in allow_equal_end:
                if end < start:
                    suffix = (
                        "split end must be >= start"
                        if decision.type == EditDecisionType.SPLIT
                        else "end must be >= start"
                    )
                    append_violation(f"edit_decisions[{idx}] ({decision_id!r}): {suffix}")
            elif end <= start:
                append_violation(f"edit_decisions[{idx}] ({decision_id!r}): end must be > start")
        crossfade = decision.crossfade_ms
        if not (type(crossfade) is int and crossfade >= 0) and (
            not _is_finite(crossfade) or crossfade < 0
        ):
            append_violation(
                f"edit_decisions[{idx}] ({decision_id!r}): crossfade_ms must be finite and >= 0"
            )


def _check_social_candidates(candidates: list[SocialClipCandidate], violations: list[str]) -> None:
    candidate_ids: set[str] = set()
    for idx, candidate in enumerate(candidates):
        if not _is_nonempty_id(candidate.id):
            violations.append(f"social.clip_candidates[{idx}].id must be non-empty")
        elif candidate.id in candidate_ids:
            violations.append(
                f"social.clip_candidates[{idx}]: duplicate candidate id {candidate.id!r}"
            )
        else:
            candidate_ids.add(candidate.id)

        start_ok = _is_finite(candidate.start) and candidate.start >= 0
        if not start_ok:
            violations.append(
                f"social.clip_candidates[{idx}] ({candidate.id!r}): start must be finite and >= 0"
            )
        if not _is_finite(candidate.end) or (start_ok and candidate.end <= candidate.start):
            violations.append(
                f"social.clip_candidates[{idx}] ({candidate.id!r}): end must be finite and > start"
            )
        if not _is_finite(candidate.score):
            violations.append(
                f"social.clip_candidates[{idx}] ({candidate.id!r}): score must be finite"
            )


def _check_comment_source_anchors(
    prefix: str, anchors: list[CommentSourceAnchor], violations: list[str]
) -> None:
    for anchor_idx, anchor in enumerate(anchors):
        if not _is_nonempty_id(anchor.track_id):
            violations.append(f"{prefix}.source_anchors[{anchor_idx}]: track_id must be non-empty")
        s_ok = _is_finite(anchor.source_start) and anchor.source_start >= 0
        if not s_ok:
            violations.append(
                f"{prefix}.source_anchors[{anchor_idx}]: source_start must be finite and >= 0"
            )
        if anchor.source_end is not None and (
            not _is_finite(anchor.source_end) or (s_ok and anchor.source_end < anchor.source_start)
        ):
            violations.append(
                f"{prefix}.source_anchors[{anchor_idx}]: "
                "source_end must be finite and >= source_start"
            )


def _check_comment_time_mentions(idx: int, comment: TimelineComment, violations: list[str]) -> None:
    for mention_idx, mention in enumerate(comment.time_mentions):
        prefix = f"review.comments[{idx}].time_mentions[{mention_idx}]"
        if mention.char_start < 0 or mention.char_end <= mention.char_start:
            violations.append(f"{prefix}: char_end must be > char_start >= 0")
        if not _is_finite(mention.timeline_sec) or mention.timeline_sec < 0:
            violations.append(f"{prefix}: timeline_sec must be finite and >= 0")
        _check_comment_source_anchors(prefix, mention.source_anchors, violations)


def _check_comments(comments: list[TimelineComment], violations: list[str]) -> None:
    comment_ids: set[str] = set()
    for idx, comment in enumerate(comments):
        if not _is_nonempty_id(comment.id):
            violations.append(f"review.comments[{idx}].id must be non-empty")
        elif comment.id in comment_ids:
            violations.append(f"review.comments[{idx}]: duplicate comment id {comment.id!r}")
        else:
            comment_ids.add(comment.id)

        start_ok = _is_finite(comment.timeline_start) and comment.timeline_start >= 0
        if not start_ok:
            violations.append(
                f"review.comments[{idx}] ({comment.id!r}): timeline_start must be finite and >= 0"
            )
        if comment.timeline_end is not None and (
            not _is_finite(comment.timeline_end)
            or (start_ok and comment.timeline_end < comment.timeline_start)
        ):
            violations.append(
                f"review.comments[{idx}] ({comment.id!r}): "
                "timeline_end must be finite and >= timeline_start"
            )
        _check_comment_source_anchors(f"review.comments[{idx}]", comment.source_anchors, violations)
        _check_comment_time_mentions(idx, comment, violations)


def _check_unique_ids(label: str, ids: list[str], violations: list[str]) -> set[str]:
    seen: set[str] = set()
    for idx, value in enumerate(ids):
        if not _is_nonempty_id(value):
            violations.append(f"{label}[{idx}].id must be non-empty")
        elif value in seen:
            violations.append(f"{label}[{idx}]: duplicate id {value!r}")
        else:
            seen.add(value)
    return seen


def _check_camera_media(
    index: int, camera: Camera, source_ids: set[str], media_ids: set[str], violations: list[str]
) -> None:
    where = f"timeline.cameras[{index}] ({camera.id!r})"
    media_sources: set[str] = set()
    for m_idx, media in enumerate(camera.media):
        if media.id in media_ids:
            violations.append(f"{where}.media[{m_idx}]: duplicate media id {media.id!r}")
        media_ids.add(media.id)
        if media.source_id not in source_ids:
            violations.append(f"{where}.media[{m_idx}]: unknown source {media.source_id!r}")
        elif media.source_id in media_sources:
            violations.append(f"{where}.media[{m_idx}]: source {media.source_id!r} used twice")
        media_sources.add(media.source_id)
        leads: set[str] = set()
        for s_idx, row in enumerate(media.sync):
            if row.lead_source_id not in source_ids:
                violations.append(
                    f"{where}.media[{m_idx}].sync[{s_idx}]: unknown lead source "
                    f"{row.lead_source_id!r}"
                )
            if row.lead_source_id in leads:
                violations.append(
                    f"{where}.media[{m_idx}].sync[{s_idx}]: second row for lead source "
                    f"{row.lead_source_id!r}"
                )
            leads.add(row.lead_source_id)
            times = [step.at_sec for step in row.steps]
            if not all(_is_finite(t) for t in times) or times != sorted(set(times)):
                violations.append(f"{where}.media[{m_idx}].sync[{s_idx}]: steps must be sorted")
            if not _is_finite(row.offset_sec) or not _is_finite(row.drift_ppm):
                violations.append(f"{where}.media[{m_idx}].sync[{s_idx}]: offset must be finite")


def _check_cameras(
    cameras: list[Camera], track_ids: set[str], source_ids: set[str], violations: list[str]
) -> set[str]:
    camera_ids = _check_unique_ids("timeline.cameras", [c.id for c in cameras], violations)
    media_ids: set[str] = set()
    for idx, camera in enumerate(cameras):
        if camera.follows_track_id not in track_ids:
            violations.append(
                f"timeline.cameras[{idx}] ({camera.id!r}): unknown followed track "
                f"{camera.follows_track_id!r}"
            )
        _check_camera_media(idx, camera, source_ids, media_ids, violations)
    return camera_ids


def _check_span(label: str, start: float, end: float, violations: list[str]) -> None:
    if not (_is_finite(start) and _is_finite(end)) or start < 0 or end <= start:
        violations.append(f"{label}: start and end must be finite, start >= 0 and end > start")


def _check_program(program: Program, camera_ids: set[str], violations: list[str]) -> None:
    _check_unique_ids("timeline.program.shots", [s.id for s in program.shots], violations)
    _check_unique_ids("timeline.program.overlays", [o.id for o in program.overlays], violations)
    _check_unique_ids("timeline.program.outputs", [o.id for o in program.outputs], violations)
    for idx, shot in enumerate(program.shots):
        where = f"timeline.program.shots[{idx}] ({shot.id!r})"
        _check_span(where, shot.start, shot.end, violations)
        for name in (shot.cam, *shot.also):
            if name not in camera_ids:
                violations.append(f"{where}: unknown camera {name!r}")
    for idx, overlay in enumerate(program.overlays):
        where = f"timeline.program.overlays[{idx}] ({overlay.id!r})"
        _check_span(where, overlay.start, overlay.end, violations)
    ordered = sorted(
        (s for s in program.shots if _is_finite(s.start) and _is_finite(s.end)),
        key=lambda shot: (shot.start, shot.end),
    )
    for earlier, later in itertools.pairwise(ordered):
        if later.start < earlier.end - _SHOT_OVERLAP_EPS_SEC:
            violations.append(f"timeline.program.shots: {earlier.id!r} overlaps {later.id!r}")


def project_invariant_violations(project: EpisodeProject) -> list[str]:
    """Return human-readable invariant violations for ``project`` without mutating or serializing."""
    violations: list[str] = []
    track_ids = _check_tracks(project.timeline.tracks, violations)
    source_ids = _check_sources(project.sources, violations)
    duration = project.timeline.duration_sec
    if duration is not None and (not _is_finite(duration) or duration < 0):
        violations.append("timeline.duration_sec must be finite and >= 0")
    _check_clips(project.timeline.clips, track_ids, source_ids, violations)
    camera_ids = _check_cameras(project.timeline.cameras, track_ids, source_ids, violations)
    _check_program(project.timeline.program, camera_ids, violations)
    _check_chapters(project.editorial.chapters, violations)
    _check_edit_decisions(project.editorial.edit_decisions, violations)
    _check_social_candidates(project.social.clip_candidates, violations)
    _check_comments(project.review.comments, violations)
    return violations


def validate_project_invariants(project: EpisodeProject) -> None:
    """Raise ``ProjectInvariantError`` if ``project`` violates any structural invariant."""
    violations = project_invariant_violations(project)
    if not violations:
        return
    shown = violations[:MAX_REPORTED_VIOLATIONS]
    extra = len(violations) - len(shown)
    suffix = f" (+{extra} more)" if extra else ""
    raise ProjectInvariantError(
        f"Refusing to save project with structural invariant violation(s): "
        f"{'; '.join(shown)}{suffix}"
    )
