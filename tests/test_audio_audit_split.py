"""Characterization tests for the split ``audio_audit`` modules."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import audio_audit, audio_audit_audibility, audio_audit_cleanup
from podcast_mcp.engines.pcm_cache import TrackRmsCacheSet
from podcast_mcp.models import EpisodeProject


def test_audio_audit_facade_reexports_all_public_and_legacy_helpers() -> None:
    for symbol in audio_audit.__all__:
        assert hasattr(audio_audit, symbol)

    assert (
        audio_audit.compute_word_audibility_map
        is audio_audit_audibility.compute_word_audibility_map
    )
    assert audio_audit.list_bleed_words is audio_audit_audibility.list_bleed_words
    assert audio_audit.list_flagged_words is audio_audit_audibility.list_flagged_words
    assert audio_audit.list_low_audibility_words is audio_audit_audibility.list_low_audibility_words
    assert audio_audit._measure_word_audibility is audio_audit_audibility._measure_word_audibility
    assert audio_audit._classify_word_audibility is audio_audit_audibility._classify_word_audibility

    assert audio_audit.analyze_cleanup is audio_audit_cleanup.analyze_cleanup
    assert audio_audit.analyze_gate_overreach is audio_audit_cleanup.analyze_gate_overreach
    assert audio_audit.fade_ms_for_level_jump is audio_audit_cleanup.fade_ms_for_level_jump
    assert audio_audit.recommend_boundary_fades is audio_audit_cleanup.recommend_boundary_fades
    assert audio_audit._noise_gate_overreach is audio_audit_cleanup._noise_gate_overreach
    assert audio_audit._summarize_report is audio_audit_cleanup._summarize_report


def test_short_or_anomalous_row_preserves_sandwiched_and_isolated_zero_duration() -> None:
    words = [
        SimpleNamespace(text="hello", start=0.0, end=0.4, suppressed=False),
        SimpleNamespace(text="uh", start=0.5, end=0.5, suppressed=False),
        SimpleNamespace(text="world", start=0.6, end=1.0, suppressed=False),
        SimpleNamespace(text="glitch", start=1.5, end=1.5, suppressed=False),
    ]
    tr = SimpleNamespace(source_id="src-1", words=words)

    sandwiched = audio_audit_audibility._short_or_anomalous_row("t1", tr, 1, words[1], 10.0)
    isolated = audio_audit_audibility._short_or_anomalous_row("t1", tr, 3, words[3], 10.0)
    normal = audio_audit_audibility._short_or_anomalous_row("t1", tr, 0, words[0], 10.0)

    assert sandwiched is not None
    assert sandwiched["audibility_status"] == "deferred"
    assert sandwiched["reason"] == "sandwiched_zero_duration_word"

    assert isolated is not None
    assert isolated["audibility_status"] == "inaudible"
    assert isolated["reason"] == "zero_duration_word"

    assert normal is None


def test_analyze_cleanup_routes_through_facade_monkeypatches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = EpisodeProject.create(name="cleanup-facade", workspace_dir=str(tmp_path))
    monkeypatch.setattr(audio_audit, "build_track_rms_caches", lambda _p, **_kw: TrackRmsCacheSet())

    called: list[str] = []

    def fake_map(*_args: object, **_kwargs: object) -> list[dict[str, object]]:
        called.append("audibility_map")
        return []

    monkeypatch.setattr(audio_audit, "compute_word_audibility_map", fake_map)

    with monkeypatch.context():
        report = audio_audit.analyze_cleanup(project, defaults=load_defaults())

    assert report["tracks"] == []
    assert report["summary"] == "No dialogue tracks to analyze."
    assert called == ["audibility_map"]
