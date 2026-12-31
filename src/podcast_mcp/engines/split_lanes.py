"""Which lane of a speaker split carries the shared recording where.

Every lane of a split plays the same recording and is muted wherever another lane has the
audio. Read as separate microphones, the lanes hold every sound several times: each lane's
file carries the other speakers in full. These helpers say which stretches a lane has given
to another one, so a reader hears each sound once, on the lane that plays it.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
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
_EDGE_SEC = 2e-6
_SNAP_SEC = SPLIT_FADE_MS / 2000.0 + 1e-4
"""A mute made along words ends where the hand-over's fade has its middle."""
MIN_PART_SEC = 0.001
"""A shorter part of a word on another lane is only rounding."""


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


def hand_over_mute(span: Span, duration: float, fade_ms: int) -> ClipMuteRegion:
    """A mute whose fades are centred on the span's edges; none at the media's ends."""
    half = fade_ms / 2000.0
    start, end = span
    at_start, at_end = start <= 1e-9, end >= duration - 1e-9
    return ClipMuteRegion(
        start_s=start if at_start else max(0.0, start - half),
        end_s=end if at_end else end + half,
        fade_out_ms=0 if at_start else fade_ms,
        fade_in_ms=0 if at_end else fade_ms,
    )


def given_away(split: SpeakerSplit, lane: str) -> list[ClipMuteRegion]:
    """The mutes that the split itself has on ``lane``: wherever the others own the audio."""
    duration = max((turn.end_s for turn in split.turns), default=0.0)
    away = subtract_intervals([(0.0, duration)], owned_spans(split)[lane]) if duration else []
    return [hand_over_mute(span, duration, SPLIT_FADE_MS) for span in away]


def hand_overs(split: SpeakerSplit) -> list[float]:
    """The seconds of the recording where a lane starts or stops playing it, in order."""
    return sorted({at for spans in owned_spans(split).values() for span in spans for at in span})


def words_in(project: EpisodeProject, track_id: str, spans: Iterable[Span]) -> list[Span]:
    """The whole spans of ``track_id``'s own words that have their middle in ``spans``."""
    transcript = project.transcript_for_source(track_id, None)
    if transcript is None:
        return []
    within = list(spans)
    return [
        (word.start, word.end)
        for word in transcript.words
        if not word.suppressed
        and word.end > word.start
        and any(lo <= (word.start + word.end) / 2 < hi for lo, hi in within)
    ]


def mend_hand_overs(project: EpisodeProject, clip: Clip) -> None:
    """Give ``clip``'s mutes back the exact hand-overs, once a mute beside them is taken back.

    A mute joins the hand-over it touches or replaces its room tone, and Restore leaves alone
    what the split silences. Left like that, the lanes would no longer sum to the recording.
    """
    split = split_for_track(project, clip.track_id)
    if split is None or clip.source_id is not None or not clip.mute_regions:
        return
    given = given_away(split, clip.track_id)
    starts, ends = [r.start_s for r in given], [r.end_s for r in given]

    def edge(times: list[float], at: float) -> int | None:
        index = bisect_left(times, at - _SNAP_SEC)
        return index if index < len(times) and times[index] <= at + _SNAP_SEC else None

    mended: list[ClipMuteRegion] = []
    for region in sorted(clip.mute_regions, key=lambda r: (r.start_s, r.end_s)):
        if region.gain_db is None:
            fixed: dict[str, float] = {}
            if (first := edge(starts, region.start_s)) is not None:
                fixed |= {"start_s": starts[first], "fade_out_ms": given[first].fade_out_ms}
            if (last := edge(ends, region.end_s)) is not None:
                fixed |= {"end_s": ends[last], "fade_in_ms": given[last].fade_in_ms}
            region = region.model_copy(update=fixed)
            around = bisect_right(starts, region.start_s) - 1
            before = mended[-1] if mended else None
            if (
                before is not None
                and before.gain_db is None
                and around >= 0
                and starts[around] <= before.start_s
                and region.end_s <= ends[around]
                and region.start_s <= before.end_s + _EDGE_SEC
            ):
                # Two parts of one hand-over: the longer one has the tone that it was made with.
                longer = max(before, region, key=lambda r: r.end_s - r.start_s)
                ends_as = {"end_s": region.end_s, "fade_in_ms": region.fade_in_ms}
                mended[-1] = before.model_copy(update={**ends_as, "fill": longer.fill})
                continue
        mended.append(region)
    clip.mute_regions = mended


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
    given = _given_with_fades(project, track_id)
    return subtract_intervals(spans, given) if given else spans


def _given_with_fades(project: EpisodeProject, track_id: str) -> list[Span]:
    reach = SPLIT_FADE_MS / 2000.0 + 1e-6
    return [(lo - reach, hi + reach) for lo, hi in given_spans(project, track_id)]


def own_silence(project: EpisodeProject, track_id: str) -> Callable[[Span], list[Span]]:
    """:func:`without_given` of one span at a time, for a reader of thousands of mutes."""
    given = merge_intervals(_given_with_fades(project, track_id))
    starts, ends = [lo for lo, _ in given], [hi for _, hi in given]

    def own(span: Span) -> list[Span]:
        near = given[bisect_right(ends, span[0]) : bisect_left(starts, span[1])]
        return subtract_intervals([span], near) if near else [span]

    return own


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


def recording_lanes(project: EpisodeProject, track_id: str) -> list[str]:
    """The lanes of ``track_id``'s speaker split that play the split recording, itself included.

    Empty when it is no split lane, or was given another recording since.
    """
    split = split_for_track(project, track_id)
    if split is None:
        return []
    ids = split_lane_ids(split)
    lanes = [
        t.id for t in project.tracks if t.id in ids and plays_split_recording(project, split, t)
    ]
    return lanes if track_id in lanes else []


def part_on_lane(
    project: EpisodeProject, lane: str, speaker: str, spans: Sequence[Span]
) -> list[Span]:
    """What of ``spans``, said by the split lane ``speaker``, its sibling ``lane`` plays.

    A word at a hand-over begins on one lane and ends on the next, and crosstalk can play on
    both. What the others say there in words of their own is not part of it.
    """
    heard = subtract_intervals(merge_intervals(spans), given_spans(project, lane))
    if not heard:
        return []
    others = [
        (word.start, word.end)
        for other in recording_lanes(project, speaker)
        if other != speaker
        and (transcript := project.transcript_for_source(other, None)) is not None
        for word in transcript.words
        if not (word.suppressed or word.ignored) and word.end > word.start
    ]
    return [(lo, hi) for lo, hi in subtract_intervals(heard, others) if hi - lo > MIN_PART_SEC]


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
