"""The de-bleed run that adds room tone starts from the earlier run's stored stage (#6689)."""

from __future__ import annotations

import os
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from e2e_fixture import AMI_BLEED_PROJECT
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import debleed_pipeline, debleed_plan, debleed_stage
from podcast_mcp.engines.debleed_plan import apply_prepared_debleed, prepare_project_debleed
from podcast_mcp.engines.debleed_samples import SampleScratch
from podcast_mcp.engines.debleed_stage import STAGE_NAME
from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole, Transcript, TranscriptWord
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import AnalysisService
from podcast_mcp.util.atomic_file import _temp_sibling_name
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress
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


def test_too_little_space_to_keep_the_stage_costs_only_a_full_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _v2(tmp_path)
    calls = _count_stages(monkeypatch)
    monkeypatch.setattr(debleed_stage, "SPILL_HEADROOM_BYTES", 1 << 62)
    _run(ws)
    assert _leftovers(ws) == []
    _reconcile(ws)
    _run(ws)
    assert len(calls) == 2


def test_a_stage_that_causes_the_shortage_is_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _v2(tmp_path)
    calls = _count_stages(monkeypatch)
    _run(ws)
    _reconcile(ws)
    real = shutil.disk_usage
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda path: real(path)._replace(free=1) if _stage(ws).exists() else real(path),
    )
    _run(ws)
    assert len(calls) == 2
    assert _leftovers(ws) == []


def test_incremental_scratch_release_keeps_stage_when_free_disk_only_covers_one_track(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _v2(tmp_path)
    # Inspect track sample size cleanly by running a reference scratch pass first.
    shutil.copytree(ws.project.workspace_path(), tmp_path / "control")
    control = ProjectWorkspace.open(tmp_path / "control" / ws.path.name)
    _run(control)
    per_track = _stage(control).stat().st_size // 2
    _reconcile(control)
    _run(control)

    calls = _count_stages(monkeypatch)
    # Set simulated free space ample for Pass 1 scratch (~10 MB), with SPILL_HEADROOM_BYTES
    # leaving room for one track's stage buffer (per_track) but NOT the full 2-track stage.
    fake_free = 10_000_000
    monkeypatch.setattr(debleed_stage, "SPILL_HEADROOM_BYTES", fake_free - per_track)
    real_usage = shutil.disk_usage
    released_calls: list[int] = []
    orig_release = SampleScratch.release

    def spy_release(self: SampleScratch, samples: object) -> None:
        released_calls.append(1)
        orig_release(self, samples)

    monkeypatch.setattr(SampleScratch, "release", spy_release)
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda path: real_usage(path)._replace(free=fake_free),
    )
    _run(ws)
    assert _stage(ws).is_file()
    # Both raw tracks and both stage tracks are released early during Pass 1.
    assert len(released_calls) >= 4
    _reconcile(ws)
    _run(ws)
    assert len(calls) == 1
    assert _outputs(ws) == _outputs(control)


def test_reusing_stage_scratch_check_accepts_tighter_pass2_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_usage = shutil.disk_usage
    durations = [600.0, 600.0, 600.0, 600.0]
    offsets = [0.0, 0.0, 0.0, 0.0]
    rate = 48000
    timeline = 600 * rate
    tight_pass2_free = (
        sum(4 * timeline + 4 * timeline + debleed_pipeline._FILE_ROUNDING_BYTES for _ in durations)
        + 2 * timeline
    )
    with monkeypatch.context() as m:
        m.setattr(
            shutil,
            "disk_usage",
            lambda path: real_usage(path)._replace(free=tight_pass2_free),
        )
        with pytest.raises(debleed_pipeline.DiskSpaceShortError):
            debleed_pipeline._require_scratch_space(tmp_path, durations, offsets, rate)
        debleed_pipeline._require_scratch_space(
            tmp_path, durations, offsets, rate, reusing_stage=True
        )

    # End-to-end Pass 2 succeeds under a tight Pass 2 budget that fails a full Pass 1 check.
    ws = _v2(tmp_path / "ws")
    calls = _count_stages(monkeypatch)
    _run(ws)
    _reconcile(ws)
    n_samples = (_stage(ws).stat().st_size // 2) // 4
    e2e_pass2_free = (
        2 * (4 * n_samples + 4 * n_samples + debleed_pipeline._FILE_ROUNDING_BYTES) + 2 * n_samples
    )
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda path: real_usage(path)._replace(free=e2e_pass2_free),
    )
    _run(ws)
    assert len(calls) == 1


@pytest.mark.parametrize("reason", ["damaged", "missing_key"])
def test_fallback_after_stale_or_unkeyed_stage_credits_decoded_raw_scratch(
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
        2 * (4 * n_samples + 4 * n_samples + debleed_pipeline._FILE_ROUNDING_BYTES) + 2 * n_samples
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


def test_a_stale_temporary_file_that_causes_the_shortage_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _v2(tmp_path)
    temp = _stage(ws).with_name(_temp_sibling_name(STAGE_NAME, "0" * 16))
    temp.parent.mkdir(parents=True, exist_ok=True)
    temp.write_bytes(b"left by a killed save")
    then = time.time() - 3600
    os.utime(temp, (then, then))
    real = shutil.disk_usage
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda path: real(path)._replace(free=1) if temp.exists() else real(path),
    )
    _run(ws)
    assert not temp.exists()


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
