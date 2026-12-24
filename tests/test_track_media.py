"""Unit tests for edits.track_media helpers."""

from __future__ import annotations

from pathlib import Path

import pytest

from podcast_mcp.engines.ffmpeg import AudioProbe, FFmpegEngine
from podcast_mcp.engines.track_media import (
    apply_full_span_media,
    clip_media_duration,
    media_asset_from_path,
    resolve_workspace_raw_audio,
)
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    ProjectMeta,
    SourceRecording,
    Track,
    TrackRole,
    load_project,
)
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.document import EpisodeService
from podcast_mcp.services.media import ensure_audio_in_workspace
from podcast_mcp.util.coded_error import CodedFileNotFoundError


def test_media_asset_from_path(sample_wav):
    media = media_asset_from_path(sample_wav, store_path="raw/host.wav")
    assert media.path == "raw/host.wav"
    assert media.duration_sec is not None and media.duration_sec > 0
    assert media.sample_rate
    assert media.channels


def test_unverified_extent_cannot_change_track_geometry(minimal_project, sample_wav, monkeypatch):
    ws = ProjectWorkspace.open(minimal_project)
    project = ws.project
    track = Track(id="host", label="Host")
    project.tracks = [track]
    before = project.model_dump()
    monkeypatch.setattr(
        FFmpegEngine,
        "probe",
        lambda *_: AudioProbe(
            700002,
            48000,
            1,
            duration_estimated=True,
            audio_start_sec=0.0,
            rebases_audio_reads=False,
        ),
    )
    with pytest.raises(ValueError, match="duration is unavailable"):
        apply_full_span_media(project, track, store_path="raw/forged.m4a", audio_path=sample_wav)
    assert project.model_dump() == before


def test_apply_full_span_media_and_store_path(minimal_project, sample_wav, tmp_path):
    ws = ProjectWorkspace.open(minimal_project)
    project = ws.project
    track = Track(id="host", label="Host", role=TrackRole.DIALOGUE, speaker="Host")
    project.tracks = [track]
    audio, store = ensure_audio_in_workspace(project.workspace_path(), sample_wav, ())
    apply_full_span_media(project, track, store_path=store, audio_path=audio)
    assert track.media is not None
    assert track.media.path == store
    assert not Path(store).is_absolute()
    clips = [c for c in project.clips if c.track_id == "host"]
    assert len(clips) == 1
    assert clips[0].source_end == track.media.duration_sec
    assert project.timeline.duration_sec == clips[0].timeline_end

    # Relative when under workspace
    raw = project.workspace_path() / "raw"
    raw.mkdir(exist_ok=True)
    dest = raw / "copy.wav"
    dest.write_bytes(sample_wav.read_bytes())
    copied, rel = ensure_audio_in_workspace(project.workspace_path(), dest, ())
    assert rel == "raw/copy.wav"
    assert copied == dest.resolve()
    with pytest.raises(FileNotFoundError, match="audio file not found"):
        ensure_audio_in_workspace(project.workspace_path(), tmp_path / "missing.wav", ())

    # Reload still has clip after save via workspace
    ws.save()
    again = load_project(minimal_project)
    assert again.track_by_id("host") is not None
    # Saved JSON uses portable workspace_dir
    raw_json = Path(minimal_project).read_text(encoding="utf-8")
    assert '"workspace_dir":"."' in raw_json


def test_clip_media_duration_prefers_source_then_lane_then_clip(tmp_path):
    p = EpisodeProject(meta=ProjectMeta(name="dur", workspace_dir=str(tmp_path)))
    track = Track(id="g", label="G", media=MediaAsset(path="raw/g.wav", duration_sec=80.0))
    bare = Track(id="b", label="B")
    p.sources = [SourceRecording(id="s", path="raw/s.wav", duration_sec=120.0)]
    clip = Clip(id="c", track_id="g", source_start=5.0, source_end=40.0, timeline_start=0.0)
    assert clip_media_duration(p, bare, clip) == 40.0
    assert clip_media_duration(p, track, clip) == 80.0
    clip.source_id = "s"
    assert clip_media_duration(p, track, clip) == 120.0


def test_resolve_workspace_raw_audio_rejects_escape(minimal_project, sample_wav):
    ws = ProjectWorkspace.open(minimal_project)
    root = ws.project.workspace_path()
    raw = root / "raw"
    raw.mkdir(exist_ok=True)
    dest = raw / "ok.wav"
    dest.write_bytes(sample_wav.read_bytes())
    assert resolve_workspace_raw_audio(root, "raw/ok.wav") == dest.resolve()
    with pytest.raises(ValueError, match="raw/"):
        resolve_workspace_raw_audio(root, str(sample_wav))
    with pytest.raises(ValueError, match="raw/"):
        resolve_workspace_raw_audio(root, "../secrets.wav")
    with pytest.raises(ValueError, match="raw/"):
        resolve_workspace_raw_audio(root, "raw/../episode.sharecut")
    with pytest.raises(ValueError, match="raw/"):
        resolve_workspace_raw_audio(root, "")
    with pytest.raises(ValueError, match="raw/"):
        resolve_workspace_raw_audio(root, "clips/ok.wav")


def test_resolve_workspace_raw_audio_rejects_symlink_escape(minimal_project, sample_wav, tmp_path):
    ws = ProjectWorkspace.open(minimal_project)
    root = ws.project.workspace_path()
    raw = root / "raw"
    raw.mkdir(exist_ok=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.wav"
    secret.write_bytes(sample_wav.read_bytes())
    (raw / "link").symlink_to(outside)
    with pytest.raises(ValueError, match="raw/"):
        resolve_workspace_raw_audio(root, "raw/link/secret.wav")


def test_resolve_workspace_raw_audio_rejects_symlinked_raw_root(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (workspace / "raw").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="raw/"):
        resolve_workspace_raw_audio(workspace, "raw/guest.wav")


@pytest.mark.parametrize("reuse_location", [False, True])
def test_stale_add_track_refuses_before_copying_media(
    minimal_project: Path, sample_wav: Path, reuse_location: bool
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    source = ws.project.workspace_path()
    source.rename(source.with_name(source.name + "-moved"))
    if reuse_location:
        replacement = ProjectWorkspace.create(source, "replacement")
        before = replacement.path.read_bytes()

    with pytest.raises(CodedFileNotFoundError) as refusal:
        EpisodeService(ws).add_track("stale", str(sample_wav))
    assert refusal.value.code == "project_not_found"
    if reuse_location:
        assert replacement.path.read_bytes() == before
        assert not list((source / "raw").iterdir())
    else:
        assert not source.exists()
