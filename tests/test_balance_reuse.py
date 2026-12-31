"""balance_tracks reuses a stored measurement only when its digest says nothing changed (#2890)."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import balance as balance_mod
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.play_audit import premix_path
from podcast_mcp.engines.render_status import render_status_report
from podcast_mcp.models import (
    EpisodeProject,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.pipeline import steps
from podcast_mcp.pipeline.helpers import ensure_dialogue_clips
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.document import AnalysisService
from podcast_mcp.util import binaries, loudness
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.model_missing import ModelMissing
from podcast_mcp.util.progress import CancelledProgress

pytestmark = pytest.mark.unscoped_ok


def _blocks(value: float) -> list[tuple[float, float]]:
    return [(0.1 * i, value) for i in range(1, 61)]


def _project(minimal_project: Path, sample_wav: Path, tmp_workspace: Path) -> EpisodeProject:
    proj = load_project(minimal_project)
    for name in ("host", "guest"):
        (tmp_workspace / "raw" / f"{name}.wav").write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id=name,
            label=name,
            role=TrackRole.DIALOGUE,
            speaker=name,
            media=MediaAsset(path=f"raw/{name}.wav"),
        )
        for name in ("host", "guest")
    ]
    proj.transcript_data.per_track = [
        Transcript(
            track_id=name,
            words=[
                TranscriptWord(text=f"w{i}", start=1.0 * i, end=1.0 * i + 0.08) for i in range(15)
            ],
        )
        for name in ("host", "guest")
    ]
    ensure_dialogue_clips(proj)
    return proj


def _defaults(target: float = -20.0) -> dict:
    return {**load_defaults(), "balance": {"dialogue_lufs": target}}


def _state(proj: EpisodeProject) -> str:
    return json.dumps(proj.model_dump(mode="json"), sort_keys=True)


class _Measure:
    """Counts measurements; each track id's loudness comes from the file name in the path."""

    def __init__(self, levels: dict[str, float]):
        self.levels = levels
        self.paths: list[str] = []

    def __call__(self, path, af=None):
        self.paths.append(Path(path).stem)
        return _blocks(self.levels[Path(path).stem])


@pytest.fixture
def proj(minimal_project, sample_wav, tmp_workspace):
    return _project(minimal_project, sample_wav, tmp_workspace)


def _run(proj, levels=None, target=-20.0):
    measure = _Measure(levels or {"host": -26.0, "guest": -23.0})
    with patch.object(FFmpegEngine, "measure_loudness_blocks", measure):
        summary = steps.balance_tracks(proj, _defaults(target))
    return summary, measure


def test_unchanged_rerun_measures_nothing_and_state_is_byte_identical(proj):
    first_summary, first = _run(proj)
    state = _state(proj)
    summary, again = _run(proj)
    assert first.paths == ["host", "guest"]
    assert again.paths == []
    assert summary.encode() == first_summary.encode()
    assert _state(proj).encode() == state.encode()


def test_reuse_equals_a_full_run_with_real_ffmpeg(proj):
    full_summary = steps.balance_tracks(proj, _defaults())
    state = _state(proj)
    with patch.object(
        FFmpegEngine, "measure_loudness_blocks", side_effect=AssertionError("re-measured")
    ):
        reused_summary = steps.balance_tracks(proj, _defaults())
    assert reused_summary.encode() == full_summary.encode()
    assert _state(proj).encode() == state.encode()


def test_changed_target_recomputes_gain_without_measuring(proj):
    _run(proj, target=-20.0)
    summary, again = _run(proj, target=-16.0)
    assert again.paths == []
    fresh = _project_copy_of(proj)
    full_summary, _ = _run(fresh, target=-16.0)
    assert summary == full_summary
    assert proj.track_by_id("host").gain_db == round(-16.0 - -26.0, 2)
    assert proj.track_by_id("guest").gain_db == round(-16.0 - -23.0, 2)
    assert len(proj.editorial.edit_log) == 2
    assert proj.model_dump(mode="json", exclude={"editorial": {"edit_log"}}) == fresh.model_dump(
        mode="json", exclude={"editorial": {"edit_log"}}
    )


def _project_copy_of(proj: EpisodeProject) -> EpisodeProject:
    copy = proj.model_copy(deep=True)
    for track in copy.tracks:
        track.balance_basis = None
        track.gain_db = 0.0
    return copy


def test_hand_edited_gain_is_overwritten_like_a_full_run(proj):
    _run(proj)
    proj.track_by_id("host").gain_db = 7.5
    _, again = _run(proj)
    assert again.paths == []
    assert proj.track_by_id("host").gain_db == 6.0


