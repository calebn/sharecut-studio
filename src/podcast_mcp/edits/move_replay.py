"""What someone put on the timeline while a pipeline step cut a copy of it, moved by those cuts.

Only what the two sides say differently is moved; the step moved the rest on its own copy. A
cut's record for Restore (``ReinsertClips``) gets what it would hold had the additions been there.
"""

from __future__ import annotations

from collections.abc import Collection, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeVar

from pydantic import BaseModel

from podcast_mcp.edits.chapter_audio import audio_at
from podcast_mcp.edits.comment_remap import (
    remap_review_anchors_for_cuts,
    shift_review_anchors_for_insert,
)
from podcast_mcp.edits.envelope_ripple import capture_levels, curve_tracks, cut_levels, open_levels
from podcast_mcp.edits.move_places import Chain
from podcast_mcp.edits.overlay_sound_levels import sound_lanes
from podcast_mcp.edits.padded_cut import settle_padded_cut
from podcast_mcp.edits.reinsert import AnchorsHeld, PadEdges, capture_anchors, pad_record
from podcast_mcp.edits.ripple import RippledSpan
from podcast_mcp.edits.timeline_follow import follow_moves
from podcast_mcp.edits.timeline_moves import CutOut, Opened, TimelineMove
from podcast_mcp.models import AppliedEditRecord, EditDecision, EpisodeProject, ReinsertClips
from podcast_mcp.models.editorial import AnchorBefore, SeamLevels
from podcast_mcp.util.tracks import dialogue_track_ids

_EPS = 1e-9
_NEAR_SEC = 1e-6
_Item = TypeVar("_Item", bound=BaseModel)
_Row = Mapping[str, Any]


def _by(rows: Iterable[_Row], *names: str) -> dict[tuple[Any, ...], _Row]:
    return {tuple(row[name] for name in names): row for row in rows}


def _differing(a: Iterable[_Row], b: Iterable[_Row], *names: str) -> set[tuple[Any, ...]]:
    one, other = _by(a, *names), _by(b, *names)
    return {key for key in one.keys() | other.keys() if one.get(key) != other.get(key)}


@dataclass(frozen=True)
class Additions:
    """What is on the timeline's clock and not the same on two sides, by id."""

    ids: Mapping[str, frozenset[str]]
    curves: frozenset[tuple[str, str]]
    chapters: bool

    @classmethod
    def between(cls, base: _Row, theirs: _Row) -> Additions:
        """From the two projects in the shape they are merged in (``project_merge_data``)."""

        def program(side: _Row, name: str) -> list[_Row]:
            rows: list[_Row] = side["timeline"]["program"][name]
            return rows

        lists = {
            "comments": lambda side: side["review"]["comments"],
            "decisions": lambda side: side["editorial"]["edit_decisions"],
            "pickups": lambda side: side["editorial"]["session_suggestions"],
            "social": lambda side: side["social"]["clip_candidates"],
            "shots": lambda side: program(side, "shots"),
            "overlays": lambda side: program(side, "overlays"),
        }
        return cls(
            ids={
                name: frozenset(key for (key,) in _differing(rows(base), rows(theirs), "id"))
                for name, rows in lists.items()
            },
            curves=frozenset(
                (track_id, parameter)
                for track_id, parameter in _differing(
                    base["mix"]["automation_envelopes"],
                    theirs["mix"]["automation_envelopes"],
                    "track_id",
                    "parameter",
                )
            ),
            chapters=base["editorial"]["chapters"] != theirs["editorial"]["chapters"],
        )

    def of(self, name: str, items: Iterable[_Item]) -> list[_Item]:
        return [item for item in items if getattr(item, "id", None) in self.ids[name]]

    def put_back(self, name: str, items: Iterable[_Item], moved: Iterable[_Item]) -> list[_Item]:
        """``items`` with the ones that differ as they are in ``moved``, or gone."""
        now = {getattr(item, "id", None): item for item in moved}
        return [
            now.get(key, item) if key in self.ids[name] else item
            for item in items
            if (key := getattr(item, "id", None)) in now or key not in self.ids[name]
        ]


