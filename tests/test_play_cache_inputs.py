"""Rerender proof of a cached play window: render inputs, races, failures, resampled sizes (#2361 item 5)."""

from __future__ import annotations

import os
import subprocess
import wave
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest
from tests.test_services_extended import _dialogue_workspace

import podcast_mcp.services.document.play_stems as play_stems
from conftest import _lavfi_wav
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.effects.presets import apply_preset_to_chain
from podcast_mcp.engines import room_tone, room_tone_floor, room_tone_pool
from podcast_mcp.engines.play_audit import track_render_hash
from podcast_mcp.engines.timeline_render import render_track_segment
from podcast_mcp.models import MediaAsset, SourceRecording, save_project
from podcast_mcp.models.clip_timing import ClipTiming, TimingStep
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.document import PlayRequest, PlayService
from podcast_mcp.util.binaries import resolve_ffmpeg

pytestmark = pytest.mark.unscoped_ok

_W1 = (0.0, 0.5)
_HOLE = (1.0, 1.5)
_HOLE_A = (1.0, 1.25)
_HOLE_B = (1.25, 1.5)
_POOL = (room_tone_floor.Sample(0.2, 0.9, -40.0, None),)


@contextmanager
def _patched_pool(value: object) -> Iterator[None]:
    with (
        patch.object(room_tone, "read_room_tone_pool", return_value=value),
        patch.object(room_tone_pool, "read_room_tone_pool", return_value=value),
    ):
        yield


def _play(ws, window, *, rerender=False):
    return PlayService(ws).play(
        PlayRequest(
            source="processed:host", start_sec=window[0], end_sec=window[1], rerender=rerender
        ),
        dry_run=True,
        publish_audition=False,
    )


def _with_hole(ws) -> None:
    ws.project.clips[0].timing = ClipTiming(steps=[TimingStep(at=1.2, delta_sec=0.1)])


def _cold(ws, window, out: Path) -> bytes:
    render_track_segment(ws.project, "host", window[0], window[1], out, load_defaults())
    return out.read_bytes()


def _register_bed(ws, project_path: Path, tone: str) -> Path:
    bed = ws.project.workspace_path() / "raw" / "room-tone" / "host.wav"
    bed.parent.mkdir(parents=True, exist_ok=True)
    _lavfi_wav(bed, tone)
    ws.project.track_by_id("host").room_tone = MediaAsset(
        path="raw/room-tone/host.wav", duration_sec=2.0
    )
    ws.project.sources.append(
        SourceRecording(
            id="room-tone-host",
            path="raw/room-tone/host.wav",
            duration_sec=2.0,
            sample_rate=48000,
            channels=1,
        )
    )
    save_project(ws.project, project_path)
    return bed


def _rate_wav(out: Path, rate: int) -> Path:
    subprocess.run(
        [
            resolve_ffmpeg(),
            *("-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=2"),
            *("-ar", str(rate), "-ac", "1", str(out)),
        ],
        check=True,
        capture_output=True,
    )
    return out


def _rewrite_tail_in_place(path: Path) -> None:
    stamp = path.stat()
    data = bytearray(path.read_bytes())
    for i in range(120000, len(data)):
        data[i] = (data[i] + 37) & 0xFF
    with path.open("r+b") as f:
        f.write(data)
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))


# --- 1: the room-tone pool and bed are key inputs ---------------------------------------


def test_a_new_pool_moves_the_hash_of_a_track_with_a_timing_hole(minimal_project, sample_wav):
    ws = _dialogue_workspace(minimal_project, sample_wav)
    _with_hole(ws)
    with _patched_pool(None):
        before = track_render_hash(ws.project, "host", defaults=load_defaults())
    with _patched_pool(_POOL):
        after = track_render_hash(ws.project, "host", defaults=load_defaults())
    assert before != after


def test_a_pool_leaves_the_hash_of_a_track_without_timing_holes_alone(minimal_project, sample_wav):
    ws = _dialogue_workspace(minimal_project, sample_wav)
    with _patched_pool(None):
        before = track_render_hash(ws.project, "host", defaults=load_defaults())
    with _patched_pool(_POOL):
        after = track_render_hash(ws.project, "host", defaults=load_defaults())
    assert before == after


def test_a_pool_that_appears_is_not_served_stale_after_an_unrelated_rerender(
    minimal_project, sample_wav, tmp_path
):
    ws = _dialogue_workspace(minimal_project, sample_wav)
    _with_hole(ws)
    with _patched_pool(None):
        _play(ws, _W1)
        stale = _play(ws, _HOLE).wav_path.read_bytes()
    with _patched_pool(_POOL):
        cold = _cold(ws, _HOLE, tmp_path / "cold.wav")
        assert cold != stale
        _play(ws, _W1, rerender=True)
        served = _play(ws, _HOLE)
        assert served.wav_path.read_bytes() == cold


