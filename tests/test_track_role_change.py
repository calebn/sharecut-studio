"""A track that is a voice again loses what the music mix and ducking wrote on it."""

from __future__ import annotations

from pathlib import Path

import pytest

from podcast_mcp.edits.pipeline_restorers import apply_and_archive_balance
from podcast_mcp.engines.ducking import EnvPoint
from podcast_mcp.engines.music_mix import compose_music_envelope
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EpisodeService

DRAWN = EnvPoint("mine", 0.5, 0.7)


def _points(project: EpisodeProject) -> list[EnvPoint]:
    envelope = project.volume_envelope_for("guest")
    return [EnvPoint(p.id, p.time, p.value) for p in envelope.points] if envelope else []


def _mix_as_music(project: EpisodeProject) -> None:
    points, *_ = compose_music_envelope(
        [DRAWN], 1.0, 0.2, 0.2, speech_spans=[(0.3, 0.6)], duck_db=-9.0, has_dialogue=True
    )
    assert len(points) > 5
    project.automation_envelopes = [
        AutomationEnvelope(
            track_id="guest",
            points=[AutomationPoint(id=p.id, time=p.time, value=p.value) for p in points],
        )
    ]
    track = project.track_by_id("guest")
    assert track is not None
    track.gain_db = -8.1


def _balance(project: EpisodeProject) -> None:
    track = project.track_by_id("guest")
    assert track is not None
    apply_and_archive_balance(project, [(track, 2.5, -20.0, True, "digest")], target_lufs=-17.5)


@pytest.fixture
def episode(minimal_project: Path) -> EpisodeService:
    ws = ProjectWorkspace.open(minimal_project)

    def add(project: EpisodeProject) -> None:
        media = MediaAsset(path="raw/host.wav", duration_sec=1.0, sample_rate=48000, channels=1)
        project.timeline.tracks = [
            Track(id=name, label=name, role=TrackRole.DIALOGUE, media=media)
            for name in ("host", "guest")
        ]

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before add", "after add", add)
    return EpisodeService(ws)


def _set_role(episode: EpisodeService, role: str) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        episode.set_track_meta("guest", role=role)


@pytest.mark.parametrize("balanced", [False, True])
def test_a_voice_again_has_its_own_level_and_no_dips(
    episode: EpisodeService, balanced: bool
) -> None:
    ws = episode.ws
    with write_grant(WriteGrantKind.DISPATCHER):
        if balanced:
            ws.mutate("before balance", "after balance", _balance)
        _set_role(episode, TrackRole.MUSIC.value)
        ws.mutate("before mix", "after mix", _mix_as_music)
    _set_role(episode, TrackRole.DIALOGUE.value)
    track = ws.project.track_by_id("guest")
    assert track is not None
    assert track.gain_db == (2.5 if balanced else 0.0)
    assert _points(ws.project) == [DRAWN]


def test_a_voice_again_has_its_level_when_the_mix_points_were_cleared(
    episode: EpisodeService,
) -> None:
    ws = episode.ws

    def clear(project: EpisodeProject) -> None:
        project.automation_envelopes = []

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before balance", "after balance", _balance)
        _set_role(episode, TrackRole.MUSIC.value)
        ws.mutate("before mix", "after mix", _mix_as_music)
        ws.mutate("before clear", "after clear", clear)
    _set_role(episode, TrackRole.DIALOGUE.value)
    track = ws.project.track_by_id("guest")
    assert track is not None
    assert track.gain_db == 2.5


def test_a_voice_marked_as_music_by_mistake_keeps_its_level(episode: EpisodeService) -> None:
    ws = episode.ws

    def level(project: EpisodeProject) -> None:
        track = project.track_by_id("guest")
        assert track is not None
        track.gain_db = 3.0
        project.automation_envelopes = [
            AutomationEnvelope(
                track_id="guest", points=[AutomationPoint(id="mine", time=0.5, value=0.7)]
            )
        ]

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before level", "after level", level)
    _set_role(episode, TrackRole.SFX.value)
    _set_role(episode, TrackRole.DIALOGUE.value)
    track = ws.project.track_by_id("guest")
    assert track is not None
    assert track.gain_db == 3.0
    assert _points(ws.project) == [DRAWN]
