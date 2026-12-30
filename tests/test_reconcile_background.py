from __future__ import annotations

import logging
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from podcast_mcp.engines.reconciliation_state import (
    audio_state_fingerprint,
    mark_reconciliation_fresh,
    mark_reconciliation_stale,
    reconciliation_is_stale,
)
from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.pipeline import reconcile_background as rb
from podcast_mcp.util.project_state import project_file_revision, render_lock

_STARTED: list[_ManualThread] = []


class _ManualThread:
    def __init__(self, target, args=(), **_kwargs) -> None:
        self.target = target
        self.args = args

    def start(self) -> None:
        _STARTED.append(self)

    def run(self) -> None:
        self.target(*self.args)


@pytest.fixture(autouse=True)
def _manual_threads(monkeypatch):
    _STARTED.clear()
    monkeypatch.setattr(rb, "threading", SimpleNamespace(Thread=_ManualThread))
    rb._running.clear()
    rb._again.clear()
    yield
    rb._running.clear()
    rb._again.clear()


def _add_dialogue(p) -> None:
    p.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=12.0),
        )
    )
    p.clips.append(
        Clip(id="c_host", track_id="host", source_start=0.0, source_end=12.0, timeline_start=0.0)
    )


def _stale_workspace(project: Path) -> tuple[ProjectWorkspace, str]:
    ws = ProjectWorkspace.open(project)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before", "after", _add_dialogue)
    ws = ProjectWorkspace.open(project)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before", "after", mark_reconciliation_stale)
    ws = ProjectWorkspace.open(project)
    return ws, audio_state_fingerprint(ws.project, defaults=ws.effective_config())


def _fake_reconcile(calls: list[str]):
    def fake(p, *, force, defaults, **_kwargs):
        calls.append("reconcile")
        mark_reconciliation_fresh(p, defaults=defaults)
        return {"status_updates": 0}

    return fake


def _is_stale(project: Path) -> bool:
    ws = ProjectWorkspace.open(project)
    return reconciliation_is_stale(ws.project, defaults=ws.effective_config())


def test_background_reconcile_freshens_the_project_under_the_render_preview_operation(
    minimal_project, monkeypatch
) -> None:
    _ws, fp = _stale_workspace(minimal_project)
    calls: list[str] = []
    monkeypatch.setattr(
        "podcast_mcp.edits.transcript_reconcile.maybe_auto_reconcile", _fake_reconcile(calls)
    )

    operations: list[str | None] = []
    real_mutate = ProjectWorkspace.mutate

    def spy(self, *args, **kwargs):
        operations.append(kwargs.get("operation"))
        return real_mutate(self, *args, **kwargs)

    monkeypatch.setattr(ProjectWorkspace, "mutate", spy)

    rb.reconcile_in_background(Path(minimal_project), fp)
    assert rb.reconcile_pending(Path(minimal_project))
    _STARTED[0].run()

    assert calls == ["reconcile"]
    assert operations == ["render_preview"]
    assert not _is_stale(minimal_project)
    assert not rb.reconcile_pending(Path(minimal_project))


def test_background_reconcile_failure_leaves_the_project_stale_without_raising(
    minimal_project, monkeypatch, caplog
) -> None:
    _ws, fp = _stale_workspace(minimal_project)

    def boom(*_args, **_kwargs):
        raise RuntimeError("reconcile failed")

    monkeypatch.setattr("podcast_mcp.edits.transcript_reconcile.maybe_auto_reconcile", boom)

    with caplog.at_level(logging.WARNING):
        rb.reconcile_in_background(Path(minimal_project), fp)
        _STARTED[0].run()

    assert _is_stale(minimal_project)
    assert not rb.reconcile_pending(Path(minimal_project))
    assert "could not reconcile" in caplog.text


