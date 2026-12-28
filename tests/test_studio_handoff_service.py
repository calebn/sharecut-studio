"""Focused unit tests for ``podcast_mcp.services.app.studio_handoff``."""

from __future__ import annotations

import os
import queue
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from podcast_mcp.models.actor import HostPerson
from podcast_mcp.services.app import (
    ProjectMatch,
    StudioHandoffHooks,
    StudioHost,
    StudioHostState,
    busy_notice,
    cancel_handoff_run,
    check_handoff_token,
    finalize_served_project,
    keep_announced,
    listening,
    match_served_project,
    set_served_project,
    start_handoff_run,
    stopped,
)
from podcast_mcp.services.app.studio_handoff import MAX_CONCURRENT_RUNS


def _drain_events(
    events: queue.Queue[dict[str, Any]], *, timeout: float = 5.0
) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    while True:
        item = events.get(timeout=timeout)
        collected.append(item)
        if item.get("t") == "exit":
            return collected


def test_studio_host_state_address_resolves_loopback_wildcards_and_literals() -> None:
    assert StudioHostState("").address == "127.0.0.1"
    assert StudioHostState("localhost").address == "127.0.0.1"
    assert StudioHostState("0.0.0.0").address == "127.0.0.1"
    assert StudioHostState("::").address == "::1"
    assert StudioHostState("not-an-ip").address is None

    bound = StudioHostState("0.0.0.0")
    bound.listen_host = "::"
    assert bound.address == "::1"

    explicit = StudioHostState("127.0.0.2")
    assert explicit.address == "127.0.0.2"


def test_match_served_project_detects_exact_mismatch_and_hardlink(tmp_path: Path) -> None:
    served = tmp_path / "ep" / "episode.sharecut"
    served.parent.mkdir(parents=True)
    served.write_text("{}", encoding="utf-8")

    other = tmp_path / "other" / "episode.sharecut"
    other.parent.mkdir(parents=True)
    other.write_text("{}", encoding="utf-8")

    alias = served.parent / "alias.sharecut"
    os.link(served, alias)

    assert match_served_project(None, served) is None
    assert match_served_project(served, tmp_path / "missing.sharecut") is None
    assert match_served_project(served, other) is None
    assert match_served_project(served, served) == ProjectMatch(served=served, hardlink_alias=False)
    assert match_served_project(served, alias) == ProjectMatch(served=served, hardlink_alias=True)


def test_check_handoff_token_and_busy_notice() -> None:
    state = StudioHostState("127.0.0.1")
    assert check_handoff_token(state, state.token) is True
    assert check_handoff_token(state, "wrong-token") is False

    idle_jobs = SimpleNamespace(
        status=lambda _p: {
            "jobs": [
                {"kind": "agent", "status": "running", "label": "agent", "elapsed_sec": 9},
                {
                    "kind": "copy",
                    "automatic": True,
                    "status": "running",
                    "label": "auto",
                    "elapsed_sec": 3,
                },
            ]
        }
    )
    assert busy_notice(idle_jobs, "ep/episode.sharecut") is None

    busy_jobs = SimpleNamespace(
        status=lambda _p: {
            "jobs": [
                {"kind": "render", "status": "running", "label": "Mastering", "elapsed_sec": 12.9},
            ]
        }
    )
    assert busy_notice(busy_jobs, "ep/episode.sharecut") == (
        "Studio is busy with Mastering (12s so far); this command waits for it if it needs the project."
    )


