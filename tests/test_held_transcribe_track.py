"""An assistant's ``transcribe_track`` waits for the host, then runs the transcribe step (#3125)."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from hold_support import held_items, host
from podcast_mcp.cli.main import app
from podcast_mcp.engines import transcribe
from podcast_mcp.engines.models import registry
from podcast_mcp.gui.routes.pipeline_jobs import PipelineJobStartSpec, start_pipeline_job
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import (
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
)
from podcast_mcp.pipeline import runner
from podcast_mcp.pipeline import steps as pipeline_steps
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document import transcript as document_transcript
from podcast_mcp.services.document.pending_mapper import map_pending_edits_to_timeline
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.jobs import manager as jobs_manager
from podcast_mcp.services.pipeline import build_config_payload, config_store
from podcast_mcp.util.hashing import sha256_file
from test_held_pipeline_run import (
    AUTHOR,
    _approve,
    _edit_transcript,
    _finish,
    _pending,
    _raw,
    _run,
    _save,
    jobs,
    project,
    steps,
)

pytestmark = [pytest.mark.refine_gate, pytest.mark.agent_review_required]

__all__ = ["jobs", "project", "steps"]


class FakeWhisper:
    def __init__(self) -> None:
        self.decodes = 0
        self.blocked = False
        self.entered = threading.Event()
        self.release = threading.Event()

    def transcribe(self, *_args: Any, **_kwargs: Any) -> tuple[Any, Any]:
        self.decodes += 1
        if self.blocked:
            self.entered.set()
            assert self.release.wait(60)
        word = SimpleNamespace(word="MACHINE", start=0.1, end=0.4, probability=0.9)
        segment = SimpleNamespace(words=[word], start=0.0, end=0.5)
        return iter([segment]), SimpleNamespace(language="en", duration=0.5)


@pytest.fixture
def asr(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> FakeWhisper:
    real = pipeline_steps.transcribe_tracks
    request.getfixturevalue("steps")
    monkeypatch.setitem(runner._STEP_MAP, "transcribe_tracks", real)
    monkeypatch.setattr(
        runner,
        "PIPELINE_STEPS",
        [(n, real if n == "transcribe_tracks" else fn) for n, fn in runner.PIPELINE_STEPS],
    )
    model = FakeWhisper()
    monkeypatch.setattr(registry, "require_model", lambda *a, **k: None)
    monkeypatch.setattr(transcribe.TranscriptionEngine, "_get_model", lambda _self: model)
    return model


async def _hold(path: Path, **arguments: Any) -> str:
    reply = await _raw(path, "transcribe_track", **arguments)
    assert not reply.is_error, reply.content[0].text
    body = json.loads(reply.content[0].text)
    assert body["status"] == "pending_host_approval"
    assert "read `run`" in body["message"]
    return str(body["proposal_ids"][0])


async def _refused(path: Path, **arguments: Any) -> str:
    reply = await _raw(path, "transcribe_track", **arguments)
    assert reply.is_error
    assert _pending(path) == []
    return str(reply.content[0].text)


def _add_music(path: Path, sample_wav: Path) -> None:
    (path.parent / "raw" / "music.wav").write_bytes(sample_wav.read_bytes())
    loaded = load_project(path)
    loaded.tracks.append(
        Track(
            id="music",
            label="Music",
            role=TrackRole.MUSIC,
            media=MediaAsset(path="raw/music.wav", duration_sec=1.0),
        )
    )
    _save(loaded)


def _words(path: Path) -> dict[str, str]:
    return {t.track_id: t.words[0].text for t in load_project(path).transcripts}


def _card(path: Path) -> dict[str, Any]:
    items = held_items(DocumentSyncService.open(path))
    (row,) = map_pending_edits_to_timeline(load_project(path), items)
    return dict(row)


@pytest.mark.asyncio
async def test_a_named_track_alone_is_transcribed_after_approval_in_one_undo_step(
    project: Path, asr: FakeWhisper, jobs: jobs_manager.JobManager
) -> None:
    item = await _hold(project, track_id="guest")
    assert (asr.decodes, _words(project)) == (0, {"host": "HOST", "guest": "GUEST"})
    assert jobs.get_job() is None
    card = _card(project)
    assert card["label"] == "Transcribe Guest"
    assert card["details"] == ["Replaces the transcript if there is one"]

    assert _approve(project, item)["held"][0]["reason"] == "Transcribing Guest in the background"
    assert _finish(jobs).status == "ok"

    assert _words(project) == {"host": "HOST", "guest": "MACHINE"}
    history = load_project(project).history
    assert AUTHOR in {e.author for e in history.entries}
    mcp_server.history_undo(str(project))
    assert _words(project) == {"host": "HOST", "guest": "GUEST"}


@pytest.mark.asyncio
async def test_the_card_of_a_track_with_no_transcript_claims_none(
    project: Path, asr: FakeWhisper
) -> None:
    loaded = load_project(project)
    loaded.transcripts = [t for t in loaded.transcripts if t.track_id != "guest"]
    _save(loaded)

    await _hold(project, track_id="guest")

    card = _card(project)
    assert card["label"] == "Transcribe Guest"
    assert card["details"] == ["Replaces the transcript if there is one"]


@pytest.mark.asyncio
async def test_all_dialogue_tracks_reuse_the_asr_cache(
    project: Path, asr: FakeWhisper, jobs: jobs_manager.JobManager
) -> None:
    config_store().put(project, config={"transcribe": {"language": "de"}})
    first = await _hold(project)
    card = _card(project)
    assert card["label"] == "Transcribe all dialogue tracks"
    assert card["details"] == [
        "Replaces any transcripts they have",
        'transcribe.language = "de"',
    ]
    assert _approve(project, first)["held"][0]["reason"] == "Transcribing in the background"
    assert _finish(jobs).status == "ok"
    assert _words(project) == {"host": "MACHINE", "guest": "MACHINE"}
    decoded = asr.decodes
    assert decoded

    again = await _hold(project)
    assert _run(project, jobs, again).status == "ok"

    assert asr.decodes == decoded


@pytest.mark.asyncio
async def test_a_track_that_is_not_dialogue_is_transcribed(
    project: Path, asr: FakeWhisper, jobs: jobs_manager.JobManager, sample_wav: Path
) -> None:
    _add_music(project, sample_wav)

    item = await _hold(project, track_id="music")
    assert _run(project, jobs, item).status == "ok"

    assert _words(project) == {"host": "HOST", "guest": "GUEST", "music": "MACHINE"}


@pytest.mark.asyncio
async def test_a_host_edit_made_while_it_transcribes_is_kept(
    project: Path, asr: FakeWhisper, jobs: jobs_manager.JobManager
) -> None:
    asr.blocked = True
    item = await _hold(project, track_id="guest")
    assert _approve(project, item)["held"][0]["code"] == "running"
    assert asr.entered.wait(60)

    host(DocumentSyncService.open(project), "SetTrackFader", track_id="host", fader_db=-3.0)
    asr.release.set()

    assert _finish(jobs).status == "ok"
    assert load_project(project).track_by_id("host").fader_db == -3.0
    assert _words(project) == {"host": "HOST", "guest": "MACHINE"}


@pytest.mark.asyncio
async def test_a_hand_edited_transcript_is_refused_at_hold(project: Path, asr: FakeWhisper) -> None:
    _edit_transcript(project)
    for arguments in ({}, {"track_id": "host"}):
        assert "Track host" in await _refused(project, **arguments)
    assert asr.decodes == 0


@pytest.mark.asyncio
async def test_a_refused_run_names_only_the_transcripts_it_would_replace(
    project: Path, asr: FakeWhisper
) -> None:
    loaded = load_project(project)
    for transcript in loaded.transcripts:
        transcript.user_edited = True
        audio = project.parent / "raw" / f"{transcript.track_id}.wav"
        changed = transcript.track_id == "guest"
        transcript.audio_sha256 = "0" * 64 if changed else sha256_file(audio)
    _save(loaded)

    reply = await _raw(project, "pipeline_run", only_step="transcribe_tracks")

    message = reply.content[0].text
    assert "(Track guest)" in message
    assert "Track host" not in message
    assert "other tracks" not in message


@pytest.mark.asyncio
async def test_a_refused_non_dialogue_track_names_a_command_that_replaces_it(
    project: Path, asr: FakeWhisper, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(document_transcript, "require_model", lambda *a, **k: None)
    _add_music(project, sample_wav)
    loaded = load_project(project)
    mine = TranscriptWord(text="MINE", start=0.1, end=0.4)
    loaded.transcripts.append(Transcript(track_id="music", words=[mine], user_edited=True))
    _save(loaded)

    message = await _refused(project, track_id="music")

    assert "Run again from here" not in message
    command = message.split("`")[1].split()
    assert command[:2] == ["podcast", "transcribe"]
    argv = [str(project) if part == "<episode>" else part for part in command[1:]]
    with write_grant(WriteGrantKind.DISPATCHER):  # the CLI's direct write only warns outside tests
        result = CliRunner().invoke(app, argv)
    assert result.exit_code == 0, result.output
    assert _words(project)["music"] == "MACHINE"


@pytest.mark.asyncio
async def test_a_transcript_edited_after_the_hold_is_refused_at_approval(
    project: Path, asr: FakeWhisper, jobs: jobs_manager.JobManager
) -> None:
    item = await _hold(project, track_id="host")
    _edit_transcript(project)

    job = _run(project, jobs, item)

    assert (job.status, job.error_code) == ("error", "actor_not_permitted")
    assert _pending(project) == [item]
    assert (asr.decodes, _words(project)["host"]) == (0, "MINE")


@pytest.mark.asyncio
async def test_an_unknown_track_is_refused_at_hold_and_a_removed_one_at_approval(
    project: Path, asr: FakeWhisper, jobs: jobs_manager.JobManager
) -> None:
    assert "nobody" in await _refused(project, track_id="nobody")
    item = await _hold(project, track_id="guest")
    loaded = load_project(project)
    loaded.tracks = [t for t in loaded.tracks if t.id != "guest"]
    _save(loaded)

    job = _run(project, jobs, item)

    assert (job.status, job.error_code) == ("error", "track_not_found")
    assert _pending(project) == [item]
    assert asr.decodes == 0


@pytest.mark.asyncio
async def test_a_staged_track_choice_does_not_narrow_all_tracks(
    project: Path, asr: FakeWhisper, jobs: jobs_manager.JobManager
) -> None:
    config_store().put(project, config={"transcribe": {"track_ids": ["guest"]}})

    item = await _hold(project)

    assert _card(project)["label"] == "Transcribe all dialogue tracks"
    assert _run(project, jobs, item).status == "ok"
    assert _words(project) == {"host": "MACHINE", "guest": "MACHINE"}


def _host_transcribes_again(path: Path, manager: jobs_manager.JobManager) -> None:
    job = start_pipeline_job(
        manager,
        path,
        PipelineJobStartSpec(
            config=dict(build_config_payload(path)["config"]),
            from_step=None,
            only_step="transcribe_tracks",
            skip_steps=None,
            unattended=True,
            force_transcribe=True,
            overwrite_edited=True,
            retime_words=False,
        ),
    )
    assert manager.wait(job, timeout=60).status == "ok"


@pytest.mark.asyncio
async def test_an_assistant_cannot_stage_run_only_settings_onto_the_hosts_run(
    project: Path, asr: FakeWhisper, jobs: jobs_manager.JobManager
) -> None:
    reply = await _raw(
        project,
        "pipeline_set_config_tool",
        config={"transcribe": {"track_ids": ["guest"], "reuse_asr_cache": True}},
    )
    assert not reply.is_error, reply.content[0].text

    _host_transcribes_again(project, jobs)
    assert _words(project) == {"host": "MACHINE", "guest": "MACHINE"}
    decoded = asr.decodes

    _host_transcribes_again(project, jobs)

    assert asr.decodes == 2 * decoded


@pytest.mark.parametrize("transcribe_value", [None, "x", []])
def test_a_transcribe_setting_that_is_not_a_mapping_is_stored(
    project: Path, transcribe_value: object
) -> None:
    stored = config_store().put(project, config={"transcribe": transcribe_value})

    assert stored.config["transcribe"] == transcribe_value


@pytest.mark.asyncio
async def test_no_one_submits_a_transcription_but_the_tools(project: Path) -> None:
    reply = await _raw(
        project,
        "submit_document_command_tool",
        command_type="RunPipeline",
        payload={"steps": ["transcribe_tracks"], "settings": {}},
    )
    assert reply.is_error
    assert "transcribe_track" in reply.content[0].text
