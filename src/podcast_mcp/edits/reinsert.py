"""Inverse of a ripple cut: capture at apply time, locate the seam and put the material back.

A cut is found again by the **source clocks** of the clips that now meet at its seam, never by
timeline time, so later ripples that move the seam do not matter. The seam pair must still
meet exactly: the left clip ends at ``pre``, the right one starts at ``post`` and they are
adjacent, apart from the one replace-gap pad the cut may have inserted. Anything else is a
typed conflict, naming the applied edit that removed the audio when one did.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import NamedTuple

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.chapter_audio import chapter_anchors, source_on_timeline
from podcast_mcp.edits.chapter_order import chapter_insert_index, reposition_moved_chapters
from podcast_mcp.edits.comment_anchors import comments_back_home, sync_comment_anchors
from podcast_mcp.edits.comment_remap import chapter_fates_for_cut, shift_review_anchors_for_insert
from podcast_mcp.edits.envelope_ripple import cut_levels, restore_levels
from podcast_mcp.edits.interval_remap import remap_interval_for_cut, span_back_home
from podcast_mcp.edits.overlay_sound_levels import curves_to_open
from podcast_mcp.edits.overlay_sound_track import has_sound_track_id
from podcast_mcp.edits.reinsert_scope import (
    moved_again,
    without_segments_across,
    without_segments_that_fit,
)
from podcast_mcp.edits.ripple import holds_only_segments, ripple_insert_clips
from podcast_mcp.edits.seam_checks import check_music, check_pad, check_step, out_of_step
from podcast_mcp.edits.seam_clips import clips_back_home
from podcast_mcp.edits.seam_copies import (
    SeamConflict,
    is_near,
    seam_among_copies,
    seam_gone,
    side_gone,
)
from podcast_mcp.edits.seam_items import captured_items, items_left_at
from podcast_mcp.edits.seam_lanes import SRC_EPS, SeamLanes, SourceSide, pad_shifts
from podcast_mcp.edits.seam_program import captured_program, program_back_home, program_left_at
from podcast_mcp.edits.seam_sound import without_sound
from podcast_mcp.edits.timeline_follow import follow_restore
from podcast_mcp.edits.waiting_sessions import (
    captured_sessions,
    sessions_back_home,
    sessions_left_at,
)
from podcast_mcp.engines.clips_ops import (
    clips_for_track,
    new_clip_id,
    place_clips_at,
    remove_timeline_range_from_clips,
    set_track_clips,
    shift_clips_timeline,
    slice_timeline_range_from_clips,
    update_timeline_duration,
)
from podcast_mcp.engines.transcript_sync import words_follow_clips
from podcast_mcp.models import (
    AnchorBefore,
    AppliedEditRecord,
    ChapterMarker,
    Clip,
    ClipJoinMode,
    EdgeFade,
    EditDecision,
    EpisodeProject,
    Program,
    ReinsertClips,
    ReinsertPad,
    SessionSuggestion,
    SocialClipCandidate,
    SourceEdge,
    TimelineComment,
    TrackSeam,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.tracks import dialogue_track_ids

_TL_EPS = 1e-4
_ANCHOR_EPS = 1e-6


@dataclass(frozen=True)
class PadEdges:
    """What a replace-gap pad left: its record and the fades of the clips at its two edges."""

    pad: ReinsertPad
    edges: list[EdgeFade] = field(default_factory=list)


def edge_fade(clip: Clip, side: str) -> EdgeFade:
    """The fade state of ``clip``'s ``side`` edge (``"out"`` end, ``"in"`` start)."""
    if side == "out":
        return EdgeFade(
            track_id=clip.track_id,
            side="out",
            source_id=clip.source_id,
            source_sec=clip.source_end,
            fade_ms=clip.fade_out_ms,
        )
    return EdgeFade(
        track_id=clip.track_id,
        side="in",
        source_id=clip.source_id,
        source_sec=clip.source_start,
        fade_ms=clip.fade_in_ms,
        join_in_mode=clip.join_in_mode,
    )


def _seam_neighbours(clips: Sequence[Clip], at: float) -> tuple[Clip | None, Clip | None]:
    left = next((c for c in reversed(clips) if abs(c.timeline_end - at) <= _TL_EPS), None)
    right = next((c for c in clips if abs(c.timeline_start - at) <= _TL_EPS), None)
    return left, right