def _spy_mutations(monkeypatch) -> tuple[list[str | None], list[str]]:
    from podcast_mcp.services.document_sync import DocumentSyncService

    operations: list[str | None] = []
    notified: list[str] = []
    real_mutate = ProjectWorkspace.mutate
    real_publish = DocumentSyncService._publish_applied

    def spy(self, *args, **kwargs):
        operations.append(kwargs.get("operation"))
        return real_mutate(self, *args, **kwargs)

    def spy_publish(self, *args, **kwargs):
        notified.append("notified")
        return real_publish(self, *args, **kwargs)

    monkeypatch.setattr(ProjectWorkspace, "mutate", spy)
    monkeypatch.setattr(DocumentSyncService, "_publish_applied", spy_publish)
    return operations, notified


def _history_length(project: Path) -> int:
    return len(ProjectWorkspace.open(project).project.history.entries)


def test_background_reconcile_skips_when_the_audio_state_changed_since_the_render(
    minimal_project, monkeypatch
) -> None:
    _ws, fp = _stale_workspace(minimal_project)
    ws = ProjectWorkspace.open(minimal_project)

    def edit(p) -> None:
        p.clips[0].fade_in_ms = 250

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before", "after", edit)
    ws = ProjectWorkspace.open(minimal_project)
    assert audio_state_fingerprint(ws.project, defaults=ws.effective_config()) != fp
    calls: list[str] = []
    monkeypatch.setattr(
        "podcast_mcp.edits.transcript_reconcile.maybe_auto_reconcile", _fake_reconcile(calls)
    )
    entries = _history_length(minimal_project)
    operations, notified = _spy_mutations(monkeypatch)

    rb.reconcile_in_background(Path(minimal_project), fp)
    _STARTED[0].run()

    assert calls == []
    assert operations == []
    assert notified == ["notified"]
    assert _history_length(minimal_project) == entries
    assert _is_stale(minimal_project)


def test_background_reconcile_does_nothing_when_already_fresh(minimal_project, monkeypatch) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    defaults = ws.effective_config()
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before", "after", lambda p: mark_reconciliation_fresh(p, defaults=defaults))
    ws = ProjectWorkspace.open(minimal_project)
    fp = audio_state_fingerprint(ws.project, defaults=defaults)
    calls: list[str] = []
    monkeypatch.setattr(
        "podcast_mcp.edits.transcript_reconcile.maybe_auto_reconcile", _fake_reconcile(calls)
    )
    entries = _history_length(minimal_project)
    revision = project_file_revision(ws.project)
    operations, notified = _spy_mutations(monkeypatch)

    rb.reconcile_in_background(Path(minimal_project), fp)
    _STARTED[0].run()

    assert calls == []
    assert operations == []
    assert notified == ["notified"]
    assert _history_length(minimal_project) == entries
    assert project_file_revision(ProjectWorkspace.open(minimal_project).project) == revision
    assert not _is_stale(minimal_project)


def test_an_edit_landing_after_the_check_is_not_reconciled_or_marked_fresh(
    minimal_project, monkeypatch
) -> None:
    from podcast_mcp.services.document_sync import DocumentSyncService
    from podcast_mcp.services.pipeline.service import PipelineService

    _ws, fp = _stale_workspace(minimal_project)
    calls: list[str] = []
    monkeypatch.setattr(
        "podcast_mcp.edits.transcript_reconcile.maybe_auto_reconcile", _fake_reconcile(calls)
    )
    real_mutate_render = PipelineService._mutate_render_preview
    landed: list[str] = []

    def edit(p) -> None:
        p.clips[0].fade_in_ms = 250

    def mutate_after_an_edit(self, fn):
        if not landed:
            landed.append("edit")
            other = ProjectWorkspace.open(minimal_project)
            with write_grant(WriteGrantKind.DISPATCHER):
                other.mutate("before", "after", edit)
        return real_mutate_render(self, fn)

    monkeypatch.setattr(PipelineService, "_mutate_render_preview", mutate_after_an_edit)
    notified: list[str] = []
    real_publish = DocumentSyncService._publish_applied

    def spy_publish(self, *args, **kwargs):
        notified.append("notified")
        return real_publish(self, *args, **kwargs)

    monkeypatch.setattr(DocumentSyncService, "_publish_applied", spy_publish)

    rb.reconcile_in_background(Path(minimal_project), fp)
    _STARTED[0].run()

    assert landed == ["edit"]
    assert calls == []
    assert notified == ["notified"]
    ws = ProjectWorkspace.open(minimal_project)
    assert audio_state_fingerprint(ws.project, defaults=ws.effective_config()) != fp
    assert ws.project.reconciliation_stale is True
    assert _is_stale(minimal_project)


