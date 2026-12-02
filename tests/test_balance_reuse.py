"""balance_tracks reuses a stored measurement only when its digest says nothing changed (#2890)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import balance as balance_mod
from podcast_mcp.engines.ffmpeg import FFmpegEngine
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
)
from podcast_mcp.pipeline import steps
from podcast_mcp.pipeline.helpers import ensure_dialogue_clips
from podcast_mcp.util import binaries, loudness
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
    assert _state(proj) == _state(fresh)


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
    monkeypatch.setattr(
        "podcast_mcp.engines.ffmpeg.render_filters.format_effect", lambda *_a: "afftdn=nr=3"
    )
    assert balance_mod.balance_basis_digest(proj, "host") != base