def moved_tracks(
    project: EpisodeProject, move: CutOut | Opened, speakers: Collection[str]
) -> tuple[str, ...]:
    """The tracks that ``move`` takes along in ``project``: its speakers, and any other it names.

    ``speakers`` are the dialogue tracks of the project that the move was made on.
    """
    others = [tid for tid in move.track_ids or () if tid not in speakers]
    return (*dialogue_track_ids(project), *others)


@dataclass
class _Side:
    """A project with nothing on it but the additions, while the moves are made on it."""

    project: EpisodeProject
    speakers: Collection[str]
    cuts: list[RippledSpan] = field(default_factory=list)
    settles: bool = False
    #: The moves so far, and how many of them each cut follows.
    made: list[TimelineMove] = field(default_factory=list)
    after: list[int] = field(default_factory=list)

    def cut(self, move: CutOut) -> None:
        tracks = moved_tracks(self.project, move, self.speakers)
        project = self.project
        for start, end in sorted(move.spans, reverse=True):
            held = AnchorsHeld.of(project)
            levels = capture_levels(project, start, end, {*tracks, *sound_lanes(project)})
            cut_levels(project, [(start, end)], tracks)
            remap_review_anchors_for_cuts(
                project, [(start, end)], collapse=move.collapse, sync=False, track_ids=tracks
            )
            anchors = capture_anchors(project, held, start, end, collapse=move.collapse)
            inverse = ReinsertClips(duration_sec=end - start, anchors=anchors, levels=levels)
            self.cuts.append(RippledSpan(start, end, {}, inverse, tuple(held.chapters)))
            self.after.append(len(self.made))
            self.made.append(CutOut(((start, end),)))
        self.settles = not move.collapse

    def open(self, move: Opened) -> None:
        tracks = moved_tracks(self.project, move, self.speakers)
        if move.duration > 0:
            open_levels(self.project, move.at, move.duration, tracks)
        else:
            cut_levels(self.project, [(move.at + move.duration, move.at)], tracks)
        shift_review_anchors_for_insert(
            self.project, move.at, move.duration, sync=False, track_ids=tracks
        )
        if self.settles:
            cut = self.cuts[-1]
            offset = move.at - cut.start
            pad = pad_record(sec=move.duration, offset_from_seam=offset, room_tone_clip_ids=[])
            self.cuts[-1:] = settle_padded_cut(self.project, [cut], PadEdges(pad))
        self.settles = False
        self.made.append(move)

    def name_audio(self, project: EpisodeProject) -> None:
        """Say which audio a chapter was on that a cut beside it squeezed out, as ``project`` had it.

        Restore puts it back with that audio (:class:`AnchorBefore`).
        """
        for cut, after in zip(self.cuts, self.after, strict=True):
            for anchor in cut.inverse.anchors if cut.inverse else ():
                length = cut.end - cut.start
                if anchor.chapter is None or anchor.post_start is not None:
                    continue
                if 0.0 <= anchor.start <= length:
                    continue
                then = Chain(self.made[:after])
                now = cut.start + anchor.start
                at = next(
                    (
                        chapter.time
                        for chapter in project.chapters
                        if chapter.title == anchor.chapter.title
                        and abs(then.point(chapter.time) - now) <= _NEAR_SEC
                    ),
                    None,
                )
                if at is None:
                    continue
                early = anchor.start < 0.0
                seam = at - anchor.start + (0.0 if early else length)
                if found := audio_at(project, at, seam=seam, before_seam=early):
                    anchor.track_id, anchor.source = found[0], found[1]
                    anchor.id = f"play:{found[2]}"


@dataclass(frozen=True)
class Replayed:
    project: EpisodeProject
    #: What each cut took of the additions, for Restore.
    cuts: Sequence[RippledSpan]


