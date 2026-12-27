"""The shared geometry constants in contracts/*.json are the numbers the server edits with."""

from __future__ import annotations

import json
import re
from pathlib import Path

from podcast_mcp.config.defaults import DEFAULT_MICRO_FADE_MS
from podcast_mcp.edits import ripple
from podcast_mcp.engines import clips_ops, ranges
from podcast_mcp.models import FADER_MAX_DB, FADER_MIN_DB, JOIN_FADE_LIMIT_MAX_MS, clip_timing
from podcast_mcp.services.record.state import MAX_KEEPER_SEGMENTS

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT / "contracts"


def _constants(name: str) -> dict[str, float]:
    return json.loads((CONTRACTS / name).read_text(encoding="utf-8"))["constants"]


def test_trim_edge_constants() -> None:
    assert _constants("trim-edge-limits.json") == {"min_clip_span_sec": 0.05, "time_eps_sec": 1e-9}
    assert clips_ops._MIN_CLIP_SPAN_SEC == 0.05
    assert ranges.SPAN_EPS_S == 1e-9


def test_audio_fader_constants() -> None:
    assert _constants("audio-limits.json") == {"fader_min_db": -60, "fader_max_db": 12}
    assert FADER_MIN_DB == -60.0
    assert FADER_MAX_DB == 12.0


def test_join_gap_tolerance_constant() -> None:
    assert _constants("join-length-limits.json") == {
        "join_gap_tolerance_sec": 0.05,
        "split_micro_fade_ms": 10,
        "join_fade_limit_max_ms": 200,
    }
    assert clips_ops.JOIN_GAP_TOLERANCE_SEC == 0.05
    assert DEFAULT_MICRO_FADE_MS == 10
    assert JOIN_FADE_LIMIT_MAX_MS == 200


def test_keeper_limits_constants() -> None:
    assert _constants("keeper-limits.json") == {
        "max_keeper_takes": 1000,
        "max_keeper_segments": 1000,
    }
    assert MAX_KEEPER_SEGMENTS == 1000


def test_ripple_edge_epsilon_constant() -> None:
    assert _constants("ripple-scope.json") == {"edge_eps_sec": 1e-3}
    assert ripple._EDGE_EPS_SEC == 1e-3


def test_roll_step_gap_constant() -> None:
    assert _constants("roll-join-limits.json") == {"min_step_gap_sec": 1e-6}
    assert clip_timing.MIN_STEP_GAP_SEC == 1e-6


def test_gui_constants_are_the_server_constants() -> None:
    ts = (ROOT / "gui/web/src/types/limits.generated.ts").read_text(encoding="utf-8")
    generated = {
        name: float(value) for name, value in re.findall(r"export const (\w+) = ([\d.e-]+);", ts)
    }
    assert generated == {
        "FADER_MIN_DB": FADER_MIN_DB,
        "FADER_MAX_DB": FADER_MAX_DB,
        "MIN_EDGE_SPAN_SEC": clips_ops._MIN_CLIP_SPAN_SEC,
        "TIME_EPS_SEC": ranges.SPAN_EPS_S,
        "JOIN_GAP_TOLERANCE_SEC": clips_ops.JOIN_GAP_TOLERANCE_SEC,
        "SPLIT_MICRO_FADE_MS": DEFAULT_MICRO_FADE_MS,
        "JOIN_FADE_LIMIT_MAX_MS": JOIN_FADE_LIMIT_MAX_MS,
        "MAX_KEEPER_TAKES": _constants("keeper-limits.json")["max_keeper_takes"],
        "MAX_KEEPER_SEGMENTS": MAX_KEEPER_SEGMENTS,
        "RIPPLE_EDGE_EPS_SEC": ripple._EDGE_EPS_SEC,
        "MIN_STEP_GAP_SEC": clip_timing.MIN_STEP_GAP_SEC,
        "PLAN_SEMANTICS_REV": _constants("video-plan.json")["plan_semantics_rev"],
        "PLAN_TICK_HZ": _constants("video-plan.json")["tick_hz"],
    }
    assert 'export const PLAN_FORMAT = "sharecut.video-plan";' in ts