def test_a_bed_rewritten_in_place_is_not_served_stale_after_an_unrelated_rerender(
    minimal_project, sample_wav, tmp_path
):
    ws = _dialogue_workspace(minimal_project, sample_wav)
    _with_hole(ws)
    bed = _register_bed(ws, minimal_project, "sine=frequency=300:duration=2")
    ws = ProjectWorkspace.open(minimal_project)
    before = track_render_hash(ws.project, "host", defaults=load_defaults())
    _play(ws, _W1)
    stale = _play(ws, _HOLE).wav_path.read_bytes()
    _lavfi_wav(bed, "sine=frequency=1000:duration=2")
    ws = ProjectWorkspace.open(minimal_project)
    assert track_render_hash(ws.project, "host", defaults=load_defaults()) != before
    cold = _cold(ws, _HOLE, tmp_path / "cold.wav")
    assert cold != stale
    _play(ws, _W1, rerender=True)
    assert _play(ws, _HOLE).wav_path.read_bytes() == cold


# --- 2: a file the proof reads is flushed by a concurrent rerender ----------------------


def test_a_prior_file_flushed_before_it_is_hashed_is_no_proof(minimal_project, sample_wav):
    ws = _dialogue_workspace(minimal_project, sample_wav)
    _play(ws, _W1)
    other = _play(ws, (0.5, 1.0)).wav_path
    real = play_stems.sha256_file
    calls = []

    def flushed(path):
        calls.append(path)
        path.unlink()
        return real(path)

    with patch.object(play_stems, "sha256_file", flushed):
        result = _play(ws, _W1, rerender=True)
    assert calls
    assert result.tier == "segment_render"
    assert not other.exists()


def test_a_fresh_file_flushed_before_it_is_hashed_is_no_proof(minimal_project, sample_wav):
    ws = _dialogue_workspace(minimal_project, sample_wav)
    _play(ws, _W1)
    other = _play(ws, (0.5, 1.0)).wav_path
    real = play_stems.render_atomic

    def published_then_flushed(dest, render):
        real(dest, render)
        dest.unlink()

    with patch.object(play_stems, "render_atomic", published_then_flushed):
        result = _play(ws, _W1, rerender=True)
    assert result.tier == "segment_render"
    assert not other.exists()


# --- 3: a failed rerender flushes the track's own files ---------------------------------


def test_a_rerender_whose_render_raises_flushes_the_tracks_own_files(minimal_project, sample_wav):
    ws = _dialogue_workspace(minimal_project, sample_wav)
    _with_hole(ws)
    with _patched_pool(None):
        _play(ws, _HOLE_A)
        stale = _play(ws, _HOLE_B).wav_path
    with (
        _patched_pool(_POOL),
        patch.object(play_stems, "render_track_segment", side_effect=RuntimeError("ffmpeg")),
        pytest.raises(RuntimeError),
    ):
        _play(ws, _HOLE_A, rerender=True)
    assert not stale.exists()


def test_an_interrupted_rerender_leaves_other_tracks_files(minimal_project, sample_wav):
    ws = _dialogue_workspace(minimal_project, sample_wav)
    svc = PlayService(ws)
    foreign = svc._segment_cache_path("hostile", 0.0, 0.5, "0123456789abcdef")
    foreign.parent.mkdir(parents=True, exist_ok=True)
    foreign.write_bytes(b"x")
    with (
        patch.object(play_stems, "render_track_segment", side_effect=KeyboardInterrupt),
        pytest.raises(KeyboardInterrupt),
    ):
        _play(ws, _W1, rerender=True)
    assert foreign.read_bytes() == b"x"


# --- 4: resampled renders have a few frames of slack ------------------------------------


@pytest.mark.parametrize("rate", [44100, 22050])
@pytest.mark.parametrize("window", [(0.726, 1.12), (0.1, 0.2399405), (0.333, 0.777), (0.013, 0.41)])
def test_a_loudnorm_render_of_a_non_48k_source_is_a_cache_hit(
    minimal_project, tmp_path, rate, window
):
    ws = _dialogue_workspace(minimal_project, _rate_wav(tmp_path / "s.wav", rate))
    apply_preset_to_chain(ws.project, "host", "podcast_standard", defaults=load_defaults())
    first = _play(ws, window)
    assert first.tier == "segment_render"
    assert _play(ws, window).tier == "segment_cache"


def test_a_resampled_file_missing_more_than_the_slack_is_rejected(minimal_project, tmp_path):
    ws = _dialogue_workspace(minimal_project, _rate_wav(tmp_path / "s.wav", 44100))
    apply_preset_to_chain(ws.project, "host", "podcast_standard", defaults=load_defaults())
    path = _play(ws, (0.726, 1.12)).wav_path
    with wave.open(str(path)) as reader:
        params, frames = reader.getparams(), reader.readframes(reader.getnframes())
    short = tmp_path / "short.wav"
    with wave.open(str(short), "wb") as writer:
        writer.setparams(params)
        writer.writeframes(frames[: -2 * params.sampwidth * 40])
    assert play_stems._window_file_ok(path, 0.726, 1.12)
    assert not play_stems._window_file_ok(short, 0.726, 1.12)


