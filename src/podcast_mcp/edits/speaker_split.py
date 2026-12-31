"""Split one recording of several speakers into a lane per speaker (#1095).

Every lane plays the same media through copies of the original lane's clips; nothing
is decoded or written. Each lane is muted (``Clip.mute_regions``) wherever it does not
own the audio. Ownership comes from the speaker turns, which cover the recording
without gaps, so outside crosstalk exactly one lane is open at any moment and the
lanes sum back to the original mix. Flagged crosstalk plays on its most likely
speaker's lane only (``owner``, the default: the flag is often wrong, so nothing plays
twice and the flag stays on the turn for review), on every lane talking in it
(``both``, where the mix carries it twice) or only on a shared crosstalk lane
(``lane``). The fade at each hand-over is centred on the boundary, so one lane's
linear fade-out and the next lane's fade-in sum to one.

Room tone under a mute (``room_tone_fill``) is off by default: the lane that owns the
moment already carries the bed, so a fill adds another copy of it to the mix.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.comment_lanes import hand_comments
from podcast_mcp.edits.envelope_follow import levels_follow_line
from podcast_mcp.edits.join_splice_dsp import is_room_tone_pad_clip
from podcast_mcp.edits.lane_mutes import add_mutes, close_span, open_span, quieted
from podcast_mcp.edits.lane_pieces import Lane, aloud, in_step, swap_line, times_heard
from podcast_mcp.edits.lane_records import hand_gaps, share_unmutes
from podcast_mcp.edits.lane_waiting import point_ranges_at_lanes, share_waiting, waiting_ranges
from podcast_mcp.edits.social_clip_lanes import share_social_clips
from podcast_mcp.edits.timeline_ops import mute_room_tone_fill
from podcast_mcp.engines.alignment_key import ingest_pins_kept, share_ingest_pin
from podcast_mcp.engines.clips_ops import clips_for_track, new_clip_id, set_track_clips
from podcast_mcp.engines.mute_regions import add_source_mute
from podcast_mcp.engines.render_invalidations import record_invalidation
from podcast_mcp.engines.room_tone_pads import logged_pad_spans
from podcast_mcp.engines.session_timeline import SessionTimeline, audible_source_duration
from podcast_mcp.engines.speaker_split import SpeakerAttribution
from podcast_mcp.engines.split_lanes import (
    SPLIT_FADE_MS,
    covers,
    given_spans,
    hand_over_mute,
    owned_spans,
    split_for_track,
    split_lane_ids,
    word_middle,
    word_owner,
)
from podcast_mcp.engines.track_ids import slug_track_id
from podcast_mcp.engines.transcript_sync import all_words, set_all_words
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    ReinsertClips,
    RejoinSplit,
    SourceEdge,
    SpeakerSplit,
    SpeakerSplitCrosstalk,
    SpeakerTurnRecord,
    Track,
    TrackSeam,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.intervals import intersect_intervals, merge_intervals, subtract_intervals
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.timebase import SourceSec
from podcast_mcp.util.workspace_paths import resolve_under_workspace

CROSSTALK_MODES: tuple[SpeakerSplitCrosstalk, ...] = ("owner", "both", "lane")
LOW_CONFIDENCE = 0.5
"""A turn below this confidence is reported as one the attribution is unsure of."""
CROSSTALK_LANE_NAME = "crosstalk"

Span = tuple[float, float]
Lanes = tuple[str, str]
"""The lane that gives audio away, and the one that gets it."""
HandOver = Callable[[Lane, Lane], bool]
_LEAST_SEC = 1e-6


@dataclass(frozen=True)
class LaneSpanMove:
    """Move nominal source ownership of ``[source_start, source_end)`` between split lanes."""

    from_lane: str
    to_lane: str
    source_start: float
    source_end: float


@dataclass(frozen=True)
class SplitMediaIdentity:
    """Primary media fields used to create the attribution being committed."""

    path: str
    duration_sec: float | None

    @classmethod
    def capture(cls, media: MediaAsset) -> SplitMediaIdentity:
        return cls(path=media.path, duration_sec=media.duration_sec)

    def matches(self, media: MediaAsset) -> bool:
        return media.path == self.path and media.duration_sec == self.duration_sec


def lane_media_duration(project: EpisodeProject, lane_id: str) -> float:
    track = project.track_by_id(lane_id)
    if track is not None and track.media is not None and track.media.duration_sec is not None:
        return float(track.media.duration_sec)
    clips = clips_for_track(project, lane_id)
    return max((clip.source_end for clip in clips), default=0.0)


def split_lane_audio_sec(
    project: EpisodeProject, track: Track, split: SpeakerSplit
) -> float | None:
    if track.media is None:
        return None
    try:
        current = resolve_under_workspace(project, track.media.path)
        original = resolve_under_workspace(project, split.media_path)
        if not same_recording(current, original):
            return None
    except (OSError, ValueError):
        return None
    return audible_source_duration(own_clips(project, track.id))


def mute_spans(owned: Sequence[Span], duration: float) -> list[Span]:
    """Where a lane owning ``owned`` is muted within ``[0, duration)``."""
    return subtract_intervals([(0.0, duration)], owned) if duration > 0 else []


def _unique_track_id(project: EpisodeProject, wanted: str, taken: set[str]) -> str:
    base = slug_track_id(wanted)
    candidate, n = base, 2
    while candidate in taken or project.track_by_id(candidate) is not None:
        candidate, n = f"{base}_{n}", n + 1
    taken.add(candidate)
    return candidate


def own_clips(project: EpisodeProject, lane: str) -> list[Clip]:
    """What plays of ``lane``'s own recording, not of a take accepted into it since."""
    own = project.equivalent_source_ids(lane, None)
    return [clip for clip in clips_for_track(project, lane) if clip.source_id in own]