def capture_seams(
    before: Mapping[str, list[Clip]],
    project: EpisodeProject,
    start: float,
    end: float,
    *,
    defaults: EffectiveConfig,
) -> tuple[list[TrackSeam], list[EdgeFade]]:
    """Per track: the material ``[start, end)`` held, and the clips that meet at the seam now.

    ``project`` is read after the ripple. A track with neither material nor seam clips is left out,
    and so is an inserted segment that only touches a seam in the talk: it may go its own way later.
    The returned edges are the seam clips' fades before any pad or join-fade writer touches them.
    """
    seams: list[TrackSeam] = []
    edges: list[EdgeFade] = []
    dialogue = set(dialogue_track_ids(project))
    for tid, clips in before.items():
        removed = slice_timeline_range_from_clips(clips, start, end, defaults=defaults)
        left, right = _seam_neighbours(clips_for_track(project, tid), start)
        if not removed and left is None and right is None:
            continue
        if not removed and tid not in dialogue and holds_only_segments(clips):
            continue
        seams.append(
            TrackSeam(
                track_id=tid,
                pre=SourceEdge(source_id=left.source_id, sec=left.source_end) if left else None,
                post=SourceEdge(source_id=right.source_id, sec=right.source_start)
                if right
                else None,
                removed=removed,
            )
        )
        if left is not None:
            orig_left = next((clip for clip in clips if clip.id == left.id), left)
            edges.append(edge_fade(orig_left, "out"))
        if right is not None:
            orig_right = next((clip for clip in clips if clip.id == right.id), right)
            edges.append(edge_fade(orig_right, "in"))
    return seams, edges


class AnchorsHeld(NamedTuple):
    """What a cut can drop, clamp or move, from before it."""

    comments: Sequence[TimelineComment]
    chapters: Sequence[ChapterMarker]
    sessions: Sequence[SessionSuggestion]
    clips: Sequence[SocialClipCandidate]
    program: Program

    @classmethod
    def of(cls, project: EpisodeProject) -> AnchorsHeld:
        editorial = project.editorial
        return cls(
            project.review.comments,
            editorial.chapters,
            editorial.session_suggestions,
            project.social.clip_candidates,
            project.timeline.program,
        )


def capture_anchors(
    project: EpisodeProject,
    held: AnchorsHeld,
    start: float,
    end: float,
    *,
    collapse: bool = True,
) -> list[AnchorBefore]:
    """What touches ``[start, end]``: the cut dropped, clamped or left it at the seam.

    ``project`` is read after the cut, with its comments moved.
    """
    comments, chapters, sessions, clips, program = held
    out = captured_sessions(project, sessions, start, end)
    now = project.social.clip_candidates
    out += captured_items("social_clip", clips, now, start, end)
    out += captured_program(project, program, start, end)
    comments_now = {c.id: c for c in project.review.comments}
    for index, comment in enumerate(comments):
        s, e = comment.timeline_start, comment.timeline_end
        if (e if e is not None else s) < start - _ANCHOR_EPS or s > end + _ANCHOR_EPS:
            continue
        moved = remap_interval_for_cut(s, e, start, end)
        # Nothing but the record knows the place of a comment that sat on no audio.
        unanchored = moved is None and not comment.source_anchors
        post_start = 0.0 if moved is None else moved.start - start
        post_end = None if moved is None or moved.end is None else moved.end - start
        after = comments_now.get(comment.id)
        if moved is not None and comment.source_anchors and after is not None:
            # It follows its audio, so an end can be earlier or later than the cut alone puts it.
            post_start = after.timeline_start - start
            post_end = None if after.timeline_end is None else after.timeline_end - start
        out.append(
            AnchorBefore(
                kind="comment",
                id=comment.id,
                index=index,
                start=s - start,
                end=None if e is None else e - start,
                post_start=post_start,
                post_end=post_end,
                comment=_rebased(comment, start) if unanchored else None,
            )
        )
    fates = chapter_fates_for_cut(chapters, start, end, collapse=collapse)
    places = chapter_fates_for_cut(chapters, start, end, collapse=False)
    return [*out, *chapter_anchors(project, chapters, start, end, fates, places)]


def _typed(comment: TimelineComment) -> list[str]:
    return [comment.body, *(reply.body for reply in comment.replies)]


def _rebased(comment: TimelineComment, start: float) -> TimelineComment:
    return comment.model_copy(
        update={
            "timeline_start": comment.timeline_start - start,
            "timeline_end": None if comment.timeline_end is None else comment.timeline_end - start,
        }
    )


