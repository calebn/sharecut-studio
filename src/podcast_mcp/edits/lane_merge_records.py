"""Everything that names a lane, or its words, once that lane is merged into another one."""

from __future__ import annotations

import math
import re
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from podcast_mcp.edits.comment_lanes import comments_to_lane, with_lane
from podcast_mcp.edits.envelope_follow import taken_from_both
from podcast_mcp.edits.envelope_ripple import (
    SEAM_PREFIX,
    CurveKey,
    automation_points,
    envelope_points,
    level_after,
    level_before,
    levels_taken,
    still_level,
)
from podcast_mcp.edits.lane_pieces import aloud, times_heard
from podcast_mcp.edits.lane_records import rename_in_record, together
from podcast_mcp.edits.seam_lanes import SRC_EPS
from podcast_mcp.edits.track_removal import CLIP_KEYS
from podcast_mcp.engines.ducking import EnvPoint
from podcast_mcp.engines.envelope_owner import base_points, loosened, settled
from podcast_mcp.engines.split_lanes import covers
from podcast_mcp.models import (
    AppliedEditRecord,
    AutomationEnvelope,
    Clip,
    EdgeFade,
    EditDecision,
    EditDecisionType,
    EditTimebase,
    EpisodeProject,
    ReinsertClips,
    RejoinSplit,
    SoundActionRecord,
    SourceEdge,
    TrackSeam,
    TranscriptWord,
    UnmuteSource,
)
from podcast_mcp.models.editorial import CutSpeech, SeamLevels
from podcast_mcp.models.social import SocialClipCandidate
from podcast_mcp.project.history.held_times import shown_payload
from podcast_mcp.util.intervals import intersect_intervals, merge_intervals, subtract_intervals

Span = tuple[float, float]
_Key = tuple[str | None, str | None]
_Side = Literal["pre", "post"]

_ON_AUDIO = frozenset(
    {
        "AddComment",
        "ApplyEditPlan",
        "ApplyTranscriptCleanup",
        "CorrectTranscriptPhrase",
        "CorrectTranscriptWord",
        "CutRange",
        "MoveClips",
        "MoveLaneSpan",
        "SetTranscriptWordAutomatic",
        "SetTranscriptWordSuppressed",
        "SetTranscriptWordTiming",
        "SetTranscriptWordsIgnored",
        "SplitAtTime",
        "StageTextMatchCut",
        "StageTimeRangeCut",
        "StageWordsCut",
        "SuggestPendingEdit",
        "VerifyTranscript",
    }
)
"""Commands about words, times and clips. Others set up the track itself, and go with it."""

_ON_TRACKS = frozenset({"MergeSpeakerLane", "RemoveTrack"})
"""Commands about whole tracks. The one that is being approved here is settled all the same."""

_ALL_ALONG = frozenset(
    {
        "ApplyFadeRecommendations",
        "CrossfadeJoins",
        "FadeJoins",
        "FillRoomTone",
        "ReconcileTranscript",
        "SetEnvelope",
        "StripSilence",
        "SuppressBleed",
        "SuppressLowAudibility",
    }
)
"""Commands about the audio of a whole track where they name no times."""

_SPANS = (("start", "end"), ("start_sec", "end_sec"))
_LEAST_SEC = 1e-3

_FIRST, _LAST = ("word_index", "start_word_index"), "end_word_index"


class WordPlaces:
    """Where the words in the Script of two lanes were, and where they are on the one left."""

    def __init__(self, was: dict[_Key, list[TranscriptWord]]) -> None:
        self._was = was
        self._now: dict[int, int] = {}
        self.moved = 0

    @classmethod
    def before(cls, project: EpisodeProject, lanes: Collection[str]) -> WordPlaces:
        return cls({t.key: list(t.words) for t in project.transcripts if t.track_id in lanes})

    def after(self, project: EpisodeProject, lane: str, moved: int) -> WordPlaces:
        self.moved = moved
        self._now = {
            id(word): n
            for transcript in project.transcripts
            if transcript.track_id == lane
            for n, word in enumerate(transcript.words)
        }
        return self

    def new_index(self, key: _Key, index: int) -> int | None:
        words = self._was.get(key) or self._was.get((key[0], None)) or []
        return self._now.get(id(words[index])) if 0 <= index < len(words) else None


