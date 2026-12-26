"""Host MCP tools for where a project's media lives. No tool takes or returns a secret."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent

from podcast_mcp.mcp.actor_boundary import refuse_host_agent
from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.models.actor import agent_is_held
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    HeldTransfer,
    check_profile,
    collect_media,
    list_profiles,
    parse_mode,
    parse_target,
    read_status,
    release_local,
    restore_local,
    set_mode,
    sync_project,
)


def _outcome(wire: Any, failures: int) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=to_json(wire))],
        structured_content=wire,
        is_error=failures > 0,
    )


_HELD_NOTE = (
    " It starts when the host approves. An assistant connected through ShareCut Studio can then "
    "see how it went in `held_runs` of pipeline_get_config_tool; storage_status_tool shows where "
    "the files are."
)


def _held_for_host(project_path: str) -> bool:
    return agent_is_held(ProjectWorkspace.open(project_path, adopt=False).project)


def _hold(project_path: str, request: Mapping[str, Any]) -> CallToolResult:
    from podcast_mcp.services.document_sync import HeldForHost, submit_host_command_result

    try:
        reply = submit_host_command_result(
            project_path, "TransferOriginals", dict(request), client_id="mcp:host"
        )
    except HeldForHost as held:
        held.envelope["message"] += _HELD_NOTE
        raise
    return _outcome(reply, 0)


def storage_status_tool(project_path: str) -> str:
    """Where this project's media lives, and what it gets on this computer. Read-only.

    Returns ``{stored_mode, effective_mode, target, byo_profile, workspace_id, warnings, reason,
    files}``. ``reason`` is null, or why it works as less than it asks for:
    ``storage_secrets_not_private``, ``storage_profile_missing`` or ``storage_hosted_unavailable``.
    ``files`` puts each original, camera video too, in exactly one of ``here``, ``copied``, ``changed``,
    ``failed``, ``cloud_only``, ``missing`` and ``outside`` (each ``{count, bytes}``).
    ``kept_for_picture`` counts the copied ones that can't be freed yet, because the app makes the
    picture from the file. It also gives ``freeable_bytes`` and ``last_checked_at``. It hashes no file
    and calls no bucket, so a same-size edit of a copied file is not seen.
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
    and writes nothing. Pass ``apply=true`` to commit it; an agent's ``apply=true`` is refused.
    ``mode`` is ``local`` (clears the setting; takes no target), or ``hybrid`` with
    ``target="byo"`` and ``byo_profile`` naming a profile from ``storage_byo_list_tool``. Hosted
    storage and ``vault`` are not available yet. Storage is project metadata: it is not an undo
    step. Errors: ``storage_mode_invalid``, ``storage_hosted_unavailable``,
    ``storage_vault_unavailable``, ``storage_profile_required``, ``storage_profile_unknown``,
    ``storage_local_takes_no_target``, ``storage_workspace_linked``.
    """
    if apply:
        refuse_host_agent("storage_set_mode_tool")
    return to_json(
        set_mode(
            project_path,
            parse_mode(mode),
            target=parse_target(target),
            byo_profile=byo_profile,
            apply=apply,
        )
    )


def storage_sync_tool(project_path: str, verify_only: bool = False) -> CallToolResult:
    """Copy this project's originals to its bucket and verify them (``podcast storage sync``).

    Hybrid or Vault on a bring-your-own bucket only. Each original goes to a content-addressed
    key and counts as stored only after the bucket shows the same size and sha256; no local file
    is ever changed or deleted. ``verify_only=true`` re-checks files already stored and uploads
    nothing. Recorded and imported camera video goes too, large files in parts, so a stopped copy
    goes on where it was. ``kept_outside`` lists camera files used from outside the project, which
    are not copied (``storage_collect_tool`` brings them in); proxies, snapshots and review media
    are not synced. Returns
    ``{profile, verify_only, uploaded, already_stored, verified, failed, pending, missing_local,
    kept_outside, warnings, items}``; each item is ``{path, state, action, key, error}`` with
    ``state`` one of ``uploading``, ``stored``, ``failed``. A file stored earlier whose local copy
    is gone is first re-adopted as a freed original when the bucket still shows its size and
    sha256 (the project record is written again, ``verify_only`` never writes it; a deliberate
    deletion looks the same, and ``storage_restore_tool`` brings the file back); otherwise it
    is ``missing_local``: it stays stored and is not a failure; bring it back with
    ``storage_restore_tool``. A failed file keeps its ``error`` code; run again to retry.
    Errors: ``storage_sync_local``, ``storage_hosted_unavailable``, ``storage_sync_running``
    (a sync or release of this project is running), ``project_not_found``.

    At agent review ``required`` (the default) an assistant's call without ``verify_only`` waits
    for the host: the reply is ``pending_host_approval``. This call uploads nothing until the host
    approves it in ShareCut Studio; Studio's own automatic copy is separate. Stop and do not retry.
    """
    if not verify_only and _held_for_host(project_path):
        request = HeldTransfer.plan(project_path, "copy")
        assert request is not None
        return _hold(project_path, request)
    wire = sync_project(project_path, verify_only=verify_only).wire()
    return _outcome(wire, wire["failed"])


def storage_restore_tool(project_path: str, verify_only: bool = False) -> CallToolResult:
    """Download this project's originals missing from this computer back from its bucket.

    Same as ``podcast storage restore-local``. Hybrid or Vault on a bring-your-own bucket only.
    A source counts as restorable when its sync ledger entry is ``stored`` or it carries a remote
    copy record. A file already here with the recorded sha256 and size is ``present`` and left
    alone. A file here with other bytes is ``local_changed`` and is never overwritten. A missing
    file is downloaded to a temporary file, checked against the recorded sha256 and size, then
    moved into place. Nothing is ever deleted. The project file is written only to record a stored file
    absent here as freed (adopted after a fresh HEAD) and to set ``released`` false for a freed
    source verified back here; if that write fails the item is ``failed`` with
    ``storage_restore_record_failed``. ``verify_only=true`` checks the bucket and reports
    ``would_restore`` without writing anything. Returns
    ``{profile, verify_only, present, restored, would_restore, missing_remote,
    checksum_mismatch, local_changed, skipped_reference, not_synced, failed, failures, warnings,
    items}``; each item is ``{path, status, key, error}``. ``not_synced`` is a source missing here
    with no ``stored`` ledger entry and no remote copy record. The result comes as text content
    and has ``isError`` set when ``failures`` is above zero. Errors: ``storage_sync_local``, ``storage_hosted_unavailable``,
    ``project_not_found``.

    At agent review ``required`` (the default) an assistant's call without ``verify_only`` waits
    for the host when an original is only in the bucket: the reply is ``pending_host_approval``
    and nothing is downloaded or written until the host approves it in ShareCut Studio, so stop
    and do not retry. When nothing is only in the bucket, it answers with the ``verify_only``
    result instead, which writes nothing.
    """
    if not verify_only and _held_for_host(project_path):
        if (request := HeldTransfer.plan(project_path, "fetch")) is not None:
            return _hold(project_path, request)
        verify_only = True
    wire = restore_local(project_path, verify_only=verify_only).wire()
    return _outcome(wire, wire["failures"])


def storage_release_tool(
    project_path: str, apply: bool = False, sources: list[str] | None = None
) -> CallToolResult:
    """Free up space: delete originals whose verified copy is in the bucket (``podcast storage release-local``).

    A dry run unless ``apply=true`` (an agent's ``apply=true`` is refused): it lists each source
    with its status and the bytes that would be freed, and writes and deletes nothing.
    ``sources`` limits it to those source paths (default: every source). Hybrid or Vault on a bring-your-own bucket only. A source is freed
    only when its sync ledger entry is ``stored``, a fresh HEAD shows the same size and sha256 in
    the bucket, the local file hashes to that sha256 and size and does not change while it is
    read, and it is not a ``reference`` or a link; any doubt skips it with a code and deletes
    nothing. The project record (``storage.remote.released``) is saved before the one verified
    file is deleted. Proxies and waveforms stay. Not an undo step; undo never drops the record.
    A camera is freed only once its previews are made, and a picture or b-roll of an overlay
    never (``skipped_picture``), since the app shows them from the file.
    These fetch every freed audio original back from the bucket first, and a video export the
    camera files it shows: play, bounce, the exports
    (episode, Part, DAW session, social clip, saved segment, video), render and pipeline runs,
    ``transcribe_track``, the speaker tools (enroll, attribute, gate, split, score, compare,
    label), bleed removal, room tone extraction, ``ingest consolidate`` and undo or redo with
    ``rerender``. Other tools do not download and may fail or skip a freed source;
    ``storage_restore_tool`` fetches them all. With ``apply=true`` it is refused with
    ``storage_release_restoring`` while a restore is running and ``storage_sync_running`` while a
    sync is. It waits while a stem, mix or master render, Studio's background transcript reconcile
    or a project move holds the render lock (previews, bounce and video export are not held off),
    and keeps the files left with ``storage_release_render_busy`` only after an hour of that.
    Cancelling the request stops it before the next delete.
    Returns
    ``{profile, apply, would_release, released, already_released, skipped_reference, skipped_picture, local_missing, not_synced,
    local_changed, missing_remote, checksum_mismatch, failed, failures, bytes_freed,
    bytes_to_free, warnings, items}``; each item is ``{path, status, key, bytes, error}``. The
    result is text content with ``isError`` set when ``apply`` is true and ``failures`` is above
    zero. Errors: ``storage_sync_local``, ``storage_hosted_unavailable``, ``project_not_found``,
    ``storage_release_unknown_source``. Item codes: ``storage_release_remote_missing``,
    ``storage_release_checksum_mismatch``, ``storage_release_local_changed``,
    ``storage_release_local_missing``, ``storage_release_not_synced``,
    ``storage_release_linked``, ``storage_release_head_failed``,
    ``storage_release_profile_mismatch``, ``storage_release_source_outside_workspace``,
    ``storage_release_record_failed``, ``storage_release_unlink_failed``,
    ``storage_release_render_busy``,
    ``storage_release_no_previews``, ``storage_release_in_picture``.
    """
    if apply:
        refuse_host_agent("storage_release_tool")
    result = release_local(project_path, sources=sources, apply=apply)
    return _outcome(result.wire(), int(result.failed_run))


def storage_collect_tool(project_path: str, apply: bool = False) -> CallToolResult:
    """Collect media: copy originals kept in place into the project (``podcast storage collect``).

    A dry run unless ``apply=true`` (an agent's ``apply=true`` is refused): it lists each source
    with storage mode ``reference`` and copies nothing. On apply, a file is copied into ``raw/``
    (``raw/video/`` for video) only when it is a regular file that still matches the size and
    quick fingerprint recorded at import and the whole run fits on the project's disk; each copy
    is checked against the recorded sha256 (hashed now when none was recorded) and the moved
    sources are saved as storage mode ``copy`` in one undo step. Originals are never changed or
    deleted; undo points the sources back at them and keeps the copies, which the next collect
    reuses. Returns ``{apply, would_collect, collected, inside, offline, changed, not_file,
    no_space, failed, failures, bytes_to_copy, bytes_copied, free_bytes, items}``; each item is
    ``{path, status, dest, bytes, error}``. ``inside`` is a reference that already sits in the
    project folder. The result is text content with ``isError`` set when ``apply`` is true and
    ``failures`` is above zero. Errors: ``project_not_found``. Item codes:
    ``storage_collect_offline`` (relink it first), ``storage_collect_changed``,
    ``storage_collect_not_file``, ``storage_collect_no_space``, ``storage_collect_copy_failed``,
    ``storage_collect_verify_failed``, ``storage_collect_publish_unsupported`` (the disk has no
    hard links, so a copy could replace a file), ``storage_collect_record_failed``,
    ``storage_collect_project_changed``.
    """
    if apply:
        refuse_host_agent("storage_collect_tool")
    result = collect_media(project_path, apply=apply)
    return _outcome(result.wire(), int(result.failed_run))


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
        storage_release_tool,
        storage_restore_tool,
        storage_collect_tool,
        storage_byo_list_tool,
        storage_byo_check_tool,
    ):
        mcp.tool()(fn)
