"""The de-bleed audio from just before room-tone replacement: what Stages 1 and 2 leave behind."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from podcast_mcp.engines.debleed_envelope import PairBleedCoupling
from podcast_mcp.engines.debleed_hybrid import HybridRegime
from podcast_mcp.engines.debleed_samples import MutableSamples

Pair = tuple[str, str]


@dataclass(frozen=True)
class HybridStage:
    """Everything room tone and the writer take from Stages 1 and 2."""

    tracks: Mapping[str, MutableSamples]  # float32, full timeline, every live track
    couplings: Mapping[Pair, PairBleedCoupling]
    stage2_regime: HybridRegime
