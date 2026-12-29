"""Copy ACK'd keepers into raw/ and register their on-record audio as clips."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from podcast_mcp.edits.comments import delete_comment
from podcast_mcp.edits.session_suggestions import (
    drop_staged_takes,
    restore_followed_tracks,
    session_suggestion_for,
)
from podcast_mcp.engines.track_media import refresh_timeline_duration
from podcast_mcp.models import (
    EpisodeProject,
)
from podcast_mcp.services.record.landing_base import STAGED_TARGET_KINDS
from podcast_mcp.services.record.landing_commit import AlignFn, LandingCommit
from podcast_mcp.services.record.landing_discard import close_take_range, take_range
from podcast_mcp.services.record.landing_errors import (
    InsertAnchorTakenError,
    RecordLandingError,
    RecordTakeOpenError,
    SessionSuggestionClosedError,
    TakeAlreadyPlacedError,
)
from podcast_mcp.services.record.landing_math import (
    needs_align_fallback,
)
from podcast_mcp.services.record.landing_plan import (
    LandSkips,
    LandWrite,
)
from podcast_mcp.services.record.landing_results import (
    DiscardTakeResult,
    LandMutation,
    LandResult,
)
from podcast_mcp.services.record.landing_room_tone import (
    room_tone_waits_on_host,
)
from podcast_mcp.services.record.landing_sources import _verified_file_revision
from podcast_mcp.services.record.landing_start import (
    own_extent_s,
)
from podcast_mcp.services.record.landing_video import (
    drop_take_media,
    drop_take_tracks,
    mark_video_discarded,
    record_landed_video,
    stage_undone_video,
)
from podcast_mcp.services.record.live_comments import (
    LIVE_COMMENT_ID_PREFIX,
)
from podcast_mcp.services.record.mutation import submit_record_mutation
from podcast_mcp.services.record.recovery_results import (
    LandConflictEntry,
    LandConflictMode,
    SessionLandResult,
)
from podcast_mcp.services.record.service import RecordSessionService
from podcast_mcp.services.record.undone_takes import landed_source_missing
from podcast_mcp.services.record.upload import (
    parse_participant_id,
    parse_upload_index,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.workspace_admission import operation, project_ref


def _validate_conflict_mode(conflict_mode: str) -> LandConflictMode:
    if conflict_mode == "skip":
        return "skip"
    if conflict_mode == "add":
        return "add"
    if conflict_mode == "replace":
        return "replace"
    raise CodedValueError(
        f"invalid conflict_mode {conflict_mode!r}; expected one of skip, add, replace",
        code="invalid_record_request",
    )


class RecordLandingService(LandingCommit):
    def land(
        self,
        *,
        align: AlignFn | None = None,
        drift_ms: float | None = None,
        conflict_mode: LandConflictMode = "skip",
        participant_id: str | None = None,
        take_index: int | None = None,
        undone: bool = False,
    ) -> LandResult:
        """Land every file-ACKed keeper, room-tone bed and live comment of this room.

        ``undone`` also lands what was landed before and left the project by Undo or by going
        back to an older version. Only the host asks for it: a land that runs by itself would
        bring back what they took out.

        Land re-reads the saved project first (``workspace.reload()``; ``mutate()``
        re-reads under the cross-process lock), so the workspace must hold no unsaved
        edits. Unsaved edits on ``workspace.project`` are discarded only when another
        writer committed since this workspace loaded or last committed, and the land
        commits on the saved copy. Callers open a request-scoped ``ProjectWorkspace`` (#503).
        """
        mode = _validate_conflict_mode(conflict_mode)
        pid_filter = parse_participant_id(participant_id) if participant_id is not None else None
        take_filter = (
            parse_upload_index(take_index, name="take_index") if take_index is not None else None
        )
        with self._land_guard():
            try:
                return self._land_locked(
                    align=align,
                    drift_ms=drift_ms,
                    conflict_mode=mode,
                    participant_id=pid_filter,
                    take_index=take_filter,
                    undone=undone,
                )
            except (SessionSuggestionClosedError, InsertAnchorTakenError):
                raise
            except Exception:
                self._mark_pending_land_failed()
                raise

    def land_session(
        self,
        *,
        conflict_mode: LandConflictMode = "skip",
        participant_id: str | None = None,
        take_index: int | None = None,
        align: AlignFn | None = None,
        drift_ms: float | None = None,
    ) -> SessionLandResult:
        """Host late-landing entry point for any open or ended session with structured conflicts."""
        from podcast_mcp.services.record.sessions import load_session_recovery_state

        mode = _validate_conflict_mode(conflict_mode)
        pid_filter = parse_participant_id(participant_id) if participant_id is not None else None
        take_filter = (
            parse_upload_index(take_index, name="take_index") if take_index is not None else None
        )
        with operation(project_ref(self.workspace.project)):
            state = load_session_recovery_state(self.workspace.project, self.session_id)
            if (
                state is None
                and RecordSessionService.active_session_id(self.workspace.project)
                != self.session_id
            ):
                raise FileNotFoundError(f"record session not found: {self.session_id}")
            if state is not None and state[0].state in ("recording", "paused"):
                raise RecordTakeOpenError
            undone = self._takes_taken_out() if mode == "skip" else set()
            try:
                landed = self.land(
                    align=align,
                    drift_ms=drift_ms,
                    conflict_mode=mode,
                    participant_id=pid_filter,
                    take_index=take_filter,
                    undone=mode == "skip",
                )
                stage_undone_video(
                    self.workspace.project,
                    self.session_id,
                    undone - self._takes_taken_out(),
                )
            except SessionSuggestionClosedError:
                if mode != "skip":
                    raise
                landed = {
                    "session_id": self.session_id,
                    "clips": [],
                    "comments": [],
                    "staged": [],
                    "align_fallback": False,
                    "ingest_suggest": False,
                    "drift_ms": drift_ms,
                    "drift": [],
                    "deferred_rollbacks_pending": self._deferred_rollbacks_pending(),
                    "room_tone_asks": [],
                }
            conflicts = self._collect_conflicts(participant_id=pid_filter, take_index=take_filter)
            return {**landed, "conflicts": conflicts}

    def _takes_taken_out(self) -> set[tuple[str, int]]:
        """``(participant, take)`` of each that landed and has no sound in the project now."""
        roles = {p.participant_id: p.role for p in self._snapshot().participants}
        landed: dict[tuple[str, int], bool] = {}
        for row in self._upload.status(session_id=self.session_id)["segments"]:
            if row.get("landed"):
                key = (str(row["participant_id"]), int(row["take_index"]))
                out = landed_source_missing(self.workspace.project, self.session_id, row, roles)
                landed[key] = landed.get(key, True) and out
        return {key for key, out in landed.items() if out}

    def _collect_conflicts(
        self,
        *,
        participant_id: str | None = None,
        take_index: int | None = None,
    ) -> list[LandConflictEntry]:
        status = self._upload.status(session_id=self.session_id, participant_id=participant_id)
        conflicts: list[LandConflictEntry] = []
        for row in status["segments"]:
            if take_index is not None and int(row["take_index"]) != take_index:
                continue
            if row.get("land_failed") and row.get("land_conflict_reason"):
                conflicts.append(
                    {
                        "take_index": int(row["take_index"]),
                        "participant_id": str(row["participant_id"]),
                        "segment_index": int(row["segment_index"]),
                        "reason": str(row["land_conflict_reason"]),
                    }
                )
        return conflicts

    def room_tone_waits_for_first_take(self, participant_id: str) -> bool:
        """A bed that nothing can hold until a take is here.

        An insert or replace session holds it on a staged take. A removed person's lands only
        beside a take of theirs that is kept (``pending_rows``).
        """
        snap = self._snapshot()
        if any(p.participant_id == participant_id and p.removed for p in snap.participants):
            gone = set(self._upload.tombstoned_takes(self.session_id))
            if not any(
                str(row["participant_id"]) == participant_id
                and row.get("file_ack")
                and int(row["take_index"]) not in gone
                for row in self._upload.status(session_id=self.session_id)["segments"]
            ):
                return True
        return (
            snap.target.kind in STAGED_TARGET_KINDS
            and session_suggestion_for(self.workspace.project, self.session_id) is None
        )

    def _mark_pending_land_failed(self) -> None:
        status = self._upload.status(session_id=self.session_id)
        for row in status["segments"] + self._upload.room_tone_status(session_id=self.session_id):
            if row.get("file_ack") and not row.get("landed") and not room_tone_waits_on_host(row):
                self._upload.mark_land_failed(
                    session_id=self.session_id,
                    take_index=int(row["take_index"]),
                    participant_id=str(row["participant_id"]),
                    segment_index=int(row["segment_index"]),
                    expected_sha256=row.get("file_sha256"),
                )

    def _land_locked(
        self,
        *,
        align: AlignFn | None,
        drift_ms: float | None,
        reload: bool = True,
        session_closed: bool | None = None,
        conflict_mode: LandConflictMode = "skip",
        participant_id: str | None = None,
        take_index: int | None = None,
        undone: bool = False,
    ) -> LandResult:
        try:
            return self._land_planned(
                align=align,
                drift_ms=drift_ms,
                reload=reload,
                session_closed=session_closed,
                conflict_mode=conflict_mode,
                participant_id=participant_id,
                take_index=take_index,
                undone=undone,
            )
        finally:
            self._plan = None

    def _land_planned(
        self,
        *,
        align: AlignFn | None,
        drift_ms: float | None,
        reload: bool = True,
        session_closed: bool | None = None,
        conflict_mode: LandConflictMode = "skip",
        participant_id: str | None = None,
        take_index: int | None = None,
        undone: bool = False,
    ) -> LandResult:
        if reload:
            # Land callers open their workspace before the body read / land lock wait;
            # adopt any land another request committed meanwhile (#503).
            self.workspace.reload()
        self._retry_deferred_rollbacks()
        inputs = self._read_land_inputs()
        scope = self._scope_land(
            inputs,
            session_closed=session_closed,
            conflict_mode=conflict_mode,
            participant_id=participant_id,
            take_index=take_index,
            undone=undone,
        )
        self._preflight_land(inputs, scope)
        copies = self._copy_pending(
            inputs,
            scope,
            conflict_mode=conflict_mode,
            drift_ms=drift_ms,
        )
        comments = self._comments_to_land(
            inputs, scope, copies.keepers, participant_id=participant_id, take_index=take_index
        )
        fallback = needs_align_fallback(
            inputs.snap.takes, tombstoned=inputs.tombstoned, drift_ms=copies.drift_ms
        )
        if not copies.keepers and not comments and not copies.room_tone:
            return {
                "session_id": self.session_id,
                "clips": [],
                "comments": [],
                "align_fallback": fallback,
                "ingest_suggest": False,
                "drift_ms": copies.drift_ms,
                "drift": copies.drift,
                "deferred_rollbacks_pending": self._deferred_rollbacks_pending(),
                "room_tone_asks": copies.asks,
                "staged": [],
            }

        # Hash each copy once, before any project lock (#365); under it only a stat runs.
        workspace_dir = Path(self.workspace.project.workspace_dir)
        for item in copies.keepers + copies.room_tone:
            item["raw_revision"] = _verified_file_revision(
                workspace_dir / str(item["rel"]), item.get("file_sha256")
            )

        history_params: dict[str, Any] = {"session_id": self.session_id}
        label = self._land_label(inputs, scope, copies.keepers, history_params)
        write = LandWrite(
            inputs=inputs,
            scope=scope,
            copies=copies,
            comments=comments,
            conflict_mode=conflict_mode,
            align_fallback=fallback,
            workspace_dir=workspace_dir,
            history_params=history_params,
            skips=LandSkips(),
        )

        def mutate(project: EpisodeProject) -> LandMutation:
            return self._place_land(project, write, align)

        landed, confirmed = self._commit_land(write, label, mutate)
        return self._finish_land(write, landed, confirmed)

    def delete_take(self, take_index: int) -> DiscardTakeResult:
        """Discard take ``take_index`` (clips, sources, live comments), then land what remains.

        Same precondition as ``land``: the discard and the land re-read the saved
        project, so unsaved edits on ``workspace.project`` are discarded.
        """
        take = parse_upload_index(take_index, name="take_index")
        with self._land_guard():
            return self._delete_take_locked(take)

    def _delete_take_locked(self, take: int) -> DiscardTakeResult:
        snap = self._snapshot()
        if snap.take_index == take and snap.state in ("recording", "paused"):
            raise RecordLandingError("take is still open")
        if not self._upload.take_manifest_terminal(self.session_id, take, snap):
            raise RecordLandingError("take manifest is not terminal")
        prefix = f"rec-{self.session_id}-{take}-"
        comment_ids = self._comments.ids_for_take(self.session_id, take)

        was_closed = [False]
        recorded = self._contest_inputs(extra_tombstoned={take})
        inputs = self._read_land_inputs()
        self._plan = None
        defaults = self.workspace.effective_config()
        record_landed_video(self.workspace, self.session_id, take)

        def mutate(project: EpisodeProject) -> None:
            placed = session_suggestion_for(project, self.session_id)
            was_closed[0] = placed is not None and placed.status != "pending"
            if (
                placed is not None
                and placed.status == "accepted"
                and any(row.take_index == take for row in placed.takes)
            ):
                raise TakeAlreadyPlacedError(
                    f"Take {take} is already on the timeline as part of Session "
                    f"{placed.session_number}. Undo the accept to discard it."
                )
            self._require_last_take(project, take)
            pieces = [
                row
                for row in (placed.takes if placed is not None else [])
                if row.take_index == take
            ]
            discarded_tracks = {piece.track_id for piece in pieces}
            discarded_people = {
                piece.source_id.removeprefix(prefix).rsplit("-", 1)[0] for piece in pieces
            }
            extent_before = own_extent_s(project.clips, self.session_id)
            hole = take_range(project, inputs, self.session_id, take, defaults=defaults)
            drop_tracks, camera_tracks = drop_take_media(project, self.session_id, take, prefix)
            drop_staged_takes(project, self.session_id, take)
            restore_followed_tracks(
                project,
                self.session_id,
                contested=self._contested_tracks(project, *recorded, release=discarded_people),
                only=discarded_tracks,
            )
            drop_take_tracks(project, drop_tracks, camera_tracks)
            for comment_id in comment_ids:
                if str(comment_id).startswith(LIVE_COMMENT_ID_PREFIX):
                    delete_comment(project, comment_id)
            refresh_timeline_duration(project)
            self._close_start_tail(project, extent_before)
            if hole is not None:
                close_take_range(project, self.session_id, hole, defaults=defaults)
                refresh_timeline_duration(project)

        submit_record_mutation(
            self.workspace,
            f"discard take {take}",
            mutate,
            operation="record_discard_take",
            params={"take_index": take},
        )
        staged = inputs.snap.target.kind in STAGED_TARGET_KINDS
        self._upload.tombstone_take(self.session_id, take, restage=staged)
        mark_video_discarded(self.workspace.project, self.session_id, take)
        self._comments.delete_take(self.session_id, take)
        # Tell the room now: a host that holds a frame from before the tombstone would
        # read ``discarded: false`` for this take until the next frame.
        self._room.publish_snapshot()
        # The discard mutation just re-read and committed the project under the land lock.
        landed = self._land_locked(
            align=None,
            drift_ms=None,
            reload=False,
            session_closed=was_closed[0] if staged else None,
        )
        return {**landed, "discarded_take": take}
