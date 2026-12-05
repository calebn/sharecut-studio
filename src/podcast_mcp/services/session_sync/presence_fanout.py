"""Coalesce presence hub publishes to at most 10 Hz per project key."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from podcast_mcp.services.app import (
    WorkspaceQuiescingError,
    is_workspace_admitting,
    normalize_workspace_path,
)
from podcast_mcp.services.session_sync.hub import get_hub

_lock = threading.Lock()
_cond = threading.Condition(_lock)
_in_cooldown: set[str] = set()
_pending: dict[str, Callable[[], Sequence[Mapping[str, Any]]]] = {}
_timers: dict[str, threading.Timer] = {}
_active_timers: dict[str, int] = {}
_timer_factory: Callable[[float, Callable[[], None]], threading.Timer] = threading.Timer


def reset() -> None:
    """Cancel timers. Tests call this between cases."""
    with _lock:
        for timer in _timers.values():
            timer.cancel()
        _timers.clear()
        _pending.clear()
        _in_cooldown.clear()


def clear_key(project_key: str) -> None:
    """Drop coalescer state when the last hub subscriber for ``project_key`` leaves."""
    with _lock:
        timer = _timers.pop(project_key, None)
        _pending.pop(project_key, None)
        _in_cooldown.discard(project_key)
    if timer is not None:
        timer.cancel()


def drain_presence_fanout(workspace: str, *, deadline: float) -> bool:
    """Cancel pending presence timers under ``workspace`` and wait for running ones."""
    target = normalize_workspace_path(workspace)
    timers: list[threading.Timer] = []
    with _lock:
        keys = [
            key
            for key in (set(_timers) | set(_pending) | set(_in_cooldown))
            if key == workspace or normalize_workspace_path(key) == target
        ]
        for key in keys:
            timer = _timers.pop(key, None)
            if timer is not None:
                timers.append(timer)
            _pending.pop(key, None)
            _in_cooldown.discard(key)
    for timer in timers:
        timer.cancel()
    with _cond:
        while any(
            count > 0 and (key == workspace or normalize_workspace_path(key) == target)
            for key, count in _active_timers.items()
        ):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            _cond.wait(timeout=remaining)
    return True


def set_timer_factory(
    factory: Callable[[float, Callable[[], None]], threading.Timer] | None,
) -> None:
    global _timer_factory
    _timer_factory = factory or threading.Timer


def schedule(
    project_key: str,
    build_events: Callable[[], Sequence[Mapping[str, Any]]],
    *,
    min_interval_s: float = 0.1,
    leading: Callable[[], Sequence[Mapping[str, Any]]] | None = None,
) -> None:
    """Publish now, or coalesce into the trailing tick, for ``project_key``.

    ``build_events`` runs on both the leading and the trailing edge (its own diffing
    decides what changed since the last run) and its events are published in order.
    ``leading`` optionally builds the leading-edge events instead of ``build_events``
    (e.g. from rows the caller already read); the trailing edge always runs
    ``build_events``.

    Invariant: a call that lands in the cooldown window only stores ``build_events`` in
    ``_pending``; the trailing edge is the only place that change is delivered (up to
    ``min_interval_s`` late). Never skip the trailing edge because the leading edge
    already ran, or a second commit inside the window is lost.
    """
    if not is_workspace_admitting(project_key):
        return
    with _lock:
        if project_key in _in_cooldown:
            _pending[project_key] = build_events
            return
        _in_cooldown.add(project_key)
    try:
        _publish_all(project_key, (leading or build_events)())
    except WorkspaceQuiescingError:
        with _lock:
            _in_cooldown.discard(project_key)
            _pending.pop(project_key, None)
        return
    except Exception:
        with _lock:
            _in_cooldown.discard(project_key)
            _pending.pop(project_key, None)
        raise
    if is_workspace_admitting(project_key):
        _arm(project_key, min_interval_s)
    else:
        with _lock:
            _in_cooldown.discard(project_key)
            _pending.pop(project_key, None)


def _drop_key_state(project_key: str) -> None:
    with _lock:
        _in_cooldown.discard(project_key)
        _timers.pop(project_key, None)
        _pending.pop(project_key, None)


def _publish_all(project_key: str, events: Sequence[Mapping[str, Any]]) -> None:
    hub = get_hub()
    for event in events:
        hub.publish(project_key, event)


def _arm(project_key: str, min_interval_s: float) -> None:
    def on_timer() -> None:
        if not is_workspace_admitting(project_key):
            _drop_key_state(project_key)
            return
        with _lock:
            pending = _pending.pop(project_key, None)
            if pending is None:
                _in_cooldown.discard(project_key)
                _timers.pop(project_key, None)
                return
            _active_timers[project_key] = _active_timers.get(project_key, 0) + 1
        try:
            if not is_workspace_admitting(project_key):
                _drop_key_state(project_key)
                return
            _publish_all(project_key, pending())
        except WorkspaceQuiescingError:
            _drop_key_state(project_key)
            return
        except Exception:
            _drop_key_state(project_key)
            raise
        finally:
            with _cond:
                remaining = _active_timers.get(project_key, 1) - 1
                if remaining <= 0:
                    _active_timers.pop(project_key, None)
                else:
                    _active_timers[project_key] = remaining
                _cond.notify_all()
        with _lock:
            still_in_cooldown = project_key in _in_cooldown
        if still_in_cooldown and is_workspace_admitting(project_key):
            _arm(project_key, min_interval_s)
        elif still_in_cooldown:
            _drop_key_state(project_key)

    timer = _timer_factory(min_interval_s, on_timer)
    timer.daemon = True
    with _lock:
        old = _timers.pop(project_key, None)
        if old is not None:
            old.cancel()
        _timers[project_key] = timer
    timer.start()
