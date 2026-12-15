"""An opt-in log of how each Approve check was served its timeline audio (#2884).

``PODCAST_APPROVE_WINDOW_LOG=1`` appends one JSON line per ``approve_edits`` call to
``approve-windows.jsonl`` in the first log directory. The line holds the totals (cuts by outcome,
passes, and checks by route), the held rate, and for each cut its outcome and the route of each
check that decided it: ``carried`` (the carried stems), ``windowed`` (the stretch around the cut
rebuilt from the project as earlier cuts left it, with its window, reach and the state key a
prebuilt window would have to equal), ``rebuilt`` (every track built whole) or ``whole`` (the
fallback after a ``WindowMiss``). A cut answered from the verdict cache has no routes. Only track
and edit ids and digests are written: no path, transcript text or track name. Off, nothing is
computed or written. A write failure is logged and never reaches Approve.

``held_rate`` is the share of cuts the check itself stopped (held or asked); a cut left waiting
beside a held one counts as ``demoted``. Totals count every check, so a replayed pass counts
again. A call that raises writes its line too, with ``error``; its outcomes are then what each
check decided, not what was kept, and a cut held without a report channel reads ``unresolved``.
"""

from __future__ import annotations

import functools
import json
import logging
import threading
from collections.abc import Callable
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ParamSpec, TypeVar

from podcast_mcp import settings
from podcast_mcp.util import host_platform

_LOG = logging.getLogger(__name__)

LOG_FILE_NAME = "approve-windows.jsonl"
FLAG = "PODCAST_APPROVE_WINDOW_LOG"
ROUTES = ("carried", "windowed", "rebuilt", "whole")
WAITS_WITH_HELD = "waits_with_held"

_P = ParamSpec("_P")
_R = TypeVar("_R")
_WRITE_LOCK = threading.Lock()
_ACTIVE: ContextVar[ApproveTrace | None] = ContextVar("approve_window_trace", default=None)


def enabled() -> bool:
    return settings.flag(FLAG)


def log_path() -> Path:
    return host_platform.data_roots().log_dirs[0] / LOG_FILE_NAME


def active() -> ApproveTrace | None:
    """The trace of the ``approve_edits`` call running on this thread; ``None`` when the log is off."""
    return _ACTIVE.get()


class ApproveTrace:
    """What one ``approve_edits`` call did: each cut's routes and outcome, and the pass count."""

    def __init__(self) -> None:
        self.passes = 0
        self._cuts: dict[str, dict[str, Any]] = {}
        self._current: dict[str, Any] | None = None

    def new_pass(self) -> None:
        self.passes += 1

    def check(self, edit_id: str, track_id: str | None) -> None:
        """The cut the next routes belong to."""
        self._current = self._cuts.setdefault(
            edit_id, {"edit": edit_id, "track": track_id, "outcome": "unresolved", "routes": []}
        )

    def route(
        self,
        route: str,
        *,
        window: tuple[float, float] | None = None,
        reach: float | None = None,
        key: str | None = None,
    ) -> None:
        if self._current is None:
            return
        record: dict[str, Any] = {"pass": self.passes, "route": route}
        if window is not None:
            record.update(window=[round(window[0], 3), round(window[1], 3)], reach=reach, key=key)
        self._current["routes"].append(record)

    def applied(self) -> None:
        if self._current is not None:
            self._current["outcome"] = "applied"

    def settle(self, held: list[Any], asked: list[Any]) -> None:
        """Take the final outcome of each cut the call reported held, left waiting, or asked."""
        for item in held:
            cut = self._cuts.get(item.edit_id)
            if cut is not None:
                cut["outcome"] = "demoted" if item.code == WAITS_WITH_HELD else "held"
        for entry in asked:
            for edit_id in entry.edit_ids:
                if edit_id in self._cuts:
                    self._cuts[edit_id]["outcome"] = "asked"

    def line(self, *, error: str | None = None) -> dict[str, Any]:
        cuts = list(self._cuts.values())
        routes = [r["route"] for cut in cuts for r in cut["routes"]]
        outcomes = [cut["outcome"] for cut in cuts]
        totals = {
            "cuts": len(cuts),
            **{name: outcomes.count(name) for name in ("applied", "held", "asked", "demoted")},
            "passes": self.passes,
            "windowed_checks": routes.count("windowed"),
            **{name: routes.count(name) for name in ROUTES if name != "windowed"},
        }
        stopped = totals["held"] + totals["asked"]
        out: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(timespec="seconds"),
            "totals": totals,
            "held_rate": round(stopped / len(cuts), 4) if cuts else 0.0,
        }
        if error is not None:
            out["error"] = error
        out["cuts"] = cuts
        return out


def write(line: dict[str, Any]) -> None:
    """Append ``line`` to the log; a failure is logged and swallowed."""
    try:
        path = log_path()
        text = json.dumps(line, separators=(",", ":"), sort_keys=False)
        with _WRITE_LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(text + "\n")
    except (OSError, ValueError, TypeError) as exc:
        _LOG.warning("Could not write the approve window log: %s", exc)


def _size(out: object) -> int:
    return len(out) if isinstance(out, list) else 0


def _added(out: object, before: int) -> list[Any]:
    return out[before:] if isinstance(out, list) else []


def logged(approve: Callable[_P, _R]) -> Callable[_P, _R]:
    """Wrap ``approve_edits`` so a call writes its line, also when it raises, if the log is on."""

    @functools.wraps(approve)
    def run(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        if not enabled():
            return approve(*args, **kwargs)
        trace = ApproveTrace()
        held_out, asked_out = kwargs.get("held_out"), kwargs.get("asked_out")
        held_before, asked_before = _size(held_out), _size(asked_out)
        token = _ACTIVE.set(trace)
        error: str | None = None
        try:
            return approve(*args, **kwargs)
        except BaseException as exc:
            error = type(exc).__name__
            raise
        finally:
            _ACTIVE.reset(token)
            trace.settle(_added(held_out, held_before), _added(asked_out, asked_before))
            write(trace.line(error=error))

    return run
