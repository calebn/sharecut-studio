from __future__ import annotations

import math
import random
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.edits.conversation_align import late_join_offset
from podcast_mcp.engines.transcript_align import (
    WordToken,
    _first_phrase_before,
    cross_speaker_offsets_from_transcripts,
    find_phrase_interval,
    load_transcripts,
    offset_from_anchor,
    offset_turn_taking_score,
)


def test_find_phrase_interval() -> None:
    words = [
        WordToken("how", 1.0, 1.2, 0.9),
        WordToken("is", 1.2, 1.4, 0.9),
        WordToken("today", 1.4, 1.8, 0.9),
        WordToken("going", 1.8, 2.1, 0.9),
    ]
    hit = find_phrase_interval(words, "today going")
    assert hit == (1.4, 2.1)


def test_offset_turn_taking_prefers_less_overlap() -> None:
    ref = [(0.0, 2.0), (4.0, 6.0)]
    src = [(3.0, 5.0), (7.0, 9.0)]
    result = offset_turn_taking_score(ref, src)
    assert result.offset_sec != 0.0
    assert result.overlap_sec <= result.overlap_at_zero_sec


def test_interval_duration_and_overlap_sweep() -> None:
    from podcast_mcp.engines.transcript_align import interval_duration, overlap_duration

    a = [(0.0, 2.0), (4.0, 6.0)]
    b = [(1.0, 5.0)]
    assert interval_duration(a) == 4.0
    assert overlap_duration(a, b) == 2.0


def test_canned_fixture_anchor_offset() -> None:
    words = load_transcripts(Path("tests/fixtures/canned_transcript_aligned.json"))
    results = cross_speaker_offsets_from_transcripts(
        [("reference", "reference"), ("guest", "guest")],
        words,
        anchors=[
            {
                "reference_speaker": "reference",
                "reference_contains": "my uncle",
                "source_speaker": "guest",
                "source_contains": "antonia pointed",
                "gap_sec": 1.0,
            }
        ],
    )
    guest = results["guest"]
    assert guest.method == "anchor"
    assert guest.offset_sec == pytest.approx(-4.7)


def test_find_phrase_interval_edge_cases():
    assert find_phrase_interval([], "hello") is None
    assert find_phrase_interval([WordToken("hi", 0, 0.5, 0.9)], "") is None
    words = [WordToken("hello", 1.0, 1.5, 0.2)]
    assert find_phrase_interval(words, "hello", min_confidence=0.5) is None
    single = [WordToken("world", 2.0, 2.4, 0.9)]
    assert find_phrase_interval(single, "world") == (2.0, 2.4)


def test_find_phrase_interval_normalizes_case_and_whitespace() -> None:
    words = [
        WordToken("Today", 1.4, 1.8, 0.9),
        WordToken("Going", 1.8, 2.1, 0.9),
    ]
    hit = find_phrase_interval(words, "  TODAY   going  ")
    assert hit == (1.4, 2.1)


def test_first_phrase_before_filters_by_time():
    words = [
        WordToken("early", 1.0, 1.2, 0.9),
        WordToken("late", 5.0, 5.2, 0.9),
    ]
    assert _first_phrase_before(words, "late", before_sec=2.0) is None
    assert _first_phrase_before(words, "early", before_sec=2.0) == (1.0, 1.2)


def test_offset_from_anchor_start_mode():
    ref = [WordToken("ref", 1.0, 2.0, 0.9)]
    src = [WordToken("src", 4.0, 5.0, 0.9)]
    result = offset_from_anchor(
        ref,
        src,
        reference_contains="ref",
        source_contains="src",
        align_to="start",
    )
    assert result is not None
    assert result.offset_sec == -3.0


def test_cross_speaker_offsets_turn_taking_fallback():
    words = {
        "host": [WordToken("hi", 0.0, 1.0, 0.9)],
        "guest": [WordToken("hey", 3.0, 4.0, 0.9)],
    }
    results = cross_speaker_offsets_from_transcripts(
        [("host", "host"), ("guest", "guest")],
        words,
    )
    assert results["host"].method == "reference"
    assert results["guest"].method == "turn_taking"


def test_cross_speaker_offsets_anchor_start_align():
    ref_words = [WordToken("open", 1.0, 1.5, 0.9)]
    guest_words = [WordToken("start", 3.0, 3.5, 0.9)]
    results = cross_speaker_offsets_from_transcripts(
        [("host", "host"), ("guest", "guest")],
        {"host": ref_words, "guest": guest_words},
        anchors=[
            {
                "reference_speaker": "host",
                "reference_contains": "open",
                "source_speaker": "guest",
                "source_contains": "start",
                "align_to": "start",
            }
        ],
    )
    assert results["guest"].method == "anchor"


