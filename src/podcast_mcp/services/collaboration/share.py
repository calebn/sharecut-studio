"""Review share orchestration - coolname tokens and guest comment/document actions."""

from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple, NotRequired, cast

from filelock import Timeout
from typing_extensions import TypedDict

from podcast_mcp.config.runtime import ready_relay_config
from podcast_mcp.edits.edit_reasons import guest_edit_reason
from podcast_mcp.edits.pending_preview import DEFAULT_PAD_SEC, PendingPreviewSpan
from podcast_mcp.engines.play_audit import premix_path
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.models.editorial import ExactRangeTarget
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.history import HISTORY_ROOT_ID, StepOwners
from podcast_mcp.project.io import EPISODE_PROJECT_FILENAME, adopt_retired_entry_file, open_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import guest_scope, preview_urls, share_pending
from podcast_mcp.services.collaboration import listen_link as _ll
from podcast_mcp.services.collaboration import share_pause as _sp
from podcast_mcp.services.collaboration import share_results as _sr
from podcast_mcp.services.collaboration.frozen_view import (
    LIVE_COMMENTS,
    LIVE_HISTORY,
    frozen_comments_for_share,
    frozen_document_snapshot,
    frozen_projection,
    frozen_review_unavailable,
    frozen_snapshot_for,
    is_pinned_frozen,
    refuse_if_frozen,
    require_frozen_timeline,
    sanitize_frozen_comment,
    served_version_id,
)
from podcast_mcp.services.collaboration.guest_audio import (
    cached_drawn_spans,
    drawn_spans,
    keeps_pinned_mix,
    require_current_live_audio,
    require_current_range_mix,
    shared_export_files,
    shared_review_audio_path,
)
from podcast_mcp.services.collaboration.guest_images import (
    render_window_image,
    window_image_path,
)
from podcast_mcp.services.collaboration.review_shares import (
    create_review_share,
    create_share,
    drop_share,
    effective_review_version_id,
    end_registry_only_share,
    list_recovery_shares,
    list_room_shares,
    list_shares,
    register_share_globally,
    registry_only_shares,
    resolve_share,
    revoke_prior_record_rooms,
    revoke_share,
    share_holds_media,
    sidecar_share,
    touch_share_last_used_for_workspace,
    validate_expires_at,
)
from podcast_mcp.services.collaboration.review_versions import get_version
from podcast_mcp.services.collaboration.share_capabilities import (
    CAP_MCP,
    CAP_PLAY,
    CAP_VIDEO,
    CAP_VIEW,
    RECORD_ROLE_RECOVERY,
    GuestWords,
    capabilities_for_role,
    guest_mode,
    guest_reads_transcript_words,
    has_capability,
    is_live_record_role,
    record_capabilities_for_role,
    review_role_for_capabilities,
    share_author,
    share_id_of,
    share_log_id,
)
from podcast_mcp.services.collaboration.share_registry import (
    RECORD_REVIEW_VERSION_SENTINEL,
    SHARE_KIND_RECORD,
    SHARE_KIND_REVIEW,
    PendingRevoke,
    RestoreWindowClosedError,
    get_share_registry,
    share_hard_expired,
    share_is_usable,
    utc_now,
)
from podcast_mcp.services.collaboration.share_rows import ShareSidecarCorruptError
from podcast_mcp.services.document import (
    GuestPost,
    LaneRecordings,
    ListedFiles,
    WaveformSnapWindow,
    heard_project,
)
from podcast_mcp.services.document_sync import (
    TrustedCommandContext,
    ViewProjection,
    authorize_document_command,
    document_command_types_for_caps,
    document_poll_meta,
    edit_commands_allowed,
    parse_view_projection,
    submit_guest_comment_command,
)
from podcast_mcp.services.media import (
    WaveformStatusResult,
    restore_freed,
    upload_review_version_to_object_store,
)
from podcast_mcp.services.session_sync import GUEST_CLIENT_ID_PREFIX, guest_display_name
from podcast_mcp.util.atomic_render import render_atomic
from podcast_mcp.util.coded_error import (
    CodedError,
    CodedFileNotFoundError,
    CodedKeyError,
    CodedPermissionError,
    CodedValueError,
)
from podcast_mcp.util.file_locks import file_lock_holder_pid, shared_file_lock
from podcast_mcp.util.mcp_profiles import mcp_url_query_suffix
from podcast_mcp.util.project_state import (
    FileRevision,
    LockContention,
    ProjectBusyError,
    RecordRoomBusyError,
    file_revision,
    record_room_lock_path,
)
from podcast_mcp.util.video_gate import video_enabled
from podcast_mcp.util.workspace_admission import WorkspaceRef, operation, project_ref

log = logging.getLogger(__name__)
_REFUSED_ADOPTIONS: set[Path] = set()
_REFUSED_VERSIONS: set[tuple[str, str]] = set()


_NOT_SET_UP_MESSAGE = (
    "Online sharing isn't set up on this computer, so guests outside this network can't "
    "open this link yet. How to set it up is in docs/host-online-relay.md."
)


def online_sharing_warnings() -> list[_sr.ShareWarning]:
    """Never raises, so a failed check cannot block the mint."""
    try:
        ready = ready_relay_config() is not None
    except Exception:
        log.debug("online sharing check failed; skipping warning", exc_info=True)
        return []
    if ready:
        return []
    return [{"code": "online_sharing_not_set_up", "message": _NOT_SET_UP_MESSAGE}]


def _missing_version_refusal(
    row: Mapping[str, Any], version_id: str
) -> CodedKeyError | CodedValueError:
    """The refusal for a link whose review version is gone; the link itself stays as it is.

    It opens again once the version is back. A guest page asks many times, so the host's log
    gets one warning each time a workspace's version goes missing and debug lines after that.
    """
    seen = _refusal_key(row, version_id)
    level = logging.DEBUG if seen in _REFUSED_VERSIONS else logging.WARNING
    _REFUSED_VERSIONS.add(seen)
    log.log(level, "Refusing share: review version %s missing from %s", version_id, seen[0])
    if is_pinned_frozen(row):
        return frozen_review_unavailable()
    return CodedKeyError(f"review version not found: {version_id}", code="review_version_not_found")


def _version_resolved(row: Mapping[str, Any], *version_ids: str) -> None:
    """A version that is back warns again the next time it goes missing (#3984)."""
    for version_id in version_ids:
        _REFUSED_VERSIONS.discard(_refusal_key(row, version_id))


def _refusal_key(row: Mapping[str, Any], version_id: str) -> tuple[str, str]:
    return str(row.get("project_workspace") or ""), version_id


# Guest DAW audio kinds - never raw (host media paths) or arbitrary kinds.
_DAW_AUDIO_KINDS = frozenset({"premix", "stem", "processed", "review"})
_PENDING_PREVIEW_MODES = frozenset({"current", "suggested", "ab"})
_PENDING_PREVIEW_IMAGE_KINDS = frozenset({"wave", "spec"})
_AUDITION_IMAGE_KINDS = frozenset({"wave", "spec"})
_GUEST_VISUAL_ERROR = "diagnostics failed"
_GUEST_PROSODY_ERROR = "prosody unavailable"
_GUEST_PROSODY_KEYS = frozenset({"status", "segments", "truncated"})
_GUEST_PROSODY_SEGMENT_KEYS = frozenset(
    {
        "source_start",
        "source_end",
        "timeline_start",
        "timeline_end",
        "f0",
        "rate",
        "pauses",
        "energy",
        "voice_quality",
        "prominent_words",
        "boundaries",
        "line",
    }
)
_DEFAULT_SHARE_ORIGIN = "http://127.0.0.1:8765"
_create_for_host_lock = threading.Lock()
_room_thread_locks: dict[Path, threading.RLock] = {}
_room_thread_locks_guard = threading.Lock()
RECORD_ROOM_LOCK_TIMEOUT_SEC = 30.0


def _room_thread_lock(workspace: Path) -> threading.RLock:
    """The in-process room lock of one workspace; ``workspace`` must be a resolved path."""
    with _room_thread_locks_guard:
        return _room_thread_locks.setdefault(workspace, threading.RLock())


def _row_kind(row: Mapping[str, Any]) -> str:
    """A row's kind; a legacy row with none is a review link, as the registry reads it."""
    return str(row.get("kind") or SHARE_KIND_REVIEW)


def _is_review_token(
    token: str, parked: PendingRevoke | None, rows: Sequence[dict[str, Any]]
) -> bool:
    if parked is not None:
        return parked["kind"] == SHARE_KIND_REVIEW
    return any(row.get("token") == token and _row_kind(row) == SHARE_KIND_REVIEW for row in rows)


def _room_busy(path: Path, started: float) -> RecordRoomBusyError:
    return RecordRoomBusyError(
        str(path),
        contention=LockContention(time.monotonic() - started, file_lock_holder_pid(path)),
    )


def _row_live(row: dict[str, Any]) -> bool:
    return bool(row.get("token")) and not share_hard_expired(row)


class RecordStaleLinksError(CodedError):
    """A new record room is live but links of earlier rooms could not be revoked."""

    code = "record_stale_links"

    def __init__(
        self,
        session_id: str,
        room: _sr.RecordRoomCreated,
        stale_session_ids: Sequence[str],
        *,
        unverified: bool = False,
    ) -> None:
        self.session_id = session_id
        self.room = room
        self.stale_session_ids = list(stale_session_ids)
        self.unverified = unverified
        if unverified:
            tail = (
                "but earlier record rooms could not be checked, so their invite links "
                "may still work. Minting another room checks them again and ends any "
                "that are live, including this one. Or end each earlier room in Invite "
                "or with `podcast review revoke-share --session-id`."
            )
        else:
            old = ", ".join(self.stale_session_ids)
            tail = (
                f"but invite links of earlier room(s) {old} are still live. "
                "Minting another room retries the revoke, or revoke each of those session ids."
            )
        super().__init__(
            f"New record room {session_id} is ready "
            f"(guest {room['guest'].get('url')}, producer {room['producer'].get('url')}), "
            f"{tail}"
        )


def _start_version_on_disk(project: EpisodeProject) -> str | None:
    active = project.review.active_version_id
    newest_first = sorted(project.review.versions, key=lambda v: v.created_at, reverse=True)
    ordered = sorted(newest_first, key=lambda v: v.id != active)
    return next((v.id for v in ordered if _ll.has_version_audio(project, v.id)), None)


def present_share(
    row: Mapping[str, Any],
    *,
    public_base_url: str | None = None,
    version_label: str | None = None,
    invite_closed: bool | None = None,
    older: bool | None = None,
) -> _sr.PresentedShare:
    """Add host-facing url / role fields to a sidecar or create row."""
    base = (public_base_url or _DEFAULT_SHARE_ORIGIN).rstrip("/")
    token = str(row.get("token") or "")
    caps = row.get("capabilities")
    cap_list = caps if isinstance(caps, list) else None
    kind = str(row.get("kind") or SHARE_KIND_REVIEW)
    prefix = "rec" if kind == SHARE_KIND_RECORD else "r"
    tracked = kind == SHARE_KIND_REVIEW and bool(row.get("deliver_listen"))
    presented = {
        **row,
        "url": f"{base}/{prefix}/{token}" if token else None,
        "kind": kind,
        "record_role": row.get("role") if kind == SHARE_KIND_RECORD else None,
        "session_id": row.get("session_id") if kind == SHARE_KIND_RECORD else None,
        "guest_mode": guest_mode(cap_list) if kind == SHARE_KIND_REVIEW else None,
        "docs_role": review_role_for_capabilities(cap_list) if kind == SHARE_KIND_REVIEW else None,
        "mcp_url": (
            f"{base}/mcp/{token}/mcp{mcp_url_query_suffix(row.get('mcp_profile'))}"
            if (kind == SHARE_KIND_REVIEW and token and has_capability(cap_list, CAP_MCP))
            else None
        ),
        "usable": share_is_usable(row),
        "invite_closed": invite_closed,
        "tracked": tracked,
        "older": bool(older) if tracked and older is not None else False,
    }
    presented.pop("project_workspace", None)
    presented.pop("room_not_restorable", None)
    if version_label is not None:
        presented["review_version_label"] = version_label
    return cast(_sr.PresentedShare, presented)


DEFAULT_RECOVERY_TTL_HOURS = 168


class RecordRecoveryLink(TypedDict):
    id: str
    token: str
    url: str
    kind: str
    role: str
    record_role: str
    session_id: str
    participant_id: str
    capabilities: list[str]
    created_at: str
    last_used_at: str
    expires_at: str | None
    revoked: bool
    usable: bool
    warnings: NotRequired[list[_sr.ShareWarning]]


class RevokedRecoveryLinks(TypedDict):
    session_id: str
    participant_id: str
    revoked: list[str]


