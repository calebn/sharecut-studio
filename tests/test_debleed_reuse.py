"""The de-bleed run that adds room tone starts from the earlier run's stored stage (#6689)."""

from __future__ import annotations

import math
import os
import shutil
import time
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from e2e_fixture import AMI_BLEED_PROJECT
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import (
    debleed_disk,
    debleed_hybrid,
    debleed_pipeline,
    debleed_plan,
    debleed_stage,
)
from podcast_mcp.engines.debleed_envelope import coupling_factor
from podcast_mcp.engines.debleed_hybrid import HybridDebleedResult
from podcast_mcp.engines.debleed_plan import apply_prepared_debleed, prepare_project_debleed
from podcast_mcp.engines.debleed_samples import SampleScratch, SampleView
from podcast_mcp.engines.debleed_stage import STAGE_NAME
from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole, Transcript, TranscriptWord
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import AnalysisService
from podcast_mcp.util.atomic_file import _temp_sibling_name
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.write_failure import DiskSpaceShortError
from test_debleed_pipeline import (
    _build_v2_pipeline_project,
    _make_lab_bleed_workspace,
    _write_mono_pcm16_wav,
)

Change = Callable[[ProjectWorkspace, pytest.MonkeyPatch], None]


def _stage(ws: ProjectWorkspace) -> Path:
    return ws.project.artifacts_dir() / "debleed" / STAGE_NAME


def _leftovers(ws: ProjectWorkspace) -> list[str]:
    return [p.name for p in _stage(ws).parent.glob(f"*{STAGE_NAME}*")]


def _save(ws: ProjectWorkspace) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.save()


def _reconcile(ws: ProjectWorkspace) -> None:
    for tr in ws.project.transcripts:
        if tr.words:
            tr.words[0].suppressed = True
    ws.project.last_reconciliation_hash = "reconciled"
    ws.project.reconciliation_stale = False
    _save(ws)


def _run(ws: ProjectWorkspace, defaults: dict[str, Any] | None = None, **kwargs: Any) -> Any:
    defaults = defaults or load_defaults()
    prepare_project_debleed(ws.project, defaults, **kwargs)
    return apply_prepared_debleed(ws.project, defaults, **kwargs)


def _outputs(ws: ProjectWorkspace) -> dict[str, bytes]:
    folder = _stage(ws).parent
    return {p.name: p.read_bytes() for p in (*folder.glob("*.wav"), *folder.glob("plan_*.json"))}


