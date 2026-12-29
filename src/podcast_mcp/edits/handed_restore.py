"""Where an earlier edit goes back to once the track it was made on is removed.

Clips that were dragged off that track still play, so its part of a cut, a mute or a split
goes with them. Dropping it would put a cut back for everyone but the person on those clips.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Sequence
from functools import cached_property

from podcast_mcp.edits.edit_log import (
    RANGE_MUTE_OPERATION,
    history_only_mute_covers,
    is_muted,
    span_clips,
)
from podcast_mcp.edits.seam_copies import is_near
from podcast_mcp.edits.seam_history import SeamHistory
from podcast_mcp.edits.seam_lanes import SRC_EPS, SourceSide
from podcast_mcp.engines.clip_origin import lane_player, origin_resolver
from podcast_mcp.engines.split_lanes import split_for_track
from podcast_mcp.models import (
    AnchorBefore,
    AppliedEditRecord,
    Clip,
    EdgeFade,
    EpisodeProject,
    ReinsertClips,
    RejoinSplit,
    SourceEdge,
    TrackRole,
    TrackSeam,
    UnmuteSource,
    UnmuteSpan,
)
from podcast_mcp.util.workspace_paths import resolve_under_workspace

_Recording = tuple[str, str]


class _CannotPlace(Exception):
    """A record's part went to more than one place, or to one that can't be told."""


def follow_dragged_clips(project: EpisodeProject, track_id: str) -> frozenset[str]:
    """Move the part that *track_id* has in earlier edits to the tracks its clips went to.

    Call it before anything of the track is removed. Returns the edits whose part has no one
    place to go to: they keep it, so that Restore refuses them and no sound is left out.
    """
    dragged = _Dragged(project, track_id)
    project.editorial.edit_log, kept = dragged.settled()
    dragged.hand_name_on()
    return kept


class _Dragged:
    """The clips of ``track_id``'s recordings, on that track and on the others."""

    def __init__(self, project: EpisodeProject, track_id: str) -> None:
        self._project = project
        self._track_id = track_id
        self._origin = origin_resolver(project)
        self._paths: dict[_Recording, _Recording] = {}
        self._history = SeamHistory(project)
        self._cut_pieces: list[Clip] = []

    def settled(self) -> tuple[list[AppliedEditRecord], frozenset[str]]:
        """The edit log with each part moved, and the edits whose part can't be placed."""
        moved: dict[str, AppliedEditRecord] = {}
        kept: set[str] = set()
        steps: tuple[Callable[[AppliedEditRecord], AppliedEditRecord | None], ...] = (
            self._cut,
            self._mute,
            self._split,
        )
        log = self._project.editorial.edit_log
        for step in steps:  # the cuts first: what they took out may be muted
            for record in log:
                try:
                    if (there := step(record)) is not None:
                        moved[record.id] = there
                except _CannotPlace:
                    kept.add(record.id)
        self._keep_overlapping_mutes(log, kept)
        return [
            record if record.id in kept else moved.get(record.id, record) for record in log
        ], frozenset(kept)

    def _keep_overlapping_mutes(self, log: Sequence[AppliedEditRecord], kept: set[str]) -> None:
        """Keep every mute that overlaps a kept one: restoring it would open what that one muted."""
        mutes = {
            record.id: [
                (self._recording(self._track_id, span.source_id), span.start, span.end)
                for span in record.inverse.spans
                if span.track_id == self._track_id
            ]
            for record in log
            if isinstance(record.inverse, UnmuteSource)
        }
        waiting = [record_id for record_id in mutes if record_id in kept]
        while waiting:
            theirs = mutes[waiting.pop()]
            for record_id, spans in mutes.items():
                if record_id not in kept and any(
                    a[0] == b[0] and a[1] < b[2] and b[1] < a[2] for a in theirs for b in spans
                ):
                    kept.add(record_id)
                    waiting.append(record_id)

    def hand_name_on(self) -> None:
        """Name the person on a voice track that has only their clips now, and no name."""
        left = self._project.track_by_id(self._track_id)
        name = (left.speaker or "").strip() if left is not None else ""
        if name in {"", self._track_id}:
            return
        plays = lane_player(self._project, self._origin)
        for track in self._project.tracks:
            if track.id == self._track_id or track.role is not TrackRole.DIALOGUE:
                continue
            clips = [clip for clip in self._project.clips if clip.track_id == track.id]
            theirs = all(
                self._origin(c) == self._track_id or plays(c, self._track_id) for c in clips
            )
            if clips and theirs and (track.speaker or "").strip() in {"", track.id}:
                track.speaker = name

    def _recording(self, track_id: str, source_id: str | None) -> _Recording:
        """What names one recording, whichever track it is on and whatever it is called there."""
        key = (track_id, "") if source_id is None else ("", source_id)
        if key not in self._paths:
            source = self._project.source_by_id(source_id) if source_id is not None else None
            track = self._project.track_by_id(track_id)
            media = track.media if track is not None and source_id is None else None
            path = source.path if source is not None else media.path if media is not None else None
            try:
                known = ("file", str(resolve_under_workspace(self._project, path))) if path else key
            except (OSError, ValueError):
                known = key
            self._paths[key] = known
        return self._paths[key]

    def _speaker(self, clip: Clip) -> str | None:
        """Whose speech it is when tracks share one recording, split by speaker."""
        made_on = self._origin(clip)
        return made_on if split_for_track(self._project, made_on) is not None else None

    @cached_property
    def _clips(self) -> dict[tuple[_Recording, str | None], list[Clip]]:
        """Every clip by its recording and speaker."""
        found: dict[tuple[_Recording, str | None], list[Clip]] = {}
        for clip in self._project.clips:
            key = (self._recording(clip.track_id, clip.source_id), self._speaker(clip))
            found.setdefault(key, []).append(clip)
        return found

    def _playing(self, source_id: str | None, speakers: Collection[str | None]) -> list[Clip]:
        recording = self._recording(self._track_id, source_id)
        return [clip for who in speakers for clip in self._clips.get((recording, who), ())]

    def _name_there(
        self, lane: str, source_id: str | None, speakers: Collection[str | None]
    ) -> str | None:
        """What a clip of the person on *lane* calls the recording that is *source_id* here.

        Split lanes share a file, and only the lane it was recorded on can leave it unnamed.
        """
        names = {c.source_id for c in self._playing(source_id, speakers) if c.track_id == lane}
        if len(names) > 1:
            raise _CannotPlace
        return names.pop() if names else self._own_name(lane, source_id)

    def _own_name(self, lane: str, source_id: str | None) -> str | None:
        recording = self._recording(self._track_id, source_id)
        track = self._project.track_by_id(lane)
        shared = split_for_track(self._project, lane) is not None
        if (
            not shared
            and track is not None
            and track.media
            and self._recording(lane, None) == recording
        ):
            return None
        if source_id is not None:
            return source_id
        for source in self._project.sources:
            if self._recording(self._track_id, source.id) == recording:
                return source.id
        raise _CannotPlace

    # A cut.

    def _cut(self, record: AppliedEditRecord) -> AppliedEditRecord | None:
        inverse = record.inverse
        if not isinstance(inverse, ReinsertClips):
            return None
        own = [seam for seam in inverse.tracks if seam.track_id == self._track_id]
        if not own:
            return None
        placed = [(seam, self._place(record, inverse, seam)) for seam in own]
        if all(place is None for _, place in placed):
            return None
        speakers = {who for seam in own for who in self._speakers(seam)}
        tracks = [seam for seam in inverse.tracks if seam.track_id != self._track_id]
        for seam, place in placed:
            if place is None:
                continue
            lane, sides = place
            # The track can have its own part in this cut: both came back at one time before.
            tracks = [s for s in tracks if s.track_id != lane or s.pre or s.post or s.removed]
            tracks.append(self._seam_there(seam, lane, sides))
        lanes = [place[0] for _, place in placed if place is not None]
        here = {clip.id for clip in self._project.clips if clip.track_id == self._track_id}
        pad = inverse.pad

        def lane_of(source_id: str | None, sec: float) -> str:
            """The track that this part of the recording went to, when the track had two parts in it."""
            played = [
                clip.track_id
                for clip in self._playing(source_id, speakers)
                if clip.track_id in lanes and clip.source_start <= sec <= clip.source_end
            ]
            return next(
                (
                    place[0]
                    for seam, place in placed
                    if place is not None
                    and any(
                        edge.source_id == source_id and abs(edge.sec - sec) <= SRC_EPS
                        for edge in (seam.pre, seam.post)
                        if edge is not None
                    )
                ),
                played[0] if played else lanes[-1],
            )

        def fade_there(fade: EdgeFade) -> EdgeFade:
            lane = lane_of(fade.source_id, fade.source_sec)
            name = self._name_there(lane, fade.source_id, speakers)
            return fade.model_copy(update={"track_id": lane, "source_id": name})

        def anchor_there(anchor: AnchorBefore) -> AnchorBefore:
            at = anchor.source
            lane = lane_of(at.source_id, at.sec) if at is not None else lanes[-1]
            there = {"track_id": lane, "source": self._edge_there(at, lane, speakers)}
            return anchor.model_copy(update=there)

        update: dict[str, object] = {
            "tracks": tracks,
            "edges": [
                fade_there(fade) if fade.track_id == self._track_id else fade
                for fade in inverse.edges
            ],
            "anchors": [
                anchor_there(anchor) if anchor.track_id == self._track_id else anchor
                for anchor in inverse.anchors
            ],
            # Its room tone leaves with the track.
            "pad": pad
            and pad.model_copy(update={"clip_ids": [i for i in pad.clip_ids if i not in here]}),
        }
        return self._moved(record, inverse.model_copy(update=update), lanes)

    def _place(
        self, record: AppliedEditRecord, inverse: ReinsertClips, seam: TrackSeam
    ) -> tuple[str, tuple[SourceEdge | None, SourceEdge | None]] | None:
        """The track that plays on beside the cut, and which sides of the cut are there.

        None when what was beside it leaves with the track.
        """
        speakers = self._speakers(seam)
        sides: list[SourceEdge | None] = []
        lanes: set[str] = set()
        lost = False
        beside: tuple[tuple[SourceEdge | None, SourceSide], ...] = (
            (seam.pre, "source_end"),
            (seam.post, "source_start"),
        )
        for edge, side in beside:
            tracks = self._beside(record, inverse, edge, side, speakers)
            if len(tracks) > 1:
                raise _CannotPlace
            leaves = tracks == {self._track_id}
            lost = lost or (edge is not None and not tracks)
            lanes |= tracks - {self._track_id}
            sides.append(None if leaves else edge)
        if not lanes and (lost or (seam.pre is None and seam.post is None)):
            lanes = self._around(seam, speakers) - {self._track_id}
        if not lanes:
            return None
        if len(lanes) > 1:
            raise _CannotPlace
        return lanes.pop(), (sides[0], sides[1])

    def _speakers(self, seam: TrackSeam) -> set[str | None]:
        """Whose part it is, when tracks share one recording."""
        split = split_for_track(self._project, self._track_id)
        own = self._track_id if split is not None else None
        return {self._speaker(piece) for piece in seam.removed} or {own}

    def _beside(
        self,
        record: AppliedEditRecord,
        inverse: ReinsertClips,
        edge: SourceEdge | None,
        side: SourceSide,
        speakers: Collection[str | None],
    ) -> set[str]:
        """The tracks with a clip on that side of the cut: where the cut is now, if known."""
        if edge is None:
            return set()
        clips = [
            clip
            for clip in self._playing(edge.source_id, speakers)
            if abs(getattr(clip, side) - edge.sec) <= SRC_EPS
        ]
        if len({clip.track_id for clip in clips}) > 1:  # it was copied
            now = self._history.seam(record)
            at = "timeline_end" if side == "source_end" else "timeline_start"
            clips = [c for c in clips if is_near(getattr(c, at), now, inverse)] or clips
        return {clip.track_id for clip in clips}

    def _around(self, seam: TrackSeam, speakers: Collection[str | None]) -> set[str]:
        """The tracks that play the recording right before and after what the cut took."""
        lanes: set[str] = set()
        for piece in seam.removed:
            clips = self._playing(piece.source_id, speakers)
            before = [c for c in clips if c.source_end <= piece.source_start + SRC_EPS]
            after = [c for c in clips if c.source_start >= piece.source_end - SRC_EPS]
            if before:
                lanes.add(max(before, key=lambda c: c.source_end).track_id)
            if after:
                lanes.add(min(after, key=lambda c: c.source_start).track_id)
            if not before and not after:
                lanes.update(clip.track_id for clip in clips)
        return lanes

    def _seam_there(
        self, seam: TrackSeam, lane: str, sides: tuple[SourceEdge | None, SourceEdge | None]
    ) -> TrackSeam:
        speakers = self._speakers(seam)
        removed = [
            piece.model_copy(
                update={
                    "track_id": lane,
                    "source_id": self._name_there(lane, piece.source_id, speakers),
                }
            )
            for piece in seam.removed
        ]
        self._cut_pieces += removed
        return TrackSeam(
            track_id=lane,
            pre=self._edge_there(sides[0], lane, speakers),
            post=self._edge_there(sides[1], lane, speakers),
            removed=removed,
        )

    def _edge_there(
        self, edge: SourceEdge | None, lane: str, speakers: Collection[str | None]
    ) -> SourceEdge | None:
        return edge and edge.model_copy(
            update={"source_id": self._name_there(lane, edge.source_id, speakers)}
        )

    # A mute.

    def _mute(self, record: AppliedEditRecord) -> AppliedEditRecord | None:
        inverse = record.inverse
        if not isinstance(inverse, UnmuteSource):
            return None
        spans: dict[tuple[object, ...], UnmuteSpan] = {}
        lanes: list[str] = []
        for span in inverse.spans:
            theirs = [span]
            if span.track_id == self._track_id:
                theirs = self._spans_there(record, span)
                lanes += [there.track_id for there in theirs]
            for there in theirs:
                spans[(there.track_id, there.source_id, there.start, there.end)] = there
        if not lanes:
            return None
        return self._moved(record, inverse.model_copy(update={"spans": [*spans.values()]}), lanes)

    def _spans_there(self, record: AppliedEditRecord, span: UnmuteSpan) -> list[UnmuteSpan]:
        """*span* on each track that has a clip with its mute, or had one that a cut took."""
        clips = [
            clip
            for clip in [*span_clips(self._project, record, span), *self._taken(span)]
            if clip.track_id != self._track_id and is_muted(clip, span)
        ]
        if not clips:
            if self._muted_elsewhere(span):
                raise _CannotPlace
            return []
        if history_only_mute_covers(self._project, record, span) or any(
            self._mutes_another(record, clip, span) for clip in clips
        ):
            raise _CannotPlace
        return [
            span.model_copy(update={"track_id": clip.track_id, "source_id": clip.source_id})
            for clip in clips
        ]

    def _muted_elsewhere(self, span: UnmuteSpan) -> bool:
        """Whether only clips that went away are muted there, under another mute as well."""
        split = split_for_track(self._project, self._track_id)
        own = self._track_id if split is not None else None
        tracks = {c.track_id for c in self._playing(span.source_id, {own}) if is_muted(c, span)}
        return bool(tracks) and self._track_id not in tracks

    def _taken(self, span: UnmuteSpan) -> Iterable[Clip]:
        """What cuts took of the span's recording. Restoring them brings it back muted."""
        recording = self._recording(self._track_id, span.source_id)
        pieces = [
            piece
            for done in self._project.editorial.edit_log
            if isinstance(done.inverse, ReinsertClips)
            for seam in done.inverse.tracks
            if seam.track_id != self._track_id
            for piece in seam.removed
        ]
        for piece in [*self._cut_pieces, *pieces]:
            if self._recording(piece.track_id, piece.source_id) == recording:
                yield piece

    def _mutes_another(self, record: AppliedEditRecord, clip: Clip, span: UnmuteSpan) -> bool:
        """Whether Restore would open another recording there, muted at the same source times."""
        return record.operation != RANGE_MUTE_OPERATION and any(
            other.track_id == clip.track_id
            and other.source_id != clip.source_id
            and is_muted(other, span)
            for other in self._project.clips
        )

    # A split.

    def _split(self, record: AppliedEditRecord) -> AppliedEditRecord | None:
        inverse = record.inverse
        if not isinstance(inverse, RejoinSplit):
            return None
        clips = {clip.id: clip for clip in self._project.clips}
        pairs = []
        lanes: list[str] = []
        for pair in inverse.pairs:
            if pair.track_id != self._track_id:
                pairs.append(pair)
                continue
            left, right = clips.get(pair.left_clip_id), clips.get(pair.right_clip_id)
            if left is None or right is None or left.track_id != right.track_id:
                continue
            if left.track_id != self._track_id:
                there = {"track_id": left.track_id, "source_id": left.source_id}
                pairs.append(pair.model_copy(update=there))
                lanes.append(left.track_id)
        if not lanes:
            return None
        return self._moved(record, inverse.model_copy(update={"pairs": pairs}), lanes)

    def _moved(
        self, record: AppliedEditRecord, inverse: object, lanes: Sequence[str]
    ) -> AppliedEditRecord:
        kept = [track_id for track_id in record.track_ids if track_id != self._track_id]
        return record.model_copy(
            update={"track_ids": [*dict.fromkeys([*kept, *lanes])], "inverse": inverse}
        )