class RestoredShare(TypedDict):
    restored: bool
    token: str


class RestoredRoom(TypedDict):
    session_id: str
    restored: list[str]


class ShareService:
    def __init__(self, ws: ProjectWorkspace) -> None:
        self.ws = ws

    def shared_export_files(self, row: Mapping[str, Any], listed: ListedFiles) -> ListedFiles:
        return shared_export_files(row, self.ws, listed)

    def create(
        self,
        *,
        review_version_id: str,
        public_base_url: str | None = None,
        capabilities: list[str] | None = None,
        expires_at: str | None = None,
        general_access: str = "link",
        require_sign_in: bool = False,
        follow_latest: bool = False,
        mcp_profile: str | None = None,
    ) -> _sr.PresentedShare:
        """Mint a review link on *review_version_id*.

        ``follow_latest`` makes the link serve the project's active review version
        from then on, so publishing a fix never needs a new URL (#1763); the
        default pins the link to *review_version_id*.
        """
        from podcast_mcp.services.share_auth import normalize_general_access
        from podcast_mcp.util.share_accounts import require_share_accounts_for_restricted

        ga = normalize_general_access(general_access)
        require_share_accounts_for_restricted(general_access=ga, require_sign_in=require_sign_in)

        row = create_review_share(
            self.ws.project,
            review_version_id=review_version_id,
            capabilities=capabilities,
            expires_at=expires_at,
            general_access=ga,
            require_sign_in=require_sign_in,
            follow_latest=follow_latest,
            mcp_profile=mcp_profile,
        )
        register_share_globally(row)
        self._upload_listen_media(row, review_version_id)
        ver = get_version(self.ws.project, review_version_id)
        presented = present_share(row, public_base_url=public_base_url, version_label=ver.label)
        warnings = [*self._object_store_warnings(row, public_base_url), *self._online_warnings()]
        if warnings:
            presented["warnings"] = warnings
        return presented

    def _online_warnings(self) -> list[_sr.ShareWarning]:
        return online_sharing_warnings()

    def _upload_listen_media(self, row: Mapping[str, Any], review_version_id: str) -> None:
        from podcast_mcp.services.collaboration.listen_link import upload_listen_media

        upload_listen_media(self.ws, dict(row), review_version_id)

    def _object_store_warnings(
        self, row: Mapping[str, Any], public_base_url: str | None
    ) -> list[_sr.ShareWarning]:
        from podcast_mcp.services.collaboration.listen_link import object_store_warnings_for_share

        return cast(
            list[_sr.ShareWarning],
            object_store_warnings_for_share(
                self.ws, dict(row), public_base_url, self._served_version_id(row)
            ),
        )

    def list(self) -> list[dict[str, Any]]:
        self.sweep_pending()
        return list_shares(self.ws.project)

    def list_presented(
        self,
        *,
        public_base_url: str | None = None,
        tracked: bool | None = None,
        older: bool | None = None,
    ) -> Sequence[_sr.PresentedShare]:
        self.sweep_pending()
        return _ll.present_share_rows(
            self.ws,
            public_base_url=public_base_url,
            tracked=tracked,
            older=older,
            invite_closed=self._invite_closed,
            served_version_id=self._served_version_id,
            rows=list_shares(self.ws.project),
        )

    def _served_version_id(self, row: Mapping[str, Any]) -> str:
        return effective_review_version_id(self.ws.project, row)

    def _invite_closed(self, row: dict[str, Any]) -> bool:
        from podcast_mcp.services.record import RecordSessionService

        session_id = str(row.get("session_id") or "")
        if not session_id:
            return False
        try:
            share_id = share_id_of(row)
        except KeyError:
            return True
        record = RecordSessionService(self.ws.project, session_id=session_id)
        return record.invite_closed(share_id) is not None

    def create_for_host(
        self,
        *,
        role: str = "commenter",
        with_mcp: bool = False,
        mcp_profile: str | None = None,
        review_version_id: str | None = None,
        freeze: bool = False,
        public_base_url: str | None = None,
        listen: bool = False,
        export_running: bool | None = None,
    ) -> _sr.PresentedShare:
        """Mint a link share from a review role (or tracked Deliver Listen link when *listen*)."""
        caps = capabilities_for_role(role, with_mcp=with_mcp)
        with _create_for_host_lock:
            if listen:
                return _ll.create_listen_link(
                    self.ws, public_base_url=public_base_url, export_running=export_running
                )
            return self.create(
                review_version_id=self.resolve_start_version(review_version_id),
                public_base_url=public_base_url,
                capabilities=caps,
                follow_latest=not (review_version_id or freeze),
                mcp_profile=mcp_profile,
            )

    def update_listen_link(
        self,
        token: str,
        *,
        version_id: str | None = None,
        restorable_for: float = 10.0,
        public_base_url: str | None = None,
        export_running: bool | None = None,
        now: datetime | None = None,
    ) -> Any:
        with _create_for_host_lock:
            return _ll.update_listen_link(
                self.ws,
                token,
                version_id=version_id,
                restorable_for=restorable_for,
                public_base_url=public_base_url,
                export_running=export_running,
                now=now,
            )

    def undo_listen_link_update(
        self, token: str, *, public_base_url: str | None = None, now: datetime | None = None
    ) -> Any:
        with _create_for_host_lock:
            return _ll.undo_listen_link_update(
                self.ws, token, public_base_url=public_base_url, now=now
            )

    def resolve_start_version(self, review_version_id: str | None = None) -> str:
        """Name the version a new link starts on: the one given, else the active one.

        Only a version whose mix is on disk qualifies: the active one, else the
        newest, else a newly published "Share mix". The choice is made active when a
        follow-latest link would otherwise serve a different version.
        """
        from podcast_mcp.services.collaboration.review import ReviewService

        if review_version_id:
            return str(review_version_id)
        self.ws.reload()
        version_id = _start_version_on_disk(self.ws.project)
        if not version_id:
            return str(ReviewService(self.ws).publish(label="Share mix")["id"])
        followed = effective_review_version_id(
            self.ws.project, {"follow_latest": True, "review_version_id": version_id}
        )
        if followed != version_id:
            ReviewService(self.ws).set_active(version_id)
        return version_id

    def _is_active_usable_room(self, session_id: str) -> bool:
        from podcast_mcp.services.record import (
            RecordSessionService,
            invalidate_record_session_cache,
        )

        project = self.ws.project
        if not any(
            row.get("kind") == SHARE_KIND_RECORD and _row_live(row)
            for row in list_room_shares(project, session_id)
        ):
            return False
        invalidate_record_session_cache(project)
        return RecordSessionService.active_session_id(project) == session_id

    @contextmanager
    def _record_room_guard(self, project: EpisodeProject | None = None) -> Iterator[None]:
        """Serialize record room mint, restore and revoke on one project.

        The GUI server and the CLI or MCP are separate processes, and each mint revokes the
        other's new room, so a thread lock alone leaves no usable link. After workspace
        admission, the guard takes a per-workspace thread lock, then ``room.lock`` across
        processes. Together the room locks wait at
        most ``RECORD_ROOM_LOCK_TIMEOUT_SEC``, then raise ``RecordRoomBusyError``. Re-entrant.

        Taken before the land guard and the project commit lock, because a land-first mint
        takes both while holding this guard.
        """
        target_project = self.ws.project if project is None else project
        with operation(project_ref(target_project)):
            workspace = target_project.workspace_path()
            path = record_room_lock_path(workspace)
            thread_lock = _room_thread_lock(workspace)
            started = time.monotonic()
            if not thread_lock.acquire(timeout=RECORD_ROOM_LOCK_TIMEOUT_SEC):
                raise _room_busy(path, started)
            try:
                file_lock = shared_file_lock(path)
                try:
                    file_lock.acquire(
                        timeout=max(
                            0.0, RECORD_ROOM_LOCK_TIMEOUT_SEC - (time.monotonic() - started)
                        )
                    )
                except Timeout as exc:
                    raise _room_busy(path, started) from exc
                try:
                    yield
                finally:
                    file_lock.release()
            finally:
                thread_lock.release()

    @staticmethod
    def live_keys_note() -> str | None:
        """Why links minted outside Studio's browser don't play the room's live media (#6557)."""
        from podcast_mcp.services.collaboration.record_share import live_keys_note

        return live_keys_note()

    def create_record_token(
        self,
        *,
        role: str,
        session_id: str,
        public_base_url: str | None = None,
        expires_at: str | None = None,
        require_room: bool = True,
        with_video: bool = False,
    ) -> _sr.PresentedShare:
        """Mint one kind=record token. No object storage upload, proxies, or mix version."""
        if str(role or "").strip().lower() == RECORD_ROLE_RECOVERY:
            raise CodedValueError(
                "use create_record_recovery_link to mint scoped recovery links.",
                code="invalid_record_request",
            )
        if with_video and not video_enabled():
            raise CodedPermissionError("Video recording is disabled.", code="video_disabled")
        caps = record_capabilities_for_role(role, with_video=with_video)
        with self._record_room_guard():
            if require_room and not self._is_active_usable_room(session_id):
                raise KeyError(f"record room not found: {session_id}")
            row = create_share(
                self.ws.project,
                review_version_id=RECORD_REVIEW_VERSION_SENTINEL,
                capabilities=caps,
                expires_at=expires_at,
                kind=SHARE_KIND_RECORD,
                role=role,
                session_id=session_id,
            )
            register_share_globally(row)
        presented = present_share(
            row,
            public_base_url=public_base_url,
            invite_closed=False,
        )
        if warnings := online_sharing_warnings():
            presented["warnings"] = warnings
        return presented

    def _present_recovery_link(
        self, row: Mapping[str, Any], *, public_base_url: str | None
    ) -> RecordRecoveryLink:
        base = (public_base_url or _DEFAULT_SHARE_ORIGIN).rstrip("/")
        token = str(row.get("token") or "")
        out: RecordRecoveryLink = {
            "id": str(row.get("id") or ""),
            "token": token,
            "url": f"{base}/rec/{token}",
            "kind": SHARE_KIND_RECORD,
            "role": RECORD_ROLE_RECOVERY,
            "record_role": RECORD_ROLE_RECOVERY,
            "session_id": str(row.get("session_id") or ""),
            "participant_id": str(row.get("participant_id") or ""),
            "capabilities": list(row.get("capabilities") or []),
            "created_at": str(row.get("created_at") or ""),
            "last_used_at": str(row.get("last_used_at") or ""),
            "expires_at": None if row.get("expires_at") is None else str(row["expires_at"]),
            "revoked": bool(row.get("revoked", False)),
            "usable": share_is_usable(dict(row)),
        }
        if warnings := online_sharing_warnings():
            out["warnings"] = warnings
        return out

    def create_record_recovery_link(
        self,
        project: EpisodeProject | None = None,
        *,
        session_id: str,
        participant_id: str,
        ttl_hours: int | None = None,
        public_base_url: str | None = None,
    ) -> RecordRecoveryLink:
        """Mint or return an idempotent scoped recovery link for one recorded participant."""
        from podcast_mcp.services.record import (
            parse_participant_id,
            parse_session_id,
            validate_recovery_eligibility,
        )

        target_project = self.ws.project if project is None else project
        sid = parse_session_id(session_id)
        pid = parse_participant_id(participant_id)
        if ttl_hours is not None and ttl_hours <= 0:
            raise CodedValueError(
                "ttl_hours must be a positive integer.", code="expires_at_invalid"
            )
        hours = DEFAULT_RECOVERY_TTL_HOURS if ttl_hours is None else int(ttl_hours)
        expires_at = (utc_now() + timedelta(hours=hours)).isoformat()
        with self._record_room_guard(target_project):
            validate_recovery_eligibility(target_project, sid, pid)
            for existing in list_recovery_shares(target_project, sid, participant_id=pid):
                if existing.get("token") and share_is_usable(existing):
                    return self._present_recovery_link(existing, public_base_url=public_base_url)
            row = create_share(
                target_project,
                review_version_id=RECORD_REVIEW_VERSION_SENTINEL,
                expires_at=expires_at,
                kind=SHARE_KIND_RECORD,
                role=RECORD_ROLE_RECOVERY,
                session_id=sid,
                participant_id=pid,
            )
            register_share_globally(row)
        return self._present_recovery_link(row, public_base_url=public_base_url)

    def revoke_record_recovery_link(
        self,
        project: EpisodeProject | None = None,
        *,
        session_id: str,
        participant_id: str,
    ) -> RevokedRecoveryLinks:
        """Revoke active scoped recovery link(s) for one (session_id, participant_id)."""
        from podcast_mcp.services.record import parse_participant_id, parse_session_id

        target_project = self.ws.project if project is None else project
        sid = parse_session_id(session_id)
        pid = parse_participant_id(participant_id)
        revoked: list[str] = []
        with self._record_room_guard(target_project):
            for row in list_recovery_shares(target_project, sid, participant_id=pid):
                token = str(row.get("token") or "")
                if not token or not share_is_usable(row):
                    continue
                if revoke_share(target_project, token):
                    revoked.append(token)
        return {
            "session_id": sid,
            "participant_id": pid,
            "revoked": revoked,
        }

    def replace_closed_record_invite(
        self,
        source_token: str,
        *,
        public_base_url: str | None = None,
    ) -> _sr.PresentedShare:
        """Mint a same-room, same-role invite only after its source was closed by removal."""
        from podcast_mcp.services.record import (
            InviteClosure,
            RecordSessionService,
            RecordStateError,
        )

        source = next(
            (row for row in list_shares(self.ws.project) if row.get("token") == source_token),
            None,
        )
        if (
            source is None
            or str(source.get("kind") or SHARE_KIND_REVIEW) != SHARE_KIND_RECORD
            or not share_is_usable(source)
        ):
            raise KeyError("record invite not found or no longer usable")
        try:
            active = lookup_share(source_token, kind=SHARE_KIND_RECORD)
        except KeyError:
            raise KeyError("record invite not found or no longer usable") from None

        workspace = Path(self.ws.project.workspace_dir).resolve()
        try:
            active_workspace = Path(str(active.get("project_workspace") or "")).resolve()
        except OSError:
            raise KeyError("record invite not found or no longer usable") from None
        role = str(source.get("role") or "")
        session_id = str(source.get("session_id") or "")
        if (
            active_workspace != workspace
            or active.get("role") != role
            or active.get("session_id") != session_id
            or role not in {"guest", "producer"}
            or not session_id
        ):
            raise KeyError("record invite not found or no longer usable")

        record = RecordSessionService(self.ws.project, session_id=session_id)
        closure = record.invite_closed(share_id_of(source))
        if closure is None:
            raise RecordStateError("record invite is not closed")
        if closure is InviteClosure.UNKNOWN_REMOVAL:
            raise RecordStateError(
                "A guest was removed and their link is unknown, so every invite of this "
                "room is closed. Start a new room."
            )
        with_video = has_capability(list(source.get("capabilities") or []), CAP_VIDEO)
        return self.create_record_token(
            role=role,
            session_id=session_id,
            public_base_url=public_base_url,
            expires_at=source.get("expires_at"),
            with_video=with_video,
        )

    def create_record_room(
        self,
        *,
        public_base_url: str | None = None,
        expires_at: str | None = None,
        target: str | dict[str, Any] | None = None,
        land_first: bool = False,
        with_video: bool = False,
    ) -> _sr.RecordRoomCreated:
        """Mint one room: session_id + guest token + producer token.

        ``target`` is where the session lands (default: the end of the episode); every
        mint states it, so a remint never inherits the previous room's choice by accident.

        A stopped take of the current room that is not saved yet is reported on the result
        (``unlanded_take``, ``unlanded_takes``, ``unlanded_saving``, ``unlanded_stalled``,
        ``land_first_possible``, ``warning``); the mint still goes ahead. ``unlanded_saving`` counts takes and
        ``unlanded_stalled`` counts recordings; ``land_first_possible`` is false in a decided (accepted or skipped) session. These describe what the
        mint left behind (recomputed after a land-first). ``land_first`` lands the finished
        recordings first and adds ``landed_first``. Every mint that leaves audio the server detected as never
        finished uploading behind (it cannot be landed) sets ``left_behind`` (a count) and
        ``left_behind_message``. It refuses
        (nothing minted, old links kept) while uploads are still saving, when the room's session was
        already decided and something is landable or saving, or when the land leaves a finished recording unsaved. A land that already
        ran stays saved.
        """
        from podcast_mcp.services.collaboration.record_share import live_keys_note
        from podcast_mcp.services.record import (
            RecordLandingError,
            RecordLandingService,
            assert_no_open_take,
            begin_record_session,
            describe_unsaved_takes,
            invalidate_record_session_cache,
            left_behind_message,
            parse_session_target,
            refuse_land_first,
            unsaved_fields,
            unsaved_takes,
        )

        if with_video and not video_enabled():
            raise CodedPermissionError("Video recording is disabled.", code="video_disabled")

        with self._record_room_guard():
            self.sweep_pending()
            assert_no_open_take(self.ws.project)
            left = unsaved_takes(self.ws.project)
            landed: Mapping[str, Any] | None = None
            if land_first and left.takes:
                # Bad arguments fail before anything lands.
                parse_session_target(target)
                validate_expires_at(expires_at)
                if why := refuse_land_first(left, after_land=False):
                    raise RecordLandingError(why)
                if left.landable:
                    # Land reloads the workspace; callers hand in a fresh request-scoped one.
                    landed = RecordLandingService(self.ws).land()
                    left = unsaved_takes(self.ws.project)
                    if why := refuse_land_first(left, after_land=True):
                        raise RecordLandingError(why)
            session_id = uuid.uuid4().hex[:12]
            try:
                guest = self.create_record_token(
                    role="guest",
                    session_id=session_id,
                    public_base_url=public_base_url,
                    expires_at=expires_at,
                    require_room=False,
                    with_video=with_video,
                )
                producer = self.create_record_token(
                    role="producer",
                    session_id=session_id,
                    public_base_url=public_base_url,
                    expires_at=expires_at,
                    with_video=with_video,
                )
                begin_record_session(self.ws.project, session_id, target, with_video=with_video)
            except Exception:
                self._rollback_room(session_id)
                raise
            room: _sr.RecordRoomCreated = cast(
                _sr.RecordRoomCreated,
                {
                    "session_id": session_id,
                    "guest": guest,
                    "producer": producer,
                    **unsaved_fields(left),
                },
            )
            if landed is not None:
                room["landed_first"] = landed
            if note := left_behind_message(left):
                room["left_behind"] = left.stalled
                room["left_behind_message"] = note
            if left.takes:
                room["warning"] = describe_unsaved_takes(left)
            if note := live_keys_note():
                room["live_keys_note"] = note
            stale, unverified = revoke_prior_record_rooms(
                session_id,
                self._live_other_record_rooms,
                self._room_fully_revoked,
            )
            invalidate_record_session_cache(self.ws.project)
            if unverified or stale:
                raise RecordStaleLinksError(session_id, room, stale, unverified=unverified)
            return room

    def _live_other_record_rooms(self, session_id: str) -> Sequence[str]:
        rooms: dict[str, None] = {}
        for row in list_shares(self.ws.project):
            sid = str(row.get("session_id") or "")
            if (
                row.get("kind") == SHARE_KIND_RECORD
                and is_live_record_role(row.get("role"))
                and sid
                and sid != session_id
                and _row_live(row)
            ):
                rooms[sid] = None
        rooms |= {sid: None for sid, _ in self._registry_only_record_links() if sid != session_id}
        return list(rooms)

    def _registry_only_record_links(self) -> Sequence[tuple[str, str]]:
        """(session id, token) of live record links with no row in ``shares.json``."""
        links: list[tuple[str, str]] = []
        for row in registry_only_shares(self.ws.project.workspace_path()):
            sid = str(row.get("session_id") or "")
            if (
                _row_kind(row) == SHARE_KIND_RECORD
                and is_live_record_role(row.get("role"))
                and sid
                and row.get("token")
            ):
                links.append((sid, str(row["token"])))
        return links

    def _room_fully_revoked(self, session_id: str) -> bool:
        """Revoke the room's links; True only when each link live beforehand was revoked."""
        live = {
            str(row["token"])
            for row in list_room_shares(self.ws.project, session_id)
            if row.get("token")
        }
        live.update(token for sid, token in self._registry_only_record_links() if sid == session_id)
        return live <= set(self._revoke_room_tokens(session_id))

    def _rollback_room(self, session_id: str) -> None:
        from podcast_mcp.services.record import invalidate_record_session_cache

        # From the registry, which answers when ``shares.json`` is what failed the room.
        key = share_pending.workspace_key(self.ws)
        for row in get_share_registry().list_active_for_workspace(key):
            if row.get("session_id") != session_id or not is_live_record_role(row.get("role")):
                continue
            try:
                drop_share(self.ws.project, str(row["token"]))
            except Exception:
                log.exception("failed to roll back record share %s", share_log_id(row))
        invalidate_record_session_cache(self.ws.project)

    def _end_registry_only_room_links(self, session_id: str) -> Sequence[str]:
        """End the room's links that have no ``shares.json`` row; the tokens ended.

        No host listing shows such a link and it has no sidecar row to restore it from, so
        it is ended for good, even by a restorable revoke (#2329).
        """
        ended: list[str] = []
        for token in [t for sid, t in self._registry_only_record_links() if sid == session_id]:
            try:
                if end_registry_only_share(self.ws.project.workspace_path(), token):
                    ended.append(token)
            except Timeout:
                raise  # "Not found" would read as ended while the link still opens.
            except Exception:
                log.exception("failed to end a record link of room %s", session_id)
        return ended

    def _revoke_room_tokens(self, session_id: str) -> Sequence[str]:
        """Revoke the room's links. A link with no ``shares.json`` row (#2329) is ended too,
        since no host listing shows it and nothing else would end it."""
        rows = list_room_shares(self.ws.project, session_id)
        revoked = [*self._end_registry_only_room_links(session_id)]
        failure: Exception | None = None
        for row in rows:
            token = str(row.get("token") or "")
            if not token:
                continue
            try:
                self.revoke(token)
                revoked.append(token)
            except KeyError:
                continue  # ended meanwhile (a sweep or another revoke): nothing left to do
            except Timeout:
                raise
            except Exception as exc:
                failure = exc
                log.exception("failed to revoke record share %s", share_log_id(row))
        if not revoked:
            # "Not found" reads as ended, so a link that would not end says why.
            raise failure or KeyError(f"record room not found: {session_id}")
        return revoked

    def revoke_room(
        self,
        session_id: str,
        *,
        restorable_for: float | None = None,
        now: datetime | None = None,
    ) -> _sr.RevokedRoom:
        """Revoke every token in the room. KeyError if none exist.

        With ``restorable_for`` (seconds, capped) the room's irreversible cleanup waits for
        the window end. A retry reports the existing deadline while the window is open and
        no finalize lease is held.
        """
        with self._record_room_guard():
            if restorable_for is not None:
                parked = [
                    r
                    for r in share_pending.pending_rows(self.ws, session_id)
                    if r["kind"] == SHARE_KIND_RECORD
                ]
                if parked:
                    result: _sr.RevokedRoom = {
                        "session_id": session_id,
                        "revoked": sorted(r["token"] for r in parked),
                    }
                    if until := share_pending.restorable_until(parked, now):
                        result["restorable_until"] = until
                        # A retried End reports the count the first End stored on the rows.
                        result["not_restorable"] = max(
                            (
                                int(row.get("room_not_restorable") or 0)
                                for row in list_room_shares(self.ws.project, session_id)
                            ),
                            default=0,
                        )
                    return result
                return self._park_room(session_id, restorable_for, now)
            finalized = (
                share_pending.finalize_now(self.ws, session_id, now=now)
                if share_pending.has_pending(self.ws, session_id)
                else []
            )
            try:
                revoked = self._revoke_room_tokens(session_id)
            except KeyError:
                if not finalized and not share_pending.has_pending(self.ws, session_id):
                    raise
                return {"session_id": session_id, "revoked": finalized}
            share_pending.end_room(self.ws, session_id)
            return {"session_id": session_id, "revoked": [*finalized, *revoked]}

    def _park_room(self, session_id: str, window: float, now: datetime | None) -> _sr.RevokedRoom:
        rows = list_room_shares(self.ws.project, session_id)
        tokens = [str(row["token"]) for row in rows if row.get("token")]
        ended = self._end_registry_only_room_links(session_id)
        pending = share_pending.park(
            self.ws,
            tokens,
            group_id=session_id,
            window_sec=window,
            now=now,
            not_restorable=len(ended),
        )
        if not pending:
            if ended:
                # Only links with no sidecar row were live: ended for good, nothing to undo.
                share_pending.end_room(self.ws, session_id)
                self._invalidate_record_cache()
                return {
                    "session_id": session_id,
                    "revoked": sorted(ended),
                    "not_restorable": len(ended),
                }
            raise KeyError(f"record room not found: {session_id}")
        self._invalidate_record_cache()
        self._arm_sweep_timer(window)
        return {
            "session_id": session_id,
            "revoked": sorted([*ended, *(str(p["token"]) for p in pending)]),
            "restorable_until": pending[0]["restorable_until"],
            "not_restorable": len(ended),
        }

    def _invalidate_record_cache(self) -> None:
        from podcast_mcp.services.record import invalidate_record_session_cache

        invalidate_record_session_cache(self.ws.project)

    def _arm_sweep_timer(self, window: float) -> None:
        workspace = share_pending.workspace_key(self.ws)
        share_pending.start_sweep_timer(
            share_pending.clamp_window(window) + share_pending.SWEEP_TIMER_GRACE_SEC,
            lambda: sweep_all_pending(workspace=workspace),
        )

    def restore_room(self, session_id: str, *, now: datetime | None = None) -> RestoredRoom:
        """Bring back a room revoked with ``restorable_for``, with the same links.

        Idempotent: a room that is already live answers restored. Once the window ended it
        raises ``RestoreWindowClosedError``, or ``ShareExpiredError`` when a link's own expiry
        has also passed; ``RecordRoomConflictError`` when another record room went live
        meanwhile.
        """
        try:
            with self._record_room_guard():
                return self._restore_room(session_id, now)
        finally:
            self.sweep_pending(now=now)

    def _restore_room(self, session_id: str, now: datetime | None) -> RestoredRoom:
        snapshots = (
            share_pending.restore(self.ws, session_id, now=now)
            if share_pending.has_pending(self.ws, session_id)
            else []
        )
        if snapshots:
            self._invalidate_record_cache()
            return {"session_id": session_id, "restored": [str(s["token"]) for s in snapshots]}
        rows = list_room_shares(self.ws.project, session_id)
        if not rows:
            raise CodedKeyError(
                f"record room not found: {session_id}", code="record_room_not_found"
            )
        registry = get_share_registry()
        tokens = [str(row["token"]) for row in rows if row.get("token")]
        pending_sidecar = any(row.get("revoked") for row in rows if row.get("token"))
        if not tokens or (
            pending_sidecar and not all(registry.get_active(token) for token in tokens)
        ):
            raise RestoreWindowClosedError()
        return {"session_id": session_id, "restored": tokens}

    def restore(self, token: str, *, now: datetime | None = None) -> RestoredShare:
        """Bring back a share revoked with ``restorable_for``. Idempotent for a live link."""
        try:
            _, _, is_review = self._classify(token)
            with nullcontext() if is_review else self._record_room_guard():
                return self._restore_share(token, now)
        finally:
            self.sweep_pending(now=now)

    def _restore_share(self, token: str, now: datetime | None) -> RestoredShare:
        registry = get_share_registry()
        if share_pending.restore(self.ws, token, now=now):
            return {"restored": True, "token": token}
        live = registry.get_active(token)
        if live is not None and live["project_workspace"] == share_pending.workspace_key(self.ws):
            return {"restored": True, "token": token}
        if registry.is_reserved(token, now=now):
            raise RestoreWindowClosedError()
        raise CodedKeyError("share not found", code="share_not_found")

    def _token_state(self, token: str) -> tuple[PendingRevoke | None, Sequence[dict[str, Any]]]:
        """The parked row of a token and the active rows; a failed read propagates.

        Swallowing it would let a caller treat the token as an unknown kind, and a revoke
        asked to park a review link would then revoke it for good.
        """
        return share_pending.pending_row(self.ws, token), list_shares(self.ws.project)

    def _classify(self, token: str) -> tuple[PendingRevoke | None, Sequence[dict[str, Any]], bool]:
        """``_token_state`` plus whether the token is a review link (a legacy row with no kind is review)."""
        parked, rows = self._token_state(token)
        return parked, rows, _is_review_token(token, parked, rows)

    def set_paused(
        self, token: str, *, paused: bool, public_base_url: str | None = None
    ) -> _sr.PresentedShare:
        return _sp.set_share_paused(self.ws, token, paused=paused, public_base_url=public_base_url)

    def sweep_pending(self, *, now: datetime | None = None) -> int:
        return share_pending.sweep(self.ws, now=now)

    def revoke(
        self,
        token: str,
        *,
        restorable_for: float | None = None,
        now: datetime | None = None,
    ) -> _sr.RevokedShare:
        parked, rows, is_review = self._classify(token)
        stopped: _sr.RevokedShare = {"revoked": True, "token": token}
        # A live or parked review link stays revocable while a room mint, restore or
        # room revoke holds the guard; any other token waits for it.
        with nullcontext() if is_review else self._record_room_guard():
            if not is_review:
                # Another process may have parked or restored the token while this call waited.
                parked, rows, is_review = self._classify(token)
            if restorable_for is not None:
                if parked is not None:
                    if is_review and (until := share_pending.restorable_until([parked], now)):
                        stopped["restorable_until"] = until
                    return stopped
                if is_review:
                    return self._park_share(token, restorable_for, now, list(rows))
            elif parked is not None:
                if is_review:
                    parked = share_pending.pending_row(self.ws, token)
                    if parked is None:
                        rows = list_shares(self.ws.project)
                if parked is not None:
                    share_pending.finalize_now(self.ws, parked["group_id"], now=now)
                    return stopped

            version_id: str | None = None
            kind: str | None = None
            role: str | None = None
            for row in rows:
                if row.get("token") == token:
                    kind = _row_kind(row)
                    role = None if row.get("role") is None else str(row["role"])
                    version_id = self._served_version_id(row) or None
                    break
            if _ll.revoke_tracked_group(self.ws.project, token, rows, revoke_fn=revoke_share):
                _sp.cleanup_revoked_snapshot(self.ws.project, token, rows)
                if kind == SHARE_KIND_REVIEW:
                    share_pending.delete_review_effects(self.ws, [version_id or ""])
                elif kind == SHARE_KIND_RECORD and is_live_record_role(role):
                    self._invalidate_record_cache()
            elif restorable_for is None and (parked := share_pending.pending_row(self.ws, token)):
                share_pending.finalize_now(self.ws, parked["group_id"], now=now)
            else:
                raise KeyError("share not found")
            return stopped

    def _park_share(
        self,
        token: str,
        window: float,
        now: datetime | None,
        rows: Sequence[Mapping[str, Any]] | None = None,
    ) -> _sr.RevokedShare:
        tokens = _ll.tracked_revoke_tokens(
            self.ws.project, token, rows or list_shares(self.ws.project)
        )
        pending = share_pending.park(self.ws, tokens, group_id=token, window_sec=window, now=now)
        if not pending:
            raise KeyError("share not found")
        self._arm_sweep_timer(window)
        return {"revoked": True, "token": token, "restorable_until": pending[0]["restorable_until"]}


