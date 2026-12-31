from __future__ import annotations

import builtins
import json
import os
import shutil
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePath, PureWindowsPath
from typing import Any

import pytest

from actors import HOST_AGENT, HOST_PERSON, guest_actor
from hold_support import head_seq, held_items, hold, host, journal
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import debleed_pipeline, debleed_plan
from podcast_mcp.engines.debleed_plan import (
    DebleedPlan,
    apply_prepared_debleed,
    prepare_project_debleed,
)
from podcast_mcp.engines.room_tone_recorded_bed import room_tone_source_id
from podcast_mcp.mcp.tools import bleed
from podcast_mcp.models import SourceRecording, TrackProxy, Transcript, TranscriptWord
from podcast_mcp.models.actor import acting_as
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import AnalysisService
from podcast_mcp.services.document.debleed_prepare import prepare_debleed
from podcast_mcp.services.document_sync import DocumentSyncService, held_runs, proposals
from podcast_mcp.services.document_sync.commands import PROGRAMMATIC_COMMAND, DocumentCommand
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.services.pipeline.config import config_store
from podcast_mcp.util import hashing
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import stamped_sha256
from podcast_mcp.util.progress import CancelledProgress
from test_debleed_pipeline import _build_v2_pipeline_project, _make_lab_bleed_workspace
from test_guest_document_gate import COMMENTER, EDITOR, pending_baseline
from test_held_debleed import _set_review

pytestmark = pytest.mark.agent_review_required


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


def _word_flag(ws: ProjectWorkspace) -> None:
    tr = ws.project.transcript_for_source("guest", None)
    assert tr is not None
    tr.words[1].ignored = not tr.words[1].ignored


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


def _bed_length(ws: ProjectWorkspace) -> None:
    bed = ws.project.track_by_id("guest")
    assert bed is not None and bed.room_tone is not None
    bed.room_tone.duration_sec = 2.0


def _bed_source(ws: ProjectWorkspace) -> None:
    ws.project.sources.append(SourceRecording(id=room_tone_source_id("guest"), path="raw/host.wav"))


@pytest.mark.parametrize(
    "change",
    [
        _word,
        _word_flag,
        _clip,
        _flip("raw/host.wav"),
        _flip("raw/guest_bed.wav"),
        _bed_length,
        _bed_source,
    ],
    ids=[
        "word_timing",
        "word_flag",
        "clip_offset",
        "raw_file",
        "room_tone_bed",
        "bed_length",
        "bed_source",
    ],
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


@pytest.mark.timeout(300)
def test_a_debleed_track_turned_off_and_on_is_debleeded_again(tmp_path: Path) -> None:
    project_file = _make_lab_bleed_workspace(tmp_path)
    ws = ProjectWorkspace.open(project_file)
    raw = ws.project.workspace_path() / "raw"
    shutil.copyfile(raw / "host.wav", raw / "cohost.wav")
    host_track, clip = ws.project.tracks[0], ws.project.clips[0]
    assert host_track.media is not None
    media = host_track.media.model_copy(update={"path": "raw/cohost.wav"})
    ws.project.timeline.tracks.append(
        host_track.model_copy(update={"id": "cohost", "media": media})
    )
    ws.project.timeline.clips.append(
        clip.model_copy(update={"id": "clip_cohost", "track_id": "cohost"})
    )
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.save()
    _stems(ws)
    with write_grant(WriteGrantKind.DISPATCHER):
        AnalysisService(ws).debleed_tracks()
    assert _applied(project_file) == {"host": True, "guest": False, "cohost": True}

    for enabled in (False, True):
        with write_grant(WriteGrantKind.DISPATCHER):
            AnalysisService(ProjectWorkspace.open(project_file)).set_track_debleed(
                track_id="host", enabled=enabled
            )

    assert _applied(project_file) == {"host": True, "guest": False, "cohost": True}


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
        _reuse: Any = None,
    ) -> tuple[str, dict[str, None]]:
        entered.set()
        assert gate.wait(30)
        return "fake", {t.id: None for t, _ in live}

    monkeypatch.setattr(debleed_plan, "run_debleed_dsp", slow)
    return entered, gate