def writes_pad(edit: EditDecision) -> bool:
    """Whether applying the source remove ``edit`` inserts a replacement gap."""
    return (edit.replace_gap_sec or 0) > 0 and edit.scope != "track"


def pad_record(
    *,
    sec: float,
    offset_from_seam: float,
    room_tone_clip_ids: Sequence[str],
) -> ReinsertPad:
    return ReinsertPad(
        kind="room_tone" if room_tone_clip_ids else "silence",
        sec=sec,
        clip_ids=list(room_tone_clip_ids),
        offset_from_seam=offset_from_seam,
    )


@dataclass(frozen=True)
class SeamLocation:
    """Where a cut's seam is now, on the clock before any pad it inserted."""

    time: float
    ripple_tracks: tuple[str, ...]
    #: What comes back there.
    inverse: ReinsertClips
    #: The tracks where only what plays after the seam moves, and nothing across it is split.
    whole: Collection[str] = ()


def locate_seam(
    project: EpisodeProject,
    record: AppliedEditRecord,
    inverse: ReinsertClips,
    lanes: SeamLanes | None = None,
) -> SeamLocation | SeamConflict:
    """Pass one ``lanes`` when locating many seams of an unchanging project."""
    lanes = lanes or SeamLanes(project)
    found = _located(project, record, inverse, lanes)
    if isinstance(found, SeamLocation) or found.blocked_by:
        return found
    for less, whole in without_sound(project, record, inverse):
        again = _located(project, record, less, lanes, whole)
        if isinstance(again, SeamLocation):
            return again
    return found


def _located(
    project: EpisodeProject,
    record: AppliedEditRecord,
    inverse: ReinsertClips,
    lanes: SeamLanes,
    whole: Collection[str] = (),
) -> SeamLocation | SeamConflict:
    """Where *inverse* goes back, with every clip *whole* on those tracks."""
    for seam in inverse.tracks:
        if project.track_by_id(seam.track_id) is None:
            return SeamConflict(
                "track_missing",
                f"Track {seam.track_id} is no longer in the project.",
                seam.track_id,
            )
    pad_ids = set(inverse.pad.clip_ids) if inverse.pad is not None else set()
    ripple = tuple(
        tid for tid in moved_again(project, record, inverse, lanes.segments) if tid not in whole
    )
    spoken = [lane for lane in ripple if lane in lanes.dialogue]
    time = _seam_time(record, inverse, lanes, pad_ids, ripple)
    if lanes.plays_twice(inverse, skip=pad_ids):
        places = lanes.places(inverse, skip=pad_ids)
        if places:
            time = seam_among_copies(record, inverse, lanes, places)
    elif (
        not isinstance(time, SeamConflict)
        and (lanes.side_cut(record.id, inverse) or not lanes.original_at(inverse, time, pad_ids))
        and not is_near(time, lanes.history.seam(record), inverse)
    ):
        # Nothing plays twice, but it can be the copy that is left. A part that moved is one too.
        time = side_gone(record, inverse, lanes) or time
    if isinstance(time, SeamConflict):
        return time
    beds = [lane for lane in ripple if lane not in lanes.dialogue]
    ripple = without_segments_across(lanes, inverse, time, ripple)
    conflict = (
        check_pad(lanes, inverse, time, spoken)
        or check_step(lanes, record, time, beds)
        or check_music(lanes, inverse, time, [lane for lane in ripple if lane in beds])
    )
    if conflict is not None:
        return conflict
    if "segment_lanes" not in record.params:
        ripple = without_segments_that_fit(lanes, record, inverse, time, ripple)
    return SeamLocation(time, ripple, inverse, whole)


