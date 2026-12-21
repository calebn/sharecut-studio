"""Bleed Restore under a clip with a timing map restores each piece as its own untimed clip would."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.engines.timeline_render import render_track_from_timeline, render_track_segment
from podcast_mcp.models import Clip, ClipBleedRestore, DebleedSpan, EpisodeProject, TrackDebleed
from podcast_mcp.models.timeline import SourceSpan
from podcast_mcp.util.hashing import sha256_file
from test_timed_clip_render import (
    RATE,
    _four_clips,
    _frames,
    _mapped,
    _project,
    _source,
)

_REGIONS = [(0.3, 0.6), (2.3, 2.7), (3.3, 3.6)]


def _pcm(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as audio:
        assert audio.getframerate() == RATE
        return np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")


def _restore(clip: Clip, source: Path, regions: list[tuple[float, float]]) -> Clip:
    return clip.model_copy(
        update={
            "bleed_restore": ClipBleedRestore(
                source_sha256=sha256_file(source),
                regions=[SourceSpan(start_s=a, end_s=b) for a, b in regions],
            )
        }
    )


def _debleeded(project: EpisodeProject) -> EpisodeProject:
    ws = Path(project.workspace_dir)
    raw = ws / "raw" / "host.wav"
    samples = _pcm(raw).astype(np.float64)
    lo, hi = _frames(0.2), min(len(samples), _frames(3.9))
    samples[lo:hi] *= 0.1
    out = ws / "artifacts" / "debleed" / "host.wav"
    out.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(RATE)
        audio.writeframes(np.clip(np.rint(samples), -32768, 32767).astype("<i2").tobytes())
    project.tracks[0].debleed = TrackDebleed(
        path="artifacts/debleed/host.wav",
        source_sha256=sha256_file(raw),
        config_hash="0" * 16,
        regime="same_room",
        spans=[DebleedSpan(start_s=0.2, end_s=3.9, depth_db=20.0)],
        reduction_db=20.0,
    )
    return project


def _render(project: EpisodeProject, name: str) -> np.ndarray:
    out = Path(project.workspace_dir) / "artifacts" / f"{name}.wav"
    render_track_from_timeline(project, project.tracks[0], out, {})
    return _pcm(out)


def _restored(clips, tmp_path: Path, regions):
    source = tmp_path / "raw" / "host.wav"
    return [
        _restore(clip, source, [r for r in regions if clip.source_start <= r[0] < clip.source_end])
        if any(clip.source_start <= r[0] < clip.source_end for r in regions)
        else clip
        for clip in clips
    ]


def _pair(tmp_path, regions, signal=None):
    signal = _source() if signal is None else signal
    timed = _debleeded(_project(tmp_path / "timed", [_mapped()], signal))
    timed.clips = [_restore(timed.clips[0], tmp_path / "timed" / "raw" / "host.wav", regions)]
    pieces = _debleeded(_project(tmp_path / "pieces", _four_clips(), signal))
    pieces.clips = _restored(pieces.clips, tmp_path / "pieces", regions)
    return timed, pieces


def test_regions_in_pieces_0_2_and_3_equal_the_pieces_as_untimed_clips(tmp_path: Path) -> None:
    timed, pieces = _pair(tmp_path, _REGIONS)
    rendered_timed = _render(timed, "timed")
    rendered_pieces = _render(pieces, "pieces")
    assert rendered_timed.shape == rendered_pieces.shape
    assert np.array_equal(rendered_timed, rendered_pieces)
    plain = _render(_debleeded(_project(tmp_path / "plain", [_mapped()], _source())), "p")
    assert np.any(rendered_timed != plain)


def test_pieces_without_restore_regions_are_untouched(tmp_path: Path) -> None:
    timed, pieces = _pair(tmp_path, [(0.3, 0.6), (3.3, 3.6)])
    rendered_timed = _render(timed, "timed")
    assert np.array_equal(rendered_timed, _render(pieces, "pieces"))
    plain = _render(_debleeded(_project(tmp_path / "plain", [_mapped()], _source())), "p")
    assert np.any(rendered_timed != plain)
    middle = slice(_frames(1.3), _frames(3.1))
    assert np.array_equal(rendered_timed[middle], plain[middle])


@pytest.mark.parametrize("window", [(1.1, 3.4), (0.5, 2.6)])
def test_a_segment_render_restores_each_piece_like_the_untimed_pieces(
    tmp_path: Path, window: tuple[float, float]
) -> None:
    timed, pieces = _pair(tmp_path, _REGIONS)
    rendered = []
    for name, project in (("timed", timed), ("pieces", pieces)):
        out = Path(project.workspace_dir) / "artifacts" / f"{name}-segment.wav"
        render_track_segment(project, "host", *window, out, {})
        rendered.append(_pcm(out))
    assert rendered[0].shape == rendered[1].shape
    assert np.array_equal(rendered[0], rendered[1])
    plain = _debleeded(_project(tmp_path / "plain", [_mapped()], _source()))
    out = Path(plain.workspace_dir) / "artifacts" / "plain-segment.wav"
    render_track_segment(plain, "host", *window, out, {})
    assert np.any(rendered[0] != _pcm(out))
