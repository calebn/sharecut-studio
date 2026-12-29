"""An exported social clip is current while its passage plays what the file was written with."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.join_modes import set_clip_join_mode
from podcast_mcp.edits.timeline_ops import split_clip
from podcast_mcp.export.clip_audio import ClipAudio
from podcast_mcp.export.held_audio import record_held_audio
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    Clip,
    ClipMuteRegion,
    EpisodeProject,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    RoomToneFill,
    SocialClipCandidate,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    save_project,
)
from podcast_mcp.project.io import copy_relocated_workspace
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import ExportFilesService

DEFAULTS = load_defaults()


@pytest.fixture
def project(tmp_path: Path) -> EpisodeProject:
    """Two people and music for 30 s each, and a social clip from 10 s to 15 s."""
    project = EpisodeProject.create("clips", str(tmp_path / "ws"))
    project.ensure_dirs()
    for lane, role in (
        ("host", TrackRole.DIALOGUE),
        ("guest", TrackRole.DIALOGUE),
        ("music", TrackRole.MUSIC),
    ):
        media = MediaAsset(path=f"raw/{lane}.wav", duration_sec=30.0)
        project.tracks.append(Track(id=lane, label=lane, role=role, media=media))
        project.clips.append(
            Clip(id=lane, track_id=lane, source_start=0.0, source_end=30.0, timeline_start=0.0)
        )
    project.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="um", start=12.0, end=12.4)])
    ]
    project.social_clip_candidates = [
        SocialClipCandidate(id="s1", track_id="host", start=10.0, end=15.0)
    ]
    return project


def _digest(project: EpisodeProject) -> str:
    return ClipAudio(project, DEFAULTS).digest(project.social_clip_candidates[0])


def _clip(project: EpisodeProject, clip_id: str) -> Clip:
    return next(clip for clip in project.clips if clip.id == clip_id)


def _volume(project: EpisodeProject, *points: tuple[float, float]) -> None:
    project.automation_envelopes = [
        AutomationEnvelope(
            track_id="music",
            parameter="volume",
            points=[AutomationPoint(id=str(at), time=at, value=value) for at, value in points],
        )
    ]


def _mute(at: float) -> Callable[[EpisodeProject], None]:
    region = ClipMuteRegion(start_s=at, end_s=at + 1.0)
    return lambda project: _clip(project, "host").mute_regions.append(region)


def _tone(project: EpisodeProject) -> None:
    fill = RoomToneFill(source_id="room-tone-1", start_s=0.0, end_s=1.0)
    _clip(project, "guest").mute_regions[0].fill = fill


def _effect(project: EpisodeProject) -> None:
    effect = ProcessingEffect(effect="highpass", params={"frequency": 80})
    project.processing_chains = [ProcessingChain(track_id="host", effects=[effect])]


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(lambda p: setattr(p.transcripts[0].words[0], "ignored", True), id="word"),
        pytest.param(_mute(12.0), id="mute"),
        pytest.param(lambda p: setattr(p.tracks[1], "muted", True), id="track mute"),
        pytest.param(lambda p: setattr(p.tracks[1], "fader_db", -3.0), id="fader"),
        pytest.param(lambda p: setattr(p.tracks[0], "gain_db", 4.0), id="voice level"),
        pytest.param(lambda p: setattr(_clip(p, "host"), "gain_db", -12.0), id="clip gain"),
        pytest.param(lambda p: setattr(_clip(p, "guest"), "timeline_start", 2.0), id="move"),
        pytest.param(lambda p: _volume(p, (12.0, 1.0), (13.0, 0.5)), id="volume point"),
        pytest.param(_effect, id="effect"),
        pytest.param(
            lambda p: setattr(_clip(p, "guest").mute_regions[0], "fade_in_ms", 400), id="mute fade"
        ),
        pytest.param(_tone, id="room tone"),
        pytest.param(lambda p: setattr(_clip(p, "music"), "fade_in_ms", 13_000), id="fade in"),
        pytest.param(lambda p: setattr(_clip(p, "music"), "fade_out_ms", 20_000), id="fade out"),
    ],
)
def test_an_edit_inside_the_passage_changes_what_it_plays(project, edit) -> None:
    _clip(project, "guest").mute_regions = [ClipMuteRegion(start_s=11.0, end_s=12.0)]
    before = _digest(project)
    edit(project)
    assert _digest(project) != before


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(_mute(20.0), id="mute"),
        pytest.param(lambda p: _volume(p, (20.0, 1.0), (22.0, 0.5)), id="volume point"),
        pytest.param(lambda p: setattr(_clip(p, "music"), "fade_in_ms", 9_000), id="fade"),
        pytest.param(lambda p: setattr(p.tracks[2], "gain_db", -9.0), id="music staging"),
        pytest.param(lambda p: setattr(p.tracks[0], "label", "Ana"), id="name"),
        pytest.param(lambda p: p.tracks.reverse(), id="track order"),
        pytest.param(
            lambda p: p.clips.append(
                Clip(id="x", track_id="host", source_start=0, source_end=5, timeline_start=40)
            ),
            id="insert",
        ),
    ],
)
def test_an_edit_elsewhere_does_not(project, edit) -> None:
    before = _digest(project)
    edit(project)
    assert _digest(project) == before


def test_a_cut_at_any_sample_before_the_passage_does_not(project) -> None:
    before = _digest(project)
    [social] = project.social_clip_candidates
    for sample in (24, 72, 48_024, 100_001, 211_176):
        moved = project.model_copy(deep=True)
        for clip in moved.clips:
            clip.timeline_start -= sample / 48_000
        [clip] = moved.social_clip_candidates
        clip.start, clip.end = social.start - sample / 48_000, social.end - sample / 48_000
        assert _digest(moved) == before


def _split(project: EpisodeProject, at: float) -> None:
    split_clip(project, "music", at, defaults=DEFAULTS)


def _at(project: EpisodeProject, start: float) -> Clip:
    return next(c for c in project.clips if c.track_id == "music" and c.timeline_start == start)


def test_a_fade_that_a_split_shortens_no_longer_reaches_the_passage(project) -> None:
    plain = _digest(project)
    _clip(project, "music").fade_out_ms = 20_000
    fading = _digest(project)
    _split(project, 20.0)
    assert _digest(project) == plain != fading
    _at(project, 20.0).fade_out_ms = 2_000
    assert _digest(project) == plain


def test_the_join_before_the_passage_counts_where_its_fade_reaches_it(project) -> None:
    plain = _digest(project)
    _split(project, 9.0)
    assert _digest(project) == plain
    right = _at(project, 9.0)
    right.fade_in_ms = 4_000
    assert _digest(project) != plain
    set_clip_join_mode(project, right.id, "cut")
    assert _digest(project) == plain


def test_a_fade_where_the_passage_starts_with_the_show_changes_it(project) -> None:
    project.social_clip_candidates[0].start = 0.1
    before = _digest(project)
    _clip(project, "host").fade_in_ms = 3_000
    assert _digest(project) != before


def test_a_cut_before_a_volume_ramp_does_not(project) -> None:
    """The ramp's value at the passage's end is 0.7425, which a cut must not round the other way."""
    _volume(project, (10.0, 1.0), (20.0, 0.5))
    before = _digest(project)
    for sample in range(24, 211_176, 7_003):
        by = sample / 48_000
        moved = project.model_copy(deep=True)
        for clip in moved.clips:
            clip.timeline_start -= by
        for point in moved.automation_envelopes[0].points:
            point.time -= by
        [clip] = moved.social_clip_candidates
        clip.start, clip.end = clip.start - by, clip.end - by
        assert _digest(moved) == before


@pytest.mark.parametrize(
    "yaml", ["social_clips: {padding_ms: abc}\n", "social_clips: [1]\n", "inaudible_cuts: [1]\n"]
)
def test_the_listing_opens_with_settings_of_the_wrong_type(project, monkeypatch, yaml) -> None:
    ws = ProjectWorkspace(project.workspace_path() / "episode.sharecut", project)
    project.social_clip_candidates[0].exported_path = "export/clips/s1.wav"
    file = project.export_dir() / "clips" / "s1.wav"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"RIFF" + b"\0" * 60)
    record_held_audio(project, [file], None, "earlier")
    defaults = project.workspace_path() / "defaults.yaml"
    defaults.write_text(yaml)
    monkeypatch.setenv("PODCAST_MCP_PIPELINE_DEFAULTS", str(defaults))
    assert [f.current for f in ExportFilesService(ws).list()] == [True]


def test_an_empty_config_section_reads_as_the_default(project) -> None:
    broken = {"social_clips": None}
    assert ClipAudio(project, broken).digest(project.social_clip_candidates[0]) == _digest(project)


def test_a_passage_that_moved_plays_the_same(project) -> None:
    _volume(project, (12.0, 1.0), (13.0, 0.5))
    before = _digest(project)
    for clip in project.clips:
        clip.timeline_start += 7.123
    for point in project.automation_envelopes[0].points:
        point.time += 7.123
    [clip] = project.social_clip_candidates
    clip.start, clip.end = clip.start + 7.123, clip.end + 7.123
    assert _digest(project) == before


@pytest.mark.parametrize("saved", ["export/clips/s1.wav", "export\\clips\\s1.wav"])
def test_the_listing_says_which_clips_are_out_of_date(project, saved) -> None:
    ws = ProjectWorkspace(project.workspace_path() / "episode.sharecut", project)
    [clip] = project.social_clip_candidates
    clip.exported_path = saved
    file = project.export_dir() / "clips" / "s1.wav"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"RIFF" + b"\0" * 60)

    def current() -> bool:
        [listed] = [f for f in ExportFilesService(ws).list() if f.id == "clips/s1.wav"]
        return listed.current

    assert current()  # written before the export noted what it plays
    record_held_audio(project, [file], None, _digest(project))
    assert current()
    word = project.transcripts[0].words[0]
    word.ignored = True
    assert not current()
    word.ignored = False
    assert current()


def test_a_duplicated_episode_still_knows_what_its_clip_files_play(project, tmp_path) -> None:
    [clip] = project.social_clip_candidates
    clip.exported_path = "export/clips/s1.wav"
    file = project.export_dir() / "clips" / "s1.wav"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"RIFF" + b"\0" * 60)
    record_held_audio(project, [file], None, _digest(project))
    copied = copy_relocated_workspace(save_project(project), tmp_path / "copy")
    ws = ProjectWorkspace.open(copied, adopt=False)

    def current() -> bool:
        [listed] = [f for f in ExportFilesService(ws).list() if f.id == "clips/s1.wav"]
        return listed.current

    assert current()
    ws.project.transcripts[0].words[0].ignored = True
    assert not current()
