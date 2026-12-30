"""Deliver Listen link pin model: current-export check, lazy mastered publish/reuse, update & undo."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from typing_extensions import TypedDict

from podcast_mcp.export.render_record import (
    ExportRenderEvidence,
    StaleExportError,
    inspect_export_currency,
    require_current_export,
)
from podcast_mcp.models import EpisodeProject, load_project
from podcast_mcp.models.review_mix import ReviewMixVersion
from podcast_mcp.project.history.rollback import RollbackOutcome
from podcast_mcp.project.store import drop_orphaned_history
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.assistant_link import hide_person_link
from podcast_mcp.services.collaboration.frozen_view import (
    UNAVAILABLE_CODE,
    build_timeline_snapshot,
    only_verified_spans,
    verified_premix_stamp,
)
from podcast_mcp.services.collaboration.review_shares import (
    create_listen_share,
    list_shares,
    update_listen_sidecar_version,
)
from podcast_mcp.services.collaboration.review_versions import (
    DirectoryIdentity,
    MediaIdentity,
    TimelineSnapshot,
    attach_version,
    clean_created_version,
    discard_created_version,
    open_nofollow_dir,
    promote_staged_version,
    read_review_timeline_snapshot,
    stage_version,
    sweep_stale_quarantines,
    version_audio_path,
    version_timeline_snapshot,
)
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.collaboration.share_registry import (
    get_share_registry,
    share_is_usable,
)
from podcast_mcp.services.collaboration.share_registry_listen import (
    ListenConflictsError,
    NotListenLinkError,
)
from podcast_mcp.services.collaboration.share_results import PresentedShare, ShareRegistryRow
from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation
from podcast_mcp.util.coded_error import CodedFileNotFoundError, CodedKeyError, CodedValueError
from podcast_mcp.util.fingerprint import FileStamp
from podcast_mcp.util.project_state import project_commit_lock, project_state_lock
from podcast_mcp.util.workspace_admission import operation, project_ref

log = logging.getLogger(__name__)


class ListenUpdateOutcome(TypedDict):
    share: PresentedShare
    previous_version_id: str
    review_version_id: str
    restorable_until: str | None
    changed: bool


class ListenUndoOutcome(TypedDict):
    restored: bool
    token: str
    review_version_id: str
    share: PresentedShare


def version_matches_export(version: ReviewMixVersion, evidence: ExportRenderEvidence) -> bool:
    """Whether *version* matches *evidence*'s ``mastered.wav`` digest and edit head."""
    return (
        version.sha256 == evidence.mastered_sha256 and version.edit_head_id == evidence.edit_head_id
    )


def has_version_audio(project: EpisodeProject, version_id: str) -> bool:
    """Whether the frozen mix.wav is on disk; a path escaping artifacts/review/ still raises."""
    try:
        version_audio_path(project, version_id)
    except CodedFileNotFoundError:
        return False
    return True


def find_reusable_listen_version(
    project: EpisodeProject, evidence: ExportRenderEvidence
) -> ReviewMixVersion | None:
    """Newest version matching *evidence* with readable audio and a valid ``timeline.json``."""
    for version in reversed(project.review.versions):
        if not version_matches_export(version, evidence):
            continue
        if not has_version_audio(project, version.id):
            continue
        if version_timeline_snapshot(project, version.id) is None:
            continue
        return version
    return None


def listen_link_is_older(project: EpisodeProject, version_id: str) -> bool:
    """True when *project* holds a newer current export that *version_id* does not yet play."""
    currency = inspect_export_currency(project)
    if currency.status != "current" or currency.evidence is None:
        return False
    for version in project.review.versions:
        if version.id == version_id:
            return not version_matches_export(version, currency.evidence)
    return True


def _build_locked_timeline_snapshot(
    ws: ProjectWorkspace, staged: FileStamp | None
) -> TimelineSnapshot:
    from podcast_mcp.services.document import HistoryListResult
    from podcast_mcp.services.document_sync import dump_projection_in_place

    no_history = HistoryListResult(
        cursor=0,
        head_id="",
        can_undo=False,
        can_redo=False,
        entries=[],
        groups=[],
        snapshots=[],
    )
    dumped = dump_projection_in_place(ws, projection="full", audience="guest", history=no_history)
    return only_verified_spans(build_timeline_snapshot(dumped, ws.project), ws, staged)