def _seam_time(
    record: AppliedEditRecord,
    inverse: ReinsertClips,
    lanes: SeamLanes,
    pad_ids: Collection[str],
    ripple: Sequence[str],
) -> float | SeamConflict:
    """Where the cut's seam is when nothing beside it plays twice."""
    # A track can have two parts: its own, and that of a removed track whose clips it has.
    times: list[tuple[str, float]] = []
    for seam in inverse.tracks:
        # The pad moved the talk and the segments beside it; an edited track stayed put.
        shift_left, shift_right = pad_shifts(inverse.pad if seam.track_id in lanes.padded else None)
        left = right = None
        sides: tuple[tuple[SourceEdge | None, SourceSide], ...] = (
            (seam.pre, "source_end"),
            (seam.post, "source_start"),
        )
        for edge, side in sides:
            if edge is None:
                continue
            clip = lanes.find(seam.track_id, edge, side, skip=pad_ids)
            if clip is None:
                return seam_gone(seam.track_id, lanes.blockers(record.id, seam.track_id, edge))
            if side == "source_end":
                left = clip
            else:
                right = clip
        if left is not None and right is not None:
            gap = right.timeline_start - left.timeline_end
            if abs(gap - (shift_right - shift_left)) > _TL_EPS:
                return SeamConflict(
                    "seam_not_adjacent",
                    f"Something was placed between the two sides of this cut on {seam.track_id}.",
                    seam.track_id,
                )
        if left is not None:
            times.append((seam.track_id, left.timeline_end - shift_left))
        elif right is not None:
            times.append((seam.track_id, right.timeline_start - shift_right))
    if not times:
        return _seam_in_silence(record, inverse, lanes, ripple)
    talk = [time for lane, time in times if lane in lanes.dialogue] or [time for _, time in times]
    if max(talk) - min(talk) > _TL_EPS:
        return SeamConflict(
            "seam_misaligned", "The tracks no longer meet at one point for this cut."
        )
    for lane, time in times:
        if abs(time - talk[0]) > _TL_EPS:
            return out_of_step(lane, talk[0] - time)
    return talk[0]


def _seam_in_silence(
    record: AppliedEditRecord, inverse: ReinsertClips, lanes: SeamLanes, ripple: Sequence[str]
) -> float | SeamConflict:
    """Where the cut was by what moved since: nobody's audio touched it on either side.

    An inserted segment beside it says nothing: it may have been dragged there since.
    """
    now = lanes.history.seam(record)
    others = [lane for lane in ripple if lane not in lanes.segments]
    if (
        len(now) != 1
        or inverse.pad is not None
        or any(lanes.overlapping(lane, now[0] - _TL_EPS, now[0] + _TL_EPS) for lane in others)
    ):
        return SeamConflict(
            "seam_not_found", "This cut has no clip left to anchor it on. Use History Undo."
        )
    return now[0]


def apply_reinsert(
    project: EpisodeProject,
    record: AppliedEditRecord,
    inverse: ReinsertClips,
    *,
    defaults: EffectiveConfig,
) -> None:
    located = locate_seam(project, record, inverse)
    if isinstance(located, SeamConflict):
        raise CodedValueError(located.message, code=located.code)
    at, ripple, inverse = located.time, located.ripple_tracks, located.inverse
    tracks = {*record.track_ids, *(seam.track_id for seam in inverse.tracks)}
    with words_follow_clips(project, tracks):
        if inverse.pad is not None:
            pad_start = at + inverse.pad.offset_from_seam
            padded = SeamLanes(project).padded.intersection(ripple)
            if inverse.levels is not None:
                cut_levels(project, [(pad_start, pad_start + inverse.pad.sec)], padded)
            for tid in (t for t in ripple if t in padded):
                set_track_clips(
                    project,
                    tid,
                    remove_timeline_range_from_clips(
                        clips_for_track(project, tid),
                        pad_start,
                        pad_start + inverse.pad.sec,
                        defaults=defaults,
                    ),
                )
            # The cut moved anchors with the pad; they go back to the clock the cut recorded them on.
            shift_review_anchors_for_insert(
                project, pad_start + inverse.pad.sec, -inverse.pad.sec, track_ids=ripple
            )
        ripple_insert_clips(
            project, at, inverse.duration_sec, ripple, defaults=defaults, levels=False
        )
        for tid in located.whole:
            clips = clips_for_track(project, tid)
            shift_clips_timeline(clips, at, inverse.duration_sec)
            set_track_clips(project, tid, clips)
        if inverse.levels is not None:
            # b-roll's sound can also be on someone's own track, whose curve goes with its clips.
            theirs = {tid for tid in located.whole if not has_sound_track_id(tid)}
            lanes = {*ripple, *theirs, *curves_to_open(project, inverse)}
            restore_levels(project, inverse.levels, at, inverse.duration_sec, lanes)
        used = {c.id for c in project.clips}
        for seam in inverse.tracks:
            pieces = []
            for piece in seam.removed:
                fresh = piece.id in used
                pieces.append(
                    piece.model_copy(deep=True, update={"id": new_clip_id()}) if fresh else piece
                )
                used.add(pieces[-1].id)
            set_track_clips(
                project,
                seam.track_id,
                place_clips_at(clips_for_track(project, seam.track_id), pieces, at),
            )
        _restore_fades(project, inverse.edges, at, inverse.duration_sec)
    _restore_anchors(project, inverse, at, ripple)
    follow_restore(project, at, at + inverse.duration_sec)
    update_timeline_duration(project)


