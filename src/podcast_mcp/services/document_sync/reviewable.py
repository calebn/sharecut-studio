"""The commands whose payload says whether an agent's edit waits for the host."""

from __future__ import annotations

REVIEW_WAIVED = "_review_waived"
REVIEWABLE_BY_DEFAULT: frozenset[str] = frozenset(
    {
        "StageTimeRangeCut",
        "StageTextMatchCut",
        "StageUtteranceCut",
        "StageWordsCut",
        "ApplyEditPlan",
        "ProposeChapter",
        "ProposeEnvelope",
        "ProposeDucking",
    }
)
