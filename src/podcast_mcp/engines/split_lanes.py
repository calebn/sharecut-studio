"""Which lane of a speaker split carries the shared recording where.

Every lane of a split plays the same recording and is muted wherever another lane has the
audio. Read as separate microphones, the lanes hold every sound several times: each lane's
file carries the other speakers in full. These helpers say which stretches a lane has given
to another one, so a reader hears each sound once, on the lane that plays it.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Collection, Iterator, Sequence
from itertools import chain

from podcast_mcp.models import (
    Clip,
    ClipMuteRegion,
    EpisodeProject,
    SpeakerSplit,
    SpeakerTurnRecord,
    Track,
    TranscriptWord,
)
from podcast_mcp.util.batch_scope import frozen
from podcast_mcp.util.intervals import intersect_intervals, merge_intervals, subtract_intervals

Span = tuple[float, float]
SPLIT_FADE_MS = 20
"""Hand-over fade: long enough not to click, short next to a syllable."""


def split_for_track(project: EpisodeProject, track_id: str) -> SpeakerSplit | None:
    """The split ``track_id`` is a lane of, if any."""
    return next(
        (
            split
            for split in project.editorial.speaker_splits
            if track_id in split.lanes or track_id == split.crosstalk_lane
        ),
        None,
    )


def split_lane_ids(split: SpeakerSplit) -> set[str]:
    lanes = set(split.lanes)
    if split.crosstalk_lane is not None:
        lanes.add(split.crosstalk_lane)
    return lanes


_LEFT = "~left"


def left_name(track_id: str) -> str:
    """What stands for a track that left, so nothing of it goes to a new one with the same id."""
    return f"{track_id}{_LEFT}"


def without_left_name(text: str) -> str:
    """*text* with the id that the track had."""
    return text.replace(_LEFT, "")


def leave_split(project: EpisodeProject, track_id: str) -> None:
    """Take a track that plays another recording now, or is about to be removed, out of its split.

    The split goes on saying which seconds were this speaker's, under a name no track can have,
    so the lanes left don't take over the words.
    """
    split = split_for_track(project, track_id)
    if split is None:
        return
    gone = left_name(track_id)
    split.lanes = [gone if lane == track_id else lane for lane in split.lanes]
    if split.crosstalk_lane == track_id:
        split.crosstalk_lane = gone
    for turn in split.turns:
        turn.speakers = [gone if lane == track_id else lane for lane in turn.speakers]


def plays_split_recording(project: EpisodeProject, split: SpeakerSplit, track: Track) -> bool:
    """Whether a lane still plays the recording that was split, or a cleaned copy of it.

    A copy is another file, and keeps the lane's mutes where the others speak. A lane that was
    given a recording of its own before :func:`leave_split` existed has none of them.
    """
    if track.media is None:
        return False
    if track.media.path == split.media_path:
        return True
    others = [
        span for lane, spans in owned_spans(split).items() if lane != track.id for span in spans
    ]
    clips = [c for c in project.clips if c.track_id == track.id and c.source_id is None]
    there = intersect_intervals(
        merge_intervals(others), merge_intervals([(c.source_start, c.source_end) for c in clips])
    )
    muted = intersect_intervals(there, _muted_everywhere(project, track.id))
    # A cough muted by hand doesn't make it a copy.
    return bool(muted) and 2 * _length(muted) >= _length(there)


def _length(spans: Sequence[Span]) -> float:
    return sum(end - start for start, end in spans)


def _turn_owners(split: SpeakerSplit, turn: SpeakerTurnRecord) -> list[str]:
    if turn.crosstalk and split.crosstalk_lane is not None:
        return [split.crosstalk_lane]
    if split.crosstalk_mode == "both":
        return turn.speakers
    return turn.speakers[:1]


def owned_spans(split: SpeakerSplit) -> dict[str, list[Span]]:
    """Source spans each lane plays, from the split's turns and crosstalk mode."""
    owned: dict[str, list[Span]] = {lane: [] for lane in split.lanes}
    if split.crosstalk_lane is not None:
        owned[split.crosstalk_lane] = []
    for turn in split.turns:
        for lane in _turn_owners(split, turn):
            owned[lane].append((turn.start_s, turn.end_s))
    return {lane: merge_intervals(spans) for lane, spans in owned.items()}