def test_offset_turn_taking_empty_intervals():
    empty = offset_turn_taking_score([], [(0.0, 1.0)])
    assert empty.method == "turn_taking"
    assert empty.offset_sec == 0.0


def test_cross_speaker_offsets_empty_speakers():
    assert cross_speaker_offsets_from_transcripts([], {}) == {}


def test_offset_turn_taking_hierarchical_and_cancel() -> None:
    ref = [(0.0, 1.0), (10.0, 11.0)]
    src = [(5.0, 6.0), (15.0, 16.0)]
    result = offset_turn_taking_score(ref, src, max_offset_sec=200.0, step_sec=0.5)
    assert result.method == "turn_taking"
    with pytest.raises(RuntimeError, match="cancelled"):
        offset_turn_taking_score(ref, src, max_offset_sec=200.0, cancel_check=lambda: True)


def test_hierarchical_finds_eight_sec_peak_when_bound_not_multiple_of_eight() -> None:
    """Stage-1 must sample through 0 so +8.0 stays on an 8s grid.

    With max_offset=474.132 (not a multiple of 8), a sweep that starts at
    -max_offset never lands on +8.0 and can lock onto a distant local basin.
    """
    # Three source islands that only all sit in host silences at +8.0.
    # A lone silence near 148s is a weaker local basin for a misaligned grid.
    ref = [(0.0, 8.0), (12.0, 18.0), (22.0, 28.0), (32.0, 148.0), (152.0, 200.0)]
    src = [(0.0, 3.5), (10.0, 13.5), (20.0, 23.5)]
    # Force hierarchical: 474.132 / 0.5 > 240
    result = offset_turn_taking_score(ref, src, max_offset_sec=474.132, step_sec=0.5)
    assert result.method == "turn_taking"
    assert abs(result.offset_sec - 8.0) < 1.0, result.offset_sec
    assert abs(result.offset_sec - 148.0) > 20.0


def test_hierarchical_result_stays_within_max_offset() -> None:
    """Zoom stages may propose past the bound; clamped samples stay searchable."""
    ref = [(0.0, 1.0), (10.0, 11.0)]
    src = [(5.0, 6.0), (15.0, 16.0)]
    result = offset_turn_taking_score(ref, src, max_offset_sec=200.0, step_sec=0.5)
    assert result.method == "turn_taking"
    assert abs(result.offset_sec) <= 200.0 + 1e-6


def test_gap_offset_prior_and_cancel() -> None:
    from podcast_mcp.edits.conversation_align import gap_offset_coarse_fine

    ref = [(0.0, 2.0), (10.0, 12.0)]
    src = [(3.0, 5.0), (13.0, 15.0)]
    first = gap_offset_coarse_fine(
        ref,
        src,
        max_offset_sec=30.0,
        coarse_step=0.5,
        fine_step=0.1,
    )
    prior = gap_offset_coarse_fine(
        ref,
        src,
        max_offset_sec=30.0,
        coarse_step=0.5,
        fine_step=0.1,
        prior_offset=first.offset_sec,
        require_clear_over_prior=True,
    )
    assert prior.method == "gaps_prior"
    assert prior.offset_sec == first.offset_sec
    calls = {"n": 0}

    def cancel_after_coarse() -> bool:
        calls["n"] += 1
        # Linear coarse for max=20 / step=0.5 is ~81 samples; trip during fine refine.
        return calls["n"] > 90

    with pytest.raises(RuntimeError, match="cancelled"):
        gap_offset_coarse_fine(
            ref,
            src,
            max_offset_sec=20.0,
            coarse_step=0.5,
            fine_step=0.1,
            cancel_check=cancel_after_coarse,
        )


def test_turn_taking_score_at_matches_search_score() -> None:
    from podcast_mcp.engines.transcript_align import turn_taking_score_at

    ref = [(0.0, 2.0), (4.0, 6.0)]
    src = [(3.0, 5.0)]
    score, both = turn_taking_score_at(ref, src, 0.0)
    assert both > 0
    assert score == pytest.approx(turn_taking_score_at(ref, src, 0.0)[0])


_NAN = float("nan")


def _oracle(ref: list[Any], src: list[Any], offset_sec: float) -> tuple[float, float]:
    from podcast_mcp.engines.transcript_align import interval_duration, overlap_duration

    if not ref or not src:
        return 0.0, 0.0
    shifted = [(s + offset_sec, e + offset_sec) for s, e in src]
    both = overlap_duration(ref, shifted)
    solo = interval_duration(ref) + interval_duration(src) - 2 * both
    return solo - 2.0 * both - 0.2 * abs(offset_sec), both


def _fx(value: Any) -> Any:
    if isinstance(value, float):
        return value.hex()
    if isinstance(value, (tuple, list)):
        return [_fx(v) for v in value]
    return repr(value)


def _outcome(fn: Any, *args: Any) -> Any:
    try:
        return _fx(fn(*args))
    except Exception as ex:
        return ("EXC", type(ex).__name__, str(ex))


