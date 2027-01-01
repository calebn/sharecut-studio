"""Merge one lane of a speaker split into another: one person had got two.

Everything the lane has goes to the other one, as :func:`move_lane_spans` gives a line, and the
empty lane goes away. Where both play the same crosstalk it plays once afterwards.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cached_property
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.envelope_follow import levels_follow_line
from podcast_mcp.edits.join_splice_dsp import is_room_tone_pad_clip
from podcast_mcp.edits.lane_merge_records import (
    LanesBefore,
    Merged,
    WordPlaces,
    follow_records,
)
from podcast_mcp.edits.lane_mutes import add_mutes, open_span, quieted
from podcast_mcp.edits.lane_pieces import Lane, aloud, in_step, make_room, swap_line, times_heard
from podcast_mcp.edits.lane_waiting import point_ranges_at_lanes, waiting_ranges
from podcast_mcp.edits.speaker_split import (
    lane_media_duration,
    move_in_cuts,
    move_lane_spans,
    moved_spans,
    split_lane,
    split_of_lanes,
)
from podcast_mcp.edits.track_removal import drop_track
from podcast_mcp.engines.clips_ops import set_track_clips
from podcast_mcp.engines.render_invalidations import record_invalidation
from podcast_mcp.engines.room_tone_pads import logged_pad_spans
from podcast_mcp.engines.split_lanes import SPLIT_FADE_MS, owned_spans, silent_spans, word_middle
from podcast_mcp.engines.transcript_sync import all_words, set_all_words
from podcast_mcp.models import (
    Clip,
    ClipMuteRegion,
    EpisodeProject,
    SpeakerSplit,
    Track,
    Transcript,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.intervals import intersect_intervals, merge_intervals, subtract_intervals
from podcast_mcp.util.timebase import clock_label

_LEAST_SEC = 1e-6
_TOUCH_SEC = 1e-3
_EVERYTHING = (0.0, math.inf)

Span = tuple[float, float]


def merge_lane(
    project: EpisodeProject, from_lane: str, to_lane: str, *, defaults: EffectiveConfig
) -> dict[str, Any]:
    """Give ``to_lane`` everything ``from_lane`` has, and take ``from_lane`` out of ``project``.

    Crosstalk between the two alone is one person now, so the shared crosstalk lane gives it to
    ``to_lane`` too. A recording that is on one track again is no longer split.
    """
    split = split_of_lanes(project, from_lane, to_lane)
    if to_lane == split.crosstalk_lane:
        raise CodedValueError(
            "The Crosstalk track has what several people say at the same time. Merge it into one "
            "speaker's track instead.",
            code="speaker_merge_lane_crosstalk",
        )
    gone, words = [from_lane], _fold(project, split, from_lane, to_lane, defaults)
    if from_lane == split.crosstalk_lane:
        _without_crosstalk_lane(split, to_lane)
    else:
        split.lanes = [lane for lane in split.lanes if lane != from_lane]
        own = _one_person(project, split, from_lane, to_lane)
        shared = split.crosstalk_lane
        if shared is not None and len(split.lanes) == 1:
            if project.track_by_id(shared) is not None:
                words += _fold(project, split, shared, to_lane, defaults)
                gone.append(shared)
            _without_crosstalk_lane(split, to_lane if shared in gone else shared)
        elif shared is not None:
            words += _hand_crosstalk(project, split, (shared, to_lane), own, defaults)
    ended = set(split.lanes) == {to_lane}
    if ended:
        project.editorial.speaker_splits.remove(split)
    for lane in gone:
        drop_track(project, lane)
    record_invalidation(project, track_ids=[to_lane, *gone])
    return {
        "from_lane": from_lane,
        "to_lane": to_lane,
        "removed_tracks": gone,
        "words_moved": words,
        "split_ended": ended,
    }


def _one_person(project: EpisodeProject, split: SpeakerSplit, lane: str, to: str) -> list[Span]:
    """Call ``lane`` ``to`` in the turns; the crosstalk of the two that the shared lane plays.

    It is no crosstalk any more, unless the shared lane was removed and nobody plays it.
    """
    shared = split.crosstalk_lane
    left = shared if shared is not None and project.track_by_id(shared) is None else None
    own: list[Span] = []
    for turn in split.turns:
        names = list(dict.fromkeys(to if name == lane else name for name in turn.speakers))
        if turn.crosstalk and len(names) == 1:
            own.append((turn.start_s, turn.end_s))
            names += [left] if left is not None else []
        turn.speakers = names
    return merge_intervals(own) if left is None else []


def _hand_crosstalk(
    project: EpisodeProject,
    split: SpeakerSplit,
    pair: tuple[str, str],
    own: list[Span],
    defaults: EffectiveConfig,
) -> int:
    """Move the ``own`` spans from the shared lane; the count is of the words in the Script."""
    here, there = (split_lane(project, lane, dragged=False) for lane in pair)
    if not moved_spans(project, split, pair[0], own, clips=here.clips):
        return 0
    _make_way(project, here, there, own)
    set_track_clips(project, pair[1], [*there.clips, *there.others])
    with _overlap_said(here, there, own):
        return move_lane_spans(project, pair, own, defaults=defaults, dragged=False)


def _without_crosstalk_lane(split: SpeakerSplit, has: str) -> None:
    """Let ``has`` own the crosstalk that the shared lane played."""
    for turn in split.turns:
        if turn.crosstalk:
            turn.speakers = list(dict.fromkeys([has, *turn.speakers]))
    if has not in split.lanes:  # The shared lane was removed before, with what it played.
        split.lanes = [*split.lanes, has]
    split.crosstalk_lane, split.crosstalk_mode = None, "owner"


def _check(project: EpisodeProject, lane: str, to: str) -> None:
    """Refuse lanes that can't sound as they do now on one track."""
    source, target = project.track_by_id(lane), project.track_by_id(to)
    if source is None or target is None:
        return
    a, b = _name(source), _name(target)
    if source.muted != target.muted:
        silent, heard = (a, b) if source.muted else (b, a)
        raise CodedValueError(
            f"{silent} is muted and {heard} is not. Mute or unmute both tracks, then merge them.",
            code="speaker_merge_lane_muted",
        )
    files = [track.media.path if track.media else None for track in (source, target)]
    if files[0] != files[1]:
        raise CodedValueError(
            f"{a} and {b} play different files. Give both the same file with Replace audio, then "
            "merge them.",
            code="speaker_merge_lane_media",
        )
    for row in project.editorial.session_suggestions:
        on = {take.track_id for take in row.takes}
        if row.status == "pending" and {lane, to} <= on:
            raise CodedValueError(
                f"A recording that waits for your decision has takes for both {a} and {b}. "
                "Accept or skip it, then merge them.",
                code="speaker_merge_lane_session",
            )