def sweep_all_pending(*, now: datetime | None = None, workspace: str | None = None) -> int:
    """Finalize every due revoked link the host registry holds (or one workspace's)."""
    registry = get_share_registry()
    keys = sorted({str(p["project_workspace"]) for p in registry.list_pending(workspace)})
    done = 0
    if workspace is None:
        done += registry.finalize_unresolvable_pending()
        registry.demote_expired_unresolvable_active(now=now)
    for key in keys:
        try:
            ws = workspace_from_share_row({"project_workspace": key})
            done += share_pending.sweep(ws, now=now)
        except Exception:
            log.warning("sweeping revoked shares of %s failed", key, exc_info=True)
    return done


def _active_share_registry_row(token: str, kind: str | None) -> Mapping[str, Any]:
    row = resolve_share(token)
    if row is None or row.get("revoked"):
        raise CodedKeyError("invalid or revoked share token", code="share_not_found")
    row_kind = str(row.get("kind") or SHARE_KIND_REVIEW)
    if kind is not None and row_kind != kind:
        raise CodedKeyError("invalid or revoked share token", code="share_not_found")
    if share_hard_expired(row):
        get_share_registry().demote_to_cooldown(token, reason="expired")
        raise CodedKeyError("invalid or revoked share token", code="share_not_found")
    return row