def _cuts(project: EpisodeProject) -> Iterator[ReinsertClips]:
    for record in project.editorial.edit_log:
        if isinstance(record.inverse, ReinsertClips):
            yield record.inverse


def _cut_clips(project: EpisodeProject, lane: str) -> list[Clip]:
    """What cuts took out of ``lane``'s own recording, which Restore puts back."""
    own = project.equivalent_source_ids(lane, None)
    return [
        clip
        for cut in _cuts(project)
        for seam in cut.tracks
        if seam.track_id == lane
        for clip in seam.removed
        if clip.source_id in own
    ]


def _copy_cuts(
    project: EpisodeProject, source_id: str, lane_id: str, copies: dict[str, str]
) -> None:
    """Let Restore bring back on ``lane_id`` what earlier cuts took from the lane it copies.

    ``copies`` names the new lane's copy of each clip of ``source_id``. Audio of another
    recording was never split, so it comes back on the first lane alone.
    """
    lane = {"track_id": lane_id}
    own = project.equivalent_source_ids(source_id, None)

    def copied(clip: Clip) -> Clip:
        new_id = copies.setdefault(clip.id, new_clip_id())
        return clip.model_copy(deep=True, update={**lane, "id": new_id})

    def own_edge(edge: SourceEdge | None) -> SourceEdge | None:
        return edge if edge is not None and edge.source_id in own else None

    for cut in _cuts(project):
        for seam in [seam for seam in cut.tracks if seam.track_id == source_id]:
            removed = [copied(clip) for clip in seam.removed if clip.source_id in own]
            pre, post = own_edge(seam.pre), own_edge(seam.post)
            if removed or pre or post:
                cut.tracks.append(TrackSeam(track_id=lane_id, pre=pre, post=post, removed=removed))
        cut.edges += [
            edge.model_copy(update=lane)
            for edge in cut.edges
            if edge.track_id == source_id and edge.source_id in own
        ]
        if cut.levels is not None:
            cut.levels += [
                levels.model_copy(deep=True, update=lane)
                for levels in cut.levels
                if levels.track_id == source_id
            ]
    for record in project.editorial.edit_log:
        if not isinstance(record.inverse, ReinsertClips):
            continue
        if (pad := record.inverse.pad) is not None:
            pad.clip_ids += [copies[i] for i in pad.clip_ids if i in copies]
        if source_id in record.track_ids:
            record.track_ids.append(lane_id)


