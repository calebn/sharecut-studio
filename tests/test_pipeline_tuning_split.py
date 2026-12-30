"""Characterization tests for ``services/pipeline/tuning.py`` split from ``config.py``."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.effects.presets import resolve_presets
from podcast_mcp.services.pipeline import config as pc
from podcast_mcp.services.pipeline import tuning


def test_config_reexports_tuning_entrypoints() -> None:
    assert pc.suggest_pipeline_tuning is tuning.suggest_pipeline_tuning
    assert pc._measure_analyze_inputs is tuning._measure_analyze_inputs
    assert pc._dialogue_silence_fractions is tuning._dialogue_silence_fractions
    assert pc._track_silence_fraction is tuning._track_silence_fraction
    assert pc._track_evidence is tuning._track_evidence
    assert pc._reason is tuning._reason
    assert pc.ANALYZE_CANCELLED == tuning.ANALYZE_CANCELLED


def test_suggest_pipeline_tuning_combines_health_bleed_clipping_and_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from podcast_mcp.edits import split_align

    monkeypatch.setattr(
        split_align, "equal_duration_dialogue", lambda _p: (["host", "guest"], 12.5)
    )
    report: dict[str, Any] = {
        "tracks": [
            {
                "track_id": "host",
                "health": {
                    "hum": {"hum_detected": True, "dominant_frequency": 60.0},
                    "noise_floor_db": -35.0,
                    "voice_db": -22.0,
                    "peak_level_db": -0.1,
                    "flat_factor": 2.0,
                    "dynamic_range_db": 18.0,
                },
                "gate_analysis": {
                    "risk": "high",
                    "issues": [{"word": "hello"}, {"word": "world"}],
                },
                "high_bleed_warning": "High bleed detected",
                "bleed_ratio": 0.45,
                "bleed_count": 9,
            }
        ]
    }
    monkeypatch.setattr(
        pc,
        "_measure_analyze_inputs",
        lambda *_a, **_kw: (report, {"host": (Path("host.wav"), 0.9)}, {}),
    )
    base = copy.deepcopy(pc.load_defaults())
    base.setdefault("compression", {})["makeup_db"] = 4.0
    base.setdefault("transcribe", {}).setdefault("vad", {})["enabled"] = False

    result = pc.suggest_pipeline_tuning(object(), base_config=base)
    codes = [r["code"] for r in result["reasons"]]

    assert codes == [
        "hum",
        "noise_floor",
        "gate_overreach",
        "bleed",
        "clipping",
        "pre_aligned",
        "digital_silence",
    ]
    assert result["patches"]["compression"]["makeup_db"] == 0.0
    assert result["patches"]["transcribe"]["vad"]["enabled"] is True
    assert "noise_reduction" in result["patches"]["effects"]
    gate_thr = result["patches"]["effects"]["gate"][0]["params"]["threshold_db"]
    preset_thr = resolve_presets(base)["gate"][0]["params"]["threshold_db"]
    assert gate_thr == preset_thr - 6.0