def _restore_fades(
    project: EpisodeProject, edges: Sequence[EdgeFade], at: float, duration: float
) -> None:
    """Put back each seam clip's fade; a clip sharing the source clock is told apart by position."""
    for edge in edges:
        out = edge.side == "out"
        candidates = [
            c
            for c in clips_for_track(project, edge.track_id)
            if c.source_id == edge.source_id
            and abs((c.source_end if out else c.source_start) - edge.source_sec) <= SRC_EPS
        ]
        clip = min(
            candidates,
            key=lambda c: (
                abs(c.timeline_end - at) if out else abs(c.timeline_start - at - duration)
            ),
            default=None,
        )
        if clip is None:
            continue
        if edge.side == "out":
            clip.fade_out_ms = edge.fade_ms
        else:
            clip.fade_in_ms = edge.fade_ms
            clip.join_in_mode = edge.join_in_mode or ClipJoinMode.FADE


def _chapters_left_at(
    chapters: Sequence[ChapterMarker], anchors: Sequence[AnchorBefore], at: float
) -> list[tuple[AnchorBefore, int]]:
    """The chapters that sit where the cut left them, by index.

    One with another title or image at that very time is the same chapter, changed since: a
    chapter has no id to tell.
    """
    waiting = [a for a in anchors if a.kind == "chapter" and a.post_start is not None]
    found: dict[int, AnchorBefore] = {}
    for same_text in (True, False):
        unmatched = []
        for anchor in waiting:
            chapter = anchor.chapter
            assert chapter is not None and anchor.post_start is not None
            for n, ch in enumerate(chapters):
                alike = (ch.title, ch.image_url) == (chapter.title, chapter.image_url)
                if (
                    n not in found
                    and (alike or not same_text)
                    and abs(ch.time - (at + anchor.post_start)) <= _ANCHOR_EPS
                ):
                    found[n] = anchor
                    break
            else:
                unmatched.append(anchor)
        waiting = unmatched
    return sorted(((anchor, n) for n, anchor in found.items()), key=lambda pair: pair[0].index)