def _name(track: Track) -> str:
    return track.speaker or track.label or track.id


def lane_label(project: EpisodeProject, lane: str) -> str:
    track = project.track_by_id(lane)
    return _name(track) if track is not None else lane


def _refuse_overlap(at: float | None) -> CodedValueError:
    when = f", at {clock_label(at)}" if at is not None else ""
    return CodedValueError(
        f"The two tracks play different audio at the same time{when}. Move one of "
        "those clips out of the way, then merge the tracks.",
        code="speaker_merge_lane_overlap",
    )


@contextmanager
def _overlap_said(source: Lane, target: Lane, spans: Sequence[Span]) -> Iterator[None]:
    """Say when the lanes play different audio, for a merge instead of a chosen line."""
    try:
        yield
    except CodedValueError as exc:
        if exc.code != "speaker_move_lane_span_overlap":
            raise
        stays = subtract_intervals([_EVERYTHING], [*target.quiet, *spans])
        busy = [*times_heard(target.clips, stays), *_times_aloud(target.others)]
        raise _refuse_overlap(_clash(times_heard(source.clips, spans), busy)) from exc


def _clash(times: Sequence[Span], busy: Sequence[Span]) -> float | None:
    """When ``times`` are first ``busy``."""
    both = intersect_intervals(merge_intervals(times), merge_intervals(busy))
    return next((start for start, _ in _wide(both, _TOUCH_SEC)), None)