def test_set_listening_keep_announced_finalize_and_stopped_use_hooks(tmp_path: Path) -> None:
    ep = tmp_path / "ep" / "episode.sharecut"
    ep.parent.mkdir(parents=True)
    ep.write_text("{}", encoding="utf-8")

    state = StudioHostState("127.0.0.1")
    served_history: list[Any] = []
    jobs = SimpleNamespace(
        served_history=served_history,
        set_served_project=lambda p: served_history.append(p),
    )
    app_state = SimpleNamespace(served_project=None, jobs=jobs, studio_host=state)

    announced: list[tuple[Path, StudioHost]] = []
    withdrawn: list[tuple[Path, str]] = []
    warmed: list[Path] = []
    current_host: list[StudioHost | None] = [None]

    hooks = StudioHandoffHooks(
        announce_studio_host=lambda p, h: announced.append((Path(p), h)),
        withdraw_studio_host=lambda p, inst: withdrawn.append((Path(p), inst)),
        read_studio_host=lambda _p: current_host[0],
        queue_room_tone_pools=lambda p: warmed.append(Path(p)),
    )

    set_served_project(app_state, ep, hooks=hooks)
    assert jobs.served_history == [ep]
    assert warmed == [ep]
    assert announced == []

    listening(app_state, port=41234, host="127.0.0.1", hooks=hooks)
    assert len(announced) == 1
    assert announced[0][0] == ep
    assert announced[0][1].port == 41234
    assert state.announced == ep

    current_host[0] = StudioHost(
        instance="dead-other",
        pid=999_999_999,
        host="127.0.0.1",
        port=40000,
        token="old",
        version="0.0",
        hostname="",
    )
    keep_announced(app_state, hooks=hooks)
    assert len(announced) == 2
    assert "dead-other" in state.replaced

    finalize_served_project(app_state, hooks=hooks)
    assert len(announced) == 3
    assert warmed == [ep, ep]

    stopped(app_state, hooks=hooks)
    assert state.announced is None
    assert state.port is None
    assert withdrawn == [(ep, state.instance)]


def test_start_handoff_run_capacity_cancel_and_crash_handling(tmp_path: Path) -> None:
    project = str(tmp_path / "episode.sharecut")
    state = StudioHostState("127.0.0.1")
    jobs = SimpleNamespace(status=lambda _p: {"jobs": []})
    actor = HostPerson(surface="cli", client_id="cli")

    gate = threading.Event()
    started = threading.Event()

    def blocking_exec(
        argv: list[str],
        *,
        actor: Any,
        cancel: Any,
        stdout: Any,
        stderr: Any,
    ) -> int:
        del argv, actor
        started.set()
        stdout("hi\n")
        gate.wait(timeout=5.0)
        stderr("cancelled\n" if cancel() else "done\n")
        return 0 if not cancel() else 2

    hooks = StudioHandoffHooks(
        execute_command=blocking_exec,
        busy_notice_after_sec=60.0,
        busy_notice_every_sec=60.0,
    )

    runs = [
        start_handoff_run(
            state,
            jobs=jobs,
            argv=["comment", "list"],
            project=project,
            actor=actor,
            hooks=hooks,
        )
        for _ in range(MAX_CONCURRENT_RUNS)
    ]
    assert all(r is not None for r in runs)
    assert (
        start_handoff_run(
            state,
            jobs=jobs,
            argv=["comment", "list"],
            project=project,
            actor=actor,
            hooks=hooks,
        )
        is None
    )
    assert started.wait(timeout=5.0)
    first = runs[0]
    assert first is not None
    assert cancel_handoff_run(state, first.id) is True
    assert cancel_handoff_run(state, "nonexistent") is False

    gate.set()
    events = _drain_events(first.events)
    assert events[0] == {"t": "out", "s": "hi\n"}
    assert {"t": "err", "s": "cancelled\n"} in events
    assert events[-1] == {"t": "exit", "code": 2}
    for run in runs[1:]:
        assert run is not None
        _drain_events(run.events)
    assert state.runs == {}

    def crashing_exec(*_args: Any, **_kwargs: Any) -> int:
        raise RuntimeError("boom")

    crash_run = start_handoff_run(
        state,
        jobs=jobs,
        argv=["comment", "list"],
        project="/tmp/ep",
        actor=actor,
        hooks=StudioHandoffHooks(execute_command=crashing_exec, busy_notice_after_sec=60.0),
    )
    assert crash_run is not None
    crash_events = _drain_events(crash_run.events)
    assert crash_events[-1] == {"t": "exit", "code": 1}
    assert any(
        "crashed inside Studio" in ev.get("s", "") for ev in crash_events if ev.get("t") == "err"
    )
