#!/usr/bin/env python3
"""Duration-balanced pytest shards.

The recorded seconds live in `tests/pytest-shard-plan.json`; see docs/testing-ci.md,
"Pytest shard plan". A test module is the unit of balance, so module-scoped fixtures and
imports are paid once. Shards are derived from the durations at collection time.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import zlib
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
TESTS_DIR = ROOT / "tests"
PLAN_PATH = TESTS_DIR / "pytest-shard-plan.json"
MIN_RUNS = 3
DEFAULT_COUNT = 6


def load_durations(path: Path | None = None) -> dict[str, float]:
    plan: dict[str, dict[str, float]] = json.loads((path or PLAN_PATH).read_text(encoding="utf-8"))
    return plan["durations"]


def balance(durations: Mapping[str, float], count: int) -> dict[str, int]:
    """Greedy longest-first: each module goes to the lightest shard, ties to the lowest index."""
    loads = [0.0] * count
    assignment: dict[str, int] = {}
    for module in sorted(durations, key=lambda name: (-durations[name], name)):
        lightest = loads.index(min(loads))
        assignment[module] = lightest + 1
        loads[lightest] += durations[module]
    return assignment


def hash_shard(nodeid: str, count: int) -> int:
    return zlib.crc32(nodeid.encode()) % count + 1


def shard_of_item(nodeid: str, count: int, assignment: Mapping[str, int]) -> int:
    """The planned shard of the test's module; a module the plan does not name hashes by test id."""
    return assignment.get(nodeid.split("::", 1)[0]) or hash_shard(nodeid, count)


def shard_seconds(
    durations: Mapping[str, float], assignment: Mapping[str, int], count: int
) -> list[float]:
    loads = [0.0] * count
    for module in sorted(durations):
        loads[assignment[module] - 1] += durations[module]
    return loads


def test_modules() -> list[str]:
    return sorted(path.relative_to(ROOT).as_posix() for path in TESTS_DIR.rglob("test_*.py"))


def drift(durations: Mapping[str, float]) -> tuple[list[str], list[str]]:
    """Plan keys no longer on disk, and modules on disk the plan does not name."""
    on_disk = set(test_modules())
    return sorted(set(durations) - on_disk), sorted(on_disk - set(durations))


def describe(index: int, count: int) -> str:
    durations = load_durations()
    loads = shard_seconds(durations, balance(durations, count), count)
    unplanned = len(set(test_modules()) - set(durations))
    line = (
        f"shard {index}/{count}: plan balances {len(durations)} modules "
        f"({loads[index - 1]:.0f} s planned here, ideal {sum(durations.values()) / count:.0f} s)"
    )
    if unplanned:
        line += f"; {unplanned} modules on disk not in plan hash by test id"
    return line


def _module_for_classname(classname: str, modules: set[str]) -> str | None:
    parts = classname.split(".")
    for end in range(len(parts), 0, -1):
        candidate = "/".join(parts[:end]) + ".py"
        if candidate in modules:
            return candidate
    return None


def module_seconds(
    reports: Sequence[Path], modules: Sequence[str] | None = None
) -> dict[str, float]:
    """Per-module seconds: each test's minimum over the junit reports, summed by module."""
    known = set(test_modules() if modules is None else modules)
    fastest: dict[tuple[str, str], tuple[str, float]] = {}
    for report in reports:
        for case in ElementTree.parse(report).getroot().iter("testcase"):
            classname, name = case.get("classname", ""), case.get("name", "")
            module = _module_for_classname(classname, known)
            if module is None:
                continue
            seconds = float(case.get("time") or 0)
            _, best = fastest.get((classname, name), (module, seconds))
            fastest[(classname, name)] = (module, min(best, seconds))
    totals: dict[str, float] = defaultdict(float)
    for key in sorted(fastest):
        module, seconds = fastest[key]
        totals[module] += seconds
    return {module: round(seconds, 3) for module, seconds in sorted(totals.items())}


def _fetch_reports(sources: Sequence[str], scratch: Path) -> list[Path]:
    found: list[Path] = []
    for source in sources:
        directory = Path(source)
        if not directory.is_dir():
            directory = scratch / source
            subprocess.run(
                [
                    "gh",
                    "run",
                    "download",
                    source,
                    "--pattern",
                    "pytest-reports-*",
                    "--dir",
                    str(directory),
                ],
                check=True,
            )
        found.extend(sorted(directory.rglob("pytest.xml")))
    return found


def build(sources: Sequence[str]) -> int:
    if len(sources) < MIN_RUNS:
        print(f"build needs at least {MIN_RUNS} runs, got {len(sources)}", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as scratch:
        durations = module_seconds(_fetch_reports(sources, Path(scratch)))
    text = json.dumps({"durations": durations}, indent=2, sort_keys=True) + "\n"
    PLAN_PATH.write_text(text, encoding="utf-8")
    return 0


def show(count: int) -> int:
    durations = load_durations()
    assignment = balance(durations, count)
    loads = shard_seconds(durations, assignment, count)
    print(f"ideal {sum(durations.values()) / count:.0f} s per shard")
    stale, unplanned = drift(durations)
    print(f"{len(stale)} stale (not on disk, dropped by the next build):")
    print("".join(f"  {module}\n" for module in stale), end="")
    print(f"{len(unplanned)} unplanned (on disk, hashed by test id):")
    print("".join(f"  {module}\n" for module in unplanned), end="")
    for number, load in enumerate(loads, start=1):
        modules = [module for module in sorted(durations) if assignment[module] == number]
        print(f"shard {number}: {load:.0f} s, {len(modules)} modules")
        for module in modules:
            print(f"  {durations[module]:8.1f}  {module}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    show_parser = sub.add_parser("show", help="per-shard modules and planned seconds")
    show_parser.add_argument("--count", type=int, default=DEFAULT_COUNT)
    build_parser = sub.add_parser("build", help="rebuild the durations from full runs")
    build_parser.add_argument(
        "sources",
        nargs="+",
        metavar="RUN_ID",
        help="a run id, or a directory of downloaded reports",
    )
    args = parser.parse_args(argv)
    if args.command == "build":
        return build(args.sources)
    return show(args.count)


if __name__ == "__main__":
    raise SystemExit(main())
