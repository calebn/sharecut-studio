"""Where the passage of a show-note bullet plays in the episode as it is now.

A bullet is kept beside the project, so no edit moves it. It remembers the audio it is about, and
its time is read from that audio each time.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field

from podcast_mcp.engines.session_timeline import (
    SessionTimeline,
    TimelineSourceSpan,
    map_timeline_spans_over_clips,
)
from podcast_mcp.export.transcript import format_clock
from podcast_mcp.feed.grounded_copy import (
    LOCAL_WINDOW_HALF_SEC,
    GroundingIssue,
    PassageAudio,
    StoredShowNote,
    make_proposal_id,
)
from podcast_mcp.models import Clip, EpisodeProject, Track, TrackRole
from podcast_mcp.util.intervals import intersect_intervals, merge_intervals
from podcast_mcp.util.workspace_paths import resolve_under_workspace

SAME_MOMENT_SEC = 1.0
PASSAGE_CUT = "The passage this note is about was cut from the episode."

_EPS = 1e-3
_HEAD_SEC = 2.0


def passage_audio(timeline: SessionTimeline, at_sec: float) -> list[PassageAudio]:
    """What people say in the 45 seconds from *at_sec* on, or else what plays there."""
    until = at_sec + LOCAL_WINDOW_HALF_SEC
    tracks = timeline.project.tracks
    recordings = _Recordings(timeline)
    for dialogue in (True, False):
        found = [
            audio
            for track in tracks
            if (track.role is TrackRole.DIALOGUE) is dialogue
            for span in timeline.lane_clip_spans(track.id)
            if span.timeline_end > at_sec and span.timeline_start < until
            for audio in _audio_between(
                recordings,
                span.clip,
                at_sec,
                max(at_sec, float(span.timeline_start)),
                min(until, float(span.timeline_end)),
            )
        ]
        if found:
            return found
    return []


def _audio_between(
    recordings: _Recordings, clip: Clip, at_sec: float, start: float, end: float
) -> list[PassageAudio]:
    """What *clip* plays between two timeline seconds."""
    project = recordings.timeline.project
    source = project.source_by_id(clip.source_id) if clip.source_id else None
    track = project.track_by_id(clip.track_id)
    media = source or (track and track.media)
    own = recordings.is_own(clip)
    spans = map_timeline_spans_over_clips([clip], [(start, end)])
    return [
        PassageAudio(
            track_id=clip.track_id,
            source_id=None if own else clip.source_id,
            path=media.path if media else None,
            source_start=max(float(source_start), clip.source_start),
            source_end=min(float(source_end), clip.source_end),
            lead=start - at_sec + float(source_start - spans[0][0]),
        )
        for source_start, source_end in spans
        if source_end > source_start + _EPS
    ]


def bullets_where_they_play(
    project: EpisodeProject, bullets: Iterable[StoredShowNote]
) -> list[StoredShowNote]:
    """*bullets* at the time their passage plays now.

    One whose whole passage was cut keeps the time it was stored with and is marked
    :attr:`removed`. A bullet without a passage, stored by an earlier version, keeps its time.
    """
    rows = list(bullets)
    if not any(row.passage for row in rows):
        return rows
    recordings = _Recordings(SessionTimeline(project, frozen=True))
    return [_where_it_plays(recordings, row) for row in rows]


class _Recordings:
    """Which clips play which recording file, whatever name or track they have now."""

    def __init__(self, timeline: SessionTimeline) -> None:
        self.timeline = timeline
        project = timeline.project
        self._files: dict[str, object] = {}
        self._registered: dict[object, set[str]] = {}
        for source in project.sources:
            self._registered.setdefault(self.file(source.path), set()).add(source.id)
        self._media = {t.id: self.file(t.media.path) for t in project.tracks if t.media}

    def file(self, path: str) -> object:
        """What two paths of one file share."""
        if path not in self._files:
            self._files[path] = self._identity(path)
        return self._files[path]

    def _identity(self, path: str) -> object:
        try:
            resolved = resolve_under_workspace(self.timeline.project, path)
        except (OSError, ValueError):
            return path
        try:
            stat = resolved.stat()
        except OSError:
            return str(resolved)
        return (stat.st_dev, stat.st_ino) if stat.st_ino else str(resolved)

    def is_own(self, clip: Clip) -> bool:
        """Whether *clip* plays the recording of the track it is on."""
        own = self._media.get(clip.track_id)
        return clip.source_id is None or clip.source_id in self._registered.get(own, ())

    def pieces(self, audio: PassageAudio) -> list[TimelineSourceSpan]:
        """Where *audio* plays."""
        files = {self.file(audio.path)} if audio.path else set()
        names: set[str | None] = {audio.source_id} - {None}
        if audio.source_id is None and audio.track_id in self._media:
            files.add(self._media[audio.track_id])
        for file in files:
            names |= self._registered.get(file, set())
        return [
            piece
            for track in self.timeline.project.tracks
            if (here := names | ({None} if self._unnamed(track, audio, files) else set()))
            for piece in self.timeline.source_pieces(
                track.id, audio.source_start, audio.source_end, source_ids=here, selected=True
            )
        ]

    def _unnamed(self, track: Track, audio: PassageAudio, files: Collection[object]) -> bool:
        """Whether a clip on *track* that names no source plays *audio*."""
        if track.id == audio.track_id and audio.source_id is None:
            return True
        return self._media.get(track.id) in files


def _where_it_plays(recordings: _Recordings, bullet: StoredShowNote) -> StoredShowNote:
    if not bullet.passage:
        return bullet
    issues = [issue for issue in bullet.grounding_issues if issue.message != PASSAGE_CUT]
    found = _time_now(recordings, bullet.passage, bullet.at_sec)
    if found is None:
        cut = GroundingIssue(kind="missing_evidence", token=bullet.clock, message=PASSAGE_CUT)
        return bullet.model_copy(
            update={"removed": True, "grounded": False, "grounding_issues": [*issues, cut]}
        )
    at_sec = round(found, 2)
    return bullet.model_copy(
        update={
            "removed": False,
            "at_sec": at_sec,
            "clock": format_clock(at_sec),
            "grounded": not issues,
            "grounding_issues": issues,
        }
    )


@dataclass
class _Place:
    """Pieces of the passage that play in its own order, one shortly after the other."""

    start: float
    lead: float
    """How far into the passage it starts."""
    origin: float
    """Where the passage would start if it played whole up to the last piece."""
    held: dict[int, list[tuple[float, float]]] = field(default_factory=dict)
    """The stretches of the passage that play here, by the audio they are of."""

    @property
    def seconds(self) -> float:
        every = merge_intervals([span for spans in self.held.values() for span in spans])
        return sum(end - start for start, end in every)

    def holds_head_of(self, other: _Place) -> bool:
        """Whether this place plays most of the first seconds of *other* too."""
        head = (other.lead, other.lead + _HEAD_SEC)
        whole = shared = 0.0
        for audio, spans in other.held.items():
            if min(spans)[0] > other.lead + _EPS:
                continue
            here = intersect_intervals(merge_intervals(spans), [head])
            also = intersect_intervals(here, merge_intervals(self.held.get(audio, [])))
            whole += sum(end - start for start, end in here)
            shared += sum(end - start for start, end in also)
        return shared > whole / 2


def _time_now(
    recordings: _Recordings, passage: Sequence[PassageAudio], near: float
) -> float | None:
    places = _places(recordings, passage)
    if not places:
        return None
    first = min(places, key=lambda place: (place.lead, -place.seconds))
    # A place that starts with the same words is a copy, or the first one is: the fuller one is
    # meant. One that holds only later words was moved away, or follows an insert.
    twins = [place for place in places if place is first or place.holds_head_of(first)]
    most = max(place.seconds for place in twins)
    best = min(
        (place for place in twins if place.seconds >= most * 0.8),
        key=lambda place: (abs(place.start - near), place.start),
    )
    if best.lead > min(audio.lead for audio in passage) + _EPS:
        return best.start
    return max(best.start - best.lead, _speech_before(recordings.timeline, best.start, best.lead))


def _places(recordings: _Recordings, passage: Sequence[PassageAudio]) -> list[_Place]:
    pieces = sorted(
        (
            float(piece.timeline_start),
            audio.lead + float(piece.source_start) - audio.source_start,
            float(piece.source_end - piece.source_start),
            n,
        )
        for n, audio in enumerate(passage)
        for piece in recordings.pieces(audio)
    )
    places: list[_Place] = []
    for start, lead, seconds, audio_n in pieces:
        origin = start - lead
        if not places or origin > places[-1].origin + SAME_MOMENT_SEC:
            places.append(_Place(start, lead, origin))
        places[-1].origin = origin
        places[-1].held.setdefault(audio_n, []).append((lead, lead + seconds))
    return places


def _speech_before(timeline: SessionTimeline, start: float, seconds: float) -> float:
    """Where the last speech in the *seconds* before *start* ends."""
    if seconds <= 0:
        return start
    speech = {t.id for t in timeline.project.tracks if t.role is TrackRole.DIALOGUE}
    return max(
        (
            min(clip.timeline_end, start)
            for clip in timeline.clips_near(start - seconds, start)
            if clip.track_id in speech and clip.timeline_start < start - _EPS
        ),
        default=0.0,
    )


def _same_note(stored: StoredShowNote, note: StoredShowNote) -> bool:
    """Whether *note* is proposed again: a cut since moves its time, and so its id."""
    return (
        (stored.kind, stored.text.lower()) == (note.kind, note.text.lower())
        and not stored.removed
        and abs(stored.at_sec - note.at_sec) <= SAME_MOMENT_SEC
    )


def with_new_notes(
    stored: Sequence[StoredShowNote],
    new: Sequence[StoredShowNote],
    owned: Callable[[StoredShowNote], bool],
) -> tuple[list[StoredShowNote], list[StoredShowNote]]:
    """*stored* with the *new* notes in the order they play, and what each new one became.

    A decided note never goes back to pending, and an agent leaves the host's row as it is.
    """
    kept = list(stored)
    saved: list[StoredShowNote] = []
    before = {note.id for note in stored}
    for note in new:
        same = (n for n in kept if (n.id in before or n.id == note.id) and _same_note(n, note))
        prior = next(same, None)
        if prior is None:
            # The same words were noted at this second before, and that note has moved on.
            while any(n.id == note.id for n in kept):
                note = note.model_copy(update={"id": make_proposal_id("sn", note.id)})
            kept.append(note)
        elif prior.status == "pending" and owned(prior):
            note = note.model_copy(update={"id": prior.id})
            kept = [note if n is prior else n for n in kept]
        else:
            note = prior
        saved.append(note)
    return sorted(kept, key=lambda n: (n.at_sec, n.id)), saved
