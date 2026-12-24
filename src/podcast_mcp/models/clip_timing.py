"""Per-clip timing map: steps and a clock-drift rate over source time (#2857, #5589, #1089).

A step is a discontinuity of the clip's source-to-timeline shift, placed in a quiet span.
``delta_sec > 0`` inserts a hole of that length at ``at``; ``delta_sec < 0`` skips source
``[at, at + |delta_sec|)``. Steps are in SOURCE seconds, so moving a clip never edits them.
``drift_ppm`` corrects a recorder whose clock ran at another rate: each source second plays
for ``1 + drift_ppm / 1e6`` timeline seconds (a varispeed, so pitch moves by the same tiny
ratio). A skipped span is source time, so it removes its length times that scale.
The renderer plays a mapped clip as its pieces (``engines/timed_pieces.py``); ``align_tracks``
sets it for a lane whose bleed latency steps or drifts (``edits/align_timing.py``, ``edits/align_drift.py``).
"""

from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import (
    BaseModel,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

MIN_STEP_GAP_SEC = 1e-6
# Most steps a render takes for one clip. FFmpeg 9.0.2 rendered 1500; the unsupported 6.1.1
# failed near 60. Past this a clip is split, not rendered.
MAX_TIMING_STEPS = 200
# Largest clock drift a map corrects. Consumer recorders drift 50-100 ppm; bleed_latency fits
# up to 300 ppm, and a file past 1000 ppm has the wrong sample rate, not drift.
MAX_DRIFT_PPM = 1000.0

# (source_a, source_b, timeline_a): source [a, b) plays from timeline_a, with no step inside it.
# It lasts ``(b - a) * scale`` timeline seconds (1 without drift).
VirtualPiece = tuple[float, float, float]


class QuietSpan(BaseModel):
    """``[start_s, end_s)`` in source seconds that the solver certified quiet."""

    start_s: float = Field(allow_inf_nan=False)
    end_s: float = Field(allow_inf_nan=False)


class TimingStep(BaseModel):
    at: float = Field(allow_inf_nan=False)
    delta_sec: float = Field(allow_inf_nan=False)
    quiet: QuietSpan | None = None

    @model_validator(mode="after")
    def _delta_and_quiet(self) -> TimingStep:
        if abs(self.delta_sec) < MIN_STEP_GAP_SEC:
            raise ValueError("delta_sec must be at least 1e-6 s in magnitude")
        if self.delta_sec < 0 and self.quiet is None:
            raise ValueError("a step that skips source needs the quiet span it skips inside")
        if self.quiet is not None:
            skip_end = self.at + max(0.0, -self.delta_sec)
            # `at` is half-open in the quiet span; the skipped span may end exactly at its end.
            if not self.quiet.start_s <= self.at < self.quiet.end_s:
                raise ValueError("a step must start inside its quiet span [start_s, end_s)")
            if skip_end > self.quiet.end_s + MIN_STEP_GAP_SEC:
                raise ValueError("a skipped span must end inside its quiet span")
        return self


def _without_zero_drift(
    timing: ClipTiming, handler: SerializerFunctionWrapHandler
) -> dict[str, Any]:
    data: dict[str, Any] = handler(timing)
    if timing.drift_ppm == 0:
        data.pop("drift_ppm", None)
    return data


class ClipTiming(BaseModel):
    kind: Literal["step"] = "step"
    steps: list[TimingStep]
    method: str = "bleed_lag"
    evidence: str | None = None
    drift_ppm: float = Field(default=0.0, ge=-MAX_DRIFT_PPM, le=MAX_DRIFT_PPM, allow_inf_nan=False)

    # A map without drift saves as it did before drift existed. Keep the callable free of a
    # return annotation so Pydantic preserves the schema (as Clip's serializer does).
    _omit_zero_drift = model_serializer(mode="wrap")(
        lambda self, handler: _without_zero_drift(self, handler)
    )

    @model_validator(mode="after")
    def _sorted_and_apart(self) -> ClipTiming:
        if not self.steps and self.drift_ppm == 0:
            raise ValueError("a timing map needs a step or a drift rate")
        for prev, cur in zip(self.steps, self.steps[1:], strict=False):
            if cur.at - prev.at < MIN_STEP_GAP_SEC:
                raise ValueError("steps must be sorted by `at` and more than 1e-6 s apart")
            if prev.at + max(0.0, -prev.delta_sec) > cur.at + MIN_STEP_GAP_SEC:
                raise ValueError("a skipped span must end before the next step")
        return self

    def validate_within(self, source_start: float, source_end: float) -> None:
        """Raise ValueError unless every step (and skipped span) lies strictly inside the clip's source range."""
        for step in self.steps:
            if not source_start < step.at < source_end:
                raise ValueError(f"step at {step.at} is outside ({source_start}, {source_end})")
            if step.at + max(0.0, -step.delta_sec) > source_end + MIN_STEP_GAP_SEC:
                raise ValueError(f"step at {step.at} skips past source_end {source_end}")

    @property
    def scale(self) -> float:
        """Timeline seconds one source second lasts."""
        return 1.0 + self.drift_ppm * 1e-6

    def sliced(self, source_a: float, source_b: float) -> ClipTiming | None:
        """The steps strictly inside ``(source_a, source_b)`` and the drift; None if neither.

        A step at a bound is not kept: its shift is already part of where the neighbouring
        clip sits on the timeline.
        """
        keep = [
            step
            for step in self.steps
            if source_a < step.at < source_b
            and step.at + max(0.0, -step.delta_sec) <= source_b + MIN_STEP_GAP_SEC
        ]
        return self.model_copy(update={"steps": keep}) if keep or self.drift_ppm else None

    def end_on_step(self, source_b: float) -> float:
        """``source_b``, or the step it only misses by rounding: a span up to a hole ends there."""
        return next((step.at for step in self.steps if abs(step.at - source_b) <= 1e-9), source_b)

    def drift_only(self) -> ClipTiming | None:
        """The map without its steps: what one step-free piece of the clip keeps."""
        return self.model_copy(update={"steps": []}) if self.drift_ppm else None

    def summary(self) -> str:
        """``"N corrections, largest X ms"`` (X the biggest step rounded half up, at least 1),
        then ``"clock drift P ppm"`` when the map has drift."""
        count = len(self.steps)
        parts = ["1 correction"] if count == 1 else []
        if count > 1:
            largest = max(abs(step.delta_sec) for step in self.steps)
            largest_ms = max(1, math.floor(largest * 1000 + 0.5))
            parts.append(f"{count} corrections, largest {largest_ms} ms")
        if self.drift_ppm:
            parts.append(f"clock drift {self.drift_ppm:+.0f} ppm")
        return ", ".join(parts)

    def row_payload(self, micro_fade_ms: int) -> dict[str, object]:
        """The step list a clip row carries: no quiet spans, no evidence; drift when set."""
        return {
            "steps": [{"at": step.at, "delta_sec": step.delta_sec} for step in self.steps],
            "method": self.method,
            "micro_fade_ms": micro_fade_ms,
            **({"drift_ppm": self.drift_ppm} if self.drift_ppm else {}),
        }

    def _step_timeline_delta(self, step: TimingStep) -> float:
        # A hole is timeline time; a skip removes source time, which plays scaled.
        return step.delta_sec if step.delta_sec > 0 else step.delta_sec * self.scale

    def timeline_end(self, at: float, src_a: float, src_b: float) -> float:
        """Where the clip ``[src_a, src_b)`` placed at timeline ``at`` ends."""
        steps = math.fsum(self._step_timeline_delta(step) for step in self.steps)
        return (at + (src_b - src_a) * self.scale) + steps

    def shift_change(self, source_a: float, source_b: float) -> float:
        """How much the source-to-timeline shift grows from ``source_a`` to ``source_b``.

        Steps with ``a < at <= b`` count; with ``b < a`` the sign flips.
        """
        if source_b < source_a:
            return -self.shift_change(source_b, source_a)
        steps = math.fsum(
            self._step_timeline_delta(step) for step in self.steps if source_a < step.at <= source_b
        )
        return (source_b - source_a) * (self.scale - 1.0) + steps

    def pieces(
        self, source_start: float, source_end: float, timeline_start: float
    ) -> list[VirtualPiece]:
        """Step-free pieces the clip plays as, in source order; empty pieces dropped."""
        out: list[VirtualPiece] = []
        cur, tl, scale = source_start, timeline_start, self.scale
        for step in self.steps:
            piece_end_tl = tl + (step.at - cur) * scale
            if step.at > cur:
                out.append((cur, step.at, tl))
            if step.delta_sec > 0:
                cur, tl = step.at, piece_end_tl + step.delta_sec
            else:
                cur, tl = step.at - step.delta_sec, piece_end_tl
        if source_end > cur:
            out.append((cur, source_end, tl))
        return out


def source_in_pieces(pieces: list[VirtualPiece], scale: float, source_s: float) -> float | None:
    """Timeline second of ``source_s`` in the piece that holds it; None outside every piece."""
    for src_a, src_b, tl_a in pieces:
        if src_a <= source_s < src_b:
            return tl_a + (source_s - src_a) * scale
    return None


def timeline_in_pieces(pieces: list[VirtualPiece], scale: float, timeline_s: float) -> float | None:
    """Source second playing at ``timeline_s``; None in a hole or outside every piece."""
    for src_a, src_b, tl_a in pieces:
        if tl_a <= timeline_s < tl_a + (src_b - src_a) * scale:
            return src_a + (timeline_s - tl_a) / scale
    return None