def _count_stages(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []
    real = debleed_pipeline.apply_hybrid_debleed

    def spy(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(debleed_pipeline, "apply_hybrid_debleed", spy)
    return calls


def _v2(folder: Path) -> ProjectWorkspace:
    project_file, *_ = _build_v2_pipeline_project(folder / "ep")
    return ProjectWorkspace.open(project_file)


def _late_track(folder: Path) -> ProjectWorkspace:
    ws = _v2(folder)
    clip = next(c for c in ws.project.clips if c.track_id == "guest")
    clip.timeline_start = 1.5
    _save(ws)
    return ws


def _three_tracks(folder: Path) -> ProjectWorkspace:
    ws = _v2(folder)
    noise = np.random.default_rng(7).standard_normal(16 * 48000).astype(np.float32) * 0.0015
    _write_mono_pcm16_wav(ws.project.workspace_path() / "raw" / "third.wav", noise, 48000)
    ws.project.timeline.tracks.append(
        Track(
            id="third",
            label="Third",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/third.wav", duration_sec=16.0, sample_rate=48000),
        )
    )
    ws.project.timeline.clips.append(
        Clip(id="clip_third", track_id="third", source_start=0, source_end=16, timeline_start=0)
    )
    ws.project.transcripts.append(
        Transcript(track_id="third", words=[TranscriptWord(text="mm", start=5.0, end=5.4)])
    )
    _save(ws)
    return ws


def _ami(folder: Path) -> ProjectWorkspace:
    shutil.copytree(
        AMI_BLEED_PROJECT.parent, folder / "ep", ignore=shutil.ignore_patterns("artifacts")
    )
    return ProjectWorkspace.open(folder / "ep" / AMI_BLEED_PROJECT.name)


@pytest.mark.timeout(300)
@pytest.mark.parametrize("build", [_v2, _late_track, _three_tracks, _ami])
def test_the_second_run_reuses_the_first_and_writes_the_same_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, build: Callable[[Path], ProjectWorkspace]
) -> None:
    ws = build(tmp_path)
    calls = _count_stages(monkeypatch)
    _run(ws)
    assert _stage(ws).is_file()
    _run(ws)
    assert _stage(ws).is_file()
    _reconcile(ws)

    control_dir = tmp_path / "control"
    shutil.copytree(ws.project.workspace_path(), control_dir)
    control = ProjectWorkspace.open(control_dir / ws.path.name)
    _stage(control).unlink()

    _run(ws)
    assert len(calls) == 1
    assert _leftovers(ws) == []
    _run(control)
    assert len(calls) == 2
    assert _outputs(ws) == _outputs(control)
    assert [t.debleed for t in ws.project.tracks] == [t.debleed for t in control.project.tracks]


def _new_recording(ws: ProjectWorkspace, _patch: pytest.MonkeyPatch) -> None:
    path = ws.project.workspace_path() / "raw" / "guest.wav"
    data = bytearray(path.read_bytes())
    data[-1] ^= 1
    path.write_bytes(bytes(data))


def _nudge(ws: ProjectWorkspace, _patch: pytest.MonkeyPatch) -> None:
    clip = next(c for c in ws.project.clips if c.track_id == "guest")
    clip.timeline_start += 4e-5


def _fewer_tracks(ws: ProjectWorkspace, _patch: pytest.MonkeyPatch) -> None:
    third = ws.project.track_by_id("third")
    assert third is not None
    third.debleed_disabled = True


def _engine_rev(_ws: ProjectWorkspace, patch: pytest.MonkeyPatch) -> None:
    patch.setattr(debleed_pipeline, "DEBLEED_ENGINE_REV", 999)


def _ffmpeg(_ws: ProjectWorkspace, patch: pytest.MonkeyPatch) -> None:
    patch.setattr(debleed_stage, "ffmpeg_build_id", lambda: ("another",))


def _numpy(_ws: ProjectWorkspace, patch: pytest.MonkeyPatch) -> None:
    patch.setattr(np, "__version__", "0.0")


def _missing(ws: ProjectWorkspace, _patch: pytest.MonkeyPatch) -> None:
    _stage(ws).unlink()


def _short(ws: ProjectWorkspace, _patch: pytest.MonkeyPatch) -> None:
    os.truncate(_stage(ws), _stage(ws).stat().st_size // 2)


def _damaged(ws: ProjectWorkspace, _patch: pytest.MonkeyPatch) -> None:
    with _stage(ws).open("r+b") as handle:
        handle.seek(4000)
        byte = handle.read(1)
        handle.seek(4000)
        handle.write(bytes([byte[0] ^ 1]))


@pytest.mark.parametrize(
    "change",
    [
        _new_recording,
        _nudge,
        _fewer_tracks,
        _engine_rev,
        _ffmpeg,
        _numpy,
        _missing,
        _short,
        _damaged,
    ],
)
def test_any_other_input_or_a_bad_file_runs_in_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: Change
) -> None:
    ws = _three_tracks(tmp_path)
    calls = _count_stages(monkeypatch)
    _run(ws)
    change(ws, monkeypatch)
    _reconcile(ws)
    _run(ws)
    assert len(calls) == 2
    assert _leftovers(ws) == []


@pytest.mark.parametrize(
    ("defaults", "force"), [({"debleed": {"max_attenuation_db": 30.0}}, False), (None, True)]
)
def test_new_settings_or_force_run_in_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, defaults: dict[str, Any] | None, force: bool
) -> None:
    ws = _v2(tmp_path)
    calls = _count_stages(monkeypatch)
    _run(ws)
    _reconcile(ws)
    _run(ws, defaults, force=force)
    assert len(calls) == 2
    assert _leftovers(ws) == []


def _free_is(monkeypatch: pytest.MonkeyPatch, free: Callable[[], int | None]) -> None:
    real = shutil.disk_usage

    def usage(path: Any) -> Any:
        value = free()
        return real(path) if value is None else real(path)._replace(free=value)

    monkeypatch.setattr(shutil, "disk_usage", usage)


