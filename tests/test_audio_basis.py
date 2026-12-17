"""The audio basis names what a listener hears, not where the files sit or when they were touched."""

from __future__ import annotations

import os
import shutil
import wave
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import audio_identity, play_audit, timeline_render
from podcast_mcp.engines.audio_basis import audio_basis, media_content_digest
from podcast_mcp.engines.play_audit import track_audio_payload, track_render_hash
from podcast_mcp.models import (
    ChapterMarker,
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    Track,
    TrackRole,
)

DEFAULTS = load_defaults()
MIB = 1 << 20


def _tone(path: Path, seconds: int = 2) -> None:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(bytes(range(256)) * (8000 * 2 * seconds // 256))


def _project(ws: Path) -> EpisodeProject:
    (ws / "raw").mkdir(parents=True)
    for name in ("host", "bed"):
        _tone(ws / "raw" / f"{name}.wav")
    project = EpisodeProject.create("basis", str(ws))
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        ),
        Track(
            id="bed",
            label="Bed",
            role=TrackRole.MUSIC,
            media=MediaAsset(path="raw/bed.wav", duration_sec=2.0),
        ),
    ]
    project.clips = [
        Clip(id="h1", track_id="host", source_start=0.0, source_end=1.0, timeline_start=0.0),
        Clip(id="h2", track_id="host", source_start=1.0, source_end=2.0, timeline_start=1.0),
        Clip(id="b1", track_id="bed", source_start=0.0, source_end=2.0, timeline_start=0.0),
    ]
    return project


@pytest.fixture
def project(tmp_path: Path) -> EpisodeProject:
    return _project(tmp_path / "ws")


def _basis(project: EpisodeProject) -> str:
    return audio_basis(project, defaults=DEFAULTS)


def _legacy(project: EpisodeProject) -> str:
    return track_render_hash(project, "host", defaults=DEFAULTS)


def _relocated(project: EpisodeProject, dest: Path) -> EpisodeProject:
    moved = project.model_copy(deep=True)
    moved.meta.workspace_dir = str(dest.resolve())
    return moved


def test_a_cp_a_copy_keeps_the_basis_and_the_legacy_hash_changes(
    project: EpisodeProject, tmp_path: Path
) -> None:
    ws = project.workspace_path()
    copy = tmp_path / "copy"
    shutil.copytree(ws, copy, copy_function=shutil.copy2)
    other = _relocated(project, copy)
    assert _basis(other) == _basis(project)
    assert _legacy(other) != _legacy(project)


def test_moving_the_workspace_keeps_the_basis(project: EpisodeProject, tmp_path: Path) -> None:
    before = _basis(project)
    dest = tmp_path / "elsewhere" / "renamed"
    dest.parent.mkdir()
    shutil.move(project.workspace_path(), dest)
    assert _basis(_relocated(project, dest)) == before


def test_touching_the_media_keeps_the_basis(project: EpisodeProject) -> None:
    before = _basis(project)
    legacy = _legacy(project)
    media = project.workspace_path() / "raw" / "host.wav"
    os.utime(media, ns=(1_000_000_000, 2_000_000_000))
    assert _basis(project) == before
    assert _legacy(project) != legacy


