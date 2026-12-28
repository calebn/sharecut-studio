"""Open or close time on the whole timeline for a record session, and move what is keyed to it.

An Accept insert opens a gap at the insert point; a session that starts the episode opens one at
the end of its own audio, so everything already on the timeline moves later. Both go through
:func:`open_session_gap`, so clips, review comments, chapters, pending edits, level automation,
the edit log, alignment records and the anchors of other pending sessions move together.
:func:`close_session_gap` takes a gap back out when a session's last take is discarded or rolled
back.
"""

from __future__ import annotations

from collections.abc import Collection

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.comment_remap import (
    shift_review_anchors_for_insert,
)
from podcast_mcp.edits.interval_remap import end_after_insert, start_after_insert
from podcast_mcp.edits.ripple import ripple_insert_clips, ripple_remove_clips
from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.models import (
    EpisodeProject,
)
from podcast_mcp.util.coded_error import CodedValueError

_EPS = SPAN_EPS_S


def _moved(value: float, at_sec: float, span_s: float) -> float:
    return start_after_insert(value, at_sec, span_s)


def shift_edit_log_for_insert(project: EpisodeProject, at_sec: float, span_s: float) -> None:
    """Move the times of edit-log records (a negative span closes).

    Clips and volume points move with the ripple itself; source-keyed state follows its clips.
    """
    editorial = project.editorial
    editorial.edit_log = [
        record.model_copy(
            update={
                "timeline_start": None
                if record.timeline_start is None
                else _moved(record.timeline_start, at_sec, span_s),
                "timeline_end": None
                if record.timeline_end is None or record.timeline_start is None
                else end_after_insert(record.timeline_start, record.timeline_end, at_sec, span_s),
            }
        )
        for record in editorial.edit_log
    ]


def _move_keyed_state(
    project: EpisodeProject,
    at_sec: float,
    span_s: float,
    track_ids: list[str],
    *,
    keep_comment_ids: Collection[str],
) -> None:
    kept = {c.id: c for c in project.review.comments if c.id in keep_comment_ids}
    shift_review_anchors_for_insert(project, at_sec, span_s, track_ids=track_ids)
    shift_edit_log_for_insert(project, at_sec, span_s)
    if kept:
        project.review.comments = [kept.get(c.id, c) for c in project.review.comments]


def _require_no_pending_replace_across(project: EpisodeProject, at_sec: float) -> None:
    """Refuse to open time inside the range a pending replace session is waiting to replace."""
    for row in project.editorial.session_suggestions:
        if row.kind != "replace" or row.status != "pending":
            continue
        start = row.anchor.at_sec if row.anchor is not None else row.from_sec
        stop = row.end_anchor.at_sec if row.end_anchor is not None else row.to_sec
        if start is not None and stop is not None and start + _EPS < at_sec < stop - _EPS:
            raise CodedValueError(
                f"Session {row.session_number} is waiting to replace {start:.1f}s to {stop:.1f}s, "
                "and this would add time inside that range. Accept or skip that session first, "
                "then try again.",
                code="pending_replace_in_the_way",
            )


def open_session_gap(
    project: EpisodeProject,
    at_sec: float,
    span_s: float,
    track_ids: list[str],
    *,
    defaults: EffectiveConfig,
    keep_comment_ids: Collection[str] = (),
) -> None:
    """Open ``span_s`` of time at ``at_sec`` on ``track_ids`` and move everything keyed to it.

    ``keep_comment_ids`` stay where they are (a session's own comments, which sit before the gap).
    A pending replace session whose range contains ``at_sec`` is refused
    (``pending_replace_in_the_way``): opening time inside it would widen it over the new audio.
    """
    _require_no_pending_replace_across(project, at_sec)
    # A discarded take closes the gap again, and the crossfade it opened in must then be back.
    ripple_insert_clips(
        project, at_sec, span_s, track_ids, defaults=defaults, ends_crossfades=False
    )
    _move_keyed_state(
        project,
        at_sec,
        span_s,
        track_ids,
        keep_comment_ids=keep_comment_ids,
    )


def close_session_gap(
    project: EpisodeProject,
    start_sec: float,
    end_sec: float,
    track_ids: list[str],
    *,
    defaults: EffectiveConfig,
    keep_comment_ids: Collection[str] = (),
) -> bool:
    """Take the empty ``[start_sec, end_sec)`` back out; False (nothing changes) when audio sits in it."""
    span = end_sec - start_sec
    if span <= _EPS:
        return False
    if any(
        clip.timeline_start < end_sec - _EPS and clip.timeline_end > start_sec + _EPS
        for clip in project.clips
    ):
        return False
    ripple_remove_clips(project, [(start_sec, end_sec)], track_ids, defaults=defaults)
    _move_keyed_state(
        project,
        end_sec,
        -span,
        track_ids,
        keep_comment_ids=keep_comment_ids,
    )
    return True
