from __future__ import annotations

import errno
import os
import shutil
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.engines.models.whisper import persist_whisper_model
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole, load_project, save_project
from podcast_mcp.services.app.recent_projects import recent_project_cards, record_recent
from podcast_mcp.services.collaboration.share_registry import SqliteShareRegistry
from podcast_mcp.services.jobs import Job, JobManager
from podcast_mcp.services.jobs import setup_runs as queue_module
from podcast_mcp.services.jobs.setup_runs import SetupRunQueue
from podcast_mcp.services.pipeline import PipelineService, config_store
from podcast_mcp.util.model_missing import ModelMissing
from podcast_mcp.util.progress import CancelledProgress


@pytest.fixture
def imported_project(minimal_project: Path) -> Path:
    project = load_project(minimal_project)
    project.tracks = [
        Track(
            id="host", label="Host", role=TrackRole.DIALOGUE, media=MediaAsset(path="raw/host.wav")
        )
    ]
    project.clips = [
        Clip(id="host-clip", track_id="host", source_start=0, source_end=1, timeline_start=0)
    ]
    save_project(project, minimal_project)
    return minimal_project


def test_import_intent_stays_pending_until_ready_and_starts_without_a_page(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    path = tmp_path / "setup-runs.json"
    queue = SetupRunQueue(jobs, path)
    missing = ModelMissing(
        id="whisper",
        model="small.en",
        label="Transcription",
        purpose="Transcribe audio",
        size="250 MB",
        size_bytes=None,
        command="podcast bootstrap",
        state="missing",
    )
    ready = False
    calls = []

    def require_whisper(**kwargs):
        if not ready:
            raise missing

    def start(project_path, **opts):
        calls.append((project_path, opts))
        return Job(id="first-run", kind="pipeline", status="ok")

    monkeypatch.setattr(queue_module, "ensure_whisper_cached_for_run", require_whisper)
    monkeypatch.setattr(queue_module, "ensure_word_aligner_for_run", lambda *_args, **_kw: None)
    monkeypatch.setattr(jobs, "start", start)
    queue.enqueue(imported_project)
    queue.enqueue(imported_project)

    reopened = SetupRunQueue(jobs, path)
    reopened._dispatch(threading.Event())
    assert reopened.waiting(imported_project)
    assert calls == []
    record_recent(imported_project)
    [card] = recent_project_cards(jobs, waiting_for_setup=reopened.waiting)
    assert card["stage"] == "prepare"
    assert card["chip"]["text"] == "Waiting for setup"

    ready = True
    reopened._dispatch(threading.Event())
    reopened._dispatch(threading.Event())
    assert not queue.waiting(imported_project)
    assert [project_path for project_path, _ in calls] == [imported_project]


def test_setup_queue_waits_for_the_existing_pipeline_slot(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    queue = SetupRunQueue(jobs, tmp_path / "setup-runs.json")
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: False)
    queue.enqueue(imported_project)
    jobs._job = Job(
        id="other", kind="pipeline", status="running", project_path=str(tmp_path / "other.sharecut")
    )

    def must_not_check_model(**kwargs):
        pytest.fail("a busy slot must not try to start another episode")

    monkeypatch.setattr(queue_module, "_models_ready", must_not_check_model)
    queue._dispatch(threading.Event())
    assert queue.waiting(imported_project)


def test_setup_run_admission_and_status_share_the_served_episode(
    imported_project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: False)
    app = create_app(served_project=imported_project, host_mcp=False)
    client = TestClient(app, client=("127.0.0.1", 5000))

    assert not client.get("/api/pipeline/status").json().get("waiting_for_setup")
    res = client.post("/api/pipeline/setup-run", json={"path": str(imported_project)})
    assert res.status_code == 202
    assert res.json() == {"queued": True}
    assert client.get("/api/pipeline/status").json()["waiting_for_setup"] is True
    manual = client.post("/api/pipeline/run", json={"path": str(imported_project)})
    assert manual.status_code == 409
    assert manual.headers["x-sharecut-error-code"] == "pipeline_setup_waiting"


def test_pinned_studio_does_not_start_another_hosts_queued_episode(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    path = tmp_path / "setup-runs.json"
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: False)
    SetupRunQueue(jobs, path).enqueue(imported_project)
    other = SetupRunQueue(jobs, path, initial_project=tmp_path / "other.sharecut")

    def must_not_start(*args, **kwargs):
        pytest.fail("a different pinned host must not attempt the queued run")

    monkeypatch.setattr(queue_module, "_models_ready", must_not_start)
    other._dispatch(threading.Event())
    assert not other.waiting(imported_project)


def test_pinned_studio_resumes_its_home_import_after_restarting(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    path = tmp_path / "setup-runs.json"
    launch_project = tmp_path / "pinned.sharecut"
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: False)
    initial = SetupRunQueue(jobs, path, initial_project=launch_project)
    assert initial.enqueue(imported_project)
    reopened = SetupRunQueue(jobs, path, initial_project=launch_project)
    assert reopened.waiting(imported_project)
    calls = []

    def start(project_path, **_opts):
        calls.append(project_path)
        return Job(id="first-run", kind="pipeline", status="ok")

    monkeypatch.setattr(jobs, "start", start)
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: True)
    reopened._dispatch(threading.Event())
    assert calls == [imported_project]
    assert not reopened.waiting(imported_project)


