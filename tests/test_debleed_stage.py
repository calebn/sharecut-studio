"""The stored de-bleed stage gives back exactly what was saved, or nothing (#6689)."""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import debleed_stage
from podcast_mcp.engines.debleed_envelope import PairBleedCoupling
from podcast_mcp.engines.debleed_pipeline import debleed_config_from_defaults
from podcast_mcp.engines.debleed_samples import in_memory
from podcast_mcp.engines.debleed_stage import (
    STAGE_NAME,
    HybridStage,
    drop_stage,
    load_stage,
    save_stage,
    stage_key,
)
from podcast_mcp.util.atomic_file import _temp_sibling_name
from podcast_mcp.util.progress import CancelledProgress

IDS = ["a", "b"]
TOTAL = 5000


def _stage() -> HybridStage:
    bits = np.random.default_rng(1).integers(0, 2**32, size=TOTAL, dtype=np.uint32)
    odd = bits.view(np.float32).copy()
    odd[:4] = [-0.0, 0.0, np.inf, 1e-45]
    tracks = {"a": odd, "b": odd[::-1].copy()}
    from_numpy: dict[str, Any] = {
        "lag_ms": np.float32(3.25),
        "peak_ncc": np.float64(1 / 3),
        "z_score": np.float32(7.5),
        "coherent": np.bool_(True),
    }
    couplings = {
        ("b", "a"): PairBleedCoupling("b", "a", None, 0.1 + 0.2, -0.0, False),
        ("a", "b"): PairBleedCoupling(
            "a", "b", **from_numpy, waveform_coherent=True, envelope_ncc=0.625
        ),
    }
    return HybridStage(tracks, couplings, "remote_lag_expander")


def _load(folder: Path, key: str = "k", ids: list[str] = IDS, total: int = TOTAL) -> Any:
    return load_stage(folder, key, ids, total, in_memory, lambda: None)


def test_every_sample_bit_and_coupling_field_comes_back(tmp_path: Path) -> None:
    stage = _stage()
    save_stage(tmp_path, "k", stage, lambda: None)
    loaded = _load(tmp_path)
    assert loaded is not None
    for tid in IDS:
        assert loaded.tracks[tid].tobytes() == stage.tracks[tid].tobytes()  # type: ignore[attr-defined]
    assert list(loaded.couplings) == list(stage.couplings)
    assert loaded.couplings == stage.couplings
    assert loaded.couplings[("b", "a")].lag_ms is None
    assert loaded.stage2_regime == stage.stage2_regime


def _truncate(path: Path) -> None:
    path.write_bytes(path.read_bytes()[:-9])


def _cut_samples(path: Path) -> None:
    path.write_bytes(path.read_bytes()[4:])


def _flip(path: Path) -> None:
    data = bytearray(path.read_bytes())
    data[100] ^= 1
    path.write_bytes(bytes(data))


def _garbage(path: Path) -> None:
    path.write_bytes(b"x" * 64)


@pytest.mark.parametrize("damage", [_truncate, _cut_samples, _flip, _garbage, Path.unlink])
def test_a_damaged_file_is_not_a_stage(tmp_path: Path, damage: Any) -> None:
    save_stage(tmp_path, "k", _stage(), lambda: None)
    damage(tmp_path / STAGE_NAME)
    assert _load(tmp_path) is None


def _edit(old: bytes, new: bytes) -> Any:
    def edit(path: Path) -> None:
        data = path.read_bytes()
        assert old in data
        path.write_bytes(data.replace(old, new, 1))

    return edit


@pytest.mark.parametrize(
    "damage",
    [
        _flip,
        _edit(b'"remote_lag_expander"', b'"spectral_only"      '),
        _edit(b"0.625", b"0.125"),
        _edit(b'"coherent": true', b'"coherent":false'),
    ],
    ids=["sample", "regime", "coupling-number", "coupling-flag"],
)
def test_damage_anywhere_is_found_before_any_scratch_is_taken(tmp_path: Path, damage: Any) -> None:
    save_stage(tmp_path, "k", _stage(), lambda: None)
    damage(tmp_path / STAGE_NAME)
    taken: list[int] = []

    def allocate(size: int, dtype: Any) -> Any:
        taken.append(size)
        return in_memory(size, dtype)

    assert load_stage(tmp_path, "k", IDS, TOTAL, allocate, lambda: None) is None
    assert taken == []


@pytest.mark.parametrize(
    "other", [{"key": "j"}, {"ids": ["b", "a"]}, {"ids": ["a"]}, {"total": TOTAL - 1}]
)
def test_a_stage_for_other_inputs_is_not_loaded(tmp_path: Path, other: dict[str, Any]) -> None:
    save_stage(tmp_path, "k", _stage(), lambda: None)
    assert _load(tmp_path, **other) is None