class _Ends:
    """The source seconds where the clips of some lanes end or start, those that were cut too."""

    def __init__(self, clips: Iterable[Clip], taken: Iterable[Clip]) -> None:
        self._at: dict[tuple[_Side, str | None], list[tuple[float, float]]] = defaultdict(list)
        for clip in clips:
            self._at["pre", clip.source_id].append((clip.source_end, clip.timeline_end))
            self._at["post", clip.source_id].append((clip.source_start, clip.timeline_start))
        for clip in taken:
            self._at["pre", clip.source_id].append((clip.source_end, math.inf))
            self._at["post", clip.source_id].append((clip.source_start, math.inf))
        for times in self._at.values():
            times.sort()

    def at(self, side: _Side, edge: SourceEdge) -> float | None:
        """When a clip has its end or start at ``edge``; infinite if it was cut."""
        found = self._at.get((side, edge.source_id), [])
        n = bisect_left(found, (edge.sec - SRC_EPS, 0.0))
        return found[n][1] if n < len(found) and found[n][0] <= edge.sec + SRC_EPS else None


class LanesBefore:
    """The clips of two lanes before one is merged into the other."""

    def __init__(
        self, clips: list[tuple[Clip, list[Span]]], ends: _Ends, curves: dict[str, list[EnvPoint]]
    ) -> None:
        self._clips = {clip.id: (clip, heard) for clip, heard in clips}
        self.ends = ends
        self.curves = curves

    @classmethod
    def of(cls, project: EpisodeProject, lanes: Collection[str]) -> LanesBefore:
        clips = [clip for clip in project.clips if clip.track_id in lanes]
        taken = [
            clip
            for cut in _cuts(project)
            for seam in cut.tracks
            if seam.track_id in lanes
            for clip in seam.removed
        ]
        # The merge changes mutes in place, so what they leave is read now.
        known = [(clip.model_copy(), aloud(clip)) for clip in clips]
        curves = {lane: _curve(project, lane) for lane in lanes}
        return cls(known, _Ends(clips, taken), curves)

    def levels_at(self, seam: TrackSeam, row: SeamLevels | None) -> SeamLevels | None:
        """What Restore would bring back of a cut's volume: ``row``, or the level there is now if
        the curve was drawn since. None for a lane without points."""
        curve = self.curves.get(seam.track_id)
        sides: tuple[tuple[_Side, SourceEdge | None], ...] = (
            ("pre", seam.pre),
            ("post", seam.post),
        )
        times = (self.ends.at(side, edge) for side, edge in sides if edge is not None)
        at = next((time for time in times if time is not None and time < math.inf), None)
        if not curve or at is None:
            return row if curve else None
        out, into = level_before(curve, at), level_after(curve, at)
        if row and still_level(out, row.level_out) and still_level(into, row.level_in):
            return row
        return SeamLevels(
            track_id=seam.track_id, first=out, last=into, level_out=out, level_in=into
        )

    def has(self, clip_id: str) -> bool:
        return clip_id in self._clips

    def same_now(self, clip_id: str, clips: Iterable[Clip]) -> str | None:
        """The one of ``clips`` that plays what the clip did, when and where it did; no more."""
        was, heard = self._clips[clip_id]
        for clip in clips:
            ends = zip(_place(was), _place(clip), strict=True)
            if clip.source_id != was.source_id or any(abs(a - b) > _LEAST_SEC for a, b in ends):
                continue
            now = aloud(clip)
            if not _wide([*subtract_intervals(heard, now), *subtract_intervals(now, heard)]):
                return clip.id
        return None


@dataclass(frozen=True)
class Merged:
    """One lane that was merged into another, ``to``, and how things were before."""

    lane: str
    to: str
    places: WordPlaces
    #: What each lane had of the recording.
    owned: Mapping[str, Sequence[Span]]
    #: When each of the two lanes played something.
    played: Mapping[str, Sequence[Span]]
    #: The clips of room tone that the other lane has too.
    dropped: Collection[str]
    before: LanesBefore