@dataclass(frozen=True)
class _Fold:
    """The stretches of the recording that change lanes, and how long it is."""

    spans: list[Span]
    duration: float

    def near(self, clips: Sequence[Clip]) -> list[Span]:
        """The spans that ``clips`` play, or have a mute over."""
        reach = [(c.source_start, c.source_end) for c in clips]
        reach += [(r.start_s, r.end_s) for c in clips for r in c.mute_regions]
        if not reach:
            return []
        first, last = min(a for a, _ in reach), max(b for _, b in reach)
        return self.spans[bisect_right(self._ends, first) : bisect_left(self._starts, last)]

    @cached_property
    def _starts(self) -> list[float]:
        return [start for start, _ in self.spans]

    @cached_property
    def _ends(self) -> list[float]:
        return [end for _, end in self.spans]


def _hand_over(project: EpisodeProject, fold: _Fold) -> Callable[[Lane, Lane], bool]:
    """What gives the spans to the other lane's clips, as they sound; what is left is dropped."""

    def hand_over(source: Lane, target: Lane) -> bool:
        spans = fold.near([*source.clips, *target.clips])
        carried = [row for c in source.clips for row in quieted([c], fold.near([c]))]
        carried += [
            (clip, [region for region in regions if region.gain_db is not None])
            for c in target.clips
            for clip, regions in quieted([c], fold.near([c]))
        ]
        for span in spans:
            with _overlap_said(source, target, [span]):
                swap_line(source, target, span)
        for clip in target.clips:
            _open_all(project, fold, clip)
        _carry(carried, target.clips)
        return True

    return hand_over


def _silence(clip: Clip, own: Collection[str | None]) -> list[Span]:
    """What ``clip`` can do without: a take has no other speaker, so its mutes are the user's.
    ``own`` names the recording of its track."""
    return silent_spans(clip) if clip.source_id in own else []


def _clear_silence(
    project: EpisodeProject, clips: Sequence[Clip], busy: Sequence[Span]
) -> list[Clip]:
    """``clips`` without what is under ``busy`` times, where they are silent then. Of two clips on
    one track at a time, the render plays only one."""
    out: list[Clip] = []
    own = {
        track: project.equivalent_source_ids(track, None) for track in {c.track_id for c in clips}
    }
    for clip in clips:
        silent = _silence(clip, own[clip.track_id])
        left = make_room([clip], busy, silent)
        if left is None:
            under = intersect_intervals(merge_intervals(times_heard([clip], silent)), busy)
            left = make_room([clip], under, silent)
        out += [clip] if left is None else left
    return out


def _make_way(project: EpisodeProject, source: Lane, target: Lane, spans: Sequence[Span]) -> None:
    """A dragged clip is silent where another speaker talks. Clear it there for the ``spans``."""
    rim = SPLIT_FADE_MS / 2000.0
    busy = merge_intervals([(a - rim, b + rim) for a, b in times_heard(source.clips, spans)])
    target.others = _clear_silence(project, target.others, busy)


def _open_all(project: EpisodeProject, fold: _Fold, clip: Clip) -> None:
    for span in fold.near([clip]):
        open_span(project, clip, span, fold.duration, SPLIT_FADE_MS)


def _carry(carried: Sequence[tuple[Clip, list[ClipMuteRegion]]], clips: Sequence[Clip]) -> None:
    ordered = sorted(clips, key=lambda c: c.source_start)
    starts = [clip.source_start for clip in ordered]
    for was, regions in carried:
        for clip in ordered[: bisect_left(starts, was.source_end)]:
            if clip.source_end > was.source_start and in_step(was, clip):
                add_mutes(clip, regions)