@pytest.mark.parametrize(("short_by", "stages"), [(1, 2), (0, 1)])
def test_too_little_space_to_keep_the_stage_costs_only_a_full_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, short_by: int, stages: int
) -> None:
    ws = _v2(tmp_path)
    calls = _count_stages(monkeypatch)
    at_save: list[int] = []
    real = debleed_pipeline.save_stage

    def save(*args: Any) -> None:
        held = sum(4 * t.size for t in args[2].tracks.values())  # one block, so all in RAM
        at_save.append(args[4] + held + debleed_disk.FILE_ROUNDING_BYTES - short_by)
        real(*args)
        at_save.clear()

    monkeypatch.setattr(debleed_pipeline, "save_stage", save)
    _free_is(monkeypatch, lambda: at_save[0] if at_save else None)
    _run(ws)
    assert bool(_leftovers(ws)) is (short_by == 0)
    _reconcile(ws)
    _run(ws)
    assert len(calls) == stages


def test_too_little_space_to_reuse_keeps_the_stage_for_the_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _v2(tmp_path)
    calls = _count_stages(monkeypatch)
    _run(ws)
    _reconcile(ws)
    stored = _stage(ws).read_bytes()
    monkeypatch.setattr(debleed_disk, "_GB", 1e5)
    need = debleed_disk.scratch_need([16 * 16000] * 2, [0.0, 0.0], 16000, reuse=True)
    with monkeypatch.context() as full:
        _free_is(full, lambda: 1)
        with pytest.raises(DiskSpaceShortError, match=f"about {math.ceil(need / 1e4) / 10:.1f} GB"):
            _run(ws)
    assert _stage(ws).read_bytes() == stored
    _run(ws)
    assert len(calls) == 1


def test_each_tracks_scratch_is_freed_once_its_output_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _v2(tmp_path)
    released: list[object] = []
    real = SampleScratch.release

    def release(self: SampleScratch, samples: object) -> None:
        released.append(samples)
        real(self, samples)

    monkeypatch.setattr(SampleScratch, "release", release)
    _run(ws)
    assert len(released) == 2  # the raw decodes; the stage still needs the processed tracks
    released.clear()
    _reconcile(ws)
    _run(ws)
    assert len(released) == 4  # no stage to keep, so the processed tracks go too


def test_reusing_stage_scratch_check_accepts_tighter_pass2_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_usage = shutil.disk_usage
    durations = [600.0, 600.0, 600.0, 600.0]
    offsets = [0.0, 0.0, 0.0, 0.0]
    rate = 48000
    timeline = 600 * rate
    tight_pass2_free = (
        sum(4 * timeline + 4 * timeline + debleed_disk.FILE_ROUNDING_BYTES for _ in durations)
        + 2 * timeline
    )
    with monkeypatch.context() as m:
        m.setattr(
            shutil,
            "disk_usage",
            lambda path: real_usage(path)._replace(free=tight_pass2_free),
        )
        with pytest.raises(DiskSpaceShortError):
            debleed_disk.require_scratch_space(tmp_path, durations, offsets, rate)
        debleed_disk.require_scratch_space(tmp_path, durations, offsets, rate, reuse=True)

    # End-to-end Pass 2 succeeds under a tight Pass 2 budget that fails a full Pass 1 check.
    ws = _v2(tmp_path / "ws")
    calls = _count_stages(monkeypatch)
    _run(ws)
    _reconcile(ws)
    n_samples = (_stage(ws).stat().st_size // 2) // 4
    e2e_pass2_free = (
        2 * (4 * n_samples + 4 * n_samples + debleed_disk.FILE_ROUNDING_BYTES) + 2 * n_samples
    )
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda path: real_usage(path)._replace(free=e2e_pass2_free),
    )
    _run(ws)
    assert len(calls) == 1


