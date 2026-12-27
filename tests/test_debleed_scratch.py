"""Disk-backed sample scratch and the de-bleed pipeline's use of it (#6501)."""

from __future__ import annotations

import errno
import shutil
import tempfile
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import debleed_disk, debleed_pipeline, debleed_samples
from podcast_mcp.engines.align import load_mono_window
from podcast_mcp.engines.debleed_envelope import downsample_for_coupling
from podcast_mcp.engines.debleed_hybrid import apply_hybrid_debleed
from podcast_mcp.engines.debleed_pipeline import debleed_config_from_defaults, run_project_debleed
from podcast_mcp.engines.debleed_samples import SampleScratch, SampleView, copy_float32
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ungated_audio import load_mono_full
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME
from podcast_mcp.services.jobs.job import short_fail_message
from podcast_mcp.util.model_missing import failure_text
from podcast_mcp.util.pcm_stream import NoAudioDecodedError
from podcast_mcp.util.write_failure import project_write_failed

ROOT = Path(__file__).resolve().parents[1]
AMI_BLEED_DIR = ROOT / "tests" / "fixtures" / "ami_bleed_60s" / "raw"
AMI_RATE = 16000


def _write_wav(path: Path, samples: np.ndarray, rate: int) -> None:
    pcm = np.clip(np.rint(samples * 32767.0), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        wf.writeframes(pcm.tobytes())


def _ami_project(tmp_path: Path, *, seconds: float = 60.0) -> EpisodeProject:
    ws_dir = tmp_path / "ep"
    raw_dir = ws_dir / "raw"
    raw_dir.mkdir(parents=True)
    project = EpisodeProject.create("ep", str(ws_dir))
    for tid in ("host", "guest"):
        if seconds == 60.0:
            shutil.copy2(AMI_BLEED_DIR / f"{tid}.wav", raw_dir / f"{tid}.wav")
        else:
            part = load_mono_window(
                AMI_BLEED_DIR / f"{tid}.wav",
                start_sec=0.0,
                duration_sec=seconds,
                sample_rate=AMI_RATE,
            )
            _write_wav(raw_dir / f"{tid}.wav", part, AMI_RATE)
        project.timeline.tracks.append(
            Track(
                id=tid,
                label=tid,
                role=TrackRole.DIALOGUE,
                media=MediaAsset(
                    path=f"raw/{tid}.wav", duration_sec=seconds, sample_rate=AMI_RATE, channels=1
                ),
            )
        )
        project.timeline.clips.append(
            Clip(
                id=f"c_{tid}",
                track_id=tid,
                source_start=0.0,
                source_end=seconds,
                timeline_start=0.0,
            )
        )
    save_project(project, ws_dir / EPISODE_PROJECT_FILENAME)
    return load_project(ws_dir / EPISODE_PROJECT_FILENAME)


def test_scratch_round_trips_slices_and_starts_zeroed(tmp_path: Path) -> None:
    data = np.random.default_rng(1).standard_normal(1000).astype(np.float32)
    with SampleScratch(tmp_path) as scratch:
        out = scratch.allocate(1000, np.float32)
        assert out.size == 1000
        assert not np.any(out[:])
        out[100:400] = data[100:400]
        out[400:410] = 0.5
        assert np.array_equal(out[100:400], data[100:400])
        assert np.all(out[400:410] == np.float32(0.5))
        assert not np.any(out[:100])
        assert out[-10:].size == 10
        assert out[2000:3000].size == 0
        with pytest.raises(TypeError, match="unit-step"):
            out[::2]


def test_scratch_has_no_named_file_and_closes_on_exit(tmp_path: Path) -> None:
    with SampleScratch(tmp_path) as scratch:
        out = scratch.allocate(100, np.float64)
        out[:] = np.arange(100.0)
        assert list(tmp_path.iterdir()) == []
    with pytest.raises(ValueError, match="closed"):
        out[0:10]


def test_scratch_array_refuses_numpy_conversion(tmp_path: Path) -> None:
    with SampleScratch(tmp_path) as scratch:
        out = scratch.allocate(100, np.float32)
        with pytest.raises(TypeError, match="read by slice"):
            np.asarray(out)


def test_scratch_reads_and_writes_loop_over_short_transfers(tmp_path: Path) -> None:
    class Trickle:
        """A raw file that moves at most 7 bytes per call, as a pipe or a signal may."""

        def __init__(self, inner) -> None:
            self.inner = inner

        def readinto(self, view) -> int:
            return self.inner.readinto(view[:7])

        def write(self, view) -> int:
            return self.inner.write(view[:7])

        def __getattr__(self, name):
            return getattr(self.inner, name)

    data = np.random.default_rng(2).standard_normal(500).astype(np.float32)
    with SampleScratch(tmp_path) as scratch:
        out = scratch.allocate(500, np.float32)
        out._file = Trickle(out._file)
        out[:] = data
        assert np.array_equal(out[:], data)


def test_scratch_read_past_a_truncated_file_raises(tmp_path: Path) -> None:
    with SampleScratch(tmp_path) as scratch:
        out = scratch.allocate(100, np.float32)
        out._file.truncate(40)
        with pytest.raises(OSError, match="ended early"):
            out[:]


def test_scratch_decode_equals_load_mono_full(tmp_path: Path) -> None:
    src = tmp_path / "src.wav"
    _write_wav(
        src, np.random.default_rng(3).standard_normal(44100 * 3).astype(np.float32) * 0.1, 44100
    )
    with SampleScratch(tmp_path) as scratch:
        decoded = scratch.decode(src, 48000)
        expected = load_mono_full(src, sample_rate=48000)
        assert decoded.size == expected.size
        assert np.array_equal(decoded[:], expected)


def test_scratch_decode_of_empty_audio_raises_like_load_mono_full(tmp_path: Path) -> None:
    src = tmp_path / "empty.wav"
    _write_wav(src, np.zeros(0, dtype=np.float32), 16000)
    with pytest.raises(NoAudioDecodedError):
        load_mono_full(src, sample_rate=16000)
    with SampleScratch(tmp_path) as scratch, pytest.raises(NoAudioDecodedError):
        scratch.decode(src, 16000)
    assert list(tmp_path.glob("*")) == [src]


def test_hybrid_on_scratch_equals_hybrid_on_arrays(tmp_path: Path) -> None:
    tracks = {
        tid: load_mono_window(
            AMI_BLEED_DIR / f"{tid}.wav", start_sec=0.0, duration_sec=60.0, sample_rate=AMI_RATE
        )
        for tid in ("host", "guest")
    }
    n = min(arr.size for arr in tracks.values())
    arrays = {tid: arr[:n].astype(np.float32) for tid, arr in tracks.items()}
    cfg = debleed_config_from_defaults(load_defaults())
    expected = apply_hybrid_debleed(arrays, AMI_RATE, config=cfg)
    with SampleScratch(tmp_path) as scratch:
        stored = {tid: copy_float32(arr, scratch.allocate) for tid, arr in arrays.items()}
        got = apply_hybrid_debleed(stored, AMI_RATE, config=cfg, allocate=scratch.allocate)
        assert got.stage2_regime == expected.stage2_regime
        assert got.couplings == expected.couplings
        assert any(not np.array_equal(expected.tracks[tid][:], arrays[tid]) for tid in arrays)
        for tid in arrays:
            assert np.array_equal(got.tracks[tid][:], expected.tracks[tid][:])


def _free_disk(monkeypatch: pytest.MonkeyPatch, free: int) -> None:
    real = shutil.disk_usage

    def usage(path):
        total, _used, _ = real(path)
        return shutil._ntuple_diskusage(total, total - free, free)

    monkeypatch.setattr(debleed_disk.shutil, "disk_usage", usage)


def test_short_disk_raises_enospc_before_any_decode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _ami_project(tmp_path)
    _free_disk(monkeypatch, 1_000_000)

    def never(*_a, **_k):
        raise AssertionError("decoded before the disk check")

    monkeypatch.setattr(FFmpegEngine, "stream_mono_f32", never)
    with pytest.raises(OSError, match=r"De-bleed needs about \d+\.\d GB .* 0\.0 GB is free") as err:
        run_project_debleed(project, load_defaults(), force=True)
    assert err.value.errno == errno.ENOSPC
    assert all(t.debleed is None for t in project.tracks)
    assert list((project.artifacts_dir() / "debleed").iterdir()) == []


def test_enough_disk_and_unknown_durations_pass_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gb = 10**9
    _free_disk(monkeypatch, 3 * gb)
    # 3 h x 4 tracks at 48 kHz is 22.1 GB, 1.8 GB per track hour.
    with pytest.raises(OSError, match=r"about 22\.2 GB .* 3\.0 GB is free"):
        debleed_disk.require_scratch_space(tmp_path, [3 * 3600.0] * 4, [0.0] * 4, 48000)
    _free_disk(monkeypatch, 23 * gb)
    debleed_disk.require_scratch_space(tmp_path, [3 * 3600.0] * 4, [0.0] * 4, 48000)
    _free_disk(monkeypatch, 0)
    debleed_disk.require_scratch_space(tmp_path, [None, 3600.0], [0.0, 0.0], 48000)
    debleed_disk.require_scratch_space(tmp_path, [], [], 48000)


def test_offsets_extend_the_estimate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _free_disk(monkeypatch, 5 * 10**8)
    debleed_disk.require_scratch_space(tmp_path, [10.0, 10.0], [0.0, 0.0], 8000)
    with pytest.raises(OSError, match="De-bleed needs"):
        debleed_disk.require_scratch_space(tmp_path, [10.0, 10.0], [0.0, 5000.0], 8000)


def _refusal(tmp_path: Path, durations: list[float], rate: int) -> OSError:
    with pytest.raises(OSError) as err:
        debleed_disk.require_scratch_space(tmp_path, durations, [0.0] * len(durations), rate)
    return err.value


@pytest.mark.parametrize(
    ("durations", "rate"),
    [([55.0] * 3, 11025), ([55.0] * 3, 8000), ([120.0, 5.0, 5.0, 5.0], 16000)],
)
def test_estimate_covers_the_files_a_run_writes_and_no_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, durations: list[float], rate: int
) -> None:
    longest = int(max(durations) * rate)
    with SampleScratch(tmp_path) as scratch:
        couple = downsample_for_coupling(
            scratch.allocate(longest, np.float32), rate, allocate=scratch.allocate
        )[0].size
    own = sum(int(d * rate) for d in durations)
    written = 6 * own + len(durations) * (4 * longest + 4 * couple)
    slack = len(durations) * 2**19
    _free_disk(monkeypatch, written)
    _refusal(tmp_path, durations, rate)
    _free_disk(monkeypatch, written + slack)
    debleed_disk.require_scratch_space(tmp_path, durations, [0.0] * len(durations), rate)