def _write_and_verify_stage_snapshot(stage_dir: Path, snapshot: TimelineSnapshot) -> None:
    from podcast_mcp.services.collaboration.review_versions import (
        TIMELINE_SNAPSHOT_NAME,
        _write_timeline_snapshot,
    )

    dir_fd = open_nofollow_dir(stage_dir)
    try:
        _write_timeline_snapshot(dir_fd, snapshot)
    finally:
        import os

        os.close(dir_fd)
    if (
        not (stage_dir / TIMELINE_SNAPSHOT_NAME).is_file()
        or read_review_timeline_snapshot(stage_dir) is None
    ):
        raise CodedValueError(
            "This export's timeline is too large or unreadable to publish a listen link.",
            code=UNAVAILABLE_CODE,
        )


def _clean_uncommitted(
    ws: ProjectWorkspace, version_id: str, created_dir: Path, identity: DirectoryIdentity
) -> None:
    try:
        persisted = load_project(ws.path)
        drop_orphaned_history(persisted)
        ws.project = persisted
        if any(v.id == version_id for v in persisted.review.versions):
            return
        clean_created_version(created_dir, identity)
    except BaseException:
        log.warning("Could not clean uncommitted listen version %s", created_dir, exc_info=True)


def _live_listen_row(project: EpisodeProject) -> ShareRegistryRow | None:
    """Newest live, usable tracked Deliver Listen row from the registry."""
    workspace = str(project.workspace_path().resolve())
    rows = [
        row
        for row in get_share_registry().list_active_for_workspace(workspace)
        if row.get("deliver_listen") and share_is_usable(row)
    ]
    if not rows:
        return None
    rows.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
    return rows[0]


def _present_listen_row(
    ws: ProjectWorkspace,
    row: Mapping[str, Any],
    *,
    public_base_url: str | None,
    version_label: str | None = None,
) -> PresentedShare:
    from podcast_mcp.services.collaboration.review_versions import list_versions
    from podcast_mcp.services.collaboration.share import ShareService
    from podcast_mcp.services.collaboration.share_present import present_share

    service = ShareService(ws)
    vid = str(row.get("review_version_id") or "")
    label = version_label
    if label is None:
        label = next((v.label for v in list_versions(ws.project) if v.id == vid), None)
    older = listen_link_is_older(ws.project, vid)
    presented = present_share(
        row,
        public_base_url=public_base_url,
        version_label=label,
        older=older,
    )
    warnings = [*service._object_store_warnings(row, public_base_url), *service._online_warnings()]
    if warnings:
        presented["warnings"] = warnings
    return presented


def _live_listen_version(
    persisted: EpisodeProject,
    existing_listen_fn: Callable[[EpisodeProject], ShareRegistryRow | None] | None,
    on_existing_listen: Callable[[ShareRegistryRow], None] | None,
    fallback: ReviewMixVersion | None = None,
) -> ReviewMixVersion | None:
    if existing_listen_fn is None or (live := existing_listen_fn(persisted)) is None:
        return None
    if on_existing_listen is not None:
        on_existing_listen(live)
    for ver in persisted.review.versions:
        if ver.id == live["review_version_id"]:
            return ver
    return persisted.review.versions[-1] if fallback is None else fallback


def _commit_staged_listen_version(
    ws: ProjectWorkspace,
    *,
    ver: ReviewMixVersion,
    recorded: tuple[Path, DirectoryIdentity],
    media_identity: MediaIdentity,
    current: ExportRenderEvidence,
    staged: FileStamp | None,
    handle_failure: Callable[[RollbackOutcome], None],
    on_committed: Callable[[Path], None],
) -> ReviewMixVersion:
    snapshot = _build_locked_timeline_snapshot(ws, staged)
    _write_and_verify_stage_snapshot(recorded[0], snapshot)
    stamped = ver.model_copy(
        update={"label": current.finished_at, "edit_head_id": current.edit_head_id}
    )
    try:
        public = promote_staged_version(
            recorded[0], recorded[1], stamped.id, expected_media=media_identity
        )
    except BaseException:
        discard_created_version(recorded[0], recorded[1])
        discard_created_version(recorded[0].with_name(stamped.id), recorded[1])
        raise
    on_committed(public)

    def mutate(p: EpisodeProject) -> ReviewMixVersion:
        attach_version(p, stamped, set_active=False)
        return stamped

    committed = submit_system_mutation(
        ws,
        "publish listen version",
        mutate,
        mode="mutate",
        client_id="system:review",
        projection="full",
        history=SystemHistorySpec(
            before="before publish listen version",
            after="after publish listen version",
            on_failure=handle_failure,
        ),
    )
    ws.reload()
    return committed


