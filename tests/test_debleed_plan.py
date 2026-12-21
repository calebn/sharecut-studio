from __future__ import annotations

import shutil
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from actors import HOST_AGENT, guest_actor
from hold_support import held_items, hold, host
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import debleed_plan
from podcast_mcp.engines.debleed_plan import (
    DebleedPlan,
    apply_prepared_debleed,
    plan_path,
    prepare_project_debleed,
)
from podcast_mcp.mcp.tools import bleed
from podcast_mcp.models.actor import acting_as
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import AnalysisService
from podcast_mcp.services.document.debleed_prepare import prepare_debleed
from podcast_mcp.services.document_sync import DocumentSyncService, held_runs
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.util import hashing
from podcast_mcp.util.coded_error import CodedValueError
from test_debleed_pipeline import _build_v2_pipeline_project, _make_lab_bleed_workspace
from test_held_debleed import _set_review


def _stems(ws: ProjectWorkspace) -> None:
    for track in ws.project.tracks:
        stem = ws.project.artifacts_dir() / "tracks" / f"{track.id}.wav"
        stem.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ws.project.workspace_path() / "raw" / f"{track.id}.wav", stem)


def _reconcile(ws: ProjectWorkspace) -> None:
    guest = ws.project.transcript_for_source("guest", None)
    assert guest is not None
    guest.words[0].suppressed = True
    ws.project.last_reconciliation_hash = "reconciled-v2-hash"
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.save()


@pytest.fixture(scope="module")
def lab(tmp_path_factory: pytest.TempPathFactory) -> Path:
    project_file = _make_lab_bleed_workspace(tmp_path_factory.mktemp("plan_lab"))
    ws = ProjectWorkspace.open(project_file)
    _stems(ws)
    prepare_debleed(ws, "DebleedTracks", {"force": False})
    return project_file


@pytest.fixture(scope="module")
def v2(tmp_path_factory: pytest.TempPathFactory) -> Path:
    project_file, *_ = _build_v2_pipeline_project(tmp_path_factory.mktemp("plan_v2") / "ep")
    ws = ProjectWorkspace.open(project_file)
    _reconcile(ws)
    prepare_debleed(ws, "DebleedTracks", {"force": False})
    return project_file


def _cell(template: Path, tmp_path: Path, *, drop_plan: bool = False) -> Path:
    target = tmp_path / "cell"
    shutil.copytree(template.parent, target)
    if drop_plan:
        for plan in (target / "artifacts" / "debleed").glob("plan_*.json"):
            plan.unlink()
    return target / template.name


def _applied(project_file: Path) -> dict[str, bool]:
    ws = ProjectWorkspace.open(project_file)
    return {t.id: t.debleed is not None for t in ws.project.tracks}


def _history(project_file: Path) -> int:
    return len(ProjectWorkspace.open(project_file).project.history.entries)


def _apply(project_file: Path, **kwargs: Any) -> Any:
    with write_grant(WriteGrantKind.DISPATCHER):
        return AnalysisService(ProjectWorkspace.open(project_file)).apply_debleed_tracks(**kwargs)


def test_preparing_changes_no_track_and_writes_the_plan_last(lab: Path, tmp_path: Path) -> None:
    cell = _cell(lab, tmp_path, drop_plan=True)
    ws = ProjectWorkspace.open(cell)
    prepare_debleed(ws, "DebleedTracks", {"force": False})
    assert _applied(cell) == {"host": False, "guest": False}
    assert not any(t.debleed_disabled for t in ws.project.tracks)
    plan = next((cell.parent / "artifacts" / "debleed").glob("plan_*.json"))
    parsed = DebleedPlan.model_validate_json(plan.read_bytes())
    assert plan.name == f"plan_{parsed.cfg_hash}.json"
    assert any(meta is not None for meta in parsed.tracks.values())
    for meta in parsed.tracks.values():
        assert meta is None or (cell.parent / meta.path).is_file()


def test_apply_sets_exactly_the_planned_metadata(lab: Path, tmp_path: Path) -> None:
    cell = _cell(lab, tmp_path)
    result = _apply(cell)
    ws = ProjectWorkspace.open(cell)
    plan = DebleedPlan.model_validate_json(
        next((cell.parent / "artifacts" / "debleed").glob("plan_*.json")).read_bytes()
    )
    assert result["applied_count"] == sum(1 for m in plan.tracks.values() if m is not None)
    for track in ws.project.tracks:
        assert track.debleed == plan.tracks[track.id]
    assert result["cached_count"] == 0
    assert _apply(cell)["cached_count"] >= 1


def test_apply_without_a_plan_is_stale_and_changes_nothing(lab: Path, tmp_path: Path) -> None:
    cell = _cell(lab, tmp_path, drop_plan=True)
    steps = _history(cell)
    with pytest.raises(CodedValueError) as stale:
        _apply(cell)
    assert stale.value.code == "debleed_stale"
    assert _applied(cell) == {"host": False, "guest": False}
    assert _history(cell) == steps


