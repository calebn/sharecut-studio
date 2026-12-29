"""The alignment plan data model: methods, per-clip plans and the run result."""

from __future__ import annotations

import collections
from collections.abc import Sequence
from dataclasses import dataclass, field

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.align_notes import STEPS_NOT_CORRECTED, rate_kept_note
from podcast_mcp.engines import bleed_lag_segments, bleed_lag_session, bleed_latency
from podcast_mcp.models.clip_timing import ClipTiming

REFERENCE_METHOD = "reference"
BLEED_LAG_METHOD = "bleed_lag"
# The bleed solve put the lane within its deadband of where it already sits.
BLEED_LAG_KEPT_METHOD = "bleed_lag_kept"
# Keep their placement: hold/manual unless align.realign; kept on every run.
LOCKED_METHODS = frozenset({"hold", "manual", BLEED_LAG_KEPT_METHOD})
UNCONFIRMED_HOLD = "unconfirmed_hold"
# Line up could not tell where the clip belongs.
UNSURE_METHODS = frozenset({UNCONFIRMED_HOLD, "weak_hold"})


def guessed(method: str | None) -> bool:
    """Whether words or pauses alone placed a clip, or nothing did and it went to the start."""
    return method in UNSURE_METHODS | {"bleed", "bleed_near_identity"} or (method or "").startswith(
        "gaps"
    )


LARGE_MOVE_SEC = 1.0  # moves above this need waveform xcorr confirmation


def large_move_sec_from_defaults(defaults: EffectiveConfig) -> float:
    """``align.large_move_sec`` (moves above it are confirmed, gated and QC-checked).

    Only knobs read outside the scorer get an accessor; scorer-only knobs are read
    inline at the top of :func:`plan_conversation_alignment`.
    """
    cfg = defaults.get("align") or {}
    return float(cfg.get("large_move_sec", LARGE_MOVE_SEC))


@dataclass
class ClipAlignPlan:
    track_id: str
    clip_id: str
    offset_sec: float
    method: str
    detail: str | None = None
    gap_offset_sec: float | None = None
    bleed_offset_sec: float | None = None
    same_length_prior: bool = False
    candidate_offset_sec: float | None = None
    acoustic_confirmed: bool | None = None
    skipped_reason: str | None = None
    proposal: str | None = None  # why candidate_offset_sec is proposed, not applied
    room_offset_sec: float | None = None  # where the record room put the clip
    timing: ClipTiming | None = None

    @property
    def move_sec(self) -> float:
        """How far the plan moves the clip: a room recording starts from where the room put it."""
        return self.offset_sec - (self.room_offset_sec or 0.0)


_LIST_PREVIEW_LIMIT = 6


def _list_preview(items: Sequence[str], limit: int = _LIST_PREVIEW_LIMIT) -> str:
    """Comma-join the first ``limit`` items, then ``, +N more`` for the rest."""
    listed = ", ".join(items[:limit])
    if len(items) > limit:
        listed += f", +{len(items) - limit} more"
    return listed


