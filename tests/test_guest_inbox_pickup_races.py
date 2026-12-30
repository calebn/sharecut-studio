"""Pickup beside direct uploads and host decisions: nothing is replaced or forced in (#5268)."""

from __future__ import annotations

import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from tests.guest_inbox_rig import PCM, Rig, inbox_transport, make_rig

from podcast_mcp.engines.guest_inbox import (
    Closed,
    GuestWithdrew,
    HostFetched,
    NeedsReview,
    Revoked,
    Saved,
)
from podcast_mcp.engines.guest_inbox_capability import Revocation
from podcast_mcp.engines.guest_inbox_host_port import AttemptRef
from podcast_mcp.engines.guest_inbox_wire import ROOM_TONE_TAKE_INDEX, encode_header
from podcast_mcp.models import load_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import SessionSuggestionService
from podcast_mcp.services.record.inbox import pickup as pickup_module
from podcast_mcp.services.record.inbox.outcomes import (
    Deferred,
    InReview,
    Refused,
    SavedToProject,
)
from podcast_mcp.services.record.landing import RecordLandingError, RecordLandingService
from podcast_mcp.services.record.upload import sha256_hex
from podcast_mcp.util.wav import pcm_wav_header
from test_record_landing import _cmd

__all__ = ["inbox_transport"]
pytestmark = pytest.mark.usefixtures("inbox_transport")

OTHER = bytes(i % 7 for i in range(96_000))
ROOM_TONE = {"take_index": ROOM_TONE_TAKE_INDEX}