def _restore_anchors(
    project: EpisodeProject, inverse: ReinsertClips, at: float, track_ids: Collection[str]
) -> None:
    """Move anchors across the reopened span and return the ones the cut dropped or clamped.

    An anchor the cut moved is put back only while it still sits where the cut left it, so a
    later hand edit stays. A comment's two ends are judged separately: a cut applied later may
    have moved one of them, and the other still goes home.
    """
    review, editorial = project.review, project.editorial
    moved_comments: list[tuple[AnchorBefore, int, bool, bool]] = []
    cut_whole: list[tuple[AnchorBefore, int]] = []
    comment_index = {c.id: i for i, c in enumerate(review.comments)}
    moved_sessions = sessions_left_at(project, inverse.anchors, at)
    clips = project.social.clip_candidates
    moved_clips = items_left_at("social_clip", clips, inverse.anchors, at)
    picture = program_left_at(project, inverse.anchors, at)
    for anchor in inverse.anchors:
        if anchor.post_start is None or anchor.kind != "comment":
            continue
        i = comment_index.get(anchor.id or "")
        if i is None:
            continue
        comment = review.comments[i]
        if (
            comment.source_anchors
            and remap_interval_for_cut(anchor.start, anchor.end, 0.0, inverse.duration_sec) is None
        ):
            cut_whole.append((anchor, i))
            continue
        # Each end is judged alone: a later cut may have moved the other one.
        start_here = abs(comment.timeline_start - (at + anchor.post_start)) <= _ANCHOR_EPS
        end_here = (
            comment.timeline_end is None
            if anchor.post_end is None
            else comment.timeline_end is not None
            and abs(comment.timeline_end - (at + anchor.post_end)) <= _ANCHOR_EPS
        )
        if start_here or end_here:
            moved_comments.append((anchor, i, start_here, end_here))
    moved_chapters = _chapters_left_at(editorial.chapters, inverse.anchors, at)
    before_times = [ch.time for ch in editorial.chapters]
    shift_review_anchors_for_insert(
        project,
        at,
        inverse.duration_sec,
        sync=False,
        track_ids=track_ids,
        levels=inverse.levels is None,
    )
    sessions_back_home(project, moved_sessions, at)
    clips_back_home(project, moved_clips, at)
    program_back_home(project, picture, at, inverse.duration_sec)
    homes = [(i, *span_back_home(at, anchor.start, anchor.end)) for anchor, i in cut_whole]
    comments_back_home(project, homes)
    for anchor, i, start_here, end_here in moved_comments:
        start, end = span_back_home(at, anchor.start, anchor.end)
        update: dict[str, object] = {}
        if review.comments[i].source_anchors:  # read again below, from the times back home
            update["timeline_spans"] = []
        if start_here:
            update["timeline_start"] = start
            if (whole := anchor.comment) is not None:
                update["audio_removed"] = whole.audio_removed
                update["timeline_spans"] = whole.timeline_spans
                if _typed(whole) == _typed(review.comments[i]):
                    # A time on audio is read again below, from where that audio is now.
                    now = review.comments[i].time_mentions
                    update["time_mentions"] = [
                        old if not old.source_anchors else new
                        for old, new in zip(whole.time_mentions, now, strict=False)
                    ]
        if end_here:
            update["timeline_end"] = end
        review.comments[i] = review.comments[i].model_copy(update=update)
    for anchor, i in moved_chapters:
        start, _ = span_back_home(at, anchor.start, None)
        editorial.chapters[i] = editorial.chapters[i].model_copy(update={"time": start})
    reposition_moved_chapters(editorial.chapters, [i for _, i in moved_chapters], before_times)
    for anchor in sorted(
        (a for a in inverse.anchors if a.post_start is None), key=lambda a: a.index
    ):
        if anchor.kind == "chapter":
            chapter = anchor.chapter
            assert chapter is not None
            time = _chapter_home(project, inverse, anchor, at, at + chapter.time)
            if time is not None:
                restored_time = max(0.0, time)
                editorial.chapters.insert(
                    chapter_insert_index(editorial.chapters, anchor.index, restored_time),
                    chapter.model_copy(update={"time": restored_time}),
                )
        elif anchor.comment is not None and anchor.comment.id not in comment_index:
            comment = anchor.comment
            start, end = span_back_home(at, comment.timeline_start, comment.timeline_end)
            home = comment.model_copy(update={"timeline_start": start, "timeline_end": end})
            review.comments.insert(min(anchor.index, len(review.comments)), home)
    sync_comment_anchors(project)


def _parse_play_index(anchor_id: str | None) -> int | None:
    if anchor_id and anchor_id.startswith("play:"):
        raw = anchor_id.split(":", 1)[1]
        if raw.isdigit():
            return int(raw)
    return None


def _side_bounds(
    anchor: AnchorBefore, at: float, duration: float
) -> tuple[float | None, float | None]:
    if anchor.start < -_ANCHOR_EPS:
        return None, at + _ANCHOR_EPS
    if anchor.start > duration + _ANCHOR_EPS:
        return at + duration - _ANCHOR_EPS, None
    return at - _ANCHOR_EPS, at + duration + _ANCHOR_EPS


def _on_side(t: float, lo: float | None, hi: float | None) -> bool:
    return (lo is None or t >= lo) and (hi is None or t <= hi)


def _hand_over(anchor: AnchorBefore, other: ReinsertClips, moved: float) -> None:
    chapter = anchor.chapter
    assert chapter is not None
    other.anchors.append(
        anchor.model_copy(
            update={
                "id": None,
                "start": moved,
                "chapter": chapter.model_copy(update={"time": moved}),
            }
        )
    )