def _nudge(x: float, k: int) -> float:
    for _ in range(abs(k)):
        x = math.nextafter(x, math.inf if k > 0 else -math.inf)
    return x


def _gen_intervals(r: random.Random, n: int, mode: str) -> list[Any]:
    out: list[Any] = []
    t = (
        r.choice([0.0, -0.0, -5.0, 1e6, 3.7e9, 1e15, 2.0**52])
        if mode == "big"
        else r.uniform(-3, 3)
    )
    for _ in range(n):
        c = r.random()
        if c < 0.15:
            d = 0.0
        elif c < 0.25:
            d = -r.random()
        elif c < 0.3:
            d = float(r.randint(0, 3))
        else:
            d = r.random() * 3
        s = t
        if r.random() < 0.15 and out:
            s = out[-1][0]
        if r.random() < 0.15 and out:
            s = _nudge(out[-1][0], r.randint(-2, 2))
        if r.random() < 0.1 and out:
            s = out[-1][1]
        iv: Any = (s, s + d)
        if r.random() < 0.05:
            iv = (round(s), round(s + d))
        if r.random() < 0.05:
            iv = list(iv)
        out.append(iv)
        t = s + r.random() * 2 * (r.random() < 0.9) - (0.5 if r.random() < 0.1 else 0)
    if out and r.random() < 0.1:
        out.append(out[r.randrange(len(out))])
    if r.random() < 0.4:
        r.shuffle(out)
    elif r.random() < 0.2:
        out.reverse()
    if mode == "special" and out:
        k = r.randrange(len(out))
        s, e = out[k]
        out[k] = r.choice(
            [
                (math.inf, math.inf),
                (s, math.inf),
                (-math.inf, e),
                (_NAN, e),
                (s, _NAN),
                (1.7e308, 1.79e308),
            ]
        )
    return out


def _gen_offsets(r: random.Random, src: list[Any]) -> list[float]:
    offs = [
        0.0,
        -0.0,
        0.02,
        -0.02,
        0.5,
        -0.5,
        1.3,
        r.uniform(-50, 50),
        r.uniform(-1, 1),
        float(r.randint(-5, 5)),
        1e-300,
    ]
    if src:
        s = src[r.randrange(len(src))][0]
        if isinstance(s, float) and math.isfinite(s) and s != 0:
            u = math.ulp(s)
            offs += [
                u * 0.5,
                -u * 0.5,
                u * 1.5,
                3 * u,
                r.choice([2.0, 4.0, 8.0]) * abs(s),
                -s,
                -s + u,
            ]
    if r.random() < 0.05:
        offs.append(r.choice([math.inf, -math.inf, _NAN, 1e308]))
    return offs


def _gen_case(seed: int) -> tuple[list[Any], list[Any], list[float]]:
    r = random.Random(seed)
    mode = r.choice(["plain", "plain", "big", "special"])
    ref = _gen_intervals(r, r.choice([0, 1, 2, 5, 20, 60]), mode)
    src = _gen_intervals(r, r.choice([0, 1, 2, 5, 20, 60]), mode)
    return ref, src, _gen_offsets(r, src)


def test_turn_taking_golden_descent_merge() -> None:
    from podcast_mcp.engines.transcript_align import turn_taking_score_at

    ref = [(3.0, 5.0)]
    src = [(1.0000000000000002, 1.25), (1.0, 4.0)]
    assert turn_taking_score_at(ref, src, 2.0) == (-4.15, 2.25)


def test_turn_taking_golden_nested_reference() -> None:
    from podcast_mcp.engines.transcript_align import turn_taking_score_at

    ref = [(0, 10), (1, 2), (3, 4)]
    src = [(5, 6)]
    assert turn_taking_score_at(ref, src, 0) == (9.0, 1.0)


def test_turn_taking_golden_signed_zero_stable_order() -> None:
    from podcast_mcp.engines.transcript_align import turn_taking_score_at

    ref = [(0, 1)]
    src = [(-0.0, 0.5), (0.0, 0.25)]
    assert turn_taking_score_at(ref, src, 0) == (-1.25, 0.75)


def test_turn_taking_golden_nan_reference_end() -> None:
    from podcast_mcp.engines.transcript_align import turn_taking_score_at

    score, both = turn_taking_score_at([(0.0, _NAN)], [(0.5, 1.0)], 0.0)
    assert both == 0.0
    assert math.isnan(score)


def test_turn_taking_golden_nan_reference_start() -> None:
    from podcast_mcp.engines.transcript_align import turn_taking_score_at

    score, both = turn_taking_score_at([(_NAN, 1.0)], [(0.5, 2.0)], 0.0)
    assert both == 0.0
    assert math.isnan(score)