def test_studio_without_setup_worker_does_not_project_a_local_queue(
    imported_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: False)
    assert SetupRunQueue(JobManager()).enqueue(imported_project)
    record_recent(imported_project)
    app = create_app(served_project=imported_project, bind_host="0.0.0.0", host_mcp=False)
    client = TestClient(app, client=("127.0.0.1", 5000))
    assert not client.get("/api/pipeline/status").json().get("waiting_for_setup")
    [card] = client.get("/api/projects/recent").json()["projects"]
    assert card["chip"]["text"] != "Waiting for setup"
    response = client.post("/api/pipeline/run", json={"path": str(imported_project)})
    assert response.headers.get("x-sharecut-error-code") != "pipeline_setup_waiting"


def test_ready_import_keeps_the_existing_immediate_run_path(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: True)
    queue = SetupRunQueue(JobManager(), tmp_path / "setup-runs.json")
    assert queue.enqueue(imported_project) is False
    assert queue.waiting(imported_project) is False


@pytest.mark.parametrize("selection", ["after_import", "downloading", "finished_during_import"])
def test_queued_run_uses_the_new_whisper_variant(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, selection: str
) -> None:
    monkeypatch.delenv("PODCAST_WHISPER_MODEL", raising=False)
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(tmp_path / "model-cache"))
    persist_whisper_model("large-v3-turbo")
    jobs = JobManager()
    queue = SetupRunQueue(jobs, tmp_path / "setup-runs.json")
    download = Job.bootstrap("alternate-download", ["whisper"], whisper_model="small.en")
    ready = set()
    if selection == "downloading":
        monkeypatch.setattr(jobs, "get_bootstrap_job", lambda: download)
        ready.add("large-v3-turbo")
    elif selection == "finished_during_import":
        config_store().put(imported_project, config={"transcribe": {"model": "medium.en"}})
        persist_whisper_model("small.en")
        ready.add("small.en")
    used = []

    def start(_path, *, config, **_kwargs):
        used.append(config["transcribe"]["model"])
        return Job(id="first-run", kind="pipeline", status="ok")

    monkeypatch.setattr(jobs, "start", start)
    monkeypatch.setattr(
        queue_module, "_models_ready", lambda entry: entry.config["transcribe"]["model"] in ready
    )
    assert queue.enqueue(imported_project)
    assert queue.waiting(imported_project)
    if selection != "finished_during_import":
        queue._dispatch(threading.Event())
        assert used == []
        assert queue.waiting(imported_project)

    persist_whisper_model("small.en")
    download.status = "ok"
    ready.add("small.en")
    queue._dispatch(threading.Event())
    assert used == ["small.en"]
    assert not queue.waiting(imported_project)


@pytest.mark.parametrize("ending", ["installed", "failed", "cancelled", "offline", "alignment_off"])
def test_first_run_waits_for_word_timing_a_live_download_still_owes(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    from podcast_mcp.engines import asr_options

    jobs = JobManager()
    queue = SetupRunQueue(jobs, tmp_path / "setup-runs.json")
    download = Job.bootstrap("get-ready", ["whisper", "word-aligner"], whisper_model="small.en")
    download.status = "running"
    aligner = threading.Event()
    monkeypatch.setattr(jobs, "get_bootstrap_job", lambda: download)
    monkeypatch.setattr(asr_options, "word_aligner_installed", lambda _model: aligner.is_set())
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: True)
    calls = _failing_start(jobs, monkeypatch, None)
    if ending == "alignment_off":
        config_store().put(
            imported_project, config={"transcribe": {"forced_alignment": {"enabled": False}}}
        )
    assert queue.enqueue(imported_project)

    queue._dispatch(threading.Event())
    if ending != "alignment_off":
        assert calls == []
        assert queue.waiting(imported_project)
    if ending == "installed":
        aligner.set()
    elif ending == "failed":
        download.failed_components.append("word-aligner")
    elif ending == "cancelled":
        download.cancel_requested = True
    elif ending == "offline":
        download.status = "error"
    queue._dispatch(threading.Event())
    assert calls == [imported_project]


