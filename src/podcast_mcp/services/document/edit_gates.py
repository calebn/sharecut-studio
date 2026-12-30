"""Lightweight domain gate errors re-exported through ``podcast_mcp.services.document``."""

from __future__ import annotations

from podcast_mcp.edits.range_target import RangeChangedError as RangeChangedError
from podcast_mcp.edits.transcript_refine_status import (
    TranscriptRefineRequiredError as TranscriptRefineRequiredError,
)