def replayable(moves: Sequence[TimelineMove]) -> list[CutOut | Opened] | None:
    """``moves`` when :func:`replay_moves` can make them, else ``None``.

    A part moved elsewhere, and a take put in the place of another, do more than they note.
    """
    plain = [m for m in moves if isinstance(m, CutOut | Opened) and m.track_ids != ()]
    return plain if len(plain) == len(moves) else None


def _touching(project: EpisodeProject, additions: Additions) -> EpisodeProject:
    """``project`` with only its additions, and the shots that tell how those move."""
    program = project.timeline.program
    ends = [shot.end for shot in additions.of("shots", program.shots)]
    shots = [
        shot
        for shot in program.shots
        if shot.id in additions.ids["shots"] or any(abs(shot.start - end) <= _EPS for end in ends)
    ]
    overlays = additions.of("overlays", program.overlays)
    editorial = project.editorial
    curves = [
        env
        for env in project.mix.automation_envelopes
        if (env.track_id, env.parameter) in additions.curves
    ]
    small = project.model_copy(
        update={
            "timeline": project.timeline.model_copy(
                update={
                    "clips": [],
                    "program": program.model_copy(update={"shots": shots, "overlays": overlays}),
                }
            ),
            "editorial": editorial.model_copy(
                update={
                    "edit_decisions": [
                        e
                        for e in additions.of("decisions", editorial.edit_decisions)
                        if curve_tracks(e)
                    ],
                    "chapters": editorial.chapters if additions.chapters else [],
                    "session_suggestions": additions.of("pickups", editorial.session_suggestions),
                    "edit_log": [],
                }
            ),
            "mix": project.mix.model_copy(update={"automation_envelopes": curves}),
            "social": project.social.model_copy(
                update={"clip_candidates": additions.of("social", project.social.clip_candidates)}
            ),
            "review": project.review.model_copy(
                update={"comments": additions.of("comments", project.review.comments)}
            ),
        }
    )
    small._timeline_moves = None
    return small


def replay_moves(
    project: EpisodeProject,
    moves: Sequence[CutOut | Opened],
    additions: Additions,
    speakers: Collection[str],
) -> Replayed:
    """``project`` with its ``additions`` where ``moves`` put them, its clips as they are.

    ``speakers`` are the dialogue tracks there were when the step began. A suggestion on an exact
    range stays: only on the clips after the moves can it be told whether it still plays the same
    (:func:`~podcast_mcp.edits.timeline_follow.follow_moves`).
    """
    side = _Side(_touching(project, additions), speakers)
    for move in moves:
        if isinstance(move, CutOut):
            side.cut(move)
        else:
            side.open(move)
    side.name_audio(project)
    changed = additions.of("decisions", project.editorial.edit_decisions)
    plain = [e for e in changed if not curve_tracks(e) and e.exact_range is None]
    decisions = [
        *(e for e in changed if e.exact_range is not None),
        *side.project.editorial.edit_decisions,
        *follow_moves(
            side.project, plain, [(moved_tracks(project, m, speakers), m) for m in moves]
        ),
    ]
    return Replayed(_put_back(project, additions, side.project, decisions), side.cuts)


def _put_back(
    project: EpisodeProject,
    additions: Additions,
    moved: EpisodeProject,
    decisions: Sequence[EditDecision],
) -> EpisodeProject:
    """``project`` with its additions as they are in ``moved``, and its other parts untouched."""
    timeline, editorial, mix = project.timeline, project.editorial, project.mix
    social, review, program = project.social, project.review, project.timeline.program
    put = additions.put_back
    now = moved.timeline.program
    curves = {(env.track_id, env.parameter): env for env in moved.mix.automation_envelopes}
    fields = {
        "timeline": timeline.model_copy(
            update={
                "program": program.model_copy(
                    update={
                        "shots": put("shots", program.shots, now.shots),
                        "overlays": put("overlays", program.overlays, now.overlays),
                    }
                )
            }
        ),
        "editorial": editorial.model_copy(
            update={
                "edit_decisions": put("decisions", editorial.edit_decisions, decisions),
                "chapters": (moved if additions.chapters else project).editorial.chapters,
                "session_suggestions": put(
                    "pickups", editorial.session_suggestions, moved.editorial.session_suggestions
                ),
            }
        ),
        "mix": mix.model_copy(
            update={
                "automation_envelopes": [
                    curves.get((env.track_id, env.parameter), env)
                    for env in mix.automation_envelopes
                ]
            }
        ),
        "social": social.model_copy(
            update={
                "clip_candidates": put(
                    "social", social.clip_candidates, moved.social.clip_candidates
                )
            }
        ),
        "review": review.model_copy(
            update={"comments": put("comments", review.comments, moved.review.comments)}
        ),
    }
    return project.model_copy(update=fields)