@dataclass
class AlignResult:
    plans: list[ClipAlignPlan] = field(default_factory=list)
    reference_track_id: str | None = None
    skipped_reason: str | None = None
    large_move_sec: float = LARGE_MOVE_SEC
    latency: bleed_latency.LatencySolution | None = None
    lag_segments: dict[str, bleed_lag_segments.LagSteps] = field(default_factory=dict)
    reference_note: str | None = None
    steps_note: str | None = None
    lane_clock: bleed_lag_session.SessionClock | None = None
    drift_note: str | None = None
    lane_rates: dict[str, float] = field(default_factory=dict)
    _retained_timed_clips: frozenset[tuple[str, str]] = field(
        default_factory=frozenset, init=False, repr=False, compare=False
    )

    def summary(self) -> str:
        if self.skipped_reason:
            return self.skipped_reason
        reportable = [
            p
            for p in self.plans
            if p.method not in LOCKED_METHODS and abs(p.move_sec) > 1e-3 and not p.skipped_reason
        ]
        moved: list[ClipAlignPlan] = []
        retained: list[str] = []
        for plan in reportable:
            if (plan.track_id, plan.clip_id) in self._retained_timed_clips:
                retained.append(f"{plan.track_id}/{plan.clip_id}")
            else:
                moved.append(plan)
        if not moved:
            placement = "no moves applied" if retained else "all near identity"
            base = f"{len(self.plans)} clips; {placement} (ref={self.reference_track_id})"
        else:
            parts = [f"{p.track_id}:{p.move_sec:+.2f}s/{p.method}" for p in moved]
            listed = _list_preview(parts)
            base = f"{len(moved)} moved ({listed}); ref={self.reference_track_id}"
        notes: list[str] = [self.drift_note] if self.drift_note else []
        if retained:
            notes.append(f"kept existing timing for {_list_preview(retained)}")
        locked = sorted({p.track_id for p in self.plans if p.method in ("hold", "manual")})
        if locked:
            notes.append(
                f"locked {', '.join(locked)} (same length / manifest / room clock; align.realign to re-align)"
            )
        kept = sorted({p.track_id for p in self.plans if p.method == BLEED_LAG_KEPT_METHOD})
        if kept:
            notes.append(f"kept {', '.join(kept)} (bleed lag inside the deadband; not moved)")
        held = [p for p in self.plans if p.method == UNCONFIRMED_HOLD]
        if held:
            notes.append(
                "held unconfirmed "
                + _list_preview(
                    [f"{p.track_id}:{(p.candidate_offset_sec or 0.0):+.2f}s" for p in held]
                )
            )
        notes.extend(
            f"{track_id}: {_steps_note(steps)}" for track_id, steps in self.lag_segments.items()
        )
        uncorrected = sorted(
            {p.track_id for p in self.plans if STEPS_NOT_CORRECTED in (p.detail or "")}
        )
        if uncorrected:
            notes.append(
                f"{', '.join(uncorrected)}: latency steps not corrected on a drifting lane "
                "(A/B the voice after pauses)"
            )
        if self.reference_note:
            notes.append(self.reference_note)
        if self.steps_note:
            notes.append(self.steps_note)
        notes.extend(
            f"{p.track_id}: bleed lag {p.candidate_offset_sec - (p.room_offset_sec or 0.0):+.2f}s proposed "
            f"({p.proposal})"
            for p in self.plans
            if p.proposal and p.candidate_offset_sec is not None
        )
        flagged: dict[str, list[str]] = collections.defaultdict(list)
        for t in self.latency.tracks if self.latency else ():
            if t.decision == "flag" and t.track_id != self.reference_track_id:
                flagged[t.note()].append(t.track_id)
        for label, ids in flagged.items():
            rated = [i for i in ids if i in self.lane_rates]
            plain = [i for i in ids if i not in self.lane_rates]
            parts = [f"{', '.join(plain)} (left in place)"] if plain else []
            parts += [rate_kept_note(rated, self.lane_rates)] if rated else []
            notes.append(f"bleed lag {label}: {', '.join(parts)}")
        skipped_reason_by_track: dict[str, str] = {}
        for p in self.plans:
            if p.skipped_reason and p.track_id not in skipped_reason_by_track:
                skipped_reason_by_track[p.track_id] = p.skipped_reason
        for track_id in sorted(skipped_reason_by_track):
            notes.append(f"skipped {track_id} ({skipped_reason_by_track[track_id]})")
        return base if not notes else f"{base}; {'; '.join(notes)}"


def _steps_note(steps: bleed_lag_segments.LagSteps) -> str:
    latencies = [-segment.shift_sec * 1000 for segment in steps.segments]
    return (
        f"bleed lag steps at {len(steps.segments) - 1} silences "
        f"({min(latencies):.0f}-{max(latencies):.0f} ms; step cost {steps.step_cost:g} nats)"
    )