def test_a_failed_thread_start_leaves_nothing_pending_and_is_logged(
    minimal_project, monkeypatch, caplog
) -> None:
    class _Refusing:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(rb, "threading", SimpleNamespace(Thread=_Refusing))
    path = Path(minimal_project)

    with caplog.at_level(logging.WARNING):
        rb.reconcile_in_background(path, "fp")

    assert not rb.reconcile_pending(path)
    assert rb._again == {}
    assert "could not start" in caplog.text

    monkeypatch.setattr(rb, "threading", SimpleNamespace(Thread=_ManualThread))
    rb.reconcile_in_background(path, "fp")
    assert rb.reconcile_pending(path)
    assert len(_STARTED) == 1


def test_a_long_burst_of_reruns_loops_instead_of_recursing(minimal_project, monkeypatch) -> None:
    path = Path(minimal_project)
    seen: list[str] = []

    def fake_once(_path, fingerprint):
        seen.append(fingerprint)
        if len(seen) < 3000:
            rb.reconcile_in_background(path, f"fp{len(seen)}")

    monkeypatch.setattr(rb, "_reconcile_once", fake_once)

    rb.reconcile_in_background(path, "fp0")
    _STARTED[0].run()

    assert len(seen) == 3000
    assert seen[-1] == "fp2999"
    assert not rb.reconcile_pending(path)


def test_calls_while_one_runs_coalesce_into_one_rerun(minimal_project, monkeypatch) -> None:
    _ws, fp = _stale_workspace(minimal_project)
    seen: list[str] = []

    def fake_once(_path, fingerprint):
        seen.append(fingerprint)

    monkeypatch.setattr(rb, "_reconcile_once", fake_once)

    rb.reconcile_in_background(Path(minimal_project), fp)
    rb.reconcile_in_background(Path(minimal_project), "second")
    rb.reconcile_in_background(Path(minimal_project), "third")
    assert len(_STARTED) == 1
    _STARTED[0].run()

    assert seen == [fp, "third"]
    assert not rb.reconcile_pending(Path(minimal_project))


def test_background_reconcile_waits_while_the_render_lock_is_held_elsewhere(
    minimal_project, monkeypatch
) -> None:
    ws, fp = _stale_workspace(minimal_project)
    calls: list[str] = []
    monkeypatch.setattr(
        "podcast_mcp.edits.transcript_reconcile.maybe_auto_reconcile", _fake_reconcile(calls)
    )
    holding = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with render_lock(ws.project):
            holding.set()
            release.wait(timeout=10)

    holder = threading.Thread(target=hold)
    holder.start()
    assert holding.wait(timeout=5)
    rb.reconcile_in_background(Path(minimal_project), fp)
    worker = threading.Thread(target=_STARTED[0].run)
    worker.start()
    try:
        worker.join(timeout=0.5)
        assert worker.is_alive()
        assert calls == []
    finally:
        release.set()
        holder.join(timeout=5)
    worker.join(timeout=10)

    assert calls == ["reconcile"]
    assert not _is_stale(minimal_project)


def _record_pushes(monkeypatch, path: Path) -> list[bool]:
    pushed: list[bool] = []
    monkeypatch.setattr(
        "podcast_mcp.services.document_sync.notify_document_changed",
        lambda _path, **_kwargs: pushed.append(rb.reconcile_pending(path)),
    )
    return pushed


def test_the_thread_pushes_once_when_it_writes_and_is_not_pending_then(
    minimal_project, monkeypatch
) -> None:
    path = Path(minimal_project)
    _ws, fp = _stale_workspace(minimal_project)
    monkeypatch.setattr(
        "podcast_mcp.edits.transcript_reconcile.maybe_auto_reconcile", _fake_reconcile([])
    )
    pushed = _record_pushes(monkeypatch, path)

    rb.reconcile_in_background(path, fp)
    _STARTED[0].run()

    assert pushed == [False]


