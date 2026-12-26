"""Host view and correction of which track each person's recordings land on."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, NamedTuple

from podcast_mcp.edits.session_track_remap import remap_staged_participant
from podcast_mcp.engines.track_ids import slug_track_id
from podcast_mcp.models import EpisodeProject, SessionSuggestion
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.record.landing_base import STAGED_TARGET_KINDS
from podcast_mcp.services.record.landing_math import record_source_id, record_source_prefix
from podcast_mcp.services.record.landing_room_tone import is_session_bed
from podcast_mcp.services.record.landing_sources import pending_rows
from podcast_mcp.services.record.mutation import submit_record_mutation
from podcast_mcp.services.record.service import RecordSessionService
from podcast_mcp.services.record.state import RecordSnapshot, find_participant
from podcast_mcp.services.record.track_match import (
    TrackMatch,
    held_tracks,
    known_tracks,
    resolve_session_tracks,
    suggestion_for_session,
)
from podcast_mcp.services.record.upload import RecordUploadService
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError

NEW_TRACK = "new"
RecordWrite = Callable[..., object]
"""A writer with ``submit_record_mutation``'s signature."""


@dataclass(frozen=True)
class TrackAssignment:
    """What ``assign`` would do now: tracks as ids and labels.

    ``track`` is the request (a track id or ``new``). ``staged`` means takes move in the
    project, else only the host's choice is stored. ``follows`` means the replace suggestion's
    covered track moves too.
    """

    session_id: str
    participant_id: str
    person: str
    track: str
    from_track_id: str
    from_track: str
    to_track_id: str
    to_track: str
    staged: bool
    follows: bool


class _Planned(NamedTuple):
    assignment: TrackAssignment
    match: TrackMatch
    suggestion: SessionSuggestion | None
    sources: set[str]