def _place(clip: Clip) -> tuple[float, float, float]:
    return clip.source_start, clip.source_end, clip.timeline_start


def _wide(spans: Iterable[Span]) -> list[Span]:
    return [(a, b) for a, b in spans if b - a > _LEAST_SEC]


def _curve(project: EpisodeProject, lane: str) -> list[EnvPoint]:
    env = project.volume_envelope_for(lane)
    return base_points(loosened(envelope_points(env.points))) if env is not None else []


def _cuts(project: EpisodeProject) -> Iterator[ReinsertClips]:
    for record in project.editorial.edit_log:
        if isinstance(record.inverse, ReinsertClips):
            yield record.inverse


class _Gone(Exception):
    """What a waiting command is about is no longer one thing."""


def follow_records(project: EpisodeProject, merged: Merged) -> None:
    """Let what names the lane that was merged name the one that is left."""
    lane, to = merged.lane, merged.to
    taken = [clip for cut in _cuts(project) for clip in _removed(cut, lane, to)]
    ends = _Ends([clip for clip in project.clips if clip.track_id == to], taken)
    project.editorial.edit_log = [
        kept
        for record in project.editorial.edit_log
        if (kept := _record(project, record, merged, ends)) is not None
    ]
    _keep_a_curve(project, lane, to)
    _waiting(project, merged)
    comments_to_lane(project, lane, to)
    for clip in project.social_clip_candidates:
        _social(project, clip, lane, to)
    sounds: dict[tuple[object, ...], SoundActionRecord] = {}
    for row in project.editorial.sound_actions:
        named = row.model_copy(update={"track_id": _name(row.track_id, lane, to)})
        sounds.setdefault(tuple(named.model_dump().values()), named)
    project.editorial.sound_actions = list(sounds.values())
    for camera in project.timeline.cameras:
        if camera.follows_track_id == lane:
            camera.follows_track_id = to
    for overlay in project.timeline.program.overlays:
        if overlay.kind == "lower_third" and overlay.ref == lane:
            overlay.ref = to
    _sessions(project, lane, to)


def _keep_a_curve(project: EpisodeProject, lane: str, to: str) -> None:
    """Give ``to`` a volume point if only ``lane`` had some and Restore brings back what they did:
    it takes a curve without points for one that somebody cleared."""
    was, now = (project.volume_envelope_for(name) for name in (lane, to))
    if was is None or not was.points or (now is not None and now.points):
        return
    if not any(
        row.points or (row.first, row.last) != (1.0, 1.0)
        for cut in _cuts(project)
        for row in cut.levels or []
        if (row.track_id, row.parameter) == (to, "volume")
    ):
        return
    points = automation_points(settled([EnvPoint(SEAM_PREFIX, 0.0, 1.0)]))
    others = [env for env in project.automation_envelopes if env is not now]
    project.automation_envelopes = [*others, AutomationEnvelope(track_id=to, points=points)]


def _name(value: str, lane: str, to: str) -> str:
    return to if value == lane else value


def _names(values: Sequence[str], lane: str, to: str) -> list[str]:
    return list(dict.fromkeys(_name(value, lane, to) for value in values))


def _social(project: EpisodeProject, clip: SocialClipCandidate, lane: str, to: str) -> None:
    track = project.track_by_id(to)
    if clip.track_id == lane and track is not None:
        clip.track_id, clip.speaker = to, track.speaker or track.label or clip.speaker


def _sessions(project: EpisodeProject, lane: str, to: str) -> None:
    """A waiting recording lands on the lane that is left, and is held by its audio."""
    track = project.track_by_id(to)
    label = track.label if track is not None else to
    for row in project.editorial.session_suggestions:
        row.anchor, row.end_anchor = (
            anchor.model_copy(update={"track_id": to})
            if anchor is not None and anchor.track_id == lane
            else anchor
            for anchor in (row.anchor, row.end_anchor)
        )
        if lane in row.track_ids:
            origin = row.track_follows.pop(lane, lane)
            if to not in row.track_ids and origin != to:
                row.track_follows[to] = origin
            row.track_ids = _names(row.track_ids, lane, to)
        for take in row.takes:
            if take.track_id == lane:
                take.track_id, take.track_label = to, label
        for bed in row.room_tone:
            if bed.track_id == lane:
                bed.track_id, bed.track_label = to, label


