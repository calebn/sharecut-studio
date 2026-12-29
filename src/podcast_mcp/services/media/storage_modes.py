"""Read and change where a project's media lives: ``podcast storage`` and the storage MCP tools.

Local and bring-your-own targets only. Hosted storage needs the online account, which does not
exist yet, and Vault needs video support; both are refused on set. What the project asks for is
written to ``storage``; what it gets (``effective_mode``) is computed and never written back.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from typing_extensions import TypedDict

from podcast_mcp.config.distribution import pinned_lease_keys
from podcast_mcp.config.runtime import ObjectStoreConfig
from podcast_mcp.extensions.features import FEATURE_ONLINE_ACCOUNT
from podcast_mcp.extensions.lease_source import LeaseSource
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.storage import (
    ProjectStorage,
    ProjectStorageMode,
    StorageTarget,
    effective_mode,
    stored_mode,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.bucket_setup import BucketSetupError
from podcast_mcp.services.media.storage_profiles import SECRETS_FILENAME, ByoProfileStore
from podcast_mcp.services.media.storage_record import freed_remotes, held_project
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.entitlement_lease import (
    UNSUPPORTED_WHY,
    CurrentLease,
    LeaseState,
    check_lease,
)

log = logging.getLogger(__name__)

LOCAL, HYBRID, VAULT = ProjectStorageMode


class Ceiling(NamedTuple):
    mode: ProjectStorageMode
    reason: str | None
    warnings: list[str]


def ceiling_for(
    storage: ProjectStorage | None,
    *,
    profiles: ByoProfileStore,
    features: Collection[str],
    lease_source: LeaseSource | None = None,
) -> Ceiling:
    """What this host allows the project, and why it falls short of what the project asks for."""
    if storage is None or storage.mode is LOCAL:
        return Ceiling(VAULT, None, [])
    if storage.target is StorageTarget.BYO:
        name = storage.byo_profile or ""
        problem = profiles.secrets_problem()
        if problem is not None:
            return _as_local(
                "storage_secrets_not_private",
                "storage_secrets_not_private: the bucket key file is readable by other users, "
                f"so this project works as Local here. Run: chmod 600 on {SECRETS_FILENAME} "
                "in the config folder.",
            )
        if profiles.object_store_config(name) is None:
            return _as_local(
                "storage_profile_missing",
                f"The storage profile {name} is not set up on this computer, so this project "
                "works as Local here. Add it with: podcast storage byo add",
            )
        return Ceiling(storage.mode, None, [])
    if FEATURE_ONLINE_ACCOUNT not in features:
        return _as_local(
            "storage_hosted_unavailable",
            "This project asks for hosted storage, which needs a ShareCut account. "
            "It works as Local here.",
        )
    if lease_source is None:
        return _as_local(*_HOSTED_NOT_YET)
    return _as_local(*_hosted_refusal(lease_source, storage.workspace_id))


_HOSTED_NOT_YET = (
    "storage_hosted_unavailable",
    "This project asks for hosted storage, which is not available yet. It works as Local here.",
)

_UNUSABLE_LEASE: dict[LeaseState, tuple[str, str]] = {
    LeaseState.ABSENT: (
        "storage_sign_in_required",
        "This project asks for hosted storage. Nobody is signed in to a ShareCut account here, "
        "so it works as Local.",
    ),
    LeaseState.EXPIRED: (
        "storage_lease_expired",
        "The account sign-in on this computer is out of date, so this project works as Local "
        "here. Connect to the internet and sign in again.",
    ),
    LeaseState.UNKNOWN_KEY: (
        "storage_lease_unknown_key",
        "This version of ShareCut can't verify your account, so this project works as Local "
        "here. Update ShareCut.",
    ),
    LeaseState.INVALID: (
        "storage_lease_invalid",
        "The account details saved on this computer are not valid, so this project works as "
        "Local here. Sign in again.",
    ),
    LeaseState.NO_VERIFIER: (
        "storage_lease_no_verifier",
        "This copy of ShareCut can't verify accounts yet, so this project works as Local here.",
    ),
}


def _hosted_refusal(lease_source: LeaseSource, workspace_id: str | None) -> tuple[str, str]:
    try:
        token = lease_source.token()
    except Exception:
        log.warning("the lease source failed; reading it as signed out", exc_info=True)
        token = None
    if token is not None and not isinstance(token, str):
        log.warning("the lease source returned no string; reading it as signed out")
        token = None
    keys = pinned_lease_keys()
    if token and not keys:
        return _UNUSABLE_LEASE[LeaseState.NO_VERIFIER]
    lease = check_lease(token, keys, now=time.time())
    if not isinstance(lease, CurrentLease):
        return _UNUSABLE_LEASE[lease.state]
    workspace = next((w for w in lease.claims.workspaces if w.id == workspace_id), None)
    if workspace is None:
        return (
            "storage_workspace_not_member",
            "Your account is not a member of this project's workspace, so it works as Local here.",
        )
    if workspace.access == "none" and workspace.why == UNSUPPORTED_WHY:
        return (
            "storage_access_unsupported",
            "This version of ShareCut doesn't know the plan on this project's workspace, so it "
            "works as Local here. Update ShareCut.",
        )
    if workspace.access == "none":
        return (
            "storage_no_access",
            "Your account has no hosted storage in this project's workspace, so it works as "
            "Local here.",
        )
    if workspace.access == "read_only":
        return (
            "storage_read_only",
            "This project's workspace is read-only, so it works as Local here.",
        )
    return _HOSTED_NOT_YET


def _as_local(reason: str, warning: str) -> Ceiling:
    return Ceiling(LOCAL, reason, [warning])


class StorageStatusWire(TypedDict):
    stored_mode: str
    effective_mode: str
    target: str | None
    byo_profile: str | None
    workspace_id: str | None
    warnings: list[str]
    reason: str | None


# Functional form: "from" is a keyword. The stored blocks are Mappings (or None) because the
# service-result ratchet counts bare dict returns.
SetModeResult = TypedDict(
    "SetModeResult",
    {
        "applied": bool,
        "dry_run": bool,
        "changed": bool,
        "from": Mapping[str, Any] | None,
        "to": Mapping[str, Any] | None,
        "from_mode": str,
        "to_mode": str,
    },
)


class ProfileCheckResult(TypedDict):
    name: str
    bucket: str
    reachable: bool
    detail: str


@dataclass(frozen=True)
class StorageStatus:
    stored_mode: str
    effective_mode: str
    target: str | None
    byo_profile: str | None
    workspace_id: str | None
    warnings: list[str] = field(default_factory=list)
    reason: str | None = None

    def wire(self) -> StorageStatusWire:
        return {
            "stored_mode": self.stored_mode,
            "effective_mode": self.effective_mode,
            "target": self.target,
            "byo_profile": self.byo_profile,
            "workspace_id": self.workspace_id,
            "warnings": list(self.warnings),
            "reason": self.reason,
        }


def status_of(
    storage: ProjectStorage | None,
    *,
    profiles: ByoProfileStore,
    features: Collection[str] | None = None,
    lease_source: LeaseSource | None = None,
) -> StorageStatus:
    """With no *features* given, both they and the lease source come from the loaded extensions."""
    if features is None:
        from podcast_mcp.extensions.loader import load_extensions

        registry = load_extensions()
        features, lease_source = registry.feature_ids(), registry.lease_source
    ceiling, reason, warnings = ceiling_for(
        storage, profiles=profiles, features=features, lease_source=lease_source
    )
    return StorageStatus(
        stored_mode=stored_mode(storage).value,
        effective_mode=effective_mode(storage, ceiling=ceiling).value,
        target=None if storage is None else storage.target.value,
        byo_profile=None if storage is None else storage.byo_profile,
        workspace_id=None if storage is None else storage.workspace_id,
        warnings=warnings,
        reason=reason,
    )


class StorageModeError(CodedValueError):
    code = "storage_mode_refused"


def _refusal(code: str, message: str) -> StorageModeError:
    return StorageModeError(message, code=code)


def parse_mode(value: str) -> ProjectStorageMode:
    try:
        return ProjectStorageMode(value)
    except ValueError as exc:
        raise _refusal("storage_mode_invalid", "mode is one of: local, hybrid, vault.") from exc


def parse_target(value: str) -> StorageTarget:
    try:
        return StorageTarget(value)
    except ValueError as exc:
        raise _refusal("storage_mode_invalid", "target is one of: hosted, byo.") from exc


def plan_storage(
    current: ProjectStorage | None,
    mode: ProjectStorageMode,
    *,
    target: StorageTarget = StorageTarget.HOSTED,
    byo_profile: str | None = None,
    profiles: ByoProfileStore,
) -> ProjectStorage | None:
    """The storage block to write for a request, or a refusal. ``None`` is Local."""
    if mode is LOCAL:
        if byo_profile is not None or target is not StorageTarget.HOSTED:
            raise _refusal(
                "storage_local_takes_no_target",
                "Local storage has no target or profile. Leave them out.",
            )
        if current is not None and current.workspace_id is not None:
            raise _refusal(
                "storage_workspace_linked",
                "This project is linked to a hosted workspace; switching it to Local needs "
                "the account service, which is not available yet.",
            )
        return None
    if mode is VAULT:
        raise _refusal(
            "storage_vault_unavailable",
            "Vault storage is not available yet. Use hybrid, or keep this project Local.",
        )
    if target is StorageTarget.HOSTED:
        raise _refusal(
            "storage_hosted_unavailable",
            "Hosted storage needs a ShareCut account and is not available yet. "
            "Use your own bucket: --target byo --profile NAME.",
        )
    if current is not None and current.workspace_id is not None:
        raise _refusal(
            "storage_workspace_linked",
            "This project is linked to a hosted workspace; moving it to your own bucket "
            "would drop that link, and that needs the account service, which is not "
            "available yet.",
        )
    if byo_profile is None:
        raise _refusal("storage_profile_required", "A bring-your-own target needs --profile NAME.")
    if profiles.object_store_config(byo_profile) is None:
        raise _refusal(
            "storage_profile_unknown",
            f"There is no storage profile named {byo_profile} on this computer. "
            "See `podcast storage byo list`, or add one with `podcast storage byo add`.",
        )
    return ProjectStorage(mode=mode, target=StorageTarget.BYO, byo_profile=byo_profile)


def _require_originals_here(project: EpisodeProject, proposed: ProjectStorage | None) -> None:
    freed = freed_remotes(project)
    keeps_bucket = proposed is not None and all(r.profile == proposed.byo_profile for r in freed)
    if freed and not keeps_bucket:
        raise _refusal(
            "storage_released_sources",
            f"{len(freed)} original(s) were freed from this computer and live only in your "
            "bucket. Bring them back first: podcast storage restore-local, then change the "
            "storage mode.",
        )


def remove_profile(
    name: str,
    *,
    profiles: ByoProfileStore | None = None,
    forget_missing: bool = False,
    on_forgotten: Callable[[str], None] = lambda _path: None,
) -> bool:
    """Forget a profile, refusing while a project's freed originals live only in its bucket.

    The profile store holds the project files that freed originals to this profile. Each is read
    again here under the holds lock. A hold is dropped when the file is gone from a folder that
    still exists or the project has none freed; a project that is unreachable, unreadable or
    still has freed originals blocks the removal with its path. ``forget_missing`` also drops
    projects whose folder is gone, naming each to ``on_forgotten``, but only when nothing else
    blocks the removal.
    """
    store = profiles or ByoProfileStore()
    with store.locked():
        blocking: list[str] = []
        forgotten: list[str] = []
        missing = False
        for path in store.holds(name):
            held = held_project(name, path)
            if held.missing and forget_missing:
                forgotten.append(path)
            elif held.problem is not None:
                blocking.append(f"{path} ({held.problem})")
                missing = missing or held.missing
            elif held.copies:
                blocking.append(path)
            else:
                store.unhold(name, path)
        if not blocking:
            removed = store.remove(name)
            for path in forgotten:
                store.unhold(name, path)
                on_forgotten(path)
            return removed
    hint = (
        " A project that is not reachable may be on a disk that is not connected, so connect it. "
        "If it was deleted or moved for good, restore-local it wherever it is now, then run "
        f"podcast storage byo remove {name} --forget-missing."
        if missing
        else ""
    )
    raise _refusal(
        "storage_released_sources",
        f"Originals of {', '.join(blocking)} were freed from this computer and live only in "
        f"the bucket of profile {name}. Bring them back first: podcast storage restore-local, "
        f"then remove the profile.{hint}",
    )


def _block(storage: ProjectStorage | None) -> Mapping[str, Any] | None:
    return None if storage is None else storage.model_dump(mode="json", exclude_none=True)


def set_mode(
    project_path: str,
    mode: ProjectStorageMode,
    *,
    target: StorageTarget = StorageTarget.HOSTED,
    byo_profile: str | None = None,
    apply: bool = False,
    profiles: ByoProfileStore | None = None,
    client_id: str = "system:storage",
) -> SetModeResult:
    """Plan a storage change and, with ``apply``, commit it. A dry run changes nothing."""
    store = profiles or ByoProfileStore()
    ws = ProjectWorkspace.open(project_path, adopt=apply)
    current = ws.project.storage
    proposed = plan_storage(current, mode, target=target, byo_profile=byo_profile, profiles=store)
    changed = proposed != current
    if changed:
        _require_originals_here(ws.project, proposed)
    if apply and changed:
        from podcast_mcp.services.document_sync import submit_system_mutation

        def write(project: EpisodeProject) -> None:
            _require_originals_here(project, proposed)
            project.storage = proposed

        submit_system_mutation(
            ws,
            f"set storage {stored_mode(proposed).value}",
            write,
            mode="save",
            client_id=client_id,
        )
    return {
        "applied": bool(apply and changed),
        "dry_run": not apply,
        "changed": changed,
        "from": _block(current),
        "to": _block(proposed),
        "from_mode": stored_mode(current).value,
        "to_mode": stored_mode(proposed).value,
    }


def list_profiles(*, profiles: ByoProfileStore | None = None) -> list[dict[str, Any]]:
    store = profiles or ByoProfileStore()
    problem = store.secrets_problem()
    rows: list[dict[str, Any]] = []
    for p in store.list():
        row: dict[str, Any] = {
            **p.wire(),
            "has_key": problem is None and store.has_credentials(p.name),
        }
        if problem is not None:
            row["warning"] = f"storage_secrets_not_private: {problem}"
        rows.append(row)
    return rows


def check_profile(
    name: str,
    *,
    profiles: ByoProfileStore | None = None,
    probe: Callable[[ObjectStoreConfig], str] | None = None,
) -> ProfileCheckResult:
    """Reach the profile's bucket with its own key: write, read and delete one small file."""
    store = profiles or ByoProfileStore()
    config = store.object_store_config(name)
    if config is None:
        raise _refusal(
            "storage_profile_unknown",
            f"There is no storage profile named {name} on this computer.",
        )
    if probe is None:
        from podcast_mcp.services.media.storage_connect import probe_bucket

        probe = probe_bucket
    try:
        detail = probe(config)
    except BucketSetupError as exc:
        return {"name": name, "bucket": config.bucket, "reachable": False, "detail": str(exc)}
    return {
        "name": name,
        "bucket": config.bucket,
        "reachable": True,
        "detail": detail,
    }


__all__ = [
    "Ceiling",
    "StorageModeError",
    "StorageStatus",
    "ceiling_for",
    "check_profile",
    "list_profiles",
    "parse_mode",
    "parse_target",
    "plan_storage",
    "set_mode",
    "status_of",
]