def _snapshot_stays_fast(
    svc: DocumentSyncService,
    run: Callable[[], Any],
    entered: threading.Event,
    gate: threading.Event,
    *,
    snapshot_timeout_sec: float = 5.0,
) -> None:
    # Warm one-time lazy imports/Pydantic setup outside the concurrency window so
    # cold-process startup (~0.66s) is not measured as snapshot lock contention.
    svc.document_snapshot(projection="shell")
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run)
        watchdog: threading.Timer | None = None
        try:
            assert entered.wait(30)
            assert not gate.is_set()
            assert not future.done()
            watchdog = threading.Timer(snapshot_timeout_sec, gate.set)
            watchdog.start()
            started = time.monotonic()
            snapshot = svc.document_snapshot(projection="shell")
            elapsed = time.monotonic() - started
            watchdog.cancel()
            assert not gate.is_set(), f"snapshot waited {elapsed:.2f}s until prepare gate released"
            assert not future.done(), "background prepare finished before snapshot returned"
            assert elapsed < snapshot_timeout_sec
            assert "project" in snapshot
        finally:
            if watchdog is not None:
                watchdog.cancel()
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


def test_snapshot_concurrency_guard_fails_if_snapshot_waits_on_prepare_gate(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = DocumentSyncService.open(_cell(lab, tmp_path, drop_plan=True))
    entered, gate = threading.Event(), threading.Event()
    snapshot_calls = 0
    real_snapshot = svc.document_snapshot

    def blocking_snapshot(*, projection: str = "shell") -> Any:
        nonlocal snapshot_calls
        snapshot_calls += 1
        if snapshot_calls > 1:
            assert gate.wait(5)
        return real_snapshot(projection=projection)

    def blocked_prepare() -> None:
        entered.set()
        assert gate.wait(5)

    monkeypatch.setattr(svc, "document_snapshot", blocking_snapshot)
    with pytest.raises(AssertionError, match="prepare gate"):
        _snapshot_stays_fast(svc, blocked_prepare, entered, gate, snapshot_timeout_sec=0.05)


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
    guest = guest_actor(["review.edit"])
    assert (
        proposals.approve_held(
            svc, command, actor=guest, intent=None, trusted_context=PROGRAMMATIC_COMMAND
        )
        is None
    )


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
    monkeypatch.setattr(debleed_plan, "run_debleed_dsp", lambda *a, **k: pytest.fail("the DSP ran"))
    prepare_project_debleed(ws.project, load_defaults())
    monkeypatch.undo()
    calls: list[int] = []
    real = debleed_plan.run_debleed_dsp

    def spy(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(debleed_plan, "run_debleed_dsp", spy)
    prepare_debleed(ws, "DebleedTracks", {"force": True})
    assert calls == [1]


def _open_dsp(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def quick(_project: Any, live: Any, *args: Any) -> tuple[str, dict[str, None]]:
        calls.append(args[4])
        return "fake", {t.id: None for t, _ in live}

    monkeypatch.setattr(debleed_plan, "run_debleed_dsp", quick)
    return calls


def _bypass(svc: DocumentSyncService, *tracks: str) -> None:
    for track in tracks:
        host(svc, "SetTrackDebleed", track_id=track, enabled=False)


@pytest.mark.parametrize("first", ["MoveClips", "SetTrackDebleed"])
def test_one_approval_applies_a_debleed_after_the_item_that_changes_its_input(
    v2: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    svc = DocumentSyncService.open(_cell(v2, tmp_path, drop_plan=True))
    _stems(svc.ws)
    if first == "SetTrackDebleed":
        _bypass(svc, "host", "guest")
        items = [hold(svc, first, f"on-{t}", track_id=t, enabled=True) for t in ("host", "guest")]
    else:
        clip = next(c.id for c in svc.ws.project.clips if c.track_id == "guest")
        move = {"clip_id": clip, "track_id": "guest", "timeline_start": 0.5}
        items = [hold(svc, first, clips=[move]), hold(svc, "DebleedTracks", force=False)]
        items.append(hold(svc, "SetExpectedSpeakerCount"))
    held = [e.command_proposal.command_type for e in held_items(svc)]
    seq = head_seq(svc)
    calls = _open_dsp(monkeypatch)
    result = host(svc, "ApproveEdits", ids=items)
    assert (result["approved_ids"], result["held"], result["count"]) == (items, [], len(items))
    assert [row["type"] for row in journal(svc, seq)] == [*held, "ApproveEdits"]
    assert len(calls) == 1
    svc.ws.reload()
    assert held_items(svc) == []
    assert not any(t.debleed_disabled for t in svc.ws.project.tracks)


def test_an_edit_during_the_prepare_keeps_the_item_pending_to_approve_again(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cell = _cell(lab, tmp_path, drop_plan=True)
    svc = DocumentSyncService.open(cell)
    item = hold(svc, "DebleedTracks", force=False)
    entered, gate = _fake_dsp(monkeypatch)
    clip = next(c.id for c in svc.ws.project.clips if c.track_id == "guest")
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(host, svc, "ApproveEdits", ids=[item])
        try:
            assert entered.wait(30)
            host(
                DocumentSyncService.open(cell),
                "MoveClips",
                clips=[{"clip_id": clip, "track_id": "guest", "timeline_start": 0.5}],
            )
        finally:
            gate.set()
        (held,) = future.result(60)["held"]
    assert (held["id"], held["code"]) == (item, "pending_edit_changed")
    assert held["reason"].startswith("The project changed")
    assert host(svc, "ApproveEdits", ids=[item])["approved_ids"] == [item]


def test_a_stale_file_is_refused_before_the_dsp(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = DocumentSyncService.open(_cell(lab, tmp_path, drop_plan=True))
    item = hold(svc, "DebleedTracks", force=False)
    calls = _open_dsp(monkeypatch)
    command = DocumentCommand(
        type="ApproveEdits",
        payload={"ids": [item]},
        client_id="h",
        client_seq=None,
        role="editor",
        expected_file={"mtime_ns": 1, "size": 1},
    )
    with pytest.raises(DocumentConflictError):
        svc.submit(command, actor=HOST_PERSON, trusted_context=PROGRAMMATIC_COMMAND)
    assert calls == []


@pytest.mark.parametrize("through", ["approval", "service"])
def test_turning_a_track_back_on_prepares_it_with_the_track_included(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, through: str
) -> None:
    svc = DocumentSyncService.open(_cell(lab, tmp_path, drop_plan=True))
    _bypass(svc, "host")
    calls = _open_dsp(monkeypatch)
    if through == "approval":
        item = hold(svc, "SetTrackDebleed", track_id="host", enabled=True)
        assert host(svc, "ApproveEdits", ids=[item])["held"] == []
    else:
        with write_grant(WriteGrantKind.DISPATCHER):
            AnalysisService(svc.ws).set_track_debleed(track_id="host", enabled=True)
    assert len(calls) == 1
    svc.ws.reload()
    assert not any(t.debleed_disabled for t in svc.ws.project.tracks)


def test_a_recording_that_changes_during_the_dsp_leaves_no_plan_or_audio(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cell = _cell(lab, tmp_path, drop_plan=True)
    out = cell.parent / "artifacts" / "debleed"
    shutil.rmtree(out)
    ws = ProjectWorkspace.open(cell)
    real = debleed_pipeline.apply_hybrid_debleed

    def swapped(*args: Any, **kwargs: Any) -> Any:
        _flip("raw/guest.wav")(ws)
        return real(*args, **kwargs)

    monkeypatch.setattr(debleed_pipeline, "apply_hybrid_debleed", swapped)
    with pytest.raises(CodedValueError) as stale:
        prepare_debleed(ws, "DebleedTracks", {"force": False})
    assert stale.value.code == "debleed_stale"
    assert not list(out.glob("*"))


def test_a_cancelled_prepare_writes_no_plan(lab: Path, tmp_path: Path) -> None:
    cell = _cell(lab, tmp_path, drop_plan=True)
    with pytest.raises(CancelledProgress):
        prepare_debleed(
            ProjectWorkspace.open(cell),
            "DebleedTracks",
            {"force": False},
            cancel_check=lambda: True,
        )
    assert not list((cell.parent / "artifacts" / "debleed").glob("plan_*.json"))


_BAD_PLANS: dict[str, Callable[[dict[str, Any], dict[str, Any]], Any]] = {
    "other_inputs": lambda plan, _meta: plan.update(cfg_hash="0" * 64),
    "track_missing": lambda plan, _meta: plan["tracks"].pop("host"),
    "other_file": lambda _plan, meta: meta.update(path="raw/host.wav"),
    "outside_path": lambda _plan, meta: meta.update(path="../../x.wav"),
    "other_config": lambda _plan, meta: meta.update(config_hash="0" * 64),
    "other_source": lambda _plan, meta: meta.update(source_sha256="0" * 64),
    "wav_gone": lambda _plan, _meta: None,
}


@pytest.mark.parametrize("bad", _BAD_PLANS)
def test_a_plan_that_does_not_match_its_audio_is_stale(lab: Path, tmp_path: Path, bad: str) -> None:
    cell = _cell(lab, tmp_path)
    path = next((cell.parent / "artifacts" / "debleed").glob("plan_*.json"))
    plan = json.loads(path.read_bytes())
    meta = next(m for m in plan["tracks"].values() if m is not None)
    wav = cell.parent / meta["path"]
    _BAD_PLANS[bad](plan, meta)
    path.write_text(json.dumps(plan))
    if bad == "wav_gone":
        wav.unlink()
    with pytest.raises(CodedValueError) as stale:
        _apply(cell)
    assert stale.value.code == "debleed_stale"
    assert _applied(cell) == {"host": False, "guest": False}


def test_a_plan_made_with_other_settings_or_an_older_engine_is_stale(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = ProjectWorkspace.open(_cell(lab, tmp_path)).project
    softer = {**load_defaults(), "debleed": {"max_attenuation_db": 6.0}}
    with pytest.raises(CodedValueError, match="run it again"):
        apply_prepared_debleed(project, softer)
    monkeypatch.setattr(debleed_pipeline, "DEBLEED_ENGINE_REV", "older")
    with pytest.raises(CodedValueError, match="run it again"):
        apply_prepared_debleed(project, load_defaults())


def test_one_track_on_an_older_result_is_not_current(v2: Path, tmp_path: Path) -> None:
    ws = ProjectWorkspace.open(_cell(v2, tmp_path))
    apply_prepared_debleed(ws.project, load_defaults())
    host_track, guest = (ws.project.track_by_id(t) for t in ("host", "guest"))
    assert host_track is not None and guest is not None and guest.debleed is not None
    host_track.debleed = guest.debleed.model_copy(update={"config_hash": "0" * 64})
    outcomes = apply_prepared_debleed(ws.project, load_defaults())
    assert {o.track_id: o.status for o in outcomes} == {"host": "unchanged", "guest": "applied"}
    assert host_track.debleed is None


def test_a_same_size_rewrite_with_its_time_restored_is_hashed_again(tmp_path: Path) -> None:
    path = tmp_path / "a.wav"
    path.write_bytes(b"one")
    first = stamped_sha256(path)
    before = path.stat()
    path.write_bytes(b"two")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert stamped_sha256(path) == hashing.sha256_file(path) != first


def _windows_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        debleed_pipeline,
        "str",
        lambda x="": builtins.str(PureWindowsPath(x) if isinstance(x, PurePath) else x),
        raising=False,
    )


def test_a_debleed_prepared_where_paths_use_backslashes_applies(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cell = _cell(lab, tmp_path, drop_plan=True)
    _windows_paths(monkeypatch)
    prepare_debleed(ProjectWorkspace.open(cell), "DebleedTracks", {"force": False})
    _apply(cell)
    stored = [t.debleed.path for t in ProjectWorkspace.open(cell).project.tracks if t.debleed]
    assert stored
    assert not any("\\" in path for path in stored)


def test_a_stored_backslash_path_still_names_the_prepared_audio(lab: Path, tmp_path: Path) -> None:
    cell = _cell(lab, tmp_path)
    plan = next((cell.parent / "artifacts" / "debleed").glob("plan_*.json"))
    data = json.loads(plan.read_text())
    for meta in filter(None, data["tracks"].values()):
        meta["path"] = meta["path"].replace("/", "\\")
    plan.write_text(json.dumps(data))
    _apply(cell)
    assert any(_applied(cell).values())
    with write_grant(WriteGrantKind.DISPATCHER):
        outcomes = apply_prepared_debleed(ProjectWorkspace.open(cell).project, load_defaults())
    assert "cached" in {o.status for o in outcomes}
    ws = ProjectWorkspace.open(cell)
    for track in ws.project.tracks:
        assert track.debleed is None or debleed_pipeline.current_debleed_path(ws.project, track)


def _suggest_mute(svc: DocumentSyncService) -> str:
    before = {e.id for e in svc.ws.project.edit_decisions}
    _as_commenter(
        svc,
        "SuggestPendingEdit",
        {"track_id": "host", "start": 53.2, "end": 53.6, "edit_type": "mute"},
    )
    (new,) = {e.id for e in svc.ws.project.edit_decisions} - before
    return new


def _as_commenter(svc: DocumentSyncService, command_type: str, payload: dict[str, Any]) -> None:
    command = DocumentCommand(
        type=command_type,  # type: ignore[arg-type]
        payload=payload,
        client_id="guest",
        client_seq=None,
        role="guest",
    )
    svc.submit(command, actor=guest_actor(COMMENTER, "share:s1"), intent="apply")


def _retime(cell: Path, item: str) -> None:
    other = DocumentSyncService.open(cell)
    _as_commenter(
        other,
        "UpdatePendingEdit",
        {
            "id": item,
            "start": 53.1,
            "end": 55.8,
            "snap": False,
            "expected": pending_baseline(other.ws.project, item),
        },
    )


def _resave(item: str) -> Callable[[Path, str], None]:
    def resave(cell: Path, _mute: str) -> None:
        ws = ProjectWorkspace.open(cell)
        edit = next(e for e in ws.project.edit_decisions if e.command_proposal and e.id == item)
        assert edit.command_proposal is not None
        edit.command_proposal = edit.command_proposal.model_copy(
            update={"summary": f"{edit.command_proposal.summary} (changed)"}
        )
        with write_grant(WriteGrantKind.DISPATCHER):
            ws.save()

    return resave


@pytest.mark.parametrize("changed", ["suggestion", "debleed", "later_command"])
def test_an_item_edited_during_the_prepare_stays_pending(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    cell = _cell(lab, tmp_path, drop_plan=True)
    svc = DocumentSyncService.open(cell)
    debleed = hold(svc, "DebleedTracks", force=False)
    mute = _suggest_mute(svc)
    later = hold(svc, "SetExpectedSpeakerCount")
    items = [debleed, mute, later]
    target, edit = {
        "suggestion": (mute, _retime),
        "debleed": (debleed, _resave(debleed)),
        "later_command": (later, _resave(later)),
    }[changed]
    entered, gate = _fake_dsp(monkeypatch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(host, svc, "ApproveEdits", ids=items)
        try:
            assert entered.wait(30)
            edit(cell, mute)
        finally:
            gate.set()
        result = future.result(60)
    assert [(h["id"], h["code"]) for h in result["held"]] == [(target, "pending_edit_changed")]
    assert result["approved_ids"] == [i for i in items if i != target]
    assert result["unknown_ids"] == []
    svc.ws.reload()
    assert [e.id for e in svc.ws.project.edit_decisions if e.id in items] == [target]
    host(svc, "ApproveEdits", ids=[target])
    svc.ws.reload()
    assert target not in {e.id for e in svc.ws.project.edit_decisions}


def _other(command_type: str, **payload: Any) -> Callable[[Path], None]:
    def edit(cell: Path) -> None:
        host(DocumentSyncService.open(cell), command_type, **payload)

    return edit


def _editor_gap(cell: Path) -> None:
    command = DocumentCommand(
        type="InsertGap",
        payload={"at_time": 1.0, "duration_sec": 5.0},
        client_id="ed",
        client_seq=None,
        role="editor",
    )
    DocumentSyncService.open(cell).submit(
        command, actor=guest_actor(EDITOR, "share:ed"), intent="apply"
    )


def _transcribed(cell: Path) -> None:
    ws = ProjectWorkspace.open(cell)
    word = TranscriptWord(text="new", start=1.0, end=1.5)
    ws.project.transcript_data.per_track = [Transcript(track_id="guest", words=[word])]
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.save()


def _staged_setting(cell: Path) -> None:
    config_store().apply_patches(cell, {"debleed": {"max_attenuation_db": 6.0}})


def _proxy_write(cell: Path) -> None:
    ws = ProjectWorkspace.open(cell)
    ws.project.tracks[0].proxy = TrackProxy(hash="a" * 16, chunk_count=1, duration_sec=1.0)
    ws.project.render.reconciliation_stale = True
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.save()


def _approve_across(
    lab: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    meanwhile: Callable[[Path], None],
) -> tuple[DocumentSyncService, list[str], dict[str, Any]]:
    cell = _cell(lab, tmp_path, drop_plan=True)
    svc = DocumentSyncService.open(cell)
    items = [
        hold(svc, "SetTrackFader", track_id="host", fader_db=-2.0),
        hold(svc, "DebleedTracks", force=False),
        hold(svc, "InsertGap", at_time=30.0),
    ]
    entered, gate = _fake_dsp(monkeypatch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(host, svc, "ApproveEdits", ids=items)
        try:
            assert entered.wait(30)
            meanwhile(cell)
        finally:
            gate.set()
        result = future.result(60)
    svc.ws.reload()
    return svc, items, result


_CHANGES = {
    "editor_timeline": _editor_gap,
    "transcript": _transcribed,
    "track": _other("SetTrackFader", track_id="guest", fader_db=-3.0),
    "processing": _other("AddEffect", track_id="guest", effect="highpass"),
    "staged_setting": _staged_setting,
}


@pytest.mark.parametrize("change", _CHANGES)
def test_a_project_change_during_the_prepare_leaves_every_later_item_pending(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    svc, items, result = _approve_across(lab, tmp_path, monkeypatch, _CHANGES[change])
    first, *later = items
    assert [(h["id"], h["code"]) for h in result["held"]] == [
        (item, "pending_edit_changed") for item in later
    ]
    assert all(h["reason"].startswith("The project changed") for h in result["held"])
    assert (result["approved_ids"], result["count"]) == ([first], 1)
    assert [e.id for e in held_items(svc)] == later
    again = host(svc, "ApproveEdits", ids=later)
    assert (again["approved_ids"], again["held"]) == (later, [])


_HARMLESS = {
    "comment": _other("AddComment", body="note", author="host", timeline_start=1.0),
    "suggestion": lambda cell: _suggest_mute(DocumentSyncService.open(cell)) and None,
    "derived_write": _proxy_write,
}


@pytest.mark.parametrize("change", _HARMLESS)
def test_a_write_no_later_item_applies_to_does_not_hold_the_approval(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    _, items, result = _approve_across(lab, tmp_path, monkeypatch, _HARMLESS[change])
    assert (result["approved_ids"], result["held"]) == (items, [])


def _filler(start: float, end: float, **extra: Any) -> dict[str, Any]:
    entry = {"track_id": "host", "start": start, "end": end, "reason": "filler: um"}
    return {**entry, "applied": False, **extra}


def _pending(svc: DocumentSyncService) -> list[tuple[str, float, float]]:
    svc.ws.reload()
    return [(e.id, e.start, e.end) for e in svc.ws.project.edit_decisions if not e.command_proposal]


def _plan_filler(cell: Path, start: float, end: float, *, review_required: bool) -> None:
    other = DocumentSyncService.open(cell)
    host(other, "ApplyEditPlan", edits=[_filler(start, end)], review_required=review_required)


def _retime_filler(cell: Path) -> None:
    other = DocumentSyncService.open(cell)
    ((item, _, _),) = _pending(other)
    host(
        other,
        "UpdatePendingEdit",
        id=item,
        start=49.2,
        end=56.0,
        snap=False,
        expected=pending_baseline(other.ws.project, item),
    )


def _reject_filler(cell: Path) -> None:
    other = DocumentSyncService.open(cell)
    host(other, "RejectEdits", ids=[_pending(other)[0][0]])


def _approve_around_filler(
    lab: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    meanwhile: Callable[[Path], None],
    *,
    later: Callable[[Path], tuple[str, dict[str, Any]]] = lambda cell: ("ApplyAutoEdits", {}),
    name_the_filler: bool = False,
    setup: Callable[[Path], None] = lambda cell: None,
) -> tuple[DocumentSyncService, list[str], dict[str, Any]]:
    cell = _cell(lab, tmp_path, drop_plan=True)
    setup(cell)
    svc = DocumentSyncService.open(cell)
    command_type, payload = later(cell)
    items = [hold(svc, "DebleedTracks", force=False), hold(svc, command_type, **payload)]
    _plan_filler(cell, 57.2, 57.6, review_required=False)
    ((filler, _, _),) = _pending(svc)
    if name_the_filler:
        items.append(filler)
    entered, gate = _fake_dsp(monkeypatch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(host, svc, "ApproveEdits", ids=items)
        try:
            assert entered.wait(30)
            meanwhile(cell)
        finally:
            gate.set()
        result = future.result(60)
    svc.ws.reload()
    return svc, items, result


_PENDING_CHANGES = {
    "retime": _retime_filler,
    "new_auto": lambda cell: _plan_filler(cell, 49.2, 51.6, review_required=False),
    "reject": _reject_filler,
    "new_generated_review": lambda cell: _plan_filler(cell, 49.2, 51.6, review_required=True),
    "word_list": _other("AddGlossaryEntry", heard="sharecutt", corrected="Sharecut"),
}


@pytest.mark.parametrize("change", _PENDING_CHANGES)
def test_a_change_to_what_a_later_replay_reads_leaves_the_items_pending(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    svc, items, result = _approve_around_filler(
        lab, tmp_path, monkeypatch, _PENDING_CHANGES[change]
    )
    assert [(h["id"], h["code"]) for h in result["held"]] == [
        (item, "pending_edit_changed") for item in items
    ]
    assert (result["approved_ids"], result["count"]) == ([], 0)
    assert svc.ws.project.editorial.edit_log == []


def test_a_named_pending_edit_retimed_during_the_prepare_holds_every_item(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, items, result = _approve_around_filler(
        lab, tmp_path, monkeypatch, _retime_filler, name_the_filler=True
    )
    assert [h["id"] for h in result["held"]] == items
    assert result["held"][-1]["reason"].startswith("This edit changed")
    assert _pending(svc) == [(items[-1], 49.2, 56.0)]


@pytest.mark.parametrize(
    "change", [None, "suggestion", "comment"], ids=["nothing", "suggestion", "comment"]
)
def test_an_approval_around_pending_edits_is_not_held_by_harmless_writes(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str | None
) -> None:
    meanwhile = _HARMLESS[change] if change else lambda cell: None
    svc, items, result = _approve_around_filler(lab, tmp_path, monkeypatch, meanwhile)
    assert (result["approved_ids"], result["held"]) == (items, [])
    assert [r.operation for r in svc.ws.project.editorial.edit_log].count("apply_prefix_edits") == 1


def _comment(cell: Path) -> str:
    return ProjectWorkspace.open(cell).project.review.comments[0].id


def _reply(cell: Path) -> None:
    other = DocumentSyncService.open(cell)
    host(other, "AddReply", comment_id=_comment(cell), body="wait", author="guest")


def test_a_reply_on_a_thread_a_held_item_resolves_keeps_the_items_pending(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, items, result = _approve_around_filler(
        lab,
        tmp_path,
        monkeypatch,
        _reply,
        later=lambda cell: ("ResolveComment", {"comment_id": _comment(cell), "by": "host"}),
        setup=_other("AddComment", body="cut?", author="host", timeline_start=1.0),
    )
    assert [h["id"] for h in result["held"]] == items


def test_a_snapshot_renamed_during_the_prepare_keeps_the_items_pending(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def rename(cell: Path) -> None:
        saved = ProjectWorkspace.open(cell).project.history.snapshots[0]
        host(DocumentSyncService.open(cell), "RenameSnapshot", snapshot_id=saved.id, name="b")

    _, items, result = _approve_around_filler(
        lab, tmp_path, monkeypatch, rename, setup=_other("SaveSnapshot", name="a")
    )
    assert [h["id"] for h in result["held"]] == items


@pytest.mark.parametrize(
    ("make_it_idle", "why"),
    [
        (_other("SetTrackDebleed", track_id="guest", enabled=False), "track bypass enabled"),
        (
            lambda cell: config_store().apply_patches(cell, {"debleed": {"enabled": False}}),
            "disabled in config",
        ),
    ],
)
def test_a_held_debleed_with_nothing_to_run_on_stays_pending_and_says_why(
    lab: Path, tmp_path: Path, make_it_idle: Callable[[Path], Any], why: str
) -> None:
    cell = _cell(lab, tmp_path)
    svc = DocumentSyncService.open(cell)
    item = hold(svc, "DebleedTracks", force=False)
    make_it_idle(cell)
    result = host(svc, "ApproveEdits", ids=[item])
    assert [(h["id"], h["code"]) for h in result["held"]] == [(item, "replay_not_applied")]
    assert why in result["held"][0]["reason"]
    assert (result["approved_ids"], result["count"]) == ([], 0)
    svc.ws.reload()
    assert [e.id for e in held_items(svc)] == [item]
