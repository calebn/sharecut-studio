"""Plan one land and copy its recordings into raw/."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from podcast_mcp.edits.clipping_regions import clipping_regions_from_ms
from podcast_mcp.edits.insert_anchor import (
    capture_insert_anchor,
)
from podcast_mcp.edits.session_suggestions import (
    session_suggestion_for,
)
from podcast_mcp.models import (
    EpisodeProject,
)
from podcast_mcp.project.history.summary import record_land_title
from podcast_mcp.services.record.landing_base import STAGED_TARGET_KINDS
from podcast_mcp.services.record.landing_drift import measure_keeper_drifts, wav_pcm_info
from podcast_mcp.services.record.landing_edits import (
    LandedEdits,
    session_edits,
)
from podcast_mcp.services.record.landing_errors import (
    RecordLandingError,
)
from podcast_mcp.services.record.landing_marks import LandingMarks
from podcast_mcp.services.record.landing_math import (
    clip_timeline_s,
    duration_s,
    record_session_number,
    record_source_id,
    session_end_origin_s,
    session_landed_before,
    session_placement,
    session_take_offsets_s,
)
from podcast_mcp.services.record.landing_plan import (
    LandCopies,
    LandInputs,
    LandScope,
)
from podcast_mcp.services.record.landing_room_tone import (
    room_tone_waits_on_host,
)
from podcast_mcp.services.record.landing_room_tone_beds import (
    copy_room_tone_beds,
)
from podcast_mcp.services.record.landing_sources import (
    _copy_into_raw,
    _registered_source_file,
    _verified_file_revision,
    pending_rows,
)
from podcast_mcp.services.record.landing_spans import (
    ArrivedFile,
    clip_spans_for,
    detect_partial_conflict,
)
from podcast_mcp.services.record.landing_staging import LandingStaging
from podcast_mcp.services.record.live_comments import as_hosts_only_if_unpinned
from podcast_mcp.services.record.live_comments_results import LiveCommentRow
from podcast_mcp.services.record.names import display_labels
from podcast_mcp.services.record.recovery_results import (
    CONFLICT_PARTIAL_ALREADY_PLACED,
    CONFLICT_SUGGESTION_CLOSED,
    LandConflictMode,
)
from podcast_mcp.services.record.state import (
    InsertTarget,
)
from podcast_mcp.services.record.upload import (
    ROOM_TONE_MAX_PCM_BYTES,
)
from podcast_mcp.util.progress import ProgressTask, resolve_progress_task

log = logging.getLogger("podcast_mcp.services.record.landing")


class LandingCopy(LandingMarks, LandingStaging):
    def _read_land_inputs(self) -> LandInputs:
        from podcast_mcp.services.record.sessions import load_session_landed_origin_s

        snap = self._snapshot()
        # One answer to "who is on which track" for this whole land, so the pre-lock checks and
        # the placement under the lock cannot disagree.
        self._plan = self._track_matches(self.workspace.project, snap)
        tombstoned = self._upload.tombstoned_takes(self.session_id)
        landed_before_planning = session_landed_before(self.workspace.project, self.session_id)
        stored_origin_s = load_session_landed_origin_s(self.workspace.project, self.session_id)
        end_origin_s = (
            session_end_origin_s(
                self.workspace.project,
                self.session_id,
                stored_origin_s=stored_origin_s,
            )
            if snap.target.kind == "end"
            else None
        )
        anchor_s = (
            round(
                session_placement(
                    self.workspace.project.clips,
                    self.session_id,
                    snap.target,
                    origin_override_s=end_origin_s,
                )
                * 1000
            )
            / 1000.0
        )
        offsets = session_take_offsets_s(
            snap.takes,
            self.workspace.project.clips,
            self.session_id,
            snap.target,
            tombstoned=tombstoned,
            origin_override_s=end_origin_s,
        )
        names = display_labels(snap.participants)
        roles = {person.participant_id: person.role for person in snap.participants}
        status = self._upload.status(session_id=self.session_id)
        return LandInputs(
            snap=snap,
            tombstoned=tombstoned,
            at_start=snap.target.kind == "start",
            landed_before_planning=landed_before_planning,
            stored_origin_s=stored_origin_s,
            end_origin_s=end_origin_s,
            anchor_s=anchor_s,
            offsets=offsets,
            names=names,
            roles=roles,
            segments=status["segments"],
        )

    def _scope_land(
        self,
        inputs: LandInputs,
        *,
        session_closed: bool | None,
        conflict_mode: LandConflictMode,
        participant_id: str | None,
        take_index: int | None,
        undone: bool = False,
    ) -> LandScope:
        staged = inputs.snap.target.kind in STAGED_TARGET_KINDS
        removed = {person.participant_id for person in inputs.snap.participants if person.removed}
        pending, pending_room_tone = pending_rows(
            self.workspace.project,
            self._upload,
            self.session_id,
            inputs.roles,
            staged=staged,
            undone=inputs.snap.takes if undone else None,
            track_id_for=self._track_id_for,
            segments=inputs.segments,
            tombstoned=inputs.tombstoned,
            removed=removed,
        )
        pending_room_tone = [row for row in pending_room_tone if not room_tone_waits_on_host(row)]
        if participant_id is not None:
            pending = [row for row in pending if str(row["participant_id"]) == participant_id]
            pending_room_tone = [
                row for row in pending_room_tone if str(row["participant_id"]) == participant_id
            ]
        if take_index is not None:
            pending = [row for row in pending if int(row["take_index"]) == take_index]
            pending_room_tone = []
        refuse_closed = session_closed is None
        closed = staged and (
            self._suggestion_closed() if session_closed is None else session_closed
        )
        bypass_closed_staged = closed and conflict_mode in ("add", "replace")
        if bypass_closed_staged:
            staged = False
            closed = False
        if closed:
            if pending or pending_room_tone:
                for row in pending:
                    self._upload.mark_land_failed(
                        session_id=self.session_id,
                        take_index=int(row["take_index"]),
                        participant_id=str(row["participant_id"]),
                        segment_index=int(row["segment_index"]),
                        expected_sha256=row.get("file_sha256"),
                        reason=CONFLICT_SUGGESTION_CLOSED,
                    )
                self._refuse_closed(refuse_closed)
            pending, pending_room_tone = [], []
        return LandScope(
            pending=pending,
            pending_room_tone=pending_room_tone,
            staged=staged,
            closed=closed,
            bypass_closed_staged=bypass_closed_staged,
            refuse_closed=refuse_closed,
        )

    def _preflight_land(self, inputs: LandInputs, scope: LandScope) -> None:
        target = inputs.snap.target
        if scope.pending and scope.staged and isinstance(target, InsertTarget):
            held = session_suggestion_for(self.workspace.project, self.session_id)
            self._refuse_taken_anchor(
                self.workspace.project,
                held.anchor
                if held is not None
                else capture_insert_anchor(self.workspace.project, target.at_sec),
            )
        for row in scope.pending_room_tone:
            acked = self._gate_acked(row, inputs.roles, mark=False)
            if acked is None:
                continue
            try:
                size = acked.stat().st_size
            except OSError:
                size = 0
            if size > ROOM_TONE_MAX_PCM_BYTES + 44:
                raise RecordLandingError("room tone too large")

    def _copy_pending(
        self,
        inputs: LandInputs,
        scope: LandScope,
        *,
        conflict_mode: LandConflictMode,
        drift_ms: float | None,
    ) -> LandCopies:
        pending, pending_room_tone = scope.pending, scope.pending_room_tone
        copied: list[dict[str, Any]] = []
        with resolve_progress_task(
            "record_land_tool",
            "Landing full-quality recordings",
            total=max(len(pending) + len(pending_room_tone), 1),
            prefer_parent=True,
        ) as progress:
            progress.set_phase("drift", "Checking sample-count vs recording clock")
            if pending:
                measured_drift, drift_rows = measure_keeper_drifts(
                    session_id=self.session_id,
                    takes=inputs.snap.takes,
                    segments=list(inputs.segments),
                    acked_wav=self._upload.acked_wav,
                    tombstoned=inputs.tombstoned,
                    roles=inputs.roles,
                )
            else:
                measured_drift, drift_rows = None, []
            if drift_ms is None:
                drift_ms = measured_drift
            log.info(
                "record land drift session=%s max_abs_ms=%s per_participant=%s",
                self.session_id,
                drift_ms,
                drift_rows,
            )
            progress.set_phase("copy", "Copying full-quality recordings into raw/")
            edits = (
                self._edits_since_landing(self.workspace.project, inputs, pending)
                if pending
                else None
            )
            for row in pending:
                self._copy_keeper(
                    row,
                    inputs,
                    edits,
                    copied,
                    progress,
                    precheck=not scope.staged,
                    conflict_mode=conflict_mode,
                )
            progress.set_phase("copy", "Copying room-tone beds into raw/")
            room_tone_copied, asks = copy_room_tone_beds(
                self.workspace.project,
                self._upload,
                self.session_id,
                pending_room_tone,
                inputs.names,
                progress=progress,
                gate=lambda row: self._gate_acked(row, inputs.roles),
                track_of=self._track_id_for,
                pcm_info=wav_pcm_info,
            )
            if not pending and not pending_room_tone:
                progress.advance()
        return LandCopies(
            keepers=copied,
            room_tone=room_tone_copied,
            asks=asks,
            drift_ms=drift_ms,
            drift=drift_rows,
        )

    def _edits_since_landing(
        self, project: EpisodeProject, inputs: LandInputs, rows: Iterable[Mapping[str, Any]]
    ) -> LandedEdits | None:
        arriving = {
            self._landed_source_id(
                str(row["participant_id"]), int(row["take_index"]), int(row["segment_index"])
            )
            for row in rows
        }
        defaults = self.workspace.effective_config()
        return session_edits(project, inputs, self.session_id, arriving, defaults=defaults)

    def _copy_keeper(
        self,
        row: dict[str, Any],
        inputs: LandInputs,
        edits: LandedEdits | None,
        copied: list[dict[str, Any]],
        progress: ProgressTask,
        *,
        precheck: bool,
        conflict_mode: LandConflictMode,
    ) -> None:
        pid = str(row["participant_id"])
        take = int(row["take_index"])
        segment = int(row["segment_index"])
        acked = self._gate_acked(row, inputs.roles)
        if acked is None:
            progress.advance()
            return
        try:
            sample_rate, channels, samples = wav_pcm_info(acked)
            join_ms = int(row.get("join_offset_ms") or 0)
            clipping = clipping_regions_from_ms(
                row.get("clipping_regions"), duration_s(samples, sample_rate)
            )
            take_offset = inputs.offsets.get(take, 0.0)
            source_id = record_source_id(self.session_id, take, pid, segment)
            clip_dur = duration_s(samples, sample_rate)
            spans_for = clip_spans_for(inputs.snap.takes, take, join_ms, take_offset)
            registered = _registered_source_file(self.workspace.project, source_id)
            same_bytes = bool(
                registered is not None
                and row.get("file_sha256")
                and _verified_file_revision(registered[0], row.get("file_sha256")) is not None
            )
            if precheck:
                pre_conflict = detect_partial_conflict(
                    self.workspace.project,
                    ArrivedFile(
                        session_id=self.session_id,
                        take_index=take,
                        participant_id=pid,
                        source_id=source_id,
                        same_bytes=same_bytes,
                        was_land_failed=bool(row.get("land_failed")),
                        duration_s=clip_dur,
                        spans_for=edits.spans_for(spans_for, take) if edits else spans_for,
                    ),
                    target_track_id=self._track_id_for(pid),
                )
                if pre_conflict == "duplicate":
                    self._upload.mark_landed(
                        session_id=self.session_id,
                        take_index=take,
                        participant_id=pid,
                        segment_index=segment,
                        expected_sha256=row.get("file_sha256"),
                    )
                    progress.advance()
                    return
                if pre_conflict == "partial_already_placed" and conflict_mode == "skip":
                    self._upload.mark_land_failed(
                        session_id=self.session_id,
                        take_index=take,
                        participant_id=pid,
                        segment_index=segment,
                        expected_sha256=row.get("file_sha256"),
                        reason=CONFLICT_PARTIAL_ALREADY_PLACED,
                    )
                    progress.advance()
                    return
            _dest, rel = _copy_into_raw(
                self.workspace.project,
                acked,
                source_id,
                expected_sha256=row.get("file_sha256"),
            )
        except (OSError, RecordLandingError) as exc:
            log.warning(
                "record land skipped keeper session=%s take=%s pid=%s seg=%s: %s",
                self.session_id,
                take,
                pid,
                segment,
                exc,
            )
            progress.advance()
            return
        copied.append(
            {
                "participant_id": pid,
                "take_index": take,
                "segment_index": segment,
                "join_offset_ms": join_ms,
                "spans": spans_for(clip_dur),
                "spans_for": spans_for,
                "recorded_spans_for": spans_for,
                "staged_offset_s": clip_timeline_s(take_offset - inputs.anchor_s, join_ms),
                "duration_s": clip_dur,
                "sample_rate": sample_rate,
                "channels": channels,
                "rel": rel,
                "source_id": source_id,
                "file_sha256": row.get("file_sha256"),
                "same_bytes": same_bytes,
                "was_land_failed": bool(row.get("land_failed")),
                "label": inputs.names.get(pid) or pid,
                "clipping": clipping,
                "clipping_truncated": bool(row.get("clipping_truncated")),
            }
        )
        progress.advance()

    def _comments_to_land(
        self,
        inputs: LandInputs,
        scope: LandScope,
        copied: Sequence[Mapping[str, Any]],
        *,
        participant_id: str | None,
        take_index: int | None,
    ) -> list[LiveCommentRow]:
        pending_comments = (
            []
            if (participant_id is not None or take_index is not None)
            else [
                row
                for row in self._comments.list_unlanded(self.session_id)
                if int(row["take_index"]) in inputs.offsets
            ]
        )
        if not inputs.snap.guests_see_notes:
            pending_comments = [as_hosts_only_if_unpinned(row) for row in pending_comments]
        if scope.staged:
            pending_comments = self._unstaged_comments(pending_comments, copied)
            if scope.closed and pending_comments:
                self._refuse_closed(scope.refuse_closed)
                pending_comments = []
        return pending_comments

    def _land_label(
        self,
        inputs: LandInputs,
        scope: LandScope,
        copied: Sequence[Mapping[str, Any]],
        history_params: dict[str, Any],
    ) -> str:
        label = "record land"
        planning_project = self.workspace.project
        if any(
            self._copied_raw_matches(planning_project, item) and self._ack_generation_current(item)
            for item in copied
        ):
            label = record_land_title(
                record_session_number(planning_project, self.session_id),
                first=not session_landed_before(planning_project, self.session_id),
                staged=scope.staged,
                at_start=inputs.at_start,
            )
            history_params["session_staged"] = scope.staged
            history_params["session_at_start"] = inputs.at_start
        return label