@pytest.fixture
def rig(minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return make_rig(minimal_project, sample_wav, monkeypatch)


NEWER_BED = """
import sys
from podcast_mcp.models import load_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.record.upload import RecordUploadService, UploadPartOptions, sha256_hex
from podcast_mcp.util.wav import pcm_wav_header
data = bytes(i % 7 for i in range(96_000))
RecordUploadService(load_project(sys.argv[1])).ingest_part(
    session_id=sys.argv[2], take_index=0, participant_id=sys.argv[3], segment_index=0,
    part_seq=0, data=data, digest=sha256_hex(data), final=True,
    file_sha256=sha256_hex(pcm_wav_header(len(data)) + data),
    options=UploadPartOptions(kind="room_tone"),
)
"""


def newer_bed_from_another_process(rig: Rig) -> None:
    subprocess.run(
        [sys.executable, "-c", NEWER_BED, str(rig.project_file), rig.session_id, rig.guest],
        check=True,
        timeout=60,
    )


def bed_on_disk(rig: Rig) -> bytes:
    key = (rig.session_id, ROOM_TONE_TAKE_INDEX, rig.guest, 0)
    return rig.uploader().acked_wav(*key).read_bytes()


def during_download(rig: Rig, act: Callable[[], object]) -> None:
    def fault(call: str, _ref: object, detail: object) -> None:
        if call == "fetch" and detail == "p00000.bin":
            rig.broker.after = None
            act()

    rig.broker.after = fault


def before_the_store(patch: pytest.MonkeyPatch, act: Callable[[], object]) -> None:
    store = pickup_module.store_verified_file

    def racing(*args: object):
        act()
        return store(*args)

    patch.setattr(pickup_module, "store_verified_file", racing)


def before_the_land(patch: pytest.MonkeyPatch, act: Callable[[], object]) -> None:
    land = pickup_module.InboxPickup._land

    def racing(*args: object):
        act()
        return land(*args)

    patch.setattr(pickup_module.InboxPickup, "_land", racing)


@pytest.mark.parametrize("when", ["before", "during_download", "before_store"])
def test_a_newer_room_tone_is_never_overwritten(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    ref = rig.stage(**ROOM_TONE)

    def act() -> None:
        newer_bed_from_another_process(rig)

    if when == "before":
        act()
    elif when == "during_download":
        during_download(rig, act)
    else:
        before_the_store(monkeypatch, act)

    assert rig.pickup() == [InReview("landed_different")]

    assert bed_on_disk(rig) == pcm_wav_header(len(OTHER)) + OTHER
    assert isinstance(rig.broker.state(ref), NeedsReview)
    assert rig.staged_files() == []


def discard(rig: Rig) -> None:
    rig.uploader().tombstone_take(rig.session_id, 0)


def remove(rig: Rig) -> None:
    """After the broker had the upload whole: the removal does not reach back to it."""
    rig.room.submit(
        _cmd("RemoveParticipant", payload={"participant_id": rig.guest}),
        now_wall_ms=rig.broker.now_ns // 1_000_000 + 1,
    )


def withdraw_consent(rig: Rig) -> None:
    rig.revocations.facts.append(Revocation("consent", rig.broker.now_ns, 1))


DECISIONS = [
    (discard, "take_discarded"),
    (withdraw_consent, "consent_withdrawn"),
]


@pytest.mark.parametrize(("decide", "kind"), DECISIONS, ids=["discard", "consent"])
@pytest.mark.parametrize("when", ["during_download", "before_land"])
def test_a_host_decision_during_a_pass_keeps_the_audio_out(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, decide, kind: str, when: str
) -> None:
    ref = rig.stage()
    if when == "during_download":
        during_download(rig, lambda: decide(rig))
    else:
        before_the_land(monkeypatch, lambda: decide(rig))

    assert rig.pickup() == [Refused(kind)]

    assert rig.clips() == []
    assert when != "during_download" or rig.segments() == []
    assert isinstance(rig.broker.state(ref), Closed)


@pytest.mark.parametrize(("decide", "kind"), DECISIONS, ids=["discard", "consent"])
def test_a_decision_after_landing_means_no_proof(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, decide, kind: str
) -> None:
    ref = rig.stage()
    land = pickup_module.land_acked

    def landed_then_decided(*args: object):
        outcome = land(*args)
        decide(rig)
        return outcome

    monkeypatch.setattr(pickup_module, "land_acked", landed_then_decided)

    [outcome] = rig.pickup()

    assert outcome != SavedToProject()
    assert not isinstance(rig.broker.state(ref), Saved)


@pytest.mark.parametrize("when", ["during_download", "before_land", "after_land"])
def test_a_removal_during_a_pass_lets_a_finished_upload_land(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    ref = rig.stage()
    if when == "during_download":
        during_download(rig, lambda: remove(rig))
    elif when == "before_land":
        before_the_land(monkeypatch, lambda: remove(rig))
    else:
        land = pickup_module.land_acked

        def landed_then_removed(*args: object):
            outcome = land(*args)
            remove(rig)
            return outcome

        monkeypatch.setattr(pickup_module, "land_acked", landed_then_removed)

    assert rig.pickup() == [SavedToProject()]

    assert landed_audio(rig) == [pcm_wav_header(len(PCM)) + PCM]
    assert isinstance(rig.broker.state(ref), Saved)


@pytest.mark.parametrize("when", ["after_the_last_part", "before_land"])
def test_a_guest_withdrawal_during_a_pass_keeps_the_audio_off_the_timeline(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    ref = rig.stage()

    def withdraw() -> None:
        rig.broker.apply(ref, GuestWithdrew())

    if when == "before_land":
        before_the_land(monkeypatch, withdraw)
    else:

        def fault(_call: str, _ref: object, event: object) -> None:
            if isinstance(event, HostFetched):
                rig.broker.before = None
                withdraw()

        rig.broker.before = fault

    assert rig.pickup() == [Deferred("not_staged")]
    assert rig.pickup() == [Deferred("not_staged")]

    assert rig.clips() == []
    assert when != "after_the_last_part" or rig.segments() == []
    state = rig.broker.state(ref)
    assert isinstance(state, Closed) and state.cause == "withdrawn"
    assert rig.staged_files() == []


def land_direct(rig: Rig) -> None:
    RecordLandingService(rig.workspace(), session_id=rig.session_id).land()


def direct(rig: Rig) -> None:
    rig.direct_upload()
    land_direct(rig)


@pytest.mark.parametrize("when", ["before", "during_download", "before_store", "after"])
def test_the_same_file_sent_directly_lands_once(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    ref = rig.stage()
    if when == "before":
        direct(rig)
    elif when == "during_download":
        during_download(rig, lambda: direct(rig))
    elif when == "before_store":
        before_the_store(monkeypatch, lambda: rig.direct_upload())

    assert rig.pickup() == [SavedToProject()]
    if when == "after":
        direct(rig)

    assert len(rig.clips()) == 1
    assert isinstance(rig.broker.state(ref), Saved)
    assert list(rig.uploader()._root.rglob("*.part")) == []


def test_a_direct_landing_proves_an_upload_still_in_progress(rig: Rig) -> None:
    upload = rig.seal()
    ref = rig.broker.start(encode_header(upload.header))
    assert rig.pickup() == [Deferred("not_staged")]
    direct(rig)
    rig.broker.fetched.clear()

    assert rig.pickup() == [SavedToProject()]

    assert rig.broker.fetched == []
    assert isinstance(rig.broker.state(ref), Saved)


@pytest.mark.parametrize("decision", ["accept", "skip"])
def test_a_staged_suggestion_releases_the_guest_copy_and_keeps_its_audio(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch, decision: str
) -> None:
    rig = make_rig(
        minimal_project, sample_wav, monkeypatch, target={"kind": "insert", "at_sec": 0.5}
    )
    ref = rig.stage()

    assert rig.pickup() == [SavedToProject()]
    assert isinstance(rig.broker.state(ref), Saved)
    assert rig.clips() == []
    service = SessionSuggestionService(ProjectWorkspace.open(rig.project_file))
    with write_grant(WriteGrantKind.DISPATCHER):
        getattr(service, decision)(f"ss-{rig.session_id}")

    project = load_project(rig.project_file)
    audio = list((project.workspace_path() / "raw").glob(f"*{rig.guest}*"))
    key = (rig.session_id, 0, rig.guest, 0)
    assert rig.uploader().acked_wav(*key).read_bytes() == pcm_wav_header(len(PCM)) + PCM
    assert audio and audio[0].stat().st_size > len(PCM)


def link_revoke(rig: Rig) -> None:
    rig.revocations.facts.append(Revocation("link", 0, 1))


def guest_withdraws(rig: Rig, ref: AttemptRef) -> None:
    rig.broker.apply(ref, GuestWithdrew())


STOPS = ["withdraw", "discard", "consent", "link"]


def stop(rig: Rig, ref: AttemptRef, how: str) -> None:
    if how == "withdraw":
        guest_withdraws(rig, ref)
    else:
        acts = {"discard": discard, "consent": withdraw_consent}
        acts.get(how, link_revoke)(rig)


class Died(BaseException):
    """The process dies: nothing catches it."""


def die_before_the_land(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    def dies(*_args: object) -> None:
        raise Died

    with monkeypatch.context() as patch:
        patch.setattr(pickup_module.InboxPickup, "_land", dies)
        with pytest.raises(Died):
            rig.pickup()


def landed_audio(rig: Rig) -> list[bytes]:
    project = load_project(rig.project_file)
    paths = {source.id: source.path for source in project.sources}
    return [(project.workspace_path() / paths[c.source_id]).read_bytes() for c in rig.clips()]


@pytest.mark.parametrize("how", STOPS)
def test_stopped_audio_is_not_landed_by_a_later_landing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    ref = rig.stage()
    with monkeypatch.context() as patch:
        before_the_land(patch, lambda: stop(rig, ref, how))
        rig.pickup()

    land_direct(rig)

    assert rig.clips() == []
    assert [row for row in rig.segments() if row["file_ack"]] == []
    assert not rig.uploader().acked_wav(rig.session_id, 0, rig.guest, 0).exists()


def test_the_next_envelope_does_not_bring_a_withdrawn_one_with_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    withdrawn = rig.stage()
    rig.stage(OTHER, segment_index=1)
    land = pickup_module.InboxPickup._land
    first = [True]

    def racing(*args: object):
        if first.pop() if first else False:
            guest_withdraws(rig, withdrawn)
        return land(*args)

    monkeypatch.setattr(pickup_module.InboxPickup, "_land", racing)

    assert rig.pickup() == [Deferred("not_staged"), SavedToProject()]

    land_direct(rig)
    assert landed_audio(rig) == [pcm_wav_header(len(OTHER)) + OTHER]


@pytest.mark.parametrize("how", STOPS)
def test_audio_stored_before_a_crash_stays_off_the_timeline(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    ref = rig.stage()
    die_before_the_land(rig, monkeypatch)
    stop(rig, ref, how)

    land_direct(rig)
    assert rig.clips() == []

    rig.pickup()
    land_direct(rig)

    assert rig.clips() == []
    assert not rig.uploader().acked_wav(rig.session_id, 0, rig.guest, 0).exists()


def test_a_crash_before_the_land_leaves_audio_only_pickup_can_land(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.stage()
    die_before_the_land(rig, monkeypatch)

    land_direct(rig)
    assert rig.clips() == []

    assert rig.pickup() == [SavedToProject()]
    assert len(rig.clips()) == 1
    assert list(rig.uploader()._root.rglob("*.part")) == []


def test_a_failed_land_withdrawn_later_is_never_landed(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = rig.stage()

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise RecordLandingError("no room on the timeline")

    with monkeypatch.context() as patch:
        patch.setattr(RecordLandingService, "land", refuse)
        assert rig.pickup() == [InReview("land_failed")]
    guest_withdraws(rig, ref)

    rig.pickup()
    land_direct(rig)

    assert rig.clips() == []
    assert rig.segments() == []


@pytest.mark.parametrize("how", ["withdraw", "consent"])
def test_stopping_an_envelope_keeps_what_the_direct_route_stored(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    ref = rig.stage()
    rig.direct_upload()
    before_the_land(monkeypatch, lambda: stop(rig, ref, how))
    rig.pickup()

    assert rig.uploader().acked_wav(rig.session_id, 0, rig.guest, 0).is_file()
    assert [row["file_ack"] for row in rig.segments()] == [True]


def test_sending_held_audio_directly_releases_it(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    ref = rig.stage()
    die_before_the_land(rig, monkeypatch)

    rig.direct_upload()
    guest_withdraws(rig, ref)
    rig.pickup()
    land_direct(rig)

    assert landed_audio(rig) == [pcm_wav_header(len(PCM)) + PCM]


@pytest.mark.parametrize("when", ["before", "during_download", "before_store", "before_land"])
def test_a_revoked_room_tone_is_never_brought_back(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    rig.broker.now_ns = time.time_ns() // 1_000_000 * 1_000_000
    ref = rig.stage(**ROOM_TONE)

    def revoke() -> None:
        rig.uploader().revoke_room_tone(rig.session_id, rig.guest)

    if when == "before":
        revoke()
    elif when == "during_download":
        during_download(rig, revoke)
    elif when == "before_store":
        before_the_store(monkeypatch, revoke)
    else:
        before_the_land(monkeypatch, revoke)

    assert rig.pickup() == [Refused("guest_withdrew")]

    assert rig.uploader().room_tone_status(session_id=rig.session_id) == []
    assert isinstance(rig.broker.state(ref), Closed)


def test_room_tone_sent_after_a_revoke_is_picked_up(rig: Rig) -> None:
    rig.uploader().revoke_room_tone(rig.session_id, rig.guest)
    # The broker's clock ticks in whole milliseconds; this one is after the revoke.
    rig.broker.now_ns = (time.time_ns() // 1_000_000 + 1) * 1_000_000
    rig.stage(**ROOM_TONE)

    assert rig.pickup() == [SavedToProject()]


def test_an_envelope_the_broker_closed_as_refused_is_not_landed(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = rig.stage()

    def revoke_at_the_broker() -> None:
        rig.broker.apply(ref, Revoked(Revocation("consent", rig.broker.now_ns, 1)))

    before_the_land(monkeypatch, revoke_at_the_broker)

    assert rig.pickup() == [Deferred("not_staged")]
    land_direct(rig)

    assert rig.clips() == []
    assert rig.segments() == []


def test_a_direct_part_of_a_held_file_is_not_acked_as_the_file(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.stage()
    die_before_the_land(rig, monkeypatch)

    ack = rig.uploader().ingest_part(
        session_id=rig.session_id,
        take_index=0,
        participant_id=rig.guest,
        segment_index=0,
        part_seq=0,
        data=PCM,
        digest=sha256_hex(PCM),
    )

    assert not ack["file_ack"]
