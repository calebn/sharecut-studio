"""An assistant's ``pipeline_run`` waits for the host, then runs as a Studio job (#3125)."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.types import Implementation
from typer.testing import CliRunner

from hold_support import held_items, host, journal
from podcast_mcp.cli.main import app
from podcast_mcp.edits.align_accept_status import ALIGN_GATE
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.engines.models import registry
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import (
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.models.actor import without_actor
from podcast_mcp.models.agent_policy import AgentReview
from podcast_mcp.pipeline import runner
from podcast_mcp.pipeline import steps as pipeline_steps
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.collaboration.guest_scope import hidden_from_guests
from podcast_mcp.services.document.pending_mapper import map_pending_edits_to_timeline
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.jobs import manager as jobs_manager
from podcast_mcp.services.jobs import pipeline_run_job, shared_job_manager
from podcast_mcp.services.jobs.job import Job
from podcast_mcp.services.media import restore_on_demand
from podcast_mcp.services.pipeline import agent_runs, config_store, rebuild_config
from podcast_mcp.services.pipeline import config as pipeline_config
from podcast_mcp.util.model_missing import ModelMissing
from sign_off_helpers import drop, keep

pytestmark = [pytest.mark.refine_gate, pytest.mark.agent_review_required]

CLAUDE = Implementation(name="claude-code", version="1")
AUTHOR = "agent:claude-code"
_REAL_STEPS = frozenset({"require_align_accept", "require_transcript_refine"})
_MODEL_CHECKS = (
    "ensure_whisper_cached_for_run",
    "ensure_word_aligner_for_run",
    "ensure_word_aligner_override_supported_for_run",
)


class Steps:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.ran: list[str] = []
        self.blocked: str | None = None
        self.entered = threading.Event()
        self.release = threading.Event()
        self.on: dict[str, Callable[[], None]] = {}
        self._monkeypatch = monkeypatch
        for name in dict.fromkeys(runner.ORDERED_STEP_NAMES):
            if name not in _REAL_STEPS:
                self.stub(name)

    def stub(self, name: str) -> None:
        def step(_project: Any, _defaults: Any) -> str:
            if name == self.blocked:
                self.entered.set()
                assert self.release.wait(60)
            if name in self.on:
                self.on[name]()
            self.ran.append(name)
            return "stubbed"

        self._monkeypatch.setitem(runner._STEP_MAP, name, step)
        self._monkeypatch.setattr(
            runner,
            "PIPELINE_STEPS",
            [(n, step if n == name else fn) for n, fn in runner.PIPELINE_STEPS],
        )


@pytest.fixture
def steps(monkeypatch: pytest.MonkeyPatch) -> Iterator[Steps]:
    for check in _MODEL_CHECKS:
        monkeypatch.setattr(pipeline_config, check, lambda *a, **k: None)
        monkeypatch.setattr(agent_runs, check, lambda *a, **k: None)
    stubs = Steps(monkeypatch)
    yield stubs
    stubs.release.set()


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> Iterator[jobs_manager.JobManager]:
    monkeypatch.setattr(jobs_manager, "_SHARED_JOBS", None)
    manager = shared_job_manager(reset=True, studio_host=True)
    yield manager
    job = manager.get_job()
    if job is not None:
        manager.cancel(job.id)
        manager.wait(job, timeout=60)


@pytest.fixture
def project(minimal_project: Path, sample_wav: Path) -> Path:
    raw = minimal_project.parent / "raw"
    (raw / "guest.wav").write_bytes(sample_wav.read_bytes())
    loaded = load_project(minimal_project)
    loaded.tracks = [
        Track(
            id=name,
            label=name.title(),
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path=f"raw/{name}.wav", duration_sec=1.0),
        )
        for name in ("host", "guest")
    ]
    loaded.transcripts = [
        Transcript(track_id=name, words=[TranscriptWord(text=name.upper(), start=0.1, end=0.4)])
        for name in ("host", "guest")
    ]
    _save(loaded)
    _clear_gates(minimal_project)
    return minimal_project


def _save(project: Any) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project)


def _clear_gates(path: Path) -> None:
    loaded = load_project(path)
    ALIGN_GATE.mark_done(loaded, source="mcp", notes=None)
    REFINE_GATE.mark_done(loaded, source="mcp", notes=None)
    keep(loaded)


def _open_gates(path: Path) -> None:
    drop(path, "align")


def _edit_transcript(path: Path) -> None:
    loaded = load_project(path)
    loaded.transcripts[0].user_edited = True
    loaded.transcripts[0].words[0].text = "MINE"
    _save(loaded)


def _review(path: Path, review: AgentReview) -> None:
    loaded = load_project(path)
    loaded.meta.agent_review = review
    _save(loaded)


async def _raw(path: Path, tool: str, **arguments: Any) -> Any:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            return await client.call_tool(tool, {"project_path": str(path), **arguments})


async def _hold(path: Path, **arguments: Any) -> str:
    reply = await _raw(path, "pipeline_run", **arguments)
    assert not reply.is_error, reply.content[0].text
    body = json.loads(reply.content[0].text)
    assert body["status"] == "pending_host_approval"
    assert "read `run`" in body["message"]
    return str(body["proposal_ids"][0])


async def _listed(path: Path) -> list[str]:
    reply = await _raw(path, "list_edit_decisions_tool")
    assert not reply.is_error, reply.content[0].text
    return [row["id"] for row in json.loads(reply.content[0].text)]


def _approve(path: Path, *ids: str) -> dict[str, Any]:
    return host(DocumentSyncService.open(path), "ApproveEdits", ids=list(ids))


def _pending(path: Path) -> list[str]:
    return [e.id for e in held_items(DocumentSyncService.open(path))]


def _finish(manager: jobs_manager.JobManager) -> Job:
    job = manager.get_job()
    assert job is not None
    return manager.wait(job, timeout=60)


def _run(path: Path, manager: jobs_manager.JobManager, item: str) -> Job:
    assert _approve(path, item)["held"][0]["code"] == "running"
    return _finish(manager)


def _authors(path: Path) -> set[str]:
    return {e.author for e in load_project(path).history.entries}


class PauseBeforeSettle:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        real = pipeline_run_job.restore_freed

        def gated(*args: Any, **kwargs: Any) -> Any:
            self.entered.set()
            assert self.release.wait(60)
            return real(*args, **kwargs)

        monkeypatch.setattr(pipeline_run_job, "restore_freed", gated)


@pytest.fixture
def before_settle(monkeypatch: pytest.MonkeyPatch) -> Iterator[PauseBeforeSettle]:
    pause = PauseBeforeSettle(monkeypatch)
    yield pause
    pause.release.set()


@pytest.mark.asyncio
async def test_a_held_call_runs_nothing_and_downloads_nothing(
    project: Path, steps: Steps, jobs: jobs_manager.JobManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        restore_on_demand, "_restore_missing", lambda *a, **k: pytest.fail("downloaded")
    )
    _edit_transcript(project)
    (project.parent / "raw" / "guest.wav").unlink()
    config_store().put(project, unattended=False)
    staged = config_store().get(project).config
    before = load_project(project).model_dump(
        mode="json", exclude={"editorial", "history", "document_sync"}
    )

    item = await _hold(project, config={"tighten": {"enabled": True}})

    after = load_project(project)
    assert _pending(project) == [item]
    assert (
        after.model_dump(mode="json", exclude={"editorial", "history", "document_sync"}) == before
    )
    assert config_store().get(project).config == staged
    assert not (project.parent / "export").exists() or not any(
        (project.parent / "export").iterdir()
    )
    assert jobs.get_job() is None and steps.ran == []


@pytest.mark.asyncio
async def test_approval_returns_while_the_run_goes_and_credits_the_agent(
    project: Path, steps: Steps, jobs: jobs_manager.JobManager
) -> None:
    steps.blocked = "clean_audio"
    item = await _hold(project, from_step="clean_audio")
    reply = _approve(project, item)
    assert reply["held"][0] == {**reply["held"][0], "id": item, "code": "running"}
    assert steps.entered.wait(60)
    assert _pending(project) == []
    svc = DocumentSyncService.open(project)
    host(svc, "AddGlossaryEntry", heard="wazoo", corrected="Wazzu")
    steps.release.set()

    job = _finish(jobs)
    assert job.status == "ok", job.error
    assert AUTHOR in _authors(project)
    approvals = [r for r in journal(svc) if r["type"] == "ApproveEdits"]
    assert approvals and approvals[0]["client_id"] == "host"


@pytest.mark.asyncio
async def test_a_run_executes_exactly_the_listed_steps(
    project: Path, steps: Steps, jobs: jobs_manager.JobManager
) -> None:
    item = await _hold(project, from_step="clean_audio")
    listed = held_items(DocumentSyncService.open(project))[0].command_proposal.payload["steps"]
    assert _run(project, jobs, item).status == "ok"
    assert steps.ran == listed
    assert listed.count("reconcile_transcript") == 1


@pytest.mark.asyncio
async def test_the_held_settings_win_over_what_the_host_stages_later(
    project: Path, steps: Steps, jobs: jobs_manager.JobManager
) -> None:
    _open_gates(project)
    item = await _hold(project)
    config_store().put(project, config={"align": {"accept": {"mode": "off"}}}, unattended=True)
    job = _run(project, jobs, item)
    assert (job.status, job.error_code) == ("error", "align_accept_required")
    assert "align_tracks" in steps.ran and "clean_audio" not in steps.ran
    assert _pending(project) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["steps", "gate", "transcript"])
async def test_a_failed_check_keeps_the_item_and_runs_nothing(
    project: Path,
    steps: Steps,
    jobs: jobs_manager.JobManager,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    arguments: dict[str, Any] = {"from_step": "clean_audio"}
    if case == "transcript":
        arguments = {"only_step": "transcribe_tracks", "force_transcribe": True}
    item = await _hold(project, **arguments)
    code = {
        "steps": "pipeline_run_changed",
        "gate": "align_accept_required",
        "transcript": "actor_not_permitted",
    }[case]
    if case == "steps":
        monkeypatch.setattr(
            runner,
            "PIPELINE_STEPS",
            [(n, fn) for n, fn in runner.PIPELINE_STEPS if n != "mix_with_music"],
        )
    elif case == "gate":
        _open_gates(project)
    else:
        _edit_transcript(project)

    job = _run(project, jobs, item)

    assert (job.status, job.error_code, job.snapshot().get("item_id")) == ("error", code, item)
    assert _pending(project) == [item]
    assert steps.ran == []


@pytest.mark.asyncio
@pytest.mark.parametrize("run_first", [True, False])
async def test_a_correction_approved_in_the_same_click_stops_the_run(
    project: Path, steps: Steps, jobs: jobs_manager.JobManager, run_first: bool
) -> None:
    item = await _hold(project, from_step="clean_audio")
    await _raw(
        project,
        "correct_transcript_tool",
        track_id="host",
        word_index=0,
        new_text="MINE",
    )
    correction = next(i for i in _pending(project) if i != item)
    ids = (item, correction) if run_first else (correction, item)

    _approve(project, *ids)
    job = _finish(jobs)

    assert (job.status, job.error_code) == ("error", "transcript_refine_required")
    assert _pending(project) == [item]
    assert steps.ran == []


@pytest.mark.asyncio
async def test_a_gate_reopened_after_the_restore_stops_the_run(
    project: Path, steps: Steps, jobs: jobs_manager.JobManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = await _hold(project, from_step="clean_audio")
    real = pipeline_run_job.restore_freed

    def reopen_after(*args: Any, **kwargs: Any) -> Any:
        restored = real(*args, **kwargs)
        _open_gates(project)
        return restored

    monkeypatch.setattr(pipeline_run_job, "restore_freed", reopen_after)

    job = _run(project, jobs, item)

    assert (job.status, job.error_code) == ("error", "align_accept_required")
    assert _pending(project) == [item]
    assert steps.ran == []


@pytest.mark.asyncio
async def test_a_busy_slot_keeps_the_item_and_two_clicks_start_one_job(
    project: Path, steps: Steps, jobs: jobs_manager.JobManager, before_settle: PauseBeforeSettle
) -> None:
    item = await _hold(project, only_step="ingest_tracks")
    steps.blocked = "clean_audio"
    blocker = jobs.start(project, only_step="clean_audio")
    assert _approve(project, item)["held"][0]["code"] == "job_slot_busy"
    steps.release.set()
    jobs.wait(blocker, timeout=60)

    assert _approve(project, item)["held"][0]["code"] == "running"
    first = jobs.get_job()
    assert before_settle.entered.wait(60)
    assert _approve(project, item)["held"][0]["code"] == "running"
    assert jobs.get_job() is first
    before_settle.release.set()
    assert _finish(jobs).status == "ok"
    assert steps.ran.count("ingest_tracks") == 1


@pytest.mark.asyncio
async def test_a_reject_before_the_job_settles_runs_nothing(
    project: Path, steps: Steps, jobs: jobs_manager.JobManager, before_settle: PauseBeforeSettle
) -> None:
    item = await _hold(project, only_step="ingest_tracks")
    _approve(project, item)
    assert before_settle.entered.wait(60)
    host(DocumentSyncService.open(project), "RejectEdits", ids=[item])
    before_settle.release.set()
    assert _finish(jobs).status == "cancelled"
    assert steps.ran == []


@pytest.mark.asyncio
async def test_stop_after_a_step_keeps_that_step(
    project: Path, steps: Steps, jobs: jobs_manager.JobManager
) -> None:
    steps.blocked = "compress_tracks"
    item = await _hold(project, from_step="clean_audio")
    _approve(project, item)
    assert steps.entered.wait(60)
    job = jobs.get_job()
    assert job is not None
    jobs.cancel(job.id)
    steps.release.set()
    assert jobs.wait(job, timeout=60).status == "cancelled"
    assert load_project(project).pipeline_runs[-1].steps[0].step == "clean_audio"
    assert _pending(project) == []


@pytest.mark.asyncio
async def test_a_failed_step_is_read_back_from_the_config_tool(
    project: Path, steps: Steps, jobs: jobs_manager.JobManager
) -> None:
    def boom() -> None:
        raise RuntimeError("the mix broke")

    steps.on["mix_with_music"] = boom
    item = await _hold(project, from_step="clean_audio")
    assert _run(project, jobs, item).status == "error"
    reply = await _raw(project, "pipeline_get_config_tool")
    run = json.loads(reply.content[0].text)["run"]
    assert (run["item_id"], run["status"]) == (item, "error")
    assert "the mix broke" in run["error"]
    assert run["steps"][-1]["name"] == "mix_with_music"
    assert _pending(project) == []


@pytest.mark.asyncio
async def test_a_transcript_the_host_edits_after_approval_survives_the_run(
    project: Path, steps: Steps, jobs: jobs_manager.JobManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = dict(runner._STEP_MAP)
    monkeypatch.setitem(runner._STEP_MAP, "transcribe_tracks", pipeline_steps.transcribe_tracks)
    monkeypatch.setattr(
        runner,
        "PIPELINE_STEPS",
        [
            (n, pipeline_steps.transcribe_tracks if n == "transcribe_tracks" else real[n])
            for n, _ in runner.PIPELINE_STEPS
        ],
    )
    config_store().put(project, enabled_steps=["ingest_tracks", "transcribe_tracks"])
    item = await _hold(project, force_transcribe=True)
    steps.blocked = "ingest_tracks"
    _approve(project, item)
    assert steps.entered.wait(60)
    _edit_transcript(project)
    steps.release.set()

    job = _finish(jobs)

    assert (job.status, job.error_code) == ("error", "transcript_overwrite_refused")
    assert load_project(project).transcripts[0].words[0].text == "MINE"


@pytest.mark.asyncio
async def test_a_retry_after_a_model_download_keeps_the_agents_credit(
    project: Path, steps: Steps, jobs: jobs_manager.JobManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(*_a: Any, **_k: Any) -> None:
        raise ModelMissing(
            id="whisper",
            model="tiny",
            label="Whisper",
            purpose="transcription",
            size="75 MB",
            size_bytes=None,
            command="podcast bootstrap",
            state="missing",
        )

    item = await _hold(project, only_step="transcribe_tracks")
    assert item in await _listed(project)
    monkeypatch.setattr(pipeline_config, "ensure_whisper_cached_for_run", missing)
    job = _run(project, jobs, item)
    assert job.error_code == "model_needed"
    assert job.steps == []
    assert item not in await _listed(project)
    assert _pending(project) == []
    monkeypatch.setattr(pipeline_config, "ensure_whisper_cached_for_run", lambda *a, **k: None)

    monkeypatch.setattr(registry, "require_model", lambda *a, **k: None)

    successor = jobs.wait(jobs.retry_pipeline(project, job.id), timeout=60)

    assert (successor.status, successor.author) == ("ok", AUTHOR)
    assert AUTHOR in _authors(project)
    assert successor.snapshot()["item_id"] == item
    reply = await _raw(project, "pipeline_get_config_tool")
    assert json.loads(reply.content[0].text)["run"]["item_id"] == item


@pytest.mark.asyncio
async def test_without_studio_the_item_stays_and_the_rest_of_the_click_lands(
    project: Path, steps: Steps, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs_manager, "_SHARED_JOBS", None)
    item = await _hold(project, only_step="ingest_tracks")
    await _raw(project, "add_glossary_entry_tool", heard="wazoo", corrected="Wazzu")
    other = next(i for i in _pending(project) if i != item)

    result = _approve(project, item, other)

    assert [(h["id"], h["code"]) for h in result["held"]] == [(item, "approval_needs_studio")]
    assert result["approved_ids"] == [other]
    assert _pending(project) == [item]
    assert steps.ran == []


@pytest.mark.asyncio
@pytest.mark.parametrize("review", ["off", "required"])
async def test_a_direct_studio_run_is_credited_to_who_started_it(
    project: Path, steps: Steps, jobs: jobs_manager.JobManager, review: AgentReview
) -> None:
    _review(project, review)
    if review == "off":
        reply = await _raw(project, "pipeline_run", only_step="ingest_tracks")
        assert reply.content[0].text.startswith("Completed through ingest_tracks")
        assert AUTHOR in _authors(project)
        assert _finish(jobs).snapshot()["agent_run"] is True
    else:
        text = mcp_server.pipeline_run(str(project), only_step="ingest_tracks")
        assert text.startswith("Completed through ingest_tracks")
        assert AUTHOR not in _authors(project)
        assert "agent_run" not in _finish(jobs).snapshot()


@pytest.mark.asyncio
async def test_the_card_lists_every_changed_setting_and_no_guest_reads_it(
    project: Path, steps: Steps
) -> None:
    config_store().put(project, config={"align": {"max_offset_sec": 31}})
    await _hold(project, config={"tighten": {"enabled": True}})
    loaded = load_project(project)
    items = held_items(DocumentSyncService.open(project))
    (row,) = map_pending_edits_to_timeline(loaded, items)
    assert "align.max_offset_sec = 31" not in row["details"]
    assert "tighten.enabled = true" in row["details"]
    assert row["label"].startswith("Run the pipeline from Ingest tracks to Export deliverables")
    assert hidden_from_guests(items[0].model_dump(mode="json"))


@pytest.mark.asyncio
async def test_the_card_names_the_steps_left_out(project: Path, steps: Steps) -> None:
    await _hold(project, skip_steps=["reconcile_transcript", "no_such_step"])
    items = held_items(DocumentSyncService.open(project))
    (row,) = map_pending_edits_to_timeline(load_project(project), items)
    assert row["details"][0] == "Leaves out: Reconcile transcript"


@pytest.mark.asyncio
async def test_an_odd_setting_name_stays_quoted_on_one_line(project: Path, steps: Steps) -> None:
    await _hold(project, config={"tighten": {"enabled = false\nSafe": 1}})
    items = held_items(DocumentSyncService.open(project))
    (row,) = map_pending_edits_to_timeline(load_project(project), items)
    assert 'tighten."enabled = false\\nSafe" = 1' in row["details"]


@pytest.mark.asyncio
async def test_a_setting_the_host_staged_is_on_the_card(project: Path, steps: Steps) -> None:
    config_store().put(project, config={"align": {"max_offset_sec": 31}})
    await _hold(project)
    payload = held_items(DocumentSyncService.open(project))[0].command_proposal.payload
    assert payload["settings"]["align"] == {"max_offset_sec": 31}
    rebuilt = rebuild_config(payload["settings"])
    assert rebuilt["align"]["max_offset_sec"] == 31
    assert rebuilt["transcribe"]["protect_edited"] is True


@pytest.mark.asyncio
async def test_no_one_submits_a_run_but_the_tool(project: Path) -> None:
    payload = {"steps": ["ingest_tracks"], "settings": {}}
    reply = await _raw(
        project, "submit_document_command_tool", command_type="RunPipeline", payload=payload
    )
    assert reply.is_error
    assert "pipeline_run" in reply.content[0].text
    assert _pending(project) == []


def _cli_approve(path: Path, item: str) -> Any:
    return CliRunner().invoke(app, ["edit", "approve", "--project", str(path), "--ids", item])


@pytest.mark.asyncio
async def test_cli_approve_says_the_run_started(
    project: Path, steps: Steps, jobs: jobs_manager.JobManager
) -> None:
    item = await _hold(project, only_step="ingest_tracks")

    result = _cli_approve(project, item)

    assert (result.exit_code, _finish(jobs).status) == (0, "ok"), result.output
    assert f"Started {item}: Run the pipeline step Ingest tracks" in result.output
    assert "Held" not in result.output
    assert "--override-audio-checks" not in result.output


@pytest.mark.asyncio
async def test_cli_approve_without_studio_gives_no_audio_check_hint(
    project: Path, steps: Steps, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs_manager, "_SHARED_JOBS", None)
    item = await _hold(project, only_step="ingest_tracks")

    result = _cli_approve(project, item)

    assert result.exit_code == 1
    assert "Open ShareCut Studio and approve it there" in result.output
    assert "yourself.)." not in result.output
    assert "--override-audio-checks" not in result.output
