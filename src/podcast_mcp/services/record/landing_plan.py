"""The values one take land hands from phase to phase."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from podcast_mcp.services.record.landing_results import RoomToneAsk
from podcast_mcp.services.record.live_comments_results import LiveCommentRow
from podcast_mcp.services.record.recovery_results import LandConflictMode
from podcast_mcp.services.record.state import RecordSnapshot


@dataclass(frozen=True, kw_only=True)
class RecordedTakes:
    """What was recorded, and where each take that wasn't discarded would be without edits."""

    snap: RecordSnapshot
    offsets: Mapping[int, float]
    segments: list[dict[str, Any]]


@dataclass(frozen=True, kw_only=True)
class LandInputs(RecordedTakes):
    tombstoned: set[int]
    at_start: bool
    landed_before_planning: bool
    stored_origin_s: float | None
    end_origin_s: float | None
    anchor_s: float
    names: Mapping[str, str]
    roles: Mapping[str, str]


@dataclass(frozen=True)
class LandScope:
    pending: list[dict[str, Any]]
    pending_room_tone: list[dict[str, Any]]
    staged: bool
    closed: bool
    bypass_closed_staged: bool
    refuse_closed: bool


@dataclass(frozen=True)
class LandCopies:
    keepers: list[dict[str, Any]]
    room_tone: list[dict[str, Any]]
    asks: list[RoomToneAsk]
    drift_ms: float | None
    drift: list[dict[str, Any]]


@dataclass
class LandSkips:
    duplicates: list[dict[str, Any]] = field(default_factory=list)
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    raced_beds: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class PlacedMedia:
    clips: list[dict[str, Any]] = field(default_factory=list)
    staged: list[dict[str, Any]] = field(default_factory=list)
    accepted: list[dict[str, Any]] = field(default_factory=list)
    touched: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class LandWrite:
    inputs: LandInputs
    scope: LandScope
    copies: LandCopies
    comments: list[LiveCommentRow]
    conflict_mode: LandConflictMode
    align_fallback: bool
    workspace_dir: Path
    history_params: dict[str, Any]
    skips: LandSkips