@contextmanager
def admitted_share_workspace(
    token: str, *, kind: str = SHARE_KIND_REVIEW
) -> Iterator[WorkspaceRef]:
    """Keep a share's registry target stable through synchronous workspace access."""
    initial = _active_share_registry_row(token, kind)
    with operation(Path(initial["project_workspace"])) as workspace:
        current = _active_share_registry_row(token, kind)
        if Path(current["project_workspace"]).resolve() != workspace.path:
            raise CodedFileNotFoundError(
                "episode project missing for share", code="project_not_found"
            )
        yield workspace


def lookup_share(token: str, *, kind: str | None = None) -> Mapping[str, Any]:
    """Resolve a usable active share; demote it once expired; touch last_used.

    When *kind* is set, a mismatch raises the same KeyError as a missing token
    so prefix↔kind checks leak nothing.
    """
    reg = get_share_registry()
    row = dict(_active_share_registry_row(token, kind))
    candidate = _share_entry_file(row)
    if candidate.is_file():
        resolved_workspace = candidate.resolve().parent
        try:
            side = sidecar_share(resolved_workspace, str(row.get("id") or ""))
        except Exception:
            if _row_kind(row) != SHARE_KIND_RECORD:
                raise  # Who may open a review link is in the sidecar; fail closed.
            log.debug("share sidecar read failed for %s", share_log_id(row), exc_info=True)
            side = None
        if side is not None and share_holds_media(side):
            # Sidecar: access, sign-in and pending revoke policy. Registry: token and pause.
            side = {k: v for k, v in side.items() if k not in ("paused", "paused_at")}
            row = {**side, **row, "token": token, "revoked": False}
        # Last: a list that cannot be saved must not lose who may open the link.
        try:
            touch_share_last_used_for_workspace(resolved_workspace, token)
        except Exception as exc:
            if (
                isinstance(exc, (Timeout, ShareSidecarCorruptError))
                and _row_kind(row) != SHARE_KIND_RECORD
            ):
                raise  # Who may open a review link is in the sidecar, which is busy or corrupt.
            log.debug("share last_used touch failed for %s", share_log_id(row), exc_info=True)
            reg.touch_last_used(token)
    else:
        reg.touch_last_used(token)
    row.setdefault("general_access", "link")
    row.setdefault("require_sign_in", False)
    return row


def _share_entry_file(row: Mapping[str, Any]) -> Path:
    """The entry file of a share row's workspace, adopting a retired name.

    The workspace comes from the trusted registry row, so a share created before the
    rename keeps working for a project the host has not reopened yet. A guest never sees
    the rename failure: the entry then reads as missing.
    """
    workspace = Path(str(row.get("project_workspace") or ""))
    try:
        return adopt_retired_entry_file(workspace)
    except (ValueError, RuntimeError, OSError) as exc:
        if workspace not in _REFUSED_ADOPTIONS:
            _REFUSED_ADOPTIONS.add(workspace)
            log.warning("Cannot adopt the entry file in %r", str(workspace), exc_info=exc)
        return workspace / EPISODE_PROJECT_FILENAME


def workspace_from_share_row(
    row: Mapping[str, Any], *, author: str | None = None
) -> ProjectWorkspace:
    candidate = _share_entry_file(row)
    if not candidate.is_file():
        raise CodedFileNotFoundError("episode project missing for share", code="project_not_found")
    return ProjectWorkspace.open(candidate, share_author=author)


def share_episode_name(row: Mapping[str, Any]) -> str:
    try:
        return str(workspace_from_share_row(row).project.meta.name or "")
    except Exception:
        log.debug(
            "Could not read share episode name (kind=%s)",
            row.get("kind") or "unknown",
            exc_info=True,
        )
        return ""


def open_share_workspace(
    token: str, *, kind: str = SHARE_KIND_REVIEW
) -> tuple[Mapping[str, Any], ProjectWorkspace]:
    """Open the episode for a share token.

    Defaults to ``kind="review"`` so review-only helpers (audio, DAW, comments,
    MCP, proxies) never accept a record token. Record callers pass
    ``kind=SHARE_KIND_RECORD``; the empty review-version sentinel skips the
    mix-version check.
    """
    return open_resolved_share_workspace(lookup_share(token, kind=kind))


def open_resolved_share_workspace(
    row: Mapping[str, Any],
) -> tuple[Mapping[str, Any], ProjectWorkspace]:
    """Open the episode and resolve the review version of a row from ``lookup_share``."""
    ws = workspace_from_share_row(row, author=share_author(row))
    recorded = vid = str(row.get("review_version_id") or "")
    if vid and row.get("follow_latest"):
        # A follow-latest link serves the active version unless paused (#1763, #5990).
        vid = effective_review_version_id(ws.project, row)
        row = _sp.apply_paused_version_to_row({**row, "review_version_id": vid}, ws)
        vid = str(row.get("review_version_id") or "")
    if vid:
        try:
            get_version(ws.project, vid)
        except KeyError:
            raise _missing_version_refusal(row, vid) from None
        # A follow-latest link is refused under its recorded version, so forget that too.
        _version_resolved(row, vid, recorded)
    frozen_snapshot_for(row, ws)
    return row, ws


