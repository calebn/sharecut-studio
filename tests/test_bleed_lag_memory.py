"""The lag fitter must not retain an offset table for every possible span."""

from __future__ import annotations

import json
import subprocess
import sys
from textwrap import dedent

WORKER = dedent(
    """
    import json
    import resource
    import sys

    import numpy as np

    from podcast_mcp.engines.bleed_lag_segments import FOLDS, _step_cost

    def peak_mib():
        unit = 2**20 if sys.platform == "darwin" else 2**10
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / unit

    blocks = 768
    sums = np.zeros((blocks, FOLDS, 1, 41, 7))
    sums[..., 0] = 100
    sums[..., 3:5] = 100
    sums[..., 6] = 100
    sums[: blocks // 2, ..., 18, 5] = 85
    sums[blocks // 2 :, ..., 22, 5] = 85
    largest = np.full(blocks, 10)
    before = peak_mib()
    penalty = _step_cost(sums, largest, 2)
    print(json.dumps({"penalty": penalty, "growth_mib": peak_mib() - before}))
    """
)


def test_cross_validation_keeps_span_memory_in_budget() -> None:
    result = subprocess.run(
        [sys.executable, "-c", WORKER],
        check=True,
        capture_output=True,
        text=True,
    )
    report = json.loads(result.stdout)
    assert report["penalty"] == 0.5
    # The old span table alone was about 92 MiB on this fixture.
    assert report["growth_mib"] < 64, report
