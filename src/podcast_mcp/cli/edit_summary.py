from __future__ import annotations

import json
from typing import Any


def ripple_delete_summary(result: dict[str, Any]) -> str:
    """One-line verdict for a ripple-delete result (``--json`` has the rest).

    ``ripple-delete`` otherwise prints ~200 lines of per-detector JSON with no
    verdict up front, so an agent has to pull `verdict` / `risk` /
    `timeline_duration_sec` out by hand.
    """
    bits: list[str] = []
    duration = result.get("timeline_duration_sec")
    if duration is not None:
        bits.append(f"timeline now {duration:.2f}s")
    tracks = result.get("affected_tracks")
    if tracks:
        bits.append(f"{len(tracks)} track(s)")
    join_quality = result.get("join_quality")
    if isinstance(join_quality, dict) and join_quality.get("verdict") is not None:
        risk = join_quality.get("risk")
        verdict_bit = f"join {join_quality['verdict']}"
        if risk is not None:
            verdict_bit += f" (risk {risk})"
        bits.append(verdict_bit)
    summary = "Ripple-deleted: " + ", ".join(bits) + "." if bits else "Ripple-deleted."
    titles = result.get("dropped_chapter_titles")
    if titles:
        names = ", ".join(
            json.dumps(title, ensure_ascii=False) if title.strip() else "A chapter"
            for title in titles
        )
        summary += f" Removed {'chapter' if len(titles) == 1 else 'chapters'}: {names}."
    return summary
