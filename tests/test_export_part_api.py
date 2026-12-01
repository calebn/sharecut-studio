"""The Part range on the export route and job; the render itself is tested in test_export_part."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.engines.mastering import MasterTarget
from podcast_mcp.export.names import sanitize_export_stem
from podcast_mcp.export.part import PartExport, PartRequest
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.jobs import JobManager
from podcast_mcp.services.pipeline import AudioExportResult, ExportTarget, PipelineService

CODE = "x-sharecut-error-code"


@pytest.fixture
def project(minimal_project: Path) -> Path:
    loaded = load_project(minimal_project)
    loaded.timeline.duration_sec = 60.0
    save_project(loaded, minimal_project)
    return minimal_project


def _post(project: Path, **body):
    return TestClient(create_app()).post(
        "/api/export/deliverables", json={"path": str(project), **body}
    )


@pytest.mark.parametrize(
    "range_",
    [
        {"start_s": 10, "end_s": 10},
        {"start_s": 10, "end_s": 5},
        {"start_s": 10, "end_s": 10.9},
        {"start_s": -1, "end_s": 20},
        {"start_s": 10, "end_s": 61},
    ],
)
def test_a_range_outside_the_timeline_or_under_a_second_is_a_400(project, range_) -> None:
    res = _post(project, range=range_)

    assert (res.status_code, res.headers[CODE]) == (400, "export_range_invalid")


def test_an_end_before_the_start_says_so(project) -> None:
    res = _post(project, range={"start_s": 10, "end_s": 5})

    assert "end must be after the start" in res.text


def test_a_range_with_a_named_target_is_a_400(project) -> None:
    res = _post(project, range={"start_s": 5, "end_s": 20}, target="podcast")

    assert (res.status_code, res.headers[CODE]) == (400, "export_range_target_conflict")


def test_an_unknown_range_field_is_refused(project) -> None:
    assert _post(project, range={"start_s": 5, "end_s": 20, "frm": 1}).status_code == 422


def test_a_valid_range_starts_a_part_job_and_reports_the_part(project, monkeypatch) -> None:
    calls: list[tuple] = []

    def export_part(
        self, start_s, end_s, formats=None, *, name=None, overwrite=False, cancel_check=None
    ):
        calls.append((start_s, end_s, formats, name, overwrite))
        return PartExport(
            3,
            name or "Show - Part 3",
            start_s,
            end_s,
            [Path("export/Show - Part 3.mp3")],
            {"integrated_lufs": -16.0},
            [],
            MasterTarget(),
            ["Show - Part 3.srt"],
        )

    monkeypatch.setattr(PipelineService, "export_part", export_part)
    app = create_app()
    res = TestClient(app).post(
        "/api/export/deliverables",
        json={
            "path": str(project),
            "range": {"start_s": 5, "end_s": 20, "name": "Show - Part 3", "overwrite": True},
            "formats": [{"ext": "mp3"}],
        },
    )

    assert res.status_code == 200
    job = app.state.jobs.get_job(res.json()["job_id"])
    app.state.jobs.wait(job, timeout=10)
    snapshot = job.snapshot()
    assert (job.kind, job.status) == ("export", "ok")
    assert job.config == {
        "formats": [{"ext": "mp3"}],
        "target": None,
        "range": {"start_s": 5.0, "end_s": 20.0, "name": "Show - Part 3", "overwrite": True},
    }
    assert calls == [(5.0, 20.0, [{"ext": "mp3"}], "Show - Part 3", True)]
    assert snapshot["result"]["file_ids"] == ["Show - Part 3.mp3"]
    assert snapshot["result"]["part"]["number"] == 3
    assert snapshot["result"]["part"]["name"] == "Show - Part 3"
    assert snapshot["result"]["part"]["replaced"] == ["Show - Part 3.srt"]
    assert snapshot["result"]["part"]["master"]["target_integrated_lufs"] == -16.0


def test_an_export_without_a_range_keeps_its_job_config_and_path(project, monkeypatch) -> None:
    monkeypatch.setattr(
        PipelineService,
        "export_audio",
        lambda self, formats=None, **_k: AudioExportResult([Path("export/x.wav")], None),
    )
    parts: list[object] = []
    monkeypatch.setattr(PipelineService, "export_part", lambda self, *a, **k: parts.append(a))
    manager = JobManager()

    job = manager.start_export(project, formats=[{"ext": "wav"}])
    manager.wait(job, timeout=10)

    assert job.config == {"formats": [{"ext": "wav"}], "target": None}
    assert parts == [] and job.status == "ok"


def test_the_job_manager_refuses_a_range_with_a_target(project) -> None:
    with pytest.raises(ValueError, match="canonical target") as refused:
        JobManager().start_export(
            project, target=ExportTarget.PODCAST, range=PartRequest(5.0, 20.0)
        )

    assert refused.value.code == "export_range_target_conflict"  # type: ignore[attr-defined]


def test_a_busy_slot_is_still_a_409_for_a_range(project, monkeypatch) -> None:
    from podcast_mcp.services.jobs import JobSlotBusyError

    def busy(self, *_a, **_k):
        raise JobSlotBusyError("busy")

    monkeypatch.setattr(JobManager, "start_export", busy)
    res = _post(project, range={"start_s": 5, "end_s": 20})

    assert res.status_code == 409


def _plant(project: Path, *names: str) -> None:
    export_dir = load_project(project).export_dir()
    export_dir.mkdir(parents=True, exist_ok=True)
    for name in names:
        (export_dir / name).write_bytes(b"old")


def _jobs_started(monkeypatch) -> list[object]:
    started: list[object] = []
    monkeypatch.setattr(JobManager, "start_export", lambda self, *a, **k: started.append(k))
    return started


def test_an_invalid_name_is_a_400(project, monkeypatch) -> None:
    started = _jobs_started(monkeypatch)

    res = _post(project, range={"start_s": 5, "end_s": 20, "name": "a/b"})

    assert (res.status_code, res.headers[CODE]) == (400, "export_part_name_invalid")
    assert started == []


def test_an_existing_name_is_a_409_and_starts_no_job(project, monkeypatch) -> None:
    _plant(project, "Interview.srt")
    started = _jobs_started(monkeypatch)

    res = _post(project, range={"start_s": 5, "end_s": 20, "name": "Interview"})

    assert (res.status_code, res.headers[CODE]) == (409, "export_part_name_exists")
    assert "Interview.srt" in res.text and str(project) not in res.text
    assert started == []


@pytest.mark.parametrize("overwrite", [False, True])
def test_the_episode_stem_is_a_409_even_with_overwrite(project, monkeypatch, overwrite) -> None:
    stem = sanitize_export_stem(load_project(project).name)
    started = _jobs_started(monkeypatch)

    res = _post(project, range={"start_s": 5, "end_s": 20, "name": stem, "overwrite": overwrite})

    assert (res.status_code, res.headers[CODE]) == (409, "export_part_name_reserved")
    assert started == []


def test_overwrite_lets_an_existing_name_start_a_job(project, monkeypatch) -> None:
    _plant(project, "Interview.srt")
    started = _jobs_started(monkeypatch)
    # start_export is a stub that returns None; the route then fails on the snapshot.
    with pytest.raises(AttributeError):
        _post(project, range={"start_s": 5, "end_s": 20, "name": "Interview", "overwrite": True})

    assert started == [
        {"formats": None, "target": None, "range": PartRequest(5.0, 20.0, "Interview", True)}
    ]


def test_overwrite_without_a_name_is_accepted(project, monkeypatch) -> None:
    started = _jobs_started(monkeypatch)
    with pytest.raises(AttributeError):
        _post(project, range={"start_s": 5, "end_s": 20, "overwrite": True})

    assert started == [
        {"formats": None, "target": None, "range": PartRequest(5.0, 20.0, None, True)}
    ]
