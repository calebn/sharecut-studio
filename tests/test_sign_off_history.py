"""The refine and align sign-offs are part of the project, so History undoes them (#3125)."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

from actors import HOST_AGENT, HOST_PERSON
from fixtures.command_samples import build_fixture_project
from hold_support import agent_command, host_reply
from podcast_mcp.edits.align_accept_status import ALIGN_GATE, current_plan_digest
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.models import EpisodeProject, load_project
from podcast_mcp.models.actor import acting_as, author_of
from podcast_mcp.project.history.diff import diff_snapshots
from podcast_mcp.project.history.summary import format_history_group_title, summarize_diff
from podcast_mcp.project.io import copy_relocated_workspace
from podcast_mcp.project.store import (
    WriteGrantKind,
    history_index_path,
    read_history_index,
    snapshot_from_project,
    write_grant,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import AlignAcceptService, HistoryService
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.media import TranscriptRefineService

GATES = {"refine": REFINE_GATE, "align": ALIGN_GATE}
SERVICES = {"refine": TranscriptRefineService, "align": AlignAcceptService}
RUN_STATE = "run_review_state"

# The pipeline's steps and long jobs save outside the dispatcher.
pytestmark = pytest.mark.unscoped_ok


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = build_fixture_project(tmp_path_factory.mktemp("sign-offs") / "template")
    with acting_as(HOST_PERSON):
        ws = ProjectWorkspace.open(path)
        ws.mutate("before review off", "after review off", _review_off)
    return path


def _review_off(project: EpisodeProject) -> None:
    project.meta.agent_review = "off"


@pytest.fixture
def episode(template: Path, tmp_path: Path) -> Path:
    return shutil.copytree(template.parent, tmp_path / "ep") / template.name


def _status(path: Path, gate: str) -> str:
    project = load_project(path)
    return GATES[gate].report(project, ProjectWorkspace.open(path).effective_config())["status"]


def _head(path: Path) -> Any:
    history = load_project(path).history
    return history.entries[history.cursor]


def _gate_files(path: Path) -> dict[str, bytes]:
    return {f.name: f.read_bytes() for f in (path.parent / "artifacts").glob("*_status.json")}


def _undo(path: Path) -> None:
    with acting_as(HOST_PERSON):
        ProjectWorkspace.open(path).undo()


def _redo(path: Path) -> None:
    with acting_as(HOST_PERSON):
        ProjectWorkspace.open(path).redo()


def _host_marks_done(path: Path, gate: str) -> None:
    with acting_as(HOST_PERSON):
        SERVICES[gate](ProjectWorkspace.open(path)).mark_done(notes="host", source="user")


def _cut(path: Path) -> None:
    def cut(project: EpisodeProject) -> None:
        project.clips[0].source_end = 9.0

    with acting_as(HOST_PERSON):
        ProjectWorkspace.open(path).mutate("before cut", "after cut", cut)


def _run(path: Path, write: Any, name: str = "step") -> None:
    """One step of a pipeline run: it records ``after <name>``."""
    with acting_as(HOST_PERSON):
        ProjectWorkspace.open(path).mutate(f"before {name}", f"after {name}", write)


@pytest.mark.parametrize("gate", ["refine", "align"])
def test_an_assistants_sign_off_is_a_step_the_host_can_undo(gate: str, episode: Path) -> None:
    svc = DocumentSyncService.open(episode)
    project = svc.ws.project
    before_edit_head = project.history.edit_head_id()

    svc.submit(
        agent_command(
            svc,
            "StampReviewGate",
            gate=gate,
            expected_fingerprint=GATES[gate].fingerprint(project),
            **({"expected_plan_digest": current_plan_digest(project)} if gate == "align" else {}),
        ),
        actor=HOST_AGENT,
    )

    head = _head(episode)
    assert (head.operation, head.author) == ("stamp_review_gate", author_of(HOST_AGENT))
    assert _status(episode, gate) == "done"
    assert load_project(episode).history.edit_head_id() == before_edit_head
    assert _gate_files(episode) == {}

    host_reply(svc, "UndoHistory", expected_head_id=head.id)
    assert _status(episode, gate) == "pending"

    _redo(episode)
    assert _status(episode, gate) == "done"


@pytest.mark.parametrize("gate", ["refine", "align"])
@pytest.mark.parametrize(
    ("status", "label"), [("done", "after mark {} done"), ("waived", "after waive {}")]
)
def test_an_assistants_step_is_labelled_as_a_persons(
    gate: str, status: str, label: str, episode: Path
) -> None:
    with acting_as(HOST_PERSON):
        service = SERVICES[gate](ProjectWorkspace.open(episode))
        if status == "done":
            service.mark_done(source="user")
        else:
            service.waive(reason="ship it", source="user")
    assert _head(episode).label == label.format(gate)
    _undo(episode)

    svc = DocumentSyncService.open(episode)
    project = svc.ws.project
    svc.submit(
        agent_command(
            svc,
            "StampReviewGate",
            gate=gate,
            status=status,
            text="ship it",
            expected_fingerprint=GATES[gate].fingerprint(project),
            **({"expected_plan_digest": current_plan_digest(project)} if gate == "align" else {}),
        ),
        actor=HOST_AGENT,
    )

    assert _head(episode).label == label.format(gate)


@pytest.mark.parametrize(
    ("gate", "status", "title"),
    [
        ("refine", "done", "Marked the transcript check done"),
        ("refine", "waived", "Skipped the transcript check"),
        ("align", "done", "Marked the alignment check done"),
        ("align", "waived", "Skipped the alignment check"),
    ],
)
def test_history_titles_a_sign_off_in_plain_words(
    gate: str, status: str, title: str, episode: Path
) -> None:
    with acting_as(HOST_PERSON):
        ws = ProjectWorkspace.open(episode)
        if status == "done":
            SERVICES[gate](ws).mark_done(source="user")
        else:
            SERVICES[gate](ws).waive(reason="ship it", source="user")

        groups = HistoryService(ProjectWorkspace.open(episode)).list_entries().groups

    assert groups[-1].title == title


@pytest.mark.parametrize(
    ("operation", "title"),
    [
        ("episode_setup", "Changed a review check"),
        ("run_review_state", "Updated the review checks"),
    ],
)
@pytest.mark.parametrize("kind", ["mutation", "snapshot"])
def test_history_titles_a_review_change_in_plain_words(
    operation: str, title: str, kind: str
) -> None:
    shown = format_history_group_title(kind=kind, label="after step", operation=operation)

    assert shown == title


@pytest.mark.parametrize("gate", ["refine", "align"])
def test_a_persons_waiver_is_a_step_too(gate: str, episode: Path) -> None:
    _host_marks_done(episode, gate)
    with acting_as(HOST_PERSON):
        SERVICES[gate](ProjectWorkspace.open(episode)).waive(reason="ship it", source="user")
    assert (_status(episode, gate), _head(episode).author) == ("waived", "host")

    _undo(episode)

    assert _status(episode, gate) == "done"


@pytest.mark.parametrize("gate", ["refine", "align"])
def test_a_repeat_that_only_changes_the_time_writes_nothing(gate: str, episode: Path) -> None:
    _host_marks_done(episode, gate)
    saved, head = episode.read_bytes(), _head(episode).id

    for _ in range(3):
        _run(episode, lambda p: GATES[gate].mark_done(p, source="user", notes="host"))

    assert _head(episode).id == head
    assert episode.read_bytes() == saved


def test_an_older_episodes_sign_off_is_read_and_comes_back_on_undo(episode: Path) -> None:
    project = load_project(episode)
    project.ensure_dirs()
    old = {
        "status": "done",
        "updated_at": "2026-01-01T00:00:00+00:00",
        "source": "user",
        "notes": "checked in 2.39",
        "transcript_fingerprint": REFINE_GATE.fingerprint(project),
    }
    REFINE_GATE.path(project).write_text(json.dumps(old), encoding="utf-8")
    raw = json.loads(episode.read_bytes())
    raw["version"] = "2.39"
    episode.write_text(json.dumps(raw), encoding="utf-8")
    files = _gate_files(episode)
    assert _status(episode, "refine") == "done"

    with acting_as(HOST_PERSON):
        TranscriptRefineService(ProjectWorkspace.open(episode)).waive(reason="later", source="user")
    assert _status(episode, "refine") == "waived"
    assert _gate_files(episode) == files
    _undo(episode)

    assert REFINE_GATE.load(load_project(episode)) == old
    assert _gate_files(episode) == files


@pytest.mark.parametrize("gate", ["refine", "align"])
def test_a_runs_own_reset_is_passed_over_by_undo_and_keeps_redo(gate: str, episode: Path) -> None:
    _cut(episode)
    _run(episode, lambda p: GATES[gate].mark_pending(p, notes="one"))
    _run(episode, lambda p: GATES[gate].mark_pending(p, notes="two"))
    assert _head(episode).operation == RUN_STATE

    _undo(episode)

    assert load_project(episode).clips[0].source_end == 10.0
    total = len(load_project(episode).history.entries)
    _run(episode, lambda p: GATES[gate].mark_pending(p, notes="three"))
    assert len(load_project(episode).history.entries) == total
    _redo(episode)
    after = load_project(episode)
    assert after.clips[0].source_end == 9.0
    assert GATES[gate].load(after)["notes"] == "two"
    assert not after.history.can_redo()


def _old_file_done(path: Path, gate: str, source: str = "user") -> None:
    """A done that an older build left beside the project, which holds no record."""
    project = load_project(path)
    project.ensure_dirs()
    record = GATES[gate].mark_done(project, source=source)
    GATES[gate].path(project).write_text(json.dumps(record), encoding="utf-8")


def _unattended_waiver(gate: str) -> Any:
    return lambda p: GATES[gate].mark_waived(p, reason="unattended pipeline", source="unattended")


@pytest.mark.parametrize("gate", ["refine", "align"])
@pytest.mark.parametrize("person_done", [_host_marks_done, _old_file_done])
@pytest.mark.parametrize("write", ["pending", "unattended"])
def test_a_run_that_resets_a_persons_check_is_a_step_of_its_own(
    gate: str, person_done: Any, write: str, episode: Path
) -> None:
    _cut(episode)
    person_done(episode, gate)

    _run(episode, GATES[gate].mark_pending if write == "pending" else _unattended_waiver(gate))

    assert _head(episode).operation == "episode_setup"
    assert not _head(episode).edits_the_episode
    _undo(episode)
    assert _status(episode, gate) == "done"
    assert load_project(episode).clips[0].source_end == 9.0


@pytest.mark.parametrize("gate", ["refine", "align"])
def test_a_reset_after_undo_still_records_over_an_older_files_done(
    gate: str, episode: Path
) -> None:
    _old_file_done(episode, gate)
    _cut(episode)
    _undo(episode)

    _run(episode, GATES[gate].mark_pending)

    assert _head(episode).operation == "episode_setup"
    _undo(episode)
    assert _status(episode, gate) == "done"


@pytest.mark.parametrize(("gate", "source"), [("refine", "precorrect"), ("align", "align")])
def test_a_reset_of_a_runs_own_older_file_is_passed_over_by_undo(
    gate: str, source: str, episode: Path
) -> None:
    _cut(episode)
    _old_file_done(episode, gate, source)

    _run(episode, GATES[gate].mark_pending)

    assert _head(episode).operation == RUN_STATE
    _undo(episode)
    assert load_project(episode).clips[0].source_end == 10.0


@pytest.mark.parametrize("gate", ["refine", "align"])
def test_a_persons_sign_off_during_a_run_wins_the_merge(gate: str, episode: Path) -> None:
    with acting_as(HOST_PERSON):
        job = ProjectWorkspace.open(episode)
        job.checkpoint()
        GATES[gate].mark_pending(job.project, notes="the run")
        _host_marks_done(episode, gate)

        job.save_merged(history_label="after run")

    assert _status(episode, gate) == "done"


def test_a_copy_keeps_the_transcript_check_and_drops_the_alignment_one(
    episode: Path, tmp_path: Path
) -> None:
    _host_marks_done(episode, "refine")
    _host_marks_done(episode, "align")

    copy = copy_relocated_workspace(episode, tmp_path / "copy")

    assert set(load_project(copy).setup.sign_offs) == {"refine"}
    assert set(load_project(episode).setup.sign_offs) == {"refine", "align"}


def test_the_download_drops_the_alignment_sign_off(episode: Path) -> None:
    from podcast_mcp.project.archive import project_archive

    _host_marks_done(episode, "refine")
    _host_marks_done(episode, "align")

    data, _ = project_archive(episode)

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        saved = json.loads(archive.read(episode.name))
    assert set(saved["setup"]["sign_offs"]) == {"refine"}


def test_a_sign_off_fails_no_video_export_and_no_proxy(episode: Path) -> None:
    from podcast_mcp.engines.source_proxy_audio import _audible_state
    from podcast_mcp.services.pipeline.export_variant import capture_variant_checkpoint

    project = load_project(episode)
    checkpoint = capture_variant_checkpoint(project)
    heard = _audible_state(project.model_dump_json())

    REFINE_GATE.mark_done(project, source="user")

    assert capture_variant_checkpoint(project).other_state == checkpoint.other_state
    assert _audible_state(project.model_dump_json()) == heard


def test_the_history_preview_names_the_check_that_changed(episode: Path) -> None:
    project = load_project(episode)
    REFINE_GATE.mark_done(project, source="user")
    done = snapshot_from_project(project)
    REFINE_GATE.mark_pending(project)
    ALIGN_GATE.mark_waived(project, reason="secret reason", source="user")

    lines = summarize_diff(diff_snapshots(done, snapshot_from_project(project)))

    assert lines == ["Alignment check: waiting to waived", "Transcript check: done to waiting"]


def _workspace_files(path: Path) -> dict[str, bytes]:
    """The project file, History's index and every gate file."""
    root = path.parent
    files = [path, root / "history" / "index.json", *root.glob("artifacts/*_status.json")]
    return {str(f.relative_to(root)): f.read_bytes() for f in files}


