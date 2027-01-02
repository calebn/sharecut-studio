"""A copied project plays its cleaned recordings, not the raw ones they were made from."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.align_accept_status import alignment_drift_report
from podcast_mcp.edits.pipeline_restorers import apply_and_archive_debleed
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.engines.debleed_pipeline import current_debleed_path
from podcast_mcp.engines.gate_fill import current_gate_fill_path, fill_gate_holes
from podcast_mcp.engines.timeline_render import render_track_from_timeline
from podcast_mcp.models import EpisodeProject, TrackRole
from podcast_mcp.pipeline.steps import write_export_qc
from podcast_mcp.project.io import copy_relocated_workspace
from podcast_mcp.project.store import WriteGrantKind, load_project, save_project, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import AnalysisService, EditService
from podcast_mcp.services.document_sync.projection_assembler import build_track_views
from podcast_mcp.util.tracks import missing_cleaned_files
from sign_off_helpers import keep
from test_debleed_pipeline import _make_lab_bleed_workspace
from test_gate_fill import _defaults, _gated_track, _project


def _rendered(project_file: Path, track_id: str) -> bytes:
    project = load_project(project_file)
    track = project.track_by_id(track_id)
    out = project_file.parent / "out.wav"
    return render_track_from_timeline(project, track, out, defaults=load_defaults()).read_bytes()


def test_a_copy_keeps_its_bleed_removal(tmp_path: Path) -> None:
    source = _make_lab_bleed_workspace(tmp_path)
    track_id = _debleed(ProjectWorkspace.open(source))

    copy = copy_relocated_workspace(source, tmp_path / "copy", name="Copy")
    project = load_project(copy)
    path = current_debleed_path(project, project.track_by_id(track_id))
    assert path is not None and path.is_relative_to(copy.parent)
    assert _rendered(copy, track_id) == _rendered(source, track_id)


def test_a_copy_keeps_the_filled_gaps_of_a_gated_guest(tmp_path: Path) -> None:
    project = _project(tmp_path / "ep", _gated_track())
    project.ensure_dirs()
    fill_gate_holes(project, _defaults())
    source = save_project(project)

    copy = copy_relocated_workspace(source, tmp_path / "copy", name="Copy")
    copied = load_project(copy)
    path = current_gate_fill_path(copied, copied.track_by_id("guest"))
    assert path is not None and path.is_relative_to(copy.parent)
    assert _rendered(copy, "guest") == _rendered(source, "guest")


@pytest.mark.refine_gate
def test_a_copy_keeps_the_transcript_check_that_approving_a_cut_waits_for(tmp_path: Path) -> None:
    source = _make_lab_bleed_workspace(tmp_path)
    copied = load_project(copy_relocated_workspace(source, tmp_path / "before", name="Before"))
    assert not REFINE_GATE.is_clear(copied)

    reviewed = load_project(source)
    REFINE_GATE.mark_done(reviewed, source="user")
    keep(reviewed)
    copied = load_project(copy_relocated_workspace(source, tmp_path / "after", name="After"))
    assert REFINE_GATE.is_clear(copied)
    assert not alignment_drift_report(copied, defaults=load_defaults())["issues"]


def _debleed(ws: ProjectWorkspace) -> str:
    with write_grant(WriteGrantKind.DISPATCHER):
        rows = AnalysisService(ws).debleed_tracks()["tracks"]
    return next(row["track_id"] for row in rows if row["span_count"])


def test_a_missing_file_is_told_until_it_is_made_again(tmp_path: Path) -> None:
    ws = ProjectWorkspace.open(_make_lab_bleed_workspace(tmp_path))
    track_id = _debleed(ws)

    def told() -> tuple[list[str], list[str]]:
        view = next(view for view in build_track_views(ws) if view.id == track_id)
        told = write_export_qc(ws.project, defaults=load_defaults())["warnings"]
        return view.missing_cleaned_files, [text for text in told if "file is missing" in text]

    assert told() == ([], [])
    shutil.rmtree(ws.path.parent / "artifacts" / "debleed")
    names, warnings = told()
    assert names == ["debleed"]
    assert len(warnings) == 1 and "bleed removal" in warnings[0]
    music = ws.project.track_by_id(track_id).model_copy(update={"role": TrackRole.MUSIC})
    assert missing_cleaned_files(ws.project, music) == []

    _debleed(ws)
    assert told() == ([], [])


def test_going_back_to_a_file_that_a_copy_lacks_is_refused(tmp_path: Path) -> None:
    ws = ProjectWorkspace.open(_make_lab_bleed_workspace(tmp_path))
    track_id = _debleed(ws)
    first = ws.project.track_by_id(track_id).debleed
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before", "after", lambda project: _another_run(project, track_id))
    (record,) = ws.project.editorial.edit_log[-1:]

    copy = ProjectWorkspace.open(copy_relocated_workspace(ws.path, tmp_path / "copy", name="Copy"))
    with write_grant(WriteGrantKind.DISPATCHER):
        refused = EditService(copy).revert_applied([record.id])
        assert [row["code"] for row in refused["conflicts"]] == ["cleaned_file_missing"]
        assert EditService(ws).revert_applied([record.id])["conflicts"] == []
    assert ws.project.track_by_id(track_id).debleed == first


def _another_run(project: EpisodeProject, track_id: str) -> None:
    track = project.track_by_id(track_id)
    earlier = track.debleed
    path = project.workspace_path() / earlier.path
    shutil.copyfile(path, path.with_name("later.wav"))
    later = earlier.model_copy(update={"path": f"{Path(earlier.path).parent.as_posix()}/later.wav"})
    track.debleed = later
    apply_and_archive_debleed(project, [(track, earlier, later)])


@pytest.mark.parametrize("stored", ["../secret.wav", "artifacts/../../secret.wav", "{abs}"])
def test_a_path_out_of_the_project_is_not_followed(tmp_path: Path, stored: str) -> None:
    secret = tmp_path / "secret.wav"
    secret.write_bytes(b"private")
    source = save_project(_project(tmp_path / "ep", _gated_track()))
    data = json.loads(source.read_text(encoding="utf-8"))
    fill = {"path": stored.format(abs=secret)}
    data["timeline"]["tracks"][0]["debleed"] = fill
    source.write_text(json.dumps(data), encoding="utf-8")

    copy = copy_relocated_workspace(source, tmp_path / "deep" / "copy")
    assert [p for p in (tmp_path / "deep").rglob("*") if p.name == "secret.wav"] == []
    assert copy.is_file()