def _record(
    project: EpisodeProject, record: AppliedEditRecord, merged: Merged, ends: _Ends
) -> AppliedEditRecord | None:
    """``record`` on the lane that is left, but for what set up the track that goes. None for a
    split of a clip that isn't there any more."""
    lane, to = merged.lane, merged.to
    inverse = record.inverse
    if isinstance(inverse, UnmuteSource):
        named = [
            span.model_copy(update={"track_id": to}) if span.track_id == lane else span
            for span in inverse.spans
        ]
        inverse.spans = together(named)
    elif isinstance(inverse, ReinsertClips):
        _cut(project, inverse, merged, ends)
    elif isinstance(inverse, RejoinSplit):
        # Halves that sound like the other lane's clips stayed behind, and so does their part.
        here = {clip.id for clip in project.clips if clip.track_id == to}
        for pair in inverse.pairs:
            if pair.track_id == lane and {pair.left_clip_id, pair.right_clip_id} <= here:
                pair.track_id = to
        inverse.pairs = [pair for pair in inverse.pairs if pair.track_id != lane]
        if not inverse.pairs:
            return None
    elif inverse is not None:
        return record
    rename_in_record(record, lane, to)
    return record


def _removed(cut: ReinsertClips, lane: str, to: str) -> list[Clip]:
    """What a cut took that is the lane's now. The split recording was handed over already."""
    seams = {seam.track_id: seam for seam in cut.tracks}
    mine, theirs = seams.get(lane), seams.get(to)
    come = [
        clip.model_copy(update={"track_id": to})
        for clip in (mine.removed if mine is not None else [])
        if theirs is None or clip.source_id is not None
    ]
    both = [*(theirs.removed if theirs is not None else []), *come]
    return sorted(both, key=lambda clip: clip.timeline_start)


def _cut(project: EpisodeProject, cut: ReinsertClips, merged: Merged, ends: _Ends) -> None:
    """One part of a cut for both lanes."""
    lane, to = merged.lane, merged.to
    seams = {seam.track_id: seam for seam in cut.tracks}
    mine, theirs = seams.get(lane), seams.get(to)

    def edge(side: _Side) -> SourceEdge | None:
        """What is beside the cut now; None for a gap."""
        beside = [e for seam in (theirs, mine) if seam and (e := getattr(seam, side))]
        lost = [e for e in beside if merged.before.ends.at(side, e) is None]
        # Of audio that went before the merge, Restore goes on saying so.
        return next((e for e in beside if ends.at(side, e) is not None), next(iter(lost), None))

    pre, post = edge("pre"), edge("post")
    removed = _removed(cut, lane, to)
    if cut.levels is not None:
        cut.levels = _levels(project, cut, merged, removed, {"pre": pre, "post": post}, ends)
    if (first := theirs or mine) is not None:
        whole = TrackSeam(track_id=to, pre=pre, post=post, removed=removed)
        cut.tracks = [
            whole if seam is first else seam
            for seam in cut.tracks
            if seam is not mine or seam is first
        ]
    cut.edges = _edges(cut.edges, lane, to)
    cut.still_curves = _names(cut.still_curves, lane, to)
    if cut.pad is not None:
        cut.pad.clip_ids = [i for i in cut.pad.clip_ids if i not in merged.dropped]
    for anchor in cut.anchors:
        anchor.track_id = to if anchor.track_id == lane else anchor.track_id
        if anchor.comment is not None:
            anchor.comment = with_lane(anchor.comment, lane, to)
        if anchor.social_clip is not None:
            _social(project, anchor.social_clip, lane, to)
        if anchor.overlay is not None and anchor.overlay.ref == lane:
            anchor.overlay.ref = to