def _share_decided_sounds(
    project: EpisodeProject, lane: str, lanes: Iterable[str], *, within: Span = (0.0, math.inf)
) -> None:
    """Let ``lanes`` know which of ``lane``'s sounds were lowered or kept, so no run asks again."""
    own = project.equivalent_source_ids(lane, None)
    rows = project.editorial.sound_actions
    for row in [row for row in rows if row.track_id == lane and row.source_id in own]:
        if row.start_s < within[1] and within[0] < row.end_s:
            copies = [row.model_copy(update={"track_id": to}) for to in lanes if to != lane]
            rows.extend(copy for copy in copies if copy not in rows)


def _copy_lane(
    project: EpisodeProject, source: Track, lane_id: str, name: str, position: int
) -> None:
    """A new track playing ``source``'s media through copies of its clips, cuts and mix."""
    project.tracks.insert(
        position,
        source.model_copy(
            deep=True,
            update={"id": lane_id, "label": name, "speaker": name, "proxy": None},
        ),
    )
    copies = {clip.id: new_clip_id() for clip in clips_for_track(project, source.id)}
    for clip in clips_for_track(project, source.id):
        project.clips.append(
            clip.model_copy(deep=True, update={"id": copies[clip.id], "track_id": lane_id})
        )
    _copy_cuts(project, source.id, lane_id, copies)
    for chain in [c for c in project.processing_chains if c.track_id == source.id]:
        project.processing_chains.append(chain.model_copy(deep=True, update={"track_id": lane_id}))
    for env in [e for e in project.automation_envelopes if e.track_id == source.id]:
        project.automation_envelopes.append(env.model_copy(deep=True, update={"track_id": lane_id}))


def _turn_records(attribution: SpeakerAttribution, lanes: list[str]) -> list[SpeakerTurnRecord]:
    return [
        SpeakerTurnRecord(
            start_s=turn.start,
            end_s=turn.end,
            speakers=[lanes[i] for i in turn.speakers],
            confidence=round(turn.confidence, 3),
        )
        for turn in attribution.turns
        if turn.end > turn.start
    ]


def _source_spans(clips: Sequence[Clip]) -> list[Span]:
    return merge_intervals([(clip.source_start, clip.source_end) for clip in clips])


def _transfer_transcript_words(
    project: EpisodeProject,
    lanes: Lanes,
    named: Sequence[Span],
    played: Sequence[Span],
    had: Sequence[Span],
) -> int:
    """Move the words of the spans, but the ones a cut took that only the old lane can play.

    ``played`` is what that lane played before the move, and ``had`` that with what cuts took out.
    A word that a cut went through stays cut. The count is of words in the Script.
    """
    from_transcript, to_transcript = (project.transcript_for_track(lane) for lane in lanes)
    if from_transcript is None or to_transcript is None:
        return 0
    moving: list[tuple[TranscriptWord, bool]] = []
    staying: list[tuple[TranscriptWord, bool]] = []
    plays = _source_spans(own_clips(project, lanes[1]))
    has = merge_intervals([*plays, *_source_spans(_cut_clips(project, lanes[1]))])
    for word, cut in all_words(from_transcript):
        at = word_middle(word)
        lost = cut and covers(had, at) and not covers(has, at)
        if covers(named, at) and not lost:
            moving.append((word, cut and (covers(played, at) or not covers(plays, at))))
        else:
            staying.append((word, cut))
    set_all_words(from_transcript, staying)
    set_all_words(
        to_transcript, sorted([*all_words(to_transcript), *moving], key=lambda w: w[0].start)
    )
    return sum(not cut for _, cut in moving)


