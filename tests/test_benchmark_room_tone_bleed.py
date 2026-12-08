from __future__ import annotations

from typing import Any

from script_loader import load_script

bench = load_script("benchmark_room_tone_bleed")


def _rule(report: dict[str, Any], length: str, kind: str, rule: str) -> dict[str, float]:
    return report["windows"][length]["floors"][kind]["rules"][rule]


def test_the_check_catches_bleed_the_old_one_let_through_at_little_cost() -> None:
    report = bench.benchmark(lengths_sec=(1.0, 2.0), seeds=3)

    for length in ("1.0", "2.0"):
        for kind in bench.FLOOR_KINDS:
            cell = report["windows"][length]["floors"][kind]
            assert cell["bleed_windows"] > 100
            assert cell["clean_windows"] > 100
            engine, old = _rule(report, length, kind, "engine"), _rule(report, length, kind, "old")
            assert engine["bleed_rejected"] >= old["bleed_rejected"] + 0.2
            assert engine["clean_rejected"] <= old["clean_rejected"] + 0.1


def test_bleed_far_behind_the_peer_is_out_of_the_check_s_reach() -> None:
    near = bench.benchmark(lengths_sec=(0.5,), seeds=1)
    late = bench.benchmark(lengths_sec=(0.5,), seeds=1, lag_ms=40.0)

    def caught(report: dict[str, Any]) -> float:
        return _rule(report, "0.5", "steady", "engine")["bleed_rejected"]

    assert caught(late) < caught(near) / 2
