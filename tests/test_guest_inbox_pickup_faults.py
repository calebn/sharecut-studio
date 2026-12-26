"""Pickup fails safe: another episode, broken stores and a faulty broker never refuse (#5268)."""

from __future__ import annotations

import contextlib
import json
import os
import random
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from tests.guest_inbox_host import RECOVERY_PK, seal_upload
from tests.guest_inbox_rig import PCM, Rig, inbox_transport, make_rig

from podcast_mcp.engines.guest_inbox import (
    Closed,
    GuestWithdrew,
    HostLanded,
    HostNeedsReview,
    HostRefused,
    NeedsReview,
    PartStaged,
    Saved,
)
from podcast_mcp.engines.guest_inbox_host_port import (
    BrokerDenied,
    BrokerError,
    BrokerUnavailable,
    Page,
)
from podcast_mcp.engines.guest_inbox_wire import (
    ROOM_TONE_TAKE_INDEX,
    CapabilityId,
    encode_header,
    part_object_name,
    sha256,
)
from podcast_mcp.models import load_project
from podcast_mcp.services.record.inbox import download
from podcast_mcp.services.record.inbox import pickup as pickup_module
from podcast_mcp.services.record.inbox.facts import FactsUnreadable
from podcast_mcp.services.record.inbox.outcomes import (
    About,
    Deferred,
    Elsewhere,
    InReview,
    NotSetUp,
    PickupBusy,
    Refused,
    SavedToProject,
    Unmatched,
    Waiting,
)
from podcast_mcp.services.record.landing import RecordLandingError, RecordLandingService
from podcast_mcp.services.record.upload import RecordUploadError, RecordUploadStore
from podcast_mcp.util.coded_error import HostSetupError
from test_record_landing import _cmd

__all__ = ["inbox_transport"]
pytestmark = pytest.mark.usefixtures("inbox_transport")


