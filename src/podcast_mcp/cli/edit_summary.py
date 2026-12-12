from __future__ import annotations

import json
from typing import Any

from podcast_mcp.edits.chapter_rules import chapter_title


def ripple_delete_summary(result: dict[str, Any]) -> str:
    """Human-readable verdict and chapter-loss receipt for a direct ripple deletion."""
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
            json.dumps(title, ensure_ascii=False) if chapter_title(title) else "A chapter"
            for title in titles
        )
        summary += f" Removed {'chapter' if len(titles) == 1 else 'chapters'}: {names}."
    return summary
