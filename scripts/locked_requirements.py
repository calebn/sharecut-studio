#!/usr/bin/env python3
"""Print hash-pinned requirement lines for named packages at their uv.lock versions.

For the tools CI installs with pip before uv is available (uv itself) or without it
(coverage). Each package is printed alone, so install with --require-hashes --no-deps.
"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path
from typing import Any

LOCK = Path(__file__).resolve().parents[1] / "uv.lock"


def requirement(packages: list[dict[str, Any]], name: str) -> str:
    found = [package for package in packages if package["name"] == name]
    if len(found) != 1:
        raise SystemExit(f"uv.lock must lock exactly one {name!r}, found {len(found)}")
    wheels = found[0].get("wheels", [])
    if not wheels:
        raise SystemExit(f"uv.lock has no wheels for {name!r}")
    hashes = " ".join(f"--hash={wheel['hash']}" for wheel in wheels)
    return f"{name}=={found[0]['version']} {hashes}"


def main(names: list[str]) -> None:
    packages = tomllib.loads(LOCK.read_text(encoding="utf-8"))["package"]
    print("\n".join(requirement(packages, name) for name in names))


if __name__ == "__main__":
    main(sys.argv[1:])