def require_share_cap(
    token: str, cap: str, *, kind: str = SHARE_KIND_REVIEW
) -> tuple[Mapping[str, Any], ProjectWorkspace]:
    """Lookup share workspace and require *cap* (raises PermissionError)."""
    row, ws = open_share_workspace(token, kind=kind)
    if not has_capability(row.get("capabilities"), cap):
        raise CodedPermissionError(f"share does not allow {cap}", code="share_capability_required")
    return row, ws


def require_share_edit(token: str) -> tuple[Mapping[str, Any], ProjectWorkspace]:
    """Open the workspace for a review link that allows the ``edit`` command set."""
    row = lookup_share(token, kind=SHARE_KIND_REVIEW)
    if not edit_commands_allowed(row.get("capabilities")):
        raise CodedPermissionError("share does not allow edit", code="share_capability_required")
    _sp.refuse_if_paused(row, "Editing")
    opened = open_resolved_share_workspace(row)
    refuse_if_frozen(opened[0], opened[1], "Editing")
    return opened


def require_share_command(
    token: str, command_type: str
) -> tuple[Mapping[str, Any], ProjectWorkspace]:
    """Lookup share workspace and require the gate to allow *command_type*.

    For guest reads that exist to author one command (a snap tick before a range
    selection, a boundary preview before a retime): whoever may run the command
    may read what it needs, and nobody else.
    """
    row, ws = open_share_workspace(token)
    if command_type not in document_command_types_for_caps(row.get("capabilities")):
        raise CodedPermissionError(
            f"share does not allow {command_type}", code="share_capability_required"
        )
    return row, ws


def _sanitize_guest_tracks(tracks: Any) -> list[dict[str, Any]]:
    tracks_out: list[dict[str, Any]] = []
    for track in tracks or []:
        if not isinstance(track, dict):
            continue
        td = dict(track)
        # Keep source presence after removing the private host media path.
        td["has_source_audio"] = bool(td.get("has_source_audio") or td.get("media_path"))
        td["media_path"] = None
        proxy = td.get("proxy")
        if isinstance(proxy, dict):
            px = dict(proxy)
            px.pop("object_store_prefix", None)
            px.pop("object_store_uploaded_at", None)
            td["proxy"] = px
        tracks_out.append(td)
    return tracks_out


def _sanitize_guest_render_status(rs: Any) -> Any:
    if not isinstance(rs, dict):
        return rs
    rs_out = dict(rs)
    tracks_rs = rs_out.get("tracks")
    if isinstance(tracks_rs, dict):
        cleaned_tracks: dict[str, Any] = {}
        for tid, info in tracks_rs.items():
            if isinstance(info, dict):
                row = dict(info)
                row.pop("stem_path", None)
                row.pop("path", None)
                cleaned_tracks[tid] = row
            else:
                cleaned_tracks[tid] = info
        rs_out["tracks"] = cleaned_tracks
    premix = rs_out.get("premix")
    if isinstance(premix, dict):
        premix_out = dict(premix)
        premix_out.pop("path", None)
        rs_out["premix"] = premix_out
    return rs_out


_GUEST_IMPACT_STUB: dict[str, Any] = {
    "pending_review_count": 0,
    "total_removed_sec": 0.0,
    "by_track_sec": {},
}


def _guest_history(history: Any) -> _sr.GuestHistoryState:
    source = history if isinstance(history, dict) else {}
    out: _sr.GuestHistoryState = {
        "cursor": 0,
        "can_undo": False,
        "can_redo": False,
        "entries": [],
        "groups": [],
        "head_id": source.get("head_id"),
    }
    edit_head = source.get("edit_head_id")
    if isinstance(edit_head, str) and (
        edit_head == HISTORY_ROOT_ID or re.fullmatch(r"[0-9a-f]{12}", edit_head)
    ):
        out["edit_head_id"] = edit_head
    return out


def _with_viewer_flags(history: Any, owners: StepOwners, viewer: str) -> Mapping[str, Any]:
    """*history* with the two flags this *viewer* is entitled to: a step is theirs only when
    they wrote it (Undo) or undid it (Redo). Booleans only; no id leaves the server."""
    base = history if isinstance(history, Mapping) else {}
    return {**base, "can_undo": owners.undo == viewer, "can_redo": owners.redo == viewer}


def _guest_view_is_full(view: Mapping[str, Any]) -> bool:
    """True for a complete ProjectView; false for patch slices (TRACKS/CLIPS/FX/…)."""
    return "project_path" in view


def guest_selects_transcript_words(caps: Sequence[str] | None) -> bool:
    """A guest the document-command gate lets submit ``EditSelectedRange`` (Commenter
    or Editor) may select a range from timed transcript words."""
    return "EditSelectedRange" in document_command_types_for_caps(list(caps or []))


def guest_words(caps: Sequence[str] | None) -> GuestWords:
    if guest_selects_transcript_words(caps):
        return GuestWords.SELECTABLE
    if guest_reads_transcript_words(list(caps or [])):
        return GuestWords.READING
    return GuestWords.NONE


_GUEST_CUTAWAY_WORD_FIELDS = ("track_id", "source_id", "word_index", "text", "start", "end")


def _guest_edit_boundaries(boundaries: Any, *, cut_words: bool = False) -> list[dict[str, Any]]:
    if not isinstance(boundaries, list):
        return []
    out: list[dict[str, Any]] = []
    for boundary in boundaries:
        if not isinstance(boundary, dict):
            continue
        words = boundary.get("cutaway_word_ids")
        visible = [
            {key: word[key] for key in _GUEST_CUTAWAY_WORD_FIELDS}
            for word in (words if cut_words and isinstance(words, list) else [])
            if isinstance(word, dict)
            and word.get("suppressed", False) is False
            and all(key in word for key in _GUEST_CUTAWAY_WORD_FIELDS)
        ]
        out.append({**boundary, "cutaway_word_ids": visible})
    return out


def _guest_unsure_words(entries: Any, *, cut_words: bool) -> list[Any]:
    return [
        {k: v for k, v in entry.items() if k != "unheard"} if isinstance(entry, dict) else entry
        for entry in entries
        if cut_words or not (isinstance(entry, dict) and entry.get("unheard"))
    ]


def sanitize_guest_project_view(
    view: Mapping[str, Any], *, words: GuestWords = GuestWords.NONE, cut_words: bool = False
) -> Mapping[str, Any]:
    """Strip host filesystem paths from a ProjectView-shaped dict for guests.

    Size (words[]) is handled by named projections. This keeps **privacy** only.
    TRACKS/DETAIL/CLIPS/FX/ENVELOPES patches sanitize existing keys and do not
    inject full-view stubs. ``words`` says which unsuppressed timed words stay
    (see ``guest_words``); ``GuestWords.NONE`` drops them.
    """
    from podcast_mcp.gui.mapper import guest_transcript

    words = GuestWords.of(words)
    out = {key: value for key, value in view.items() if key not in ("session_suggestions", "video")}
    if isinstance(out.get("editorial"), dict):
        out["editorial"] = {
            key: value for key, value in out["editorial"].items() if key != "session_suggestions"
        }
    full = _guest_view_is_full(view)
    if full or "project_path" in out:
        out["project_path"] = ""
    if full or "meta" in out:
        meta = dict(out.get("meta") or {})
        meta.pop("workspace_dir", None)
        # A patch's meta (DETAIL: hydration only) must not blank the merged name.
        guest_meta: dict[str, Any] = {k: meta[k] for k in ("name", "hydration") if k in meta}
        if full:
            guest_meta.setdefault("name", None)
        out["meta"] = guest_meta
    if "tracks" in out:
        out["tracks"] = _sanitize_guest_tracks(out.get("tracks"))
    if "history" in out:
        out["history"] = _guest_history(out["history"])
    applied = out.get("applied_edits")
    if isinstance(applied, dict) and isinstance(applied.get("records"), list):
        # The restore payload holds dropped comment bodies; the client reads only `restore`.
        out["applied_edits"] = {
            **applied,
            "records": [
                {
                    k: (guest_edit_reason(v) if k == "reason" else v)
                    for k, v in guest_scope.guest_applied_row(row).items()
                    if k not in {"inverse", "applied_by"}
                }
                if isinstance(row, dict)
                else row
                for row in applied["records"]
            ],
        }
    # Guest ShareCut Studio keeps a zeroed impact stub so StatusBar stays safe.
    if full or "edit_impact" in out:
        out["edit_impact"] = dict(_GUEST_IMPACT_STUB)
    if full or "social_clips" in out:
        out["social_clips"] = []
    if "edit_boundaries" in out:
        out["edit_boundaries"] = _guest_edit_boundaries(out["edit_boundaries"], cut_words=cut_words)
    if isinstance(out.get("transcript"), dict):
        out["transcript"] = guest_transcript(out["transcript"], words=words, cut_words=cut_words)
        if words is GuestWords.NONE:
            meta = dict(out.get("meta") or {})
            hydra = dict(meta.get("hydration") or {})
            hydra["transcript_words"] = False
            meta["hydration"] = hydra
            out["meta"] = meta
    if isinstance(out.get("pending_edits"), list):
        # Word text, indices and scores follow the grant to select words, not to read them;
        # the count alone says a cut needs a look. Host-internal reasons map across all modes.
        out["pending_edits"] = [
            {
                k: (
                    guest_edit_reason(v)
                    if k == "reason"
                    else _guest_unsure_words(v, cut_words=cut_words)
                    if k == "unsure_words"
                    else v
                )
                for k, v in row.items()
                if not (words is not GuestWords.SELECTABLE and k == "unsure_words")
            }
            if isinstance(row, dict)
            else row
            for row in out["pending_edits"]
            if not guest_scope.hidden_from_guests(row)
        ]
    if "render_status" in out:
        out["render_status"] = _sanitize_guest_render_status(out.get("render_status"))
    if isinstance(out.get("deliver_skip"), list):
        out["deliver_skip"] = [item for item in out["deliver_skip"] if item in {"chapters", "feed"}]
    if isinstance(out.get("deliver_empty"), dict):
        out["deliver_empty"] = {
            k: bool(v) for k, v in out["deliver_empty"].items() if k in {"chapters", "feed"}
        }
    return _drop_absolute_path_strings(out)


def _guest_file_signature(value: Any) -> _sr.GuestFileSignature | None:
    """Numeric-only ``{mtime_ns, size}`` for guests; never dev, inode or a path (#657)."""
    if not isinstance(value, dict):
        return None
    mtime_ns, size = value.get("mtime_ns"), value.get("size")
    if not isinstance(mtime_ns, int) or isinstance(mtime_ns, bool):
        return None
    if not isinstance(size, int) or isinstance(size, bool):
        return None
    return {"mtime_ns": mtime_ns, "size": size}


def sanitize_guest_document_event(
    event: Mapping[str, Any],
    *,
    words: GuestWords = GuestWords.NONE,
    cut_words: bool = False,
    capabilities: Sequence[str] | None = None,
    reading: Sequence[str] | None = None,
    viewer: str | None = None,
) -> Mapping[str, Any]:
    """Sanitize a document-plane hub event for share guests.

    Drops host filesystem paths from ``snapshot.project`` / ``snapshot.patch``
    and reduces ``command`` to ``{"type": ...}`` only. ``snapshot.history`` keeps
    the opaque ``head_id`` for Undo/Redo and optional ``edit_head_id`` for edit identity.
    ``snapshot.file`` / ``snapshot.file_before`` are reduced to numeric
    ``{mtime_ns, size}``. ``_history_owners`` is always dropped; with a *viewer* (their
    ``share:<id>``) on a frame that is not a resync, it becomes that viewer's ``can_undo``
    and ``can_redo`` in ``snapshot.history``.
    """
    if reading is not None:
        words, capabilities = guest_words(list(reading)), reading
    if capabilities is not None:
        cut_words = edit_commands_allowed(list(capabilities))
    known = event.get("_hidden_edit_ids")
    hidden = frozenset(known) if isinstance(known, (set, frozenset, list, tuple)) else frozenset()
    out = dict(guest_scope.unlink_hidden_in_event(event, hidden))
    out.pop("_hidden_edit_ids", None)
    owners = out.pop("_history_owners", None)
    out.pop("_frozen_snapshot", None)
    guest_snapshot = out.pop("_guest_snapshot", None)
    editor_snapshot = out.pop("_editor_snapshot", None)
    if cut_words and editor_snapshot is not None:
        guest_snapshot = editor_snapshot
    if guest_snapshot is not None:
        out["snapshot"] = guest_snapshot
    cmd = out.get("command")
    if isinstance(cmd, dict):
        out["command"] = {"type": guest_scope.guest_event_type(cmd)}
    snap = out.get("snapshot")
    if isinstance(snap, dict):
        snap = dict(snap)
        if isinstance(snap.get("delta"), dict) and snap["delta"].get("audience") != "guest":
            snap = {"server_seq": snap.get("server_seq", 0), "resync": True}
        for key in ("project", "patch"):
            if isinstance(snap.get(key), dict):
                snap[key] = sanitize_guest_project_view(snap[key], words=words, cut_words=cut_words)
                if key == "patch" and not snap[key]:
                    del snap[key]
        if "history" in snap:
            snap["history"] = _guest_history(snap["history"])
        for key in ("file", "file_before"):
            if key in snap:
                signature = _guest_file_signature(snap[key])
                if signature is None:
                    snap.pop(key)
                else:
                    snap[key] = signature
        if viewer is not None and owners is not None and not snap.get("resync"):
            snap["history"] = _with_viewer_flags(snap.get("history"), owners, viewer)
        out["snapshot"] = snap
    return _drop_absolute_path_strings(out)