def test_the_thread_pushes_once_when_the_fingerprint_no_longer_matches(
    minimal_project, monkeypatch
) -> None:
    path = Path(minimal_project)
    _stale_workspace(minimal_project)
    pushed = _record_pushes(monkeypatch, path)

    rb.reconcile_in_background(path, "not-the-fingerprint")
    _STARTED[0].run()

    assert pushed == [False]
    assert _is_stale(minimal_project)


def test_the_thread_pushes_once_when_the_reconcile_raises(minimal_project, monkeypatch) -> None:
    path = Path(minimal_project)
    _ws, fp = _stale_workspace(minimal_project)

    def boom(*_args, **_kwargs):
        raise RuntimeError("reconcile failed")

    monkeypatch.setattr("podcast_mcp.edits.transcript_reconcile.maybe_auto_reconcile", boom)
    pushed = _record_pushes(monkeypatch, path)

    rb.reconcile_in_background(path, fp)
    _STARTED[0].run()

    assert pushed == [False]


def test_a_rerun_still_pushes_only_once(minimal_project, monkeypatch) -> None:
    path = Path(minimal_project)
    seen: list[str] = []
    monkeypatch.setattr(rb, "_reconcile_once", lambda _path, fingerprint: seen.append(fingerprint))
    pushed = _record_pushes(monkeypatch, path)

    rb.reconcile_in_background(path, "first")
    rb.reconcile_in_background(path, "second")
    _STARTED[0].run()

    assert seen == ["first", "second"]
    assert pushed == [False]


def test_a_failed_push_is_logged_and_never_raises(minimal_project, monkeypatch, caplog) -> None:
    path = Path(minimal_project)
    monkeypatch.setattr(rb, "_reconcile_once", lambda _path, _fingerprint: None)

    def boom(_path, **_kwargs):
        raise RuntimeError("socket closed")

    monkeypatch.setattr("podcast_mcp.services.document_sync.notify_document_changed", boom)

    with caplog.at_level(logging.WARNING):
        rb.reconcile_in_background(path, "fp")
        _STARTED[0].run()

    assert "could not push" in caplog.text
    assert not rb.reconcile_pending(path)


def test_a_reservation_is_pending_before_any_thread_exists_and_starts_one_on_demand(
    minimal_project,
) -> None:
    path = Path(minimal_project)

    assert rb.reserve_reconcile(path, "fp") is True
    assert rb.reconcile_pending(path)
    assert _STARTED == []

    rb.start_reserved_reconcile(path, "fp")

    assert len(_STARTED) == 1
    assert rb.reconcile_pending(path)


def test_a_second_reserve_coalesces_into_the_running_reservation(minimal_project) -> None:
    path = Path(minimal_project)
    assert rb.reserve_reconcile(path, "first") is True

    assert rb.reserve_reconcile(path, "second") is False

    assert rb._again == {rb._key(path): "second"}


def test_a_failed_start_after_a_reservation_releases_pending_and_pushes_once(
    minimal_project, monkeypatch
) -> None:
    class _Refusing:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    path = Path(minimal_project)
    pushed = _record_pushes(monkeypatch, path)
    monkeypatch.setattr(rb, "threading", SimpleNamespace(Thread=_Refusing))
    assert rb.reserve_reconcile(path, "fp")
    rb.reserve_reconcile(path, "newer")

    rb.start_reserved_reconcile(path, "fp")

    assert not rb.reconcile_pending(path)
    assert rb._again == {}
    assert pushed == [False]


def test_the_thread_releases_pending_and_pushes_when_it_dies_of_a_base_exception(
    minimal_project, monkeypatch
) -> None:
    path = Path(minimal_project)

    def die(_path, _fingerprint):
        raise SystemExit

    monkeypatch.setattr(rb, "_reconcile_once", die)
    pushed = _record_pushes(monkeypatch, path)
    rb.reconcile_in_background(path, "fp")
    rb.reserve_reconcile(path, "again")

    with pytest.raises(SystemExit):
        _STARTED[0].run()

    assert not rb.reconcile_pending(path)
    assert rb._again == {}
    assert pushed == [False]