def test_an_import_waits_for_a_download_of_word_timing_alone(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.engines import asr_options

    jobs = JobManager()
    download = Job.bootstrap("precise", ["word-aligner"], whisper_model="small.en")
    monkeypatch.setattr(jobs, "get_bootstrap_job", lambda: download)
    monkeypatch.setattr(asr_options, "word_aligner_installed", lambda _model: False)
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: True)
    assert SetupRunQueue(jobs, tmp_path / "setup-runs.json").enqueue(imported_project)


def test_studio_starts_the_waiting_episode_after_the_person_opens_another(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ready = threading.Event()
    started = threading.Event()
    opened = []
    monkeypatch.setattr(queue_module, "_POLL_SECONDS", 0.01)
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: ready.is_set())

    def run(service, **_kwargs):
        opened.append(service.ws.path)
        started.set()
        return SimpleNamespace(last_step="transcribe_tracks", steps=[], job_result=dict)

    monkeypatch.setattr(PipelineService, "run", run)
    app = create_app(served_project=imported_project, host_mcp=False)
    other = tmp_path / "other" / "episode.sharecut"
    other.parent.mkdir()
    other.write_bytes(imported_project.read_bytes())
    with TestClient(app, client=("127.0.0.1", 5000)) as client:
        assert client.post(
            "/api/pipeline/setup-run", json={"path": str(imported_project)}
        ).json() == {"queued": True}
        assert not started.is_set()
        assert client.post("/api/project/open", json={"path": str(other)}).status_code == 200
        assert not client.get("/api/pipeline/status").json().get("waiting_for_setup")
        ready.set()
        assert started.wait(3)
        job = app.state.jobs.get_job()
        assert app.state.jobs.wait(job, timeout=3).status == "ok"

    assert opened == [imported_project]


def _failing_start(jobs: JobManager, monkeypatch: pytest.MonkeyPatch, code: str | None) -> list:
    calls: list = []

    def start(project_path, **_opts):
        calls.append(project_path)
        if code is None:
            return Job(id=f"run-{len(calls)}", kind="pipeline", status="ok")
        return Job(id=f"run-{len(calls)}", kind="pipeline", status="error", error_code=code)

    monkeypatch.setattr(jobs, "start", start)
    return calls


def test_a_run_that_keeps_failing_model_needed_is_not_restarted_every_poll(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    path = tmp_path / "setup-runs.json"
    queue = SetupRunQueue(jobs, path)
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: False)
    queue.enqueue(imported_project)
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: True)
    calls = _failing_start(jobs, monkeypatch, "model_needed")
    for _ in range(3):
        queue._dispatch(threading.Event())
    assert len(calls) == 1
    assert len(queue._read()) == 1

    SetupRunQueue(jobs, path)._dispatch(threading.Event())
    assert len(calls) == 2


def test_a_parked_run_retries_after_a_studio_download_changes(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    queue = SetupRunQueue(jobs, tmp_path / "setup-runs.json")
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: False)
    queue.enqueue(imported_project)
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: True)
    calls = _failing_start(jobs, monkeypatch, "model_needed")
    download = Job.bootstrap("fetch", ["whisper"], whisper_model="small.en")
    monkeypatch.setattr(jobs, "get_bootstrap_job", lambda: download)
    queue._dispatch(threading.Event())
    queue._dispatch(threading.Event())
    assert len(calls) == 1

    download.status = "ok"
    queue._dispatch(threading.Event())
    queue._dispatch(threading.Event())
    assert len(calls) == 2

    download = Job.bootstrap("fetch-2", ["whisper"], whisper_model="small.en")
    queue._dispatch(threading.Event())
    assert len(calls) == 3

    calls_ok = _failing_start(jobs, monkeypatch, None)
    download = Job.bootstrap("fetch-3", ["whisper"], whisper_model="small.en")
    queue._dispatch(threading.Event())
    assert len(calls_ok) == 1
    assert not queue.waiting(imported_project)


