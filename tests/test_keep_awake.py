"""A long job keeps the computer from going to sleep by itself (#6038)."""

from __future__ import annotations

import dataclasses
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from tests.polling import wait_for
from tests.test_video_export_master import episode as episode  # the fixture

from podcast_mcp.services.jobs import JobManager
from podcast_mcp.services.media import VideoExportRequest, render_video_export
from podcast_mcp.services.media.video_render import VideoRenderService
from podcast_mcp.services.pipeline import PipelineService
from podcast_mcp.util import host_platform, keep_awake, process
from podcast_mcp.util.process import pid_is_alive

pytestmark = pytest.mark.skipif(
    host_platform.current().is_nt, reason="the fake tools are shell scripts"
)

_AWAKE = 0x80000001
_USUAL = 0x80000000


@pytest.fixture(params=["caffeinate", "systemd-inhibit"])
def pid_file(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    """This computer with a fake of its tool, which writes its pid and what it was asked, and
    then runs the command at the end like the real one."""
    folder = tmp_path / "bin"
    folder.mkdir()
    asked = tmp_path / "asked"
    tool = folder / request.param
    tool.write_text(f'#!/bin/sh\necho "$$ $*" >> "{asked}"\nfor last; do :; done\n"$last"\n')
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    row = dataclasses.replace(host_platform.current(), stay_awake=request.param)
    with host_platform.using(row):
        yield asked


def _asked(pid_file: Path) -> list[tuple[int, str]]:
    """Each time the tool was started: its pid and what it was asked."""
    assert wait_for(lambda: pid_file.exists() and pid_file.read_text().endswith("\n"), timeout=120)
    lines = [line.split(" ", 1) for line in pid_file.read_text().splitlines()]
    return [(int(pid), args) for pid, args in lines]


def test_the_tool_runs_as_long_as_the_job(pid_file: Path) -> None:
    with pytest.raises(RuntimeError, match="the job failed"), keep_awake.keep_awake():
        [(pid, args)] = _asked(pid_file)
        assert pid_is_alive(pid)
        assert args.startswith(("-i cat", "--what=idle "))
        raise RuntimeError("the job failed")
    assert not pid_is_alive(pid)


def test_gnome_is_asked_in_its_own_way(
    pid_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    [tool] = (tmp_path / "bin").iterdir()
    if tool.name == "caffeinate":
        pytest.skip("macOS has no GNOME")
    gnome = tool.with_name("gnome-session-inhibit")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "ubuntu:GNOME")
    monkeypatch.setenv("PATH", f"{tool.parent}{os.pathsep}/bin{os.pathsep}/usr/bin")
    with keep_awake.keep_awake():
        [(_pid, args)] = _asked(pid_file)
    assert args.startswith("--what=idle ")  # GNOME's tool isn't installed here
    pid_file.unlink()
    # The real one of GNOME 48 takes an option it doesn't know for the command to run.
    known = "--app-id|--reason|--inhibit"
    gnome.write_text(
        f'#!/bin/sh\nasked="$$ $*"\nwhile case "$1" in {known}) ;; *) false ;; esac; do\n'
        f'shift 2; done\necho "$asked" >> "{pid_file}"\nexec "$@"\n'
    )
    gnome.chmod(0o755)
    with keep_awake.keep_awake():
        [(pid, args)] = _asked(pid_file)
        assert "--inhibit suspend" in args
        assert pid_is_alive(pid)


def test_a_job_inside_another_asks_once(pid_file: Path) -> None:
    with keep_awake.keep_awake():
        with keep_awake.keep_awake():
            pass
        [(pid, _args)] = _asked(pid_file)
        assert pid_is_alive(pid)
    with keep_awake.keep_awake():
        pass
    assert len(_asked(pid_file)) == 2


def test_the_tool_ends_when_the_app_is_killed(pid_file: Path) -> None:
    app = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import dataclasses, sys, time\n"
            "from podcast_mcp.util import host_platform\n"
            "from podcast_mcp.util.keep_awake import keep_awake\n"
            "row = dataclasses.replace(host_platform.current(), stay_awake=sys.argv[1])\n"
            "with host_platform.using(row), keep_awake():\n"
            "    time.sleep(60)\n",
            str(host_platform.current().stay_awake),
        ]
    )
    [(pid, _args)] = _asked(pid_file)
    assert pid_is_alive(pid)
    app.kill()
    app.wait()
    assert wait_for(lambda: not pid_is_alive(pid) or _is_zombie(pid), timeout=120)