class RecordTrackService:
    """Plain-words track matches for the open room and the host's correction of one."""

    def __init__(self, workspace: ProjectWorkspace, session_id: str) -> None:
        self.workspace = workspace
        self.session_id = session_id
        self._room = RecordSessionService(workspace.project, session_id=session_id)

    def _matches(self, project: EpisodeProject) -> Mapping[str, TrackMatch]:
        snap = RecordSnapshot.model_validate(self._room.snapshot())
        return resolve_session_tracks(
            project, self.session_id, snap.participants, self._room.track_choices()
        )

    def matches(self) -> list[dict[str, Any]]:
        """Per recorded person: matched to an existing track, new, or ambiguous, in plain words."""
        self.workspace.reload()
        return [dict(m.as_dict()) for m in self._matches(self.workspace.project).values()]

    def plan(self, participant_id: str, track: str) -> TrackAssignment:
        """What ``assign`` would do, with its refusals. Writes nothing."""
        with self.workspace.transaction() as project:
            return self._plan(project, participant_id, track).assignment

    def already_set(self, plan: TrackAssignment) -> bool:
        """Whether ``assign`` would change neither the takes nor the stored choice."""
        return plan.from_track_id == plan.to_track_id and (
            plan.staged or self._room.track_choices().get(plan.participant_id) == plan.to_track_id
        )

    def _plan(self, project: EpisodeProject, participant_id: str, track: str) -> _Planned:
        current = self._matches(project)
        match = current.get(participant_id)
        if match is None:
            raise CodedKeyError(
                f"Unknown participant: {participant_id}. Run `podcast record tracks` "
                "(record_tracks_tool) to list the people in this session and their ids.",
                code="unknown_participant",
            )
        suggestion = suggestion_for_session(project, self.session_id)
        self._require_open(project, suggestion, match)
        held = held_tracks(project, self.session_id)
        snap = RecordSnapshot.model_validate(self._room.snapshot())
        person = find_participant(snap, participant_id)
        if person is not None and person.removed and participant_id not in held:
            raise CodedValueError(
                f"{match.display_name} was removed from this session, so their track cannot "
                "be changed.",
                code="person_removed",
            )
        target, label = self._target(project, current, match, track, snap)
        sources = _own_sources(project, self.session_id, participant_id, suggestion)
        staged = suggestion is not None and (
            bool(sources) or _has_bed(suggestion, self.session_id, participant_id)
        )
        moves = target != match.track_id
        if moves and not staged:
            self._require_target_stays(match)
        follows = bool(
            moves
            and suggestion is not None
            and staged
            and suggestion.kind == "replace"
            and match.track_id in suggestion.track_ids
        )
        if follows and suggestion is not None and target in suggestion.track_ids:
            raise CodedValueError(
                f'This replace already covers "{label}". Choose a track it does not cover, '
                "or change the session target instead.",
                code="replace_target_track",
            )
        assignment = TrackAssignment(
            session_id=self.session_id,
            participant_id=participant_id,
            person=match.display_name,
            track=track,
            from_track_id=match.track_id,
            from_track=match.track_label,
            to_track_id=target,
            to_track=label,
            staged=staged,
            follows=follows,
        )
        return _Planned(assignment, match, suggestion, sources)

    def assign(
        self, participant_id: str, track: str, *, write: RecordWrite = submit_record_mutation
    ) -> Mapping[str, Any]:
        """Put a person's recordings on an existing track, or on a new one (``track="new"``).

        Allowed until the session is accepted or placed on the timeline. When their takes are
        already staged in a pending suggestion that is one undo step, written by ``write``;
        before landing only the host's choice is kept. Refusals: ``unknown_participant``,
        ``unknown_track``, ``track_taken``, ``replace_target_track``, ``person_removed``,
        ``session_already_accepted``, ``session_skipped``.
        """
        with self.workspace.transaction() as project:
            plan, match, suggestion, sources = self._plan(project, participant_id, track)
            target, label = plan.to_track_id, plan.to_track
            if target == plan.from_track_id:
                if not plan.staged:
                    self._room.set_track_choice(participant_id, target)
                    match = self._matches(self.workspace.project)[participant_id]
                return {**match.as_dict(), "changed": False}
            if suggestion is not None and plan.staged:
                title = f"Moved {match.display_name} to {label}"
                write(
                    self.workspace,
                    title,
                    lambda p: remap_staged_participant(
                        p,
                        suggestion.id,
                        source_ids=sources,
                        bed_paths={
                            bed.path
                            for bed in suggestion.room_tone
                            if is_session_bed(bed.path, self.session_id, participant_id)
                        },
                        track_id=target,
                        track_label=label,
                        old_track_id=match.track_id,
                    ),
                    operation="remap_session_track",
                    params={
                        "session_id": self.session_id,
                        "participant_id": participant_id,
                        "track_id": target,
                        "title": title,
                    },
                )
            if not plan.staged:
                self._room.set_track_choice(participant_id, target)
            after = self._matches(self.workspace.project)[participant_id]
            out = {**after.as_dict(), "changed": True}
            if plan.follows:
                covered = (
                    f'"{label}" on its new track'
                    if label == match.track_label
                    else f'"{label}" instead of "{match.track_label}"'
                )
                out["note"] = f"This replace now covers {covered}; it follows {match.display_name}."
            return out

    def _require_target_stays(self, match: TrackMatch) -> None:
        """A replace room names the tracks it covers; their person cannot leave before staging."""
        target = RecordSnapshot.model_validate(self._room.snapshot()).target
        if target.kind == "replace" and match.track_id in target.track_ids:
            raise CodedValueError(
                f'This session replaces audio on "{match.track_label}", which is where '
                f"{match.display_name} is recorded. Change the session target instead, or move "
                "them after their takes are staged.",
                code="replace_target_track",
            )

    def _require_open(
        self, project: EpisodeProject, suggestion: SessionSuggestion | None, match: TrackMatch
    ) -> None:
        if suggestion is not None and suggestion.status == "accepted":
            raise CodedValueError(
                f"Session {suggestion.session_number} has already been accepted, so "
                f"{match.display_name}'s track can no longer be changed here. Move their clips "
                "in the edit instead.",
                code="session_already_accepted",
            )
        if suggestion is not None and suggestion.status == "skipped":
            raise CodedValueError(
                f"Session {suggestion.session_number} was skipped, so there is nothing to move.",
                code="session_skipped",
            )
        if suggestion is None and _on_timeline(project, self.session_id, match.participant_id):
            raise CodedValueError(
                f"{match.display_name}'s recordings are already on the timeline, so their track "
                "can no longer be changed here. Move their clips in the edit instead.",
                code="session_already_accepted",
            )

    def _target(
        self,
        project: EpisodeProject,
        current: Mapping[str, TrackMatch],
        match: TrackMatch,
        track: str,
        snap: RecordSnapshot,
    ) -> tuple[str, str]:
        if track.strip().lower() == NEW_TRACK:
            target, label = slug_track_id(match.participant_id), match.display_name
        else:
            pool = known_tracks(
                project,
                self.session_id,
                (slug_track_id(pid) for pid in current),
            )
            if track not in pool:
                names = ", ".join(f'"{label}" ({tid})' for tid, label in sorted(pool.items()))
                raise CodedKeyError(
                    f"Unknown track: {track}. Use one of: {names or 'none yet'}, "
                    'or "new" for a new track.',
                    code="unknown_track",
                )
            target, label = track, pool[track]
        for other in current.values():
            if other.participant_id != match.participant_id and other.track_id == target:
                if not self._holds_track(project, other, current, snap):
                    continue
                raise CodedValueError(
                    f'{other.display_name} is already on "{other.track_label}". Move them first, '
                    "or choose another track.",
                    code="track_taken",
                )
        return target, label

    def _holds_track(
        self,
        project: EpisodeProject,
        other: TrackMatch,
        current: Mapping[str, TrackMatch],
        snap: RecordSnapshot,
    ) -> bool:
        """Whether ``other`` keeps the track from a rejoiner: not once removed with nothing to land.

        A removed person holds it while they have staged or placed audio, or an acknowledged take
        or bed that landing would still copy for the session's current target. Land writes the
        project before marking an upload row landed, both inside one project transaction that
        assign's transaction excludes, so these reads never see a take as landed but unplaced.
        """
        person = find_participant(snap, other.participant_id)
        if person is None or not person.removed:
            return True
        if other.participant_id in held_tracks(project, self.session_id):
            return True
        if _has_placed_bed(project, self.session_id, other.participant_id):
            return True
        upload = RecordUploadService(project)
        tombstoned = upload.tombstoned_takes(self.session_id)
        segments, beds = pending_rows(
            project,
            upload,
            self.session_id,
            {p.participant_id: p.role for p in snap.participants},
            staged=snap.target.kind in STAGED_TARGET_KINDS,
            track_id_for=lambda pid: (
                current[pid].track_id if pid in current else slug_track_id(pid)
            ),
            segments=upload.status(session_id=self.session_id)["segments"],
            tombstoned=tombstoned,
            removed={p.participant_id for p in snap.participants if p.removed},
        )
        return any(str(row["participant_id"]) == other.participant_id for row in segments + beds)


def _own_sources(
    project: EpisodeProject,
    session_id: str,
    participant_id: str,
    suggestion: SessionSuggestion | None,
) -> set[str]:
    if suggestion is None:
        return set()
    return {
        take.source_id
        for take in suggestion.takes
        if take.source_id
        == record_source_id(session_id, take.take_index, participant_id, take.segment_index)
    }


def _has_bed(suggestion: SessionSuggestion, session_id: str, participant_id: str) -> bool:
    return any(is_session_bed(bed.path, session_id, participant_id) for bed in suggestion.room_tone)


def _on_timeline(project: EpisodeProject, session_id: str, participant_id: str) -> bool:
    pattern = re.compile(
        rf"^{re.escape(record_source_prefix(session_id))}\d+-{re.escape(participant_id)}-\d+$"
    )
    return any(pattern.match(clip.source_id or "") for clip in project.clips) or _has_placed_bed(
        project, session_id, participant_id
    )


def _has_placed_bed(project: EpisodeProject, session_id: str, participant_id: str) -> bool:
    return any(
        track.room_tone is not None
        and is_session_bed(track.room_tone.path, session_id, participant_id)
        for track in project.tracks
    )