@pytest.mark.parametrize("reason", ["damaged", "missing_key"])
def test_fallback_after_a_damaged_or_unkeyed_stage_runs_in_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    ws = _v2(tmp_path)
    _run(ws)
    _reconcile(ws)
    if reason == "damaged":
        _damaged(ws, monkeypatch)
    else:
        monkeypatch.setattr(debleed_pipeline, "stage_key", lambda *_a, **_k: None)

    stage_bytes = _stage(ws).stat().st_size
    n_samples = (stage_bytes // 2) // 4
    reusing_min = (
        2 * (4 * n_samples + 4 * n_samples + debleed_disk.FILE_ROUNDING_BYTES) + 2 * n_samples
    )
    real_usage = shutil.disk_usage
    decoded = [0]
    orig_decode = SampleScratch.decode

    def tracked_decode(self: SampleScratch, path: Path, sr: int) -> Any:
        arr = orig_decode(self, path, sr)
        decoded[0] += 4 * arr.size
        return arr

    monkeypatch.setattr(SampleScratch, "decode", tracked_decode)
    # Deterministic simulated disk free space independent of host background I/O:
    # starts at reusing_min (< needed_full), drops as raw decodes, recovers stage_bytes on drop.
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda path: real_usage(path)._replace(
            free=max(0, reusing_min - decoded[0] + (0 if _stage(ws).exists() else stage_bytes))
        ),
    )
    calls = _count_stages(monkeypatch)
    _run(ws)
    assert len(calls) == 1
    assert _leftovers(ws) == []


def test_a_damaged_stage_is_gone_before_the_full_run_and_takes_no_scratch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _v2(tmp_path)
    _run(ws)
    _reconcile(ws)
    shutil.copytree(ws.project.workspace_path(), tmp_path / "control")
    control = ProjectWorkspace.open(tmp_path / "control" / ws.path.name)
    _stage(control).unlink()
    _damaged(ws, monkeypatch)

    taken: list[int] = []
    present: list[bool] = []
    allocate = SampleScratch.allocate
    stages = debleed_pipeline.apply_hybrid_debleed

    def count(self: SampleScratch, size: int, dtype: Any) -> Any:
        taken.append(size * np.dtype(dtype).itemsize)
        return allocate(self, size, dtype)

    def full(*args: Any, **kwargs: Any) -> Any:
        present.append(_stage(ws).exists())
        return stages(*args, **kwargs)

    monkeypatch.setattr(SampleScratch, "allocate", count)
    monkeypatch.setattr(debleed_pipeline, "apply_hybrid_debleed", full)
    _run(control)
    expected, taken[:] = sum(taken), []
    present.clear()
    _run(ws)
    assert sum(taken) == expected
    assert present == [False]
    assert _outputs(ws) == _outputs(control)


def _stale_temp(ws: ProjectWorkspace) -> Path:
    temp = _stage(ws).with_name(_temp_sibling_name(STAGE_NAME, "0" * 16))
    temp.parent.mkdir(parents=True, exist_ok=True)
    temp.write_bytes(b"left by a killed save")
    then = time.time() - 3600
    os.utime(temp, (then, then))
    return temp


@pytest.mark.parametrize("stored", [False, True])
def test_a_stale_temporary_file_that_causes_the_shortage_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored: bool
) -> None:
    ws = _v2(tmp_path)
    calls = _count_stages(monkeypatch)
    if stored:
        _run(ws)
        _reconcile(ws)
    temp = _stale_temp(ws)
    _free_is(monkeypatch, lambda: 1 if temp.exists() else None)
    _run(ws)
    assert not temp.exists()
    assert len(calls) == 1


def test_a_damaged_stage_that_causes_the_shortage_runs_in_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _v2(tmp_path)
    calls = _count_stages(monkeypatch)
    _run(ws)
    _reconcile(ws)
    shutil.copytree(ws.project.workspace_path(), tmp_path / "control")
    control = ProjectWorkspace.open(tmp_path / "control" / ws.path.name)
    _stage(control).unlink()
    _run(control)
    _damaged(ws, monkeypatch)
    _free_is(monkeypatch, lambda: 1 if _stage(ws).exists() else None)
    _run(ws)
    assert len(calls) == 3
    assert _leftovers(ws) == []
    assert _outputs(ws) == _outputs(control)


def test_stored_tracks_of_another_length_run_in_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _v2(tmp_path)
    calls = _count_stages(monkeypatch)
    _run(ws)
    _reconcile(ws)
    real = debleed_pipeline.open_stage

    def shorter(*args: Any) -> Any:
        stage = real(*args)
        assert stage is not None
        cut = {tid: SampleView(t, 0, t.size - 1) for tid, t in stage.tracks.items()}
        return debleed_stage.HybridStage(cut, stage.couplings, stage.stage2_regime)

    monkeypatch.setattr(debleed_pipeline, "open_stage", shorter)
    _run(ws)
    assert len(calls) == 2
    assert _leftovers(ws) == []