@pytest.mark.parametrize("ready", [True, False])
def test_an_episode_that_is_gone_is_dropped(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ready: bool
) -> None:
    jobs = JobManager()
    queue = SetupRunQueue(jobs, tmp_path / "setup-runs.json")
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: False)
    queue.enqueue(imported_project)
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: ready)
    calls = _failing_start(jobs, monkeypatch, None)
    imported_project.unlink()
    queue._dispatch(threading.Event())
    assert not queue.waiting(imported_project)
    assert queue._read() == []
    assert calls == []


def test_a_folder_moved_outside_studio_leaves_a_dead_entry_that_never_starts(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    queue = SetupRunQueue(jobs, tmp_path / "setup-runs.json")
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: False)
    queue.enqueue(imported_project)
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: True)
    calls = _failing_start(jobs, monkeypatch, None)
    shutil.move(imported_project.parent, tmp_path / "moved")
    for _ in range(3):
        queue._dispatch(threading.Event())
    assert len(queue._read()) == 1
    assert calls == []


def _move_served(client: TestClient, project: Path, dest_parent: Path):
    return client.post(
        "/api/project/move", json={"path": str(project), "dest_parent": str(dest_parent)}
    )


def test_a_queued_episode_moved_in_studio_keeps_its_run_at_the_new_path(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: False)
    app = create_app(served_project=imported_project, host_mcp=False)
    client = TestClient(app, client=("127.0.0.1", 5000))
    assert client.post("/api/pipeline/setup-run", json={"path": str(imported_project)}).json() == {
        "queued": True
    }
    dest_parent = tmp_path / "elsewhere"
    dest_parent.mkdir()
    res = _move_served(client, imported_project, dest_parent)
    assert res.status_code == 200, res.text
    moved = Path(res.json()["project_path"]).resolve()
    queue = app.state.setup_runs
    assert [entry.path for entry in queue._read()] == [moved]
    assert queue.waiting(moved)
    assert not queue.waiting(imported_project)
    assert client.get("/api/pipeline/status").json()["waiting_for_setup"] is True

    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: True)
    calls = _failing_start(queue.jobs, monkeypatch, None)
    queue._dispatch(threading.Event())
    assert calls == [moved]
    assert queue._read() == []


def test_a_move_keeps_the_park_and_the_runs_its_studio_launched(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    path = tmp_path / "setup-runs.json"
    launch_project = (tmp_path / "pinned" / "episode.sharecut").resolve()
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: False)
    queue = SetupRunQueue(jobs, path, initial_project=launch_project)
    assert queue.enqueue(imported_project)
    old = imported_project.resolve()
    queue._parked[old] = queue._model_epoch()
    new_episode = (tmp_path / "moved" / "episode.sharecut").resolve()
    new_launch = (tmp_path / "moved-pinned" / "episode.sharecut").resolve()

    queue.moved(imported_project, new_episode)
    queue.moved(launch_project, new_launch)

    [entry] = queue._read()
    assert (entry.path, entry.launch_project) == (new_episode, new_launch)
    assert queue._launch_project == new_launch
    assert queue._parked == {new_episode: queue._model_epoch()}
    reopened = SetupRunQueue(jobs, path, initial_project=new_launch)
    assert reopened.waiting(new_episode)


def test_a_move_by_another_studio_keeps_the_launching_studio_as_owner(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    path = tmp_path / "setup-runs.json"
    launch_project = (tmp_path / "pinned" / "episode.sharecut").resolve()
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: False)
    launching = SetupRunQueue(jobs, path, initial_project=launch_project)
    assert launching.enqueue(imported_project)

    other = SetupRunQueue(jobs, path)
    other.moved(launch_project, tmp_path / "moved-pinned" / "episode.sharecut")

    [entry] = launching._read()
    assert entry.launch_project == launch_project
    assert launching.waiting(imported_project)