def _moved_turns(
    split: SpeakerSplit, lanes: Lanes, named: Sequence[Span], spans: Sequence[Span]
) -> list[SpeakerTurnRecord]:
    """``split``'s turns once the second of ``lanes`` has ``spans`` instead of the first."""
    source, target = lanes

    def speakers(turn: SpeakerTurnRecord) -> list[str]:
        if target == split.crosstalk_lane:
            other = next(lane for lane in split.lanes if lane != source)
            return turn.speakers if turn.crosstalk else [source, other]
        if split.crosstalk_mode == "both":
            swapped = [target if lane == source else lane for lane in turn.speakers]
            return list(dict.fromkeys([*swapped, target]))
        if turn.crosstalk and source != split.crosstalk_lane:
            return [target, *(lane for lane in turn.speakers if lane != target)]
        return [target]

    edges = {edge for span in [*named, *spans] for edge in span}
    turns: list[SpeakerTurnRecord] = []
    for turn in split.turns:
        span = (turn.start_s, turn.end_s)
        moved = intersect_intervals([span], named if source in turn.speakers else spans)
        for lo, hi in sorted([*moved, *subtract_intervals([span], moved)]):
            who = speakers(turn) if (lo, hi) in moved else turn.speakers
            piece = turn.model_copy(update={"start_s": lo, "end_s": hi, "speakers": who})
            last = turns[-1] if turns else None
            # A line that comes back is one turn again with what was left of it.
            if (
                last
                and lo in edges
                and last == piece.model_copy(update={"start_s": last.start_s, "end_s": lo})
            ):
                piece.start_s = turns.pop().start_s
            turns.append(piece)
    return turns


def moved_spans(
    project: EpisodeProject,
    split: SpeakerSplit,
    lane: str,
    named: Sequence[Span],
    *,
    clips: Sequence[Clip],
) -> list[Span]:
    """The parts of the ``named`` spans that ``lane`` has, also where its own words are cut or
    muted, and not what another speaker says in between. ``clips`` are those of its that count."""
    spans = subtract_intervals(list(named), given_spans(project, lane))
    owned = owned_spans(split)
    theirs = [s for other, found in owned.items() if other != lane for s in found]
    unplayed = subtract_intervals(spans, _source_spans(clips))
    not_mine = intersect_intervals(subtract_intervals(unplayed, owned[lane]), theirs)
    return [(a, b) for a, b in subtract_intervals(spans, not_mine) if b - a > _LEAST_SEC]


def split_lane(project: EpisodeProject, lane: str, *, dragged: bool = True) -> Lane:
    """``lane``'s clips of the split recording, and those of a take, a pad or anything else.

    Without ``dragged``, a clip from another lane is one of the others. It names the recording,
    and who has the audio in the split says nothing about it.
    """
    pads = logged_pad_spans(project, lane)
    own = [
        clip
        for clip in own_clips(project, lane)
        if (dragged or clip.source_id is None)
        and not is_room_tone_pad_clip(clip, lane, pad_spans=pads)
    ]
    ids = {clip.id for clip in own}
    others = [clip for clip in clips_for_track(project, lane) if clip.id not in ids]
    halves = {
        half
        for record in project.editorial.edit_log
        if isinstance(record.inverse, RejoinSplit)
        for pair in record.inverse.pairs
        if pair.track_id == lane
        for half in (pair.left_clip_id, pair.right_clip_id)
    }
    return Lane(own, others, given_spans(project, lane), halves)


