"""What ``premix.hash`` says about the mix beside it."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.hashing import short_digest

_STEMS = "stems:"


@dataclass(frozen=True)
class PremixRecord:
    """The mix hash, the peak ceiling (dBTP), the headroom trim (dB) and the stems it played.

    Older files hold fewer lines, and an unmeasured mix has no trim; what is missing reads None.
    """

    mix_hash: str | None = None
    ceiling_db: float | None = None
    trim_db: float | None = None
    stems: str | None = None


def stems_digest(render_hashes: Mapping[str, str]) -> str:
    """One name for a set of stems, from each track's render hash."""
    return short_digest(json.dumps(dict(render_hashes), sort_keys=True, separators=(",", ":")))


def _number(parts: list[str], index: int) -> float | None:
    try:
        return float(parts[index])
    except (IndexError, ValueError):
        return None


def read_premix_record(path: Path) -> PremixRecord:
    try:
        parts = path.read_text(encoding="utf-8").split()
    except FileNotFoundError:
        return PremixRecord()
    stems = next((part.removeprefix(_STEMS) for part in parts if part.startswith(_STEMS)), None)
    values = [part for part in parts if not part.startswith(_STEMS)]
    return PremixRecord(
        values[0] if values else None, _number(values, 1), _number(values, 2), stems
    )


def write_premix_record(path: Path, record: PremixRecord) -> None:
    """Write the record in whole, so a reader never sees half of it."""
    values = (record.mix_hash, record.ceiling_db, record.trim_db)
    lines = [str(value) for value in values if value is not None]
    if record.stems is not None:
        lines.append(_STEMS + record.stems)
    write_text_atomic(path, "\n".join(lines) + "\n")
