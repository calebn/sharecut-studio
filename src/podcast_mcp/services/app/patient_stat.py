"""Stat many files at once without waiting for a drive that doesn't answer.

``os.stat`` on a sleeping or unplugged network drive can take half a minute, and nothing can stop
it. Each file gets a thread of its own, and one that still waits is not asked again.
"""

from __future__ import annotations

import contextlib
import os
import threading
import time
from collections.abc import Iterable, Mapping
from concurrent.futures import Future, wait
from typing import NamedTuple

#: How long a healthy drive may take, a disk that has to spin up aside.
ANSWER_SEC = 1.0

#: How long an answer that came too late for one call still holds for the next.
_LATE_ANSWER_SEC = 10.0


class _Answer(NamedTuple):
    found: os.stat_result | None
    at: float


class _Asked(NamedTuple):
    answer: Future[_Answer]
    since: float

    def out_of_date(self) -> bool:
        return self.answer.done() and time.monotonic() - self.answer.result().at > _LATE_ANSWER_SEC


_LOCK = threading.Lock()
_WAITING: dict[str, _Asked] = {}


def _ask(path: str) -> _Asked:
    answer: Future[_Answer] = Future()

    def work() -> None:
        found = None
        with contextlib.suppress(OSError, ValueError):
            found = os.stat(path)
        answer.set_result(_Answer(found, time.monotonic()))

    threading.Thread(target=work, name="patient-stat", daemon=True).start()
    return _Asked(answer, time.monotonic())


def stat_all(paths: Iterable[str]) -> Mapping[str, os.stat_result | None]:
    """The stat of each path, or None where there is no file.

    A path whose drive gave no answer within ``ANSWER_SEC`` is left out. Calls at the same time
    share that second, and later ones leave the path out at once until the drive has answered.
    """
    asked: dict[str, _Asked] = {}
    with _LOCK:
        for path in dict.fromkeys(paths):
            one = _WAITING.get(path)
            if one is None or one.out_of_date():
                one = _WAITING[path] = _ask(path)
            asked[path] = one
    now = time.monotonic()
    left = {one.answer: one.since + ANSWER_SEC - now for one in asked.values()}
    patient = {answer: sec for answer, sec in left.items() if sec > 0}
    wait(patient, timeout=max(patient.values(), default=0))
    answers: dict[str, os.stat_result | None] = {}
    with _LOCK:
        for path, one in asked.items():
            if not one.answer.done():
                continue
            if _WAITING.get(path) is one:
                del _WAITING[path]
            answers[path] = one.answer.result().found
    return answers