def move_in_cuts(
    project: EpisodeProject,
    lanes: Lanes,
    spans: Sequence[Span],
    hand_over: HandOver,
    *,
    dragged: bool = True,
) -> None:
    """Move the spans in what earlier cuts took out, so that Restore brings it back on the new lane.

    ``dragged`` is as for :func:`split_lane`.
    A lane that was split before splits shared their cuts keeps what the other can't play.
    """
    own: dict[str, frozenset[str | None]] = {
        lane: project.equivalent_source_ids(lane, None) if dragged else frozenset({None})
        for lane in lanes
    }
    for cut in _cuts(project):
        seams = {seam.track_id: seam for seam in cut.tracks if seam.track_id in own}
        if len(seams) < 2:
            continue
        source, target = (seams[lane] for lane in lanes)
        parts: list[Lane] = []
        for seam in (source, target):
            mine = [clip for clip in seam.removed if clip.source_id in own[seam.track_id]]
            rest = [clip for clip in seam.removed if clip.source_id not in own[seam.track_id]]
            parts.append(Lane(mine, rest, [(0.0, math.inf)]))
        if any(intersect_intervals(_source_spans(part.clips), spans) for part in parts):
            hand_over(*parts)
            for seam, part in zip((source, target), parts, strict=True):
                clips = [clip.model_copy(update={"track_id": seam.track_id}) for clip in part.clips]
                seam.removed = sorted([*clips, *part.others], key=lambda c: c.timeline_start)
        for side in ("pre", "post"):
            edges = getattr(source, side), getattr(target, side)
            if edges[0] != edges[1] and any(
                edge is not None and a - _LEAST_SEC <= edge.sec <= b + _LEAST_SEC
                for edge in edges
                for a, b in spans
            ):
                setattr(source, side, edges[1])
                setattr(target, side, edges[0])


def _hand_over(
    project: EpisodeProject, spans: Sequence[Span], duration: float, fade_ms: int
) -> HandOver:
    """What gives ``spans`` of the recording from one lane's clips to another's, as they sound."""

    def hand_over(source: Lane, target: Lane) -> bool:
        carried = quieted(source.clips, spans)
        # What the new lane plays lowered already, it goes on playing lowered.
        carried += [
            (clip, [region for region in regions if region.gain_db is not None])
            for clip, regions in quieted(target.clips, spans)
        ]
        swapped = [swap_line(source, target, span) for span in spans]
        for clip in source.clips:
            for span in spans:
                close_span(clip, span, duration, fade_ms)
        for clip in target.clips:
            for span in spans:
                open_span(project, clip, span, duration, fade_ms)
            for was, regions in carried:
                if in_step(was, clip):
                    add_mutes(clip, regions)
        return any(swapped)

    return hand_over


def split_of_lanes(project: EpisodeProject, from_lane: str, to_lane: str) -> SpeakerSplit:
    """The split that both lanes are in; refuses lanes that can't trade audio."""
    if from_lane == to_lane:
        raise CodedValueError(
            "source and target lane must differ", code="speaker_move_lane_span_same_lane"
        )
    split = split_for_track(project, from_lane)
    siblings = split_lane_ids(split) if split is not None else set()
    lanes = {track.id for track in project.tracks} & siblings
    if split is None or not {from_lane, to_lane} <= lanes:
        raise CodedValueError(
            "both lanes must belong to the same speaker split",
            code="speaker_move_lane_span_not_sibling",
        )
    return split


def move_lane_span(
    project: EpisodeProject,
    move: LaneSpanMove,
    *,
    defaults: EffectiveConfig,
    fade_ms: int = SPLIT_FADE_MS,
) -> dict[str, Any]:
    """Give ``move``'s span from ``from_lane`` to ``to_lane``, and change nothing one hears.

    ``from_lane`` is muted there and ``to_lane`` opens, as the split left them elsewhere. The
    span's mutes, gaps, levels, comments and waiting suggestions go along, and so does what
    earlier cuts took out of it.
    """
    start, end = move.source_start, move.source_end
    pair = (move.from_lane, move.to_lane)
    if end <= start + 1e-9:
        raise CodedValueError("source span must be non-empty", code="speaker_move_lane_span_empty")
    split_of_lanes(project, *pair)
    duration = lane_media_duration(project, move.from_lane)
    words_moved = move_lane_spans(project, pair, [(start, end)], defaults=defaults, fade_ms=fade_ms)
    region = hand_over_mute((start, end), duration, fade_ms)
    return {
        "from_lane": pair[0],
        "to_lane": pair[1],
        "source_start": start,
        "source_end": end,
        "mute_region": {
            "start_s": region.start_s,
            "end_s": region.end_s,
            "fade_out_ms": region.fade_out_ms,
            "fade_in_ms": region.fade_in_ms,
        },
        "words_moved": words_moved,
    }