def _levels(
    project: EpisodeProject,
    cut: ReinsertClips,
    merged: Merged,
    removed: Sequence[Clip],
    beside: Mapping[_Side, SourceEdge | None],
    ends: _Ends,
) -> list[SeamLevels]:
    """The volume that a cut took from both lanes. Of other curves only the lane that is left
    has its own."""
    lane, to = merged.lane, merged.to
    levels, waiting = cut.levels or [], {e.id for e in project.edit_decisions if not e.applied}
    kept = [
        row
        for row in levels
        if row.track_id not in (lane, to)
        or (row.track_id == to and (row.parameter != "volume" or row.decision_id in waiting))
    ]
    taken = levels_taken(project, levels)
    rows = {
        seam.track_id: row
        for seam in cut.tracks
        if seam.track_id in (lane, to)
        and (row := merged.before.levels_at(seam, taken.get(CurveKey(seam.track_id, "volume"))))
    }
    if not rows:
        return kept
    owned = subtract_intervals(list(merged.owned.get(lane, ())), merged.owned.get(to, ()))
    split = [clip for clip in removed if clip.source_id is None]
    dragged = {
        seam.track_id: [
            (clip.timeline_start, clip.timeline_end)
            for clip in seam.removed
            if clip.source_id is not None
        ]
        for seam in cut.tracks
    }
    played = {
        lane: [*times_heard(split, owned), *dragged.get(lane, [])],
        to: [*times_heard(split, merged.owned.get(to, ())), *dragged.get(to, [])],
    }
    if any(played[name] and name not in rows and merged.before.curves[name] for name in played):
        return kept  # Its points were drawn since, and nothing tells what they say here.
    curve = _curve(project, to)

    def level(side: _Side) -> tuple[float, list[str]]:
        """The level beside the cut, and the points there that came from after it."""
        edge = beside[side]
        by = -_LEAST_SEC if side == "pre" else _LEAST_SEC
        has = {lane: owned, to: merged.owned.get(to, ())}
        near = next((n for n in has if edge is not None and covers(has[n], edge.sec + by)), None)
        at = None if edge is None or near is not None else ends.at(side, edge)
        if at is not None and at < math.inf:  # Another speaker's audio, so nobody drew it there.
            return (level_before if side == "pre" else level_after)(curve, at), []
        row = rows.get(near or to)
        if row is None:
            return 1.0, []
        return (row.level_out, []) if side == "pre" else (row.level_in, row.after)

    both = taken_from_both((lane, to), rows, cut.duration_sec, played)
    (level_out, _), (level_in, after) = level("pre"), level("post")
    sides = {"level_out": level_out, "level_in": level_in, "after": after}
    return [*kept, both.model_copy(update=sides)]


def _edges(edges: Sequence[EdgeFade], lane: str, to: str) -> list[EdgeFade]:
    there = {(e.side, e.source_id, e.source_sec) for e in edges if e.track_id == to}
    return [
        edge.model_copy(update={"track_id": to}) if edge.track_id == lane else edge
        for edge in edges
        if edge.track_id != lane or (edge.side, edge.source_id, edge.source_sec) not in there
    ]


def _waiting(project: EpisodeProject, merged: Merged) -> None:
    """Point the suggestions at the lane that is left; one that both lanes had stays once."""
    lane, to = merged.lane, merged.to

    def same(edit: EditDecision) -> tuple[object, ...]:
        return (edit.type, edit.scope, edit.source_id, edit.start, edit.end, edit.reason)

    there = {same(e) for e in project.edit_decisions if not e.applied and e.track_id == to}
    out: list[EditDecision] = []
    for edit in project.edit_decisions:
        if edit.command_proposal is not None:
            if not edit.applied and not _command(project, edit, merged):
                continue
        elif not edit.applied and (
            (
                edit.track_id == lane
                and edit.exact_range is None
                and edit.envelope_proposal is None
                and same(edit) in there
            )
            or not _own_part(edit, merged)
        ):
            continue
        elif edit.applied or edit.envelope_proposal is None:
            _suggestion(edit, lane, to)
        out.append(edit)
    project.edit_decisions = out