def get_or_publish_listen_version(
    ws: ProjectWorkspace,
    *,
    expected: ExportRenderEvidence,
    running: bool | None = None,
    existing_listen_fn: Callable[[EpisodeProject], ShareRegistryRow | None] | None = None,
    on_existing_listen: Callable[[ShareRegistryRow], None] | None = None,
    on_version_ready: Callable[[EpisodeProject, ReviewMixVersion], None] | None = None,
) -> ReviewMixVersion:
    """Return an existing mastered version for *expected* or lazily stage & publish one under lock.

    ``require_current_export`` runs both before staging and inside ``project_commit_lock``, and the
    timeline snapshot is captured inside the lock hold so frozen audio and timeline cannot diverge.
    """
    with operation(project_ref(ws.project)):
        ws.reload()
        project = ws.project
        sweep_stale_quarantines(project)

        with project_commit_lock(project):
            persisted = load_project(ws.path)
            drop_orphaned_history(persisted)
            ws.project = persisted
            if (
                live_ver := _live_listen_version(persisted, existing_listen_fn, on_existing_listen)
            ) is not None:
                return live_ver
            current = require_current_export(persisted, running=running)
            if existing := find_reusable_listen_version(persisted, current):
                if on_version_ready is not None:
                    on_version_ready(persisted, existing)
                return existing

        defaults = ws.effective_config()
        created: tuple[Path, DirectoryIdentity] | None = None
        media_identity: MediaIdentity | None = None
        public: Path | None = None
        failure_outcome_received = False

        def remember_media(path: Path, identity: DirectoryIdentity) -> None:
            nonlocal created
            created = (path, identity)

        def remember_ready(identity: MediaIdentity) -> None:
            nonlocal media_identity
            media_identity = identity

        def remember_public(path: Path) -> None:
            nonlocal public
            public = path

        with project_state_lock(project):
            staged = verified_premix_stamp(ws)
            ver = stage_version(
                project,
                label=expected.finished_at,
                prefer="mastered",
                on_media_created=remember_media,
                on_media_ready=remember_ready,
                defaults=defaults,
                timeline_snapshot=None,
            )
            recorded = created
            assert recorded is not None
            assert media_identity is not None

            def handle_failure(outcome: RollbackOutcome) -> None:
                nonlocal failure_outcome_received
                failure_outcome_received = True
                if outcome is RollbackOutcome.RESTORED and public is not None:
                    _clean_uncommitted(ws, ver.id, public, recorded[1])

            try:
                with project_commit_lock(project):
                    persisted = load_project(ws.path)
                    drop_orphaned_history(persisted)
                    ws.project = persisted
                    if (
                        live_ver := _live_listen_version(
                            persisted, existing_listen_fn, on_existing_listen, ver
                        )
                    ) is not None:
                        discard_created_version(recorded[0], recorded[1])
                        return live_ver
                    current = require_current_export(persisted, running=running)
                    if ver.sha256 != current.mastered_sha256:
                        raise StaleExportError(
                            "The export needs redoing. Export again, then make the link."
                        )
                    if winner := find_reusable_listen_version(persisted, current):
                        discard_created_version(recorded[0], recorded[1])
                        if on_version_ready is not None:
                            on_version_ready(persisted, winner)
                        return winner
                    committed = _commit_staged_listen_version(
                        ws,
                        ver=ver,
                        recorded=recorded,
                        media_identity=media_identity,
                        current=current,
                        staged=staged,
                        handle_failure=handle_failure,
                        on_committed=remember_public,
                    )
                    if on_version_ready is not None:
                        on_version_ready(ws.project, committed)
                    return committed
            except BaseException:
                if not failure_outcome_received:
                    if public is None:
                        discard_created_version(recorded[0], recorded[1])
                    else:
                        log.warning(
                            "Keeping listen version media without rollback outcome: %s", public
                        )
                raise


def _ensure_listen_snapshot_readable(project: EpisodeProject, version_id: str) -> None:
    if not version_audio_path(project, version_id).is_file():
        raise CodedValueError("This published version isn't available.", code=UNAVAILABLE_CODE)
    if version_timeline_snapshot(project, version_id) is None:
        raise CodedValueError("This published version isn't available.", code=UNAVAILABLE_CODE)


