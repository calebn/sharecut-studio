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
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from podcast_mcp.edits.edit_log import RANGE_MUTE_SOURCE_SPANS, history_only_mute_spans
from podcast_mcp.edits.speaker_split_clips import share_social_clips
from podcast_mcp.edits.tighten_reasons import is_pause_reason
from podcast_mcp.edits.timeline_ops import mute_room_tone_fill
from podcast_mcp.engines.alignment_key import ingest_pins_kept, share_ingest_pin
from podcast_mcp.engines.clips_ops import clips_for_track, new_clip_id
from podcast_mcp.engines.mute_regions import add_source_mute, merge_mute_regions
from podcast_mcp.engines.render_invalidations import record_invalidation
from podcast_mcp.engines.session_timeline import SessionTimeline, audible_source_duration
from podcast_mcp.engines.speaker_split import SpeakerAttribution
from podcast_mcp.engines.split_lanes import (
    SPLIT_FADE_MS,
    covers,
    nominal_mute_span,
    owned_spans,
    split_for_track,
    split_lane_ids,
    word_owner,
)
from podcast_mcp.engines.track_ids import slug_track_id
from podcast_mcp.models import (
    ArchivedTranscriptWord,
    Clip,
    ClipMuteRegion,
    EditDecision,
    EditDecisionType,
    EditTimebase,
    EpisodeProject,
    MediaAsset,
    ReinsertClips,
    SourceEdge,
    SpeakerSplit,
    SpeakerSplitCrosstalk,
    SpeakerTurnRecord,
    Track,
    TrackSeam,
    Transcript,
    TranscriptWord,
    UnmuteSource,
    UnmuteSpan,
)
from podcast_mcp.models.words_revision import set_words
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


def _lane_media_duration(project: EpisodeProject, lane_id: str) -> float:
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


def _mute_region(span: Span, duration: float, fade_ms: int) -> ClipMuteRegion:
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


def _lowered_leftovers(
    region: ClipMuteRegion, start: float, end: float, fade_ms: int
) -> list[ClipMuteRegion]:
    """A lowered region minus ``[start, end)``: each piece keeps its gain and original edge fades."""
    pieces: list[ClipMuteRegion] = []
    for lo, hi in subtract_intervals([(region.start_s, region.end_s)], [(start, end)]):
        if hi <= lo + 1e-9:
            continue
        pieces.append(
            region.model_copy(
                update={
                    "start_s": lo,
                    "end_s": hi,
                    "fade_out_ms": region.fade_out_ms if lo <= region.start_s + 1e-9 else fade_ms,
                    "fade_in_ms": region.fade_in_ms if hi >= region.end_s - 1e-9 else fade_ms,
                }
            )
        )
    return pieces


def _rebuild_leftover_mutes(
    project: EpisodeProject,
    clip: Clip,
    start: float,
    end: float,
    duration: float,
    fade_ms: int,
) -> None:
    """Reopen ``[start, end)`` and rebuild overlapping leftovers with split fade geometry."""
    hole = _mute_region((start, end), duration, fade_ms)
    kept: list[ClipMuteRegion] = []
    leftovers: list[ClipMuteRegion] = []
    for region in clip.mute_regions:
        if region.end_s <= hole.start_s + 1e-9 or region.start_s >= hole.end_s - 1e-9:
            kept.append(region)
            continue
        if region.gain_db is not None:
            leftovers.extend(_lowered_leftovers(region, start, end, fade_ms))
            continue
        for span in subtract_intervals([nominal_mute_span(region)], [(start, end)]):
            if span[1] <= span[0] + 1e-9:
                continue
            leftover = _mute_region(span, duration, fade_ms)
            if region.fill is not None:
                fill = mute_room_tone_fill(project, clip, *span)
                leftover = leftover.model_copy(update={"fill": fill or region.fill})
            leftovers.append(leftover)
    clip.mute_regions = merge_mute_regions([*kept, *leftovers])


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