def move_lane_spans(
    project: EpisodeProject,
    pair: Lanes,
    named: Sequence[Span],
    *,
    defaults: EffectiveConfig,
    fade_ms: int = SPLIT_FADE_MS,
    dragged: bool = True,
) -> int:
    """:func:`move_lane_span` for several spans in order; the words of the Script that moved.

    ``dragged`` is as for :func:`split_lane`.
    """
    split = split_of_lanes(project, *pair)
    duration = lane_media_duration(project, pair[0])
    reach = (named[0][0], named[-1][1])
    playing = [c for c in own_clips(project, pair[0]) if dragged or c.source_id is None]
    spans = moved_spans(project, split, pair[0], named, clips=playing)
    said = project.transcript_for_track(pair[0])
    if not spans and not any(covers(named, word_middle(w)) for w in (said.words if said else [])):
        raise CodedValueError(
            "Another speaker has all of this span already. Select words of the track to move from.",
            code="speaker_move_lane_span_timeline",
        )
    waiting = waiting_ranges(project, pair)
    source, target = (split_lane(project, lane, dragged=dragged) for lane in pair)
    line = times_heard(source.clips, spans)
    everything = [(0.0, math.inf)]
    heard = {
        pair[0]: times_heard(source.clips, subtract_intervals(everything, [*source.quiet, *spans])),
        pair[1]: times_heard(target.clips, subtract_intervals(everything, target.quiet)),
    }
    for lane, now in zip(pair, (source, target), strict=True):
        heard[lane] += [time for clip in now.others for time in times_heard([clip], aloud(clip))]
    played = _source_spans(source.clips)
    had = merge_intervals([*played, *_source_spans(_cut_clips(project, pair[0]))])
    hand_over = _hand_over(project, spans, duration, fade_ms)
    if hand_over(source, target):
        for lane, now in zip(pair, (source, target), strict=True):
            clips = [clip.model_copy(update={"track_id": lane}) for clip in now.clips]
            set_track_clips(project, lane, [*clips, *now.others])
    move_in_cuts(project, pair, spans, hand_over, dragged=dragged)
    stays = subtract_intervals([(0.0, max(duration, reach[1]))], spans)
    share_unmutes(project, pair[0], {pair[0]: stays, pair[1]: spans})
    hand_gaps(project, *pair, spans)
    words_moved = _transfer_transcript_words(project, pair, named, played, had)
    split.turns = _moved_turns(split, pair, named, spans)
    levels_follow_line(project, pair, line, heard, defaults)
    lanes = {track.id for track in project.tracks} & split_lane_ids(split)
    owned = {lane: found for lane, found in owned_spans(split).items() if lane in lanes}
    share_waiting(project, pair[0], owned, within=reach)
    point_ranges_at_lanes(project, waiting, pair)
    theirs = owned[pair[1]]
    mine = subtract_intervals([(0.0, math.inf)], theirs)
    hand_comments(project, pair[0], {pair[0]: mine, pair[1]: theirs}, within=spans)
    for span in named:
        _share_decided_sounds(project, pair[0], [pair[1]], within=span)
    share_social_clips(project, split, set(pair))
    record_invalidation(project, track_ids=list(pair))
    return words_moved