_SAFE_REVIEW_VERSION_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")


def _validate_requested_version_id(version_id: str) -> str:
    if not _SAFE_REVIEW_VERSION_ID_RE.fullmatch(version_id):
        raise CodedKeyError("review version not found", code="review_version_not_found")
    return version_id


def _resolve_requested_version_id(row: Mapping[str, Any], requested_version_id: str | None) -> str:
    current = str(row.get("review_version_id") or "")
    if requested_version_id is None:
        return current
    vid = _validate_requested_version_id(requested_version_id)
    # A paused link has its own version too: one published since would show what the pause hides.
    fixed = not row.get("follow_latest") or _sp.is_share_paused(row)
    if fixed and vid != current:
        raise CodedKeyError("review version not found", code="review_version_not_found")
    return vid


def _is_guest_client_id(client_id: Any) -> bool:
    return isinstance(client_id, str) and client_id.startswith(GUEST_CLIENT_ID_PREFIX)


_FROZEN_STRIPPED_META_KEYS = ("selection", "transport", "editing")


def _strip_live_presence_meta(meta: Mapping[str, Any]) -> Mapping[str, Any]:
    return {k: v for k, v in meta.items() if k not in _FROZEN_STRIPPED_META_KEYS}


def _strip_host_client_presence(client: Mapping[str, Any]) -> Mapping[str, Any]:
    out = dict(client)
    for key in ("playhead_sec", *_FROZEN_STRIPPED_META_KEYS):
        if key in out:
            out[key] = None
    if isinstance(meta := out.get("meta"), Mapping):
        out["meta"] = _strip_live_presence_meta(meta)
    return out


def _sanitize_guest_clients(clients: Any, *, frozen: bool) -> Any:
    if not frozen or not isinstance(clients, list):
        return clients
    return [
        _strip_host_client_presence(c)
        if isinstance(c, Mapping) and not _is_guest_client_id(c.get("client_id"))
        else c
        for c in clients
    ]


def _sanitize_host_presence_delta(changes: Mapping[str, Any]) -> Mapping[str, Any]:
    out = {k: v for k, v in changes.items() if k != "playhead_sec"}
    meta = out.get("meta")
    if isinstance(meta, Mapping):
        cleaned_meta = _strip_live_presence_meta(meta)
        if cleaned_meta:
            out["meta"] = cleaned_meta
        else:
            out.pop("meta", None)
    return out


def _sanitize_frozen_command(command: Mapping[str, Any]) -> Mapping[str, Any]:
    out = dict(command)
    payload = out.get("payload")
    if isinstance(payload, Mapping):
        out["payload"] = {
            k: v for k, v in payload.items() if k not in ("playhead_sec", "selection")
        }
    return out


def sanitize_guest_session_snapshot(
    snap: Mapping[str, Any], *, frozen: bool = False
) -> Mapping[str, Any]:
    """Belt-and-suspenders: never send host wav paths on the guest session plane."""
    out = dict(snap)
    out["wav"] = None
    out.pop("compare_segments", None)
    out["compare_segments"] = None
    if frozen:
        if "playhead_sec" in out:
            out["playhead_sec"] = None
        if "selection" in out:
            out["selection"] = None
        if "agent_selection_seq" in out:
            out["agent_selection_seq"] = 0
        fields = out.get("fields")
        if isinstance(fields, Mapping):
            out["fields"] = {
                k: v
                for k, v in fields.items()
                if k not in ("playhead_sec", "selection", "agent_selection_seq")
            }
        if "clients" in out:
            out["clients"] = _sanitize_guest_clients(out["clients"], frozen=True)
    return _drop_absolute_path_strings(out)


def sanitize_guest_session_event(
    event: Mapping[str, Any], *, frozen: bool = False
) -> Mapping[str, Any]:
    out = dict(event)
    snap = out.get("snapshot")
    if isinstance(snap, dict):
        out["snapshot"] = sanitize_guest_session_snapshot(snap, frozen=frozen)
    # Some fanout events put fields at the top level.
    if "wav" in out:
        out["wav"] = None
    if "compare_segments" in out:
        out["compare_segments"] = None
    if frozen:
        if "playhead_sec" in out:
            out["playhead_sec"] = None
        if "selection" in out:
            out["selection"] = None
        if "clients" in out:
            out["clients"] = _sanitize_guest_clients(out["clients"], frozen=True)
        if out.get("type") == "PresenceDelta" and not _is_guest_client_id(
            out.get("author_client_id")
        ):
            changes = out.get("changes")
            if isinstance(changes, Mapping):
                out["changes"] = _sanitize_host_presence_delta(changes)
        cmd = out.get("command")
        if isinstance(cmd, Mapping):
            out["command"] = _sanitize_frozen_command(cmd)
    return _drop_absolute_path_strings(out)


def _looks_like_abs_fs_path(value: str) -> bool:
    s = value.strip()
    if not s:
        return False
    if s.startswith("/") and not s.startswith("//"):
        # Share-relative URLs like /api/review/... are OK.
        return not (
            s.startswith("/api/")
            or s.startswith("/r/")
            or s.startswith("/rec/")
            or s.startswith("/assets/")
        )
    return len(s) >= 3 and s[1] == ":" and s[2] in ("\\", "/")


