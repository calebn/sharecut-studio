"""Seeded random host sessions, replayed by the web client in ``randomSessions.test.ts`` (#6503).

This file keeps the recording true. Rewrite it with
``python tests/test_document_delta_sessions.py --write``. To try other seeds, record them with
``--write <first seed> <end seed> <file>`` and run the web test with ``SESSIONS=<file>``.
"""

from __future__ import annotations

import json
import random
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from document_sessions import build, draw
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.services.document_sync.snapshot_cache import snapshot_cache
from podcast_mcp.services.document_sync.word_views import word_views
from test_document_host_delta import FIXTURE, Route, _silence, _stable

SESSIONS = FIXTURE.with_name("random_sessions.json")
# Each held a page unlike a reload when a delta covered only its command's projection.
SEEDS = (9, 13, 22)
STEPS = 12


# A correction would close the refine gate on every later cut.
@patch.object(REFINE_GATE, "mode", lambda defaults=None: "off")
def record(seed: int, workspace: Path) -> dict[str, Any]:
    snapshot_cache.__init__()
    word_views.clear()
    rng = random.Random(seed)
    path = build(workspace, _silence, take=seed % 3 == 0)
    route = Route(path)
    start = {phase: route.state(phase) for phase in ("shell", "detail", "full")}
    steps: list[dict[str, Any]] = []
    while len(steps) < STEPS:
        drawn = draw(rng, path, len(steps))
        reply = drawn and route.offer(*drawn)
        if not reply:
            continue
        step = {"name": drawn[0], "reply": reply, "full": route.state("full")}
        if "delta" not in reply:
            step["detail"] = route.state("detail")
        steps.append(step)
    return _stable({"start": start, "steps": steps}, workspace)


def recorded(seeds: Iterable[int], root: Path) -> dict[str, Any]:
    return {str(seed): record(seed, root / str(seed)) for seed in seeds}


@pytest.mark.parametrize("seed", SEEDS)
def test_a_random_session_stays_true(seed, tmp_path):
    held = json.loads(SESSIONS.read_text(encoding="utf-8"))[str(seed)]

    assert record(seed, tmp_path / str(seed)) == held
    assert not any(step["reply"].get("resync") for step in held["steps"])


if __name__ == "__main__" and sys.argv[1:2] == ["--write"]:
    first, end, out = (*sys.argv[2:], None, None, None)[:3]
    seeds = SEEDS if first is None else range(int(first), int(end))
    with tempfile.TemporaryDirectory() as root:
        sessions = recorded(seeds, Path(root))
    text = json.dumps(sessions, separators=(",", ":")) + "\n"
    (Path(out) if out else SESSIONS).write_text(text, encoding="utf-8")
