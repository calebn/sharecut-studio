"""People who ask for the same slow read share it, and a crowd of edits never piles up."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator

import pytest

from podcast_mcp.util.newest_read import NewestRead

WAIT_SEC = 120.0


class _Show:
    """A thing that changes, whose reads stop at ``go`` until they are let on."""

    def __init__(self) -> None:
        self.head = 1
        self.started: list[int] = []
        self.began = threading.Semaphore(0)
        self.go = threading.Semaphore(0)

    def read(self) -> int:
        head = self.head
        self.started.append(head)
        self.began.release()
        assert self.go.acquire(timeout=WAIT_SEC)
        return head

    def wait_for_a_start(self) -> None:
        assert self.began.acquire(timeout=WAIT_SEC)


@pytest.fixture
def show() -> Iterator[_Show]:
    show = _Show()
    yield show
    for _ in range(20):
        show.go.release()


def test_those_who_ask_for_the_running_state_get_its_answer(show: _Show) -> None:
    reads: NewestRead[str, int] = NewestRead("t")
    first = reads.ask("a", 1, show.read)
    show.wait_for_a_start()
    others = [reads.ask("a", 1, show.read) for _ in range(5)]
    show.go.release()
    assert [asked.result(WAIT_SEC) for asked in (first, *others)] == [1] * 6
    assert show.started == [1]


def test_quick_edits_leave_one_read_waiting_and_it_reads_the_newest(show: _Show) -> None:
    reads: NewestRead[str, int] = NewestRead("t")
    before = reads.ask("a", 1, show.read)
    show.wait_for_a_start()
    after = []
    for show.head in range(2, 9):
        after.append(reads.ask("a", show.head, show.read))
    show.go.release()
    assert before.result(WAIT_SEC) == 1
    show.wait_for_a_start()
    # Now it runs, so whoever asks for what it reads joins it.
    after.append(reads.ask("a", 8, show.read))
    show.go.release()
    assert [asked.result(WAIT_SEC) for asked in after] == [8] * 8
    assert show.started == [1, 8]


def test_an_answer_is_not_kept(show: _Show) -> None:
    reads: NewestRead[str, int] = NewestRead("t")
    for _ in range(2):
        show.go.release()
        assert reads.ask("a", 1, show.read).result(WAIT_SEC) == 1
    assert show.started == [1, 1]


def test_an_error_reaches_everyone_and_the_next_read_runs(show: _Show) -> None:
    reads: NewestRead[str, int] = NewestRead("t")

    def failing(read: Callable[[], int]) -> Callable[[], int]:
        def run() -> int:
            read()
            raise ValueError("no captions")

        return run

    asked = [reads.ask("a", 1, failing(show.read))]
    show.wait_for_a_start()
    asked.append(reads.ask("a", 1, show.read))
    later = reads.ask("a", 2, show.read)
    show.go.release()
    for one in asked:
        with pytest.raises(ValueError, match="no captions"):
            one.result(WAIT_SEC)
    show.go.release()
    assert later.result(WAIT_SEC) == 1


def test_two_keys_do_not_share_an_answer(show: _Show) -> None:
    reads: NewestRead[str, str] = NewestRead("t")
    wide = reads.ask("wide", 1, lambda: "wide")
    tall = reads.ask("tall", 1, lambda: "tall")
    assert (wide.result(WAIT_SEC), tall.result(WAIT_SEC)) == ("wide", "tall")


def test_a_read_that_got_no_thread_leaves_nobody_waiting(
    show: _Show, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: NewestRead[str, int] = NewestRead("t")
    with monkeypatch.context() as full:

        def no_thread(_thread: threading.Thread) -> None:
            raise RuntimeError("can't start new thread")

        full.setattr(threading.Thread, "start", no_thread)
        with pytest.raises(RuntimeError, match="new thread"):
            reads.ask("a", 1, show.read)
    show.go.release(2)
    assert reads.ask("a", 1, show.read).result(WAIT_SEC) == 1


def test_quitting_leaves_what_has_not_begun(show: _Show) -> None:
    reads: NewestRead[str, int] = NewestRead("t")
    first = reads.ask("a", 1, show.read)
    show.wait_for_a_start()
    waiting = [reads.ask(key, 2, show.read) for key in "ab"]
    reads.drop_waiting()
    assert all(asked.cancelled() for asked in waiting)
    show.go.release(2)
    assert first.result(WAIT_SEC) == 1
    assert reads.ask("b", 2, show.read).result(WAIT_SEC) == 1
    assert show.started == [1, 1]
