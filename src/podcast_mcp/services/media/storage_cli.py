"""CLI view and orchestration helpers for ``podcast storage`` commands."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.storage_collect import collect_media
from podcast_mcp.services.media.storage_modes import (
    check_profile,
    list_profiles,
    remove_profile,
)
from podcast_mcp.services.media.storage_profiles import (
    ByoCredentials,
    ByoProfile,
    ByoProfileStore,
)
from podcast_mcp.services.media.storage_release import ReleaseStep, release_local
from podcast_mcp.services.media.storage_relocate import add_profile
from podcast_mcp.services.media.storage_restore import restore_local
from podcast_mcp.services.media.storage_summary import StorageFiles, read_status
from podcast_mcp.services.media.storage_sync import sync_project
from podcast_mcp.services.media.storage_tool_ops import run_storage_set_mode
from podcast_mcp.services.media.video_other_episodes import clear_other_previews, other_previews
from podcast_mcp.services.media.video_proxies import VideoProxyService
from podcast_mcp.util.text import count_noun


@dataclass(frozen=True)
class StorageCliView:
    """Ordered output lines ``(text, err)``, optional JSON payload, and exit code."""

    lines: tuple[tuple[str, bool], ...] = ()
    json_payload: object | None = None
    exit_code: int = 0


def forgotten_missing_project_message(path: str) -> str:
    """Return the user-facing confirmation when a missing project guard is cleared."""
    return f"Forgot the missing project {path}. Its freed originals stay in the bucket."


def format_storage_originals_line(files: StorageFiles) -> str:
    """Summarize file counts and freeable bytes across storage states."""
    counts = (
        (files["here"], "not copied"),
        (files["copied"], "copied"),
        (files["changed"], "changed since copied"),
        (files["failed"], "failed to copy"),
        (files["cloud_only"], "only in the bucket"),
        (files["missing"], "missing"),
        (files["outside"], "outside the project"),
    )
    listed = ", ".join(f"{tally['count']} {label}" for tally, label in counts if tally["count"])
    line = f"Originals: {listed or 'none'}."
    if files["freeable_bytes"]:
        line += f" {files['freeable_bytes']} bytes can be freed."
    return line


def storage_status_cli_view(project: str) -> StorageCliView:
    """Build status lines and JSON wire payload for ``podcast storage status``."""
    status = read_status(project)
    target = (
        f" ({status.target}: {status.byo_profile or status.workspace_id})" if status.target else ""
    )
    lines: list[tuple[str, bool]] = [
        (f"Stored mode: {status.stored_mode}{target}", False),
        (f"Effective mode: {status.effective_mode}", False),
        (format_storage_originals_line(status.files), False),
        *((f"Warning: {warning}", False) for warning in status.warnings),
    ]
    return StorageCliView(lines=tuple(lines), json_payload=status.wire())


def _silent_lines(verb: str, episodes: int) -> tuple[tuple[str, bool], ...]:
    if not episodes:
        return ()
    line = (
        f"Couldn't {verb} {count_noun(episodes, 'episode')}. "
        "Check that the drive is connected, then run this again."
    )
    return ((line, False),)


def storage_previews_cli_view(project: str) -> StorageCliView:
    """Say what the camera previews of this episode and of all other episodes take."""
    workspace = ProjectWorkspace.open(project, adopt=False).path.parent
    own = VideoProxyService(workspace).inspect_video_cache_storage().total_used_bytes
    others = other_previews(workspace)
    return StorageCliView(
        lines=(
            (f"Previews of this episode: {own} bytes.", False),
            (
                f"Previews of other episodes: {others.bytes} bytes in "
                f"{count_noun(others.episodes, 'episode')}, "
                f"{others.freeable_bytes} can be cleared.",
                False,
            ),
            *_silent_lines("count", others.episodes_not_counted),
        ),
        json_payload={"bytes": own, "other_episodes": asdict(others)},
    )


def storage_clear_other_previews_cli_view(project: str, *, apply: bool = False) -> StorageCliView:
    """Clear the camera previews of all other episodes, or say what that would free."""
    workspace = ProjectWorkspace.open(project, adopt=False).path.parent
    if apply:
        done = clear_other_previews(workspace)
        freed, silent = done.bytes_freed, done.episodes_not_reached
        lines = [(f"Cleared {freed} bytes of previews of other episodes.", False)]
    else:
        others = other_previews(workspace)
        freed, silent = others.freeable_bytes, others.episodes_not_counted
        lines = [(f"Would clear {freed} bytes of previews of other episodes.", False)]
        if freed:
            lines.append(("Run again with --apply to clear them.", False))
    return StorageCliView(
        lines=(*lines, *_silent_lines("reach" if apply else "count", silent)),
        json_payload={"applied": apply, "bytes": freed, "episodes_not_reached": silent},
    )


def storage_set_mode_cli_view(
    project: str,
    *,
    mode: str,
    target: str = "hosted",
    profile: str | None = None,
    apply: bool = False,
) -> StorageCliView:
    """Plan or apply a project storage mode change and format CLI output."""
    result = run_storage_set_mode(
        project,
        mode=mode,
        target=target,
        byo_profile=profile,
        apply=apply,
    )
    if not result["changed"]:
        lines: tuple[tuple[str, bool], ...] = (
            (f"Already {result['to_mode']}. Nothing to change.", False),
        )
    elif result["applied"]:
        lines = ((f"Storage is now {result['to_mode']}.", False),)
    else:
        lines = (
            (f"Would change storage from {result['from_mode']} to {result['to_mode']}.", False),
            ("Run again with --apply to make the change.", False),
        )
    return StorageCliView(lines=lines, json_payload=result)


def storage_sync_cli_view(project: str, *, verify_only: bool = False) -> StorageCliView:
    """Sync project originals to the bucket and build CLI output + exit status."""
    wire = sync_project(project, verify_only=verify_only).wire()
    lines: list[tuple[str, bool]] = [
        (
            f"Uploaded {wire['uploaded']}, already stored {wire['already_stored']}, "
            f"verified {wire['verified']}, failed {wire['failed']}, pending {wire['pending']}, "
            f"not on this computer {wire['missing_local']}.",
            False,
        )
    ]
    for item in wire["items"]:
        if item["error"]:
            lines.append((f"{item['path']}: {item['error']}", True))
    for warning in wire["warnings"]:
        lines.append((f"Warning: {warning}", False))
    if wire["kept_outside"]:
        lines.append(
            (
                f"Kept outside the project and not copied: {len(wire['kept_outside'])} camera "
                "file(s). podcast storage collect brings them in.",
                False,
            )
        )
    return StorageCliView(
        lines=tuple(lines),
        json_payload=wire,
        exit_code=1 if wire["failed"] else 0,
    )


def storage_restore_cli_view(project: str, *, verify_only: bool = False) -> StorageCliView:
    """Restore freed/missing originals from the bucket and build CLI output + exit status."""
    wire = restore_local(project, verify_only=verify_only).wire()
    lines: list[tuple[str, bool]] = []
    for item in wire["items"]:
        line = f"{item['path']}: {item['status']}"
        lines.append((f"{line} ({item['error']})" if item["error"] else line, False))
    lines.append(
        (
            f"Restored {wire['restored']}, would restore {wire['would_restore']}, "
            f"present {wire['present']}, failed {wire['failures']}.",
            False,
        )
    )
    for warning in wire["warnings"]:
        lines.append((f"Warning: {warning}", False))
    return StorageCliView(
        lines=tuple(lines),
        json_payload=wire,
        exit_code=1 if wire["failures"] else 0,
    )


def storage_release_cli_view(
    project: str,
    *,
    sources: list[str] | None = None,
    apply: bool = False,
    on_waiting: Callable[[], None] | None = None,
) -> StorageCliView:
    """Release verified local originals (or preview dry-run) and build CLI output."""
    waited = False

    def handle_step(step: ReleaseStep) -> None:
        nonlocal waited
        if step.waiting and not waited:
            waited = True
            if on_waiting is not None:
                on_waiting()

    result = release_local(project, sources=sources or None, apply=apply, on_step=handle_step)
    wire = result.wire()
    lines: list[tuple[str, bool]] = []
    for item in wire["items"]:
        line = f"{item['path']}: {item['status']}"
        if item["bytes"]:
            line += f" ({item['bytes']} bytes)"
        lines.append((f"{line} [{item['error']}]" if item["error"] else line, False))
    if apply:
        lines.append((f"Freed {wire['bytes_freed']} bytes from {wire['released']} file(s).", False))
    else:
        lines.append(
            (
                f"Would free {wire['bytes_to_free']} bytes from {wire['would_release']} file(s). "
                "Run again with --apply to free them.",
                False,
            )
        )
    for warning in wire["warnings"]:
        lines.append((f"Warning: {warning}", False))
    return StorageCliView(
        lines=tuple(lines),
        json_payload=wire,
        exit_code=1 if result.failed_run else 0,
    )


def storage_collect_cli_view(project: str, *, apply: bool = False) -> StorageCliView:
    """Collect outside/referenced originals into the project and build CLI output."""
    result = collect_media(project, apply=apply)
    wire = result.wire()
    lines: list[tuple[str, bool]] = []
    for item in wire["items"]:
        line = f"{item['path']}: {item['status']}"
        if item["dest"]:
            line += f" -> {item['dest']}"
        lines.append((f"{line} [{item['error']}]" if item["error"] else line, False))
    if all(item["status"] == "inside" for item in wire["items"]):
        lines.append(("Every file is already inside the project.", False))
    elif apply:
        lines.append(
            (f"Copied {wire['bytes_copied']} bytes from {wire['collected']} file(s).", False)
        )
    else:
        lines.append(
            (
                f"Would copy {wire['bytes_to_copy']} bytes from {wire['would_collect']} file(s). "
                "Run again with --apply to copy them.",
                False,
            )
        )
    for warning in result.warnings:
        lines.append((f"Warning: {warning}", False))
    return StorageCliView(
        lines=tuple(lines),
        json_payload=wire,
        exit_code=1 if result.failed_run else 0,
    )


def byo_list_cli_view() -> StorageCliView:
    """List saved BYO bucket profiles and build CLI output."""
    rows = list_profiles()
    lines: list[tuple[str, bool]] = []
    if not rows:
        lines.append(("No buckets yet. Add one with `podcast storage byo add`.", False))
    for row in rows:
        key = "" if row["has_key"] else "  NO KEY"
        lines.append((f"{row['name']}  {row['bucket']}  {row['endpoint_url']}{key}", False))
        warning = row.get("warning")
        if warning:
            lines.append((f"Warning: {warning}", False))
    return StorageCliView(lines=tuple(lines), json_payload=rows)


def _noop_forgotten(_path: str) -> None:
    pass


def add_byo_profile(
    *,
    name: str,
    endpoint_url: str,
    region: str,
    bucket: str,
    access_key_id: str,
    secret_access_key: str,
    replace: bool = False,
    forget_missing: bool = False,
    on_forgotten: Callable[[str], None] | None = None,
) -> None:
    """Persist a bring-your-own bucket profile and its credentials."""
    add_profile(
        ByoProfile(name, endpoint_url, region, bucket),
        ByoCredentials(access_key_id, secret_access_key),
        replace=replace,
        forget_missing=forget_missing,
        on_forgotten=on_forgotten or _noop_forgotten,
        profiles=ByoProfileStore(),
    )


def byo_check_cli_view(name: str) -> StorageCliView:
    """Check BYO bucket connectivity and build CLI output + exit status."""
    result = check_profile(name)
    if result["reachable"]:
        line = (f"Bucket {result['bucket']} is reachable. {result['detail']}", False)
        exit_code = 0
    else:
        line = (f"Could not use bucket {result['bucket']}: {result['detail']}", True)
        exit_code = 1
    return StorageCliView(lines=(line,), json_payload=result, exit_code=exit_code)


def byo_remove_cli_view(
    name: str,
    *,
    forget_missing: bool = False,
    on_forgotten: Callable[[str], None] | None = None,
) -> StorageCliView:
    """Remove a BYO bucket profile and build CLI output + exit status."""
    if not remove_profile(
        name,
        forget_missing=forget_missing,
        on_forgotten=on_forgotten or _noop_forgotten,
    ):
        return StorageCliView(lines=((f"There is no bucket named {name}.", True),), exit_code=1)
    return StorageCliView(lines=((f"Removed bucket {name}.", False),))


class StorageCliService:
    """Facade namespace for ``podcast storage`` CLI orchestration and views."""

    forgotten_message = staticmethod(forgotten_missing_project_message)
    originals_line = staticmethod(format_storage_originals_line)
    status = staticmethod(storage_status_cli_view)
    previews = staticmethod(storage_previews_cli_view)
    clear_other_previews = staticmethod(storage_clear_other_previews_cli_view)
    set_mode = staticmethod(storage_set_mode_cli_view)
    sync = staticmethod(storage_sync_cli_view)
    restore = staticmethod(storage_restore_cli_view)
    release = staticmethod(storage_release_cli_view)
    collect = staticmethod(storage_collect_cli_view)
    byo_list = staticmethod(byo_list_cli_view)
    byo_add = staticmethod(add_byo_profile)
    byo_check = staticmethod(byo_check_cli_view)
    byo_remove = staticmethod(byo_remove_cli_view)
