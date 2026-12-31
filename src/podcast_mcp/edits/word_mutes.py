"""Mute or lower a word on every lane of a speaker split that plays some of it.

The lanes play one recording and hand it over between words at best, so a word can begin on
one lane and end on the next. A mute drawn on one lane stays there; one that names words
goes with their sound.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence

from podcast_mcp.edits.cut_policy import is_non_speech_sound
from podcast_mcp.edits.speaker_split import own_clips
from podcast_mcp.edits.tighten_reasons import is_filler_reason
from podcast_mcp.engines.mute_regions import add_source_mute
from podcast_mcp.engines.split_lanes import (
    MIN_PART_SEC,
    Span,
    part_on_lane,
    recording_lanes,
    without_given,
    words_in,
)
from podcast_mcp.models import Clip, ClipMuteRegion, EditDecision, EpisodeProject, UnmuteSpan
from podcast_mcp.util.intervals import subtract_intervals


def spans_meant(project: EpisodeProject, edit: EditDecision) -> list[Span]:
    """What a mute in recording seconds is about: the sound it names, or the words it covers."""
    span = (edit.start, edit.end)
    if is_filler_reason(edit.reason) or is_non_speech_sound(edit.reason):
        return [span]
    return words_in(project, edit.track_id, [span]) if edit.track_id else []


def clip_place(clip: Clip) -> float:
    """Where the clip has second 0 of its recording, so clips that play in step compare equal."""
    return round(clip.timeline_start - clip.source_start * clip.time_scale, 3)


def mute_on_siblings(
    project: EpisodeProject,
    published: EpisodeProject,
    track_id: str,
    source_id: str | None,
    spans: Sequence[Span],
    look: ClipMuteRegion,
    *,
    places: Collection[float] = (),
) -> list[UnmuteSpan]:
    """Give the other lanes of ``track_id``'s split a mute like ``look`` for their part of ``spans``.

    Returns what Restore opens again: not what a hand-over silences anyway. ``places`` keeps to
    the clips that play in step with the ones the words were chosen in, where a lane has any.
    """
    lanes = recording_lanes(published, track_id) if spans else []
    if not lanes or source_id not in published.equivalent_source_ids(track_id, None):
        return []
    opens: list[UnmuteSpan] = []
    for lane in lanes:
        if lane == track_id:
            continue
        clips = own_clips(project, lane)
        clips = [clip for clip in clips if clip_place(clip) in places] or clips
        for lo, hi in part_on_lane(published, lane, track_id, spans):
            written: list[Span] = []
            for clip in clips:
                hard = [(r.start_s, r.end_s) for r in clip.mute_regions if r.gain_db is None]
                parts = subtract_intervals([(lo, hi)], hard) if look.gain_db else [(lo, hi)]
                for start, end in parts:
                    region = look.model_copy(update={"start_s": start, "end_s": end})
                    if end - start > MIN_PART_SEC and add_source_mute(clip, region):
                        written.append((start, end))
            back = list(dict.fromkeys(written))
            if look.gain_db is None:  # A lowered part stops where the hand-over's mute begins.
                back = without_given(published, lane, back)
            opens += [UnmuteSpan(track_id=lane, start=start, end=end) for start, end in back]
    return opens
