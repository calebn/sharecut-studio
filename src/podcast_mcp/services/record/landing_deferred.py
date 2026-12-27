"""Stale-ACK rollback, and its deferral until a later land."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping, Sequence
from typing import Any

from podcast_mcp.edits.session_suggestions import (
    drop_staged_room_tone,
    drop_staged_segment,
    restore_followed_tracks,
)
from podcast_mcp.engines.render_invalidations import record_invalidation
from podcast_mcp.engines.track_media import refresh_timeline_duration
from podcast_mcp.models import (
    EpisodeProject,
)
from podcast_mcp.services.record.landing_marks import LandingMarks
from podcast_mcp.services.record.landing_results import (
    DeferredLandItem,
)
from podcast_mcp.services.record.landing_rollback import (
    PriorRegistration,
    media_from_remaining_clip,
    prior_from_json,
    prior_to_json,
    registration_present,
    revert_registration,
)
from podcast_mcp.services.record.landing_staging import LandingStaging
from podcast_mcp.services.record.landing_start import (
    own_extent_s,
)
from podcast_mcp.services.record.mutation import submit_record_mutation
from podcast_mcp.services.record.upload import (
    LandRollbackKey,
)
from podcast_mcp.services.record.video_audio_files import settle_cameras, shown_in_auto

log = logging.getLogger("podcast_mcp.services.record.landing")

RECORD_LAND_ROLLBACK_RETRY_BASE_SEC = 30

RECORD_LAND_ROLLBACK_RETRY_MAX_SEC = 1800

_MOOT_BED = "room-tone bed revision changed or unknown"


def rollback_retry_after_ns(attempts: int, now_ns: int) -> int:
    """When a deferred rollback that has failed *attempts* retries may run again."""
    delay = min(
        RECORD_LAND_ROLLBACK_RETRY_BASE_SEC * 2 ** min(max(attempts - 1, 0), 16),
        RECORD_LAND_ROLLBACK_RETRY_MAX_SEC,
    )
    return now_ns + delay * 1_000_000_000


def _item_from_deferred(row: dict[str, Any]) -> DeferredLandItem:
    """Rebuild a landing item from a persisted deferred-rollback row."""
    revision = json.loads(str(row["raw_revision"]))
    return {
        "take_index": int(row["take_index"]),
        "participant_id": str(row["participant_id"]),
        "segment_index": int(row["segment_index"]),
        "file_sha256": str(row["file_sha256"]),
        "rel": str(row["raw_rel"]),
        "raw_revision": tuple(revision) if revision else None,
        "prior": prior_from_json(str(row["prior_json"])),
        "attempts": int(row.get("attempts") or 0),
    }


class LandingDeferred(LandingMarks, LandingStaging):
    def _rollback_stale(self, stale: Sequence[Mapping[str, Any]]) -> None:
        """Revert project media landing registered for items whose ACK went stale."""
        log.warning(
            "record land rolling back stale ACK generation session=%s items=%s",
            self.session_id,
            [(item["participant_id"], item["take_index"], item["segment_index"]) for item in stale],
        )
        superseded = [
            (str(item["participant_id"]), int(item["take_index"]), int(item["segment_index"]))
            for item in stale
        ]

        recorded = self._contest_inputs()
        released = {participant for participant, _take, _segment in superseded}

        def mutate(project: EpisodeProject) -> None:
            touched: set[str] = set()
            emptied: set[str] = set()
            extent_before = own_extent_s(project.clips, self.session_id)
            shown = shown_in_auto(project)
            for item in reversed(stale):
                prior: PriorRegistration = item["prior"]
                if (
                    prior.room_tone
                    and self._copied_raw_matches(project, item)
                    and drop_staged_room_tone(project, self.session_id, prior.track_id, prior.rel)
                ):
                    emptied.add(prior.track_id)  # a bed sits on the track it was registered for
                    continue
                if not self._rollback_applies(project, item):
                    continue
                staged_on = {
                    piece.track_id
                    for row in project.editorial.session_suggestions
                    if row.session_id == self.session_id
                    for piece in row.takes
                    if piece.source_id == prior.source_id
                }
                if revert_registration(project, prior):
                    if drop_staged_segment(project, self.session_id, prior.source_id):
                        emptied |= staged_on or {prior.track_id}
                    else:
                        touched.add(prior.track_id)
            try:
                restore_followed_tracks(
                    project,
                    self.session_id,
                    contested=self._contested_tracks(project, *recorded, release=released),
                    only=emptied,
                )
            except Exception:
                log.exception("record land rollback could not restore followed tracks")
            if touched:
                refresh_timeline_duration(project)
                if self._close_start_tail(project, extent_before):
                    touched = {track.id for track in project.tracks}
                record_invalidation(project, track_ids=sorted(touched), reason="other")
            settle_cameras(project, shown)

        submit_record_mutation(
            self.workspace,
            "record land stale ACK rollback",
            mutate,
            operation="record_land_rollback",
            params={"session_id": self.session_id, "superseded": superseded},
        )

    def _rollback_applies(self, project: EpisodeProject, item: Mapping[str, Any]) -> bool:
        """Whether *item*'s stale registration is still in the project to undo.

        New beds live at ``{pid}-{sha12}.wav``, so a stale rollback restores the earlier
        bed. Only a legacy ``{pid}.wav`` bed shares one path across generations, and the
        copied-bytes check keeps a newer bed that already overwrote the stale one.
        """
        prior: PriorRegistration = item["prior"]
        if not registration_present(project, prior):
            return False
        return not prior.room_tone or self._copied_raw_matches(project, item)

    def _rollback_or_defer(self, stale: list[dict[str, Any]]) -> None:
        """Persist *stale*, roll it back, and clear it; on failure keep it for the next land.

        Never raises: confirmed items already committed and were marked landed. The rows
        are written before the rollback runs but after the ``record_land`` commit, so a
        crash between that commit and this call still loses the rollback. Persisting is
        best effort: if it fails the rollback still runs. A failed rollback leaves the
        stale registration until the next land retries it; meanwhile ``track.media`` is
        moved off the stale keeper rels.
        """
        try:
            self._defer_rollbacks(stale)
        except Exception:
            log.exception(
                "record land could not persist deferred rollback session=%s", self.session_id
            )
        try:
            self._rollback_stale(stale)
        except Exception:
            log.exception("record land stale ACK rollback failed session=%s", self.session_id)
            self._drop_failed_write()
            self._repoint_stale_media(stale)
            return
        self._clear_deferred(stale)

    def _rollback_key(self, item: Mapping[str, Any]) -> LandRollbackKey:
        return LandRollbackKey(
            session_id=self.session_id,
            take_index=int(item["take_index"]),
            participant_id=str(item["participant_id"]),
            segment_index=int(item["segment_index"]),
            file_sha256=str(item["file_sha256"]),
        )

    def _defer_rollbacks(self, items: list[dict[str, Any]]) -> None:
        for item in items:
            revision = item.get("raw_revision")
            self._upload.defer_land_rollback(
                self._rollback_key(item),
                raw_rel=str(item["rel"]),
                raw_revision=list(revision) if revision is not None else [],
                prior_json=prior_to_json(item["prior"]),
            )

    def _clear_deferred(self, items: Sequence[Mapping[str, Any]]) -> None:
        try:
            for item in items:
                self._upload.clear_land_rollback(self._rollback_key(item))
        except Exception:
            log.exception(
                "record land could not clear deferred rollback session=%s", self.session_id
            )

    def _note_retry_failed(self, rows: Sequence[Mapping[str, Any]]) -> None:
        now = time.time_ns()
        try:
            for row in rows:
                attempts = int(row.get("attempts") or 0) + 1
                self._upload.note_land_rollback_failure(
                    self._rollback_key(row),
                    retry_after_ns=rollback_retry_after_ns(attempts, now),
                )
        except Exception:
            log.exception(
                "record land could not record deferred rollback attempt session=%s",
                self.session_id,
            )

    def _deferred_rollbacks_pending(self) -> int | None:
        """Deferred rollbacks still stored for this room (None when the store can't be read)."""
        try:
            return len(self._upload.land_rollbacks(session_id=self.session_id))
        except Exception:
            log.exception(
                "record land could not count deferred rollbacks session=%s", self.session_id
            )
            return None

    def _drop_failed_write(self) -> None:
        """A failed mutation leaves in-memory state ahead of disk; re-read the saved project."""
        try:
            self.workspace.discard_changes()
        except Exception:
            log.exception(
                "record land could not reload after failed write session=%s", self.session_id
            )

    def _moot_reason(self, project: EpisodeProject, item: Mapping[str, Any]) -> str | None:
        """Why a deferred rollback no longer applies, or None while it is still due."""
        if self._ack_generation_current(item):
            return "ACK generation current again"
        if not registration_present(project, item["prior"]):
            return "stale registration gone"
        if not self._rollback_applies(project, item):
            return _MOOT_BED
        return None

    def _retry_deferred_rollbacks(self) -> None:
        """Re-run rollbacks a previous land could not commit; never fails the land.

        A failed retry backs its rows off exponentially (``retry_after_ns``); rows still
        backing off are skipped. An unreadable row is kept and backed off too.
        """
        try:
            rows = self._upload.land_rollbacks(session_id=self.session_id)
        except Exception:
            log.exception(
                "record land could not read deferred rollbacks session=%s", self.session_id
            )
            return
        now = time.time_ns()
        project = self.workspace.project
        due: list[DeferredLandItem] = []
        drop: list[DeferredLandItem] = []
        failed: list[dict[str, Any]] = []
        for row in rows:
            if int(row.get("retry_after_ns") or 0) > now:
                continue
            try:
                item = _item_from_deferred(row)
            except Exception:
                log.warning(
                    "kept unreadable deferred rollback session=%s take=%s pid=%s seg=%s",
                    self.session_id,
                    row.get("take_index"),
                    row.get("participant_id"),
                    row.get("segment_index"),
                )
                failed.append(row)
                continue
            reason = self._moot_reason(project, item)
            if reason is None:
                due.append(item)
                continue
            log.log(
                logging.WARNING if reason == _MOOT_BED else logging.INFO,
                "dropped moot deferred rollback session=%s take=%s pid=%s seg=%s reason=%s",
                self.session_id,
                item["take_index"],
                item["participant_id"],
                item["segment_index"],
                reason,
            )
            drop.append(item)
        if drop:
            self._clear_deferred(drop)
        if failed:
            self._note_retry_failed(failed)
        if not due:
            return
        try:
            self._rollback_stale(due)
        except Exception:
            log.exception("deferred stale ACK rollback failed session=%s", self.session_id)
            self._drop_failed_write()
            self._note_retry_failed(due)
            return
        self._clear_deferred(due)

    def _repoint_stale_media(self, stale: list[dict[str, Any]]) -> None:
        """Best effort: after a failed rollback, set ``track.media`` to what the rollback would.

        That is the stale item's ``prior.media`` when it is not itself a stale rel, else the
        earliest clip whose source is not stale. A later retry of the rollback then leaves
        ``track.media`` as an immediate rollback would have.
        """
        priors: dict[str, PriorRegistration] = {
            str(item["rel"]): item["prior"] for item in stale if not item["prior"].room_tone
        }
        if not priors:
            return
        skip = frozenset(prior.source_id for prior in priors.values())

        def needs(project: EpisodeProject) -> list[str]:
            return sorted(
                t.id for t in project.tracks if t.media is not None and t.media.path in priors
            )

        try:
            if not needs(self.workspace.project):
                return

            def mutate(project: EpisodeProject) -> None:
                ids = needs(project)
                for track_id in ids:
                    track = project.track_by_id(track_id)
                    if track is None or track.media is None:
                        continue
                    prior_media = priors[track.media.path].media
                    if prior_media is not None and prior_media.path not in priors:
                        track.media = prior_media.model_copy(deep=True)
                    else:
                        track.media = media_from_remaining_clip(
                            project, track_id, skip_source_ids=skip
                        )
                if ids:
                    record_invalidation(project, track_ids=ids, reason="other")

            submit_record_mutation(
                self.workspace,
                "record land media repair",
                mutate,
                operation="record_land_media_repair",
                params={"session_id": self.session_id},
            )
        except Exception:
            log.exception("record land media repair failed session=%s", self.session_id)
            self._drop_failed_write()