_KILLED = 77
_MARK_DONE_AND_DIE = """
import os, sys
from podcast_mcp.models.actor import HostPerson, acting_as
from podcast_mcp.project import store
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import TranscriptRefineService

store.save_project = lambda *args, **kwargs: os._exit(int(sys.argv[2]))
with acting_as(HostPerson("cli", "crash")):
    TranscriptRefineService(ProjectWorkspace.open(sys.argv[1])).mark_done(source="user")
"""


def _commit_raises(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr("podcast_mcp.project.store.save_project", fail)
        with pytest.raises(OSError, match="disk full"):
            _host_marks_done(path, "refine")


def _process_dies(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    argv = [sys.executable, "-c", _MARK_DONE_AND_DIE, str(path), str(_KILLED)]
    run = subprocess.run(argv, capture_output=True, text=True, timeout=300, check=False)
    assert run.returncode == _KILLED, run.stderr


@pytest.mark.parametrize("fail", [_commit_raises, _process_dies])
def test_a_sign_off_that_never_commits_leaves_no_step(
    fail: Any, episode: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failure lands after the step's snapshot is written and before the project is saved."""
    before = _workspace_files(episode)
    steps = [e.id for e in load_project(episode).history.entries]

    fail(episode, monkeypatch)

    reopened = ProjectWorkspace.open(episode).project
    assert [e.id for e in reopened.history.entries] == steps
    assert reopened.setup.sign_offs == {}
    after = _workspace_files(episode)
    if fail is _commit_raises:
        assert after == before
    else:  # History's index is ahead of the project, and the next commit rewrites it
        assert after.pop("history/index.json") != before.pop("history/index.json")
        assert after == before

    _host_marks_done(episode, "refine")
    assert read_history_index(history_index_path(reopened)) == load_project(episode).history
    _undo(episode)
    assert _status(episode, "refine") == "pending"


def test_a_project_with_no_sign_off_writes_no_setup(episode: Path) -> None:
    assert "setup" not in json.loads(episode.read_bytes())


def test_studio_undoes_the_sign_off_then_the_edit_it_came_with(minimal_project) -> None:
    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app

    client = TestClient(create_app())
    path = str(minimal_project)
    waive = {"path": path, "reason": "Cut anyway"}

    waived = client.post("/api/transcript/refine/waive", json=waive).json()
    renamed = _rename(minimal_project)
    checked = client.post("/api/transcript/refine/done", json={"path": path}).json()
    again = client.post("/api/transcript/refine/done", json={"path": path}).json()

    assert checked["history_head_id"] and again["history_head_id"] is None
    for head in (checked["history_head_id"], renamed, waived["history_head_id"]):
        with write_grant(WriteGrantKind.DISPATCHER):
            ws = ProjectWorkspace.open(minimal_project)
            assert ws.project.history.head_id() == head
            ws.undo()
    assert load_project(minimal_project).setup.sign_offs == {}


def _rename(path) -> str:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(path)
        ws.mutate(
            "before rename",
            "after rename",
            lambda project: setattr(project.meta, "name", "Renamed"),
            operation="test",
            params={},
        )
    return ws.project.history.head_id()