def upload_listen_media(
    ws: ProjectWorkspace,
    row: dict[str, Any] | object,
    review_version_id: str,
    *,
    prepare: bool = False,
) -> None:
    """Best-effort object-store upload of frozen version + proxy media.

    A guest who is served the published version plays that alone, so its link gets no proxies.
    With no object storage nothing is encoded here: *prepare* starts it in the background, for a
    Studio that stays open, and otherwise the guest's page does it.
    """
    from podcast_mcp.services.collaboration.frozen_view import frozen_snapshot_for
    from podcast_mcp.services.collaboration.share_capabilities import CAP_VIEW, has_capability
    from podcast_mcp.services.media import upload_review_version_to_object_store

    try:
        upload_review_version_to_object_store(ws, review_version_id)
    except Exception:
        log.warning(
            "object storage upload failed for %s; guests stream locally",
            review_version_id,
            exc_info=True,
        )
    if isinstance(row, dict) and has_capability(row.get("capabilities"), CAP_VIEW):
        try:
            from podcast_mcp.services.media import (
                ensure_and_upload_all_proxies,
                has_object_store,
                prepare_guest_manifest,
            )

            if frozen_snapshot_for({**row, "review_version_id": review_version_id}, ws):
                return
            if has_object_store():
                ensure_and_upload_all_proxies(ws)
            elif prepare:
                prepare_guest_manifest(ws.path, ws.project)
        except Exception:
            log.warning(
                "Proxy upload failed for share; guests fetch from this computer", exc_info=True
            )


def object_store_warnings_for_share(
    ws: ProjectWorkspace,
    row: dict[str, Any] | object,
    public_base_url: str | None,
    served_version_id: str,
) -> list[dict[str, Any]]:
    """Warn when a live review link's proxy chunks are blocked by bucket CORS."""
    from podcast_mcp.services.collaboration.share_capabilities import CAP_VIEW, has_capability

    if not isinstance(row, dict) or not has_capability(row.get("capabilities"), CAP_VIEW):
        return []
    try:
        from podcast_mcp.services.collaboration.frozen_view import frozen_snapshot_for
        from podcast_mcp.services.collaboration.share_page import share_public_origin
        from podcast_mcp.services.media import (
            cached_guest_cors,
            cors_blocked_message,
            cors_rule,
            has_object_store,
            presigned_proxy_urls,
        )
        from podcast_mcp.util.tracks import dialogue_track_ids

        if not has_object_store():
            return []
        ws.reload()
        served_row = {**row, "review_version_id": served_version_id}
        if frozen_snapshot_for(served_row, ws) is not None:
            return []
        origin = share_public_origin(public_base_url)
        for tid in dialogue_track_ids(ws.project):
            urls = presigned_proxy_urls(ws.project, tid, expires_at=row.get("expires_at"))
            if not urls:
                continue
            probe = cached_guest_cors(urls[0], origin)
            if not probe.blocked:
                return []
            return [
                {
                    "code": "object_store_cors",
                    "message": cors_blocked_message(origin),
                    "origin": origin,
                    "rule": cors_rule(origin),
                }
            ]
    except Exception:
        log.debug("object-store CORS check failed; skipping warning", exc_info=True)
    return []


def present_share_rows(
    ws: ProjectWorkspace,
    *,
    public_base_url: str | None,
    tracked: bool | None,
    older: bool | None,
    invite_closed: Any,
    served_version_id: Any,
    rows: Sequence[Mapping[str, Any]] | None = None,
) -> list[PresentedShare]:
    from podcast_mcp.services.collaboration.review_versions import list_versions
    from podcast_mcp.services.collaboration.share_capabilities import is_recovery_record_role
    from podcast_mcp.services.collaboration.share_present import present_share
    from podcast_mcp.services.collaboration.share_registry import (
        SHARE_KIND_RECORD,
        SHARE_KIND_REVIEW,
    )

    labels = {v.id: v.label for v in list_versions(ws.project)}
    presented: list[PresentedShare] = []
    source_rows = list_shares(ws.project) if rows is None else rows
    for row in source_rows:
        if not row.get("token"):
            continue
        kind = str(row.get("kind") or SHARE_KIND_REVIEW)
        if kind == SHARE_KIND_RECORD and is_recovery_record_role(row.get("role")):
            continue
        is_tracked = kind == SHARE_KIND_REVIEW and bool(row.get("deliver_listen"))
        if tracked is not None and is_tracked != tracked:
            continue
        served_id = served_version_id(row) if kind == SHARE_KIND_REVIEW else ""
        is_older = listen_link_is_older(ws.project, served_id) if is_tracked else False
        if older is not None and is_older != older:
            continue
        label = labels.get(served_id) if kind == SHARE_KIND_REVIEW else None
        presented.append(
            present_share(
                row,
                public_base_url=public_base_url,
                version_label=label,
                invite_closed=(invite_closed(row) if kind == SHARE_KIND_RECORD else None),
                older=is_older,
            )
        )
    return presented