# --- 5: a source rewritten while the rerender ran, or at the file's own time ------------


def test_a_source_rewritten_during_the_rerender_flushes_a_sibling_stamped_after_it(
    minimal_project, sample_wav
):
    ws = _dialogue_workspace(minimal_project, sample_wav)
    src = ws.project.workspace_path() / "raw" / "host.wav"
    w2 = (1.5, 2.0)
    _play(ws, _W1)
    sibling = _play(ws, w2).wav_path
    real = play_stems.render_track_segment

    def edit_during(*args, **kwargs):
        real(*args, **kwargs)
        _rewrite_tail_in_place(src)
        os.utime(sibling, ns=(src.stat().st_atime_ns, src.stat().st_ctime_ns + 10**9))

    with patch.object(play_stems, "render_track_segment", edit_during):
        _play(ws, _W1, rerender=True)
    assert not sibling.exists()


def test_a_sibling_stamped_at_the_sources_change_time_is_flushed(minimal_project, sample_wav):
    ws = _dialogue_workspace(minimal_project, sample_wav)
    src = ws.project.workspace_path() / "raw" / "host.wav"
    _play(ws, _W1)
    sibling = _play(ws, (1.5, 2.0)).wav_path
    _rewrite_tail_in_place(src)
    changed = src.stat().st_ctime_ns
    os.utime(sibling, ns=(changed, changed))
    with patch.object(play_stems.time, "time_ns", return_value=changed + 10**9):
        _play(ws, _W1, rerender=True)
    assert not sibling.exists()


# --- 6: the proof needs the cached copy's own key, a readable source, and the grain ------


def _sibling_of(ws) -> Path:
    _play(ws, _W1)
    return _play(ws, (1.5, 2.0)).wav_path


def test_a_rerender_keyed_differently_from_the_cached_copy_flushes_siblings(
    minimal_project, sample_wav
):
    ws = _dialogue_workspace(minimal_project, sample_wav)
    sibling = _sibling_of(ws)
    # The snapshot hashes differently from the fingerprint: the fresh file lands under another
    # key than the cached copy, so its equal bytes prove nothing about the cached key.
    with patch.object(play_stems, "track_render_hash", return_value="fedcba9876543210"):
        _play(ws, _W1, rerender=True)
    assert not sibling.exists()


@pytest.mark.parametrize("error", [OSError("gone"), FileNotFoundError("gone")])
def test_a_rerender_that_cannot_read_its_sources_flushes_siblings(
    minimal_project, sample_wav, error
):
    ws = _dialogue_workspace(minimal_project, sample_wav)
    sibling = _sibling_of(ws)
    with patch.object(play_stems, "restore_media_paths", side_effect=error):
        _play(ws, _W1, rerender=True)
    assert not sibling.exists()


def test_a_rerender_that_cannot_read_its_sources_keeps_other_tracks_files(
    minimal_project, sample_wav
):
    ws = _dialogue_workspace(minimal_project, sample_wav)
    svc = PlayService(ws)
    foreign = svc._segment_cache_path("hostile", 0.0, 0.5, "0123456789abcdef")
    foreign.parent.mkdir(parents=True, exist_ok=True)
    foreign.write_bytes(b"x")
    with patch.object(play_stems, "restore_media_paths", side_effect=OSError("gone")):
        _play(ws, _W1, rerender=True)
    assert foreign.read_bytes() == b"x"


def test_a_source_written_within_the_clock_grain_before_the_render_counts_as_during_it(
    minimal_project, sample_wav
):
    ws = _dialogue_workspace(minimal_project, sample_wav)
    src = ws.project.workspace_path() / "raw" / "host.wav"
    sibling = _sibling_of(ws)
    changed = src.stat().st_ctime_ns
    # The sibling is newer than the source, so only the grain makes the source count as written
    # during the render; the render "starts" 5 ms (inside the 10 ms grain) after the source stamp.
    os.utime(sibling, ns=(changed + 10**9, changed + 10**9))
    with patch.object(play_stems.time, "time_ns", return_value=changed + 5_000_000):
        _play(ws, _W1, rerender=True)
    assert not sibling.exists()


def test_a_bed_whose_registered_duration_changes_moves_the_hash(minimal_project, sample_wav):
    """The duration bounds how much of the bed a render reads, and the file's own revision
    does not change with it."""
    ws = _dialogue_workspace(minimal_project, sample_wav)
    _with_hole(ws)
    _register_bed(ws, minimal_project, "sine=frequency=300:duration=2")
    ws = ProjectWorkspace.open(minimal_project)
    before = track_render_hash(ws.project, "host", defaults=load_defaults())
    ws.project.track_by_id("host").room_tone.duration_sec = 1.0
    after = track_render_hash(ws.project, "host", defaults=load_defaults())
    assert after != before
