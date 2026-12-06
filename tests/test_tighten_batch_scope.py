"""Tighten's gather, analysis, apply, and coalesce share one batch scope (#2364).

Every candidate used to resolve the same paths, stat the same recordings and decode the
same files again. Working-copy apply and coalescing only mutate ``working.edit_decisions``
(never clips, tracks, or files on disk), so one :func:`~podcast_mcp.util.batch_scope.batch_scope`
covers the full propose run, for workers too, and closes on exit.
"""

from __future__ import annotations

import pytest

import benchmark_tighten as bench
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import propose_tighten_edits, transcript_cuts
from podcast_mcp.edits.tighten import prepare, propose
from podcast_mcp.util.batch_scope import scoped

_PROBE = ("test_tighten_batch_scope", "probe")


def _probe() -> object:
    """The scope's probe object; a new one on every call outside a scope."""
    return scoped(_PROBE, object)


@pytest.mark.parametrize("max_workers", [1, 4])
def test_gather_analysis_apply_and_coalesce_share_one_scope(tmp_path, monkeypatch, max_workers):
    project = bench._synthetic_filler_project(24, tmp_path)
    defaults = load_defaults()
    defaults.setdefault("performance", {})["max_workers"] = max_workers
    seen_by_candidates: list[object] = []
    seen_by_apply: list[object] = []
    seen_by_coalesce: list[object] = []

    original_prepare = prepare._prepare_candidate

    def prepare_candidate(*args, **kwargs):
        seen_by_candidates.append(_probe())
        return original_prepare(*args, **kwargs)

    original_apply = propose._apply_analyzed_cut

    def apply_analyzed_cut(*args, **kwargs):
        seen_by_apply.append(_probe())
        return original_apply(*args, **kwargs)

    original_coalesce = transcript_cuts.coalesce_edits

    def coalesce_edits(*args, **kwargs):
        seen_by_coalesce.append(_probe())
        return original_coalesce(*args, **kwargs)

    monkeypatch.setattr(prepare, "_prepare_candidate", prepare_candidate)
    monkeypatch.setattr(propose, "_apply_analyzed_cut", apply_analyzed_cut)
    monkeypatch.setattr(transcript_cuts, "coalesce_edits", coalesce_edits)

    proposal = propose_tighten_edits(project, defaults, replace_existing=True)

    assert proposal.decisions
    assert len(seen_by_candidates) > 1
    first = seen_by_candidates[0]
    assert all(seen is first for seen in seen_by_candidates)
    assert seen_by_apply
    assert all(seen is first for seen in seen_by_apply)
    assert seen_by_coalesce
    assert all(seen is first for seen in seen_by_coalesce)
    assert _probe() is not _probe()