def _word(ws: ProjectWorkspace) -> None:
    tr = ws.project.transcript_for_source("guest", None)
    assert tr is not None
    tr.words[1].end += 0.1


def _clip(ws: ProjectWorkspace) -> None:
    clip = next(c for c in ws.project.clips if c.track_id == "guest")
    clip.timeline_start += 0.5


def _flip(path: str) -> Callable[[ProjectWorkspace], None]:
    def flip(ws: ProjectWorkspace) -> None:
        target = ws.project.workspace_path() / path
        data = bytearray(target.read_bytes())
        data[-5] ^= 0x55
        target.write_bytes(bytes(data))

    return flip


@pytest.mark.parametrize(
    "change",
    [_word, _clip, _flip("raw/host.wav"), _flip("raw/guest_bed.wav")],
    ids=["word_timing", "clip_offset", "raw_file", "room_tone_bed"],
)
def test_a_change_between_prepare_and_apply_is_stale(
    v2: Path, tmp_path: Path, change: Callable[[ProjectWorkspace], None]
) -> None:
    cell = _cell(v2, tmp_path)
    ws = ProjectWorkspace.open(cell)
    change(ws)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.save()
    steps = _history(cell)
    with pytest.raises(CodedValueError) as stale:
        _apply(cell)
    assert stale.value.code == "debleed_stale"
    assert _applied(cell) == {"host": False, "guest": False}
    assert _history(cell) == steps


def test_a_bypassed_track_leaves_nothing_to_apply(v2: Path, tmp_path: Path) -> None:
    cell = _cell(v2, tmp_path)
    ws = ProjectWorkspace.open(cell)
    guest = ws.project.track_by_id("guest")
    assert guest is not None
    guest.debleed_disabled = True
    outcomes = apply_prepared_debleed(ws.project, load_defaults())
    assert {o.status for o in outcomes} == {"skipped"}
    assert all(t.debleed is None for t in ws.project.tracks)


