#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

_REPO = str(Path(__file__).resolve().parents[1])
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from scripts.project_compat import main

if __name__ == "__main__":
    raise SystemExit(main(["freeze", *sys.argv[1:]]))