@pytest.mark.parametrize(
    "change",
    ["chain", "suppress_word", "word_timing", "media_mtime", "gating_constant", "ffmpeg_build"],
)
def test_every_changed_measurement_input_remeasures_only_that_track(proj, change, monkeypatch):
    _run(proj)
    host = proj.track_by_id("host")
    if change == "chain":
        proj.processing_chains = [
            ProcessingChain(
                track_id="host",
                effects=[ProcessingEffect(effect="highpass", params={"frequency": 80})],
            )
        ]
        expect = ["host"]
    elif change == "suppress_word":
        proj.transcript_for_track("host").words[2].suppressed = True
        expect = ["host"]
    elif change == "word_timing":
        proj.transcript_for_track("host").words[2].end += 0.02
        expect = ["host"]
    elif change == "media_mtime":
        path = Path(proj.workspace_path()) / host.media.path
        os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 5_000_000))
        expect = ["host"]
    elif change == "gating_constant":
        monkeypatch.setattr(loudness, "REL_GATE_LU", 8.0)
        expect = ["host", "guest"]
    else:
        _switch_ffmpeg_build(monkeypatch)
        expect = ["host", "guest"]
    _, again = _run(proj)
    assert again.paths == expect


def _other_ffmpeg_pair(pair):
    from dataclasses import replace

    newer = replace(pair, version=(pair.version[0], pair.version[1], pair.version[2] + 1))
    return lambda *_a, **_k: newer


def _switch_ffmpeg_build(monkeypatch) -> None:
    """Make the resolver report another FFmpeg build, wherever the engine imported it."""
    other = _other_ffmpeg_pair(binaries.resolve_ffmpeg_pair())
    monkeypatch.setattr(binaries, "resolve_ffmpeg_pair", other)
    monkeypatch.setattr(balance_mod, "resolve_ffmpeg_pair", other, raising=False)


def test_unmeasured_track_is_skipped_every_time_and_keeps_its_gain(proj):
    proj.track_by_id("guest").gain_db = 1.25
    levels = {"host": -26.0}

    class _Silent(_Measure):
        def __call__(self, path, af=None):
            if Path(path).stem == "guest":
                self.paths.append("guest")
                return []
            return super().__call__(path, af)

    for _ in range(2):
        measure = _Silent(levels)
        with patch.object(FFmpegEngine, "measure_loudness_blocks", measure):
            summary = steps.balance_tracks(proj, _defaults())
        assert "not measured, gain kept: guest" in summary
        assert proj.track_by_id("guest").gain_db == 1.25
        assert proj.track_by_id("guest").balance_basis is None
        assert "guest" in measure.paths  # never reused: it has no stored measurement


def test_cancel_after_a_reused_track_changes_nothing(proj):
    _run(proj, target=-20.0)
    before = _state(proj)
    proj.transcript_for_track("guest").words[1].suppressed = True  # guest must re-measure
    before = _state(proj)

    def cancel(_self, _path, af=None):
        raise CancelledProgress()

    with patch.object(FFmpegEngine, "measure_loudness_blocks", cancel):
        with pytest.raises(CancelledProgress):
            steps.balance_tracks(proj, _defaults(-16.0))  # host reuses and would change gain
    assert _state(proj) == before


def test_basis_that_is_not_finite_is_not_reused(proj):
    _run(proj)
    proj.track_by_id("host").balance_basis.measured_lufs = float("nan")
    _, again = _run(proj)
    assert again.paths == ["host"]
    assert proj.track_by_id("host").balance_basis.measured_lufs == -26.0


def test_digest_ignores_gain_fader_and_mute(proj):
    base = balance_mod.balance_basis_digest(proj, "host")
    track = proj.track_by_id("host")
    track.gain_db, track.fader_db, track.muted = 4.0, 3.0, True
    assert balance_mod.balance_basis_digest(proj, "host") == base  # not measurement inputs


@pytest.mark.parametrize(
    ("name", "value"),
    [("ABS_GATE_LUFS", -60.0), ("REL_GATE_LU", 8.0), ("BLOCK_SEC", 0.5), ("MIN_SPEECH_BLOCKS", 10)],
)
def test_digest_moves_with_each_gating_constant(proj, monkeypatch, name, value):
    base = balance_mod.balance_basis_digest(proj, "host")
    monkeypatch.setattr(loudness, name, value)
    assert balance_mod.balance_basis_digest(proj, "host") != base


def test_digest_moves_with_ffmpeg_build(proj, monkeypatch):
    base = balance_mod.balance_basis_digest(proj, "host")
    _switch_ffmpeg_build(monkeypatch)
    assert balance_mod.balance_basis_digest(proj, "host") != base


