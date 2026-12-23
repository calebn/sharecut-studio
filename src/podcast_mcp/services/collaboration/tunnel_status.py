"""Tunnel connection lifecycle: the phase model, status lines, and the snapshot the GUI reads.

``TunnelStatusTracker`` is the only writer of a ``TunnelStatus``. Every phase change
is pushed to listeners: ``LineListener`` prints one line, ``StatusFileListener``
persists the snapshot that ``read_tunnel_status`` serves to the GUI's ``tunnel.status``
feature. Snapshots live in one file per tunnel identity under the machine cache, so
the GUI finds them whatever ``--config`` the tunnel ran with. A file outlives its
tunnel, so the reader derives each state from the recorded phase, whether the writing
process still runs and how long ago it wrote (``_RULES``), and prunes abandoned files.
``reason_code`` is an optional, additive cause beside ``reason_kind`` (absent from older files).
Nothing here carries a token; text is redacted before it leaves the tracker.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, NamedTuple, Protocol, cast

from podcast_mcp.config.defaults import cache_dir
from podcast_mcp.config.runtime import RelayConfig
from podcast_mcp.services.collaboration.share_results import TunnelStatusRecord
from podcast_mcp.services.collaboration.tunnel_failure import TunnelFailure
from podcast_mcp.services.collaboration.tunnel_http import NO_LIMITS, RelayLimits
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.process import pid_is_alive
from podcast_mcp.util.redact import redact_secrets

log = logging.getLogger(__name__)

RECORD_SCHEMA = 1
HEARTBEAT_INTERVAL_SEC = 15.0
# A live snapshot not refreshed for three heartbeats belongs to a dead or frozen process.
STALE_AFTER_SEC = HEARTBEAT_INTERVAL_SEC * 3
# Past this the host has walked away: the file reads Stopped and is deleted. A running
# tunnel rewrites its file every heartbeat, even while backing off or just woken, so
# only a file nothing writes any more gets here. Ten minutes is long enough that a host
# chasing a real outage keeps the alarm while they fix it, and short enough that an
# abandoned host is calm again in the same sitting.
ABANDONED_AFTER_SEC = 600.0


class TunnelPhase(StrEnum):
    CONNECTING = "connecting"
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    RECONNECTING = "reconnecting"
    FAILED = "failed"
    STOPPED = "stopped"


class TunnelState(StrEnum):
    """``LIMITED`` is a tunnel that is up while the relay holds some links back (too many live
    links, or this month's allowance used); it needs no retry, only a plain explanation.
    ``OFF`` is a tunnel stopped on purpose, or online sharing set up but never
    started. ``NOT_SET_UP`` is a local-only host: no relay settings and no tunnel
    has ever reported, so the dialog shows nothing.
    """

    ONLINE = "online"
    LIMITED = "limited"
    CONNECTING = "connecting"
    RECONNECTING = "reconnecting"
    OFFLINE = "offline"
    OFF = "off"
    NOT_SET_UP = "not_set_up"


# When several tunnels report, the GUI shows the one guests are best served by.
_STATE_RANK: dict[str, int] = {
    state.value: rank
    for rank, state in enumerate(
        (
            TunnelState.ONLINE,
            TunnelState.LIMITED,
            TunnelState.RECONNECTING,
            TunnelState.CONNECTING,
            TunnelState.OFFLINE,
            TunnelState.OFF,
        )
    )
}


_STATE_BY_PHASE: dict[TunnelPhase, TunnelState] = {
    TunnelPhase.CONNECTING: TunnelState.CONNECTING,
    TunnelPhase.CONNECTED: TunnelState.ONLINE,
    TunnelPhase.DISCONNECTED: TunnelState.RECONNECTING,
    TunnelPhase.RECONNECTING: TunnelState.RECONNECTING,
    TunnelPhase.FAILED: TunnelState.OFFLINE,
    TunnelPhase.STOPPED: TunnelState.OFF,
}
_LIVE_PHASES = frozenset(
    {
        TunnelPhase.CONNECTING,
        TunnelPhase.CONNECTED,
        TunnelPhase.DISCONNECTED,
        TunnelPhase.RECONNECTING,
    }
)


@dataclass(frozen=True)
class TunnelStatus:
    phase: TunnelPhase
    relay_host: str
    since: float
    updated_at: float
    public_base_url: str | None = None
    share_count: int | None = None
    failure: TunnelFailure | None = None
    attempt: int = 0
    retry_in_sec: float | None = None
    gave_up_after: int | None = None
    limits: RelayLimits = NO_LIMITS

    @property
    def state(self) -> TunnelState:
        if self.phase is TunnelPhase.CONNECTED and self.limits.kind:
            return TunnelState.LIMITED
        return _STATE_BY_PHASE[self.phase]

    def line(self) -> str:
        """One human line for this phase (no timestamp, no token)."""
        reason = self.failure.reason if self.failure else "unknown"
        if self.phase is TunnelPhase.CONNECTING:
            return f"Tunnel connecting to {self.relay_host}"
        if self.phase is TunnelPhase.CONNECTED:
            count = self.share_count or 0
            noun = "share" if count == 1 else "shares"
            limited = f", limited: {self.limits.kind}" if self.limits.kind else ""
            video = f", video budget: {self.limits.video}" if self.limits.video else ""
            return f"Tunnel connected: {self.public_base_url} ({count} {noun}{limited}{video})"
        if self.phase is TunnelPhase.DISCONNECTED:
            return f"Tunnel disconnected ({reason})"
        if self.phase is TunnelPhase.RECONNECTING:
            return (
                f"Tunnel reconnecting in {self.retry_in_sec or 0.0:.1f}s (attempt {self.attempt})"
            )
        if self.phase is TunnelPhase.FAILED and self.gave_up_after is not None:
            return f"Tunnel gave up after {self.gave_up_after} attempts ({reason})"
        if self.phase is TunnelPhase.FAILED:
            hint = self.failure.hint if self.failure else ""
            return f"Tunnel failed ({reason}). {hint}".rstrip()
        return "Tunnel stopped"

    def to_record(self) -> TunnelStatusRecord:
        """The persisted and API shape. Tokens never reach it.

        ``retry_at`` is the wall-clock time of the next reconnect try, so the GUI can
        count down without knowing when the snapshot was written.
        """
        return {
            "schema": RECORD_SCHEMA,
            "phase": self.phase.value,
            "state": self.state.value,
            "relay_host": self.relay_host,
            "public_base_url": self.public_base_url,
            "share_count": self.share_count,
            "reason": self.failure.reason if self.failure else None,
            "reason_kind": self.failure.kind.value if self.failure else None,
            "reason_code": self.failure.reason_code if self.failure else None,
            "limit": self.limits.kind,
            "video_budget": self.limits.video,
            "retry_at": (self.since + self.retry_in_sec if self.retry_in_sec is not None else None),
            "since": self.since,
            "updated_at": self.updated_at,
        }


class StatusListener(Protocol):
    def on_transition(self, status: TunnelStatus) -> None: ...

    def on_heartbeat(self, status: TunnelStatus) -> None: ...


class LineListener:
    """Print one line per phase change; a heartbeat is a debug log only."""

    def __init__(self, emit: Callable[[str], None] | None = None) -> None:
        self._emit = emit or log.info

    def on_transition(self, status: TunnelStatus) -> None:
        self._emit(status.line())

    def on_heartbeat(self, status: TunnelStatus) -> None:
        log.debug("Tunnel heartbeat (%s)", status.phase.value)


class StatusFileListener:
    """Persist the snapshot after every transition and heartbeat.

    The file also names the writing process (``pid``), which is how the reader tells a
    tunnel that was killed from one that is still running. The pid is not part of
    ``TunnelStatus``: it describes this process, not the connection.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._pid = os.getpid()
        self._warned = False

    def on_transition(self, status: TunnelStatus) -> None:
        self._write(status)

    def on_heartbeat(self, status: TunnelStatus) -> None:
        self._write(status)

    def _write(self, status: TunnelStatus) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            write_json_atomic(self._path, {**status.to_record(), "pid": self._pid})
        except OSError as exc:
            if not self._warned:
                self._warned = True
                log.warning("Cannot write tunnel status to %s: %s", self._path, exc)


class TunnelStatusTracker:
    """Owns the current ``TunnelStatus`` and tells listeners about each change."""

    def __init__(
        self,
        *,
        relay_host: str,
        public_base_url: str,
        listeners: Sequence[StatusListener] = (),
        secrets: Sequence[str] = (),
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._listeners = list(listeners)
        self._secrets = list(secrets)
        self._clock = clock
        self._public_base_url = public_base_url
        now = clock()
        self._status = TunnelStatus(
            phase=TunnelPhase.STOPPED,
            relay_host=relay_host,
            since=now,
            updated_at=now,
        )

    @property
    def status(self) -> TunnelStatus:
        return self._status

    def add_secrets(self, values: Sequence[str]) -> None:
        self._secrets.extend(v for v in values if v)

    def redact(self, text: str) -> str:
        return redact_secrets(text, self._secrets)

    def connecting(self) -> None:
        self._enter(TunnelPhase.CONNECTING)

    def connected(self, *, share_count: int, limits: RelayLimits = NO_LIMITS) -> None:
        self._enter(
            TunnelPhase.CONNECTED,
            public_base_url=self._public_base_url,
            share_count=share_count,
            limits=limits,
        )

    def disconnected(self, failure: TunnelFailure) -> None:
        self._enter(TunnelPhase.DISCONNECTED, failure=self._scrubbed(failure))

    def reconnecting(self, *, attempt: int, delay_sec: float) -> None:
        self._enter(
            TunnelPhase.RECONNECTING,
            failure=self._status.failure,
            attempt=attempt,
            retry_in_sec=delay_sec,
        )

    def failed(self, failure: TunnelFailure, *, gave_up_after: int | None = None) -> None:
        self._enter(
            TunnelPhase.FAILED,
            failure=self._scrubbed(failure),
            gave_up_after=gave_up_after,
        )

    def stopped(self) -> None:
        self._enter(TunnelPhase.STOPPED)

    def heartbeat(self) -> None:
        self._status = replace(self._status, updated_at=self._clock())
        for listener in self._listeners:
            listener.on_heartbeat(self._status)

    def _scrubbed(self, failure: TunnelFailure) -> TunnelFailure:
        return replace(failure, detail=self.redact(failure.detail))

    def _enter(self, phase: TunnelPhase, **fields: Any) -> None:
        now = self._clock()
        self._status = TunnelStatus(
            phase=phase,
            relay_host=self._status.relay_host,
            since=now,
            updated_at=now,
            **fields,
        )
        for listener in self._listeners:
            listener.on_transition(self._status)


def tunnel_status_dir() -> Path:
    """Where every tunnel on this machine writes its snapshot: ``<cache>/tunnel``."""
    return cache_dir() / "tunnel"


def tunnel_status_path(cfg: RelayConfig) -> Path:
    """This tunnel's snapshot file, keyed by host id and relay URL.

    Two tunnels for different hosts or relays write different files; two tunnels
    with the same identity would also collide on the relay, so they share one.
    """
    identity = f"{cfg.host_id}\n{cfg.relay_url}".encode()
    return tunnel_status_dir() / f"{hashlib.sha256(identity).hexdigest()[:16]}.json"


def _studio_sibling(cfg: RelayConfig, suffix: str) -> Path:
    path = tunnel_status_path(cfg)
    return path.with_name(f"{path.stem}-studio{suffix}")


def studio_status_path(cfg: RelayConfig) -> Path:
    """The Studio's own snapshot, beside the CLI's ``<id16>.json`` so neither writes the other's."""
    return _studio_sibling(cfg, ".json")


def studio_lock_path(cfg: RelayConfig) -> Path:
    """The lock a Studio holds while it serves this identity. Not ``*.json``, so no reader sees it."""
    return _studio_sibling(cfg, ".lock")


def _inactive_record(state: TunnelState, reason: str) -> TunnelStatusRecord:
    return {
        "schema": RECORD_SCHEMA,
        "phase": None,
        "state": state.value,
        "relay_host": None,
        "public_base_url": None,
        "share_count": None,
        "reason": reason,
        "reason_kind": None,
        "reason_code": None,
        "limit": None,
        "video_budget": None,
        "retry_at": None,
        "since": None,
        "updated_at": None,
    }


class _Kind(StrEnum):
    LIVE = "live"
    FAILED = "failed"
    STOPPED = "stopped"


class _Process(StrEnum):
    RUNNING = "running"
    GONE = "gone"
    UNKNOWN = "unknown"


class _Age(StrEnum):
    FRESH = "fresh"
    STALE = "stale"
    ABANDONED = "abandoned"


class _Rule(NamedTuple):
    """One row of the table. ``None`` matches anything; ``state=None`` keeps the phase's own."""

    kind: _Kind | None
    process: _Process | None
    age: _Age | None
    state: TunnelState | None = None
    reason: str = ""

    def matches(self, kind: _Kind, process: _Process, age: _Age) -> bool:
        return all(
            want is None or want is got
            for want, got in ((self.kind, kind), (self.process, process), (self.age, age))
        )


# A file outlives its tunnel, so a recorded phase alone cannot say what guests see. The
# first matching row wins. A failure is how a tunnel normally dies (it exits on a bad
# token), so its process being gone proves nothing and its fix stays until abandoned.
# Process ``UNKNOWN`` (no pid recorded, or one that cannot be probed) falls to the age rows.
_RULES: tuple[_Rule, ...] = (
    _Rule(_Kind.STOPPED, None, None),
    _Rule(_Kind.LIVE, _Process.GONE, None, TunnelState.OFF, "podcast tunnel is no longer running"),
    _Rule(None, None, _Age.ABANDONED, TunnelState.OFF, "podcast tunnel has not run lately"),
    _Rule(_Kind.LIVE, None, _Age.STALE, TunnelState.OFFLINE, "podcast tunnel stopped responding"),
    _Rule(None, None, None),
)


_LIVE_STATES = frozenset(
    {TunnelState.ONLINE, TunnelState.LIMITED, TunnelState.CONNECTING, TunnelState.RECONNECTING}
)


def _recorded_state(entry: _Entry) -> TunnelState:
    """The state the writer recorded; a record that names none reads from its phase."""
    try:
        return TunnelState(entry.record["state"])
    except (KeyError, ValueError):
        return _STATE_BY_PHASE[entry.phase]


def _kind_of(phase: TunnelPhase) -> _Kind:
    if phase in _LIVE_PHASES:
        return _Kind.LIVE
    return _Kind.FAILED if phase is TunnelPhase.FAILED else _Kind.STOPPED


def _age_of(seconds: float) -> _Age:
    if seconds > ABANDONED_AFTER_SEC:
        return _Age.ABANDONED
    return _Age.STALE if seconds > STALE_AFTER_SEC else _Age.FRESH


def _process_of(record: dict[str, Any], pid_alive: Callable[[int], bool]) -> _Process:
    pid = record.get("pid")
    if type(pid) is not int or pid <= 0:
        return _Process.UNKNOWN
    return _Process.RUNNING if pid_alive(pid) else _Process.GONE


class _Entry(NamedTuple):
    path: Path
    record: dict[str, Any]
    phase: TunnelPhase


def _load_entry(path: Path) -> _Entry | None:
    try:
        record = load_json_object(path)
        phase = TunnelPhase(record["phase"]) if record is not None else None
    except (ValueError, KeyError):
        log.debug("Skipping unreadable tunnel status %s", path)
        return None
    if record is None or phase is None or record.get("schema") != RECORD_SCHEMA:
        return None
    return _Entry(path, record, phase)


def _load_entries(directory: Path) -> list[_Entry]:
    try:
        paths = sorted(directory.glob("*.json"))
    except OSError:
        return []
    return [entry for entry in map(_load_entry, paths) if entry is not None]


def _judge(entry: _Entry, now: float, pid_alive: Callable[[int], bool]) -> tuple[_Rule, _Age]:
    age = _age_of(now - float(entry.record.get("updated_at") or 0.0))
    process = _process_of(entry.record, pid_alive)
    return next(r for r in _RULES if r.matches(_kind_of(entry.phase), process, age)), age


def _prune(path: Path) -> None:
    """Delete an abandoned file. Idempotent: another reader may have got there first."""
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        log.debug("Cannot prune tunnel status %s: %s", path, exc)


def _view(entry: _Entry, rule: _Rule) -> TunnelStatusRecord:
    """The record the GUI gets: the file's own, or the rule's inactive state. Never the pid."""
    if rule.state is None:
        shown = {k: v for k, v in entry.record.items() if k != "pid"}
        return cast(TunnelStatusRecord, {**shown, "state": _recorded_state(entry).value})
    view = _inactive_record(rule.state, rule.reason)
    view["relay_host"] = entry.record.get("relay_host")
    view["since"] = entry.record.get("updated_at")
    return view


def read_tunnel_status(
    *,
    relay_configured: bool,
    directory: Path | None = None,
    now: float | None = None,
    pid_alive: Callable[[int], bool] = pid_is_alive,
) -> TunnelStatusRecord:
    """With no snapshot on disk, a host with relay settings reads Off and a local-only
    host reads Not set up. Each file reads through ``_RULES``: a tunnel that stopped,
    whose process is gone, or that nothing has written for ``ABANDONED_AFTER_SEC``
    reads Off; one that went quiet for ``STALE_AFTER_SEC`` reads Offline. Files past
    the abandonment window are deleted as they are read. With several, the best state
    wins (Online, Reconnecting, Connecting, Offline, Off), then the most recently updated.
    """
    entries = _load_entries(directory or tunnel_status_dir())
    if not entries:
        if relay_configured:
            return _inactive_record(TunnelState.OFF, "podcast tunnel has not run")
        return _inactive_record(TunnelState.NOT_SET_UP, "online sharing is not set up")
    clock = time.time() if now is None else now
    views = []
    for entry in entries:
        rule, age = _judge(entry, clock, pid_alive)
        if age is _Age.ABANDONED:
            _prune(entry.path)
        views.append(_view(entry, rule))
    return min(
        views,
        key=lambda v: (
            _STATE_RANK.get(str(v.get("state")), len(_STATE_RANK)),
            -float(v.get("updated_at") or v.get("since") or 0.0),
        ),
    )


def status_file_is_live(
    path: Path, *, now: float | None = None, pid_alive: Callable[[int], bool] = pid_is_alive
) -> bool:
    """Judged through ``_RULES`` like the status route, but never prunes."""
    entry = _load_entry(path)
    if entry is None:
        return False
    rule, _ = _judge(entry, time.time() if now is None else now, pid_alive)
    state = rule.state or _recorded_state(entry)
    return state in _LIVE_STATES


async def heartbeat_loop(
    tracker: TunnelStatusTracker,
    interval_sec: float,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Refresh the snapshot until cancelled so a dead process is detectable."""
    while True:
        await sleep(interval_sec)
        tracker.heartbeat()
