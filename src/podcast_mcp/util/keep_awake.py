"""Keep the computer from going to sleep by itself while a long job runs.

Best effort: a host without a way to ask runs the job as before. The screen may turn off, and
closing the lid still puts a laptop to sleep, so a job has to survive that anyway.
"""

from __future__ import annotations

import contextlib
import ctypes
import logging
import shutil
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from types import MappingProxyType

from podcast_mcp import settings
from podcast_mcp.util import host_platform, process

log = logging.getLogger(__name__)

#: Each tool holds its request for as long as the command after it runs. ``cat`` runs until its
#: input closes: at the end of the job, or when this process dies in whatever way.
_TOOLS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "caffeinate": ("caffeinate", "-i", "cat"),
        "systemd-inhibit": (
            "systemd-inhibit",
            "--what=idle",  # sleep would also refuse the person who picks Suspend
            "--who=ShareCut",
            "--why=ShareCut is working on your show",
            "cat",
        ),
    }
)
#: GNOME puts the computer to sleep itself, and asks only its own session who minds.
_GNOME_TOOL = (
    "gnome-session-inhibit",
    # Apart, since the tool only takes "--reason=…" from GNOME 49 on.
    *("--app-id", "ShareCut"),
    *("--reason", "ShareCut is working on your show"),
    *("--inhibit", "suspend"),
    "cat",
)
_LET_GO_SEC = 2.0

_ES_SYSTEM_REQUIRED = 0x00000001
_ES_CONTINUOUS = 0x80000000

_held: ContextVar[bool] = ContextVar("keep_awake_held", default=False)


def _nothing_held() -> None:
    return None


@contextmanager
def keep_awake() -> Iterator[None]:
    """Hold off sleep while inside this block, which has to end on the thread it began on."""
    if _held.get():
        yield
        return
    token = _held.set(True)
    try:
        let_go = _hold()
        try:
            yield
        finally:
            let_go()
    finally:
        _held.reset(token)


def _hold() -> Callable[[], None]:
    way = host_platform.current().stay_awake
    if way is None:
        return _nothing_held
    if way == "execution_state":
        return _hold_thread_state()
    desktops = settings.text("XDG_CURRENT_DESKTOP").split(":")
    gnome = way == "systemd-inhibit" and "GNOME" in desktops and shutil.which(_GNOME_TOOL[0])
    return _hold_child(_GNOME_TOOL if gnome else _TOOLS[way])


def _hold_child(argv: tuple[str, ...]) -> Callable[[], None]:
    tool = shutil.which(argv[0])
    if tool is None:
        return _nothing_held
    try:
        # A session of its own: Ctrl+C is for the job, and no tool may ask in the terminal.
        child = process.popen(
            [tool, *argv[1:]],
            stdin=process.PIPE,
            stdout=process.DEVNULL,
            stderr=process.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        log.info("could not ask this computer to stay awake")
        return _nothing_held

    def let_go() -> None:
        if child.stdin is not None:
            with contextlib.suppress(OSError):
                child.stdin.close()
        try:
            child.wait(timeout=_LET_GO_SEC)
        except process.TimeoutExpired:
            child.kill()
            child.wait()

    return let_go


def _thread_state_setter() -> Callable[[int], int] | None:
    """Windows' ``SetThreadExecutionState``: it returns the state before, or 0 when refused."""
    win_dll = getattr(ctypes, "WinDLL", None)
    if win_dll is None:
        return None
    try:
        set_state = win_dll("kernel32").SetThreadExecutionState
    except (AttributeError, OSError):
        return None
    set_state.argtypes = [ctypes.c_uint32]
    set_state.restype = ctypes.c_uint32

    def set_thread_state(state: int) -> int:
        return int(set_state(state))

    return set_thread_state


def _hold_thread_state() -> Callable[[], None]:
    """Ask on this thread. Windows forgets it when the thread or the process ends."""
    set_state = _thread_state_setter()
    if set_state is None:
        return _nothing_held
    before = set_state(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED)
    if not before:
        return _nothing_held

    def let_go() -> None:
        set_state(_ES_CONTINUOUS | before)

    return let_go