def test_a_cancelled_save_leaves_no_file(tmp_path: Path) -> None:
    def cancel() -> None:
        raise CancelledProgress("cancelled")

    with pytest.raises(CancelledProgress):
        save_stage(tmp_path, "k", _stage(), cancel)
    assert list(tmp_path.iterdir()) == []


def test_a_full_disk_keeps_nothing_and_does_not_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_stage(tmp_path, "old", _stage(), lambda: None)
    usage = shutil.disk_usage(tmp_path)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: usage._replace(free=1))
    save_stage(tmp_path, "k", _stage(), lambda: None)
    assert list(tmp_path.iterdir()) == []


def test_release_stage_tracks_lowers_free_space_threshold_and_releases_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage = _stage()
    per_track_bytes = TOTAL * np.dtype(np.float32).itemsize
    total_bytes = per_track_bytes * len(IDS)
    headroom = 1024
    monkeypatch.setattr(debleed_stage, "SPILL_HEADROOM_BYTES", headroom)
    usage = shutil.disk_usage(tmp_path)
    # Between one-track+headroom and full-stage+headroom: legacy save skips, incremental keeps.
    monkeypatch.setattr(
        shutil, "disk_usage", lambda _path: usage._replace(free=per_track_bytes + headroom)
    )
    save_stage(tmp_path, "k", stage, lambda: None)
    assert not (tmp_path / STAGE_NAME).exists()

    released: list[int] = []
    with debleed_stage.release_stage_tracks(lambda samples: released.append(len(samples))):
        save_stage(tmp_path, "k", stage, lambda: None)
    assert (tmp_path / STAGE_NAME).exists()
    assert len(released) == len(IDS)
    assert sum(released) * np.dtype(np.float32).itemsize == total_bytes
    assert _load(tmp_path) is not None

    released.clear()
    (tmp_path / STAGE_NAME).unlink()
    monkeypatch.setattr(
        shutil, "disk_usage", lambda _path: usage._replace(free=per_track_bytes + headroom - 1)
    )
    with debleed_stage.release_stage_tracks(lambda samples: released.append(len(samples))):
        save_stage(tmp_path, "k", stage, lambda: None)
    assert not (tmp_path / STAGE_NAME).exists()
    assert released == []


def test_a_write_error_keeps_nothing_and_does_not_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", full)
    save_stage(tmp_path, "k", _stage(), lambda: None)
    assert list(tmp_path.iterdir()) == []


def test_samples_that_are_not_float32_are_not_stored(tmp_path: Path) -> None:
    stage = _stage()
    wide = HybridStage(
        {t: np.zeros(TOTAL, np.float64) for t in IDS}, stage.couplings, stage.stage2_regime
    )
    save_stage(tmp_path, "k", wide, lambda: None)
    assert list(tmp_path.iterdir()) == []


def test_drop_sweeps_old_temporary_files_and_keeps_fresh_ones(tmp_path: Path) -> None:
    old = tmp_path / _temp_sibling_name(STAGE_NAME, "0" * 16)
    fresh = tmp_path / _temp_sibling_name(STAGE_NAME, "1" * 16)
    old.write_bytes(b"old")
    fresh.write_bytes(b"new")
    then = time.time() - 3600
    os.utime(old, (then, then))
    drop_stage(tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == [fresh.name]
    save_stage(tmp_path, "k", _stage(), lambda: None)
    drop_stage(tmp_path)
    assert not (tmp_path / STAGE_NAME).exists()


def test_the_key_follows_the_inputs(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = debleed_config_from_defaults(load_defaults())
    tracks = [("a", "sha-a", 0), ("b", "sha-b", 100)]
    key = stage_key(cfg, 48000, tracks, engine_rev=1)
    assert key == stage_key(cfg, 48000, tracks, engine_rev=1)
    others = [
        stage_key(cfg, 44100, tracks, engine_rev=1),
        stage_key(cfg, 48000, tracks, engine_rev=2),
        stage_key(cfg, 48000, tracks[::-1], engine_rev=1),
        stage_key(cfg, 48000, [("a", "sha-a", 0), ("b", "sha-b", 101)], engine_rev=1),
        stage_key(
            debleed_config_from_defaults({"debleed": {"block_sec": 12.0}}),
            48000,
            tracks,
            engine_rev=1,
        ),
    ]
    assert len({key, *others}) == len(others) + 1
    monkeypatch.setattr(np, "__version__", "0")
    assert stage_key(cfg, 48000, tracks, engine_rev=1) != key
    monkeypatch.setattr(debleed_stage, "ffmpeg_build_id", lambda: ("other",))
    assert stage_key(cfg, 48000, tracks, engine_rev=1) != key

    def unreadable() -> tuple[object, ...]:
        raise OSError("gone")

    monkeypatch.setattr(debleed_stage, "ffmpeg_build_id", unreadable)
    assert stage_key(cfg, 48000, tracks, engine_rev=1) is None