def test_digest_moves_with_the_rendered_filter_even_when_stored_effects_are_unchanged(
    proj, monkeypatch
):
    proj.processing_chains = [
        ProcessingChain(track_id="host", effects=[ProcessingEffect(effect="afftdn")])
    ]
    base = balance_mod.balance_basis_digest(proj, "host")
    monkeypatch.setattr(balance_mod, "track_filter_af", lambda _chain: "afftdn=nr=3")
    assert balance_mod.balance_basis_digest(proj, "host") != base


_UNRENDERABLE = {
    "arnndn_without_model": ProcessingEffect(effect="arnndn"),
    "invalid_param": ProcessingEffect(effect="highpass", params={"frequency": 0}),
}


@pytest.fixture
def unrenderable_chain(proj, request, monkeypatch, tmp_path):
    monkeypatch.setenv("PODCAST_MCP_RNNOISE_MODEL", str(tmp_path / "absent.rnnn"))
    _run(proj)
    proj.processing_chains = [
        ProcessingChain(track_id="host", effects=[_UNRENDERABLE[request.param]])
    ]
    return proj


@pytest.mark.parametrize("unrenderable_chain", list(_UNRENDERABLE), indirect=True)
def test_readers_report_stale_for_a_chain_that_cannot_render(unrenderable_chain):
    proj = unrenderable_chain
    assert balance_mod.balance_basis_digest(proj, "host") == balance_mod.UNRENDERABLE_CHAIN
    assert balance_mod.balance_status(proj, proj.track_by_id("host"))["stale"] is True
    report = render_status_report(proj, defaults=load_defaults())
    assert report["tracks"]["host"]["balance_stale"] is True
    assert report["tracks"]["guest"]["balance_stale"] is False


@pytest.mark.parametrize("unrenderable_chain", list(_UNRENDERABLE), indirect=True)
def test_check_loudness_reports_stale_for_a_chain_that_cannot_render(
    unrenderable_chain, minimal_project, sample_wav
):
    proj = unrenderable_chain
    premix = premix_path(proj)
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    report = AnalysisService(ProjectWorkspace.open(minimal_project)).check_loudness()
    assert report.balance["host"].stale is True
    assert report.balance["guest"].stale is False


@pytest.mark.parametrize("unrenderable_chain", list(_UNRENDERABLE), indirect=True)
def test_the_step_still_raises_for_a_chain_that_cannot_render(unrenderable_chain):
    with pytest.raises((ModelMissing, CodedValueError)):
        steps.balance_tracks(unrenderable_chain, _defaults())


def _model_chain(proj: EpisodeProject, model: Path, bypass: bool = False) -> None:
    proj.processing_chains = [
        ProcessingChain(
            track_id="host",
            effects=[
                ProcessingEffect(effect="arnndn", params={"model": str(model)}, bypass=bypass)
            ],
        )
    ]


def _rewrite_in_place(path: Path, data: bytes) -> None:
    """Replace the bytes of ``path`` at the same size, inode and mtime."""
    stat = path.stat()
    with path.open("r+b") as handle:
        handle.write(data)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert path.stat().st_mtime_ns == stat.st_mtime_ns


def test_digest_moves_when_an_arnndn_model_is_rewritten_in_place(proj, tmp_path):
    model = tmp_path / "model.rnnn"
    model.write_bytes(b"rnnoise-nu model file version 1\n" + b"a" * 64)
    _model_chain(proj, model)
    base = balance_mod.balance_basis_digest(proj, "host")
    _rewrite_in_place(model, b"rnnoise-nu model file version 1\n" + b"b" * 64)
    assert balance_mod.balance_basis_digest(proj, "host") != base


def test_digest_ignores_a_bypassed_arnndn_model(proj, tmp_path):
    model = tmp_path / "model.rnnn"
    model.write_bytes(b"rnnoise-nu model file version 1\n" + b"a" * 64)
    _model_chain(proj, model, bypass=True)
    base = balance_mod.balance_basis_digest(proj, "host")
    _rewrite_in_place(model, b"rnnoise-nu model file version 1\n" + b"b" * 64)
    assert balance_mod.balance_basis_digest(proj, "host") == base


def test_digest_moves_when_media_is_rewritten_in_place_with_mtime_restored(proj):
    base = balance_mod.balance_basis_digest(proj, "host")
    path = proj.workspace_path() / proj.track_by_id("host").media.path
    original = path.read_bytes()
    _rewrite_in_place(path, original[:-8] + bytes(8))
    assert path.read_bytes() != original
    assert balance_mod.balance_basis_digest(proj, "host") != base


def test_digest_moves_when_the_ffmpeg_binary_is_rewritten_with_mtime_restored(
    proj, tmp_path, monkeypatch
):
    from dataclasses import replace

    binary = tmp_path / "ffmpeg"
    binary.write_bytes(b"a" * 64)
    pair = replace(binaries.resolve_ffmpeg_pair(), ffmpeg=str(binary))
    monkeypatch.setattr(balance_mod, "resolve_ffmpeg_pair", lambda *_a, **_k: pair)
    base = balance_mod.balance_basis_digest(proj, "host")
    _rewrite_in_place(binary, b"b" * 64)
    assert balance_mod.balance_basis_digest(proj, "host") != base