def _share_unmutes(project: EpisodeProject, lane: str, owned: Mapping[str, Sequence[Span]]) -> None:
    """Hand each part of an earlier mute of ``lane`` to the lane that ``owned`` gives it.

    Restore then opens it there, or, where the mute can only be undone in History, knows
    that it still covers the audio there. Other recordings were never split and stay.
    """
    own = project.equivalent_source_ids(lane, None)

    def shared(span: UnmuteSpan) -> list[UnmuteSpan]:
        if span.track_id != lane or span.source_id not in own:
            return [span]
        return [
            span.model_copy(update={"track_id": owner, "start": start, "end": end})
            for owner, spans in owned.items()
            for start, end in intersect_intervals([(span.start, span.end)], spans)
            if end > start + 1e-9
        ] or [span]

    for record in project.editorial.edit_log:
        unmute = record.inverse if isinstance(record.inverse, UnmuteSource) else None
        written = unmute.spans if unmute is not None else history_only_mute_spans(record)
        spans = [part for span in written for part in shared(span)]
        if spans == written:
            continue
        if unmute is not None:
            unmute.spans = spans
        else:
            rows = [span.model_dump(mode="json") for span in spans]
            record.params = {**record.params, RANGE_MUTE_SOURCE_SPANS: rows}
        for span in spans:
            if span.track_id not in record.track_ids:
                record.track_ids.append(span.track_id)


def _live_words(project: EpisodeProject, lane: str) -> list[TranscriptWord]:
    transcript = project.transcript_for_source(lane, None)
    return [word for word in transcript.words if not word.suppressed] if transcript else []


def _waiting_lanes(
    project: EpisodeProject, edit: EditDecision, owned: Mapping[str, Sequence[Span]]
) -> list[str]:
    """The lanes that a waiting cut or mute is about, the one with most of its audio first."""

    def has_sec(lane: str) -> float:
        return sum(hi - lo for lo, hi in intersect_intervals([(edit.start, edit.end)], owned[lane]))

    lanes = sorted((lane for lane in owned if has_sec(lane) > 0), key=has_sec, reverse=True)
    if is_pause_reason(edit.reason):
        # A pause is read between two words of the lane it is on.
        both_sides = [
            lane
            for lane in [*lanes, *(lane for lane in owned if lane not in lanes)]
            if any(word.end <= edit.start for word in _live_words(project, lane))
            and any(word.start >= edit.end for word in _live_words(project, lane))
        ]
        return both_sides[:1] or lanes[:1]
    if edit.scope != "track" and edit.type != EditDecisionType.MUTE:
        return lanes[:1]  # The other lanes ripple along.
    # A lane can play words that another lane's transcript has: crosstalk.
    said = [
        middle
        for lane in owned
        for word in _live_words(project, lane)
        if edit.start <= (middle := _midpoint(word)) < edit.end
    ]
    return [
        lane
        for lane in lanes
        if lane == lanes[0] or any(lo <= at < hi for at in said for lo, hi in owned[lane])
    ]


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


def _lowered(
    project: EpisodeProject, clips: Iterable[Clip], start: float, end: float
) -> list[ClipMuteRegion]:
    """What ``clips`` of a split play lowered, not silent, between two seconds of the recording."""
    found: list[ClipMuteRegion] = []
    for clip in clips:
        if clip.source_id not in project.equivalent_source_ids(clip.track_id, None):
            continue
        for region in clip.mute_regions:
            if region.gain_db is None or region.start_s >= end or region.end_s <= start:
                continue
            inside = {
                "start_s": max(region.start_s, start),
                "end_s": min(region.end_s, end),
                "fade_out_ms": 0 if region.start_s < start else region.fade_out_ms,
                "fade_in_ms": 0 if region.end_s > end else region.fade_in_ms,
            }
            found.append(region.model_copy(update=inside))
    return found


def _share_waiting(
    project: EpisodeProject,
    lane: str,
    owned: Mapping[str, Sequence[Span]],
    *,
    within: Span = (0.0, math.inf),
) -> None:
    """Put the cuts and mutes that wait on ``lane`` on the lane that ``owned`` gives the audio.

    Only those that touch ``within``.

    One that acts on its own track alone and takes words that several lanes play becomes one
    suggestion for each, unless that lane has it already.
    """
    own = project.equivalent_source_ids(lane, None)
    ids = {edit.id for edit in project.edit_decisions}

    def on(track_id: str, edit: EditDecision) -> tuple[object, ...]:
        return track_id, edit.type, edit.scope, edit.start, edit.end, edit.reason

    there = {on(e.track_id, e) for e in project.edit_decisions if e.track_id and not e.applied}
    shared: list[EditDecision] = []
    for edit in project.edit_decisions:
        shared.append(edit)
        if (
            edit.applied
            or edit.track_id != lane
            or not (edit.start < within[1] and within[0] < edit.end)
            or edit.source_id not in own
            or edit.timebase != EditTimebase.SOURCE
            or edit.type not in (EditDecisionType.REMOVE, EditDecisionType.MUTE)
        ):
            continue
        owners = [
            owner
            for owner in _waiting_lanes(project, edit, owned)
            if owner == lane or on(owner, edit) not in there
        ]
        for owner in owners[1:]:
            new_id = f"{edit.id}_{owner}"
            if new_id in ids:
                new_id = f"{edit.id}_{uuid.uuid4().hex[:8]}"
            ids.add(new_id)
            copy = {"id": new_id, "track_id": owner}
            shared.append(edit.model_copy(deep=True, update=copy))
        if owners:
            edit.track_id = owners[0]
    project.edit_decisions = shared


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


