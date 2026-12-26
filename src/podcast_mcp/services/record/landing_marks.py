"""Landed and failed marks, checked against the registered source bytes."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from podcast_mcp.edits.session_suggestions import (
    session_suggestion_for,
)
from podcast_mcp.models import (
    EpisodeProject,
)
from podcast_mcp.services.record.landing_sources import (
    _registered_source_file,
    _same_revision,
    _verified_file_revision,
)
from podcast_mcp.services.record.landing_tracks import LandingTracks
from podcast_mcp.services.record.upload import (
    ROOM_TONE_TAKE_INDEX,
)
from podcast_mcp.util.project_state import (
    FileRevision,
    project_state_lock,
)

log = logging.getLogger("podcast_mcp.services.record.landing")


def _log_superseded(session_id: str, item: dict[str, Any]) -> None:
    log.info(
        "record land skipped superseded ACK session=%s take=%s pid=%s seg=%s",
        session_id,
        item.get("take_index"),
        item.get("participant_id"),
        item.get("segment_index"),
    )


class LandingMarks(LandingTracks):
    def _usable_copy(self, project: EpisodeProject, item: dict[str, Any]) -> bool:
        """Whether a copied keeper may be registered now; a copy that cannot is marked failed or logged."""
        if not self._copied_raw_matches(project, item):
            self._mark_copied_failed(item)
            return False
        if not self._ack_generation_current(item):
            _log_superseded(self.session_id, item)
            return False
        return True

    def _mark_missing_acked(
        self,
        participant_id: str,
        take_index: int,
        segment_index: int,
        *,
        expected_sha256: str | None,
    ) -> None:
        """Acked WAV is gone: stay landed only if the registered source holds this row's bytes (#223).

        Room-tone source ids are per participant, so a re-recorded bed would otherwise
        match the previous bed's file; comparing ``file_sha256`` rejects that.
        """
        self._mark_registered_landing(
            participant_id, take_index, segment_index, expected_sha256=expected_sha256
        )

    def _mark_registered_landing(
        self,
        participant_id: str,
        take_index: int,
        segment_index: int,
        *,
        expected_sha256: str | None,
        source_id: str | None = None,
        verified: tuple[Path, FileRevision | None] | None = None,
    ) -> bool:
        """Mark landed only while the registered source still holds the row's bytes.

        Hashing runs outside the project lock (#365); under it a stat confirms the file is
        unchanged and still registered, so the source check and the upload decision stay
        atomic against writers in every process (#309, #213): ``transaction()`` adopts another
        process's commit before the re-check. A same-size rewrite within the file-system mtime
        granularity is not detected. ``verified`` is the ``(path, revision)``
        hashed before the land's lock; pass it when called under that lock so nothing hashes.
        """
        resolved_source_id = (
            source_id
            if source_id is not None
            else self._landed_source_id(participant_id, take_index, segment_index)
        )
        with project_state_lock(self.workspace.project):
            registered = self._landing_file(self.workspace.project, resolved_source_id, take_index)
        revision: FileRevision | None = None
        if registered is not None:
            if verified is not None:
                # Called under the land's project lock: never hash here.
                revision = verified[1] if verified[0] == registered[0] else None
            else:
                revision = _verified_file_revision(registered[0], expected_sha256)
        with self.workspace.transaction() as project:
            current = self._landing_file(project, resolved_source_id, take_index)
            present = (
                registered is not None
                and current is not None
                and current[0] == registered[0]
                and _same_revision(current[0], revision)
            )
            if present:
                return self._upload.mark_landed(
                    session_id=self.session_id,
                    take_index=take_index,
                    participant_id=participant_id,
                    segment_index=segment_index,
                    expected_sha256=expected_sha256,
                )
            log.warning(
                "record land source missing or mismatched session=%s take=%s pid=%s seg=%s",
                self.session_id,
                take_index,
                participant_id,
                segment_index,
            )
            self._upload.mark_land_failed(
                session_id=self.session_id,
                take_index=take_index,
                participant_id=participant_id,
                segment_index=segment_index,
                expected_sha256=expected_sha256,
            )
            return False

    def _landing_file(
        self, project: EpisodeProject, source_id: str, take_index: int
    ) -> tuple[Path, str] | None:
        if take_index == ROOM_TONE_TAKE_INDEX:
            suggestion = session_suggestion_for(project, self.session_id)
            if suggestion is None:
                return _registered_source_file(project, source_id)
            bed = next((bed for bed in suggestion.room_tone if bed.source_id == source_id), None)
            if bed is not None:
                dest = (Path(project.workspace_dir) / bed.path).resolve()
                return (dest, bed.path) if dest.is_file() else None
        return _registered_source_file(project, source_id)

    def _copied_raw_matches(self, project: EpisodeProject, item: Mapping[str, Any]) -> bool:
        """Check under the lock, with one stat, that the copy hashed before the lock is unchanged."""
        return _same_revision(
            Path(project.workspace_dir) / str(item["rel"]), item.get("raw_revision")
        )

    def _discard_copy(self, item: dict[str, Any]) -> None:
        rel = str(item["rel"])
        project = self.workspace.project
        if item.get("existed") or any(source.path == rel for source in project.sources):
            return
        if any(
            track.room_tone is not None and track.room_tone.path == rel for track in project.tracks
        ):
            return
        try:
            (Path(project.workspace_dir) / rel).unlink(missing_ok=True)
        except OSError:
            log.warning("could not remove unplaced copy session=%s rel=%s", self.session_id, rel)

    def _mark_copied_failed(self, item: dict[str, Any]) -> None:
        self._upload.mark_land_failed(
            session_id=self.session_id,
            take_index=int(item["take_index"]),
            participant_id=str(item["participant_id"]),
            segment_index=int(item["segment_index"]),
            expected_sha256=item["file_sha256"],
        )

    def _ack_generation_current(self, item: Mapping[str, Any]) -> bool:
        """False when a re-ACK or revoke changed the upload row since we copied it."""
        expected = item.get("file_sha256")
        if not expected:
            return False
        current = self._upload.acked_file_sha256(
            session_id=self.session_id,
            take_index=int(item["take_index"]),
            participant_id=str(item["participant_id"]),
            segment_index=int(item["segment_index"]),
        )
        return current == expected

    def _gate_acked(
        self,
        row: dict[str, Any],
        roles: Mapping[str, str],
        *,
        mark: bool = True,
    ) -> Path | None:
        pid = str(row["participant_id"])
        take = int(row["take_index"])
        segment = int(row["segment_index"])
        if roles.get(pid) == "producer":
            if mark:
                self._upload.mark_landed(
                    session_id=self.session_id,
                    take_index=take,
                    participant_id=pid,
                    segment_index=segment,
                    expected_sha256=row.get("file_sha256"),
                )
            return None
        acked = self._upload.acked_wav(self.session_id, take, pid, segment)
        if not acked.is_file():
            if mark:
                self._mark_missing_acked(pid, take, segment, expected_sha256=row.get("file_sha256"))
            return None
        return acked
