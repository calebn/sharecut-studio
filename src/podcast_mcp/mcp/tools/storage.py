"""Host MCP tools for where a project's media lives. No tool takes or returns a secret."""

from __future__ import annotations

from mcp.server import MCPServer

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.media import (
    check_profile,
    list_profiles,
    parse_mode,
    parse_target,
    read_status,
    set_mode,
    sync_project,
)


def storage_status_tool(project_path: str) -> str:
    """Where this project's media lives, and what it gets on this computer. Read-only.

    Returns ``{stored_mode, effective_mode, target, byo_profile, workspace_id, warnings}``.
    ``stored_mode`` is what the project asks for (``local``, ``hybrid`` or ``vault``);
    ``effective_mode`` is the lesser of that and what this computer allows, computed and never
    saved. A project with no storage setting is ``local`` and its ``target`` is null. Errors:
    ``project_not_found``, ``project_unreadable``.
    """
    return to_json(read_status(project_path).wire())


def storage_set_mode_tool(
    project_path: str,
    mode: str,
    target: str = "hosted",
    byo_profile: str | None = None,
    apply: bool = False,
) -> str:
    """Plan a change to where this project's media lives (``podcast storage set-mode``).

    A dry run by default: it returns ``{applied, dry_run, changed, from, to, from_mode, to_mode}``
    and writes nothing. Pass ``apply=true`` to commit it. ``mode`` is ``local`` (clears the
    setting; takes no target), or ``hybrid`` with ``target="byo"`` and ``byo_profile`` naming a
    profile from ``storage_byo_list_tool``. Hosted storage and ``vault`` are not available yet.
    Storage is project metadata: it is not an undo step. Errors: ``storage_mode_invalid``,
    ``storage_hosted_unavailable``, ``storage_vault_unavailable``, ``storage_profile_required``,
    ``storage_profile_unknown``, ``storage_local_takes_no_target``, ``storage_workspace_linked``.
    """
    return to_json(
        set_mode(
            project_path,
            parse_mode(mode),
            target=parse_target(target),
            byo_profile=byo_profile,
            apply=apply,
        )
    )


def storage_sync_tool(project_path: str, verify_only: bool = False) -> str:
    """Copy this project's audio originals to its bucket and verify them (``podcast storage sync``).

    Hybrid or Vault on a bring-your-own bucket only. Each original goes to a content-addressed
    key and counts as stored only after the bucket shows the same size and sha256; no local file
    is ever changed or deleted. ``verify_only=true`` re-checks files already stored and uploads
    nothing. Video, proxies, snapshots and review media are not synced yet. Returns
    ``{profile, verify_only, uploaded, already_stored, verified, failed, pending, skipped_video,
    warnings, items}``; each item is ``{path, state, action, key, error}`` with ``state`` one of
    ``uploading``, ``stored``, ``failed``. A failed file keeps its ``error`` code; run again to
    retry. Errors: ``storage_sync_local``, ``storage_hosted_unavailable``, ``project_not_found``.
    """
    return to_json(sync_project(project_path, verify_only=verify_only).wire())


def storage_byo_list_tool() -> str:
    """List the bring-your-own bucket profiles on this computer. Read-only.

    Each row is ``{name, endpoint_url, region, bucket, has_key}`` (plus ``warning`` when the key file
    is not private, and then ``has_key`` is false); the key itself is never
    shown. Profiles are added and removed with ``podcast storage byo add`` and ``remove``,
    never through a tool.
    """
    return to_json(list_profiles())


def storage_byo_check_tool(name: str) -> str:
    """Reach a profile's bucket with its own key (``podcast storage byo check``).

    Returns ``{name, bucket, reachable, detail}``. Errors: ``storage_profile_unknown``.
    """
    return to_json(check_profile(name))


def register(mcp: MCPServer) -> None:
    for fn in (
        storage_status_tool,
        storage_set_mode_tool,
        storage_sync_tool,
        storage_byo_list_tool,
        storage_byo_check_tool,
    ):
        mcp.tool()(fn)