def test_turn_taking_golden_nan_source_start_uses_exact_path() -> None:
    from podcast_mcp.engines.transcript_align import turn_taking_score_at

    ref = [(6.576060903322037, 9.304847250963357)]
    src = [
        (6.780049757933492, 6.406580063330293),
        (6.780049757933493, 9.298145192478525),
        (4.736658361367651, 4.736658361367651),
        (_NAN, 6.044590069362998),
    ]
    score, both = turn_taking_score_at(ref, src, 1.3)
    assert both.hex() == (1.993326659070826).hex()
    assert math.isnan(score)


def test_turn_taking_scorer_matches_oracle_seeded() -> None:
    from podcast_mcp.engines.transcript_align import TurnTakingScorer, turn_taking_score_at

    for seed in range(300):
        ref, src, offsets = _gen_case(seed)
        reused = TurnTakingScorer(ref, src)
        for off in offsets:
            want = _outcome(_oracle, ref, src, off)
            fresh = _outcome(lambda r, s, o: TurnTakingScorer(r, s).score(o), ref, src, off)
            again = _outcome(reused.score, off)
            public = _outcome(turn_taking_score_at, ref, src, off)
            assert fresh == want, (seed, off)
            assert again == want, (seed, off)
            assert public == want, (seed, off)


def _late_join(ref: list[Any], src: list[Any]) -> Any:
    return late_join_offset(ref, src, max_offset_sec=20.0)


def test_late_join_offset_matches_oracle_scorer(monkeypatch: pytest.MonkeyPatch) -> None:
    from podcast_mcp.edits import conversation_align as ca

    class _OracleScorer:
        def __init__(self, reference: list[Any], source: list[Any]) -> None:
            self._ref = reference
            self._src = source

        def score(self, offset_sec: float) -> tuple[float, float]:
            return _oracle(self._ref, self._src, offset_sec)

    for seed in range(0, 300, 5):
        ref, src, _ = _gen_case(seed)

        real = _outcome(_late_join, ref, src)
        with monkeypatch.context() as m:
            m.setattr(ca, "TurnTakingScorer", _OracleScorer, raising=False)
            assert _outcome(_late_join, ref, src) == real, seed


_CC_REF = [(0.0, 1.0), (2.0, 3.5), (5.0, 6.0)]
_CC_SRC = [(1.2, 1.9), (3.6, 4.8), (6.1, 7.0)]


class _Counter:
    def __init__(self, cancel_on: int | None = None) -> None:
        self.calls = 0
        self.cancel_on = cancel_on

    def __call__(self) -> bool:
        self.calls += 1
        return self.cancel_on is not None and self.calls >= self.cancel_on


def test_cancel_call_counts_pinned() -> None:
    from podcast_mcp.edits.conversation_align import gap_offset_coarse_fine

    flat = _Counter()
    offset_turn_taking_score(_CC_REF, _CC_SRC, max_offset_sec=3.0, step_sec=0.5, cancel_check=flat)
    assert flat.calls == 14
    hier = _Counter()
    offset_turn_taking_score(
        _CC_REF, _CC_SRC, max_offset_sec=200.0, step_sec=0.5, cancel_check=hier
    )
    assert hier.calls == 86
    gap = _Counter()
    gap_offset_coarse_fine(
        _CC_REF,
        _CC_SRC,
        max_offset_sec=3.0,
        fine_window=0.1,
        fine_step=0.02,
        cancel_check=gap,
    )
    assert gap.calls == 25


@pytest.mark.parametrize("n", [14, 15])
def test_gap_offset_cancel_at_n_calls(n: int) -> None:
    from podcast_mcp.edits.conversation_align import gap_offset_coarse_fine

    counter = _Counter(cancel_on=n)
    with pytest.raises(RuntimeError, match="Pipeline cancelled"):
        gap_offset_coarse_fine(
            _CC_REF,
            _CC_SRC,
            max_offset_sec=3.0,
            fine_window=0.1,
            fine_step=0.02,
            cancel_check=counter,
        )
    assert counter.calls == n


def test_malformed_source_raises_where_it_always_did() -> None:
    from podcast_mcp.edits.conversation_align import gap_offset_coarse_fine

    ref = [(0.0, 1.0)]
    bad: list[Any] = [(0.5, 2.0), (5.0, 6.0, 7.0)]
    with pytest.raises(RuntimeError, match="Pipeline cancelled"):
        offset_turn_taking_score(ref, bad, cancel_check=lambda: True)
    with pytest.raises(RuntimeError, match="Pipeline cancelled"):
        gap_offset_coarse_fine(ref, bad, cancel_check=lambda: True)
    with pytest.raises(ValueError):
        offset_turn_taking_score(ref, bad, cancel_check=lambda: False)
    with pytest.raises(ValueError):
        gap_offset_coarse_fine(ref, bad, cancel_check=lambda: False)