def nominal_mute_span(region: ClipMuteRegion) -> Span:
    """The span a split's mute stands for, without the halves of its centred fades."""
    start = region.start_s + region.fade_out_ms / 2000.0
    end = region.end_s - region.fade_in_ms / 2000.0
    if end <= start + 1e-9:
        return (region.start_s, region.end_s)
    return (start, end)


def silent_spans(clip: Clip) -> list[Span]:
    """Where ``clip`` is silent, as the render joins its mutes: touching ones have no fade between."""
    joined: list[ClipMuteRegion] = []
    hard = [region for region in clip.mute_regions if region.gain_db is None]
    for region in sorted(hard, key=lambda r: (r.start_s, r.end_s)):
        last = joined[-1] if joined else None
        if last is None or region.start_s > last.end_s + 1e-6:
            joined.append(region)
        elif region.end_s > last.end_s:
            ends = {"end_s": region.end_s, "fade_in_ms": region.fade_in_ms}
            joined[-1] = last.model_copy(update=ends)
    return [nominal_mute_span(region) for region in joined]


def _muted_everywhere(project: EpisodeProject, track_id: str) -> list[Span]:
    """Where ``track_id`` never plays its recording: muted on every one of its clips there."""
    clips = [c for c in project.clips if c.track_id == track_id and c.source_id is None]
    mutes = [silent_spans(clip) for clip in clips]
    heard = [
        span
        for clip, spans in zip(clips, mutes, strict=True)
        for span in subtract_intervals([(clip.source_start, clip.source_end)], spans)
    ]
    return subtract_intervals(merge_intervals(chain.from_iterable(mutes)), heard)


def _given(project: EpisodeProject, split: SpeakerSplit) -> dict[str, list[Span]]:
    lanes = [t.id for t in project.tracks if t.id in split_lane_ids(split)]
    muted = {lane: _muted_everywhere(project, lane) for lane in lanes}
    owned = owned_spans(split)
    # What a lane that left the split had is no more another lane's own than before.
    left = merge_intervals([s for lane, spans in owned.items() if lane not in lanes for s in spans])
    given: dict[str, list[Span]] = {}
    for lane in lanes:
        elsewhere = subtract_intervals(intersect_intervals(muted[lane], left), owned[lane])
        for other in lanes:
            if other != lane:
                theirs = subtract_intervals(muted[lane], muted[other])
                theirs += intersect_intervals(muted[lane], owned[other])
                # Crosstalk that both lanes play is not given away: a mute there is the user's.
                shared = intersect_intervals(owned[lane], owned[other])
                elsewhere += subtract_intervals(merge_intervals(theirs), shared)
        given[lane] = merge_intervals(elsewhere)
    return given


def given_spans(project: EpisodeProject, track_id: str) -> list[Span]:
    """Source spans of ``track_id``'s own recording that another lane of its split has.

    The lane is muted there and another lane is open, or was open until its own words were
    muted. Empty for a track that is no split lane, and for a mute the user made in the
    lane's own words, whose sound stays this lane's.
    """
    split = split_for_track(project, track_id)
    if split is None:
        return []
    spans = frozen(
        ("split_given_spans", id(project), split.id),
        lambda: _given(project, split),
        keep=project,
    )
    return spans.get(track_id, [])


def without_given(project: EpisodeProject, track_id: str, spans: list[Span]) -> list[Span]:
    """``spans`` that ``track_id`` is silent in, less those where another split lane plays.

    The halves of the fades at a hand-over go with it: both lanes sum to the recording there.
    """
    given = given_spans(project, track_id)
    if not given:
        return spans
    reach = SPLIT_FADE_MS / 2000.0 + 1e-6
    return subtract_intervals(spans, [(lo - reach, hi + reach) for lo, hi in given])


def word_middle(word: TranscriptWord) -> float:
    """The source second that says whose word it is."""
    return (word.start + max(word.end, word.start)) / 2.0