def tracked_listen_tokens(project: EpisodeProject) -> list[str]:
    """Tokens of every live tracked Deliver Listen link for *project*."""
    workspace = str(project.workspace_path().resolve())
    return [
        str(row["token"])
        for row in get_share_registry().list_active_for_workspace(workspace)
        if row.get("deliver_listen") and share_is_usable(row)
    ]


def tracked_revoke_tokens(
    project: EpisodeProject,
    token: str,
    rows: Sequence[Mapping[str, Any]] | object,
) -> list[str]:
    """Return *token* plus any sibling live tracked Listen links when *token* is tracked."""
    is_tracked = any(
        isinstance(r, Mapping) and r.get("token") == token and r.get("deliver_listen")
        for r in (rows if isinstance(rows, (list, tuple)) else ())
    )
    if not is_tracked:
        return [token]
    return [token, *(t for t in tracked_listen_tokens(project) if t != token)]


def revoke_tracked_group(
    project: EpisodeProject,
    token: str,
    rows: Sequence[Mapping[str, Any]] | object,
    *,
    revoke_fn: Callable[[EpisodeProject, str], bool] | None = None,
) -> bool:
    """Revoke *token* and, when tracked, any sibling live Listen links."""
    from podcast_mcp.services.collaboration.review_shares import revoke_share

    do_revoke = revoke_share if revoke_fn is None else revoke_fn
    tokens = tracked_revoke_tokens(project, token, rows)
    if not do_revoke(project, token):
        return False
    for sibling in tokens[1:]:
        do_revoke(project, sibling)
    return True


def validate_listen_create_options(
    *,
    role: str | None = None,
    version_id: str | None = None,
    pin: bool = False,
    with_mcp: bool = False,
    mcp_profile: str = "full",
    invite_emails: Any = None,
    general_access: str = "link",
    require_sign_in: bool = False,
    expires_at: str | None = None,
) -> None:
    """Refuse listen-link creation when review-share-only options are combined."""
    has_invites = (
        bool([e.strip() for e in invite_emails.split(",") if e.strip()])
        if isinstance(invite_emails, str)
        else bool(invite_emails)
    )
    if (
        (role is not None and role.strip().lower() != "")
        or bool(version_id)
        or pin
        or with_mcp
        or (mcp_profile or "full").strip().lower() != "full"
        or has_invites
        or (general_access or "link").strip().lower() != "link"
        or require_sign_in
        or bool(expires_at)
    ):
        raise ListenConflictsError(
            "Listen links are always Anyone with the link (Viewer) pinned to the latest export; omit role, version, pin, MCP, invites, and access options."
        )


def create_listen_link(
    ws: ProjectWorkspace,
    *,
    public_base_url: str | None = None,
    expires_at: str | None = None,
    general_access: str = "link",
    require_sign_in: bool = False,
    export_running: bool | None = None,
) -> PresentedShare:
    """Get or create the episode's tracked Deliver Listen link from a verified current export."""
    from podcast_mcp.services.collaboration.share import ShareService
    from podcast_mcp.services.share_auth import normalize_general_access
    from podcast_mcp.util.share_accounts import require_share_accounts_for_restricted

    service = ShareService(ws)
    service.sweep_pending()
    ga = normalize_general_access(general_access)
    require_share_accounts_for_restricted(general_access=ga, require_sign_in=require_sign_in)

    def existing(row: ShareRegistryRow) -> PresentedShare:
        presented = _present_listen_row(ws, row, public_base_url=public_base_url)
        return hide_person_link(presented)

    if (live := _live_listen_row(ws.project)) is not None:
        return existing(live)

    evidence = require_current_export(ws.project, running=export_running)
    caps = capabilities_for_role("viewer", with_mcp=False)
    existing_winner: ShareRegistryRow | None = None
    claimed_row: ShareRegistryRow | None = None

    def remember_existing(row: ShareRegistryRow) -> None:
        nonlocal existing_winner
        existing_winner = row

    def claim_locked(project: EpisodeProject, ver: ReviewMixVersion) -> None:
        nonlocal claimed_row
        claimed_row = create_listen_share(
            project,
            review_version_id=ver.id,
            capabilities=caps,
            expires_at=expires_at,
            general_access=ga,
            require_sign_in=require_sign_in,
        )

    ver = get_or_publish_listen_version(
        ws,
        expected=evidence,
        running=export_running,
        existing_listen_fn=_live_listen_row,
        on_existing_listen=remember_existing,
        on_version_ready=claim_locked,
    )
    if existing_winner is not None:
        return existing(existing_winner)
    assert claimed_row is not None
    service._upload_listen_media(claimed_row, ver.id)
    return _present_listen_row(
        ws, claimed_row, public_base_url=public_base_url, version_label=ver.label
    )


