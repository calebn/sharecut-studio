"""Landing-record methods of ``RecordUploadService``. Each parses its ids, then calls the store."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.services.record.upload_errors import RecordUploadError
from podcast_mcp.services.record.upload_marks import ROOM_TONE_WAITING_REASONS
from podcast_mcp.services.record.upload_params import (
    parse_participant_id,
    parse_session_id,
    parse_upload_index,
)
from podcast_mcp.services.record.upload_store import LandRollbackKey, RecordUploadStore


def _valid_rollback_key(key: LandRollbackKey) -> LandRollbackKey:
    return LandRollbackKey(
        session_id=parse_session_id(key.session_id),
        take_index=parse_upload_index(key.take_index, name="take_index"),
        participant_id=parse_participant_id(key.participant_id),
        segment_index=parse_upload_index(key.segment_index, name="segment_index"),
        file_sha256=key.file_sha256,
    )


class UploadLandState:
    _store: RecordUploadStore

    def record_exclusion(self, key: tuple[str, int, str, int], start_ms: int, end_ms: int) -> None:
        if not self._store.exclude_segment(key, start_ms, end_ms):
            raise RecordUploadError("segment already present or discarded")

    def exclusions(self, session_id: str) -> Mapping[int, dict[str, list[int]]]:
        return self._store.exclusions(parse_session_id(session_id))

    def mark_landed(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        expected_sha256: str | None = None,
    ) -> bool:
        return self._store.mark_landed(
            session_id=parse_session_id(session_id),
            take_index=parse_upload_index(take_index, name="take_index"),
            participant_id=parse_participant_id(participant_id),
            segment_index=parse_upload_index(segment_index, name="segment_index"),
            expected_sha256=expected_sha256,
        )

    def mark_land_failed(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        expected_sha256: str | None = None,
        reason: str | None = None,
    ) -> bool:
        return self._store.mark_land_failed(
            session_id=parse_session_id(session_id),
            take_index=parse_upload_index(take_index, name="take_index"),
            participant_id=parse_participant_id(participant_id),
            segment_index=parse_upload_index(segment_index, name="segment_index"),
            expected_sha256=expected_sha256,
            reason=reason,
        )

    def landed_input_device(
        self, session_id: str, participant_id: str, sha_prefix: str
    ) -> str | None:
        return self._store.landed_input_device(
            parse_session_id(session_id), parse_participant_id(participant_id), sha_prefix
        )

    def clear_session_room_tone_landed(self, session_id: str) -> int:
        return self._store.clear_session_room_tone_landed(parse_session_id(session_id))

    def mark_land_held(
        self, *, session_id: str, participant_id: str, file_sha256: str, reason: str
    ) -> bool:
        if reason not in ROOM_TONE_WAITING_REASONS:
            raise RecordUploadError(f"not a held room-tone reason: {reason}")
        return self._store.mark_land_held(
            session_id=parse_session_id(session_id),
            participant_id=parse_participant_id(participant_id),
            file_sha256=file_sha256,
            reason=reason,
        )

    def acked_file_sha256(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
    ) -> str | None:
        """The current ACK generation's whole-file SHA-256, or None if un-ACKed.

        A re-ACK (replacement upload) or a revoke changes this between when
        landing copies bytes and when it registers them in the project, so
        callers compare this against the hash captured at copy time (#366).
        """
        row = self._store.file_row(
            session_id=parse_session_id(session_id),
            take_index=parse_upload_index(take_index, name="take_index"),
            participant_id=parse_participant_id(participant_id),
            segment_index=parse_upload_index(segment_index, name="segment_index"),
        )
        if row is None:
            return None
        return str(row["file_sha256"])

    def defer_land_rollback(
        self,
        key: LandRollbackKey,
        *,
        raw_rel: str,
        raw_revision: list[Any],
        prior_json: str,
    ) -> None:
        self._store.defer_land_rollback(
            _valid_rollback_key(key),
            raw_rel=raw_rel,
            raw_revision=raw_revision,
            prior_json=prior_json,
        )

    def land_rollbacks(self, *, session_id: str) -> list[dict[str, Any]]:
        return self._store.land_rollbacks(session_id=parse_session_id(session_id))

    def clear_land_rollback(self, key: LandRollbackKey) -> None:
        self._store.clear_land_rollback(_valid_rollback_key(key))

    def note_land_rollback_failure(self, key: LandRollbackKey, *, retry_after_ns: int) -> None:
        self._store.note_land_rollback_failure(
            _valid_rollback_key(key), retry_after_ns=retry_after_ns
        )

    def clear_session_land_rollbacks(self, session_id: str) -> int:
        return self._store.clear_session_land_rollbacks(parse_session_id(session_id))