def _all_words(transcript: Transcript) -> list[tuple[TranscriptWord, bool]]:
    """Every word in order, with whether a cut took it."""
    entries = [(ordinal, word, False) for ordinal, word in transcript.active_words_with_ordinals()]
    entries += [(entry.ordinal, entry.word, True) for entry in transcript.archived_words]
    return [(word, cut) for _, word, cut in sorted(entries, key=lambda entry: entry[0])]


def _set_all_words(transcript: Transcript, words: Sequence[tuple[TranscriptWord, bool]]) -> None:
    set_words(transcript, [word for word, cut in words if not cut])
    transcript.archived_words = [
        ArchivedTranscriptWord(ordinal=ordinal, word=word)
        for ordinal, (word, cut) in enumerate(words)
        if cut
    ]


def _midpoint(word: TranscriptWord) -> float:
    return (word.start + max(word.end, word.start)) / 2.0


def _source_spans(clips: Sequence[Clip]) -> list[Span]:
    return merge_intervals([(clip.source_start, clip.source_end) for clip in clips])


def _transfer_transcript_words(
    project: EpisodeProject, from_lane: str, to_lane: str, start: float, end: float
) -> int:
    """Move the words of the span, and those a cut took if ``to_lane`` can play them.

    The count is of words in the Script.
    """
    from_transcript = project.transcript_for_track(from_lane)
    if from_transcript is None:
        return 0
    to_transcript = project.transcript_for_track(to_lane)
    if to_transcript is None:
        return 0
    moving: list[tuple[TranscriptWord, bool]] = []
    staying: list[tuple[TranscriptWord, bool]] = []
    plays = _source_spans(own_clips(project, to_lane))
    has = merge_intervals([*plays, *_source_spans(_cut_clips(project, to_lane))])
    for word, cut in _all_words(from_transcript):
        at = _midpoint(word)
        if start <= at < end and (not cut or covers(has, at)):
            moving.append((word, cut and not covers(plays, at)))
        else:
            staying.append((word, cut))
    _set_all_words(from_transcript, staying)
    _set_all_words(
        to_transcript, sorted([*_all_words(to_transcript), *moving], key=lambda w: w[0].start)
    )
    return sum(not cut for _, cut in moving)


def _moved_turns(split: SpeakerSplit, move: LaneSpanMove) -> list[SpeakerTurnRecord]:
    """``split``'s turns once ``move.to_lane`` has the moved span instead of ``move.from_lane``."""
    source, target = move.from_lane, move.to_lane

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

    turns: list[SpeakerTurnRecord] = []
    for turn in split.turns:
        span = (turn.start_s, turn.end_s)
        moved = intersect_intervals([span], [(move.source_start, move.source_end)])
        for lo, hi in sorted([*moved, *subtract_intervals([span], moved)]):
            who = speakers(turn) if (lo, hi) in moved else turn.speakers
            turns.append(turn.model_copy(update={"start_s": lo, "end_s": hi, "speakers": who}))
    return turns