def test_a_render_semantics_bump_keeps_the_basis(
    project: EpisodeProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _basis(project)
    legacy = _legacy(project)
    monkeypatch.setattr(timeline_render, "RENDER_SEMANTICS_REV", 10_000)
    monkeypatch.setattr(play_audit, "RENDER_SEMANTICS_REV", 10_000)
    assert _basis(project) == before
    assert _legacy(project) != legacy


def test_chapters_and_comments_do_not_move_the_basis(project: EpisodeProject) -> None:
    before = _basis(project)
    project.chapters.append(ChapterMarker(time=1.0, title="Intro"))
    assert _basis(project) == before


def _trim(project: EpisodeProject) -> None:
    project.clips[1].source_end = 1.5


def _cut(project: EpisodeProject) -> None:
    project.clips[0].source_end = 0.5
    project.clips.append(
        Clip(id="h3", track_id="host", source_start=0.5, source_end=1.0, timeline_start=0.5)
    )


def _move_bed(project: EpisodeProject) -> None:
    project.clips[2].timeline_start = 0.5


def _bed_gain(project: EpisodeProject) -> None:
    project.clips[2].gain_db = -6.0


def _fade(project: EpisodeProject) -> None:
    project.clips[0].fade_in_ms = 40


def _clip_gain(project: EpisodeProject) -> None:
    project.clips[0].gain_db = 3.0


def _fx(project: EpisodeProject) -> None:
    project.processing_chains = [
        ProcessingChain(track_id="host", effects=[ProcessingEffect(effect="highpass")])
    ]


def _mute(project: EpisodeProject) -> None:
    project.tracks[1].muted = True


def _fader(project: EpisodeProject) -> None:
    project.tracks[0].fader_db = -3.0


@pytest.mark.parametrize(
    "change",
    [_trim, _cut, _move_bed, _bed_gain, _fade, _clip_gain, _fx, _mute, _fader],
)
def test_an_audible_change_flips_the_basis_and_undo_restores_it(
    project: EpisodeProject, change
) -> None:
    before = _basis(project)
    saved = project.model_copy(deep=True)
    change(project)
    assert _basis(project) != before
    assert _basis(saved) == before


def test_the_premix_peak_ceiling_moves_the_basis(project: EpisodeProject) -> None:
    louder = {**DEFAULTS, "mix": {"premix_peak_ceiling_db": -3.0}}
    assert audio_basis(project, defaults=louder) != _basis(project)


def test_the_stable_payload_has_no_render_rev_edit_ids_or_paths(project: EpisodeProject) -> None:
    project.edit_decisions.append(
        EditDecision(
            id="e1",
            track_id="host",
            start=0.2,
            end=0.4,
            type=EditDecisionType.REMOVE,
            applied=True,
        )
    )
    stable = repr(track_audio_payload(project, "host", defaults=DEFAULTS, stable=True))
    legacy = track_audio_payload(project, "host", defaults=DEFAULTS)
    assert "render_rev" in legacy
    assert "render_rev" not in stable
    assert "'e1'" not in stable
    assert str(project.workspace_path()) not in stable
    assert "revision" not in stable


def test_the_legacy_payload_hashes_to_the_pinned_value(
    project: EpisodeProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(play_audit, "_selected_media_identity", lambda *_a, **_k: {"fixed": 1})
    monkeypatch.setattr(play_audit, "RENDER_SEMANTICS_REV", 7)
    assert _legacy(project) == PINNED_LEGACY_HASH


PINNED_LEGACY_HASH = "55ac6100a53d3364"


def test_the_digest_reads_three_windows_and_changes_with_each(tmp_path: Path) -> None:
    path = tmp_path / "big.bin"
    size = 5 * MIB
    path.write_bytes(bytes(size))
    base = media_content_digest(path)
    for offset in (10, size // 2 + 10, size - 10):
        data = bytearray(path.read_bytes())
        data[offset] = 1
        changed = tmp_path / f"c{offset}.bin"
        changed.write_bytes(bytes(data))
        assert media_content_digest(changed) != base
    data = bytearray(path.read_bytes())
    data[3 * MIB // 2] = 1
    gap = tmp_path / "gap.bin"
    gap.write_bytes(bytes(data))
    assert media_content_digest(gap) == base


def test_a_small_file_is_read_whole(tmp_path: Path) -> None:
    path = tmp_path / "small.bin"
    path.write_bytes(b"abc")
    first = media_content_digest(path)
    path.write_bytes(b"abd")
    os.utime(path, ns=(1, 2))
    assert media_content_digest(path) != first


def test_the_digest_is_cached_by_path_size_and_mtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "a.bin"
    path.write_bytes(b"x" * 100)
    reads: list[Path] = []
    real = audio_identity._sampled_digest

    def counting(target: Path, size: int) -> str:
        reads.append(target)
        return real(target, size)

    monkeypatch.setattr(audio_identity, "_sampled_digest", counting)
    first = media_content_digest(path)
    assert media_content_digest(path) == first
    assert len(reads) == 1
    os.utime(path, ns=(1_000_000_000, 3_000_000_000))
    assert media_content_digest(path) == first
    assert len(reads) == 2
