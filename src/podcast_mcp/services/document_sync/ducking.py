"""Document-sync ducking adapter; domain planning lives in ``edits/ducking.py``."""

from __future__ import annotations

from podcast_mcp.edits.ducking import (
    DuckingPlans as DuckingPlans,
)
from podcast_mcp.edits.ducking import (
    DuckingTrackPlan as DuckingTrackPlan,
)
from podcast_mcp.edits.ducking import (
    SegmentLibrary as SegmentLibrary,
)
from podcast_mcp.edits.ducking import (
    plan_ducking as plan_ducking,
)
from podcast_mcp.edits.ducking import (
    select_targets as select_targets,
)
from podcast_mcp.services.document_sync.errors import DocumentConflictError


def check_plan_token(plans: DuckingPlans, expected: str | None) -> None:
    if expected is not None and expected != plans.token:
        raise DocumentConflictError(
            "The project changed since this ducking was planned, so nothing was applied. "
            "Run a dry run again and apply the new plan."
        )
