"""What a cancelled fetch of freed originals leaves behind, without FFmpeg or a bucket.

The download itself is faked: these tests are about who may start a fetch again after a cancel.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Collection, Iterator
from contextlib import AbstractContextManager
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services import jobs
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs.job import Job
from podcast_mcp.services.jobs.restore_job import run_restore
from podcast_mcp.services.media import (
    SourceRestoringError,
    restore_freed,
    restore_on_demand,
    restoring_for_guest,
    run_restore_job,
)
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.workspace_paths import SourceCancelledError, SourceReleasedError


class _Fetch:
    """One freed sound original, a download that waits for ``go``, and the restore jobs asked for."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.here = False
        self.pictures: set[str] = set()
        self.downloads = 0
        self.started = threading.Event()
        self.go = threading.Event()
        self.jobs_asked = 0

    def missing(
        self, _project: EpisodeProject, picture: Collection[str] = (), *, sound: bool = True
    ) -> set[str]:
        absent = set(picture) - self.pictures
        return absent | {"raw/orig.wav"} if sound and not self.here else absent

    def download(
        self, _project_file: Path, paths: set[str], cancel_check: Callable[[], bool] | None
    ) -> str:
        self.downloads += 1
        self.started.set()
        assert self.go.wait(30)
        if cancel_check is not None and cancel_check():
            raise CancelledProgress("cancelled")
        self.here = self.here or "raw/orig.wav" in paths
        self.pictures |= paths - {"raw/orig.wav"}
        for path in paths:  # Get originals back checks the files themselves
            (self.path.parent / path).parent.mkdir(parents=True, exist_ok=True)
            (self.path.parent / path).write_bytes(b"fetched")
        return "failed"

    def hold(self) -> None:
        self.started.clear()
        self.go.clear()

    def start_restore(self, _project_path: Path, *, everything: bool = False) -> str:
        self.jobs_asked += 1
        return "fetch-job"


@pytest.fixture
def fetch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Fetch]:
    with write_grant(WriteGrantKind.DISPATCHER):
        path = Path(mcp_server.episode_create(str(tmp_path / "ws")))
    fake = _Fetch(path)
    fake.go.set()
    monkeypatch.setattr(restore_on_demand, "_missing", fake.missing)
    monkeypatch.setattr(restore_on_demand, "_restore", fake.download)
    monkeypatch.setattr(jobs, "shared_job_manager", lambda: fake)
    yield fake
    fake.go.set()


def _ws(fetch: _Fetch, share: str | None = None) -> ProjectWorkspace:
    return ProjectWorkspace.open(fetch.path, share_author=share)


class _Job:
    """A fetch on its own thread, as a job runs it, that ``cancel`` stops."""

    def __init__(self, run: Callable[[Callable[[], bool]], object]) -> None:
        self.stop = threading.Event()
        self.failed: list[BaseException] = []

        def body() -> None:
            try:
                run(self.stop.is_set)
            except BaseException as exc:
                self.failed.append(exc)

        self.thread = threading.Thread(target=body)
        self.thread.start()

    def end(self) -> list[type[BaseException]]:
        self.thread.join(30)
        assert not self.thread.is_alive()
        return [type(exc) for exc in self.failed]


def _cancel_a_host_fetch(fetch: _Fetch) -> None:
    fetch.hold()
    job = _Job(lambda check: restore_freed(_ws(fetch), cancel_check=check))
    assert fetch.started.wait(30)
    job.stop.set()
    fetch.go.set()
    assert job.end() == [CancelledProgress]


def _guest_play(
    fetch: _Fetch, share: str = "share:listener", *, play: str | None = None
) -> type[BaseException] | None:
    """A guest's request that needs the sound; *play* is the id of the Play press it carries."""
    try:
        restore_freed(_ws(fetch, share), wait=False, guest=True, play_id=play)
    except (SourceReleasedError, SourceRestoringError) as exc:
        return type(exc)
    return None


@pytest.mark.parametrize("picture", [(), ("video/cam.mp4",)], ids=["picture here", "freed"])
def test_an_export_with_a_master_audio_file_keeps_a_host_cancel(
    picture: tuple[str, ...], fetch: _Fetch
) -> None:
    _cancel_a_host_fetch(fetch)

    # A video export whose sound is a master audio file fetches only the picture it shows.
    restore_freed(_ws(fetch), sound=False, picture=picture)

    assert _guest_play(fetch) is SourceReleasedError
    assert fetch.jobs_asked == 0 and not fetch.here


