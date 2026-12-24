"""Collect media copies originals kept in place into the project (#6033, VID-06)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest
from tests.test_video_ingest_service import _fake_file, _import, _workspace
from typer.testing import CliRunner

from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.mcp.tools import storage as storage_tools
from podcast_mcp.models import save_project
from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import storage_collect
from podcast_mcp.services.media.storage_collect import collect_media
from podcast_mcp.util.progress import CancelledProgress, RecordingProgress, bind_progress

PAYLOAD = b"camera-a-" * 4096


def _referenced(tmp_path: Path, name: str = "a.mp4", folder: str = "card") -> tuple[Path, Path]:
    ws = _workspace(tmp_path)
    original = _fake_file(tmp_path / folder, name, PAYLOAD)
    _import(ws, [original], storage_mode="reference")
    return ws.path, original


def _camera_source(project_path: Path, index: int = 0):  # type: ignore[no-untyped-def]
    project = ProjectWorkspace.open(project_path).project
    media = [m for cam in project.timeline.cameras for m in cam.media][index]
    source = project.source_by_id(media.source_id)
    assert source is not None and source.storage is not None
    return source


def test_a_dry_run_lists_the_copy_and_changes_nothing(tmp_path: Path) -> None:
    project_path, _ = _referenced(tmp_path)
    before = project_path.read_bytes()
    wire = collect_media(str(project_path)).wire()
    assert wire["would_collect"] == 1 and wire["failures"] == 0
    assert wire["bytes_to_copy"] == len(PAYLOAD)
    (item,) = wire["items"]
    assert item["status"] == "would_collect" and item["dest"] == "raw/video/a.mp4"
    assert project_path.read_bytes() == before
    assert not (project_path.parent / "raw" / "video" / "a.mp4").exists()


def test_apply_copies_verifies_and_points_the_source_at_the_copy(tmp_path: Path) -> None:
    project_path, original = _referenced(tmp_path)
    os.utime(original, (1_600_000_000, 1_600_000_000))
    result = collect_media(str(project_path), apply=True)
    wire = result.wire()
    assert wire["collected"] == 1 and wire["bytes_copied"] == len(PAYLOAD)
    assert not result.failed_run
    copy = project_path.parent / "raw" / "video" / "a.mp4"
    assert copy.read_bytes() == PAYLOAD
    assert copy.stat().st_mtime == 1_600_000_000
    assert original.read_bytes() == PAYLOAD
    source = _camera_source(project_path)
    assert source.path == "raw/video/a.mp4"
    assert source.storage.mode == "copy"
    assert source.storage.sha256 == hashlib.sha256(PAYLOAD).hexdigest()
    assert source.storage.size_bytes == len(PAYLOAD)
    # Nothing is left to collect.
    assert collect_media(str(project_path)).wire()["items"] == []


def test_undo_points_back_at_the_original_and_collecting_again_reuses_the_copy(
    tmp_path: Path,
) -> None:
    project_path, original = _referenced(tmp_path)
    collect_media(str(project_path), apply=True)
    ws = ProjectWorkspace.open(project_path)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    source = _camera_source(project_path)
    assert source.storage.mode == "reference" and Path(source.path) == original
    again = collect_media(str(project_path), apply=True).wire()
    assert again["collected"] == 1
    assert again["items"][0]["dest"] == "raw/video/a.mp4"
    assert sorted(p.name for p in (project_path.parent / "raw" / "video").iterdir()) == ["a.mp4"]


def test_an_offline_original_is_reported_and_nothing_moves(tmp_path: Path) -> None:
    project_path, original = _referenced(tmp_path)
    original.unlink()
    before = project_path.read_bytes()
    result = collect_media(str(project_path), apply=True)
    (item,) = result.wire()["items"]
    assert item["status"] == "offline" and item["error"] == "storage_collect_offline"
    assert result.failed_run
    assert any("Relink" in w for w in result.warnings)
    assert project_path.read_bytes() == before


def test_an_original_that_changed_since_import_is_not_copied(tmp_path: Path) -> None:
    project_path, original = _referenced(tmp_path)
    original.write_bytes(b"x" * len(PAYLOAD))
    (item,) = collect_media(str(project_path), apply=True).wire()["items"]
    assert item["status"] == "changed" and item["error"] == "storage_collect_changed"
    assert not (project_path.parent / "raw" / "video" / "a.mp4").exists()
    assert _camera_source(project_path).storage.mode == "reference"


def test_a_run_that_does_not_fit_copies_nothing(tmp_path: Path) -> None:
    project_path, _ = _referenced(tmp_path)
    result = collect_media(str(project_path), apply=True, disk_free=lambda _d: len(PAYLOAD) - 1)
    wire = result.wire()
    assert [i["status"] for i in wire["items"]] == ["no_space"]
    assert wire["free_bytes"] is None
    assert not (project_path.parent / "raw" / "video").exists()
    assert _camera_source(project_path).storage.mode == "reference"


def test_a_link_in_place_of_the_original_is_not_followed(tmp_path: Path) -> None:
    project_path, original = _referenced(tmp_path)
    elsewhere = original.with_name("real.mp4")
    original.rename(elsewhere)
    original.symlink_to(elsewhere)
    (item,) = collect_media(str(project_path), apply=True).wire()["items"]
    assert item["status"] == "not_file"


def test_a_reference_already_inside_the_project_needs_no_copy(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    inside = _fake_file(ws.path.parent / "footage", "a.mp4", PAYLOAD)
    _import(ws, [inside], storage_mode="reference")
    (item,) = collect_media(str(ws.path), apply=True).wire()["items"]
    assert item["status"] == "inside" and item["error"] is None


def test_two_originals_with_one_name_get_two_copies(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    first = _fake_file(tmp_path / "card1", "clip.mp4", PAYLOAD)
    second = _fake_file(tmp_path / "card2", "clip.mp4", PAYLOAD + b"2")
    _import(ws, [first], storage_mode="reference")
    _import(ws, [second], storage_mode="reference", label="Wide")
    wire = collect_media(str(ws.path), apply=True).wire()
    assert wire["collected"] == 2
    dests = sorted(str(i["dest"]) for i in wire["items"])
    assert dests[0].startswith("raw/video/") and dests[0] != dests[1]
    copies = {
        _camera_source(ws.path, i).path: _camera_source(ws.path, i).storage.size_bytes
        for i in (0, 1)
    }
    assert sorted(copies.values()) == [len(PAYLOAD), len(PAYLOAD) + 1]


def test_a_copy_that_fails_its_check_is_never_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_path, _ = _referenced(tmp_path)
    real = storage_collect._copy_hashing

    def wrong(original: Path, out: object, on_bytes: object) -> tuple[str, int]:
        _, size = real(original, out, on_bytes)  # type: ignore[arg-type]
        return "0" * 64, size

    monkeypatch.setattr(storage_collect, "_copy_hashing", wrong)
    (item,) = collect_media(str(project_path), apply=True).wire()["items"]
    assert item["status"] == "failed" and item["error"] == "storage_collect_verify_failed"
    assert list((project_path.parent / "raw" / "video").iterdir()) == []
    assert _camera_source(project_path).storage.mode == "reference"


def test_cli_and_mcp_report_the_same_plan(tmp_path: Path) -> None:
    project_path, _ = _referenced(tmp_path)
    tool = storage_tools.storage_collect_tool(str(project_path))
    assert tool.is_error is False
    cli = CliRunner().invoke(cli_app, ["storage", "collect", str(project_path), "--json"])
    assert cli.exit_code == 0, cli.output
    # Free space is read live, so it may move between the two calls.
    cli_wire, tool_wire = json.loads(cli.output), dict(tool.structured_content or {})
    cli_wire.pop("free_bytes"), tool_wire.pop("free_bytes")
    assert cli_wire == tool_wire

    text = CliRunner().invoke(cli_app, ["storage", "collect", str(project_path)])
    assert "would_collect -> raw/video/a.mp4" in text.output
    assert "Run again with --apply" in text.output

    applied = CliRunner().invoke(cli_app, ["storage", "collect", str(project_path), "--apply"])
    assert applied.exit_code == 0, applied.output
    assert f"Copied {len(PAYLOAD)} bytes from 1 file(s)." in applied.output
    done = CliRunner().invoke(cli_app, ["storage", "collect", str(project_path)])
    assert "Every file is already inside the project." in done.output


def test_an_applied_run_with_a_failure_exits_one(tmp_path: Path) -> None:
    project_path, original = _referenced(tmp_path)
    original.unlink()
    result = CliRunner().invoke(cli_app, ["storage", "collect", str(project_path), "--apply"])
    assert result.exit_code == 1
    assert "offline" in result.output


def test_a_failure_after_the_save_keeps_the_copy_the_project_points_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.document_sync import system_submit

    project_path, _ = _referenced(tmp_path)

    def broken(*_a: object, **_k: object) -> None:
        raise RuntimeError("journal unavailable")

    monkeypatch.setattr(system_submit, "_journal_and_publish", broken)
    (item,) = collect_media(str(project_path), apply=True).wire()["items"]
    assert item["status"] == "collected"
    source = _camera_source(project_path)
    assert source.storage.mode == "copy"
    assert (project_path.parent / source.path).read_bytes() == PAYLOAD


def test_a_file_that_appears_at_the_planned_name_is_never_replaced(tmp_path: Path) -> None:
    project_path, _ = _referenced(tmp_path)
    intruder = project_path.parent / "raw" / "video" / "a.mp4"

    def another_run_wrote_first(_d: Path) -> int:
        intruder.parent.mkdir(parents=True, exist_ok=True)
        intruder.write_bytes(b"someone else's copy")
        return 10**12

    wire = collect_media(str(project_path), apply=True, disk_free=another_run_wrote_first).wire()
    (item,) = wire["items"]
    assert item["status"] == "collected" and item["dest"] != "raw/video/a.mp4"
    assert intruder.read_bytes() == b"someone else's copy"
    assert (project_path.parent / str(item["dest"])).read_bytes() == PAYLOAD


def test_names_that_differ_only_by_case_get_distinct_copies(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    upper = _fake_file(tmp_path / "card1", "A.MP4", PAYLOAD)
    lower = _fake_file(tmp_path / "card2", "a.mp4", PAYLOAD + b"2")
    _import(ws, [upper], storage_mode="reference")
    _import(ws, [lower], storage_mode="reference", label="Wide")
    wire = collect_media(str(ws.path), apply=True).wire()
    dests = [str(i["dest"]).casefold() for i in wire["items"]]
    assert wire["collected"] == 2 and len(set(dests)) == 2


def test_the_original_itself_is_never_reused_as_the_copy(tmp_path: Path) -> None:
    project_path, original = _referenced(tmp_path)
    linked = project_path.parent / "raw" / "video" / "a.mp4"
    linked.parent.mkdir(parents=True, exist_ok=True)
    os.link(original, linked)
    (item,) = collect_media(str(project_path), apply=True).wire()["items"]
    assert item["status"] == "collected" and item["dest"] != "raw/video/a.mp4"
    assert not os.path.samefile(project_path.parent / str(item["dest"]), original)
    assert original.read_bytes() == PAYLOAD


def test_a_save_that_lands_and_then_reports_failure_keeps_its_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_path, _ = _referenced(tmp_path)
    real_submit = storage_collect._submit

    def landed_then_failed(ws, count, write, _saved):  # type: ignore[no-untyped-def]
        real_submit(ws, count, write, lambda _r: None)
        raise RuntimeError("history commit failed after the swap")

    monkeypatch.setattr(storage_collect, "_submit", landed_then_failed)
    (item,) = collect_media(str(project_path), apply=True).wire()["items"]
    assert item["status"] == "collected"
    source = _camera_source(project_path)
    assert (project_path.parent / source.path).read_bytes() == PAYLOAD


def test_a_save_that_never_lands_removes_the_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_path, _ = _referenced(tmp_path)

    def failed(*_a: object) -> None:
        raise RuntimeError("project locked")

    monkeypatch.setattr(storage_collect, "_submit", failed)
    (item,) = collect_media(str(project_path), apply=True).wire()["items"]
    assert item["status"] == "failed" and item["error"] == "storage_collect_record_failed"
    assert list((project_path.parent / "raw" / "video").iterdir()) == []
    assert _camera_source(project_path).storage.mode == "reference"


def test_a_copy_that_fails_mid_way_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_path, _ = _referenced(tmp_path)

    def broken(_original: Path, out: object, _on_bytes: object) -> tuple[str, int]:
        out.write(b"partial")  # type: ignore[attr-defined]
        raise OSError("disk gone")

    monkeypatch.setattr(storage_collect, "_copy_hashing", broken)
    (item,) = collect_media(str(project_path), apply=True).wire()["items"]
    assert item["status"] == "failed" and item["error"] == "storage_collect_copy_failed"
    assert list((project_path.parent / "raw" / "video").iterdir()) == []


def test_a_disk_without_hard_links_is_refused_rather_than_risk_a_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.util.atomic_file import NoClobberUnsupported

    project_path, _ = _referenced(tmp_path)

    def no_links(*_a: object, **_k: object) -> None:
        raise NoClobberUnsupported(1, "hard links unsupported")

    monkeypatch.setattr(storage_collect, "atomic_create_new", no_links)
    (item,) = collect_media(str(project_path), apply=True).wire()["items"]
    assert item["error"] == "storage_collect_publish_unsupported"
    assert _camera_source(project_path).storage.mode == "reference"


def test_an_apply_whose_plan_changed_copies_nothing(tmp_path: Path) -> None:
    from podcast_mcp.util.coded_error import CodedValueError

    project_path, _ = _referenced(tmp_path)
    with pytest.raises(CodedValueError) as refused:
        collect_media(str(project_path), apply=True, expect_files=2)
    assert refused.value.code == "collect_plan_changed"
    assert not (project_path.parent / "raw" / "video").exists()
    done = collect_media(
        str(project_path), apply=True, expect_files=1, expect_bytes=len(PAYLOAD)
    ).wire()
    assert done["collected"] == 1


def test_a_cancel_removes_the_copies_and_changes_nothing(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    originals = [_fake_file(tmp_path / "card", f"{n}.mp4", PAYLOAD + n.encode()) for n in "ab"]
    for original in originals:
        _import(ws, [original], storage_mode="reference")
    before = ws.path.read_bytes()
    folder = ws.path.parent / "raw" / "video"

    def once_the_first_is_there() -> bool:
        return (folder / "a.mp4").exists()

    progress = RecordingProgress()
    with bind_progress(progress), pytest.raises(CancelledProgress):
        collect_media(str(ws.path), apply=True, cancel_check=once_the_first_is_there)
    assert list(folder.iterdir()) == []
    assert ws.path.read_bytes() == before
    messages = [event.message for event in progress.events if event.kind == "message"]
    assert messages == ["Copying file 1 of 2", "Copying file 2 of 2"]
    assert progress.events[-1].kind == "cancel"


def test_progress_counts_the_megabytes_copied(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    originals = [_fake_file(tmp_path / "card", f"{n}.mp4", n.encode() * 1_600_000) for n in "ab"]
    for original in originals:
        _import(ws, [original], storage_mode="reference")
    progress = RecordingProgress()
    with bind_progress(progress):
        collect_media(str(ws.path), apply=True)
    assert progress.events[0].total == 4
    counts = [event.current or 0 for event in progress.events if event.kind == "update"]
    assert counts == sorted(counts) and counts[-1] == 3


def _two_known(tmp_path: Path) -> ProjectWorkspace:
    ws = _workspace(tmp_path)
    for name in "ab":
        original = _fake_file(tmp_path / "card", f"{name}.mp4", PAYLOAD + name.encode())
        _import(ws, [original], storage_mode="reference")
    for source in ws.project.sources:  # a copy is reused only where its sha256 is known
        if source.storage is not None:
            sha = hashlib.sha256(Path(source.path).read_bytes()).hexdigest()
            source.storage = source.storage.model_copy(update={"sha256": sha})
    save_project(ws.project, ws.path)
    return ws


def test_a_cancel_keeps_a_copy_that_another_collect_has_saved(tmp_path: Path) -> None:
    ws = _two_known(tmp_path)
    folder = ws.path.parent / "raw" / "video"
    others: list[dict[str, Any]] = []

    def once_another_run_is_done() -> bool:
        if (folder / "a.mp4").exists() and not others:
            others.append(dict(collect_media(str(ws.path), apply=True).wire()))
        return bool(others)

    with pytest.raises(CancelledProgress):
        collect_media(str(ws.path), apply=True, cancel_check=once_another_run_is_done)
    assert others[0]["collected"] == 2
    saved = {s.path for s in ProjectWorkspace.open(ws.path).project.sources if s.storage}
    assert saved == {"raw/video/a.mp4", "raw/video/b.mp4"}
    assert sorted(p.name for p in folder.iterdir()) == ["a.mp4", "b.mp4"]


def test_a_cancel_counts_while_an_earlier_copy_is_checked(tmp_path: Path) -> None:
    project_path, _ = _referenced(tmp_path)
    collect_media(str(project_path), apply=True)
    ws = ProjectWorkspace.open(project_path)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    with pytest.raises(CancelledProgress):
        collect_media(str(project_path), apply=True, cancel_check=lambda: True)
    assert (project_path.parent / "raw" / "video" / "a.mp4").read_bytes() == PAYLOAD


def test_a_collect_never_points_at_a_copy_that_another_one_took_back(tmp_path: Path) -> None:
    ws = _two_known(tmp_path)
    folder = ws.path.parent / "raw" / "video"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "a.mp4").write_bytes(PAYLOAD + b"a")  # copied by a collect that is still running

    def other_run_is_cancelled() -> bool:
        if (folder / "b.mp4").exists():
            (folder / "a.mp4").unlink(missing_ok=True)
        return False

    result = collect_media(str(ws.path), apply=True, cancel_check=other_run_is_cancelled).wire()
    assert (result["collected"], result["failed"]) == (1, 1)
    kept = {s.path for s in ProjectWorkspace.open(ws.path).project.sources if s.storage}
    assert kept == {str(tmp_path / "card" / "a.mp4"), "raw/video/b.mp4"}


def test_a_cancel_leaves_a_file_that_took_the_name_of_a_dropped_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _two_known(tmp_path)
    copy = ws.path.parent / "raw" / "video" / "a.mp4"
    real = storage_collect.compute_quick_fp
    dropped: list[bool] = []

    def unreadable_copy(path: Path) -> Any:
        if path == copy:
            dropped.append(True)
            raise OSError
        return real(path)

    def someone_takes_the_name() -> bool:
        if not dropped or copy.exists():
            return False
        copy.write_bytes(b"theirs")
        return True

    monkeypatch.setattr(storage_collect, "compute_quick_fp", unreadable_copy)
    with pytest.raises(CancelledProgress):
        collect_media(str(ws.path), apply=True, cancel_check=someone_takes_the_name)
    assert copy.read_bytes() == b"theirs"


def test_a_copy_never_takes_the_name_of_a_source_whose_file_is_absent(tmp_path: Path) -> None:
    project_path, _ = _referenced(tmp_path)
    project = ProjectWorkspace.open(project_path).project
    project.sources.append(SourceRecording(id="freed", path="raw/video/A.mp4"))
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project, project_path)

    (item,) = collect_media(str(project_path), apply=True).wire()["items"]

    assert item["status"] == "collected"
    assert item["dest"].casefold() != "raw/video/a.mp4"
