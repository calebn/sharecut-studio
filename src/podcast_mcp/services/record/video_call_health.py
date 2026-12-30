"""How fast guest video may come in while a take runs, from how the live call is doing (#6521).

The host's page says every 2 s how the connections it receives on are doing. While they are
well the rate goes up a step, a strained call halves it, and a call strained twice in a row
stops the download for a while. Without reports the rate is the starting one.

Each connection is judged against its own last ten minutes: the delay against the least of
them (RFC 6817, BASE_HISTORY), and loss and concealment against what they usually were while
no video came in, so that what the download itself causes never becomes the usual.
"""

from __future__ import annotations

import statistics
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

MBIT = 1_000_000 / 8
#: Bytes a second.
START_RATE = 8 * MBIT
STEP_RATE = 8 * MBIT
LEAST_RATE = 1 * MBIT
MOST_RATE = 1000 * MBIT

STRAIN_DELAY_MS = 100.0
STRAIN_LOSS = 0.02
STRAIN_CONCEALED = 0.01
#: How long a link's delay, loss and concealment are remembered.
BASE_HISTORY_SEC = 600.0
STOP_SEC = 10.0
#: With nothing heard for this long, the rate is the starting one again.
STALE_SEC = 6.0


@dataclass(frozen=True)
class LinkHealth:
    """One connection the host's page receives on, over the last interval."""

    link_id: str
    delay_ms: float | None = None
    #: Shares of the audio packets and samples, 0 to 1.
    lost: float = 0.0
    concealed: float = 0.0


@dataclass(frozen=True)
class _Seen:
    at: float
    delay_ms: float | None
    lost: float
    concealed: float
    #: No video came in during the interval.
    quiet: bool


class CallGovernor:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._rate = START_RATE
        self._heard_at: float | None = None
        self._stop_until = 0.0
        self._strained = 0
        self._taken = 0
        self._seen: dict[str, deque[_Seen]] = {}

    def took(self, count: int) -> None:
        """*count* bytes of video came in."""
        with self._lock:
            self._taken += count

    def rate(self) -> float:
        """Bytes a second video may come in at now; 0 is none."""
        with self._lock:
            now = self._clock()
            if now < self._stop_until:
                return 0.0
            if self._heard_at is None or now - self._heard_at > STALE_SEC:
                return START_RATE
            return self._rate

    def _strain(self, link: LinkHealth, now: float, *, quiet: bool) -> bool:
        seen = self._seen.setdefault(link.link_id, deque())
        while seen and now - seen[0].at > BASE_HISTORY_SEC:
            seen.popleft()
        usual = [s for s in seen if s.quiet]
        usually_lost = statistics.median(s.lost for s in usual) if usual else 0.0
        usually_concealed = statistics.median(s.concealed for s in usual) if usual else 0.0
        seen.append(_Seen(now, link.delay_ms, link.lost, link.concealed, quiet))
        late = False
        if link.delay_ms is not None:
            least = min(s.delay_ms for s in seen if s.delay_ms is not None)
            late = link.delay_ms - least > STRAIN_DELAY_MS
        return (
            late
            or link.lost - usually_lost > STRAIN_LOSS
            or link.concealed - usually_concealed > STRAIN_CONCEALED
        )

    def report(self, links: Sequence[LinkHealth]) -> None:
        with self._lock:
            now = self._clock()
            fresh = self._heard_at is not None and now - self._heard_at <= STALE_SEC
            came = 0.0
            if not fresh:
                self._rate, self._strained = START_RATE, 0
            elif self._heard_at is not None and now > self._heard_at:
                came = self._taken / (now - self._heard_at)
            quiet = not self._taken
            self._heard_at, self._taken = now, 0
            gone = set(self._seen) - {link.link_id for link in links}
            for link_id in gone:
                del self._seen[link_id]
            # Every link is read, so that each keeps its history.
            strained = [self._strain(link, now, quiet=quiet) for link in links]
            if not any(strained):
                self._strained = 0
                if now >= self._stop_until:
                    self._rate = min(MOST_RATE, self._rate + STEP_RATE)
                return
            self._strained += 1
            # Halve what really came in, when that was less than was allowed.
            base = min(self._rate, came) if came > 0 else self._rate
            self._rate = max(LEAST_RATE, base / 2)
            if self._strained >= 2:
                self._strained = 0
                self._stop_until = now + STOP_SEC


_lock = threading.Lock()
_governors: dict[str, CallGovernor] = {}


def call_governor(workspace: Path) -> CallGovernor:
    """The governor of the project in *workspace*: its page reports and its downloads obey."""
    with _lock:
        return _governors.setdefault(str(workspace), CallGovernor())


__all__ = [
    "BASE_HISTORY_SEC",
    "LEAST_RATE",
    "MBIT",
    "MOST_RATE",
    "STALE_SEC",
    "START_RATE",
    "STEP_RATE",
    "STOP_SEC",
    "CallGovernor",
    "LinkHealth",
    "call_governor",
]
