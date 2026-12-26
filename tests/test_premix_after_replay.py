"""A replay that drops a rendered track must not leave an old mix passing as current."""

from __future__ import annotations

import pytest

from podcast_mcp.engines.play_audit import (
    premix_hash_path,
    premix_is_stale,
    premix_path,
    probe_wav_duration_sec,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import ClipService, PlayService
from podcast_mcp.services.document.golden_ear_workspace import copy_relocated_project
from podcast_mcp.services.pipeline import PipelineService
from podcast_mcp.util.tracks import stem_path
from test_clip_audio_follows_edits import _clip, _cut, _dispatcher_grant, _pitch, episode

__all__ = ["_dispatcher_grant", "episode"]


def _replay_drops_the_rendered_track(ws: ProjectWorkspace) -> None:
    """What an assistant's play with ``rerender`` does: a fresh window, and no stem left."""
    PlayService(ws)._processed_audio("host", 0.0, 2.0, rerender=True)
    assert not stem_path(ws.project, "host").exists()


def test_a_replay_after_a_cut_does_not_leave_the_old_mix_current(episode: ProjectWorkspace) -> None:
    PipelineService(episode).export_audio()
    _cut(episode, 0.0, 4.0)
    clip_id = _clip(episode, 1.0, 3.0)
    _replay_drops_the_rendered_track(episode)
    assert premix_is_stale(episode.project, episode.effective_config())

    PipelineService(episode).export_audio()

    assert probe_wav_duration_sec(premix_path(episode.project)) == pytest.approx(8.0, abs=0.01)
    (written,) = ClipService(episode).export([clip_id])
    assert _pitch(written["wav"]) == pytest.approx(700.0, abs=5)


def test_a_replay_without_an_edit_keeps_the_mix_current(episode: ProjectWorkspace) -> None:
    PipelineService(episode).export_audio()
    mixed = premix_path(episode.project).stat().st_mtime_ns
    _replay_drops_the_rendered_track(episode)
    assert not premix_is_stale(episode.project, episode.effective_config())

    PipelineService(episode).export_audio()
    assert premix_path(episode.project).stat().st_mtime_ns == mixed


def test_a_mix_that_recorded_no_tracks_stays_unknown(episode: ProjectWorkspace) -> None:
    PipelineService(episode).export_audio()
    record = premix_hash_path(episode.project)
    lines = record.read_text(encoding="utf-8").splitlines()
    record.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
    _cut(episode, 0.0, 4.0)
    _replay_drops_the_rendered_track(episode)
    assert not premix_is_stale(episode.project, episode.effective_config())


def test_a_scratch_copy_without_stems_keeps_its_mix(
    episode: ProjectWorkspace, tmp_path_factory: pytest.TempPathFactory
) -> None:
    PipelineService(episode).export_audio()
    copy = copy_relocated_project(episode.path, tmp_path_factory.mktemp("scratch") / "copy")
    ws = ProjectWorkspace.open(copy)
    assert premix_path(ws.project).is_file() and not stem_path(ws.project, "host").exists()
    assert not premix_is_stale(ws.project, ws.effective_config())
