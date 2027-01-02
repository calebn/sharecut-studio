"""One clock per recording room, which a correction of the computer's clock can't move.

Takes, pauses, beats and removals are stamped in wall time and compared with each other. A room
counts on by itself from there, so a clock set back or forward (network time, a person)
can't shorten or stretch a take, or make a page drop a snapshot as older than the one it shows.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from podcast_mcp.services.record.state import RecordSnapshot, RoomClock, newest_wall_ms
from podcast_mcp.util import host_platform, process


@dataclass(frozen=True)
class _Anchor:
    session_id: str
    wall_ns: int
    elapsed_ns: int

    def now_ns(self) -> int:
        return self.wall_ns + _elapsed_ns() - self.elapsed_ns


_LOCK = threading.Lock()
_ANCHORS: dict[str, _Anchor] = {}
#: Two clocks this close are the same one: the operating system steers them by small amounts.
_SLACK_NS = 1_000_000_000


def _wall_ns() -> int:
    return time.time_ns()


def _elapsed_ns() -> int:
    """Time since boot, counting the time the computer was asleep, as the wall clock does."""
    kernel = host_platform.syscall_kernel()
    if kernel == "linux":
        return time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    if kernel == "darwin":
        # Python's own monotonic clock stops while a Mac sleeps; this one doesn't.
        return time.clock_gettime_ns(time.CLOCK_MONOTONIC)
    return time.monotonic_ns()


def _boot() -> str | None:
    """What names this start of this computer, None where nothing does (Windows)."""
    try:
        return _read_boot()
    except (OSError, ValueError, process.SubprocessError):
        return None


@cache  # an answer only: a failed look-up raises, and is tried again
def _read_boot() -> str | None:
    kernel = host_platform.syscall_kernel()
    if kernel == "linux":
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    if kernel == "darwin" and host_platform.current().can_spawn_processes:
        out = process.run(
            ["sysctl", "-n", "kern.bootsessionuuid"],
            capture_output=True,
            text=True,
            timeout=2,
            check=True,
        ).stdout
        return out.strip() or None
    return None


def _stored_now(snap: RecordSnapshot, elapsed_ns: int) -> int | None:
    kept = snap.clock
    if kept is None or kept.boot is None or kept.boot != _boot():
        return None
    return kept.wall_ns + elapsed_ns - kept.elapsed_ns


def keep(hub_key: str, snap: RecordSnapshot) -> None:
    """Let the room of ``snap`` count on by itself. Every read of a room passes here.

    Until its first take the room follows the wall clock forward, but never goes back. From then
    on it stays with the anchor stored in the room, so a restarted Studio and another process
    (the command line, an assistant) count on alike. Where no anchor was stored since this
    computer started, the wall clock or the newest time in the room begins a new one.
    """
    with _LOCK:
        elapsed_ns = _elapsed_ns()
        ours = _ANCHORS.get(hub_key)
        if ours is not None and ours.session_id != snap.session_id:
            ours = None
        now = None if ours is None else ours.now_ns()
        stored = _stored_now(snap, elapsed_ns)
        if snap.takes and stored is not None:
            slack, wanted = 1, stored
        elif snap.takes and now is not None:
            return
        else:
            slack = _SLACK_NS
            newest = newest_wall_ms(snap) * 1_000_000
            wanted = max(_wall_ns(), newest, stored or 0, now or 0)
        if now is None or abs(wanted - now) >= slack:
            _ANCHORS[hub_key] = _Anchor(snap.session_id, wanted, elapsed_ns)


def to_store(hub_key: str, before: RecordSnapshot) -> RoomClock | None:
    """The anchor to store with a change of the room, whose state was ``before``.

    From the first take on, the stored one stands as long as this computer runs.
    """
    if before.takes and _stored_now(before, 0) is not None:
        return before.clock
    with _LOCK:
        ours = _ANCHORS.get(hub_key)
    if ours is None:
        return None
    return RoomClock(wall_ns=ours.wall_ns, elapsed_ns=ours.elapsed_ns, boot=_boot())


def upload_arrival_ns() -> int:
    """An opaque process-local instant, before identity and room lookup."""
    return _elapsed_ns()


def arrival_on_room_clock(hub_key: str, snap: RecordSnapshot, arrival: int) -> int | None:
    """Date the incoming status read, without subtracting two adjustable wall clocks.

    A same-boot room can reload its original mapping on any read. Otherwise only
    trust a local anchor that already existed at arrival. A changed room, clock
    reset or missing anchor leaves this request without a timing observation.
    """
    with _LOCK:
        anchor = _ANCHORS.get(hub_key)
        if anchor is None or anchor.session_id != snap.session_id or arrival > _elapsed_ns():
            return None
        dated = anchor.wall_ns + arrival - anchor.elapsed_ns
        if anchor.elapsed_ns < arrival:
            return dated
        if (
            snap.takes
            and snap.clock is not None
            and snap.clock.elapsed_ns < arrival
            and _stored_now(snap, arrival) == dated
        ):
            return dated
        return None


def now_ns(hub_key: str) -> int:
    """The room's time. Everything that is compared with a time of this room comes from here."""
    with _LOCK:
        anchor = _ANCHORS.get(hub_key)
    return _wall_ns() if anchor is None else anchor.now_ns()


def ahead_ms(hub_key: str) -> int:
    """What to add to a wall time, such as that of a file, to compare it with this room's."""
    return (now_ns(hub_key) - _wall_ns()) // 1_000_000


def now_ms(hub_key: str) -> int:
    return now_ns(hub_key) // 1_000_000


def forget(hub_key: str) -> None:
    """Drop the room's clock: another room starts, or its episode closed or moved."""
    with _LOCK:
        _ANCHORS.pop(hub_key, None)


def reset_for_tests() -> None:
    with _LOCK:
        _ANCHORS.clear()
