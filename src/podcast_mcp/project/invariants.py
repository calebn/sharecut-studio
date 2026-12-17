"""Pure structural invariant checks run before committing ``episode.sharecut``."""

from __future__ import annotations

import math

from podcast_mcp.models.comment_anchors import CommentSourceAnchor
from podcast_mcp.models.episode import (
    ChapterMarker,
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    SocialClipCandidate,
    SourceRecording,
    TimelineComment,
    Track,
)
from podcast_mcp.util.coded_error import CodedValueError

MAX_REPORTED_VIOLATIONS = 10


class ProjectInvariantError(CodedValueError):
    """Project state violated a structural invariant before commit."""

    code = "project_invariant_violation"


def _is_nonempty_id(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_finite(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, int | float) and math.isfinite(value)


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
    for idx, clip in enumerate(clips):
        if not _is_nonempty_id(clip.id):
            violations.append(f"clips[{idx}].id must be non-empty")
        elif clip.id in clip_ids:
            violations.append(f"clips[{idx}]: duplicate clip id {clip.id!r}")
        else:
            clip_ids.add(clip.id)

        if clip.track_id not in track_ids:
            violations.append(f"clips[{idx}] ({clip.id!r}): unknown track_id {clip.track_id!r}")
        if clip.source_id is not None and clip.source_id not in source_ids:
            violations.append(f"clips[{idx}] ({clip.id!r}): unknown source_id {clip.source_id!r}")

        start_ok = _is_finite(clip.source_start) and clip.source_start >= 0
        if not start_ok:
            violations.append(f"clips[{idx}] ({clip.id!r}): source_start must be finite and >= 0")
        if not _is_finite(clip.source_end) or (start_ok and clip.source_end <= clip.source_start):
            violations.append(
                f"clips[{idx}] ({clip.id!r}): source_end must be finite and > source_start"
            )
        if not _is_finite(clip.timeline_start) or clip.timeline_start < 0:
            violations.append(f"clips[{idx}] ({clip.id!r}): timeline_start must be finite and >= 0")
        if not _is_finite(clip.fade_in_ms) or clip.fade_in_ms < 0:
            violations.append(f"clips[{idx}] ({clip.id!r}): fade_in_ms must be finite and >= 0")
        if not _is_finite(clip.fade_out_ms) or clip.fade_out_ms < 0:
            violations.append(f"clips[{idx}] ({clip.id!r}): fade_out_ms must be finite and >= 0")
        if not _is_finite(clip.gain_db):
            violations.append(f"clips[{idx}] ({clip.id!r}): gain_db must be finite")


def _check_chapters(chapters: list[ChapterMarker], violations: list[str]) -> None:
    for idx, chapter in enumerate(chapters):
        if not _is_finite(chapter.time) or chapter.time < 0:
            violations.append(f"chapters[{idx}]: time must be finite and >= 0")


def _check_edit_decisions(decisions: list[EditDecision], violations: list[str]) -> None:
    decision_ids: set[str] = set()
    for idx, decision in enumerate(decisions):
        if not _is_nonempty_id(decision.id):
            violations.append(f"edit_decisions[{idx}].id must be non-empty")
        elif decision.id in decision_ids:
            violations.append(f"edit_decisions[{idx}]: duplicate edit decision id {decision.id!r}")
        else:
            decision_ids.add(decision.id)

        start_ok = _is_finite(decision.start) and decision.start >= 0
        if not start_ok:
            violations.append(
                f"edit_decisions[{idx}] ({decision.id!r}): start must be finite and >= 0"
            )
        if not _is_finite(decision.end):
            violations.append(f"edit_decisions[{idx}] ({decision.id!r}): end must be finite")
        elif start_ok:
            if decision.type == EditDecisionType.SPLIT:
                if decision.end < decision.start:
                    violations.append(
                        f"edit_decisions[{idx}] ({decision.id!r}): split end must be >= start"
                    )
            elif decision.type in (
                EditDecisionType.ADD_CHAPTER,
                EditDecisionType.APPLY_DUCKING,
                EditDecisionType.SET_ENVELOPE,
                EditDecisionType.COMMAND,
            ):
                if decision.end < decision.start:
                    violations.append(
                        f"edit_decisions[{idx}] ({decision.id!r}): end must be >= start"
                    )
            elif decision.end <= decision.start:
                violations.append(f"edit_decisions[{idx}] ({decision.id!r}): end must be > start")
        if not _is_finite(decision.crossfade_ms) or decision.crossfade_ms < 0:
            violations.append(
                f"edit_decisions[{idx}] ({decision.id!r}): crossfade_ms must be finite and >= 0"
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


def project_invariant_violations(project: EpisodeProject) -> list[str]:
    """Return human-readable invariant violations for ``project`` without mutating or serializing."""
    violations: list[str] = []
    track_ids = _check_tracks(project.timeline.tracks, violations)
    source_ids = _check_sources(project.sources, violations)
    duration = project.timeline.duration_sec
    if duration is not None and (not _is_finite(duration) or duration < 0):
        violations.append("timeline.duration_sec must be finite and >= 0")
    _check_clips(project.timeline.clips, track_ids, source_ids, violations)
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
