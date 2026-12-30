"""A social clip exported as audio holds what plays there now, not what an older mix held."""

from __future__ import annotations

import json
import subprocess
import threading
import wave
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from mcp.client import Client
from mcp.types import Implementation
from typer.testing import CliRunner

from hold_support import held_items, hold, host
from podcast_mcp.cli.cancel import CANCELLED_EXIT_CODE
from podcast_mcp.cli.main import app
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.export.held_exports import clips_request
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import Clip, EpisodeProject, MediaAsset, Track, TrackRole, save_project
from podcast_mcp.models.actor import without_actor
from podcast_mcp.models.editorial import EditMode
from podcast_mcp.models.episode import SourceRecording
from podcast_mcp.pipeline import steps
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services import jobs
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import ClipService, EditService
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.jobs import manager as jobs_manager
from podcast_mcp.services.pipeline import PipelineService
from polling import wait_for

_RATE = 48_000
_TONES = (300.0, 700.0, 1500.0)  # 4 seconds each


@pytest.fixture(autouse=True)
def _dispatcher_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


@pytest.fixture
def episode(tmp_path: Path) -> ProjectWorkspace:
    project = EpisodeProject.create("Tones", str(tmp_path))
    project.ensure_dirs()
    t = np.arange(4 * _RATE) / _RATE
    sound = np.concatenate([0.2 * np.sin(2 * np.pi * hz * t) for hz in _TONES])
    raw = project.raw_dir() / "host.wav"
    with wave.open(str(raw), "wb") as out:
        out.setparams((1, 2, _RATE, 0, "NONE", ""))
        out.writeframes((sound * 32767).astype("<i2").tobytes())
    media = MediaAsset(path="raw/host.wav", duration_sec=12.0, sample_rate=_RATE, channels=1)
    project.tracks = [Track(id="host", label="Host", role=TrackRole.DIALOGUE, media=media)]
    project.sources = [SourceRecording(id="s", path="raw/host.wav", duration_sec=12.0)]
    project.clips = [
        Clip(
            id="c", track_id="host", source_id="s", source_start=0, source_end=12, timeline_start=0
        )
    ]
    project.timeline.duration_sec = 12.0
    return ProjectWorkspace.open(save_project(project), adopt=False)


def _cut(ws: ProjectWorkspace, start: float, end: float) -> None:
    EditService(ws).cut_range(start, end, mode=EditMode.RIPPLE, track_ids=["host"])


