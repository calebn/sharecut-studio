from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel, Field, ValidationError, field_validator

from podcast_mcp.models.timeline import ProxyManifestGeneration

logger = logging.getLogger(__name__)


class PipelineStepLog(BaseModel):
    step: str
    started_at: str
    finished_at: str | None = None
    status: str = "ok"
    message: str | None = None


class PipelineRun(BaseModel):
    id: str
    started_at: str
    steps: list[PipelineStepLog] = Field(default_factory=list)


class RenderArtifacts(BaseModel):
    premix: str | None = None
    mastered: str | None = None


class RenderInvalidation(BaseModel):
    """Cause journal: what dirtied stems since last fresh render (diagnostic)."""

    id: str
    track_ids: list[str] = Field(default_factory=list)
    timeline_start: float | None = None
    timeline_end: float | None = None
    reason: str = "other"
    at: str


class RenderSection(BaseModel):
    proxy_manifests: list[ProxyManifestGeneration] = Field(default_factory=list, max_length=2)
    last_completed_step: str | None = None
    pipeline_runs: list[PipelineRun] = Field(default_factory=list)
    artifacts: RenderArtifacts = Field(default_factory=RenderArtifacts)
    reconciliation_stale: bool = False
    last_reconciliation_hash: str | None = None
    invalidations: list[RenderInvalidation] = Field(default_factory=list)

    @field_validator("proxy_manifests", mode="before")
    @classmethod
    def _drop_unreadable_generations(cls, value: Any) -> Any:
        """Generations are a rebuildable cache, so one written by an older shape is dropped."""
        if not isinstance(value, list):
            return value
        kept = []
        for entry in value:
            try:
                ProxyManifestGeneration.model_validate(entry)
            except ValidationError as error:
                logger.warning(
                    "dropping unreadable proxy manifest generation (%d validation errors)",
                    error.error_count(),
                )
                continue
            kept.append(entry)
        return kept
