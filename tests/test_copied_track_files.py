"""A copied project plays its cleaned recordings, not the raw ones they were made from."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.debleed_pipeline import current_debleed_path
from podcast_mcp.engines.gate_fill import current_gate_fill_path, fill_gate_holes
from podcast_mcp.engines.timeline_render import render_track_from_timeline
from podcast_mcp.project.io import copy_relocated_workspace
from podcast_mcp.project.store import WriteGrantKind, load_project, save_project, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import AnalysisService
from test_debleed_pipeline import _make_lab_bleed_workspace
from test_gate_fill import _defaults, _gated_track, _project


def _rendered(project_file: Path, track_id: str) -> bytes:
    project = load_project(project_file)
    track = project.track_by_id(track_id)
    out = project_file.parent / "out.wav"
    return render_track_from_timeline(project, track, out, defaults=load_defaults()).read_bytes()


def test_a_copy_keeps_its_bleed_removal(tmp_path: Path) -> None:
    source = _make_lab_bleed_workspace(tmp_path)
    with write_grant(WriteGrantKind.DISPATCHER):
        rows = AnalysisService(ProjectWorkspace.open(source)).debleed_tracks()["tracks"]
    track_id = next(row["track_id"] for row in rows if row["status"] == "applied")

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