def update_listen_link(
    ws: ProjectWorkspace,
    token: str,
    *,
    version_id: str | None = None,
    restorable_for: float = 10.0,
    public_base_url: str | None = None,
    export_running: bool | None = None,
    now: datetime | None = None,
) -> ListenUpdateOutcome:
    """Repin an existing Deliver Listen link to the current export (or *version_id*)."""
    from podcast_mcp.services.collaboration.share import ShareService
    from podcast_mcp.services.collaboration.share_pending import clamp_window, workspace_key
    from podcast_mcp.services.collaboration.share_present import present_share

    service = ShareService(ws)
    service.sweep_pending(now=now)
    key = workspace_key(ws)
    active = get_share_registry().get_active(token)
    if active is None or active["project_workspace"] != key:
        raise CodedKeyError("share not found", code="share_not_found")
    if not active.get("deliver_listen"):
        raise NotListenLinkError("Only a Deliver listen link can be updated to a new export.")

    if version_id:
        ws.reload()
        ver = next((v for v in ws.project.review.versions if v.id == version_id), None)
        if ver is None:
            raise CodedValueError("This published version isn't available.", code=UNAVAILABLE_CODE)
    else:
        evidence = require_current_export(ws.project, running=export_running)
        ver = get_or_publish_listen_version(ws, expected=evidence, running=export_running)
    _ensure_listen_snapshot_readable(ws.project, ver.id)

    outcome = get_share_registry().repin_active_share(
        token,
        project_workspace=key,
        new_version_id=ver.id,
        window=timedelta(seconds=clamp_window(restorable_for))
        if restorable_for > 0
        else timedelta(0),
        now=now,
    )
    if active.get("id"):
        update_listen_sidecar_version(ws.project.workspace_path(), str(active["id"]), ver.id)
    service._upload_listen_media(active, ver.id)
    updated_row = {**active, "review_version_id": ver.id, "deliver_listen": True}
    presented = present_share(
        updated_row,
        public_base_url=public_base_url,
        version_label=ver.label,
        older=listen_link_is_older(ws.project, ver.id),
    )
    return {
        "share": presented,
        "previous_version_id": outcome["previous_version_id"],
        "review_version_id": ver.id,
        "restorable_until": outcome["restorable_until"],
        "changed": outcome["changed"],
    }


def undo_listen_link_update(
    ws: ProjectWorkspace,
    token: str,
    *,
    public_base_url: str | None = None,
    now: datetime | None = None,
) -> ListenUndoOutcome:
    """Compare-and-set undo of the latest ``update_listen_link`` within its Undo window."""
    from podcast_mcp.services.collaboration.share import ShareService
    from podcast_mcp.services.collaboration.share_pending import workspace_key
    from podcast_mcp.services.collaboration.share_present import present_share

    service = ShareService(ws)
    key = workspace_key(ws)
    try:
        restored_vid, _ = get_share_registry().undo_repin(token, project_workspace=key, now=now)
        ws.reload()
        active = get_share_registry().get_active(token)
        if active is not None and active.get("id"):
            update_listen_sidecar_version(
                ws.project.workspace_path(), str(active["id"]), restored_vid
            )
    finally:
        service.sweep_pending(now=now)
    labels = {v.id: v.label for v in ws.project.review.versions}
    row = active or {"token": token, "review_version_id": restored_vid, "deliver_listen": True}
    presented = present_share(
        row,
        public_base_url=public_base_url,
        version_label=labels.get(restored_vid),
        older=listen_link_is_older(ws.project, restored_vid),
    )
    return {
        "restored": True,
        "token": token,
        "review_version_id": restored_vid,
        "share": presented,
    }
