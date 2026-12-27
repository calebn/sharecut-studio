#!/usr/bin/env python3
"""Generate the GUI's edit-geometry constants from the ``constants`` blocks in contracts/."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.biome_format import biome_format_ts

OUT = ROOT / "gui" / "web" / "src" / "types" / "limits.generated.ts"

# (contract file, key under "constants", exported TS constant)
EXPORTS: tuple[tuple[str, str, str], ...] = (
    ("audio-limits.json", "fader_min_db", "FADER_MIN_DB"),
    ("audio-limits.json", "fader_max_db", "FADER_MAX_DB"),
    ("trim-edge-limits.json", "min_clip_span_sec", "MIN_EDGE_SPAN_SEC"),
    ("trim-edge-limits.json", "time_eps_sec", "TIME_EPS_SEC"),
    ("join-length-limits.json", "join_gap_tolerance_sec", "JOIN_GAP_TOLERANCE_SEC"),
    ("join-length-limits.json", "split_micro_fade_ms", "SPLIT_MICRO_FADE_MS"),
    ("join-length-limits.json", "join_fade_limit_max_ms", "JOIN_FADE_LIMIT_MAX_MS"),
    ("keeper-limits.json", "max_keeper_takes", "MAX_KEEPER_TAKES"),
    ("keeper-limits.json", "max_keeper_segments", "MAX_KEEPER_SEGMENTS"),
    ("ripple-scope.json", "edge_eps_sec", "RIPPLE_EDGE_EPS_SEC"),
    ("roll-join-limits.json", "min_step_gap_sec", "MIN_STEP_GAP_SEC"),
    ("video-plan.json", "plan_format", "PLAN_FORMAT"),
    ("video-plan.json", "plan_semantics_rev", "PLAN_SEMANTICS_REV"),
    ("video-plan.json", "tick_hz", "PLAN_TICK_HZ"),
)


def generate() -> str:
    lines = ["/** Generated from the constants in contracts/*.json — do not edit by hand. */", ""]
    for contract, key, name in EXPORTS:
        data = json.loads((ROOT / "contracts" / contract).read_text(encoding="utf-8"))
        lines.append(f"/** `{contract}` `constants.{key}` */")
        lines.append(f"export const {name} = {json.dumps(data['constants'][key])};")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    text = biome_format_ts(generate())
    if args.check:
        if not OUT.exists() or OUT.read_text(encoding="utf-8") != text:
            print(f"edit limit constants out of date: {OUT}", flush=True)
            print("Run: uv run python scripts/export_limit_contracts.py", flush=True)
            return 1
        print("edit limit constants up to date")
        return 0
    OUT.write_text(text, encoding="utf-8")
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