def _own_part(edit: EditDecision, merged: Merged) -> bool:
    """Keep a cut or mute of one lane off what the other one says; False when nothing is left."""
    other = {merged.lane: merged.to, merged.to: merged.lane}.get(edit.track_id or "")
    if (
        other is None
        or edit.exact_range is not None
        or edit.source_id is not None
        or edit.timebase != EditTimebase.SOURCE
        or not (
            edit.type == EditDecisionType.MUTE
            or (edit.type == EditDecisionType.REMOVE and edit.scope == "track")
        )
    ):
        return True
    span = [(edit.start, edit.end)]
    own = merged.owned.get(edit.track_id or "", ())
    theirs = intersect_intervals(span, merged.owned.get(other, ()))
    if not _wide(subtract_intervals(theirs, own)):
        return True
    left = _wide(intersect_intervals(span, own))
    if len(left) != 1:
        return False
    edit.start, edit.end = left[0]
    return True


def _suggestion(edit: EditDecision, lane: str, to: str) -> None:
    if edit.track_id == lane:
        edit.track_id = to
    if edit.track_ids:
        edit.track_ids = _names(edit.track_ids, lane, to)
    if edit.applied:
        return
    target = edit.exact_range
    if target is not None and lane in target.track_ids:
        # Its audio changed before, so its approval goes on asking for a new selection.
        seals = {_name(track, lane, to): seal for track, seal in target.media_seals.items()}
        names = {"track_ids": _names(target.track_ids, lane, to), "media_seals": seals}
        edit.exact_range = target.model_copy(update=names)
    if edit.cut_speech is not None:
        edit.cut_speech = _cut_speech(edit.cut_speech, edit.track_id, lane, to)
    duck = edit.ducking_proposal
    if duck is not None and duck.dialogue_track_ids:
        talks = _names(duck.dialogue_track_ids, lane, to)
        edit.ducking_proposal = duck.model_copy(update={"dialogue_track_ids": talks})


def _cut_speech(speech: CutSpeech, own: str | None, lane: str, to: str) -> CutSpeech | None:
    """The others whom a cut takes words from: not the person it is made on."""
    tracks = {row.track_id: row for row in speech.tracks}
    if (mine := tracks.pop(lane, None)) is not None:
        theirs = tracks.get(to)
        row = mine.model_copy(update={"track_id": to})
        if theirs is not None:
            words = sorted([*theirs.words, *mine.words], key=lambda word: word.timeline_start)
            sounds = sorted([*theirs.sound_spans, *mine.sound_spans], key=lambda s: s.start)
            row = theirs.model_copy(update={"words": words, "sound_spans": sounds})
        tracks[to] = row
    if own is not None:
        tracks.pop(own, None)
    return speech.model_copy(update={"tracks": list(tracks.values())}) if tracks else None


def _command(project: EpisodeProject, edit: EditDecision, merged: Merged) -> bool:
    """Point a waiting command at the lane that is left; False when it can't mean the same there."""
    command, lane, to = edit.command_proposal, merged.lane, merged.to
    if command is None:
        return True
    kind, payload = command.command_type, command.payload
    if kind in _ON_TRACKS:
        # Another track can get the id of the one that goes, and the other has more on it now.
        named = {payload.get(key) for key in ("track_id", "from_lane", "to_lane")}
        return lane not in named and to not in (payload.get("track_id"), payload.get("from_lane"))
    try:
        on_clips = _names_clips(payload, merged)
        payload = _with_clips(payload, project, merged)
        if _takes_more(shown_payload(project, command) or payload, kind, merged):
            return False
        if kind not in _ON_AUDIO and not on_clips:
            return True  # Removing the track drops those that set it up.
        payload = _payload(payload, (None, None), lane, to, merged.places)
    except _Gone:
        return False
    if kind == "MoveLaneSpan":
        span = (command.payload["source_start"], command.payload["source_end"])
        source = command.payload["from_lane"]
        other = {lane: to, to: lane}.get(source)
        if payload["from_lane"] == payload["to_lane"] or (
            other is not None and intersect_intervals([span], merged.owned.get(other, ()))
        ):
            return False  # It would take along what the other lane said there.
    if payload != command.payload:
        summary = re.sub(rf"(?<![\w-]){re.escape(lane)}(?![\w-])", lambda _: to, command.summary)
        update = {"payload": payload, "summary": summary}
        edit.command_proposal = command.model_copy(update=update)
    _suggestion(edit, lane, to)
    return True


