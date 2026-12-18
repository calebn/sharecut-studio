#!/usr/bin/env python3
"""Write the render plan goldens and the contract's sample probes; a changed golden needs a rev bump."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT, ROOT / "src"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from tests.video_plan_cases import GOLDEN_CASES, OUTPUT_ID

from podcast_mcp.engines.video_plan import RenderPlan, build_render_plan, plan_document, sample_at

CONTRACT = ROOT / "contracts" / "video-plan.json"
OUT = ROOT / "tests" / "fixtures" / "video_plan"
PROBES_PER_GOLDEN = 8


def _probe_frames(plan: RenderPlan) -> list[int]:
    edges = {p.f0 for p in plan.pieces} | {p.f0 + p.take - 1 for p in plan.pieces}
    mids = {p.f0 + p.take // 2 for p in plan.pieces}
    frames = sorted(edges | mids)
    step = max(1, len(frames) // PROBES_PER_GOLDEN)
    return sorted({*frames[::step][:PROBES_PER_GOLDEN], frames[-1]})


def _contract_text(contract: dict[str, Any]) -> str:
    probes = contract.pop("probes")
    head = json.dumps(contract, indent=2)
    rows = ",\n".join(f"    {json.dumps(p, sort_keys=True)}" for p in probes)
    return f'{head[:-2]},\n  "probes": [\n{rows}\n  ]\n}}\n'


def build() -> tuple[dict[Path, str], list[str]]:
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    rev = str(contract["constants"]["plan_semantics_rev"])
    recorded: dict[str, str] = contract["golden_digests"].get(rev, {})
    digests: dict[str, str] = {}
    files: dict[Path, str] = {}
    probes: list[dict[str, Any]] = []
    changed: list[str] = []
    for name, case in GOLDEN_CASES.items():
        project, kwargs = case()
        plan = build_render_plan(project, OUTPUT_ID, **kwargs)
        text = json.dumps(plan_document(plan), indent=1, sort_keys=True) + "\n"
        digest = hashlib.sha256(text.encode()).hexdigest()
        if recorded.get(name, digest) != digest:
            changed.append(name)
        digests[name] = digest
        files[OUT / f"{name}.json"] = text
        probes.extend(
            {"golden": name, "frame": n, "expected": sample_at(plan, n)}
            for n in _probe_frames(plan)
        )
    contract["golden_digests"][rev] = digests
    contract["probes"] = probes
    files[CONTRACT] = _contract_text(contract)
    return files, changed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    files, changed = build()
    if changed:
        print(
            f"render plan goldens changed under the same plan_semantics_rev: {', '.join(changed)}"
        )
        print("Bump constants.plan_semantics_rev in contracts/video-plan.json, then rerun.")
        return 1
    stale = [
        p for p, text in files.items() if not p.exists() or p.read_text(encoding="utf-8") != text
    ]
    if args.check:
        for path in stale:
            print(f"out of date: {path.relative_to(ROOT)}")
        if stale:
            print("Run: uv run python scripts/export_video_plan_goldens.py")
            return 1
        print("render plan goldens up to date")
        return 0
    OUT.mkdir(parents=True, exist_ok=True)
    for path in stale:
        path.write_text(files[path], encoding="utf-8")
        print(f"wrote {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
