"""What a re-run or a first run says about a lane's latency steps and its kept clock rate (#5589)."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from podcast_mcp.engines import bleed_latency
from podcast_mcp.models import EpisodeProject

if TYPE_CHECKING:
    from podcast_mcp.edits.conversation_align import AlignResult

STEPS_NOT_CORRECTED = "its latency steps are not corrected on a drifting lane"


def rate_kept_note(lanes: list[str], rates: dict[str, float], *, named: bool = True) -> str:
    kept = " / ".join(f"{rates[i]:+.1f}" for i in lanes)
    who = f"{', '.join(lanes)} " if named else ""
    return (
        f"{who}(left in place; clock rate {kept} ppm kept: listen, and nudge only if it sounds off)"
    )


def uncorrected_drift_note(project: EpisodeProject, result: AlignResult) -> str | None:
    """Name the file whose clock drifts when this run wrote nothing that follows the drift.

    A rate or latency steps follow it. A drifting reference needs one on every other lane,
    any other drifting lane on its own.
    """
    found = bleed_latency.clock_drift_lane(result.latency) if result.latency else None
    if found is None:
        return None
    lane, trend_sec = found
    followed = set(result.lag_segments)
    followed |= {p.track_id for p in result.plans if p.timing and p.timing.drift_ppm}
    others = {p.track_id for p in result.plans} - {lane}
    needed = others if lane == result.reference_track_id else {lane}
    media = next(t for t in project.tracks if t.id == lane).media
    if needed <= followed or media is None:
        return None
    return (
        f"clock drift not corrected: {lane} ({Path(media.path).name}) drifts about "
        f"{trend_sec * 1000:.0f} ms against the other tracks, so voices can slide out of "
        "sync; run align again first, and if this note stays, listen at the start, middle and "
        "end, then split and nudge clips, or replace that file and align again"
    )


def uncorrected_steps_note(
    latency: bleed_latency.LatencySolution | None,
    reference_track_id: str | None,
    details: Iterable[str | None],
) -> str | None:
    """A note for stepped pairs no lane's plan reports: the reference steps, or two lanes do.

    A stepping reference stays put, so the lanes placed against it can sit up to its step off;
    when two lanes step the pair is named, never a lane that may not.
    """
    if latency is None or any(STEPS_NOT_CORRECTED in (d or "") for d in details):
        return None
    pairs = sorted(
        {"/".join(sorted((p.source_track_id, p.mic_track_id))) for p in latency.pairs if p.stepped}
    )
    stepping = [t.track_id for t in latency.tracks if t.stepped]
    advice = "(A/B the voices after pauses)"
    if stepping == [reference_track_id]:
        return f"{stepping[0]} is the reference and its latency steps are not corrected for the others {advice}"
    if pairs and not stepping:
        return f"latency steps in {', '.join(pairs)} are not corrected on a drifting lane {advice}"
    if latency.levelled:
        lanes = ", ".join(latency.levelled)
        return f"{lanes}: placed using a measured clock drift; latency jumps after pauses, theirs or the reference's, are not corrected (listen after pauses)"
    return None
