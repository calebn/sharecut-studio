"""The refine and align sign-offs are part of the project, so History undoes them (#3125)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from fixtures.command_samples import build_fixture_project
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.models import load_project
from podcast_mcp.models.episode_setup import EpisodeSetup, SignOff


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_fixture_project(tmp_path_factory.mktemp("sign-offs") / "template")


def test_an_older_episodes_sign_off_is_read_until_the_project_holds_one(
    template: Path, tmp_path: Path
) -> None:
    path = shutil.copytree(template.parent, tmp_path / "ep") / template.name
    project = load_project(path)
    old = {"status": "done", "source": "user", "transcript_fingerprint": "f"}
    REFINE_GATE.path(project).write_text(json.dumps(old), encoding="utf-8")
    raw = json.loads(path.read_bytes())
    raw["version"] = "2.39"
    path.write_text(json.dumps(raw), encoding="utf-8")

    project = load_project(path)
    assert REFINE_GATE.load(project) == old

    project.setup = EpisodeSetup(
        sign_offs={
            "refine": SignOff(status="pending", updated_at="t", source="user", fingerprint="f")
        }
    )
    record = REFINE_GATE.load(project)
    assert record is not None and record["status"] == "pending"
    assert record["transcript_fingerprint"] == "f"