def move_lane_span(
    project: EpisodeProject,
    move: LaneSpanMove,
    *,
    fade_ms: int = SPLIT_FADE_MS,
) -> dict[str, Any]:
    """Mute ``move`` on ``from_lane`` and reopen it on ``to_lane`` with split fade geometry."""
    start, end = move.source_start, move.source_end
    if end <= start + 1e-9:
        raise CodedValueError("source span must be non-empty", code="speaker_move_lane_span_empty")
    if move.from_lane == move.to_lane:
        raise CodedValueError(
            "source and target lane must differ", code="speaker_move_lane_span_same_lane"
        )
    split = split_for_track(project, move.from_lane)
    siblings = split_lane_ids(split) if split is not None else set()
    lanes = {track.id for track in project.tracks} & siblings
    if split is None or not {move.from_lane, move.to_lane} <= lanes:
        raise CodedValueError(
            "both lanes must belong to the same speaker split",
            code="speaker_move_lane_span_not_sibling",
        )
    duration = _lane_media_duration(project, move.from_lane)
    region = _mute_region((start, end), duration, fade_ms)
    to_cut = _cut_clips(project, move.to_lane)
    to_live = own_clips(project, move.to_lane)
    from_cut = _cut_clips(project, move.from_lane)
    from_live = own_clips(project, move.from_lane)
    has = _source_spans([*to_live, *to_cut])
    # What a cut took out stays lowered as it was then, whatever happened to what still plays.
    lowered = [
        (to_live, _lowered(project, [*to_live, *from_live], start, end)),
        (to_cut, _lowered(project, [*to_cut, *from_cut], start, end)),
    ]
    for clip in from_live:
        add_source_mute(clip, region)
    for clip in from_cut:
        # A lane that was split before splits shared their cuts can't play what this one lost.
        moved = intersect_intervals([(start, end)], [(clip.source_start, clip.source_end)])
        if not subtract_intervals(moved, has, epsilon=1e-6):
            add_source_mute(clip, region)
    for clips, regions in lowered:
        for clip in clips:
            _rebuild_leftover_mutes(project, clip, start, end, duration, fade_ms)
            for soft in regions:
                add_source_mute(clip, soft)
    ends = max(duration, end)
    stays = subtract_intervals([(0.0, ends)], [(start, end)])
    _share_unmutes(project, move.from_lane, {move.from_lane: stays, move.to_lane: [(start, end)]})
    words_moved = _transfer_transcript_words(project, move.from_lane, move.to_lane, start, end)
    split.turns = _moved_turns(split, move)
    owned = {lane: spans for lane, spans in owned_spans(split).items() if lane in lanes}
    _share_waiting(project, move.from_lane, owned, within=(start, end))
    _share_decided_sounds(project, move.from_lane, [move.to_lane], within=(start, end))
    share_social_clips(project, split, {move.from_lane, move.to_lane})
    record_invalidation(project, track_ids=[move.from_lane, move.to_lane])
    return {
        "from_lane": move.from_lane,
        "to_lane": move.to_lane,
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


def _split_transcripts(project: EpisodeProject, split: SpeakerSplit, track_id: str) -> None:
    """Give each word to the most likely speaker of the turn holding its midpoint."""
    original = project.transcript_for_source(track_id, None)
    if original is None:
        return
    owner = word_owner(project, split)
    by_lane: dict[str, list[tuple[TranscriptWord, bool]]] = {lane: [] for lane in split.lanes}
    for word, cut in _all_words(original):
        by_lane[owner(_midpoint(word))].append((word, cut))
    _set_all_words(original, by_lane[track_id])
    for lane in split.lanes:
        if lane == track_id:
            continue
        transcript = Transcript.model_validate(
            {**original.model_dump(exclude={"words", "archived_words"}), "track_id": lane}
        )
        words = [(word.model_copy(deep=True), cut) for word, cut in by_lane[lane]]
        _set_all_words(transcript, words)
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

    duration = attribution.duration
    muted_sec: dict[str, float] = {}
    owned = owned_spans(split)
    _share_unmutes(project, track_id, owned)
    for lane, spans in owned.items():
        mutes = mute_spans(spans, duration)
        muted_sec[lane] = round(sum(e - s for s, e in mutes), 3)
        for clip in [*clips_for_track(project, lane), *_cut_clips(project, lane)]:
            near = (clip.source_start - fade_ms / 1000.0, clip.source_end + fade_ms / 1000.0)
            for span in [span for span in mutes if span[1] > near[0] and span[0] < near[1]]:
                region = _mute_region(span, duration, fade_ms)
                if room_tone_fill:
                    fill = mute_room_tone_fill(project, clip, *span)
                    region = region.model_copy(update={"fill": fill})
                add_source_mute(clip, region)
    _split_transcripts(project, split, track_id)
    _share_waiting(project, track_id, owned)
    _share_decided_sounds(project, track_id, owned)
    project.editorial.speaker_splits.append(split)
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
