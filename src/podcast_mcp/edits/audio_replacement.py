"""Replacing a track's audio: the new file plays where the old one did."""

from __future__ import annotations

from collections.abc import Collection
from typing import TypeVar

from podcast_mcp.edits.camera_places import (
    cameras_to_sync,
    carry_places,
    places_before,
    set_aside_places,
)
from podcast_mcp.edits.extracted_bed import clear_extracted_bed
from podcast_mcp.edits.handed_words import hand_words_on
from podcast_mcp.edits.insert_anchor import let_go_of_track
from podcast_mcp.engines.alignment_key import forget_ingest_alignment
from podcast_mcp.engines.clips_ops import (
    clips_for_track,
    set_track_clips,
)
from podcast_mcp.engines.split_lanes import leave_split
from podcast_mcp.engines.track_media import (
    apply_full_span_media_asset,
    record_audio,
    refresh_timeline_duration,
    register_media_sources,
)
from podcast_mcp.engines.transcript_sync import archive_unplayed_words
from podcast_mcp.models import (
    AppliedEditRecord,
    Clip,
    CommentSourceAnchor,
    EdgeFade,
    EditDecision,
    EditTimebase,
    EpisodeProject,
    InsertAnchor,
    MediaAsset,
    ReinsertClips,
    RejoinSplit,
    SourceEdge,
    SplitClipPair,
    Track,
    TrackRole,
    UnmuteSource,
    UnmuteSpan,
)
from podcast_mcp.models.social import SUGGESTED_TITLE_MAX
from podcast_mcp.util.text import truncate_at_word

_Anchor = TypeVar("_Anchor", CommentSourceAnchor, InsertAnchor)
_Part = TypeVar("_Part", EdgeFade, SourceEdge, SplitClipPair, UnmuteSpan)

_SHORTEST_S = 0.01
"""What the new file must hold of a clip for the clip to play."""

SAME_LENGTH_S = 1.0
"""How far the lengths of a recording and a cleaned copy of it may be apart."""


def replace_track_audio(
    project: EpisodeProject, track: Track, media: MediaAsset, *, later_sec: float | None = None
) -> list[str]:
    """Attach *media* to *track*, in place of the file it played.

    A file as long as the old one is a copy of it, cleaned for example: the track keeps its
    cuts, places, mutes, fades and clock correction, and earlier cuts bring back the new file's
    audio. Any other file is another recording, so the track starts over with one full-span
    clip, and what was found in the old one leaves with it. So does a track whose clips name
    several recordings of their own.

    A camera in step with the old file is in step with a copy too that has the same sound
    *later_sec* later. Without that, which only the two sounds tell, or with another recording it
    has to be synced again: the names of those cameras are returned.
    """
    cameras = places_before(project, track.id)
    own = project.equivalent_source_ids(track.id, None) | {None}
    clips = clips_for_track(project, track.id)
    handed = hand_words_on(project, track.id)
    if not _is_copy(project, track, clips, own, media):
        another = _seconds_apart(track, media) > SAME_LENGTH_S
        if track.media is not None or clips:
            _forget_old_recording(project, track.id)
            _settle_social_clips(project, track.id, words_left=another)
        if another:
            project.transcripts = [t for t in project.transcripts if t.key != (track.id, None)]
        apply_full_span_media_asset(project, track, media)
        archive_unplayed_words(project, handed)
        set_aside_places(project, cameras)
        return cameras_to_sync(project, cameras)
    end = float(media.duration_sec or 0.0)
    track.media = media
    set_track_clips(project, track.id, [_playing(clip, own, end) for clip in clips])
    editorial = project.editorial
    for waiting in editorial.session_suggestions:
        waiting.anchor = waiting.anchor and _renamed_anchor(waiting.anchor, track.id, own)
        waiting.end_anchor = waiting.end_anchor and _renamed_anchor(
            waiting.end_anchor, track.id, own
        )
    editorial.edit_log = [_renamed(record, track.id, own, end) for record in editorial.edit_log]
    for comment in project.review.comments:
        comment.source_anchors = [_renamed_anchor(a, track.id, own) for a in comment.source_anchors]
        for mention in comment.time_mentions:
            mention.source_anchors = [
                _renamed_anchor(a, track.id, own) for a in mention.source_anchors
            ]
    refresh_timeline_duration(project)
    register_media_sources(project)
    record_audio(project, media.path)
    if handed:
        own_words = {t.key for t in project.transcripts if t.track_id == track.id}
        archive_unplayed_words(project, handed | own_words)
    carry_places(project, cameras, media.path, later_sec)
    set_aside_places(project, cameras)
    return cameras_to_sync(project, cameras)


def _forget_old_recording(project: EpisodeProject, track_id: str) -> None:
    """Take out what was found or measured in the track's old recording, or names its seconds.

    Call it while the track's clips are still in ``project``.
    """
    editorial = project.editorial
    project.edit_decisions = [
        edit for edit in project.edit_decisions if edit.applied or not _found_on(edit, track_id)
    ]
    editorial.sound_actions = [row for row in editorial.sound_actions if row.track_id != track_id]
    leave_split(project, track_id)
    let_go_of_track(project, track_id)
    forget_ingest_alignment(project, track_id)
    clear_extracted_bed(project, track_id)
    track = project.track_by_id(track_id)
    if track is not None:
        track.balance_basis = None
    if track is not None and track.role == TrackRole.DIALOGUE:
        # Both follow one voice: how loud it was, and the words that were ridden up or down.
        track.gain_db = 0.0
        project.automation_envelopes = [
            row
            for row in project.automation_envelopes
            if row.track_id != track_id or not row.is_volume
        ]