def test_a_run_that_ends_after_its_launching_studio_moved_is_removed(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    path = tmp_path / "setup-runs.json"
    launch_project = (tmp_path / "pinned" / "episode.sharecut").resolve()
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: False)
    queue = SetupRunQueue(jobs, path, initial_project=launch_project)
    assert queue.enqueue(imported_project)
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: True)
    calls: list = []

    def start(project_path, **_opts):
        calls.append(project_path)
        # The launching Studio's episode moves while this run is going.
        queue.moved(launch_project, tmp_path / "moved-pinned" / "episode.sharecut")
        return Job(id="first-run", kind="pipeline", status="error", error_code="pipeline_failed")

    monkeypatch.setattr(jobs, "start", start)
    queue._dispatch(threading.Event())
    assert calls == [imported_project.resolve()]
    assert queue._read() == []


def test_a_partial_move_still_moves_the_queued_run(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: False)
    app = create_app(served_project=imported_project, host_mcp=False)
    client = TestClient(app, client=("127.0.0.1", 5000))
    assert client.post("/api/pipeline/setup-run", json={"path": str(imported_project)}).json() == {
        "queued": True
    }
    episode_folder = imported_project.resolve().parent
    real_rename = os.rename

    def one_way(src, dst):
        if Path(src) != episode_folder:
            raise OSError("cannot go back")
        return real_rename(src, dst)

    def registry_fails(self, old, new):
        raise RuntimeError("registry write failed")

    monkeypatch.setattr("podcast_mcp.services.app.move_project.os.rename", one_way)
    monkeypatch.setattr(SqliteShareRegistry, "rebase_workspace", registry_fails)
    dest_parent = tmp_path / "elsewhere"
    dest_parent.mkdir()
    res = _move_served(client, imported_project, dest_parent)
    assert res.headers.get("x-sharecut-error-code") == "project_moved_partial", res.text
    moved = Path(res.json()["detail"]["project_path"]).resolve()
    assert moved.is_file()
    assert [entry.path for entry in app.state.setup_runs._read()] == [moved]


def test_a_move_of_an_episode_with_no_queued_run_writes_no_queue(tmp_path: Path) -> None:
    path = tmp_path / "setup-runs.json"
    SetupRunQueue(JobManager(), path).moved(tmp_path / "a.sharecut", tmp_path / "b.sharecut")
    assert not path.exists()


def test_a_queue_that_cannot_follow_does_not_undo_the_move(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(served_project=imported_project, host_mcp=False)
    client = TestClient(app, client=("127.0.0.1", 5000))

    def fail(_old, _new):
        raise OSError("disk full")

    monkeypatch.setattr(app.state.setup_runs, "moved", fail)
    dest_parent = tmp_path / "elsewhere"
    dest_parent.mkdir()
    res = _move_served(client, imported_project, dest_parent)
    assert res.status_code == 200, res.text
    assert Path(res.json()["project_path"]).is_file()
    assert not imported_project.exists()


def test_an_unreachable_episode_stays_queued(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    queue = SetupRunQueue(jobs, tmp_path / "setup-runs.json")
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: False)
    queue.enqueue(imported_project)
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: True)
    calls = _failing_start(jobs, monkeypatch, None)

    def unreachable(_path):
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(queue_module, "load_project", unreachable)
    queue._dispatch(threading.Event())
    assert queue.waiting(imported_project)
    assert calls == []


def _queued_and_ready(
    jobs: JobManager, path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> SetupRunQueue:
    queue = SetupRunQueue(jobs, path)
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: False)
    queue.enqueue(project)
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: True)
    return queue