def _split_transcripts(project: EpisodeProject, split: SpeakerSplit, track_id: str) -> None:
    """Give each word to the most likely speaker of the turn holding its midpoint."""
    original = project.transcript_for_source(track_id, None)
    if original is None:
        return
    owner = word_owner(project, split)
    by_lane: dict[str, list[tuple[TranscriptWord, bool]]] = {lane: [] for lane in split.lanes}
    for word, cut in all_words(original):
        by_lane[owner(word_middle(word))].append((word, cut))
    set_all_words(original, by_lane[track_id])
    for lane in split.lanes:
        if lane == track_id:
            continue
        transcript = Transcript.model_validate(
            {**original.model_dump(exclude={"words", "archived_words"}), "track_id": lane}
        )
        words = [(word.model_copy(deep=True), cut) for word, cut in by_lane[lane]]
        set_all_words(transcript, words)
        project.transcripts.append(transcript)
    share_social_clips(project, split, {track_id})


def ensure_splittable(project: EpisodeProject, track_id: str) -> tuple[Track, str]:
    """The track ``track_id`` names and its media path, if it holds one recording not yet split."""
    track = project.track_by_id(track_id)
    if track is None or track.media is None:
        raise CodedValueError(
            f"track {track_id} has no media to split. Add media to that track first.",
            code="speaker_split_no_media",
        )
    if split_for_track(project, track_id) is not None:
        raise CodedValueError(
            f"track {track_id} is already split by speaker", code="speaker_split_already_split"
        )
    clips = clips_for_track(project, track_id)
    if not clips:
        raise CodedValueError(
            f"track {track_id} has no clips to split. Add clips to that track first.",
            code="speaker_split_no_media",
        )
    if any(clip.source_id is not None for clip in clips):
        raise CodedValueError(
            f"track {track_id} plays more than one recording; split needs one",
            code="speaker_split_multiple_recordings",
        )
    return track, track.media.path


def unsure_spans(split: SpeakerSplit) -> list[Span]:
    """Source spans whose speaker the attribution was unsure of, merged."""
    return merge_intervals(
        [(t.start_s, t.end_s) for t in split.turns if t.confidence < LOW_CONFIDENCE]
    )


def _mute_lanes(
    project: EpisodeProject,
    owned: Mapping[str, Sequence[Span]],
    duration: float,
    *,
    room_tone_fill: bool,
    fade_ms: int,
) -> dict[str, float]:
    """Mute each lane, and what cuts took out of it, where it does not own the audio.

    Returns the muted seconds of each lane.
    """
    muted_sec: dict[str, float] = {}
    for lane, spans in owned.items():
        mutes = mute_spans(spans, duration)
        muted_sec[lane] = round(sum(e - s for s, e in mutes), 3)
        for clip in [*clips_for_track(project, lane), *_cut_clips(project, lane)]:
            near = (clip.source_start - fade_ms / 1000.0, clip.source_end + fade_ms / 1000.0)
            for span in [span for span in mutes if span[1] > near[0] and span[0] < near[1]]:
                region = hand_over_mute(span, duration, fade_ms)
                if room_tone_fill:
                    fill = mute_room_tone_fill(project, clip, *span)
                    region = region.model_copy(update={"fill": fill})
                add_source_mute(clip, region)
    return muted_sec


