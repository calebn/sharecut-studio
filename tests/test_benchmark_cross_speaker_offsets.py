from __future__ import annotations

from script_loader import load_script

bench = load_script("benchmark_cross_speaker_offsets")


def test_the_gate_takes_no_unrelated_lag_and_finds_more_bleed_than_the_old_floor() -> None:
    report = bench.benchmark(windows=(60.0,), trials=4, null_trials=6)

    for pauses in ("floor", "gated"):
        cell = report["windows"]["60"][pauses]
        assert cell["null"]["engine_takes_a_lag"] == 0.0, pauses
        for key, rates in cell["bleed"].items():
            assert rates["engine_wrong"] <= rates["old_wrong"], (pauses, key)
    floor = report["windows"]["60"]["floor"]
    for key, rates in floor["bleed"].items():
        assert rates["engine_right"] >= rates["old_right"], key
        if key.startswith("-20dB"):
            assert rates["engine_right"] >= 0.75, key
    quiet = [rates for key, rates in floor["bleed"].items() if key.startswith("-30dB")]
    assert all(rates["engine_right"] >= rates["old_right"] + 0.4 for rates in quiet)


def test_the_lab_s_same_room_pair_scores_highest_but_its_25_s_are_too_few_to_take() -> None:
    rows = {row["pair"]: row["engine"] for row in bench.lab_pairs()}

    best = max(rows, key=lambda pair: rows[pair]["z"])
    assert best == "lana_uh_cluster audra/caleb"
    assert abs(rows[best]["offset_sec"] + 0.157) < 0.01
    assert rows[best]["z"] >= bench.CROSS_SPEAKER_MIN_PEAK_Z
    assert not any(row["takes"] for row in rows.values())


def test_a_late_joiner_s_bleed_is_found_by_later_windows_and_unrelated_long_pairs_are_not() -> None:
    ref, other = bench._speech(bench.REFERENCE_TAKES), bench._speech(bench.OTHER_TAKES)

    late = bench.long_bleed_cell(ref, other, 1.25, trials=2, seed=1, gated=False)
    assert late["wrong"] == 0.0
    assert late["right_from_a_later_window"] == late["right"] >= 0.5
    null = bench.long_null_cell(ref, other, trials=2, seed=1, gated=False)
    assert null["engine_takes_a_lag"] == 0.0