def test_a_prepare_that_stops_before_the_plan_is_stale_and_redoable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_file, *_ = _build_v2_pipeline_project(tmp_path / "ep")
    ws = ProjectWorkspace.open(project_file)
    _reconcile(ws)
    real = debleed_plan.write_bytes_atomic

    def boom(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(debleed_plan, "write_bytes_atomic", boom)
    with pytest.raises(OSError, match="disk full"):
        prepare_debleed(ws, "DebleedTracks", {"force": False})
    assert any((tmp_path / "ep" / "artifacts" / "debleed").glob("*.wav"))
    with pytest.raises(CodedValueError) as stale:
        _apply(project_file)
    assert stale.value.code == "debleed_stale"
    monkeypatch.setattr(debleed_plan, "write_bytes_atomic", real)
    prepare_debleed(ws, "DebleedTracks", {"force": False})
    assert _apply(project_file)["applied_count"] >= 1


def test_the_commit_does_not_hash_the_recordings_again(
    v2: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cell = _cell(v2, tmp_path)
    prepare_debleed(ProjectWorkspace.open(cell), "DebleedTracks", {"force": False})

    def rehash(*_args: Any, **_kwargs: Any) -> str:
        raise AssertionError("the commit re-hashed a recording")

    monkeypatch.setattr(hashing, "sha256_file", rehash)
    assert _apply(cell)["applied_count"] >= 1


def test_enabling_a_track_with_a_stem_applies_and_clearing_never_runs_the_dsp(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cell = _cell(lab, tmp_path)
    with write_grant(WriteGrantKind.DISPATCHER):
        AnalysisService(ProjectWorkspace.open(cell)).set_track_debleed(
            track_id="host", enabled=False
        )
    assert _applied(cell)["host"] is False

    def no_dsp(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("the DSP ran")

    monkeypatch.setattr(debleed_plan, "run_debleed_dsp", no_dsp)
    ws = ProjectWorkspace.open(cell)
    prepare_debleed(ws, "SetTrackDebleed", {"track_id": "host", "enabled": False})
    prepare_debleed(ws, "SetTrackDebleed", {"track_id": "nobody", "enabled": True})
    with write_grant(WriteGrantKind.DISPATCHER):
        AnalysisService(ProjectWorkspace.open(cell)).set_track_debleed(
            track_id="host", enabled=True
        )
    assert _applied(cell)["host"] is True


def test_enabling_a_track_without_a_stem_never_runs_the_dsp(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cell = _cell(lab, tmp_path, drop_plan=True)
    shutil.rmtree(cell.parent / "artifacts" / "tracks")
    monkeypatch.setattr(debleed_plan, "run_debleed_dsp", lambda *a, **k: pytest.fail("the DSP ran"))
    prepare_debleed(
        ProjectWorkspace.open(cell), "SetTrackDebleed", {"track_id": "guest", "enabled": True}
    )


def _fake_dsp(monkeypatch: pytest.MonkeyPatch) -> tuple[threading.Event, threading.Event]:
    entered, gate = threading.Event(), threading.Event()

    def slow(
        _project: Any,
        live: Any,
        _shas: Any,
        _offsets: Any,
        _rec: Any,
        _cfg: Any,
        _hash: Any,
        _sr: Any,
        _step: Any = None,
    ) -> tuple[str, dict[str, None]]:
        entered.set()
        assert gate.wait(30)
        return "fake", {t.id: None for t, _ in live}

    monkeypatch.setattr(debleed_plan, "run_debleed_dsp", slow)
    return entered, gate


def _snapshot_stays_fast(
    svc: DocumentSyncService, run: Callable[[], Any], entered: Any, gate: Any
) -> None:
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run)
        try:
            assert entered.wait(30)
            started = time.monotonic()
            svc.document_snapshot(projection="shell")
            assert time.monotonic() - started < 0.5
        finally:
            gate.set()
        future.result(60)


def test_studio_snapshots_stay_fast_while_a_held_approve_prepares(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = DocumentSyncService.open(_cell(lab, tmp_path, drop_plan=True))
    item = hold(svc, "DebleedTracks", force=False)
    entered, gate = _fake_dsp(monkeypatch)
    _snapshot_stays_fast(svc, lambda: host(svc, "ApproveEdits", ids=[item]), entered, gate)
    svc.ws.reload()
    assert held_items(svc) == []


def test_studio_snapshots_stay_fast_while_an_off_tool_call_prepares(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cell = _cell(lab, tmp_path, drop_plan=True)
    svc = DocumentSyncService.open(cell)
    _set_review(svc, "off")
    entered, gate = _fake_dsp(monkeypatch)

    def call() -> None:
        with acting_as(HOST_AGENT):
            bleed.debleed_tracks_tool(str(cell), force=False)

    _snapshot_stays_fast(svc, call, entered, gate)


def test_studio_snapshots_stay_fast_while_the_cli_edit_prepares(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cell = _cell(lab, tmp_path, drop_plan=True)
    svc = DocumentSyncService.open(cell)
    entered, gate = _fake_dsp(monkeypatch)

    def run() -> None:
        with write_grant(WriteGrantKind.DISPATCHER):
            AnalysisService(ProjectWorkspace.open(cell)).debleed_tracks()

    _snapshot_stays_fast(svc, run, entered, gate)


def test_a_raw_submit_at_off_with_nothing_prepared_is_stale(lab: Path, tmp_path: Path) -> None:
    svc = DocumentSyncService.open(_cell(lab, tmp_path, drop_plan=True))
    _set_review(svc, "off")
    steps = len(svc.ws.project.history.entries)
    with pytest.raises(CodedValueError) as stale:
        host(svc, "DebleedTracks", force=False)
    assert stale.value.code == "debleed_stale"
    svc.ws.reload()
    assert len(svc.ws.project.history.entries) == steps


def test_a_guest_approval_never_reaches_the_dsp(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = DocumentSyncService.open(_cell(lab, tmp_path, drop_plan=True))
    item = hold(svc, "DebleedTracks", force=False)
    monkeypatch.setattr(held_runs, "prepare_debleed", lambda *a, **k: pytest.fail("prepared"))
    command = DocumentCommand(
        type="ApproveEdits",
        payload={"ids": [item]},
        client_id="g",
        client_seq=None,
        role="editor",
    )
    assert held_runs.prepare_held(svc, command, guest_actor(["review.edit"])) == {}


def test_a_failed_prepare_keeps_the_item_pending_with_its_code(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = DocumentSyncService.open(_cell(lab, tmp_path, drop_plan=True))
    item = hold(svc, "DebleedTracks", force=False)
    steps = len(svc.ws.project.history.entries)

    def boom(*_args: Any, **_kwargs: Any) -> None:
        raise CodedValueError("no room to write", code="disk_full")

    monkeypatch.setattr(held_runs, "prepare_debleed", boom)
    result = host(svc, "ApproveEdits", ids=[item])
    assert [(h["id"], h["code"], h["reason"]) for h in result["held"]] == [
        (item, "disk_full", "no room to write")
    ]
    svc.ws.reload()
    assert [e.id for e in held_items(svc)] == [item]
    assert len(svc.ws.project.history.entries) == steps


def test_a_cached_plan_is_not_recomputed_unless_forced(
    v2: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cell = _cell(v2, tmp_path)
    ws = ProjectWorkspace.open(cell)
    plan_files = list((cell.parent / "artifacts" / "debleed").glob("plan_*.json"))
    assert plan_path(ws.project, plan_files[0].stem.removeprefix("plan_")) == plan_files[0]
    monkeypatch.setattr(debleed_plan, "run_debleed_dsp", lambda *a, **k: pytest.fail("the DSP ran"))
    prepare_project_debleed(ws.project, load_defaults())
    monkeypatch.undo()
    calls: list[int] = []
    real = debleed_plan.run_debleed_dsp

    def spy(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(debleed_plan, "run_debleed_dsp", spy)
    prepare_project_debleed(ws.project, load_defaults(), force=True)
    assert calls == [1]