def test_a_parked_episode_that_is_gone_is_still_dropped(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    queue = _queued_and_ready(jobs, tmp_path / "setup-runs.json", imported_project, monkeypatch)
    _failing_start(jobs, monkeypatch, "model_needed")
    queue._dispatch(threading.Event())
    assert queue._parked
    imported_project.unlink()
    queue._dispatch(threading.Event())
    assert queue._read() == []
    assert queue._parked == {}


def test_a_parked_episode_is_not_reported_as_waiting_and_can_be_run(
    imported_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: False)
    started = []
    monkeypatch.setattr(
        PipelineService,
        "run",
        lambda service, **_kw: (
            started.append(service.ws.path)
            or SimpleNamespace(last_step="transcribe_tracks", steps=[], job_result=dict)
        ),
    )
    app = create_app(served_project=imported_project, host_mcp=False)
    client = TestClient(app, client=("127.0.0.1", 5000))
    assert client.post("/api/pipeline/setup-run", json={"path": str(imported_project)}).json() == {
        "queued": True
    }
    queue = app.state.setup_runs
    assert queue.waiting(imported_project)
    queue._parked[imported_project.resolve()] = queue._model_epoch()
    assert not queue.waiting(imported_project)
    assert not client.get("/api/pipeline/status").json().get("waiting_for_setup")
    res = client.post("/api/pipeline/run", json={"path": str(imported_project)})
    assert res.headers.get("x-sharecut-error-code") != "pipeline_setup_waiting"


def test_a_parked_episode_waits_again_when_a_download_changes(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    queue = _queued_and_ready(jobs, tmp_path / "setup-runs.json", imported_project, monkeypatch)
    _failing_start(jobs, monkeypatch, "model_needed")
    download = Job.bootstrap("fetch", ["whisper"], whisper_model="small.en")
    monkeypatch.setattr(jobs, "get_bootstrap_job", lambda: download)
    queue._dispatch(threading.Event())
    assert not queue.waiting(imported_project)
    download.status = "ok"
    assert queue.waiting(imported_project)


def test_a_run_that_fails_for_another_reason_is_removed(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    queue = _queued_and_ready(jobs, tmp_path / "setup-runs.json", imported_project, monkeypatch)
    calls = _failing_start(jobs, monkeypatch, "pipeline_failed")
    queue._dispatch(threading.Event())
    assert len(calls) == 1
    assert queue._read() == []


def test_the_download_state_is_captured_before_the_run_starts(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    queue = _queued_and_ready(jobs, tmp_path / "setup-runs.json", imported_project, monkeypatch)
    download = Job.bootstrap("fetch", ["whisper"], whisper_model="small.en")
    monkeypatch.setattr(jobs, "get_bootstrap_job", lambda: download)
    calls = []

    def start(project_path, **_opts):
        calls.append(project_path)
        if len(calls) == 1:
            download.status = "ok"
        return Job(
            id=f"run-{len(calls)}", kind="pipeline", status="error", error_code="model_needed"
        )

    monkeypatch.setattr(jobs, "start", start)
    for _ in range(4):
        queue._dispatch(threading.Event())
    assert len(calls) == 2


def test_an_unreadable_project_file_keeps_the_entry(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    queue = _queued_and_ready(jobs, tmp_path / "setup-runs.json", imported_project, monkeypatch)
    calls = _failing_start(jobs, monkeypatch, None)
    imported_project.write_text("not a project")
    queue._dispatch(threading.Event())
    assert queue.waiting(imported_project)
    assert calls == []


def test_enqueueing_again_clears_the_park(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    queue = _queued_and_ready(jobs, tmp_path / "setup-runs.json", imported_project, monkeypatch)
    calls = _failing_start(jobs, monkeypatch, "model_needed")
    queue._dispatch(threading.Event())
    assert queue.enqueue(imported_project)
    queue._dispatch(threading.Event())
    assert len(calls) == 2


def test_a_parked_episode_that_is_now_transcribed_is_removed(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    queue = _queued_and_ready(jobs, tmp_path / "setup-runs.json", imported_project, monkeypatch)
    calls = _failing_start(jobs, monkeypatch, "model_needed")
    queue._dispatch(threading.Event())
    assert queue._parked
    monkeypatch.setattr(queue_module, "_needs_transcription", lambda _project: False)
    queue._dispatch(threading.Event())
    assert queue._read() == []
    assert queue._parked == {}
    download = Job.bootstrap("fetch", ["whisper"], whisper_model="small.en")
    monkeypatch.setattr(jobs, "get_bootstrap_job", lambda: download)
    assert not queue.waiting(imported_project)
    assert len(calls) == 1


def test_an_unmounted_volume_keeps_the_run_until_it_is_back(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    episode = tmp_path / "volume" / "library" / "episode.sharecut"
    episode.parent.mkdir(parents=True)
    shutil.copy(imported_project, episode)
    jobs = JobManager()
    queue = _queued_and_ready(jobs, tmp_path / "setup-runs.json", episode, monkeypatch)
    calls = _failing_start(jobs, monkeypatch, None)
    unmounted = tmp_path / "unmounted"
    episode.parent.rename(unmounted)
    queue._dispatch(threading.Event())
    assert queue.waiting(episode)
    assert calls == []

    unmounted.rename(episode.parent)
    queue._dispatch(threading.Event())
    assert calls == [episode]
    assert queue._read() == []


def test_a_project_file_deleted_from_a_reachable_folder_is_dropped(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    episode = tmp_path / "volume" / "library" / "episode.sharecut"
    episode.parent.mkdir(parents=True)
    shutil.copy(imported_project, episode)
    jobs = JobManager()
    queue = _queued_and_ready(jobs, tmp_path / "setup-runs.json", episode, monkeypatch)
    episode.unlink()
    queue._dispatch(threading.Event())
    assert queue._read() == []


def test_a_replaced_episode_is_dropped_while_models_are_missing(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    queue = _queued_and_ready(jobs, tmp_path / "setup-runs.json", imported_project, monkeypatch)
    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: False)
    project = load_project(imported_project)
    project.meta.created_at = "2001-01-01T00:00:00Z"
    save_project(project, imported_project)
    queue._dispatch(threading.Event())
    assert queue._read() == []


def test_a_replacement_folder_cannot_inherit_a_queued_run(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    queue = _queued_and_ready(jobs, tmp_path / "setup-runs.json", imported_project, monkeypatch)
    calls = _failing_start(jobs, monkeypatch, None)
    previous = imported_project.parent.rename(tmp_path / "previous")
    shutil.copytree(previous, imported_project.parent)

    queue._dispatch(threading.Event())

    assert queue._read() == []
    assert calls == []


def test_a_legacy_intent_waits_for_an_explicit_enqueue(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    queue = _queued_and_ready(jobs, tmp_path / "setup-runs.json", imported_project, monkeypatch)
    calls = _failing_start(jobs, monkeypatch, None)
    (original,) = queue._read()
    legacy = original.model_copy(update={"generation": None})
    queue._replace([legacy])

    queue._dispatch(threading.Event())

    assert queue._read() == [legacy]
    assert not queue.waiting(imported_project)
    assert calls == []

    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: False)
    assert queue.enqueue(imported_project)
    assert queue._read() == [original]
    assert queue.waiting(imported_project)

    monkeypatch.setattr(queue_module, "_models_ready", lambda _entry: True)
    queue._dispatch(threading.Event())
    assert calls == [imported_project]
    assert queue._read() == []


@pytest.mark.parametrize("person_stopped", [True, False])
def test_only_shutdown_preserves_an_interrupted_setup_run(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, person_stopped: bool
) -> None:
    path = tmp_path / "setup-runs.json"
    jobs = JobManager()
    queue = SetupRunQueue(jobs, path)
    started = threading.Event()
    runs = []

    def transcribe(job, _reporter):
        runs.append(job.id)
        if len(runs) == 1:
            started.set()
            while not job.cancel_requested:
                threading.Event().wait(0.01)
            raise CancelledProgress("cancelled")
        return "Done", None

    monkeypatch.setattr(queue_module, "_POLL_SECONDS", 0.01)
    monkeypatch.setattr(queue_module, "_models_ready", lambda _run: False)
    queue.enqueue(imported_project)
    monkeypatch.setattr(queue_module, "_models_ready", lambda _run: True)
    monkeypatch.setattr(jobs, "_execute_job", transcribe)
    stop = threading.Event()
    dispatch = threading.Thread(target=queue._dispatch, args=(stop,))
    dispatch.start()
    try:
        assert started.wait(5)
        if person_stopped:
            jobs.cancel(runs[0])
            stop.set()
    finally:
        jobs.close()
        dispatch.join(5)
    assert not dispatch.is_alive()
    reopened = SetupRunQueue(JobManager(), path)
    assert reopened.waiting(imported_project) is not person_stopped
    monkeypatch.setattr(reopened.jobs, "_execute_job", transcribe)
    reopened._dispatch(threading.Event())
    reopened._dispatch(threading.Event())
    assert len(runs) == (1 if person_stopped else 2)
    assert not reopened.waiting(imported_project)


def test_shutdown_keeps_intent_when_foreground_signal_stops_the_media_probe_first(
    imported_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(served_project=imported_project)
    queue = app.state.setup_runs
    queue.path = tmp_path / "setup-runs.json"
    monkeypatch.setattr(queue_module, "_models_ready", lambda _run: False)
    queue.enqueue(imported_project)
    monkeypatch.setattr(queue_module, "_models_ready", lambda _run: True)
    closing = threading.Event()
    app.state.is_closing = closing.is_set

    def probe_interrupted(*_args, **_kwargs):
        closing.set()
        return Job(id="interrupted", kind="pipeline", status="error")

    monkeypatch.setattr(queue.jobs, "start", probe_interrupted)
    queue._dispatch(threading.Event())
    assert closing.is_set()
    assert queue.waiting(imported_project)