def test_refusal_figures_differ_when_need_and_free_round_alike(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_disk(monkeypatch, 2_020_000_000)
    message = str(_refusal(tmp_path, [4000.0], 48000))
    assert "needs about 2.1 GB of free disk space; 2.0 GB is free" in message


def test_disk_shortfall_reaches_the_job_and_submit_with_its_numbers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_disk(monkeypatch, 3 * 10**9)
    exc = _refusal(tmp_path, [3 * 3600.0] * 4, 48000)
    assert exc.errno == errno.ENOSPC
    said = "De-bleed needs about 22.2 GB of free disk space; 3.0 GB is free."
    shown = short_fail_message(failure_text(exc))
    assert shown is not None and shown.startswith(said)
    failed = project_write_failed(exc, tmp_path)
    assert failed is not None
    assert failed.status == 507
    assert str(failed).startswith(said)


@pytest.fixture
def tracked_files(monkeypatch: pytest.MonkeyPatch) -> list:
    opened: list = []
    real = tempfile.TemporaryFile

    def spy(*args, **kwargs):
        file = real(*args, **kwargs)
        if "dir" in kwargs:
            opened.append(file)
        return file

    monkeypatch.setattr(debleed_samples.tempfile, "TemporaryFile", spy)
    return opened


def test_pool_threads_read_one_scratch_array_without_mixing_their_places(tmp_path: Path) -> None:
    size = 400_000
    expected = np.arange(size, dtype=np.float32)
    with SampleScratch(tmp_path) as scratch:
        stored = scratch.allocate(size, np.float32)
        stored[:] = expected

        def reads_match(start: int) -> bool:
            return all(
                np.array_equal(stored[lo : lo + 700], expected[lo : lo + 700])
                for lo in range(start, size - 700, 1601)
            )

        with ThreadPoolExecutor(8) as pool:
            assert all(pool.map(reads_match, range(64)))


def test_no_scratch_file_survives_a_run(tmp_path: Path, tracked_files: list) -> None:
    project = _ami_project(tmp_path)
    outcomes = run_project_debleed(project, load_defaults(), force=True)
    assert "applied" in {o.status for o in outcomes}
    assert len(tracked_files) >= 4
    assert all(f.closed for f in tracked_files)
    names = [p.name for p in (project.artifacts_dir() / "debleed").iterdir()]
    assert all(n.endswith(".wav") or n.startswith("plan_") for n in names)


def test_no_scratch_file_survives_an_exception(
    tmp_path: Path, tracked_files: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _ami_project(tmp_path, seconds=20.0)

    def boom(*_a, **_k):
        raise RuntimeError("mid-run failure")

    monkeypatch.setattr(debleed_pipeline, "apply_hybrid_debleed", boom)
    with pytest.raises(RuntimeError, match="mid-run"):
        run_project_debleed(project, load_defaults(), force=True)
    assert len(tracked_files) == 2
    assert all(f.closed for f in tracked_files)
    assert all(t.debleed is None for t in project.tracks)
    assert list((project.artifacts_dir() / "debleed").iterdir()) == []


def test_empty_audio_still_raises_from_the_pipeline(tmp_path: Path, tracked_files: list) -> None:
    project = _ami_project(tmp_path, seconds=20.0)
    _write_wav(
        project.workspace_path() / "raw" / "guest.wav", np.zeros(0, dtype=np.float32), AMI_RATE
    )
    with pytest.raises(NoAudioDecodedError):
        run_project_debleed(project, load_defaults(), force=True)
    assert all(f.closed for f in tracked_files)


def test_keeping_a_view_keeps_the_owned_array_it_reads(tmp_path: Path) -> None:
    with SampleScratch(tmp_path) as scratch:
        whole = scratch.allocate(8, np.float32)
        whole[0:8] = np.arange(8, dtype=np.float32)
        scratch.keep_only([SampleView(SampleView(whole, 2, 4), 1, 2)])
        assert whole[3:5].tolist() == [3.0, 4.0]