def _heard(clips: Sequence[Clip]) -> list[Span]:
    """The source seconds that ``clips`` play aloud."""
    return merge_intervals([span for clip in clips for span in aloud(clip)])


def _times_aloud(clips: Sequence[Clip]) -> list[Span]:
    return [time for clip in clips for time in times_heard([clip], aloud(clip))]


def _wide(spans: list[Span], least: float) -> list[Span]:
    return [(a, b) for a, b in spans if b - a > least]


def _spans_to_move(
    project: EpisodeProject, split: SpeakerSplit, lanes: tuple[str, str], source: Lane, target: Lane
) -> list[Span]:
    """What ``source`` has that ``target`` doesn't play already.

    Crosstalk that both play has to play at one time: a copy that was nudged is another sound.
    """
    everything = moved_spans(project, split, lanes[0], [_EVERYTHING], clips=source.clips)
    plays = _heard(target.clips)
    both = intersect_intervals(intersect_intervals(everything, plays), _heard(source.clips))
    times = [merge_intervals(times_heard(lane.clips, both)) for lane in (source, target)]
    alone = subtract_intervals(*times)
    if late := _wide(alone, _TOUCH_SEC):
        whole = next(time for time in times[0] if time[0] <= late[0][0] < time[1])
        raise _refuse_overlap(_clash([whole], _times_aloud([*target.clips, *target.others])))
    return _wide(subtract_intervals(everything, plays), _LEAST_SEC)


def _fold(
    project: EpisodeProject, split: SpeakerSplit, lane: str, to: str, defaults: EffectiveConfig
) -> int:
    """Move all of ``lane`` to ``to``; the count is of the words in the Script."""
    _check(project, lane, to)
    pair = (lane, to)
    waiting = waiting_ranges(project, pair)
    source, target = (split_lane(project, name, dragged=False) for name in pair)
    before = LanesBefore.of(project, pair)
    owned = owned_spans(split)
    plays = _heard(target.clips)
    fold_spans = _spans_to_move(project, split, pair, source, target)
    duration = lane_media_duration(project, lane)
    last = max([duration, *(clip.source_end for clip in [*source.clips, *target.clips])])
    fold = _Fold([(a, min(b, last)) for a, b in fold_spans if a < last], duration)
    _refuse_reduced(project, to, fold.spans)
    line = [*times_heard(source.clips, fold.spans), *_times_aloud(source.others)]
    has = subtract_intervals([_EVERYTHING], target.quiet)
    heard = {to: [*times_heard(target.clips, has), *_times_aloud(target.others)]}

    _make_way(project, source, target, fold.spans)
    hand_over = _hand_over(project, fold)
    hand_over(source, target)
    dropped = _hand_others(project, pair, source, target, fold)
    set_track_clips(project, lane, [])
    clips = [clip.model_copy(update={"track_id": to}) for clip in [*target.clips, *target.others]]
    set_track_clips(project, to, clips)
    move_in_cuts(project, pair, fold.spans, hand_over, dragged=False)
    places = _hand_words(project, lane, to, plays)
    levels_follow_line(project, pair, line, heard, defaults)
    point_ranges_at_lanes(project, waiting, pair)
    played = {lane: line, to: heard[to]}
    follow_records(project, Merged(lane, to, places, owned, played, frozenset(dropped), before))
    return places.moved


def _refuse_reduced(project: EpisodeProject, to: str, spans: list[Span]) -> None:
    """Bleed removal took down what the others said, and that is the lane's own voice now."""
    track = project.track_by_id(to)
    if track is None or track.debleed is None:
        return
    lowered = [(span.start_s, span.end_s) for span in track.debleed.spans]
    if _wide(intersect_intervals(merge_intervals(lowered), spans), _TOUCH_SEC):
        raise CodedValueError(
            f"Bleed removal on {_name(track)} lowers words that would move there. Turn bleed "
            "removal off for that track, then merge.",
            code="speaker_merge_lane_debleed",
        )


