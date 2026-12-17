"""What a re-run or a first run says about a lane's latency steps and its kept clock rate (#5589)."""

from __future__ import annotations

from collections.abc import Iterable

from podcast_mcp.engines import bleed_latency

STEPS_NOT_CORRECTED = "its latency steps are not corrected on a drifting lane"


def rate_kept_note(lanes: list[str], rates: dict[str, float], *, named: bool = True) -> str:
    kept = " / ".join(f"{rates[i]:+.1f}" for i in lanes)
    who = f"{', '.join(lanes)} " if named else ""
    return (
        f"{who}(left in place; clock rate {kept} ppm kept: listen, and nudge only if it sounds off)"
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
