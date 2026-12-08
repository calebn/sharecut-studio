"""Wire shapes of the de-bleed, handoff cut and transcript reconcile results (#1811)."""

from typing import Literal

from typing_extensions import TypedDict

from podcast_mcp.services.document.analysis_report_results import ReconciliationStatus
from podcast_mcp.services.document.inaudible_snap_results import SilenceIslandWire


class DebleedTrackOutcomeWire(TypedDict):
    track_id: str
    status: Literal["applied", "cached", "unchanged", "skipped"]
    reason: str | None
    reduction_db: float
    bleed_before_db: float | None
    bleed_after_db: float | None
    span_count: int


class DebleedTracksResult(TypedDict):
    applied_count: int
    cached_count: int
    unchanged_count: int
    skipped_count: int
    tracks: list[DebleedTrackOutcomeWire]


class SetTrackDebleedResult(TypedDict):
    track_id: str
    enabled: bool
    debleed_disabled: bool


class ReconcileWordRow(TypedDict):
    track_id: str
    source_id: str | None
    word_index: int
    text: str
    start: float
    end: float
    audibility_status: str


class ReconcileSuppressRow(ReconcileWordRow):
    dominant_track: str | None
    reason: str | None


class ReconcileReattributeRow(ReconcileSuppressRow):
    attributed_to_track: str


class _ReconcileFields(TypedDict):
    suppress: list[ReconcileSuppressRow]
    suppress_count: int
    unsuppress: list[ReconcileWordRow]
    unsuppress_count: int
    reattribute: list[ReconcileReattributeRow]
    reattribute_count: int
    status_updates: int
    reconciliation: ReconciliationStatus


class ReconcileTranscriptPreview(_ReconcileFields):
    applied: Literal[False]


class ReconcileTranscriptResult(_ReconcileFields):
    applied: bool


class SuggestHandoffCut(TypedDict):
    track_id: str | None
    track_ids: list[str]
    timebase: Literal["timeline"]
    keep_left_end: float
    keep_right_start: float
    islands: list[SilenceIslandWire]
    out_island: SilenceIslandWire | None
    in_island: SilenceIslandWire | None
    cut_start: float | None
    cut_end: float | None
    retained_air_after_left_sec: float | None
    retained_air_before_right_sec: float | None
    use_inaudible_opt: Literal[False]
    ok: bool
    warnings: list[str]
    hint: str
