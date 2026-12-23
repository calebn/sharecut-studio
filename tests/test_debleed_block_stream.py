"""Blocks run as an ordered stream and fold into one result (#6590)."""

from __future__ import annotations

from collections.abc import Iterator

import numpy as np

from podcast_mcp.engines.debleed_envelope import Block, PairBleedCoupling
from podcast_mcp.engines.debleed_hybrid import (
    HybridBlockContext,
    HybridDebleedConfig,
    HybridDebleedResult,
    apply_hybrid_debleed,
)

SR = 8000
PAIR = ("a", "b")


def _coupling(peak_ncc: float, lag_ms: float) -> PairBleedCoupling:
    return PairBleedCoupling(*PAIR, lag_ms, peak_ncc, 10.0, True)


def test_fold_keeps_the_last_cancelling_regime_and_the_first_best_coupling() -> None:
    planned = [
        ("spectral_plus_residual_expander", _coupling(0.4, 1.0)),
        ("remote_lag_expander", _coupling(0.9, 2.0)),
        ("spectral_only", _coupling(0.9, 3.0)),
        ("spectral_only", _coupling(0.2, 4.0)),
    ]

    def scripted(_ctx: HybridBlockContext, blocks: Iterator[Block]):
        for i, block in enumerate(blocks):
            regime, coupling = planned[min(i, len(planned) - 1)]
            yield HybridDebleedResult(
                tracks=block, stage2_regime=regime, couplings={PAIR: coupling}, spectral_reports=()
            )

    rng = np.random.default_rng(0)
    tracks = {tid: rng.standard_normal(3 * SR).astype(np.float32) * 0.1 for tid in PAIR}
    got = apply_hybrid_debleed(
        tracks, SR, config=HybridDebleedConfig(block_sec=1.0), run_blocks=scripted
    )

    assert got.stage2_regime == "remote_lag_expander"
    assert got.couplings == {PAIR: _coupling(0.9, 2.0)}
    for tid in PAIR:
        np.testing.assert_allclose(got.tracks[tid], tracks[tid], rtol=1e-6)


def test_a_runner_may_read_ahead_of_what_it_yields() -> None:
    def read_all_first(_ctx: HybridBlockContext, blocks: Iterator[Block]):
        for block in list(blocks):
            yield HybridDebleedResult(
                tracks=block, stage2_regime="spectral_only", couplings={}, spectral_reports=()
            )

    ramp = {tid: np.linspace(-0.5, 0.5, 3 * SR, dtype=np.float32) for tid in PAIR}
    got = apply_hybrid_debleed(
        ramp, SR, config=HybridDebleedConfig(block_sec=1.0), run_blocks=read_all_first
    )
    for tid in PAIR:
        np.testing.assert_allclose(got.tracks[tid], ramp[tid], rtol=1e-6)