def _settle_social_clips(project: EpisodeProject, track_id: str, *, words_left: bool) -> None:
    """Have a person look again at the track's clips, and drop what was suggested from old words."""
    kept = []
    for clip in project.social_clip_candidates:
        if clip.track_id == track_id:
            excerpt = clip.transcript_excerpt
            if words_left and excerpt is not None:
                if not clip.approved:
                    continue
                if clip.title_suggestion == truncate_at_word(excerpt, SUGGESTED_TITLE_MAX):
                    clip.title_suggestion = None
                clip.transcript_excerpt = clip.caption_suggestion = None
            clip.approved, clip.review_required, clip.exported_path = False, True, None
        kept.append(clip)
    project.social_clip_candidates = kept


def _found_on(edit: EditDecision, track_id: str) -> bool:
    """Whether a waiting ``edit`` was made for this track's recording, and not for the show."""
    if edit.command_proposal is not None:
        return False
    if edit.timebase == EditTimebase.SOURCE:
        return edit.track_id == track_id
    named = edit.exact_range.track_ids if edit.exact_range is not None else edit.track_ids
    return all(name == track_id for name in named or (edit.track_id,))


def _seconds_apart(track: Track, media: MediaAsset) -> float:
    """How far the lengths of *media* and the track's own file are apart; 0 when one is unknown."""
    old_end = track.media.duration_sec if track.media is not None else None
    end = media.duration_sec
    return abs(end - old_end) if old_end and end else 0.0


def _is_copy(
    project: EpisodeProject,
    track: Track,
    clips: list[Clip],
    own: Collection[str | None],
    media: MediaAsset,
) -> bool:
    """Whether *media* can play wherever the track's own file did."""
    old_end = track.media.duration_sec if track.media is not None else None
    end = media.duration_sec
    if not old_end or not end or _seconds_apart(track, media) > SAME_LENGTH_S:
        return False
    reads = [clip for clip in clips if clip.source_id in own]
    if not reads or (len(reads) < len(clips) and all(clip.source_id for clip in reads)):
        return False
    starts = [clip.source_start for clip in reads]
    if end >= old_end:
        return max(starts) < end
    edges = [
        edge.sec
        for record in project.editorial.edit_log
        if isinstance(record.inverse, ReinsertClips)
        for seam in record.inverse.tracks
        if seam.track_id == track.id
        for edge in (seam.pre, seam.post)
        if edge is not None and edge.source_id in own
    ]
    # Restore finds a cut by the clips beside it, so those have to be in the new file.
    return max([*edges, *starts]) <= end - _SHORTEST_S


def _playing(clip: Clip, own: Collection[str | None], end: float) -> Clip:
    """*clip* playing the new file, *end* seconds long, if it played the old one."""
    if clip.source_id not in own:
        return clip
    update: dict[str, object] = {"source_id": None}
    if clip.source_end > end:
        last = _last_second(clip, end)
        length_ms = int((last - clip.source_start) * 1000)
        update["source_end"] = last
        update["fade_in_ms"] = min(clip.fade_in_ms, length_ms)
        update["fade_out_ms"] = min(clip.fade_out_ms, length_ms)
        update["timing"] = clip.timing and clip.timing.sliced(clip.source_start, last)
    # Room tone past the end isn't there any more, so such a mute is silent instead.
    update["mute_regions"] = [
        region.model_copy(update={"fill": None})
        if region.fill and region.fill.source_id is None and region.fill.end_s > end
        else region
        for region in clip.mute_regions
    ]
    return clip.model_copy(update=update)


def _last_second(clip: Clip, end: float) -> float:
    for step in clip.timing.steps if clip.timing else []:
        if step.at < end < step.at - step.delta_sec:
            return step.at  # The file is over inside a span the clip skips.
    return end


def _renamed_anchor(anchor: _Anchor, track_id: str, own: Collection[str | None]) -> _Anchor:
    if anchor.track_id != track_id or anchor.source_id not in own:
        return anchor
    return anchor.model_copy(update={"source_id": None})


def _renamed(
    record: AppliedEditRecord, track_id: str, own: Collection[str | None], end: float
) -> AppliedEditRecord:
    """*record* with the new file in the track's part of what Restore puts back."""

    def named(part: _Part) -> _Part:
        return part.model_copy(update={"source_id": None}) if part.source_id in own else part

    inverse = record.inverse
    update: dict[str, object]
    if isinstance(inverse, UnmuteSource):
        update = {"spans": [named(s) if s.track_id == track_id else s for s in inverse.spans]}
    elif isinstance(inverse, RejoinSplit):
        update = {"pairs": [named(p) if p.track_id == track_id else p for p in inverse.pairs]}
    elif isinstance(inverse, ReinsertClips):
        update = {
            "tracks": [
                seam.model_copy(
                    update={
                        "pre": seam.pre and named(seam.pre),
                        "post": seam.post and named(seam.post),
                        "removed": [
                            _playing(clip, own, end)
                            for clip in seam.removed
                            if clip.source_id not in own or clip.source_start <= end - _SHORTEST_S
                        ],
                    }
                )
                if seam.track_id == track_id
                else seam
                for seam in inverse.tracks
            ],
            "edges": [named(e) if e.track_id == track_id else e for e in inverse.edges],
            "anchors": [
                a.model_copy(update={"source": named(a.source)})
                if a.source is not None and a.track_id == track_id
                else a
                for a in inverse.anchors
            ],
        }
    else:
        return record
    return record.model_copy(update={"inverse": inverse.model_copy(update=update)})
