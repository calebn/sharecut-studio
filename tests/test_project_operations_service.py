"""Focused unit tests for ``podcast_mcp.services.app.project_operations``."""

from __future__ import annotations

import io
import math
import os
import zipfile
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from podcast_mcp.project.merge import ProjectMergeConflict
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import (
    ProjectOperationError,
    ProjectOperationHooks,
    ProjectWorkspace,
    create_episode_project,
    duplicate_episode_project,
    fetch_track_topology,
    follow_setup_runs,
    load_history_preview,
    load_project_archive_bundle,
    move_served_project_folder,
    open_episode_project,
    prepare_audio_transport_inputs,
    project_file_download_name,
    require_episode_path,
    resolve_viewer_audio_stream,
)


@pytest.fixture(autouse=True)
def _grant_test_writes() -> Iterator[None]:
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def test_require_open_create_and_duplicate_project(tmp_path: Path) -> None:
    with pytest.raises(ProjectOperationError) as bad_ext:
        require_episode_path(str(tmp_path / "wrong.json"))
    assert (bad_ext.value.status_code, bad_ext.value.code) == (400, "project_path_invalid")

    with pytest.raises(ProjectOperationError) as missing:
        require_episode_path(str(tmp_path / "missing" / "episode.sharecut"))
    assert (missing.value.status_code, missing.value.code) == (404, "project_file_missing")

    with pytest.raises(ProjectOperationError) as rel_dir:
        create_episode_project(name="Show", workspace_dir="relative/path", allow_pin=False)
    assert (rel_dir.value.status_code, rel_dir.value.code) == (400, "project_path_invalid")

    pinned: list[Path] = []
    recent_calls: list[Path] = []
    hooks = ProjectOperationHooks(
        default_workspace_reservation=lambda name: (tmp_path / name, None),
        record_recent=lambda p: recent_calls.append(p),
    )
    created = create_episode_project(
        name="  Pilot  ",
        workspace_dir="",
        allow_pin=True,
        pin_served=pinned.append,
        hooks=hooks,
    )
    ep_path = Path(created.project_path)
    assert ep_path.is_file()
    assert created.name == "Pilot"
    assert pinned == [ep_path]
    assert recent_calls == [ep_path]

    reopened_pins: list[Path] = []
    opened = open_episode_project(
        path_raw=str(ep_path.parent),
        pin_served=reopened_pins.append,
        hooks=hooks,
    )
    assert opened.project_path == str(ep_path)
    assert reopened_pins == [ep_path]

    duplicated = duplicate_episode_project(str(ep_path))
    assert Path(duplicated.project_path).is_file()
    assert duplicated.project_path != created.project_path


def test_load_project_archive_bundle_and_download_name(tmp_path: Path) -> None:
    ws = ProjectWorkspace.create(tmp_path / "My Show!", name="Ep 1")
    bundle = load_project_archive_bundle(ws.path, not_found_code="project_not_found")
    assert len(bundle.data) > 0
    assert zipfile.ZipFile(io.BytesIO(bundle.data)).namelist() == ["episode.sharecut"]
    beside = {"transcript_context.yaml", "artifacts/deliver/grounded_copy.json"}
    for name in beside:
        (ws.path.parent / name).parent.mkdir(parents=True, exist_ok=True)
        (ws.path.parent / name).write_text("{}")
    kept = load_project_archive_bundle(ws.path, not_found_code="project_not_found")
    assert beside < set(zipfile.ZipFile(io.BytesIO(kept.data)).namelist())
    if os.name != "nt":
        (tmp_path / "shared.yaml").write_text("{}")
        (ws.path.parent / "show_glossary.yaml").symlink_to(tmp_path / "shared.yaml")
        linked = load_project_archive_bundle(ws.path, not_found_code="project_not_found")
        assert zipfile.ZipFile(io.BytesIO(linked.data)).namelist() == (
            zipfile.ZipFile(io.BytesIO(kept.data)).namelist()
        )
    assert bundle.download_name.startswith("My-Show-")
    assert bundle.download_name.endswith(".zip")
    assert project_file_download_name(tmp_path / "---" / "episode.sharecut", 0.0).startswith(
        "episode-"
    )

    with pytest.raises(ProjectOperationError) as bad_name:
        load_project_archive_bundle(tmp_path / "other.json", not_found_code="project_not_found")
    assert (bad_name.value.status_code, bad_name.value.code) == (400, "project_path_invalid")

    with pytest.raises(ProjectOperationError) as not_found:
        load_project_archive_bundle(
            tmp_path / "absent" / "episode.sharecut", not_found_code="project_not_found"
        )
    assert (not_found.value.status_code, not_found.value.code) == (404, "project_not_found")