def _pitch(path: str) -> float:
    decode = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        path,
        "-ac",
        "1",
        "-ar",
        str(_RATE),
        "-f",
        "f32le",
        "-",
    ]
    sound = np.frombuffer(subprocess.run(decode, check=True, capture_output=True).stdout, "<f4")
    middle = sound[len(sound) // 4 : -len(sound) // 4]
    return float(np.argmax(np.abs(np.fft.rfft(middle))) * _RATE / len(middle))


def _clip(ws: ProjectWorkspace, start: float, end: float) -> str:
    clips = ClipService(ws)
    made = clips.add_manual(track_id="host", start=start, end=end, title="hook")
    clips.approve([made.id])
    return made.id


def test_a_clip_starts_and_ends_silent_and_keeps_its_length(episode: ProjectWorkspace) -> None:
    # Both edges land on a peak of the 300 Hz tone.
    clip_id = _clip(episode, 1.0 + 1 / 1200, 2.0 + 1 / 1200)
    (written,) = ClipService(episode).export([clip_id])
    with wave.open(written["wav"], "rb") as read:
        rate, channels = read.getframerate(), read.getnchannels()
        sound = np.frombuffer(read.readframes(read.getnframes()), "<i2").reshape(-1, channels)
    padding = 2 * load_defaults()["social_clips"]["padding_ms"] / 1000
    assert len(sound) == pytest.approx((1.0 + padding) * rate, abs=1)
    level = np.abs(sound).max()
    step = round(rate * 0.001)
    assert np.abs(sound[:step]).max() < 0.15 * level
    assert np.abs(sound[-step:]).max() < 0.15 * level


@pytest.mark.parametrize("before", ["the episode was exported", "only a mix was made", "neither"])
def test_a_clip_made_after_a_cut_holds_what_plays_there_now(
    episode: ProjectWorkspace, before: str
) -> None:
    pipeline = PipelineService(episode)
    if before == "the episode was exported":
        pipeline.export_audio()
    elif before == "only a mix was made":
        _clip(episode, 0.5, 2.0)
        ClipService(episode).export()
        ClipService(episode).reject([c.id for c in episode.project.social_clip_candidates])
    _cut(episode, 0.0, 4.0)
    clip_id = _clip(episode, 1.0, 3.0)

    (written,) = ClipService(episode).export([clip_id])

    assert _pitch(written["wav"]) == pytest.approx(700.0, abs=5)
    episode.reload()
    assert episode.project.social_clip_candidates[-1].exported_path


@pytest.mark.asyncio
async def test_an_approved_clip_export_holds_what_plays_at_approval(
    episode: ProjectWorkspace,
) -> None:
    clip_id = _clip(episode, 5.0, 7.0)
    (written,) = ClipService(episode).export([clip_id])
    with without_actor():
        async with Client(
            mcp_server.mcp, client_info=Implementation(name="claude-code", version="1")
        ) as client:
            reply = await client.call_tool(
                "export_social_clips_tool", {"project_path": str(episode.path), "ids": [clip_id]}
            )
    [item_id] = json.loads(reply.content[0].text)["proposal_ids"]
    _cut(ProjectWorkspace.open(episode.path, adopt=False), 0.0, 4.0)

    result = host(DocumentSyncService.open(episode.path), "ApproveEdits", ids=[item_id])

    assert result["held"] == []
    assert _pitch(written["wav"]) == pytest.approx(700.0, abs=5)


@pytest.mark.parametrize("lands_meanwhile", ["a comment", "a cut"])
def test_approving_a_clip_export_mixes_without_the_project_lock(
    episode: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch, lands_meanwhile: str
) -> None:
    clip_id = _clip(episode, 5.0, 7.0)
    (written,) = ClipService(episode).export([clip_id])
    item_id = hold(
        DocumentSyncService.open(episode.path),
        "ExportSocialClips",
        **clips_request(ProjectWorkspace.open(episode.path).project, [clip_id]),
    )
    _cut(ProjectWorkspace.open(episode.path, adopt=False), 0.0, 4.0)

    saved: list[str] = []

    def save_from_elsewhere() -> None:
        with write_grant(WriteGrantKind.DISPATCHER):
            other = ProjectWorkspace.open(episode.path, adopt=False)
            if lands_meanwhile == "a cut":
                _cut(other, 0.0, 1.0)
            else:
                host(
                    DocumentSyncService(other),
                    "AddComment",
                    body="note",
                    author="Host",
                    timeline_start=1.0,
                )
        saved.append(lands_meanwhile)

    real = steps.master_loudness
    saved_during_mix: list[list[str]] = []

    def mix(*args: Any, **kwargs: Any) -> Any:
        if not saved_during_mix:
            other = threading.Thread(target=save_from_elsewhere, daemon=True)
            other.start()
            other.join(timeout=20)
            saved_during_mix.append(list(saved))
        return real(*args, **kwargs)

    monkeypatch.setattr(steps, "master_loudness", mix)

    result = host(DocumentSyncService.open(episode.path), "ApproveEdits", ids=[item_id])

    assert saved_during_mix == [[lands_meanwhile]]
    if lands_meanwhile == "a cut":
        assert [h["reason"] for h in result["held"]] == [
            "The project changed while the approval was running. Review it and approve it again"
        ]
        result = host(DocumentSyncService.open(episode.path), "ApproveEdits", ids=[item_id])
    assert result["held"] == []
    assert _pitch(written["wav"]) == pytest.approx(700.0, abs=5)


@pytest.mark.parametrize("surface", ["cli", "studio"])
def test_the_cli_and_studio_approve_a_clip_export_over_a_stale_mix(
    episode: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch, surface: str
) -> None:
    clip_id = _clip(episode, 5.0, 7.0)
    (written,) = ClipService(episode).export([clip_id])
    item_id = hold(
        DocumentSyncService.open(episode.path),
        "ExportSocialClips",
        **clips_request(ProjectWorkspace.open(episode.path).project, [clip_id]),
    )
    _cut(ProjectWorkspace.open(episode.path, adopt=False), 0.0, 4.0)

    if surface == "cli":
        approve = ["edit", "approve", "--project", str(episode.path), "--ids", item_id]
        ran = CliRunner().invoke(app, approve)
        assert ran.exit_code == 0, ran.output
    else:
        monkeypatch.setattr(jobs_manager, "_SHARED_JOBS", None)
        manager = jobs.shared_job_manager(reset=True, studio_host=True)
        try:
            result = host(DocumentSyncService.open(episode.path), "ApproveEdits", ids=[item_id])
            assert [h["code"] for h in result["held"]] == ["running"]
            job = next(
                j for j in manager.slot_jobs() if j.held is not None and j.held.item_id == item_id
            )
            manager.wait(job, timeout=90)
            assert (job.kind, job.label, job.status) == ("export", "Export clips", "ok"), job.error
        finally:
            for active in manager.slot_jobs():
                manager.cancel(active.id)
                manager.wait(active, timeout=60)
            monkeypatch.setattr(jobs_manager, "_SHARED_JOBS", None)

    assert held_items(DocumentSyncService.open(episode.path)) == []
    assert _pitch(written["wav"]) == pytest.approx(700.0, abs=5)


def test_studio_clip_export_job_runs_without_holding_the_project_lock(
    episode: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip_id = _clip(episode, 5.0, 7.0)
    (written,) = ClipService(episode).export([clip_id])
    item_id = hold(
        DocumentSyncService.open(episode.path),
        "ExportSocialClips",
        **clips_request(ProjectWorkspace.open(episode.path).project, [clip_id]),
    )
    _cut(ProjectWorkspace.open(episode.path, adopt=False), 0.0, 4.0)

    rendering, release = threading.Event(), threading.Event()
    real = steps.master_loudness

    def gated(*args: Any, **kwargs: Any) -> Any:
        rendering.set()
        assert release.wait(60)
        return real(*args, **kwargs)

    monkeypatch.setattr(steps, "master_loudness", gated)
    monkeypatch.setattr(jobs_manager, "_SHARED_JOBS", None)
    manager = jobs.shared_job_manager(reset=True, studio_host=True)
    try:
        result = host(DocumentSyncService.open(episode.path), "ApproveEdits", ids=[item_id])
        assert [h["code"] for h in result["held"]] == ["running"]
        job = next(
            j for j in manager.slot_jobs() if j.held is not None and j.held.item_id == item_id
        )
        try:
            wait_for(rendering.is_set, timeout=60)
            assert held_items(DocumentSyncService.open(episode.path)) == []
            host(
                DocumentSyncService.open(episode.path),
                "RenameProject",
                name="renamed while exporting clips",
            )
        finally:
            release.set()
        manager.wait(job, timeout=90)
        assert (job.kind, job.status) == ("export", "ok"), job.error
    finally:
        for active in manager.slot_jobs():
            manager.cancel(active.id)
            manager.wait(active, timeout=60)
        monkeypatch.setattr(jobs_manager, "_SHARED_JOBS", None)

    assert _pitch(written["wav"]) == pytest.approx(700.0, abs=5)
    reloaded = ProjectWorkspace.open(episode.path, adopt=False).project
    assert reloaded.meta.name == "renamed while exporting clips"
    assert reloaded.social_clip_candidates[-1].exported_path == str(
        Path(written["wav"]).relative_to(episode.path.parent)
    )


def _retime(ws: ProjectWorkspace) -> None:
    [clip] = ws.project.social_clip_candidates
    ClipService(ws).update_times(clip.id, start=5.0, end=7.0)


def _cut_before(ws: ProjectWorkspace) -> None:
    _cut(ws, 0.0, 1.0)


@pytest.mark.parametrize("change", [_retime, _cut_before])
def test_a_clip_changed_while_its_file_is_written_stays_out_of_date(
    episode: ProjectWorkspace,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[ProjectWorkspace], None],
) -> None:
    clip_id = _clip(episode, 1.0, 3.0)
    from podcast_mcp.engines.ffmpeg import FFmpegEngine

    real = FFmpegEngine.extract_segment

    def edited_meanwhile(self, src, out, start, end):
        change(ProjectWorkspace.open(episode.path, adopt=False))
        return real(self, src, out, start, end)

    monkeypatch.setattr("podcast_mcp.clips.social.FFmpegEngine.extract_segment", edited_meanwhile)
    (written,) = ClipService(episode).export([clip_id])

    assert _pitch(written["wav"]) == pytest.approx(300.0, abs=5)
    [clip] = ProjectWorkspace.open(episode.path, adopt=False).project.social_clip_candidates
    assert clip.exported_path is None


def _export_by_command(ws: ProjectWorkspace):
    return CliRunner().invoke(app, ["clips", "export", "--project", str(ws.path)])


def test_the_command_names_a_missing_recording(episode: ProjectWorkspace) -> None:
    _clip(episode, 1.0, 3.0)
    (episode.project.raw_dir() / "host.wav").unlink()
    result = _export_by_command(episode)
    assert result.exit_code == 1
    assert "A track's recording is missing" in result.output


def test_the_command_can_be_cancelled(
    episode: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clip(episode, 1.0, 3.0)
    monkeypatch.setattr("podcast_mcp.cli.clips.sigint_cancel", lambda: nullcontext(lambda: True))
    result = _export_by_command(episode)
    assert result.exit_code == CANCELLED_EXIT_CODE
    assert "Export cancelled" in result.output
    assert not list(episode.project.export_dir().rglob("*.wav"))