def _is_zombie(pid: int) -> bool:
    """Whether nothing but its entry is left, where no init collects it."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"
    except OSError:
        return False


def test_a_tool_that_does_not_end_is_stopped(
    pid_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(keep_awake, "_LET_GO_SEC", 0.1)
    monkeypatch.setattr(
        keep_awake, "_TOOLS", dict.fromkeys(keep_awake._TOOLS, ("sh", "-c", "exec sleep 60"))
    )
    children: list[Any] = []
    real = process.popen
    monkeypatch.setattr(
        process, "popen", lambda *a, **k: children.append(real(*a, **k)) or children[-1]
    )
    with keep_awake.keep_awake():
        pass
    [child] = children
    assert child.returncode is not None
    assert not pid_file.exists()


@pytest.mark.parametrize("why", ["no way", "no tool", "cannot start", "fails at once"])
def test_a_computer_that_cannot_be_asked_runs_the_job(
    why: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    way = None if why == "no way" else "caffeinate"
    if why == "no tool":
        monkeypatch.setenv("PATH", str(tmp_path))
    if why == "fails at once":
        failing = {"caffeinate": ("sh", "-c", "exit 1")}
        monkeypatch.setattr(keep_awake, "_TOOLS", failing)
    if why == "cannot start":
        monkeypatch.setattr(keep_awake, "_TOOLS", {"caffeinate": ("sh",)})

        def broken(*_args: Any, **_options: Any) -> Any:
            raise PermissionError("caffeinate")

        monkeypatch.setattr(process, "popen", broken)
    ran = False
    with (
        host_platform.using(dataclasses.replace(host_platform.current(), stay_awake=way)),
        keep_awake.keep_awake(),
    ):
        ran = True
    assert ran


class _Windows:
    """``SetThreadExecutionState`` with the state of each thread."""

    def __init__(self, *, refuses: bool = False) -> None:
        self.refuses = refuses
        self.states: dict[int, int] = {}

    def __call__(self, state: int) -> int:
        if self.refuses:
            return 0
        before = self.state()
        self.states[threading.get_ident()] = state
        return before

    def state(self) -> int:
        return self.states.get(threading.get_ident(), _USUAL)


@pytest.fixture
def on_windows() -> Iterator[None]:
    row = dataclasses.replace(host_platform.current(), stay_awake="execution_state")
    with host_platform.using(row):
        yield


@pytest.mark.usefixtures("on_windows")
def test_windows_is_asked_on_the_thread_of_the_job(monkeypatch: pytest.MonkeyPatch) -> None:
    windows = _Windows()
    monkeypatch.setattr(keep_awake, "_thread_state_setter", lambda: windows)
    with pytest.raises(RuntimeError, match="the job failed"), keep_awake.keep_awake():
        assert windows.state() == _AWAKE
        raise RuntimeError("the job failed")
    assert windows.state() == _USUAL


@pytest.mark.usefixtures("on_windows")
def test_windows_that_refuses_or_is_not_there_runs_the_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with keep_awake.keep_awake():
        pass
    monkeypatch.setattr(keep_awake, "_thread_state_setter", lambda: _Windows(refuses=True))
    with keep_awake.keep_awake():
        pass


@pytest.mark.usefixtures("on_windows")
def test_the_windows_call_is_made_as_windows_declares_it(monkeypatch: pytest.MonkeyPatch) -> None:
    class Call:
        argtypes: Any = None
        restype: Any = None

        def __init__(self) -> None:
            self.asked: list[int] = []

        def __call__(self, state: int) -> int:
            self.asked.append(state)
            return _USUAL

    call = Call()

    class Kernel32:
        SetThreadExecutionState = call

    monkeypatch.setattr(
        keep_awake.ctypes, "WinDLL", lambda name: {"kernel32": Kernel32}[name], raising=False
    )
    with keep_awake.keep_awake():
        assert call.asked == [_AWAKE]
    assert call.asked == [_AWAKE, _USUAL]
    assert call.argtypes == [keep_awake.ctypes.c_uint32]
    assert call.restype is keep_awake.ctypes.c_uint32

    def missing(_name: str) -> Any:
        raise OSError("kernel32")

    monkeypatch.setattr(keep_awake.ctypes, "WinDLL", missing, raising=False)
    with keep_awake.keep_awake():
        pass


def test_every_video_export_and_every_studio_job_holds_off_sleep(
    episode: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    held: list[bool] = []

    def look(*_args: Any, **_options: Any) -> dict[str, Any]:
        held.append(keep_awake._held.get())
        return {"ok": True}

    monkeypatch.setattr(VideoRenderService, "check_project_video", lambda *_a: None)
    monkeypatch.setattr(VideoRenderService, "render_project_video", look)
    render_video_export(episode, VideoExportRequest())  # the command line and agents
    monkeypatch.setattr(PipelineService, "render_preview", look)
    manager = JobManager()
    job = manager.wait(manager.start_render_preview(episode.path), timeout=30)
    assert job.status == "ok"
    assert held == [True, True]
    assert keep_awake._held.get() is False
