"""Seeded random host sessions, replayed by the web client in ``randomSessions.test.ts`` (#6503).

This file keeps the recording true. Rewrite it with
``python tests/test_document_delta_sessions.py --write``. To try other seeds, record them with
``--write <first seed> <end seed> <file>`` and run the web test with ``SESSIONS=<file>``.
"""

from __future__ import annotations

import json
import os
import random
import sys
import tempfile
from collections import OrderedDict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from document_sessions import DEEP, SCRIPTS, build, draw
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.models import load_project
from podcast_mcp.services.document_sync import service
from podcast_mcp.services.document_sync.page_views import page_views
from podcast_mcp.services.document_sync.snapshot_cache import SnapshotCache, snapshot_cache
from podcast_mcp.services.document_sync.word_views import word_views
from test_document_host_delta import FIXTURE, Route, _silence, _stable

pytestmark = pytest.mark.agent_review_required

SESSIONS = FIXTURE.with_name("random_sessions.json")
# 13, 22 and 26 fail when a delta starts from the server's previous state and not from what
# the pages hold; ``late`` fails when a page that opened later is taken for one of the others.
SEEDS = (13, 22, 26, "late", "moves", "stack")
STEPS = int(os.environ.get("STEPS", "12"))


def joins(reply: dict[str, Any]) -> float:
    """How likely a page opens now: most often when open pages may lag behind it."""
    return 0.2 if reply.get("delta", {}).get("projection", "shell") == "shell" else 0.6


@contextmanager
def unseen() -> Iterator[None]:
    """Reads in here are the test's own: the server keeps no trace of them."""
    with (
        patch.object(service, "snapshot_cache", SnapshotCache()),
        patch.object(page_views, "read", lambda *_: None),
        patch.object(word_views, "_data", OrderedDict(word_views._data)),
    ):
        yield


# A correction would close the refine gate on every later cut.
@patch.object(REFINE_GATE, "mode", lambda defaults=None: "off")
def record(seed: int | str, workspace: Path) -> dict[str, Any]:
    snapshot_cache.__init__()
    word_views.clear()
    page_views.clear()
    rng = random.Random(seed)
    late = random.Random(f"late {seed}")
    script = SCRIPTS.get(seed)
    path = build(workspace, _silence, take=script is None and int(seed) % 3 == 0)
    route = Route(path)
    start = {phase: route.state(phase) for phase in ("shell", "detail")}
    with unseen():
        start["full"] = route.state("full")
    steps: list[dict[str, Any]] = []
    while len(steps) < (STEPS if script is None else len(script)):
        if script is None:
            drawn = draw(rng, path, len(steps))
        else:
            next_ = script[len(steps)]
            drawn = next_(rng, load_project(path)) if callable(next_) else next_
        reply = drawn and route.offer(*drawn)
        if not reply:
            assert script is None, drawn
            continue
        step = {"name": drawn[0], "reply": reply}
        # The stack is compared at its two ends; every reply in it still has to apply.
        if seed != "stack" or len(steps) in (0, DEEP - 1, 2 * DEEP - 1):
            with unseen():
                step["full"] = route.state("full")
        if "project" in reply:
            step["detail"] = route.state("detail")
        if reply.get("resync"):
            route.state("full")
        elif late.random() < (joins(reply) if script is None else not steps):
            step["joined"] = True
            if late.random() < 0.5:
                route.state("full")
            else:
                step |= {phase: route.state(phase) for phase in ("shell", "detail")}
        steps.append(step)
    return _stable({"start": start, "steps": steps}, workspace)


def recorded(seeds: Iterable[int | str], root: Path) -> dict[str, Any]:
    return {str(seed): record(seed, root / str(seed)) for seed in seeds}


@pytest.mark.parametrize("seed", SEEDS)
def test_a_random_session_stays_true(seed, tmp_path):
    held = json.loads(SESSIONS.read_text(encoding="utf-8"))[str(seed)]

    got = record(seed, tmp_path / str(seed))

    if seed in ("moves", "stack"):
        moves = [s for s in got["steps"] if s["name"] in ("UndoHistory", "RedoHistory")]
        assert moves and [s["name"] for s in moves if "delta" not in s["reply"]] == []
    assert got == held
    resyncs = [index for index, step in enumerate(held["steps"]) if step["reply"].get("resync")]
    # Pages with different rows are open there, so no one delta fits them all.
    assert resyncs == {"late": [2], 22: [4]}.get(seed, [])


if __name__ == "__main__" and sys.argv[1:2] == ["--write"]:
    first, end, out = (*sys.argv[2:], None, None, None)[:3]
    seeds = SEEDS if first is None else range(int(first), int(end))
    with tempfile.TemporaryDirectory() as root:
        sessions = recorded(seeds, Path(root))
    text = json.dumps(sessions, separators=(",", ":")) + "\n"
    (Path(out) if out else SESSIONS).write_text(text, encoding="utf-8")