@pytest.mark.parametrize("when", ["digest", "room_tone", "writing"])
def test_a_cancelled_second_run_leaves_the_stage_for_the_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    ws = _v2(tmp_path)
    calls = _count_stages(monkeypatch)
    _run(ws)
    _reconcile(ws)
    stored = _stage(ws).read_bytes()
    cancelled: list[int] = []

    with monkeypatch.context() as patch:
        module, name = {
            "digest": (debleed_stage, "_intact"),
            "room_tone": (debleed_pipeline, "_load_track_room_tone_beds"),
            "writing": (debleed_pipeline, "write_pcm16_mono_wav"),
        }[when]
        real = getattr(module, name)

        def cancel(*args: Any) -> Any:
            cancelled.append(1)
            if when == "writing":
                raise CancelledProgress("cancelled")
            return real(*args)

        patch.setattr(module, name, cancel)
        with pytest.raises(CancelledProgress):
            prepare_project_debleed(
                ws.project, load_defaults(), cancel_check=lambda: bool(cancelled)
            )
    assert cancelled
    assert _stage(ws).read_bytes() == stored
    _run(ws)
    assert len(calls) == 1


def test_a_read_error_after_the_digest_ends_the_run_and_the_next_one_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _v2(tmp_path)
    calls = _count_stages(monkeypatch)
    _run(ws)
    _reconcile(ws)
    stored = _stage(ws).read_bytes()
    before = _outputs(ws)

    class Unreadable(SampleView):
        def __getitem__(self, key: slice) -> np.ndarray:
            raise OSError(5, "Input/output error")

    with monkeypatch.context() as patch:
        patch.setattr(debleed_stage, "SampleView", Unreadable)
        with pytest.raises(OSError, match="Input/output"):
            prepare_project_debleed(ws.project, load_defaults())
    assert _outputs(ws) == before
    assert _stage(ws).read_bytes() == stored
    _run(ws)
    assert len(calls) == 1


