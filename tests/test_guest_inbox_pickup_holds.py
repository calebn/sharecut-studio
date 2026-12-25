"""A held file never blocks the host, outlives its envelope or survives a withdrawal (#5268)."""

from __future__ import annotations

import asyncio
import sqlite3
import stat
from pathlib import Path

import pytest
from tests.guest_inbox_rig import PCM, Rig, inbox_transport, make_rig

from podcast_mcp.engines.guest_inbox import GuestWithdrew
from podcast_mcp.engines.guest_inbox_host_port import AttemptRef, BrokerUnavailable, Page
from podcast_mcp.gui.routes.record_upload_http import (
    RecordUploadPartMeta,
    complete_record_upload_part_file,
)
from podcast_mcp.services.record import upload_verified
from podcast_mcp.services.record.inbox import pickup as pickup_module
from podcast_mcp.services.record.inbox.outcomes import SavedToProject
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.upload import sha256_hex
from podcast_mcp.util.wav import pcm_wav_header

__all__ = ["inbox_transport"]
pytestmark = pytest.mark.usefixtures("inbox_transport")

DAY_NS = 86_400 * 10**9

BIG = bytes(2_880_000) + PCM


class Died(BaseException):
    """The process dies: nothing catches it."""


@pytest.fixture
def rig(minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return make_rig(minimal_project, sample_wav, monkeypatch)


def die(*_args: object, **_kwargs: object) -> None:
    raise Died


def hold(rig: Rig, monkeypatch: pytest.MonkeyPatch, pcm: bytes = PCM) -> AttemptRef:
    """Pickup stores the file and the process dies before landing it."""
    ref = rig.stage(pcm)
    with monkeypatch.context() as patch:
        patch.setattr(pickup_module.InboxPickup, "_land", die)
        with pytest.raises(Died):
            rig.pickup()
    return ref


def wav_path(rig: Rig) -> Path:
    return rig.uploader().acked_wav(rig.session_id, 0, rig.guest, 0)


def nothing_stored(rig: Rig) -> bool:
    store = rig.uploader()._store
    return (
        not wav_path(rig).exists()
        and store.parts(
            session_id=rig.session_id, take_index=0, participant_id=rig.guest, segment_index=0
        )
        == []
        and store.held_envelopes() == set()
    )


def discard_take(rig: Rig) -> None:
    RecordLandingService(rig.workspace(), session_id=rig.session_id).delete_take(0)


def test_a_held_file_does_not_block_discarding_its_take(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    hold(rig, monkeypatch)

    discard_take(rig)

    assert not wav_path(rig).exists()
    assert rig.clips() == []


def expire(rig: Rig, ref: AttemptRef) -> None:
    rig.broker.now_ns += 40 * DAY_NS


def vanish(rig: Rig, ref: AttemptRef) -> None:
    del rig.broker.attempts[ref]


@pytest.mark.parametrize("gone", [expire, vanish], ids=["expired", "unlisted"])
def test_a_hold_does_not_outlive_its_envelope(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, gone
) -> None:
    ref = hold(rig, monkeypatch)
    gone(rig, ref)

    rig.pickup()

    assert nothing_stored(rig)
    discard_take(rig)


def test_a_listing_that_fails_part_way_cleans_up_nothing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    hold(rig, monkeypatch)

    def half(cursor: str | None = None) -> Page:
        if cursor is None:
            return Page((), "more")
        raise BrokerUnavailable("page two did not answer")

    monkeypatch.setattr(rig.broker, "list_attempts", half)

    with pytest.raises(BrokerUnavailable):
        rig.pickup()

    assert wav_path(rig).is_file()


def test_cleanup_leaves_what_the_direct_route_stored(rig: Rig) -> None:
    rig.direct_upload()
    rig.broker.attempts.clear()

    rig.pickup()

    assert wav_path(rig).is_file()
    assert [row["file_ack"] for row in rig.segments()] == [True]


@pytest.mark.parametrize("step", ["_write_rows", "_publish"], ids=["before_rows", "after_rows"])
def test_a_store_cut_short_leaves_nothing_a_withdrawal_misses(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    ref = rig.stage()
    with monkeypatch.context() as patch:
        patch.setattr(upload_verified, step, die)
        with pytest.raises(Died):
            rig.pickup()
    rig.broker.apply(ref, GuestWithdrew())

    rig.pickup()

    assert nothing_stored(rig)


def test_a_store_cut_short_is_finished_by_the_next_pass(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.stage()
    with monkeypatch.context() as patch:
        patch.setattr(upload_verified, "_publish", die)
        with pytest.raises(Died):
            rig.pickup()

    assert rig.pickup() == [SavedToProject()]

    assert wav_path(rig).read_bytes() == pcm_wav_header(len(PCM)) + PCM
    assert len(rig.clips()) == 1


def send_over_the_route(rig: Rig, tmp_path: Path, data: bytes, *, seq: int, final: bool) -> dict:
    part = tmp_path / "part"
    part.write_bytes(data)
    meta = RecordUploadPartMeta(
        session_id=rig.session_id,
        take_index=0,
        participant_id=rig.guest,
        segment_index=0,
        part_seq=seq,
        sha256=sha256_hex(data),
        file_sha256=sha256_hex(rig.seal(data).wav) if final else None,
        final=final,
        expected_parts=None if final else 2,
        join_offset_ms=None,
        kind="keeper",
        workspace=rig.workspace(),
    )
    return asyncio.run(complete_record_upload_part_file(rig.uploader(), meta=meta, part_path=part))


def test_the_route_does_not_ack_a_part_of_a_held_file_as_the_file(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    hold(rig, monkeypatch, BIG)

    ack = send_over_the_route(rig, tmp_path, BIG[:2_880_000], seq=0, final=False)

    assert not ack["file_ack"]


def test_sending_a_held_file_over_the_route_lands_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    hold(rig, monkeypatch)

    ack = send_over_the_route(rig, tmp_path, PCM, seq=0, final=True)

    assert ack["landed"] and len(rig.clips()) == 1


def test_sending_a_held_file_whose_wav_is_gone_stores_and_lands_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    hold(rig, monkeypatch)
    wav_path(rig).unlink()

    ack = send_over_the_route(rig, tmp_path, PCM, seq=0, final=True)

    assert ack["file_ack"] and ack["landed"]


def test_a_held_delete_that_fails_keeps_every_row(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    hold(rig, monkeypatch)
    store = rig.uploader()._store
    key = (rig.session_id, 0, rig.guest, 0)
    store._conn.execute(
        "CREATE TRIGGER stop BEFORE DELETE ON record_upload_files "
        "BEGIN SELECT RAISE(ABORT, 'stop'); END"
    )
    try:
        with pytest.raises(sqlite3.IntegrityError):
            store.delete_held(key, [0])
    finally:
        store._conn.execute("DROP TRIGGER stop")

    assert store.parts(
        session_id=rig.session_id, take_index=0, participant_id=rig.guest, segment_index=0
    )


def test_a_picked_up_wav_has_the_mode_of_a_direct_one(rig: Rig) -> None:
    rig.stage()
    assert rig.pickup() == [SavedToProject()]
    picked_up = stat.S_IMODE(wav_path(rig).stat().st_mode)
    probe = wav_path(rig).with_name("probe")
    probe.touch(mode=0o666)

    assert picked_up == stat.S_IMODE(probe.stat().st_mode)