def test_digest_moves_when_the_default_rnnoise_model_is_rewritten_in_place(
    proj, tmp_path, monkeypatch
):
    model = tmp_path / "default.rnnn"
    model.write_bytes(b"rnnoise-nu model file version 1\n" + b"a" * 64)
    monkeypatch.setenv("PODCAST_MCP_RNNOISE_MODEL", str(model))
    proj.processing_chains = [
        ProcessingChain(track_id="host", effects=[ProcessingEffect(effect="arnndn", params={})])
    ]
    base = balance_mod.balance_basis_digest(proj, "host")
    assert base != balance_mod.UNRENDERABLE_CHAIN
    _rewrite_in_place(model, b"rnnoise-nu model file version 1\n" + b"b" * 64)
    assert balance_mod.balance_basis_digest(proj, "host") != base


def test_digest_moves_with_the_in_process_ffmpeg_identity(proj, monkeypatch):
    from dataclasses import replace

    pair = replace(binaries.resolve_ffmpeg_pair(), source=binaries.IN_PROCESS_SOURCE)
    monkeypatch.setattr(balance_mod, "resolve_ffmpeg_pair", lambda *_a, **_k: pair)
    monkeypatch.setattr(balance_mod, "in_process_identity", lambda: ((1, 2, 3), "build-a"))
    base = balance_mod.balance_basis_digest(proj, "host")
    assert balance_mod._measurement_identity()["ffmpeg"] == [(1, 2, 3), "build-a"]
    monkeypatch.setattr(balance_mod, "in_process_identity", lambda: ((1, 2, 3), "build-b"))
    assert balance_mod.balance_basis_digest(proj, "host") != base


def test_digest_still_computes_when_no_ffmpeg_pair_resolves(proj, monkeypatch):
    with_ffmpeg = balance_mod.balance_basis_digest(proj, "host")

    def _unresolved(*_a, **_k):
        raise binaries.FFmpegPairResolutionError("no FFmpeg")

    monkeypatch.setattr(balance_mod, "resolve_ffmpeg_pair", _unresolved)
    assert balance_mod._measurement_identity()["ffmpeg"] is None
    without = balance_mod.balance_basis_digest(proj, "host")
    assert without is not None
    assert without != with_ffmpeg


def test_balance_tracks_measures_uncached_tracks_in_parallel_preserving_order(proj):
    ws_raw = proj.workspace_path() / "raw"
    (ws_raw / "guest2.wav").write_bytes((ws_raw / "guest.wav").read_bytes())
    proj.tracks.append(
        Track(
            id="guest2",
            label="guest2",
            role=TrackRole.DIALOGUE,
            speaker="guest2",
            media=MediaAsset(path="raw/guest2.wav"),
        )
    )
    proj.transcript_data.per_track.append(
        Transcript(
            track_id="guest2",
            words=[
                TranscriptWord(text=f"w{i}", start=1.0 * i, end=1.0 * i + 0.08) for i in range(15)
            ],
        )
    )
    ensure_dialogue_clips(proj)

    first = _Measure({"host": -24.0, "guest": -18.0, "guest2": -22.0})
    with patch.object(FFmpegEngine, "measure_loudness_blocks", side_effect=first):
        steps.balance_tracks(proj, _defaults(-20.0))

    # Invalidate host and guest2 via processing chains while keeping guest cached.
    proj.processing_chains = [
        ProcessingChain(
            track_id=tid, effects=[ProcessingEffect(effect="highpass", params={"frequency": 80})]
        )
        for tid in ("host", "guest2")
    ]
    barrier = threading.Barrier(2, timeout=2.0)
    seen: list[str] = []
    lock = threading.Lock()
    levels = {"host": -26.0, "guest": -18.0, "guest2": -21.0}

    def concurrent_measure(path, af=None):
        stem = Path(path).stem
        barrier.wait()
        with lock:
            seen.append(stem)
        return _blocks(levels[stem])

    with patch.object(FFmpegEngine, "measure_loudness_blocks", side_effect=concurrent_measure):
        summary = steps.balance_tracks(proj, _defaults(-20.0))

    assert sorted(seen) == ["guest2", "host"]
    assert "3 tracks gain-staged" in summary
    assert summary.index("host ") < summary.index("guest ") < summary.index("guest2 ")
    assert proj.track_by_id("host").gain_db == pytest.approx(6.0)
    assert proj.track_by_id("guest").gain_db == pytest.approx(-2.0)
    assert proj.track_by_id("guest2").gain_db == pytest.approx(1.0)
