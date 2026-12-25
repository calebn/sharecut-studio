"""``pickup_once`` against a fake broker: import once, land, acknowledge (#5268)."""

from __future__ import annotations

import pickle
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from tests.guest_inbox_rig import Rig, inbox_transport, make_rig

from podcast_mcp.engines.guest_inbox import (
    Closed,
    HostFetched,
    HostLanded,
    HostRefused,
    PickedUp,
    Saved,
)
from podcast_mcp.engines.guest_inbox_capability import NS_PER_DAY
from podcast_mcp.engines.guest_inbox_host_port import AttemptRef, BrokerUnavailable
from podcast_mcp.engines.guest_inbox_wire import (
    MANIFEST_OBJECT,
    PCM_PART_BYTES,
    part_object_name,
    saved_mac_for,
    sha256,
)
from podcast_mcp.services.record import upload_verified
from podcast_mcp.services.record.inbox import pickup as pickup_module
from podcast_mcp.services.record.inbox.outcomes import Deferred, SavedToProject
from podcast_mcp.services.record.landing import RecordLandingService

__all__ = ["inbox_transport"]
pytestmark = pytest.mark.usefixtures("inbox_transport")


@pytest.fixture
def rig(minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return make_rig(minimal_project, sample_wav, monkeypatch)


def test_a_staged_envelope_lands_once_and_is_saved(rig: Rig) -> None:
    ref = rig.stage()

    assert rig.pickup() == [SavedToProject()]

    assert len(rig.clips()) == 1
    assert isinstance(rig.broker.state(ref), Saved)
    assert rig.broker.attempts[ref].objects == {}
    assert rig.staged_files() == []
    [row] = rig.segments()
    assert row["landed"]
    assert rig.pickup() == []


def test_a_landing_between_pages_skips_no_envelope(rig: Rig) -> None:
    rig.broker.page_size = 1
    uploads = [rig.seal(segment_index=n, ck=bytes([n + 1]) * 32) for n in range(3)]
    refs = [upload.stage(rig.broker) for upload in uploads]
    first = uploads[0]
    mac = saved_mac_for(first.link_secret, first.header.envelope_id, sha256(first.wav))
    listed: list[str | None] = []

    def land_the_first(call: str, _ref: object, cursor: object) -> None:
        if call != "list":
            return
        listed.append(cursor if isinstance(cursor, str) else None)
        if cursor is None:
            rig.broker.apply(refs[0], HostLanded(mac))

    rig.broker.after = land_the_first
    outcomes = rig.pickup()

    assert len(listed) == 3 and len(outcomes) == 3
    assert {ref for ref, _event in rig.broker.reports} >= set(refs[1:])


class Killed(BaseException):
    """Simulates the process dying. Nothing catches it."""


def die(*_args: object, **_kwargs: object) -> None:
    raise Killed


TWO_AND_A_BIT = bytes(range(256)) * (PCM_PART_BYTES * 2 // 256) + bytes(1_000)


def fetched_parts(rig: Rig) -> int:
    return sum(name != MANIFEST_OBJECT for _ref, name in rig.broker.fetched)


def assert_done(rig: Rig, ref: AttemptRef) -> None:
    assert len(rig.clips()) == 1
    assert isinstance(rig.broker.state(ref), Saved)
    assert rig.broker.attempts[ref].objects == {}
    assert rig.staged_files() == []


def on_report(rig: Rig, kind: type, hook: str = "before", error: object = die) -> None:
    def fault(call: str, _ref: object, detail: object) -> None:
        if call == "report" and isinstance(detail, kind):
            setattr(rig.broker, hook, None)
            error()

    setattr(rig.broker, hook, fault)


def crash_some_parts_downloaded(rig: Rig, patch: pytest.MonkeyPatch) -> None:
    def fault(call: str, _ref: object, detail: object) -> None:
        if call == "fetch" and detail == part_object_name(2):
            rig.broker.before = None
            die()

    rig.broker.before = fault


def crash_after_host_fetched(rig: Rig, patch: pytest.MonkeyPatch) -> None:
    on_report(rig, HostFetched, "after")


def crash_before_the_rows(rig: Rig, patch: pytest.MonkeyPatch) -> None:
    patch.setattr(upload_verified, "_write_rows", die)


def crash_before_land(rig: Rig, patch: pytest.MonkeyPatch) -> None:
    patch.setattr(pickup_module, "land_acked", die)


def crash_after_the_commit(rig: Rig, patch: pytest.MonkeyPatch) -> None:
    patch.setattr(RecordLandingService, "_settle_land", die)


def crash_before_the_report(rig: Rig, patch: pytest.MonkeyPatch) -> None:
    on_report(rig, HostLanded)


CRASHES = [
    (crash_some_parts_downloaded, True),
    (crash_after_host_fetched, True),
    (crash_before_the_rows, True),
    (crash_before_land, False),
    (crash_after_the_commit, False),
    (crash_before_the_report, False),
]


@pytest.mark.parametrize(("crash", "fetches_again"), CRASHES, ids=[c[0].__name__ for c in CRASHES])
def test_a_crash_is_resumed_by_the_next_pass(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, crash, fetches_again: bool
) -> None:
    ref = rig.stage(TWO_AND_A_BIT)
    with monkeypatch.context() as patch:
        crash(rig, patch)
        with pytest.raises(Killed):
            rig.pickup()
    rig.broker.before = rig.broker.after = None
    before = fetched_parts(rig)

    assert rig.pickup() == [SavedToProject()]

    assert (fetched_parts(rig) - before == 3) is fetches_again
    assert fetches_again or fetched_parts(rig) == before
    assert_done(rig, ref)


def test_resuming_a_picked_up_envelope_does_not_extend_its_expiry(rig: Rig) -> None:
    ref = rig.stage()
    expires = rig.broker.state(ref).expires_ns
    on_report(rig, HostFetched, "after")
    with pytest.raises(Killed):
        rig.pickup()
    rig.broker.now_ns += NS_PER_DAY

    state = rig.broker.state(ref)

    assert isinstance(state, PickedUp) and state.expires_ns == expires


def test_a_landed_file_is_saved_even_after_the_envelope_expired(rig: Rig) -> None:
    ref = rig.stage()
    on_report(rig, HostLanded)
    with pytest.raises(Killed):
        rig.pickup()
    rig.broker.now_ns += 15 * NS_PER_DAY
    assert isinstance(rig.broker.state(ref), Closed)

    assert rig.pickup() == [SavedToProject()]
    assert_done(rig, ref)


def _lost() -> None:
    raise BrokerUnavailable("reply lost")


def test_a_lost_saved_reply_is_not_an_error(rig: Rig) -> None:
    ref = rig.stage()
    on_report(rig, HostLanded, "after", _lost)
    with pytest.raises(BrokerUnavailable):
        rig.pickup()

    assert rig.pickup() == []
    assert_done(rig, ref)


def test_a_lost_refusal_reply_stores_nothing_again(rig: Rig) -> None:
    ref = rig.stage()
    rig.uploader().tombstone_take(rig.session_id, 0)
    on_report(rig, HostRefused, "after", _lost)
    with pytest.raises(BrokerUnavailable):
        rig.pickup()

    assert rig.pickup() == [Deferred("not_staged")]

    assert rig.segments() == [] and rig.clips() == []
    assert isinstance(rig.broker.state(ref), Closed)


KILLED_PASS = """
import os, pickle, signal, sys
from pathlib import Path
sys.path[:0] = [sys.argv[1], sys.argv[1] + "/tests"]
from tests.guest_inbox_fake_broker import FakeBroker
from tests.guest_inbox_host import FakeRevocations
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.record.inbox.capabilities import FileCapabilities
from podcast_mcp.services.record.inbox.keys import FileInboxKeys
from podcast_mcp.services.record.inbox.pickup import InboxPickup

upload = pickle.loads(Path(sys.argv[3]).read_bytes())
broker = FakeBroker()
upload.stage(broker)

def kill(call, _ref, detail):
    if call == "fetch" and detail == "p00002.bin":
        os.kill(os.getpid(), signal.SIGKILL)

broker.before = kill
keys = FileInboxKeys()
InboxPickup(broker, keys, FileCapabilities(keys), FakeRevocations()).pickup_once(
    ProjectWorkspace.open(Path(sys.argv[2]))
)
"""


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL")
def test_a_killed_process_leaves_only_staging_which_the_next_pass_sweeps(
    rig: Rig, tmp_path: Path
) -> None:
    upload = rig.seal(TWO_AND_A_BIT)
    sealed = tmp_path / "sealed.pickle"
    sealed.write_bytes(pickle.dumps(upload))
    repo = Path(__file__).resolve().parents[1]
    killed = subprocess.run(
        [sys.executable, "-c", KILLED_PASS, str(repo), str(rig.project_file), str(sealed)],
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert killed.returncode == -signal.SIGKILL, killed.stderr
    assert [p.name for p in rig.staged_files()] != []
    assert rig.segments() == []
    ref = upload.stage(rig.broker)

    assert rig.pickup() == [SavedToProject()]
    assert_done(rig, ref)
