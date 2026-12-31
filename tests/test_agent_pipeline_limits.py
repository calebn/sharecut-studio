from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp.client import Client
from mcp.types import Implementation

from hold_support import host as host_approves
from podcast_mcp.edits.align_accept_status import ALIGN_GATE
from podcast_mcp.engines import transcribe
from podcast_mcp.engines.models import registry
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import gui as gui_tools
from podcast_mcp.models import (
    Clip,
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
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services import jobs as jobs_module
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import transcript as transcript_service
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.jobs.job import Job
from podcast_mcp.services.pipeline import config_store, run_defaults_for

pytestmark = [pytest.mark.refine_gate, pytest.mark.agent_review_required]

CLAUDE = Implementation(name="claude-code", version="1")
GATES = ("require_transcript_refine", "require_align_accept")
SIDECARS = ("transcript_refine_status.json", "align_accept_status.json")


@pytest.fixture
def project(minimal_project: Path) -> Path:
    return minimal_project


def _review(path: Path, review: AgentReview) -> None:
    loaded = load_project(path)
    loaded.meta.agent_review = review
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(loaded)


async def _agent(path: Path, tool: str, **arguments: Any) -> tuple[bool, str]:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            reply = await client.call_tool(tool, {"project_path": str(path), **arguments})
    return bool(reply.is_error), str(reply.content[0].text)


async def _refused(path: Path, tool: str, **arguments: Any) -> str:
    error, text = await _agent(path, tool, **arguments)
    assert error, text
    return text


async def _ok(path: Path, tool: str, **arguments: Any) -> str:
    error, text = await _agent(path, tool, **arguments)
    assert not error, text
    return text


async def _approved(path: Path, monkeypatch: pytest.MonkeyPatch, **arguments: Any) -> Job:
    manager = jobs_module.JobManager(studio_host=True)
    for name in ("studio_job_manager", "hosted_job_manager"):
        monkeypatch.setattr(jobs_module, name, lambda: manager)
    held = json.loads(await _ok(path, "pipeline_run", **arguments))
    assert held["status"] == "pending_host_approval"
    host_approves(DocumentSyncService.open(path), "ApproveEdits", ids=held["proposal_ids"])
    job = manager.get_job()
    assert job is not None
    return manager.wait(job, timeout=60)


def _waivers(path: Path) -> list[str]:
    artifacts = ProjectWorkspace.open(path).project.artifacts_dir()
    return [name for name in SIDECARS if (artifacts / name).exists()]


def _staged(path: Path) -> tuple[Any, ...]:
    ws = config_store().get(path)
    return (
        ws.config["analysis"]["transcript_refine"]["mode"],
        ws.config["align"]["accept"]["mode"],
        ws.config["analysis"]["speaker_id"].get("expected_speaker_count"),
        ws.config["analysis"]["speaker_id"].get("speaker_count_source"),
        ws.unattended,
        list(ws.enabled_steps or []),
    )


@pytest.mark.asyncio
async def test_an_agent_run_past_the_align_gate_is_refused_before_it_is_held(
    project: Path,
) -> None:
    await _refused(project, "pipeline_run", only_step=GATES[0])
    assert _waivers(project) == []


@pytest.mark.asyncio
async def test_an_approved_run_stops_at_a_gate_the_default_batch_mode_would_waive(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = await _approved(project, monkeypatch, only_step=GATES[1])
    assert (job.status, job.error_code) == ("error", _ALIGN_CODE)
    assert _waivers(project) == []


_CHANGES: list[dict[str, Any]] = [
    {"config": {"analysis": {"transcript_refine": {"mode": "off"}}}},
    {"config": {"align": {"accept": {"mode": "off"}}}},
    {"config": {"align": {"accept": None}}},
    {"config": {"analysis": {"speaker_id": {"speaker_count_source": "user"}}}},
    {"config": {"analysis": {"speaker_id": {"expected_speaker_count": 7}}}},
    {"unattended": True},
]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", _CHANGES)
@pytest.mark.parametrize("tool", ["pipeline_run", "pipeline_set_config_tool"])
async def test_an_agent_cannot_change_what_the_gates_and_speaker_count_read(
    project: Path, tool: str, change: dict[str, Any]
) -> None:
    config_store().put(project, unattended=False)
    before = _staged(project)
    extra = {"only_step": GATES[1]} if tool == "pipeline_run" else {}
    text = await _refused(project, tool, **change, **extra)
    assert "host" in text
    assert _staged(project) == before
    assert _waivers(project) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["pipeline_run", "pipeline_set_config_tool"])
async def test_an_agent_config_keeps_the_hosts_stricter_gate_mode(project: Path, tool: str) -> None:
    config_store().put(project, config={"align": {"accept": {"mode": "require"}}})
    extra = {"only_step": "ingest_tracks"} if tool == "pipeline_run" else {}
    await _ok(project, tool, config={"align": {"max_offset_sec": 30}}, **extra)
    staged = config_store().get(project).config["align"]
    assert staged["accept"]["mode"] == "require"
    assert (staged["max_offset_sec"] == 30) is (tool == "pipeline_set_config_tool")


@pytest.mark.asyncio
async def test_an_agent_may_send_back_the_config_it_read(project: Path) -> None:
    read = json.loads(await _ok(project, "pipeline_get_config_tool"))
    before = _staged(project)
    await _ok(project, "pipeline_set_config_tool", config=read["config"])
    assert _staged(project) == before


@pytest.mark.asyncio
async def test_an_agent_cannot_reset_the_working_set(project: Path) -> None:
    config_store().put(project, unattended=False)
    before = _staged(project)
    await _refused(project, "pipeline_set_config_tool", reset=True)
    assert _staged(project) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("step", GATES)
async def test_an_agent_cannot_take_a_gate_out_of_the_steps(project: Path, step: str) -> None:
    before = _staged(project)
    await _refused(project, "pipeline_run", skip_steps=[step, "debleed_tracks"])
    kept = [name for name in before[-1] if name != step]
    await _refused(project, "pipeline_set_config_tool", enabled_steps=kept)
    assert _staged(project) == before


@pytest.mark.asyncio
async def test_an_agent_run_passes_a_gate_the_host_cleared(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear(project, *reversed(GATES))
    job = await _approved(project, monkeypatch, only_step=GATES[0])
    assert job.status == "ok", job.error


_REFINE_CODE = "transcript_refine_required"
_ALIGN_CODE = "align_accept_required"
_PAST: list[tuple[dict[str, Any], str]] = [
    ({"from_step": "clean_audio"}, _ALIGN_CODE),
    ({"only_step": "export_deliverables"}, _ALIGN_CODE),
    ({"only_step": "render_dialogue_stems"}, _ALIGN_CODE),
    ({"only_step": "reconcile_transcript"}, _ALIGN_CODE),
]
_UNTICKED = ["ingest_tracks", "merge_transcript", "clean_audio"]
_REOPENING = ["ingest_tracks", "transcribe_tracks", "align_tracks", "merge_transcript"]


async def _code(path: Path, **arguments: Any) -> str | None:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            reply = await client.call_tool("pipeline_run", {"project_path": str(path), **arguments})
    assert reply.is_error, reply.content[0].text
    return (reply.structured_content or {}).get("error_code")


def _ran(path: Path) -> list[str]:
    return [s.step for run in load_project(path).pipeline_runs for s in run.steps]


def _clear(path: Path, *steps: str) -> None:
    for step in steps:
        mcp_server.pipeline_run(str(path), only_step=step, unattended=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("job", [False, True])
@pytest.mark.parametrize(("selection", "code"), _PAST)
async def test_an_agent_cannot_start_a_run_past_an_unclear_gate(
    project: Path, monkeypatch: pytest.MonkeyPatch, job: bool, selection: dict[str, Any], code: str
) -> None:
    if job:
        manager = jobs_module.JobManager()
        monkeypatch.setattr(jobs_module, "studio_job_manager", lambda: manager)
    assert await _code(project, **selection) == code
    assert _ran(project) == []
    assert _waivers(project) == []


@pytest.mark.asyncio
async def test_a_run_past_the_refine_gate_needs_it_clear(project: Path) -> None:
    _clear(project, "require_align_accept")
    before = _ran(project)
    assert await _code(project, only_step="export_deliverables") == _REFINE_CODE
    assert _ran(project) == before


@pytest.mark.asyncio
async def test_a_run_past_cleared_gates_goes_ahead(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear(project, *reversed(GATES))
    await _approved(project, monkeypatch, only_step="merge_transcript")
    await _approved(project, monkeypatch, from_step="assemble_timeline", only_step="ingest_tracks")
    assert _ran(project)[-2:] == ["merge_transcript", "ingest_tracks"]


def _clips(path: Path) -> None:
    loaded = load_project(path)
    loaded.clips = [
        Clip(id=t.id, track_id=t.id, source_start=0.0, source_end=1.0, timeline_start=0.0)
        for t in loaded.tracks
    ]
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(loaded)


@pytest.mark.unscoped_ok
@pytest.mark.asyncio
async def test_a_host_cut_does_not_undo_the_align_review_for_a_later_agent_run(
    edited: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clips(edited)
    mcp_server.align_done_tool(str(edited))
    mcp_server.transcript_refine_done_tool(str(edited))
    mcp_server.ripple_delete_tool(str(edited), 0.6, 0.8, override_audio_checks=True)
    assert not ALIGN_GATE.is_clear(load_project(edited))
    await _approved(edited, monkeypatch, from_step="assemble_timeline")
    await _approved(edited, monkeypatch, only_step="export_deliverables")
    assert _ran(edited)[-1] == "export_deliverables"


@pytest.mark.asyncio
async def test_an_align_review_reset_by_align_tracks_holds_an_agent_again(edited: Path) -> None:
    _clips(edited)
    mcp_server.align_done_tool(str(edited))
    mcp_server.transcript_refine_done_tool(str(edited))
    mcp_server.ripple_delete_tool(str(edited), 0.6, 0.8, override_audio_checks=True)
    mcp_server.pipeline_run(str(edited), only_step="align_tracks")
    assert ALIGN_GATE.load(load_project(edited))["status"] == "pending"
    assert await _code(edited, only_step="export_deliverables") == _ALIGN_CODE


@pytest.mark.asyncio
async def test_steps_before_a_gate_may_be_asked_for_before_it_is_clear(project: Path) -> None:
    await _ok(project, "pipeline_run", only_step="ingest_tracks")


@pytest.mark.asyncio
async def test_gates_the_host_unticked_still_hold_an_agent(project: Path) -> None:
    config_store().put(project, enabled_steps=_UNTICKED)
    assert await _code(project) == _ALIGN_CODE
    assert _ran(project) == []


@pytest.mark.asyncio
async def test_an_unticked_gate_is_checked_again_when_the_run_reopens_it(
    edited: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clips(edited)
    config_store().put(edited, enabled_steps=_REOPENING)
    mcp_server.align_done_tool(str(edited))
    job = await _approved(edited, monkeypatch, from_step="align_tracks")
    assert job.error_code == _ALIGN_CODE
    assert "merge_transcript" not in _ran(edited)


@pytest.mark.asyncio
async def test_with_agent_review_off_an_agent_waives_no_gate_and_resets_no_settings(
    project: Path,
) -> None:
    _review(project, "off")
    for step in GATES:
        assert "waived" not in (await _agent(project, "pipeline_run", only_step=step))[1]
    await _ok(project, "pipeline_run", only_step="debleed_tracks")
    off = {"align": {"accept": {"mode": "off"}}}
    await _refused(project, "pipeline_set_config_tool", config=off)
    await _ok(project, "pipeline_set_config_tool", unattended=True)
    await _refused(project, "pipeline_set_config_tool", reset=True)


@pytest.mark.parametrize("step", GATES)
def test_the_hosts_own_call_still_waives(project: Path, step: str) -> None:
    assert "waived (unattended)" in mcp_server.pipeline_run(str(project), only_step=step)


@pytest.fixture
def launched(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    from podcast_mcp.services import app as app_services
    from podcast_mcp.services.collaboration import delegated_sharing as ds_module

    hosts: list[str] = []

    def fake(
        path: str | Path,
        *,
        host: str = "127.0.0.1",
        port: int = 8765,
        open_browser: bool = True,
        **_kwargs: Any,
    ) -> app_services.GuiLaunchResult:
        hosts.append(host)
        return app_services.GuiLaunchResult(
            ok=True,
            url=f"http://{host}:{port}/",
            host=host,
            port=port,
            project_path=str(path),
            already_running=False,
            opened_browser=open_browser,
        )

    monkeypatch.setattr(app_services, "ensure_viewer", fake)
    monkeypatch.setattr(ds_module, "ensure_viewer", fake)
    return hosts


@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["0.0.0.0", "", "::", "192.168.1.5"])
async def test_an_agent_network_studio_launch_follows_delegated_sharing_policy(
    project: Path, launched: list[str], host: str
) -> None:
    _review(project, "required")
    body = json.loads(await _ok(project, "open_gui_tool", host=host, open_browser=False))
    assert body["status"] == "pending_host_approval"
    assert launched == []

    _review(project, "off")
    again = json.loads(await _ok(project, "open_gui_tool", host=host, open_browser=False))
    assert again["status"] == "pending_host_approval"
    assert launched == []


@pytest.mark.asyncio
async def test_loopback_and_the_hosts_own_launch_still_work(
    project: Path, launched: list[str]
) -> None:
    for host in ("127.0.0.1", "localhost"):
        await _ok(project, "open_gui_tool", host=host)
    gui_tools.open_gui_tool(str(project), host="0.0.0.0")
    assert launched == ["127.0.0.1", "localhost", "0.0.0.0"]


@pytest.fixture
def edited(project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    def heard(*_args: Any, **_kwargs: Any) -> tuple[Any, Any]:
        word = SimpleNamespace(word="MACHINE", start=0.1, end=0.4, probability=0.9)
        segment = SimpleNamespace(words=[word], start=0.0, end=0.5)
        return iter([segment]), SimpleNamespace(language="en", duration=0.5)

    for module in (registry, transcript_service):
        monkeypatch.setattr(module, "require_model", lambda *a, **k: None)
    monkeypatch.setattr(
        transcribe.TranscriptionEngine,
        "_get_model",
        lambda _self: SimpleNamespace(transcribe=heard),
    )
    (project.parent / "raw" / "guest.wav").write_bytes(sample_wav.read_bytes())
    loaded = load_project(project)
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
        Transcript(
            track_id=name,
            words=[TranscriptWord(text=name.upper(), start=0.1, end=0.4)],
            user_edited=name == "host",
        )
        for name in ("host", "guest")
    ]
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(loaded)
    return project


def _words(path: Path) -> dict[str, str]:
    return {t.track_id: t.words[0].text for t in load_project(path).transcripts}


_KEPT = {"host": "HOST", "guest": "GUEST"}
_ASR = {"only_step": "transcribe_tracks"}
_CONFIRM = {"transcribe": {"overwrite": True, "overwrite_edited": True}}
_REPLACING: list[tuple[str, dict[str, Any]]] = [
    ("pipeline_run", {**_ASR, "config": _CONFIRM}),
    ("pipeline_run", {**_ASR, "unattended": False, "force_transcribe": True}),
    ("pipeline_run", {**_ASR, "unattended": False, "config": {"transcribe": {"overwrite": True}}}),
    ("pipeline_set_config_tool", {"config": _CONFIRM}),
    ("transcribe_track", {}),
    ("transcribe_track", {"track_id": "host"}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("tool", "arguments"), _REPLACING)
async def test_an_agent_cannot_replace_a_hand_edited_transcript(
    edited: Path, tool: str, arguments: dict[str, Any]
) -> None:
    config_store().put(edited, unattended=False)
    before = config_store().get(edited).config["transcribe"]
    text = await _refused(edited, tool, **arguments)
    assert "host" in text
    assert _words(edited) == _KEPT
    assert config_store().get(edited).config["transcribe"] == before


@pytest.mark.asyncio
async def test_an_agent_cannot_use_a_confirmation_already_in_the_working_set(edited: Path) -> None:
    config_store().put(edited, config=_CONFIRM, unattended=False)
    await _refused(edited, "pipeline_run", **_ASR)
    assert _words(edited) == _KEPT


@pytest.mark.asyncio
async def test_an_agent_run_cannot_replace_an_edit_whose_audio_changed(edited: Path) -> None:
    loaded = load_project(edited)
    loaded.transcripts[0].audio_sha256 = "0" * 64
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(loaded)
    await _refused(edited, "pipeline_run", unattended=False, **_ASR)
    assert _words(edited) == _KEPT


@pytest.mark.asyncio
async def test_the_overwrite_hint_offers_no_skip_that_would_run_nothing(edited: Path) -> None:
    config_store().put(edited, unattended=False)
    text = await _refused(edited, "pipeline_run", force_transcribe=True, **_ASR)
    assert "skip_steps" not in text


@pytest.mark.asyncio
async def test_the_overwrite_hint_leaves_out_unticked_gates(edited: Path) -> None:
    config_store().put(
        edited, unattended=False, enabled_steps=["ingest_tracks", "transcribe_tracks"]
    )
    mcp_server.align_done_tool(str(edited))
    mcp_server.transcript_refine_done_tool(str(edited))
    text = await _refused(edited, "pipeline_run", force_transcribe=True)
    hint = text.split("skip_steps=")[1]
    assert "transcribe_tracks" in hint
    assert "require_" not in hint


@pytest.mark.unscoped_ok
@pytest.mark.asyncio
async def test_an_agent_may_still_transcribe_what_nobody_edited(edited: Path) -> None:
    await _ok(edited, "pipeline_run", **_ASR)
    assert _words(edited) == _KEPT
    held = json.loads(await _ok(edited, "transcribe_track", track_id="guest"))
    assert held["status"] == "pending_host_approval"
    assert _words(edited) == _KEPT


@pytest.mark.unscoped_ok
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "arguments"), [row for row in _REPLACING if row[0] != "pipeline_set_config_tool"]
)
async def test_with_agent_review_off_an_agent_replaces_as_before(
    edited: Path, tool: str, arguments: dict[str, Any]
) -> None:
    _review(edited, "off")
    await _ok(edited, tool, **arguments)
    assert _words(edited)["host"] == "MACHINE"
    assert not run_defaults_for(edited)["transcribe"].get("overwrite_edited")


@pytest.mark.unscoped_ok
def test_the_hosts_own_transcribe_still_replaces_edits(edited: Path) -> None:
    mcp_server.transcribe_track(str(edited), "host")
    assert _words(edited)["host"] == "MACHINE"