def test_move_served_project_folder_and_follow_setup_runs(tmp_path: Path) -> None:
    ws = ProjectWorkspace.create(tmp_path / "src" / "ep1", name="Move Me")
    dest = tmp_path / "dest"
    dest.mkdir()

    # Non-fatal failure inside setup_runs.moved is swallowed cleanly.
    broken_setup = SimpleNamespace(
        moved=lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("ignore"))
    )
    follow_setup_runs(broken_setup, ws.path, dest / "ep1" / "episode.sharecut", None)

    served_ref: list[Path | None] = [tmp_path / "other" / "episode.sharecut"]
    with pytest.raises(ProjectOperationError) as mismatched:
        move_served_project_folder(
            path=ws.path,
            dest_parent=str(dest),
            client_id=None,
            jobs=None,
            setup_runs=None,
            get_served=lambda: served_ref[0],
            set_served=lambda _t: None,
            finalize_served=lambda: None,
        )
    assert (mismatched.value.status_code, mismatched.value.code) == (
        409,
        "project_path_not_allowed",
    )

    served_ref[0] = ws.path
    events: list[str] = []

    def _on_serve(target: Path) -> None:
        served_ref[0] = target
        events.append("serve")

    moved = move_served_project_folder(
        path=ws.path,
        dest_parent=str(dest),
        client_id=None,
        jobs=None,
        setup_runs=SimpleNamespace(moved=lambda old, new, source=None: events.append("setup")),
        get_served=lambda: served_ref[0],
        set_served=_on_serve,
        finalize_served=lambda: events.append("finalize"),
    )
    assert Path(moved.project_path).is_file()
    assert events == ["serve", "setup", "finalize"]


def test_audio_stream_topology_and_history_preview_guards(tmp_path: Path) -> None:
    ws = ProjectWorkspace.create(tmp_path / "audio_ep", name="Audio Ep")
    target = prepare_audio_transport_inputs(
        ws,
        kind="premix",
        track_id="t1",
        review_version_id="rev-42",
        rerender=False,
    )
    assert target.kind == "review:rev-42"
    assert target.track_id is None

    streamed = resolve_viewer_audio_stream(
        ws,
        target,
        source_id=None,
        rerender=False,
        resolve_transport=lambda *_a, **_kw: SimpleNamespace(path=ws.path, render_busy=True),
        build_response=lambda p, _w: f"ok:{p.name}",
    )
    assert streamed.response == "ok:episode.sharecut"
    assert streamed.render_busy is True

    for err, expected in [
        (KeyError("track"), (404, "audio_source_unknown")),
        (FileNotFoundError("wav"), (404, "audio_file_missing")),
        (ProjectMergeConflict(["timeline.clips"]), (409, "project_merge_conflict")),
        (ValueError("bad"), (400, "invalid_request")),
    ]:

        def _fail(*_a: Any, _err: Exception = err, **_kw: Any) -> Any:
            raise _err

        with pytest.raises(ProjectOperationError) as exc_info:
            resolve_viewer_audio_stream(
                ws,
                target,
                source_id=None,
                rerender=False,
                resolve_transport=_fail,
                build_response=lambda p, _w: p,
            )
        assert (exc_info.value.status_code, exc_info.value.code) == expected

    with pytest.raises(ProjectOperationError) as nan_err:
        fetch_track_topology(ws.path, start=math.nan, end=None)
    assert (nan_err.value.status_code, nan_err.value.code) == (400, "invalid_arguments")

    with pytest.raises(ProjectOperationError) as preview_err:
        load_history_preview(ws.path, entry_id=None, snapshot_id=None)
    assert (preview_err.value.status_code, preview_err.value.code) == (
        400,
        "history_preview_target_required",
    )