class _Disk:
    """A volume of ``capacity`` bytes holding one de-bleed folder and its unnamed scratch.

    ``shutil.disk_usage`` reports what is left, and storing the stage fails once nothing is.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, folder: Path, capacity: int) -> None:
        self.folder, self.capacity = folder, capacity
        self.scratch: list[Any] = []
        opened = SampleScratch._open
        write = debleed_stage.atomic_write

        def open_scratch(scratch: SampleScratch) -> Any:
            self.scratch.append(opened(scratch))
            return self.scratch[-1]

        def bounded(dest: Path, produce: Any) -> Any:
            def limited(handle: Any) -> None:
                class Limited:
                    def write(_, data: Any) -> None:
                        handle.write(data)
                        handle.flush()
                        if self.free() < 0:
                            raise OSError(28, "No space left on device")

                    def flush(_) -> None:
                        handle.flush()

                produce(Limited())

            return write(dest, limited)

        monkeypatch.setattr(SampleScratch, "_open", open_scratch)
        monkeypatch.setattr(debleed_stage, "atomic_write", bounded)
        _free_is(monkeypatch, lambda: max(0, self.free()))

    def free(self) -> int:
        held = sum(os.fstat(f.fileno()).st_size for f in self.scratch if not f.closed)
        # Windows names its scratch files ``tmp*``; they are counted through their handles.
        named = sum(
            p.stat().st_size
            for p in self.folder.iterdir()
            if p.is_file() and not p.name.startswith("tmp")
        )
        return self.capacity - held - named


def _repeat(ws: ProjectWorkspace, track_id: str, times: int) -> None:
    track = ws.project.track_by_id(track_id)
    assert track is not None and track.media is not None
    path = ws.project.workspace_path() / track.media.path
    with wave.open(str(path)) as source:
        params, frames = source.getparams(), source.readframes(source.getnframes())
    with wave.open(str(path), "wb") as out:
        out.setparams(params)
        out.writeframes(frames * times)
    track.media.duration_sec = 16.0 * times
    for clip in ws.project.clips:
        if clip.track_id == track_id:
            clip.source_end = 16.0 * times


def _long_tracks(folder: Path) -> ProjectWorkspace:
    ws = _three_tracks(folder)
    for track_id in ("host", "guest", "third"):
        _repeat(ws, track_id, 4)
    _save(ws)
    return ws


def _short_guests(folder: Path) -> ProjectWorkspace:
    ws = _three_tracks(folder)
    _repeat(ws, "host", 4)
    third = next(c for c in ws.project.clips if c.track_id == "third")
    third.timeline_start = 40.0
    _save(ws)
    return ws


@pytest.mark.timeout(900)
@pytest.mark.parametrize(
    ("build", "between"),
    [(_long_tracks, 0), (_short_guests, 0), (_long_tracks, 10_000_000)],
    ids=["long-tracks", "short-guests", "written-between"],
)
def test_a_disk_that_could_redo_the_second_run_reuses_the_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    build: Callable[[Path], ProjectWorkspace],
    between: int,
) -> None:
    def halve(_ctx: Any, tracks: Any) -> HybridDebleedResult:
        halved = {tid: np.asarray(a, dtype=np.float32) * 0.5 for tid, a in tracks.items()}
        return HybridDebleedResult(halved, "spectral_only", {}, ())

    monkeypatch.setattr(debleed_hybrid, "run_hybrid_block", halve)
    monkeypatch.setattr(debleed_pipeline, "debleed_worker_count", lambda *_: 1)
    calls = _count_stages(monkeypatch)
    template = build(tmp_path / "template")
    lengths = [round((t.media.duration_sec or 0) * 48000) for t in template.project.tracks]
    starts = [40 * 48000 if build is _short_guests and i == 2 else 0 for i in range(3)]
    timeline = max(s + n for s, n in zip(starts, lengths, strict=True))
    worked = 4 * (timeline + timeline // coupling_factor(48000))
    full_need = sum(6 * n + worked + (1 << 18) for n in lengths)
    wavs = 2 * sum(lengths)

    controls: list[bool] = []
    for extra in (0, wavs * 3 // 4, wavs + 1_000_000, wavs + 8_000_000, wavs + 30_000_000):
        folder = tmp_path / str(extra)
        shutil.copytree(template.project.workspace_path(), folder / "real")
        ws = ProjectWorkspace.open(folder / "real" / template.path.name)
        calls.clear()
        with monkeypatch.context() as patch:
            disk = _Disk(patch, _stage(ws).parent, full_need + extra + between)
            disk.folder.mkdir(parents=True, exist_ok=True)
            disk.capacity -= between
            _run(ws)
            _reconcile(ws)
            (disk.folder / "written_between.bin").write_bytes(b"\1" * between)
            disk.capacity += between
            shutil.copytree(ws.project.workspace_path(), folder / "control")
            control = ProjectWorkspace.open(folder / "control" / ws.path.name)
            _stage(control).unlink(missing_ok=True)
            disk.folder = _stage(control).parent
            try:
                _run(control)
            except DiskSpaceShortError:
                controls.append(False)
                continue
            controls.append(True)
            disk.folder = _stage(ws).parent
            calls.clear()
            _run(ws)
            assert calls == [], extra
            assert _outputs(ws) == _outputs(control)
        shutil.rmtree(folder)
    assert True in controls and False in controls, controls


def test_undo_returns_the_first_runs_audio(tmp_path: Path) -> None:
    ws = _v2(tmp_path)
    service = AnalysisService(ws)
    with write_grant(WriteGrantKind.DISPATCHER):
        service.debleed_tracks()
    first = [t.debleed for t in ws.project.tracks]
    _reconcile(ws)
    with write_grant(WriteGrantKind.DISPATCHER):
        service.debleed_tracks()
        assert [t.debleed for t in ws.project.tracks] != first
        ws.undo()
    assert [t.debleed for t in ws.project.tracks] == first
    for meta in first:
        assert meta is None or (ws.project.workspace_path() / meta.path).is_file()


def test_debleed_without_transcripts_stores_nothing(tmp_path: Path) -> None:
    ws = ProjectWorkspace.open(_make_lab_bleed_workspace(tmp_path))
    _run(ws)
    assert _leftovers(ws) == []


def test_the_next_prepare_drops_a_stage_left_behind_after_the_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _v2(tmp_path)
    _run(ws)
    _reconcile(ws)
    with monkeypatch.context() as killed:
        killed.setattr(debleed_plan, "drop_stage", lambda _folder: False)
        _run(ws)
    assert _stage(ws).is_file()
    monkeypatch.setattr(debleed_plan, "run_debleed_dsp", lambda *a: pytest.fail("the DSP ran"))
    _run(ws)
    assert _leftovers(ws) == []


def test_turning_debleed_off_drops_the_stage(tmp_path: Path) -> None:
    ws = _v2(tmp_path)
    _run(ws)
    prepare_project_debleed(ws.project, {"debleed": {"enabled": False}})
    assert _leftovers(ws) == []


def test_a_recording_swapped_mid_run_stores_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _v2(tmp_path)
    real = debleed_pipeline.apply_hybrid_debleed

    def swap(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        _new_recording(ws, monkeypatch)
        return result

    monkeypatch.setattr(debleed_pipeline, "apply_hybrid_debleed", swap)
    with pytest.raises(CodedValueError, match="recording changed"):
        prepare_project_debleed(ws.project, load_defaults())
    assert _leftovers(ws) == []


def test_a_cancel_while_storing_leaves_no_file_and_the_next_run_is_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _v2(tmp_path)
    calls = _count_stages(monkeypatch)
    saving: list[int] = []
    real = debleed_pipeline.save_stage

    def save(*args: Any) -> None:
        saving.append(1)
        real(*args)

    monkeypatch.setattr(debleed_pipeline, "save_stage", save)
    with pytest.raises(CancelledProgress):
        prepare_project_debleed(ws.project, load_defaults(), cancel_check=lambda: bool(saving))
    assert _leftovers(ws) == []
    _run(ws)
    assert len(calls) == 2


def _halve_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    def halve(_ctx: Any, tracks: Any) -> HybridDebleedResult:
        halved = {tid: np.asarray(a, dtype=np.float32) * 0.5 for tid, a in tracks.items()}
        return HybridDebleedResult(halved, "spectral_only", {}, ())

    monkeypatch.setattr(debleed_hybrid, "run_hybrid_block", halve)
    monkeypatch.setattr(debleed_pipeline, "debleed_worker_count", lambda *_: 1)


@pytest.mark.timeout(900)
@pytest.mark.parametrize(
    ("build", "block_sec"),
    [(_v2, 24.0), (_long_tracks, 0.0), (_long_tracks, 24.0)],
    ids=["short-timeline", "no-blocks", "blocks"],
)
def test_a_kept_stage_never_leaves_the_second_run_short(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    build: Callable[[Path], ProjectWorkspace],
    block_sec: float,
) -> None:
    _halve_blocks(monkeypatch)
    calls = _count_stages(monkeypatch)
    template = build(tmp_path / "template")
    defaults = load_defaults()
    defaults["debleed"] = {**defaults.get("debleed", {}), "block_sec": block_sec}
    real = debleed_pipeline.save_stage

    kept: list[bool] = []
    for spare in (0, 1_000_000, 64_000_000):
        folder = tmp_path / str(spare)
        shutil.copytree(template.project.workspace_path(), folder)
        ws = ProjectWorkspace.open(folder / template.path.name)
        calls.clear()
        with monkeypatch.context() as patch:
            disk = _Disk(patch, _stage(ws).parent, 1 << 40)

            def save(*args: Any, disk: _Disk = disk, spare: int = spare) -> None:
                disk.capacity += args[4] + spare - disk.free()
                real(*args)

            patch.setattr(debleed_pipeline, "save_stage", save)
            _run(ws, defaults)
            kept.append(_stage(ws).is_file())
            if kept[-1]:
                _reconcile(ws)
                _run(ws, defaults)
                assert len(calls) == 1, spare
        shutil.rmtree(folder)
    assert kept[-1], kept


def test_stored_tracks_of_another_length_need_the_disk_for_a_full_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _v2(tmp_path)
    calls = _count_stages(monkeypatch)
    _run(ws)
    _reconcile(ws)
    real = debleed_pipeline.open_stage

    def shorter(*args: Any) -> Any:
        stage = real(*args)
        assert stage is not None
        cut = {tid: SampleView(t, 0, t.size - 1) for tid, t in stage.tracks.items()}
        return debleed_stage.HybridStage(cut, stage.couplings, stage.stage2_regime)

    monkeypatch.setattr(debleed_pipeline, "open_stage", shorter)
    reuse_need = debleed_disk.scratch_need([16 * 16000] * 2, [0.0, 0.0], 16000, reuse=True)
    _free_is(monkeypatch, lambda: reuse_need)
    with pytest.raises(DiskSpaceShortError):
        _run(ws)
    assert len(calls) == 1
    assert _leftovers(ws) == []
