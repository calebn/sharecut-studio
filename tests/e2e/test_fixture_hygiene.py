from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from podcast_mcp.models import load_project
from podcast_mcp.project.store import ProjectStore, WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.pipeline.service import PipelineService

pytestmark = pytest.mark.e2e

_COMMITTED = Path(__file__).resolve().parents[1] / "fixtures" / "aligned_dialogue"


def test_e2e_workspace_relocated_away_from_committed_tree(e2e_workspace: Path) -> None:
    """Copied workspaces must not point back at the committed fixture tree."""
    proj = load_project(e2e_workspace)
    ws = proj.workspace_path()

    assert ws == e2e_workspace.parent.resolve()
    assert ws != _COMMITTED.resolve()
    assert _COMMITTED.resolve() not in ws.parents


def test_e2e_workspace_writes_stay_in_tmp(e2e_workspace: Path) -> None:
    """A project commit lands in the tmp copy, never the committed tree."""
    committed = {p.relative_to(_COMMITTED) for p in _COMMITTED.rglob("*") if p.is_file()}
    committed_project = (_COMMITTED / "episode.sharecut").read_bytes()
    proj = load_project(e2e_workspace)
    proj.meta.name = "hygiene probe"

    with write_grant(WriteGrantKind.DISPATCHER):
        ProjectStore(e2e_workspace).commit(proj)

    assert load_project(e2e_workspace).meta.name == "hygiene probe"
    assert (_COMMITTED / "episode.sharecut").read_bytes() == committed_project
    assert {p.relative_to(_COMMITTED) for p in _COMMITTED.rglob("*") if p.is_file()} == committed


def test_raw_e2e_seed_keeps_track_state_on_first_envelope_save(tmp_path: Path) -> None:
    fixture = _COMMITTED / "episode.sharecut"
    original = fixture.read_bytes()
    data = json.loads(original)
    data["meta"]["workspace_dir"] = str(tmp_path)
    project_path = tmp_path / "episode.sharecut"
    project_path.write_text(json.dumps(data))
    shutil.copytree(_COMMITTED / "objects", tmp_path / "objects")
    before = data["timeline"]["tracks"]

    workspace = ProjectWorkspace.open(project_path)
    points = [
        {"id": "start", "time": 0.0, "value": 1.0},
        {"id": "middle", "time": 30.0, "value": 1.0},
        {"id": "end", "time": 60.0, "value": 1.0},
    ]
    assert PipelineService(workspace).set_envelope("reference", points) == 3

    saved = json.loads(project_path.read_text())
    assert fixture.read_bytes() == original
    assert saved["mix"]["automation_envelopes"] == [
        {"track_id": "reference", "parameter": "volume", "points": points}
    ]
    assert saved["timeline"]["tracks"] == before
