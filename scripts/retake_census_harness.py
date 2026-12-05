#!/usr/bin/env python3
"""Opt-in owner census and semantic scoring over the existing golden-ear renderer."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from podcast_mcp.edits.tighten_intensity import TIGHTEN_INTENSITIES
from podcast_mcp.services.document import (
    DEFAULT_LIMIT,
    RETAKE_ANSWERS_FILENAME,
    RETAKE_CLASSES,
    build_golden_ear,
    score_retake_census,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    build = sub.add_parser("build", help="Propose on a relocated copy and write the owner census.")
    build.add_argument("--project", type=Path, required=True)
    build.add_argument("--out", type=Path, required=True)
    build.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    build.add_argument("--seed", type=int, default=None)
    build.add_argument("--force", action="store_true")
    build.add_argument("--intensity", choices=TIGHTEN_INTENSITIES, default=None)
    score = sub.add_parser("score", help="Score explicit semantic ratings over the entire census.")
    score.add_argument("--dir", type=Path, required=True)
    score.add_argument("--answers", type=Path, default=Path(RETAKE_ANSWERS_FILENAME))
    args = parser.parse_args(argv)
    if args.cmd == "build":
        result = build_golden_ear(
            args.project,
            args.out,
            limit=args.limit,
            classes=RETAKE_CLASSES,
            seed=args.seed,
            force=args.force,
            intensity=args.intensity,
            retake_census=True,
        )
        print(json.dumps(result, indent=2))
        return 0
    report = score_retake_census(args.dir, args.answers)
    print(json.dumps(report, indent=2))
    return 0 if report["meets_proposed_counts"] is True else 1


if __name__ == "__main__":
    raise SystemExit(main())