def drop_absolute_path_strings(obj: Any) -> Any:
    """Fail-closed scan: drop string values that look like absolute filesystem paths."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if isinstance(v, str) and _looks_like_abs_fs_path(v):
                log.debug("Stripped absolute path from guest payload key %s", k)
                out[k] = None
            else:
                out[k] = drop_absolute_path_strings(v)
        return out
    if isinstance(obj, list):
        return [drop_absolute_path_strings(x) for x in obj]
    return obj


_drop_absolute_path_strings = drop_absolute_path_strings


def share_project_view(token: str) -> _sr.ShareProjectView:
    row, ws = open_share_workspace(token)
    project = ws.project
    vid = row["review_version_id"]
    ver = get_version(project, vid)
    ver_dump = ver.model_dump()
    pinned = not row.get("follow_latest")
    newest = project.review.active_version_id
    newer: _sr.GuestNewerVersion | None = None
    if pinned and newest and newest != vid:
        try:
            newer_ver = get_version(project, newest)
            newer = {"id": newer_ver.id, "label": newer_ver.label}
        except KeyError:
            newer = None
    ver_dump.pop("object_store_key", None)
    ver_dump.pop("object_store_uploaded_at", None)
    duration = timeline_duration_sec(project)
    frozen = frozen_snapshot_for(row, ws)
    if frozen is not None:
        duration = float(frozen["view"]["timeline_duration_sec"])
    from podcast_mcp.util.video_gate import video_enabled

    caps = list(row.get("capabilities") or [])
    out: dict[str, Any] = {
        "mode": "review",
        "guest_mode": guest_mode(caps),
        "reads_transcript_words": guest_words(caps) is not GuestWords.NONE,
        "video_enabled": video_enabled(),
        "token": token,
        "author": share_author(row),
        "meta": {"name": project.meta.name},
        "timeline_duration_sec": float(duration),
        "review_version": cast(_sr.GuestReviewVersion, ver_dump),
        "frozen_review_view": frozen is not None,
        "link_follows_latest": not pinned,
        "newer_version": newer,
        "comments": frozen_comments_for_share(row, ws, _sp.snapshot_for_share(row, ws)),
        "tracks": [],
        "capabilities": caps,
    }
    from podcast_mcp.services.collaboration.live_approval import LiveApprovalService
    from podcast_mcp.services.collaboration.review import attach_guest_review_picture

    live_approval = LiveApprovalService.guest_status_for_view(row, ws)
    if live_approval is not None:
        out["live_approval"] = live_approval
    attach_guest_review_picture(out, ws, row)
    return cast(_sr.ShareProjectView, _sp.apply_pause_to_project_view(row, ws, out, frozen=frozen))


def share_daw_project_view(token: str, *, phase: str | None = None) -> Mapping[str, Any]:
    """ShareCut Studio ProjectView for guests with the ``view`` capability."""
    from podcast_mcp.services.document_sync import dump_projection_locked

    row, ws = require_share_cap(token, CAP_VIEW)
    projection = parse_view_projection(phase)
    frozen = _sp.snapshot_for_share(row, ws)
    if frozen is not None:
        dumped, owners = _frozen_project_view(row, ws, frozen, projection)
    else:
        dumped, owners = dump_projection_locked(ws, projection=projection.value, audience="guest")
    view = sanitize_guest_project_view(
        dumped, cut_words=edit_commands_allowed(row.get("capabilities"))
    )
    if "history" in view:
        return {**view, "history": _with_viewer_flags(view["history"], owners, share_author(row))}
    return view


def _frozen_project_view(
    row: Mapping[str, Any], ws: ProjectWorkspace, frozen: Mapping[str, Any], projection: Any
) -> tuple[dict[str, Any], StepOwners]:
    """The frozen slice for *projection*, plus the live comments and history head it keeps."""
    from podcast_mcp.services.document import HistoryService
    from podcast_mcp.services.document_sync import document_submit_lock

    dumped = dict(frozen_projection(frozen, projection))
    owners = StepOwners(None, None)
    if projection not in LIVE_COMMENTS:
        return dumped, owners
    with operation(project_ref(ws.project)), document_submit_lock(ws.project):
        ws.reload()
        if projection in LIVE_HISTORY:
            status = HistoryService(ws).status()
            dumped["history"] = {
                "cursor": status.cursor,
                "head_id": status.head_id,
                "can_undo": status.can_undo,
                "can_redo": status.can_redo,
                "entries": [],
                "groups": [],
            }
            owners = ws.history().step_owners(ws.project)
    dumped["comments"] = frozen_comments_for_share(row, ws, frozen)
    return dumped, owners


def frozen_guest_document_state(
    row: Mapping[str, Any], ws: ProjectWorkspace, svc: Any, projection: str
) -> Mapping[str, Any]:
    """``svc.guest_document_state`` with the frozen timeline in place of the live dump.

    A frozen guest reads only the live ``comments`` projection (sequence, comments and
    history head, so command sequencing and new comments work); the project or patch is
    the published one.
    """
    frozen = _sp.snapshot_for_share(row, ws)
    if frozen is None:
        return svc.guest_document_state(projection=projection)
    state = svc.guest_document_state(projection=ViewProjection.COMMENTS.value)
    comments = frozen_comments_for_share(row, ws, frozen)
    live = {**state["snapshot"], "comments": comments}
    return {
        **state,
        "snapshot": frozen_document_snapshot(
            frozen, projection, live, allowed_version_id=served_version_id(row, ws)
        ),
    }


def share_daw_meta(token: str) -> _sr.ShareDawMeta:
    """Poll meta for guest ShareCut Studio (mtime/size + document seq when readable; no filesystem path)."""
    _row, ws = require_share_cap(token, CAP_VIEW)
    return cast(_sr.ShareDawMeta, document_poll_meta(ws.path))


_GUEST_WAVEFORM_REFS = ("track:", "source:")


class _ReviewVersionChanged(Exception):
    pass


class _ReviewVersionIndex(NamedTuple):
    ids: frozenset[str]
    workspace: WorkspaceRef | Path


@lru_cache(maxsize=16)
def _review_versions_at_revision(project_path: Path, revision: FileRevision) -> _ReviewVersionIndex:
    if file_revision(project_path) != revision:
        raise _ReviewVersionChanged
    _, project = open_project(project_path)
    if file_revision(project_path) != revision:
        raise _ReviewVersionChanged
    return _ReviewVersionIndex(
        frozenset(version.id for version in project.review.versions), project_ref(project)
    )


def _current_review_versions(project_path: Path) -> _ReviewVersionIndex:
    for _ in range(2):
        try:
            revision = file_revision(project_path)
            versions = _review_versions_at_revision(project_path, revision)
            if file_revision(project_path) == revision:
                return versions
        except _ReviewVersionChanged:
            continue
    raise ProjectBusyError(str(project_path))


def share_daw_waveform_status(token: str) -> WaveformStatusResult:
    """Raw-media pyramid status for guests (``view``); stems are host-only.

    Like the host route, this queues missing pyramids: it is the only builder for
    media that predates the eager hooks. The build pool dedupes by output file, so
    a guest can cause at most one build per missing ref.
    """
    from podcast_mcp.services.media import shared_waveform_status, waveform_status

    row, ws = require_share_cap(token, CAP_VIEW)
    status = _sp.waveforms_shown(row, ws, waveform_status(ws.path, "raw"))
    return shared_waveform_status(status, drawn_spans(row, ws))


def share_daw_waveform_tiles(
    token: str, *, ref: str, key: str, level: int, start: int, count: int
) -> bytes:
    """Pyramid data tiles for guests (``view``): raw refs only, silent outside the shared timeline.

    There is deliberately no guest PCM window: raw samples never go to guests.
    """
    from podcast_mcp.services.media import media_index, shared_tile_bytes

    row = lookup_share(token, kind=SHARE_KIND_REVIEW)
    project_path = _share_entry_file(row).resolve()
    vid = str(row.get("review_version_id") or "")
    if is_pinned_frozen(row):
        if not vid:
            raise frozen_review_unavailable()
        versions = _current_review_versions(project_path)
        if vid not in versions.ids:
            raise _missing_version_refusal(row, vid)
        _version_resolved(row, vid)
        require_frozen_timeline(versions.workspace, vid)
    elif vid:
        versions = _current_review_versions(project_path)
        # Any live version keeps a follow-latest link valid.
        if vid not in versions.ids and not (row.get("follow_latest") and versions.ids):
            raise _missing_version_refusal(row, vid)
        _version_resolved(row, vid)
    if not has_capability(row.get("capabilities"), CAP_VIEW):
        raise CodedPermissionError("share does not allow view", code="share_capability_required")
    if not ref.startswith(_GUEST_WAVEFORM_REFS):
        raise CodedValueError(
            "guests may only read track: and source: waveforms", code="invalid_waveform_request"
        )
    entry = media_index(project_path).refs.get(ref)
    if entry is None or not _sp.shows_waveform(row, ref):
        raise CodedKeyError("waveform not found", code="waveform_not_found")
    spans = cached_drawn_spans(row, project_path, lambda: open_resolved_share_workspace(row)[1])
    return shared_tile_bytes(project_path, ref, key, spans, level=level, start=start, count=count)


def share_daw_waveform_snap(
    token: str,
    *,
    track_id: str,
    start: float,
    end: float,
    timeline: bool = False,
    focus: float | None = None,
) -> WaveformSnapWindow:
    from podcast_mcp.services.document import AnalysisService

    row, ws = require_share_command(token, "EditSelectedRange")
    _sp.refuse_frozen_or_paused(row, ws, "Snapping to the live waveform")
    return AnalysisService(ws).waveform_snap_window(
        track_id=track_id,
        start=start,
        end=end,
        timeline=timeline,
        focus=focus,
    )


def share_proxy_manifest(
    token: str, *, loopback_page: bool = False, restore: bool = False
) -> Mapping[str, Any]:
    """Per-track proxy chunk URLs for guest ShareCut Studio (object storage or local fallback).

    A page served from a loopback origin cannot fetch object-store URLs under its
    ``connect-src 'self'`` policy, so it always gets the share's own chunk URLs.
    ``restore`` says the guest pressed Play: a live link then fetches freed originals back.
    """
    from podcast_mcp.services.collaboration.share_page import object_store_cors_blocked
    from podcast_mcp.services.media import guest_bucket_urls, guest_manifest

    row, ws = require_share_cap(token, CAP_VIEW)
    if not has_capability(row.get("capabilities"), CAP_PLAY):
        raise CodedPermissionError("share does not allow play", code="share_capability_required")
    refuse_if_frozen(row, ws, "Live stem proxies")
    if (paused_manifest := _sp.paused_proxy_manifest_for(row, ws, token=token)) is not None:
        return paused_manifest
    if restore and not _sp.is_share_paused(row):
        restore_freed(ws, wait=False, guest=True)
    plan = guest_manifest(ws)
    urls = guest_bucket_urls(ws, plan, expires_at=row.get("expires_at"))

    def chunk_url(tid: str, proxy_hash: str, index: int) -> str:
        return f"/api/review/{token}/daw/proxy/{tid}/{proxy_hash}/{index}"

    out: dict[str, Any] = dict(plan.payload(chunk_url, track_urls=urls))
    store_tracks = {tid: plan.tracks[tid].chunk_ids for tid in urls}
    blocked = None if loopback_page else object_store_cors_blocked(out["tracks"], store_tracks)
    if loopback_page or blocked is not None:
        for tid, ids in store_tracks.items():
            out["tracks"][tid]["urls"] = [chunk_url(tid, chunk, i) for i, chunk in enumerate(ids)]
    if blocked is not None:
        out["object_store_cors"] = {"status": "blocked", "origin": blocked.origin}
    return out


def share_proxy_chunk_path(
    token: str,
    track_id: str,
    chunk_idx: int,
    *,
    proxy_hash: str | None = None,
) -> Path:
    row, ws = require_share_cap(token, CAP_VIEW)
    if not has_capability(row.get("capabilities"), CAP_PLAY):
        raise CodedPermissionError("share does not allow play", code="share_capability_required")
    refuse_if_frozen(row, ws, "Live stem proxies")
    return _sp.resolve_snapshot_proxy_chunk_path(
        row, ws, track_id, chunk_idx, proxy_hash=proxy_hash
    )


def share_selected_range_audio(token: str, target: ExactRangeTarget) -> Path:
    from podcast_mcp.services.document import PlayService

    row, ws = require_share_cap(token, CAP_VIEW)
    _sp.refuse_frozen_or_paused(row, ws, "Playing a selected range")
    restore_freed(ws, wait=False, guest=True)
    defaults = ws.effective_config()
    with ws.transaction() as project:
        require_current_range_mix(project, defaults)
        mix = share_daw_audio_path(token, kind="premix")
        return PlayService(ws).play_selected_range(target, full_mix_path=mix)


def share_daw_audio_path(
    token: str,
    *,
    kind: str = "premix",
    track_id: str | None = None,
    requested_version_id: str | None = None,
) -> Path:
    """Resolve guest DAW audio. Whitelists kinds; never rerenders."""
    from podcast_mcp.gui.audio import resolve_viewer_audio

    kind_norm = (kind or "premix").strip().lower()
    if kind_norm not in _DAW_AUDIO_KINDS:
        raise CodedPermissionError(
            "share does not allow this audio kind", code="share_capability_required"
        )
    row, ws = require_share_cap(token, CAP_PLAY)
    if requested_version_id is not None and kind_norm in ("premix", "review"):
        _validate_requested_version_id(requested_version_id)
    if kind_norm == "review":
        vid = _resolve_requested_version_id(row, requested_version_id)
        return shared_review_audio_path(row, ws, vid)
    if (
        snap_audio := _sp.resolve_snapshot_audio_path(
            row,
            ws,
            kind_norm=kind_norm,
            requested_version_id=requested_version_id,
            resolve_version=lambda: _resolve_requested_version_id(row, requested_version_id),
        )
    ) is not None:
        return snap_audio
    if kind_norm in ("stem", "processed") and track_id:
        known = {t.id for t in ws.project.tracks}
        if track_id not in known:
            raise CodedKeyError("track not found", code="track_not_found")
    path = resolve_viewer_audio(ws, kind=kind_norm, track_id=track_id, rerender=False)
    require_current_live_audio(ws, kind_norm, track_id)
    return path


def _require_pending_preview_caps(
    token: str, edit_id: str | None = None
) -> tuple[Mapping[str, Any], ProjectWorkspace]:
    row, ws = require_share_cap(token, CAP_PLAY)
    if not has_capability(row.get("capabilities"), CAP_VIEW):
        raise CodedPermissionError("share does not allow view", code="share_capability_required")
    _sp.refuse_frozen_or_paused(row, ws, "Previewing live audio")
    if edit_id is not None:
        guest_scope.refuse_unseen_edit(ws.project, edit_id)
    return row, ws


def _normalize_pending_preview_mode(mode: str | None) -> str:
    kind = (mode or "suggested").strip().lower()
    if kind not in _PENDING_PREVIEW_MODES:
        raise CodedValueError("mode must be current, suggested, or ab", code="invalid_mode")
    return kind


def _render_pending_preview_png(wav: Path, kind: str) -> Path:
    from podcast_mcp.engines.ffmpeg import FFmpegEngine

    png = preview_urls.png_path(wav, kind)
    if png.is_file():
        return png
    eng = FFmpegEngine()
    if kind == "wave":
        return render_atomic(png, lambda tmp: eng.render_showwavespic(wav, tmp))
    return render_atomic(png, lambda tmp: eng.render_spectrogram(wav, tmp))


def share_pending_preview_wav_cached(
    token: str,
    *,
    edit_id: str,
    mode: str = "suggested",
    pad_sec: float = DEFAULT_PAD_SEC,
) -> Path | None:
    """Return cached listen-first WAV if present. Requires ``play`` + ``view``.

    Raises ``RoomToneMeasuringError`` while room tone is still being measured (#4874), at
    once: the guest's player asks again after ``Retry-After``, so no guest request holds a
    host thread while it waits (the host's own preview waits a few seconds).
    """
    from podcast_mcp.engines.room_tone import require_room_tone_pools
    from podcast_mcp.services.document import PlayService

    kind = _normalize_pending_preview_mode(mode)
    _, ws = _require_pending_preview_caps(token, edit_id)
    require_room_tone_pools(ws.project, wait_sec=0.0)
    return PlayService(ws).pending_preview_cached_wav(edit_id, mode=kind, pad_sec=pad_sec)


def share_pending_preview_wav(
    token: str,
    *,
    edit_id: str,
    mode: str = "suggested",
    pad_sec: float = DEFAULT_PAD_SEC,
) -> Path:
    """Current / Suggested / A/B WAV for a pending edit (Suggested is the approved result).

    Uses ``PlayService.play_pending_preview`` with ``dry_run=True`` and
    ``rerender=False``. Never plays host speakers. Requires ``play`` + ``view``.
    """
    from podcast_mcp.services.document import PlayService

    kind = _normalize_pending_preview_mode(mode)
    _, ws = _require_pending_preview_caps(token, edit_id)
    premix = premix_path(ws.project)
    if not premix.is_file():
        raise CodedFileNotFoundError("premix.wav not found", code="no_mix")
    restore_freed(ws, wait=False, guest=True)
    result = PlayService(ws, records_renders=False).play_pending_preview(
        edit_id,
        mode=kind,
        pad_sec=pad_sec,
        dry_run=True,
        rerender=False,
    )
    return result.wav_path


def share_pending_preview_span(
    token: str,
    *,
    edit_id: str,
    wav: Path,
    mode: str = "suggested",
    pad_sec: float = DEFAULT_PAD_SEC,
) -> PendingPreviewSpan:
    """Where the rendered ``wav`` sits on its timeline. Requires ``play`` + ``view``."""
    from podcast_mcp.services.document import PlayService

    kind = _normalize_pending_preview_mode(mode)
    _, ws = _require_pending_preview_caps(token, edit_id)
    return PlayService(ws).pending_preview_span(edit_id, wav, mode=kind, pad_sec=pad_sec)


def share_pending_preview_image_cached(
    token: str,
    *,
    edit_id: str,
    mode: str = "suggested",
    pad_sec: float = DEFAULT_PAD_SEC,
    kind: str = "wave",
) -> Path | None:
    image_kind = (kind or "wave").strip().lower()
    if image_kind not in _PENDING_PREVIEW_IMAGE_KINDS:
        raise CodedValueError("kind must be wave or spec", code="invalid_image_kind")
    wav = share_pending_preview_wav_cached(token, edit_id=edit_id, mode=mode, pad_sec=pad_sec)
    if wav is None:
        return None
    png = preview_urls.png_path(wav, image_kind)
    return png if png.is_file() else None


def share_pending_preview_image(
    token: str,
    *,
    edit_id: str,
    mode: str = "suggested",
    pad_sec: float = DEFAULT_PAD_SEC,
    kind: str = "wave",
) -> Path:
    """Waveform or spectrogram PNG of the listen-first extract. Requires ``play`` + ``view``."""
    image_kind = (kind or "wave").strip().lower()
    if image_kind not in _PENDING_PREVIEW_IMAGE_KINDS:
        raise CodedValueError("kind must be wave or spec", code="invalid_image_kind")
    wav = share_pending_preview_wav(token, edit_id=edit_id, mode=mode, pad_sec=pad_sec)
    return _render_pending_preview_png(wav, image_kind)


def share_pending_preview_info(
    token: str,
    *,
    edit_id: str,
    mode: str = "suggested",
    pad_sec: float = DEFAULT_PAD_SEC,
    visual: bool = False,
) -> _sr.SharePendingPreviewInfo:
    """Guest-safe JSON for MCP: relative share URLs only (no host paths)."""
    from podcast_mcp.edits.pending_preview import resolve_pending_preview

    kind = _normalize_pending_preview_mode(mode)
    _, ws = _require_pending_preview_caps(token, edit_id)
    with operation(project_ref(ws.project)):
        window = resolve_pending_preview(ws.project, edit_id, pad_sec=pad_sec)
        wav = share_pending_preview_wav(token, edit_id=edit_id, mode=kind, pad_sec=pad_sec)
        span = share_pending_preview_span(
            token, edit_id=edit_id, mode=kind, pad_sec=pad_sec, wav=wav
        )
        out: _sr.SharePendingPreviewInfo = {
            "audio_path": preview_urls.audio_url(token, edit_id, kind, pad_sec),
            "edit_id": edit_id,
            "mode": kind,
            "pad_sec": pad_sec,
            "play_start": window.play_start,
            "play_end": window.play_end,
            "start_sec": round(span.start_sec, 3),
            "end_sec": round(span.end_sec, 3),
            "timeline_start": window.timeline_start,
            "timeline_end": window.timeline_end,
            "suggest_reason": window.suggest_reason,
            "note": (
                "Stream via the share HTTP URLs (or relay public origin). "
                "Remote MCP does not play audio on the host machine."
            ),
        }
        if visual:
            share_pending_preview_image(
                token, edit_id=edit_id, mode=kind, kind="wave", pad_sec=pad_sec
            )
            share_pending_preview_image(
                token, edit_id=edit_id, mode=kind, kind="spec", pad_sec=pad_sec
            )
            out["wave_path"] = preview_urls.image_url(token, edit_id, kind, "wave", pad_sec)
            out["spec_path"] = preview_urls.image_url(token, edit_id, kind, "spec", pad_sec)
        return out


def _audition_context_image_url(
    token: str,
    start: float,
    end: float,
    track_id: str,
    kind: str,
) -> str:
    from urllib.parse import urlencode

    qs = urlencode(
        {
            "start": start,
            "end": end,
            "track_id": track_id,
            "kind": kind,
        }
    )
    return f"/api/review/{token}/daw/audition-context-image?{qs}"


def share_audition_context_cached(
    token: str,
    *,
    start: float,
    end: float,
) -> bool:
    """True when diagnostic PNGs for the window already exist."""
    _, ws = _require_pending_preview_caps(token)
    from podcast_mcp.util.tracks import dialogue_track_ids

    return all(
        window_image_path(ws, tid, start, end, kind).is_file()
        for tid in dialogue_track_ids(ws.project)
        for kind in _AUDITION_IMAGE_KINDS
    )


def share_audition_context_image_cached(
    token: str,
    *,
    start: float,
    end: float,
    track_id: str,
    kind: str = "wave",
) -> Path | None:
    image_kind = (kind or "wave").strip().lower()
    if image_kind not in _AUDITION_IMAGE_KINDS:
        raise CodedValueError("kind must be wave or spec", code="invalid_image_kind")
    _, ws = _require_pending_preview_caps(token)
    if ws.project.track_by_id(track_id) is None:
        return None
    dest = window_image_path(ws, track_id, start, end, image_kind)
    return dest if dest.is_file() else None


def _guest_prosody(prosody: Mapping[str, Any]) -> Mapping[str, Any]:
    """Guest-safe prosody window: allowlisted fields only (no host rerun hint, no exception text)."""
    out = {k: v for k, v in prosody.items() if k in _GUEST_PROSODY_KEYS}
    segments = out.get("segments")
    if isinstance(segments, list):
        out["segments"] = [
            {k: v for k, v in seg.items() if k in _GUEST_PROSODY_SEGMENT_KEYS}
            for seg in segments
            if isinstance(seg, dict)
        ]
    if prosody.get("status") == "unavailable":
        out["error"] = _GUEST_PROSODY_ERROR
    return out


def _guest_tracks(tracks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for track in tracks:
        row = {k: v for k, v in track.items() if k != "acoustics"}
        if isinstance(row.get("prosody"), dict):
            row["prosody"] = _guest_prosody(row["prosody"])
        out.append(row)
    return out


def share_audition_context_info(
    token: str,
    *,
    start: float,
    end: float,
    visual: bool = True,
) -> Mapping[str, Any]:
    """Guest-safe windowed hear context: captions + relative PNG URLs."""
    from podcast_mcp.edits.audition_context import build_audition_context
    from podcast_mcp.services.pipeline import prosody_params_for
    from podcast_mcp.util.tracks import dialogue_track_ids

    row, ws = _require_pending_preview_caps(token)
    with operation(project_ref(ws.project)):
        shown = guest_scope.guest_visible_project(ws.project)
        if not edit_commands_allowed(row.get("capabilities")):
            shown = LaneRecordings(heard_project(shown)).heard_only()
        ctx = build_audition_context(
            shown,
            start,
            end,
            detail="summary",
            prosody_params=prosody_params_for(ws.path),
            defaults=ws.effective_config(),
        )
        out: dict[str, Any] = {
            "timeline_start": ctx.get("timeline_start"),
            "timeline_end": ctx.get("timeline_end"),
            "mid_sec": ctx.get("mid_sec"),
            "detail": "visual" if visual else ctx.get("detail"),
            "tracks": _guest_tracks(ctx.get("tracks") or []),
            "clip_skew": ctx.get("clip_skew"),
            "comments": ctx.get("comments"),
            "edits": ctx.get("edits"),
            "render_status": ctx.get("render_status"),
            "warnings": ctx.get("warnings") or [],
            "summary": ctx.get("summary"),
            "prosody_notes": ctx.get("prosody_notes") or [],
            "note": (
                "Stream PNGs via the share HTTP URLs (or relay public origin). "
                "Remote MCP does not play audio on the host machine."
            ),
        }
        if not visual:
            return out
        visuals_out: list[dict[str, Any]] = []
        for tid in dialogue_track_ids(ws.project):
            entry: dict[str, Any] = {"track_id": tid}
            try:
                share_audition_context_image(token, start=start, end=end, track_id=tid, kind="wave")
                share_audition_context_image(token, start=start, end=end, track_id=tid, kind="spec")
                entry["wave_path"] = _audition_context_image_url(token, start, end, tid, "wave")
                entry["spec_path"] = _audition_context_image_url(token, start, end, tid, "spec")
            except Exception:
                log.debug(
                    "Share audition context visual generation failed for %s",
                    tid,
                    exc_info=True,
                )
                entry["error"] = _GUEST_VISUAL_ERROR
            visuals_out.append(entry)
        out["visuals"] = visuals_out
        return out


def share_audition_context_image(
    token: str,
    *,
    start: float,
    end: float,
    track_id: str,
    kind: str = "wave",
) -> Path:
    """Waveform or spectrogram PNG of what plays in a timeline window (``play`` + ``view``)."""
    image_kind = (kind or "wave").strip().lower()
    if image_kind not in _AUDITION_IMAGE_KINDS:
        raise CodedValueError("kind must be wave or spec", code="invalid_image_kind")
    _, ws = _require_pending_preview_caps(token)
    with operation(project_ref(ws.project)):
        if track_id not in {t.id for t in ws.project.tracks}:
            raise CodedKeyError("track not found", code="track_not_found")
        return render_window_image(ws, track_id, start, end, image_kind)


def share_audio_path(token: str) -> Path:
    row, ws = open_share_workspace(token)
    if not has_capability(row.get("capabilities"), CAP_PLAY):
        raise CodedPermissionError(
            "share does not allow playback", code="share_capability_required"
        )
    return shared_review_audio_path(row, ws, str(row["review_version_id"]))


def resolve_share_audio_redirect(token: str) -> str | None:
    """Ensure object storage upload (lazy) and return a presigned URL when available."""
    from podcast_mcp.services.media import (
        presigned_review_audio_url,
    )

    row, ws = open_share_workspace(token)
    if not has_capability(row.get("capabilities"), CAP_PLAY):
        raise CodedPermissionError(
            "share does not allow playback", code="share_capability_required"
        )
    if not keeps_pinned_mix(row):
        return None
    with operation(project_ref(ws.project)):
        vid = str(row["review_version_id"])
        try:
            upload_review_version_to_object_store(ws, vid)
        except Exception:
            log.warning(
                "Lazy object storage upload failed for review version %s",
                vid,
                exc_info=True,
            )
        return presigned_review_audio_url(
            ws.project,
            vid,
            expires_at=row.get("expires_at"),
        )


_CLIENT_POST_ID_RE = re.compile(r"[0-9a-f]{32}")


def guest_post_id(row: Mapping[str, Any], value: str | None) -> str | None:
    """Scope a guest's retry key to this share so it can never name another comment.

    A raw client id would let a guest repeat a host comment's id under the host's name
    and read that comment back through the same-author repeat check.
    """
    if value is None:
        return None
    if not _CLIENT_POST_ID_RE.fullmatch(value):
        raise CodedValueError(
            "comment_id and reply_id must be 32 lowercase hex characters",
            code="invalid_argument",
        )
    return f"g-{row['id']}-{value}"


def share_add_comment(
    token: str,
    *,
    body: str,
    author: str,
    timeline_start: float,
    timeline_end: float | None = None,
    timeline_spans: list[dict[str, float]] | None = None,
    edit_decision_id: str | None = None,
    track_ids: list[str] | None = None,
    comment_id: str | None = None,
) -> Mapping[str, Any]:
    row, ws = open_share_workspace(token)
    authorize_document_command(row.get("capabilities") or [], "AddComment")
    if edit_decision_id is not None:
        guest_scope.refuse_unseen_edit(ws.project, edit_decision_id)
    stored_id = guest_post_id(row, comment_id)
    who = guest_display_name(author)
    frozen_snap = _sp.snapshot_for_share(row, ws)
    heard = guest_scope.heard_view(frozen_snap)
    if heard is not None:
        track_ids = guest_scope.without_removed_tracks(ws.project, track_ids or [], heard)
    posted = submit_guest_comment_command(
        ws,
        row,
        "AddComment",
        {
            "body": body,
            "author": who,
            "timeline_start": timeline_start,
            "timeline_end": timeline_end,
            "timeline_spans": timeline_spans,
            "edit_decision_id": edit_decision_id,
            "track_ids": track_ids,
        },
        trusted_context=TrustedCommandContext(
            comment_id=stored_id,
            review_version_id=row["review_version_id"],
            guest_post=GuestPost(receipt=stored_id is not None, heard=heard),
        ),
        author=who,
    )
    out = guest_scope.posted_comment(ws.project, posted, heard)
    if frozen_snap is not None:
        return sanitize_frozen_comment(out, served_version_id(row, ws))
    return out


def share_add_reply(
    token: str,
    comment_id: str,
    *,
    body: str,
    author: str,
    reply_id: str | None = None,
) -> Mapping[str, Any]:
    row, ws = open_share_workspace(token)
    authorize_document_command(row.get("capabilities") or [], "AddReply")
    if comment_id.startswith("g-") and _CLIENT_POST_ID_RE.fullmatch(comment_id[2:]):
        comment_id = f"g-{row['id']}-{comment_id[2:]}"
    stored_id = guest_post_id(row, reply_id)
    who = guest_display_name(author)
    heard = guest_scope.heard_view(_sp.snapshot_for_share(row, ws))
    posted = submit_guest_comment_command(
        ws,
        row,
        "AddReply",
        {
            "comment_id": comment_id,
            "body": body,
            "author": who,
        },
        trusted_context=TrustedCommandContext(
            reply_id=stored_id,
            guest_post=GuestPost(receipt=stored_id is not None, heard=heard),
        ),
        author=who,
    )
    return guest_scope.posted_reply(ws.project, posted, heard)


def share_set_action_done(
    token: str,
    comment_id: str,
    action_id: str,
    *,
    done: bool = True,
    by: str = "guest",
) -> Mapping[str, Any]:
    """Toggle a comment action item (requires ``action`` capability)."""
    row, ws = open_share_workspace(token)
    authorize_document_command(row.get("capabilities") or [], "SetActionDone")
    who = guest_display_name(by)
    return submit_guest_comment_command(
        ws,
        row,
        "SetActionDone",
        {
            "comment_id": comment_id,
            "action_id": action_id,
            "done": done,
            "by": who,
        },
        author=who,
    )


def share_allows_mcp(token: str) -> bool:
    row = lookup_share(token, kind=SHARE_KIND_REVIEW)
    return has_capability(row.get("capabilities"), "mcp")