def _anchor_key(anchor: AnchorBefore) -> Hashable:
    if anchor.chapter is None:
        return anchor.kind, anchor.id
    return anchor.kind, anchor.chapter.title, round(anchor.start, 6)


def _levels_key(row: SeamLevels) -> Hashable:
    return row.track_id, row.parameter, row.decision_id


def _amended(
    rows: Sequence[_Item],
    base: Sequence[_Item],
    theirs: Sequence[_Item],
    key: Any,
) -> list[_Item]:
    """``rows`` with what ``theirs`` has differently from ``base``."""
    then, now = {key(row): row for row in base}, {key(row): row for row in theirs}
    differ = {k for k in then.keys() | now.keys() if then.get(k) != now.get(k)}
    return [
        *(row for row in rows if key(row) not in differ),
        *(row for k, row in now.items() if k in differ),
    ]


def _places(project: EpisodeProject) -> dict[tuple[str, str], int]:
    """The place of each comment, waiting session and saved clip among the others."""
    comments, sessions = project.review.comments, project.editorial.session_suggestions
    clips = project.social.clip_candidates
    return {
        **{("comment", row.id): index for index, row in enumerate(comments)},
        **{("session", row.id): index for index, row in enumerate(sessions)},
        **{("social_clip", row.id): index for index, row in enumerate(clips)},
    }


def add_to_restore(
    records: Sequence[AppliedEditRecord],
    base: Sequence[RippledSpan],
    theirs: Sequence[RippledSpan],
    project: EpisodeProject,
) -> None:
    """Let the ``records`` of the cuts put back what someone added meanwhile (mutates them).

    ``base`` and ``theirs`` say what the cuts took of the two sides, in the order they were made.
    ``project`` is their side before the cuts, which tells the place of what each cut took.
    """
    places = _places(project)
    # The places of the comments and clips that the cuts so far took away.
    gone: dict[str, list[int]] = {"comment": [], "session": [], "social_clip": []}

    def placed(anchor: AnchorBefore) -> AnchorBefore:
        place = places.get((anchor.kind, anchor.id or ""))
        if place is None:
            return anchor
        before = sum(at < place for at in gone[anchor.kind])
        return anchor.model_copy(update={"index": place - before})

    left = 0
    for was, now in zip(base, theirs, strict=True):
        found = next(
            (
                index
                for index in range(left, len(records))
                if records[index].timeline_start == was.start
                and records[index].timeline_end == was.end
            ),
            None,
        )
        if found is None:
            continue
        left = found + 1
        inverse, old, new = records[found].inverse, was.inverse, now.inverse
        if old is None or new is None or not isinstance(inverse, ReinsertClips):
            continue
        anchors = [
            placed(anchor)
            for anchor in _amended(inverse.anchors, old.anchors, new.anchors, _anchor_key)
        ]
        for anchor in anchors:
            # A session leaves no hole in its list, and a comment on no audio stays at the seam.
            taken = anchor.comment is not None or anchor.social_clip is not None
            if not taken or anchor.post_start is not None:
                continue
            if (place := places.get((anchor.kind, anchor.id or ""))) is not None:
                gone[anchor.kind].append(place)
        records[found].inverse = inverse.model_copy(
            update={
                "anchors": anchors,
                "levels": _amended(
                    inverse.levels or [], old.levels or [], new.levels or [], _levels_key
                ),
            }
        )