def split_track_by_speaker(
    project: EpisodeProject,
    track_id: str,
    attribution: SpeakerAttribution,
    *,
    media_identity: SplitMediaIdentity,
    names: Sequence[str],
    crosstalk_mode: SpeakerSplitCrosstalk = "owner",
    room_tone_fill: bool = False,
    fade_ms: int = SPLIT_FADE_MS,
) -> dict[str, Any]:
    """Turn ``track_id`` into one lane per speaker of ``attribution``; mutates ``project``.

    The original track becomes the first speaker's lane, keeping its id, transcript
    words of that speaker, FX and clips. Each other speaker (and the crosstalk lane in
    ``lane`` mode) gets a copy of it.
    """
    track, media_path = ensure_splittable(project, track_id)
    if track.media is None or not media_identity.matches(track.media):
        raise CodedValueError(
            "the track's primary media changed while speaker recognition was running",
            code="speaker_split_media_changed",
        )
    if crosstalk_mode not in CROSSTALK_MODES:
        raise CodedValueError(
            f"crosstalk_mode must be one of {CROSSTALK_MODES}", code="crosstalk_mode_invalid"
        )
    if len(names) != attribution.speaker_count:
        raise CodedValueError(
            f"expected {attribution.speaker_count} speaker names, got {len(names)}. Pass one name per speaker.",
            code="speaker_names_count_mismatch",
        )

    taken: set[str] = {track_id}
    lanes = [track_id] + [
        _unique_track_id(project, f"{track_id}_{name}", taken) for name in names[1:]
    ]
    crosstalk_lane = (
        _unique_track_id(project, f"{track_id}_{CROSSTALK_LANE_NAME}", taken)
        if crosstalk_mode == "lane"
        else None
    )
    split = SpeakerSplit(
        id=f"split_{uuid.uuid4().hex[:8]}",
        media_path=media_path,
        lanes=lanes,
        crosstalk_mode=crosstalk_mode,
        crosstalk_lane=crosstalk_lane,
        turns=_turn_records(attribution, lanes),
        backend=attribution.backend,
        method=attribution.method,
    )
    waiting = waiting_ranges(project, [track_id])
    copies = list(zip(lanes[1:], names[1:], strict=True))
    if crosstalk_lane is not None:
        copies.append((crosstalk_lane, CROSSTALK_LANE_NAME.title()))
    with ingest_pins_kept(project):
        after = project.tracks.index(track) + 1
        for offset, (lane, name) in enumerate(copies):
            _copy_lane(project, track, lane, name, after + offset)
        track.label = names[0]
        track.speaker = names[0]
    for lane, _name in copies:
        share_ingest_pin(project, track_id, lane)

    owned = owned_spans(split)
    share_unmutes(project, track_id, owned)
    muted_sec = _mute_lanes(
        project, owned, attribution.duration, room_tone_fill=room_tone_fill, fade_ms=fade_ms
    )
    _split_transcripts(project, split, track_id)
    share_waiting(project, track_id, owned)
    _share_decided_sounds(project, track_id, owned)
    project.editorial.speaker_splits.append(split)
    point_ranges_at_lanes(project, waiting, list(owned))
    hand_comments(project, track_id, owned)
    record_invalidation(project, track_ids=[*lanes, *([crosstalk_lane] if crosstalk_lane else [])])
    crosstalk = split.crosstalk_spans()
    unsure = unsure_spans(split)
    timeline = SessionTimeline(project, frozen=True)
    return {
        "split_id": split.id,
        "lanes": [
            {"track_id": lane, "name": name, "muted_sec": muted_sec[lane]}
            for lane, name in zip(lanes, names, strict=True)
        ],
        "crosstalk_lane": crosstalk_lane,
        "crosstalk_mode": crosstalk_mode,
        "crosstalk_sec": round(sum(e - s for s, e in crosstalk), 3),
        "crosstalk_regions": len(crosstalk),
        "low_confidence_sec": round(sum(e - s for s, e in unsure), 3),
        "low_confidence_regions": len(unsure),
        "turns": len(split.turns),
        "review_spans": [
            {
                "start_s": turn.start_s,
                "end_s": turn.end_s,
                "speakers": list(turn.speakers),
                "unsure": turn.confidence < LOW_CONFIDENCE,
                "overlapping": turn.crosstalk,
                "timeline_spans": [
                    {"start_s": float(start), "end_s": float(end)}
                    for start, end in timeline.map_source_span(
                        split.lanes[0], SourceSec(turn.start_s), SourceSec(turn.end_s)
                    )
                ],
            }
            for turn in split.turns
            if turn.confidence < LOW_CONFIDENCE or turn.crosstalk
        ],
        "backend": split.backend,
        "method": split.method,
    }