def _times(clips: Sequence[Clip]) -> list[Span]:
    return [(clip.timeline_start, clip.timeline_end) for clip in clips]


def _hand_others(
    project: EpisodeProject, pair: tuple[str, str], source: Lane, target: Lane, fold: _Fold
) -> list[str]:
    """Move the takes, added sounds and room tone of ``source``; the ids of the clips dropped.

    A cut left room tone on both lanes, and one of them is enough: the one that is heard.
    """
    pads = {lane: logged_pad_spans(project, lane) for lane in pair}

    def is_pad(clip: Clip) -> bool:
        return is_room_tone_pad_clip(clip, clip.track_id, pad_spans=pads[clip.track_id])

    own = project.equivalent_source_ids(pair[1], None)
    for clip in [*target.others, *source.others]:
        if clip.source_id in own and is_pad(clip):
            _open_all(project, fold, clip)
    quiet = subtract_intervals(list(target.quiet), fold.spans)
    talks = merge_intervals(times_heard(target.clips, subtract_intervals([_EVERYTHING], quiet)))
    dropped: list[str] = []
    stay, come = list(target.others), list[Clip]()
    for clip in sorted(source.others, key=lambda c: c.timeline_start):
        times = _times([clip])
        rivals = [c for c in stay if _wide(intersect_intervals(times, _times([c])), _TOUCH_SEC)]
        under = _wide(intersect_intervals(times, talks), 2 * _TOUCH_SEC)
        if is_pad(clip) and (under or any(_heard([rival]) for rival in rivals)):
            dropped.append(clip.id)
            continue
        pads_there = [rival for rival in rivals if is_pad(rival)]
        dropped += [rival.id for rival in pads_there]
        kept = [rival for rival in rivals if rival not in pads_there]
        busy = merge_intervals([*talks, *_times_aloud(kept)])
        # A dragged clip is silent where another speaker talks, and something else can play there.
        silent = _silence(clip, project.equivalent_source_ids(clip.track_id, None))
        pieces = make_room([clip], busy, silent)
        if pieces is None:
            raise _refuse_overlap(_clash(_times_aloud([clip]), busy))
        stay = [
            *(c for c in stay if c not in rivals),
            *_clear_silence(project, kept, _times(pieces)),
        ]
        come += pieces
    busy = merge_intervals(_times(come))
    cleared = make_room(target.clips, busy, quiet)
    if cleared is None:
        raise _refuse_overlap(_clash(busy, talks))
    target.clips, target.others = _clear_silence(project, cleared, _times(stay)), [*stay, *come]
    return dropped


def _hand_words(project: EpisodeProject, lane: str, to: str, plays: Sequence[Span]) -> WordPlaces:
    """Give ``to`` the words of every recording that ``lane`` has, cut ones as cut."""
    primary = (project.transcript_for_source(lane, None), project.transcript_for_source(to, None))
    places = WordPlaces.before(project, (lane, to))
    starts = [start for start, _ in plays]
    moved = 0

    def played(at: float) -> bool:
        n = bisect_right(starts, at) - 1
        return n >= 0 and at < plays[n][1]

    for said in [t for t in project.transcripts if t.track_id == lane]:
        own = said is primary[0]
        there: Transcript | None = (
            primary[1]
            if own
            else next((t for t in project.transcripts if t.key == (to, said.source_id)), None)
        )
        moved += len(said.words)
        if there is None:
            said.track_id = to
            continue
        has = all_words(there)
        # A lane that plays the crosstalk still has a word that a gap took off the other one.
        comes = [(w, cut and not (own and played(word_middle(w)))) for w, cut in all_words(said)]
        if not own:  # Both lanes can have a copy of one added recording.
            comes = [
                (w, cut)
                for w, cut in comes
                if not any(h.start <= word_middle(w) <= h.end for h, _ in has)
            ]
        set_all_words(there, sorted([*has, *comes], key=lambda entry: entry[0].start))
        set_all_words(said, [])
    return places.after(project, to, moved)
