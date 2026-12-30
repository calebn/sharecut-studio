"""Exporting an episode through Studio, and one with nothing left to play."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.export.episode import refuse_when_all_is_cut
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.app import recent_projects as recent
from podcast_mcp.services.document_sync import submit_host_command_result
from podcast_mcp.services.jobs import Job
from podcast_mcp.services.pipeline import PipelineService
from podcast_mcp.util.coded_error import CodedValueError


def _episode(path: Path, sample_wav: Path) -> ProjectWorkspace:
    ws = ProjectWorkspace.open(path)
    project = ws.project
    raw = project.workspace_path() / "raw" / "host.wav"
    raw.parent.mkdir(exist_ok=True)
    raw.write_bytes(sample_wav.read_bytes())
    media = MediaAsset(path="raw/host.wav", duration_sec=2.0)
    project.tracks = [Track(id="t0", label="Host", role=TrackRole.DIALOGUE, media=media)]
    project.clips = [Clip(id="c0", track_id="t0", source_start=0, source_end=2.0, timeline_start=0)]
    project.timeline.duration_sec = 2.0
    save_project(project, ws.path)
    ws.reload()
    return ws


def _export(path: Path) -> Job:
    app = create_app()
    response = TestClient(app).post("/api/export/deliverables", json={"path": str(path)})
    assert response.status_code == 200, response.text
    jobs = app.state.jobs
    return jobs.wait(jobs.get_job(response.json()["job_id"]), timeout=60)


def test_home_says_delivered_until_the_next_edit(minimal_project: Path, sample_wav: Path) -> None:
    ws = _episode(minimal_project, sample_wav)
    recent.record_recent(ws.path)
    assert recent.recent_project_cards(None)[0]["chip"]["text"] == "Not started"
    assert _export(minimal_project).status == "ok"
    card = recent.recent_project_cards(None)[0]
    assert card["stage"] == "deliver"
    assert card["chip"]["text"].startswith("Delivered ")
    cut = {"start": 0.5, "end": 1.0, "mode": "ripple", "override_audio_checks": True}
    submit_host_command_result(minimal_project, "CutRange", cut, client_id="ui")
    assert recent.recent_project_cards(None)[0]["chip"]["text"] == "Edited"


@pytest.mark.parametrize("mode", ["gap", "ripple"])
def test_an_export_with_everything_cut_is_refused(
    minimal_project: Path, sample_wav: Path, mode: str
) -> None:
    ws = _episode(minimal_project, sample_wav)
    cut = {
        "start": 0,
        "end": 2.0,
        "mode": mode,
        "use_inaudible_opt": False,
        "override_audio_checks": True,
    }
    submit_host_command_result(minimal_project, "CutRange", cut, client_id="ui")
    ws.reload()
    assert ws.project.clips == []
    job = _export(minimal_project)
    assert job.status == "error"
    assert "Everything in this episode is cut" in str(job.error)
    with pytest.raises(CodedValueError, match="Everything in this episode is cut"):
        PipelineService(ws).export_part(0, 1.5)
    assert not list(ws.project.export_dir().glob("*"))


def test_a_track_that_never_had_clips_still_exports(
    minimal_project: Path, sample_wav: Path
) -> None:
    project = _episode(minimal_project, sample_wav).project
    project.clips = []
    refuse_when_all_is_cut(project)  # The recording plays whole.
    pasted = Track(id="t1", label="Pasted", role=TrackRole.DIALOGUE, timeline_empty=True)
    project.tracks.append(pasted)
    refuse_when_all_is_cut(project)
    project.tracks = [pasted]
    with pytest.raises(CodedValueError, match="Everything in this episode is cut"):
        refuse_when_all_is_cut(project)