def _takes_more(value: Any, kind: str, merged: Merged) -> bool:
    """Whether a command on one of the lanes would change audio that only the other one had."""
    if isinstance(value, list):
        return any(_takes_more(row, kind, merged) for row in value)
    if not isinstance(value, dict):
        return False
    lanes = {merged.lane: merged.to, merged.to: merged.lane}
    on = [
        name for name in (*(value.get("track_ids") or ()), value.get("track_id")) if name in lanes
    ]
    span = next(
        (
            (value[a], math.inf if value[b] is None else value[b])
            for a, b in _SPANS
            if value.get(a) is not None and b in value
        ),
        (0.0, math.inf) if kind in _ALL_ALONG else None,
    )
    if len(set(on)) == 1 and span is not None and value.get("mode") != "ripple":
        return bool(
            _wide(intersect_intervals([span], merge_intervals(merged.played[lanes[on[0]]])))
        )
    return any(_takes_more(row, kind, merged) for row in value.values())


def _clip_ids(value: Mapping[str, Any]) -> Iterator[tuple[str, list[Any]]]:
    for key in CLIP_KEYS & value.keys():
        yield key, value[key] if isinstance(value[key], list) else [value[key]]


def _names_clips(value: Any, merged: Merged) -> bool:
    if isinstance(value, list):
        return any(_names_clips(row, merged) for row in value)
    return isinstance(value, dict) and (
        any(isinstance(i, str) and merged.before.has(i) for _, ids in _clip_ids(value) for i in ids)
        or any(_names_clips(row, merged) for row in value.values())
    )


def _with_clips(value: Any, project: EpisodeProject, merged: Merged) -> Any:
    """``value`` with the clips that play now what those it names did."""
    if isinstance(value, list):
        return [_with_clips(row, project, merged) for row in value]
    if not isinstance(value, dict):
        return value
    out = {key: _with_clips(row, project, merged) for key, row in value.items()}
    for key, ids in _clip_ids(value):
        now: list[Any] = []
        for clip_id in ids:
            if isinstance(clip_id, str) and merged.before.has(clip_id):
                here = (clip for clip in project.clips if clip.track_id == merged.to)
                if (clip_id := merged.before.same_now(clip_id, here)) is None:
                    raise _Gone
            now.append(clip_id)
        out[key] = now if isinstance(value[key], list) else now[0]
    return out


def _payload(value: Any, at: _Key, lane: str, to: str, places: WordPlaces) -> Any:
    if isinstance(value, list):
        return [_payload(row, at, lane, to, places) for row in value]
    if not isinstance(value, dict):
        return value
    at = (value.get("track_id") or at[0], value.get("source_id") or at[1])
    out: dict[str, Any] = {}
    for key, row in value.items():
        if key in ("track_id", "from_lane", "to_lane"):
            out[key] = to if row == lane else row
        elif key == "track_ids" and row:
            out[key] = _names(row, lane, to)
        else:
            out[key] = _payload(row, at, lane, to, places)
    if at[0] in (lane, to):
        _indexes(out, value, (at[0], at[1]), places)
    return out


def _indexes(out: dict[str, Any], was: Mapping[str, Any], at: _Key, places: WordPlaces) -> None:
    """Count to the same words on the lane that is left; words of the other lane may lie between."""
    first = next((key for key in _FIRST if isinstance(was.get(key), int)), None)
    if first is None:
        return
    keys = [first, *([_LAST] if isinstance(was.get(_LAST), int) else [])]
    now = [places.new_index(at, was[key]) for key in keys]
    if None in now or any(
        b != was[k] - was[first] + now[0] for k, b in zip(keys, now, strict=True)
    ):
        raise _Gone
    out.update(zip(keys, now, strict=True))