def _waiting_for_the_lock(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Set once a second taker has tried the restore lock twice, so it is waiting for it."""
    tries = 0
    waiting = threading.Event()
    real_lock = restore_on_demand.restore_lock

    def lock(project: EpisodeProject, *, timeout: float = -1) -> AbstractContextManager[object]:
        nonlocal tries
        tries += 1
        if tries >= 3:  # the holder's one try, then the waiter's second
            waiting.set()
        return real_lock(project, timeout=timeout)

    monkeypatch.setattr(restore_on_demand, "restore_lock", lock)
    return waiting


def test_a_fetch_job_waiting_for_the_lock_stops_when_the_host_cancels_the_holder(
    fetch: _Fetch, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting = _waiting_for_the_lock(monkeypatch)
    fetch.hold()
    holder = _Job(lambda check: restore_freed(_ws(fetch), cancel_check=check))
    assert fetch.started.wait(30)
    # A guest's listening request started the fetch job while the host's fetch held the lock.
    waiter = _Job(lambda check: run_restore_job(_ws(fetch), check))
    assert waiting.wait(30)
    holder.stop.set()
    fetch.go.set()

    assert holder.end() == [CancelledProgress]
    assert waiter.end() == [CancelledProgress]
    assert fetch.downloads == 1 and not fetch.here
    assert _guest_play(fetch) is SourceReleasedError


def _guest_job(fetch: _Fetch, share: str) -> _Job:
    def run(check: Callable[[], bool]) -> None:
        with restoring_for_guest(share):
            restore_freed(_ws(fetch), cancel_check=check)

    return _Job(run)


def test_a_guest_cancelling_their_job_stops_only_their_own_requests_until_they_retry(
    fetch: _Fetch,
) -> None:
    fetch.hold()
    export = _guest_job(fetch, "share:editor")
    assert fetch.started.wait(30)
    export.stop.set()
    fetch.go.set()
    assert export.end() == [CancelledProgress]

    assert _guest_play(fetch, "share:editor") is SourceCancelledError
    assert fetch.jobs_asked == 0
    assert _guest_play(fetch, "share:listener") is SourceRestoringError
    assert fetch.jobs_asked == 1

    fetch.hold()
    retry = _guest_job(fetch, "share:editor")
    assert fetch.started.wait(30)
    forgotten = fetch.path not in restore_on_demand._cancelled_by_guest
    during = _guest_play(fetch, "share:editor")
    fetch.go.set()

    assert retry.end() == []
    assert during is SourceRestoringError and fetch.here and forgotten


def _cancel_a_guest_job(fetch: _Fetch, share: str) -> None:
    fetch.hold()
    export = _guest_job(fetch, share)
    assert fetch.started.wait(30)
    export.stop.set()
    fetch.go.set()
    assert export.end() == [CancelledProgress]


def test_a_guest_pressing_play_fetches_again_after_cancelling_their_own_job(
    fetch: _Fetch,
) -> None:
    _cancel_a_guest_job(fetch, "share:editor")

    assert _guest_play(fetch, "share:editor") is SourceCancelledError
    assert _guest_play(fetch, "share:editor", play="press-after-01") is SourceRestoringError
    assert fetch.jobs_asked == 1
    assert fetch.path not in restore_on_demand._cancelled_by_guest
    assert _guest_play(fetch, "share:editor") is SourceRestoringError


def test_a_guest_pressing_play_does_not_undo_a_host_cancel(fetch: _Fetch) -> None:
    _cancel_a_host_fetch(fetch)

    assert _guest_play(fetch, "share:editor", play="press-after-01") is SourceReleasedError
    assert fetch.jobs_asked == 0


def test_a_host_fetch_clears_a_guests_cancel(fetch: _Fetch) -> None:
    _cancel_a_guest_job(fetch, "share:editor")

    restore_freed(_ws(fetch))
    fetch.here = False  # freed again

    assert fetch.path not in restore_on_demand._cancelled_by_guest
    assert _guest_play(fetch, "share:editor") is SourceRestoringError


def test_another_guests_fetch_clears_a_guests_cancel_once_the_sound_is_back(
    fetch: _Fetch,
) -> None:
    _cancel_a_guest_job(fetch, "share:editor")
    listener = _guest_job(fetch, "share:listener")
    assert listener.end() == []

    assert _guest_play(fetch, "share:editor") is None
    fetch.here = False  # freed again

    assert fetch.path not in restore_on_demand._cancelled_by_guest
    assert _guest_play(fetch, "share:editor") is SourceRestoringError


def test_get_originals_back_joining_a_waiting_fetch_still_runs_after_a_host_cancel(
    fetch: _Fetch, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting = _waiting_for_the_lock(monkeypatch)
    fetch.hold()
    holder = _Job(lambda check: restore_freed(_ws(fetch), cancel_check=check))
    assert fetch.started.wait(30)
    job = SimpleNamespace(held=None, config={"everything": False})
    waiter = _Job(lambda check: run_restore(_ws(fetch), cast(Job, job), check))
    assert waiting.wait(30)
    job.config = {"everything": True}  # the host pressed Get originals back
    everything = _hold_the_next_download(fetch, monkeypatch)
    holder.stop.set()
    fetch.go.set()
    assert holder.end() == [CancelledProgress]
    assert everything.started.wait(30)
    during = _guest_play(fetch)
    everything.go.set()

    assert waiter.end() == []
    assert fetch.downloads == 2 and fetch.here
    # The host's Get originals back is a fetch by the host: a guest waits for it.
    assert during is SourceRestoringError


def _hold_the_next_download(fetch: _Fetch, monkeypatch: pytest.MonkeyPatch) -> _Fetch:
    """Hold the download after the one under way; its ``started`` and ``go`` are returned."""
    gate = _Fetch(fetch.path)
    under_way = fetch.downloads
    real = fetch.download

    def download(
        project_file: Path, paths: set[str], cancel_check: Callable[[], bool] | None
    ) -> str:
        if fetch.downloads >= under_way:
            gate.started.set()
            assert gate.go.wait(30)
        return real(project_file, paths, cancel_check)

    monkeypatch.setattr(restore_on_demand, "_restore", download)
    return gate


def test_a_host_cancel_between_the_request_and_the_fetch_job_stops_the_job(
    fetch: _Fetch,
) -> None:
    assert _guest_play(fetch) is SourceRestoringError  # asks for the fetch job
    _cancel_a_host_fetch(fetch)  # the host cancels before that job begins

    late = _Job(lambda check: run_restore_job(_ws(fetch), check))

    assert late.end() == [CancelledProgress]
    assert fetch.downloads == 1 and not fetch.here


def test_a_play_resent_after_a_guests_own_cancel_does_not_fetch_again(fetch: _Fetch) -> None:
    fetch.hold()
    export = _guest_job(fetch, "share:editor")
    assert fetch.started.wait(30)
    # The guest pressed Play while their export downloaded; the page resends that request.
    assert _guest_play(fetch, "share:editor", play="press-one-01") is SourceRestoringError
    export.stop.set()
    fetch.go.set()
    assert export.end() == [CancelledProgress]

    assert _guest_play(fetch, "share:editor", play="press-one-01") is SourceCancelledError
    assert _guest_play(fetch, "share:editor") is SourceCancelledError
    assert _guest_play(fetch, "share:editor", play="../../not-an-id") is SourceCancelledError
    assert fetch.jobs_asked == 1

    assert _guest_play(fetch, "share:editor", play="press-two-02") is SourceRestoringError
    assert fetch.jobs_asked == 2


def test_a_link_remembers_only_its_latest_play_ids(fetch: _Fetch) -> None:
    for press in range(50):
        _guest_play(fetch, "share:editor", play=f"press-{press:04d}")

    remembered = restore_on_demand._plays[(fetch.path, "share:editor")]
    assert list(remembered) == [f"press-{press:04d}" for press in range(42, 50)]


def test_a_press_from_before_a_links_cancel_stays_old_however_many_presses_follow(
    fetch: _Fetch,
) -> None:
    presses = [f"press-{press:04d}" for press in range(8)]
    for press in presses:
        assert _guest_play(fetch, "share:editor", play=press) is SourceRestoringError
    _cancel_a_guest_job(fetch, "share:editor")
    # A new press undoes that cancel; it must not push the oldest press out of memory.
    assert _guest_play(fetch, "share:editor", play="press-new-01") is SourceRestoringError
    _cancel_a_guest_job(fetch, "share:editor")

    assert _guest_play(fetch, "share:editor", play=presses[0]) is SourceCancelledError