@pytest.fixture
def rig(minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return make_rig(minimal_project, sample_wav, monkeypatch)


def refusals(rig: Rig) -> list:
    return [event for _ref, event in rig.broker.reports if isinstance(event, HostRefused)]


def test_nothing_is_asked_of_the_broker_before_a_key_exists(rig: Rig) -> None:
    rig.stage()
    rig.keys.path.unlink()
    rig.broker.before = lambda *_: pytest.fail("broker called")

    assert rig.service().pickup_once(rig.workspace()) == NotSetUp()


HOLDER = """
import sys
from pathlib import Path
from podcast_mcp.util.file_locks import exclusive_file_lock
with exclusive_file_lock(Path(sys.argv[1])):
    print("held", flush=True)
    sys.stdin.readline()
"""


def test_a_second_process_is_busy(rig: Rig) -> None:
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(rig.keys.folder / "pickup.lock")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline() == "held\n"
        rig.stage()
        assert rig.service().pickup_once(rig.workspace()) == PickupBusy()
        assert rig.broker.reports == []
    finally:
        holder.kill()
        holder.wait(timeout=30)


@pytest.mark.parametrize("capability", [True, False], ids=["capability", "no_capability"])
def test_another_episodes_envelope_gets_no_report(rig: Rig, capability: bool) -> None:
    rig.stage(session_id="other-episode")
    next(rig.capabilities.folder.glob("*.json")).unlink()
    if capability:
        replace(rig, session_id="other-episode").add_capability()

    assert rig.pickup() == [Elsewhere()]
    assert rig.broker.reports == []
    assert [name for _ref, name in rig.broker.fetched if name.startswith("p")] == []


def test_without_a_capability_row_the_host_is_asked(rig: Rig) -> None:
    ref = rig.stage()
    next(rig.capabilities.folder.glob("*.json")).unlink()

    assert rig.pickup() == [InReview("recovered")]
    assert rig.pickup() == [InReview("recovered")]

    assert [type(event) for _ref, event in rig.broker.reports] == [HostNeedsReview]
    assert rig.segments() == []
    assert isinstance(rig.broker.state(ref), NeedsReview)


def test_a_missing_key_is_reported_only_for_a_capability_this_project_knows(rig: Rig) -> None:
    rig.stage()
    data = json.loads(rig.keys.path.read_text())
    data["generations"] = {}
    rig.keys.path.write_text(json.dumps(data))

    assert rig.pickup() == [InReview("no_key")]


@pytest.mark.parametrize("missing", ["take", "person"])
def test_a_take_or_person_missing_from_the_session_is_review_not_refusal(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    rig.stage(take_index=0)
    from podcast_mcp.services.record.inbox import facts

    state = facts.session_state

    def without(project, session_id):
        snap = state(project, session_id)
        assert snap is not None
        if missing == "take":
            return snap.model_copy(update={"takes": []})
        return snap.model_copy(
            update={"participants": [p for p in snap.participants if p.participant_id != rig.guest]}
        )

    monkeypatch.setattr(facts, "session_state", without)

    assert rig.pickup() == [InReview("unknown_session")]
    assert refusals(rig) == []


def test_an_open_take_waits(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make_rig(minimal_project, sample_wav, monkeypatch, stop=False)
    rig.stage()

    assert rig.pickup() == [Deferred("take_open")]
    assert rig.broker.reports == []


def test_a_full_disk_waits(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    rig.stage()
    usage = shutil.disk_usage(rig.project_file.parent)
    monkeypatch.setattr(download.shutil, "disk_usage", lambda _p: usage._replace(free=len(PCM)))

    assert rig.pickup() == [Deferred("disk_full")]
    assert rig.broker.reports == []


def test_a_listing_that_disagrees_with_its_header_waits(rig: Rig) -> None:
    ref = rig.stage()
    del rig.broker.attempts[ref].digests[part_object_name(0)]

    assert rig.pickup() == [Deferred("listing_damaged")]
    assert rig.broker.reports == []


def tamper(rig: Rig, ref, data: bytes, *, broker_agrees: bool) -> None:
    attempt = rig.broker.attempts[ref]
    attempt.objects[part_object_name(0)] = data
    if broker_agrees:
        attempt.digests[part_object_name(0)] = PartStaged(len(data), sha256(data))


@pytest.mark.parametrize("broker_agrees", [True, False])
def test_a_tampered_part_is_refused_only_when_the_broker_holds_those_bytes(
    rig: Rig, broker_agrees: bool
) -> None:
    ref = rig.stage()
    original = rig.broker.attempts[ref].objects[part_object_name(0)]
    tamper(rig, ref, bytes([original[0] ^ 1]) + original[1:], broker_agrees=broker_agrees)

    want = Refused("bad_digest") if broker_agrees else InReview("refetch")
    assert rig.pickup() == [want]

    assert [name for _ref, name in rig.broker.fetched].count(part_object_name(0)) == 2
    assert rig.segments() == [] and rig.staged_files() == []
    assert isinstance(rig.broker.state(ref), Closed if broker_agrees else NeedsReview)


def test_a_land_that_fails_is_reviewed_and_landed_on_a_later_pass(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = rig.stage()

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise RecordLandingError("no room on the timeline")

    with monkeypatch.context() as patch:
        patch.setattr(RecordLandingService, "land", refuse)
        assert rig.pickup() == [InReview("land_failed")]
    rig.broker.fetched.clear()

    assert rig.pickup() == [SavedToProject()]
    assert rig.broker.fetched == []
    assert isinstance(rig.broker.state(ref), Saved)


def test_room_tone_waits_for_the_first_take_without_an_event(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.stage(take_index=ROOM_TONE_TAKE_INDEX)
    monkeypatch.setattr(RecordLandingService, "land", lambda *_a, **_k: {"clips": []})
    monkeypatch.setattr(RecordLandingService, "room_tone_waits_for_first_take", lambda _s, _p: True)

    assert rig.pickup() == [Waiting("room_tone_first_take")]
    assert not any(isinstance(e, HostLanded | HostNeedsReview) for _r, e in rig.broker.reports)


def test_keepers_are_picked_up_before_room_tone(rig: Rig) -> None:
    room_tone = rig.stage(take_index=ROOM_TONE_TAKE_INDEX)
    keeper = rig.stage()

    result = rig.service().pickup_once(rig.workspace())

    assert [ref for ref, _outcome in result.results] == [keeper, room_tone]


def break_keys(rig: Rig) -> Path:
    rig.keys.path.write_text("{")
    return rig.keys.path


def open_keys(rig: Rig) -> Path:
    rig.keys.path.chmod(0o644)
    return rig.keys.path


def newer_keys(rig: Rig) -> Path:
    data = json.loads(rig.keys.path.read_text())
    rig.keys.path.write_text(json.dumps({**data, "version": 9}))
    return rig.keys.path


def break_capability(rig: Rig) -> Path:
    path = next(rig.capabilities.folder.glob("*.json"))
    path.write_text("{")
    return path


def break_summaries(rig: Rig) -> Path:
    path = load_project(rig.project_file).workspace_path() / "artifacts"
    path = path / "record_session_summaries.json"
    path.write_text("{")
    return path


@pytest.mark.parametrize("fault", [break_keys, open_keys, newer_keys, break_summaries])
def test_an_unreadable_store_stops_the_pass_and_changes_nothing(
    rig: Rig, fault: Callable[[Rig], Path]
) -> None:
    if fault is open_keys and os.name != "posix":
        pytest.skip("POSIX file modes")
    rig.stage()
    path = fault(rig)
    before = path.read_bytes()

    with pytest.raises((HostSetupError, FactsUnreadable)):
        rig.pickup()

    assert rig.broker.reports == []
    assert path.read_bytes() == before


def test_an_unreadable_capability_row_defers_only_that_envelope(rig: Rig) -> None:
    rig.stage()
    path = break_capability(rig)

    assert rig.pickup() == [Deferred("capability_unreadable")]
    assert rig.broker.reports == [] and path.read_text() == "{"


def three_envelopes(rig: Rig) -> list:
    refs = []
    for index in range(3):
        if index:
            rig.room.submit(_cmd("Start"), now_wall_ms=index * 10_000)
            rig.room.submit(_cmd("Stop"), now_wall_ms=index * 10_000 + 3_000)
    next(rig.capabilities.folder.glob("*.json")).unlink()
    rig.add_capability(takes=(0, 1, 2))
    for index in range(3):
        refs.append(rig.stage(take_index=index, ck=bytes([index + 1]) * 32))
    return refs


class Faults:
    """Raise on the *n*-th call across the broker and the upload store."""

    def __init__(self, rig: Rig, patch: pytest.MonkeyPatch, n: int, error: Exception) -> None:
        self.left, self.error, self.hit = n, error, False
        rig.broker.before = lambda *_: self.tick(BrokerUnavailable("down"))
        for name in ("put_part", "mark_file", "mark_landed"):
            patch.setattr(RecordUploadStore, name, self.wrap(getattr(RecordUploadStore, name)))

    def tick(self, error: Exception) -> None:
        self.left -= 1
        if self.left == 0:
            self.hit = True
            raise error

    def wrap(self, call: Callable) -> Callable:
        def wrapped(*args: object, **kwargs: object):
            self.tick(self.error)
            return call(*args, **kwargs)

        return wrapped


@pytest.mark.parametrize("error", [sqlite3.OperationalError("disk I/O"), BrokerDenied("no")])
def test_failing_each_call_in_turn_never_refuses_and_ends_saved(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    refs = three_envelopes(rig)
    n = 0
    hit = True
    while hit:
        n += 1
        assert n < 100
        with monkeypatch.context() as patch:
            faults = Faults(rig, patch, n, error)
            with contextlib.suppress(sqlite3.Error, BrokerError):
                rig.pickup()
            hit = faults.hit
        rig.broker.before = None
        assert refusals(rig) == []
    rig.pickup()

    assert all(isinstance(rig.broker.state(ref), Saved) for ref in refs)
    assert len(rig.clips()) == 3 and rig.staged_files() == []


def landed_digests(rig: Rig) -> set[str]:
    return {row["file_sha256"] for row in rig.segments() if row["landed"]}


@pytest.mark.parametrize("seed", range(12))
def test_random_events_and_faults_never_break_the_two_promises(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    """A saved proof only with a landed row of that digest; no refusal from a fault."""
    random_ = random.Random(seed)
    upload = rig.seal()
    upload.stage(rig.broker)
    digest = sha256(upload.wav).hex()
    decided = False
    broker_report = rig.broker.report

    def report(at, event):
        if isinstance(event, HostLanded):
            assert digest in landed_digests(rig)
        if isinstance(event, HostRefused):
            assert decided, event
        return broker_report(at, event)

    monkeypatch.setattr(rig.broker, "report", report)

    def die() -> None:
        raise BrokerUnavailable("down")

    def decide() -> None:
        nonlocal decided
        decided = True
        rig.uploader().tombstone_take(rig.session_id, 0)

    def direct() -> None:
        if not decided:
            rig.direct_upload()

    calls = {"list", "fetch", "report"}
    for _round in range(6):
        with monkeypatch.context() as patch:
            action = random_.choice(["none", "fault", "fault", "direct", "decide", "land", "tick"])
            if action == "fault":
                broken = random_.choice(sorted(calls))
                hook = random_.choice(["before", "after"])
                setattr(rig.broker, hook, _fail_call(broken))
            elif action == "direct":
                direct()
            elif action == "decide" and random_.random() < 0.4:
                decide()
            elif action == "land":
                patch.setattr(pickup_module, "land_acked", _disk_error)
            elif action == "tick":
                rig.broker.now_ns += random_.randrange(1, 4) * 86_400_000_000_000
            with contextlib.suppress(BrokerUnavailable, OSError):
                rig.pickup()
        rig.broker.before = rig.broker.after = None


def _fail_call(broken: str) -> Callable[..., None]:
    def fault(call: str, *_: object) -> None:
        if call == broken:
            raise BrokerUnavailable("down")

    return fault


def _disk_error(*_args: object) -> None:
    raise OSError("disk")


@pytest.mark.parametrize(
    ("change", "want"),
    [("object_gone", Deferred("object_gone")), ("upload_busy", Deferred("upload_refused"))],
)
def test_a_missing_object_or_a_busy_upload_waits(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, change: str, want: Deferred
) -> None:
    ref = rig.stage()
    if change == "object_gone":
        del rig.broker.attempts[ref].objects[part_object_name(0)]
    else:

        def busy(*_args: object) -> None:
            raise RecordUploadError("upload in progress")

        monkeypatch.setattr(pickup_module, "store_verified_file", busy)

    assert rig.pickup() == [want]
    assert refusals(rig) == [] and rig.staged_files() == []


@pytest.mark.parametrize(
    ("damage", "want"),
    [("transfer", InReview("refetch")), ("content", InReview("no_key"))],
)
def test_a_manifest_that_cannot_be_read_is_reviewed(rig: Rig, damage: str, want: InReview) -> None:
    ref = rig.stage()
    attempt = rig.broker.attempts[ref]
    bad = b"\x00" * len(attempt.objects["m.bin"])
    attempt.objects["m.bin"] = bad
    if damage == "content":
        attempt.digests["m.bin"] = PartStaged(len(bad), sha256(bad))

    assert rig.pickup() == [want]
    assert refusals(rig) == []


def test_a_listing_under_the_wrong_name_waits(rig: Rig) -> None:
    ref = rig.stage()
    rig.broker.attempts[ref].header = encode_header(rig.seal(ck=b"z" * 32).header)

    assert rig.pickup() == [Deferred("listing_damaged")]


def test_a_bed_the_host_already_holds_waits_for_the_host(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.stage(take_index=ROOM_TONE_TAKE_INDEX)

    def hold(service: RecordLandingService) -> dict:
        upload = rig.uploader()
        [row] = upload.room_tone_status(session_id=rig.session_id)
        upload.mark_land_held(
            session_id=rig.session_id,
            participant_id=rig.guest,
            file_sha256=row["file_sha256"],
            reason="room_tone_replace_needed",
        )
        return {"clips": []}

    monkeypatch.setattr(RecordLandingService, "land", hold)

    assert rig.pickup() == [Waiting("room_tone_host")]
    assert not any(isinstance(e, HostLanded | HostNeedsReview) for _r, e in rig.broker.reports)


def test_a_broker_that_repeats_a_cursor_ends_the_pass(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def same_page(cursor: str | None = None) -> Page:
        calls.append(cursor)
        assert len(calls) < 10, "the pass follows the same cursor forever"
        return Page((), "same")

    monkeypatch.setattr(rig.broker, "list_attempts", same_page)

    with pytest.raises(BrokerUnavailable):
        rig.pickup()


@pytest.mark.parametrize("capability", [True, False], ids=["capability", "no_capability"])
def test_a_damaged_key_generation_leaves_the_other_envelopes_alone(
    rig: Rig, capability: bool
) -> None:
    old = rig.keys.add(bytes(range(96, 128)), bytes(range(128, 160)), RECOVERY_PK)
    other = seal_upload(
        old,
        PCM,
        session_id=rig.session_id,
        participant_id=rig.guest,
        capability_id=CapabilityId(b"d" * 16),
    )
    other_ref = other.stage(rig.broker)
    if capability:
        rig.capabilities.add(
            replace(
                rig.capability_row(),
                capability_id=CapabilityId(b"d" * 16),
                inbox_key_id=old.key_id,
            )
        )
    good = rig.stage()
    data = json.loads(rig.keys.path.read_text())
    data["generations"][old.key_id.hex()]["link_root"] = "00" * 32
    rig.keys.path.write_text(json.dumps(data))

    result = rig.service().pickup_once(rig.workspace())

    outcomes = dict(result.results)
    assert outcomes[good] == SavedToProject()
    why = "capability_unreadable" if capability else "key_unreadable"
    assert outcomes[other_ref] == Deferred(why)


def test_an_envelope_that_does_not_open_stays_unmatched(rig: Rig) -> None:
    rig.stage(session_id="other-episode")
    next(rig.capabilities.folder.glob("*.json")).unlink()
    data = json.loads(rig.keys.path.read_text())
    data["generations"] = {}
    rig.keys.path.write_text(json.dumps(data))

    assert rig.pickup() == [Unmatched()]


def test_a_review_the_broker_answers_as_closed_is_not_staged(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = rig.stage()
    next(rig.capabilities.folder.glob("*.json")).unlink()
    answer = rig.broker.report

    def withdraws_first(where, event):
        rig.broker.apply(ref, GuestWithdrew())
        return answer(where, event)

    monkeypatch.setattr(rig.broker, "report", withdraws_first)

    assert rig.pickup() == [Deferred("not_staged")]


def test_a_recovered_envelope_names_its_person(rig: Rig) -> None:
    rig.stage()
    next(rig.capabilities.folder.glob("*.json")).unlink()

    (outcome,) = rig.pickup()

    assert isinstance(outcome, InReview)
    assert outcome.about == About(rig.session_id, rig.guest, 0)
    assert not outcome.already_landed


def test_a_recovered_envelope_already_in_the_episode_says_so(rig: Rig) -> None:
    rig.stage()
    assert rig.pickup() == [SavedToProject()]
    next(rig.capabilities.folder.glob("*.json")).unlink()
    rig.stage()

    (outcome,) = rig.pickup()

    assert isinstance(outcome, InReview) and outcome.already_landed