def _approx_seam_time(
    project: EpisodeProject,
    record: AppliedEditRecord,
    inverse: ReinsertClips,
    track_id: str,
    *,
    visited: frozenset[str] = frozenset(),
) -> float | None:
    lanes = SeamLanes(project)
    loc = locate_seam(project, record, inverse, lanes)
    if isinstance(loc, SeamLocation):
        return loc.time
    if record.id in visited:
        return None
    padded = lanes.padded
    pad_ids = set(inverse.pad.clip_ids) if inverse.pad is not None else set()
    seams = sorted(inverse.tracks, key=lambda s: s.track_id != track_id)
    for seam in seams:
        if project.track_by_id(seam.track_id) is None:
            continue
        shift_left, shift_right = pad_shifts(inverse.pad if seam.track_id in padded else None)
        if seam.pre is not None and (
            left := lanes.find(seam.track_id, seam.pre, "source_end", skip=pad_ids)
        ):
            return left.timeline_end - shift_left
        if seam.post is not None and (
            right := lanes.find(seam.track_id, seam.post, "source_start", skip=pad_ids)
        ):
            return right.timeline_start - shift_right
    log = project.editorial.edit_log
    rec_idx = next((i for i, r in enumerate(log) if r.id == record.id), None)
    later_log = log if rec_idx is None else log[rec_idx + 1 :]
    later_cuts = SeamLanes(project, log=later_log)
    by_id = {r.id: r for r in later_log}
    next_visited = visited | {record.id}
    for seam in seams:
        for edge in (seam.pre, seam.post):
            if edge is None:
                continue
            for blocker_id in later_cuts.blockers(record.id, seam.track_id, edge):
                b_rec = by_id.get(blocker_id)
                if b_rec is None or not isinstance(b_rec.inverse, ReinsertClips):
                    continue
                time = _approx_seam_time(
                    project, b_rec, b_rec.inverse, seam.track_id, visited=next_visited
                )
                if time is not None:
                    return time
    return None


def _removed_matches(
    project: EpisodeProject,
    inverse: ReinsertClips,
    track_id: str,
    edge: SourceEdge,
    lo: float | None,
    hi: float | None,
) -> tuple[
    list[tuple[tuple[float, float], ReinsertClips, float]], list[tuple[ReinsertClips, float]]
]:
    located: list[tuple[tuple[float, float], ReinsertClips, float]] = []
    unlocated: list[tuple[ReinsertClips, float]] = []
    log = project.editorial.edit_log
    rec_idx = next((i for i, r in enumerate(log) if r.inverse is inverse), None)
    for record in log if rec_idx is None else log[rec_idx + 1 :]:
        other = record.inverse
        if not isinstance(other, ReinsertClips) or other is inverse:
            continue
        matches = [
            moved
            for seam in other.tracks
            if seam.track_id == track_id
            for piece in seam.removed
            if piece.source_id == edge.source_id
            and (moved := source_on_timeline(piece, edge.sec)) is not None
        ]
        if not matches:
            continue
        seam_time = _approx_seam_time(project, record, other, track_id)
        for moved in matches:
            if seam_time is not None:
                if _on_side(seam_time, lo, hi):
                    located.append(((seam_time, moved), other, moved))
            else:
                unlocated.append((other, moved))
    return located, unlocated


def _chapter_home(
    project: EpisodeProject, inverse: ReinsertClips, anchor: AnchorBefore, at: float, guess: float
) -> float | None:
    edge, track_id = anchor.source, anchor.track_id
    if edge is None or track_id is None or project.track_by_id(track_id) is None:
        return guess
    lo, hi = _side_bounds(anchor, at, inverse.duration_sec)
    live_times = sorted(
        t
        for clip in clips_for_track(project, track_id)
        if clip.source_id == edge.source_id
        and (t := source_on_timeline(clip, edge.sec)) is not None
        and _on_side(t, lo, hi)
    )
    removed_located, removed_unlocated = _removed_matches(project, inverse, track_id, edge, lo, hi)
    play_index = _parse_play_index(anchor.id)
    candidates: list[tuple[tuple[float, float], float | None, ReinsertClips | None, float]] = [
        ((t, 0.0), t, None, 0.0) for t in live_times
    ] + [(pos, None, other, moved) for pos, other, moved in removed_located]
    candidates.sort(key=lambda item: item[0])
    if play_index is not None and not removed_unlocated and 0 <= play_index < len(candidates):
        _, live_t, other, moved = candidates[play_index]
        if live_t is not None:
            return live_t
        assert other is not None
        _hand_over(anchor, other, moved)
        return None
    if live_times and (play_index is None or not removed_unlocated):
        return min(live_times, key=lambda t: abs(t - guess))
    if removed_located or removed_unlocated:
        _, other, moved = (
            removed_located[0] if removed_located else ((0.0, 0.0), *removed_unlocated[0])
        )
        _hand_over(anchor, other, moved)
        return None
    return guess