def word_owner(project: EpisodeProject, split: SpeakerSplit) -> Callable[[float], str]:
    """Names the lane whose transcript has the word with its middle at a source second.

    That is the most likely speaker of its turn, also where another lane plays the crosstalk.
    Turns that an older version left behind after a move give way to the lane that plays.
    """
    starts = [turn.start_s for turn in split.turns]
    given = {t.id: given_spans(project, t.id) for t in project.tracks if t.id in split.lanes}

    def lane_at(at: float) -> str:
        if not split.turns:
            return split.lanes[0]
        turn = split.turns[max(0, bisect_right(starts, at) - 1)]
        owner = turn.speakers[0]
        if turn.crosstalk or not covers(given.get(owner, []), at):
            return owner
        return next((lane for lane, spans in given.items() if not covers(spans, at)), owner)

    return lane_at


def clip_speaker(project: EpisodeProject, split: SpeakerSplit) -> Callable[[Clip], str | None]:
    """Names the lane that has most of the words a clip of the split recording plays, if any.

    Words that several lanes play say little about whose clip it is. Without others it is the
    lane that is silent where the clip is.
    """
    return frozen(
        ("split_clip_speaker", id(project), split.id),
        lambda: _clip_speaker(project, split),
        keep=project,
    )


def _clip_speaker(project: EpisodeProject, split: SpeakerSplit) -> Callable[[Clip], str | None]:
    owner = word_owner(project, split)
    turns = [
        (t.start_s, t.end_s, owner((t.start_s + t.end_s) / 2), len(_turn_owners(split, t)) > 1)
        for t in split.turns
    ]
    starts = [turn[0] for turn in turns]
    lanes = {track.id for track in project.tracks}
    owned = owned_spans(split)
    known: dict[int, tuple[Clip, str | None]] = {}

    def speaker(clip: Clip) -> str | None:
        if (found := known.get(id(clip))) is None:
            found = known[id(clip)] = (clip, most_words(clip))
        return found[1]

    def most_words(clip: Clip) -> str | None:
        alone: dict[str, float] = {}
        together: dict[str, float] = {}
        whole = [(clip.source_start, clip.source_end)]
        for lo, hi in subtract_intervals(whole, silent_spans(clip)):
            first = max(0, bisect_right(starts, lo) - 1)
            for start, end, lane, several in turns[first : bisect_right(starts, hi)]:
                heard = min(end, hi) - max(start, lo)
                if lane in lanes and heard > 0:
                    talks = together if several else alone
                    talks[lane] = talks.get(lane, 0.0) + heard
        if alone or not together:
            return max(alone, key=alone.__getitem__, default=None)
        heard_spans = subtract_intervals(whole, silent_spans(clip))

        def unlike(lane: str) -> tuple[float, float]:
            theirs = intersect_intervals(owned[lane], whole)
            apart = subtract_intervals(heard_spans, theirs) + subtract_intervals(
                theirs, heard_spans
            )
            return round(_length(apart), 1), -together.get(lane, 0.0)

        theirs_too = [
            lane
            for lane in split.lanes
            if lane in lanes and intersect_intervals(owned[lane], heard_spans)
        ]
        return min(theirs_too, key=unlike, default=None)

    return speaker


def covers(spans: Sequence[Span], at: float) -> bool:
    return any(start <= at < end for start, end in spans)


def split_siblings(project: EpisodeProject, track_id: str) -> set[str]:
    """The other lanes of ``track_id``'s speaker split; empty when it is no split lane."""
    split = split_for_track(project, track_id)
    return split_lane_ids(split) - {track_id} if split is not None else set()


def is_sibling_copy(clip: Clip, siblings: Collection[str]) -> bool:
    """Whether ``clip`` is only a sibling's copy of the split recording.

    It is muted wherever this lane talks, so it is no second place for this lane's words.
    Audio pasted onto a sibling names its source, and is one.
    """
    return clip.track_id in siblings and clip.source_id is None


def clips_but_split_siblings(project: EpisodeProject, track_id: str) -> Iterator[Clip]:
    """Every clip but the :func:`split_siblings`' own copies of ``track_id``'s recording."""
    siblings = split_siblings(project, track_id)
    return (c for c in project.clips if not is_sibling_copy(c, siblings))
