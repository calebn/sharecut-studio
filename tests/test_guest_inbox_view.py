"""The view a pickup pass leaves for the host's screen: what it says, and what cannot hurt it (#5268)."""

from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path
from typing import get_args

import pytest
from tests.guest_inbox_rig import PCM, Rig, make_rig

from podcast_mcp.engines.guest_inbox import NeedsReviewReason, Rejected
from podcast_mcp.engines.guest_inbox_host_port import BrokerUnavailable, Page
from podcast_mcp.models import load_project, record_artifacts_dir
from podcast_mcp.services.record.inbox import pickup as pickup_module
from podcast_mcp.services.record.inbox import view as view_module
from podcast_mcp.services.record.inbox.outcomes import (
    About,
    Deferred,
    DeferredFor,
    Elsewhere,
    InReview,
    NotSetUp,
    PassDone,
    PickupBusy,
    Refused,
    SavedToProject,
    Unmatched,
    Waiting,
    WaitingFor,
)
from podcast_mcp.services.record.inbox.view import (
    VIEW_FILENAME,
    InboxView,
    ViewItem,
    read_view,
    shown_as,
    write_view,
)
from podcast_mcp.util.file_locks import exclusive_file_lock

WAITING = {
    "room_tone_first_take": ("waiting", "first_take"),
    "room_tone_host": ("waiting", "room_tone_exists"),
}
REVIEW = {
    "refetch": ("waiting", "refetch"),
    "land_failed": ("needs_attention", "land_failed"),
    "landed_different": ("needs_attention", "landed_different"),
    "no_key": ("needs_attention", "no_key"),
    "unknown_session": ("needs_attention", "unknown_session"),
    "recovered": ("needs_attention", "recovered"),
    "recovered_unverified": ("needs_attention", "unverified"),
    "unknown_refusal": ("needs_attention", "other"),
}
DEFERRED = {
    "land_busy": ("waiting", "queued"),
    "take_open": ("waiting", "take_open"),
    "unchecked": ("waiting", "unchecked"),
    "disk_full": ("needs_attention", "disk_full"),
    "upload_refused": ("needs_attention", "upload_refused"),
    "key_unreadable": ("needs_attention", "record_damaged"),
    "capability_unreadable": ("needs_attention", "record_damaged"),
    "not_staged": None,
    "object_gone": None,
    "proof_rejected": None,
    "listing_damaged": None,
    "past_removal": ("needs_attention", "past_removal"),
}


def test_every_outcome_has_its_stated_line() -> None:
    assert set(WAITING) == set(get_args(WaitingFor))
    assert set(REVIEW) == set(get_args(NeedsReviewReason))
    assert set(DEFERRED) == set(get_args(DeferredFor))
    for why, expected in WAITING.items():
        assert shown_as(Waiting(why)) == expected
    for reason, expected in REVIEW.items():
        assert shown_as(InReview(reason)) == expected
    for why, expected in DEFERRED.items():
        assert shown_as(Deferred(why)) == expected
    assert shown_as(Unmatched()) == ("needs_attention", "unmatched")
    for outcome in (SavedToProject(), Refused("bad_digest"), Elsewhere()):
        assert shown_as(outcome) is None


@pytest.fixture
def rig(minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return make_rig(minimal_project, sample_wav, monkeypatch)


def record_dir(rig: Rig) -> Path:
    return record_artifacts_dir(load_project(rig.project_file).workspace_dir)


def view_file(rig: Rig) -> Path:
    return record_dir(rig) / VIEW_FILENAME


def items(rig: Rig) -> list[ViewItem]:
    view = read_view(record_dir(rig), rig.broker.now_ns)
    return [] if view is None else list(view.items)


def no_capability(rig: Rig) -> None:
    next(rig.capabilities.folder.glob("*.json")).unlink()


def drop_keys(rig: Rig) -> None:
    data = json.loads(rig.keys.path.read_text())
    data["generations"] = {}
    rig.keys.path.write_text(json.dumps(data))


def test_a_pass_writes_what_it_left_with_the_brokers_dates(rig: Rig) -> None:
    ref = rig.stage()
    no_capability(rig)

    rig.pickup()

    (item,) = items(rig)
    state = rig.broker.state(ref)
    assert (item.completed_ns, item.expires_ns) == (state.completed_ns, state.expires_ns)
    assert item.envelope_id == ref.envelope_id.hex()
    assert (item.state, item.reason) == ("needs_attention", "recovered")
    assert item.about == About(rig.session_id, rig.guest, 0)
    assert item.duration_ms == len(PCM) // 96
    assert stat.S_IMODE(view_file(rig).stat().st_mode) == 0o600


def test_the_file_holds_no_key_token_digest_or_name(rig: Rig) -> None:
    upload = rig.seal()
    upload.stage(rig.broker)
    no_capability(rig)

    rig.pickup()

    text = view_file(rig).read_text()
    for secret in (
        upload.link_secret,
        upload.header.capability_id,
        rig.generation.link_root,
        rig.generation.inbox_sk,
    ):
        assert secret.hex() not in text
    assert set(json.loads(text)["items"][0]) == {
        "envelope_id",
        "state",
        "reason",
        "session_id",
        "participant_id",
        "take_index",
        "segment_index",
        "duration_ms",
        "completed_ns",
        "expires_ns",
    }


def test_a_pass_with_nothing_left_removes_the_file(rig: Rig) -> None:
    rig.stage()
    no_capability(rig)
    rig.pickup()
    rig.broker.attempts.clear()

    rig.pickup()

    assert not view_file(rig).exists()


def test_a_pass_that_does_not_finish_leaves_the_file(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.stage()
    no_capability(rig)
    rig.pickup()
    written = view_file(rig).read_bytes()

    with exclusive_file_lock(rig.keys.folder / "pickup.lock"):
        assert rig.service().pickup_once(rig.workspace()) == PickupBusy()

    def broken(cursor: str | None = None) -> Page:
        raise BrokerUnavailable("no listing")

    monkeypatch.setattr(rig.broker, "list_attempts", broken)
    with pytest.raises(BrokerUnavailable):
        rig.pickup()
    rig.keys.path.unlink()
    assert rig.service().pickup_once(rig.workspace()) == NotSetUp()

    assert view_file(rig).read_bytes() == written


def test_a_view_that_cannot_be_written_does_not_fail_the_pass(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.stage()
    no_capability(rig)

    def full(*_args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(pickup_module, "write_view", full)

    assert isinstance(rig.service().pickup_once(rig.workspace()), PassDone)


HOSTILE = {
    "version": 1,
    "checked_ns": 1,
    "items": [
        {
            "envelope_id": "ff",
            "state": "waiting",
            "reason": "queued",
            "session_id": None,
            "participant_id": None,
            "take_index": None,
            "segment_index": 0,
            "duration_ms": 1,
            "completed_ns": 1,
            "expires_ns": 10**19,
        }
    ],
}


@pytest.mark.parametrize("damage", ["present", "deleted", "corrupt", "hostile"])
def test_pickup_does_the_same_whatever_the_file_says(rig: Rig, damage: str) -> None:
    rig.stage()
    no_capability(rig)
    first = rig.pickup()
    if damage == "deleted":
        view_file(rig).unlink()
    elif damage == "corrupt":
        view_file(rig).write_text("{")
    elif damage == "hostile":
        view_file(rig).write_text(json.dumps(HOSTILE))
    reports = list(rig.broker.reports)

    assert rig.pickup() == first
    assert rig.broker.reports == reports


@pytest.mark.parametrize("notes", ["full", "emptied", "false"])
def test_pickup_does_the_same_whatever_the_segment_notes_say(rig: Rig, notes: str) -> None:
    rig.stage()
    no_capability(rig)
    first = rig.pickup()
    store = rig.uploader()._store
    if notes == "emptied":
        store._conn.execute("DELETE FROM record_inbox_segments")
    elif notes == "false":
        for take in range(2):
            key = (rig.session_id, take, rig.guest, 7)
            store.note_inbox_segment(f"{take}" * 32, key, "ab" * 32)
    reports = list(rig.broker.reports)

    assert rig.pickup() == first
    assert rig.broker.reports == reports


def test_a_recovered_envelope_already_in_the_episode_is_not_listed(rig: Rig) -> None:
    rig.stage()
    rig.pickup()
    no_capability(rig)
    rig.stage()

    rig.pickup()

    assert items(rig) == []


def test_a_missing_key_generation_still_names_the_person(rig: Rig) -> None:
    rig.stage()
    drop_keys(rig)

    rig.pickup()

    (item,) = items(rig)
    assert item.reason == "no_key"
    assert item.about == About(rig.session_id, rig.guest)


def test_an_envelope_nothing_ties_to_anyone_is_not_named(rig: Rig) -> None:
    rig.stage(session_id="other-episode")
    no_capability(rig)
    drop_keys(rig)

    rig.pickup()

    (item,) = items(rig)
    assert (item.reason, item.about) == ("unmatched", None)


def test_an_unclaimed_envelope_during_a_take_is_unchecked_and_unnamed(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make_rig(minimal_project, sample_wav, monkeypatch, stop=False)
    rig.stage()
    no_capability(rig)

    assert rig.pickup() == [Deferred("unchecked")]

    assert rig.broker.reports == []
    (item,) = items(rig)
    assert (item.state, item.reason, item.about) == ("waiting", "unchecked", None)


def _view(**over: object) -> InboxView:
    fields = {
        "envelope_id": "aa",
        "state": "waiting",
        "reason": "queued",
        "about": About("s", "p", 0),
        "segment_index": 0,
        "duration_ms": 1,
        "completed_ns": 1,
        "expires_ns": 100,
    } | over
    return InboxView(1, (ViewItem(**fields),))


def test_the_reader_drops_expired_and_bad_rows_and_renames_an_unknown_reason(
    tmp_path: Path,
) -> None:
    write_view(tmp_path, _view())
    data = json.loads((tmp_path / VIEW_FILENAME).read_text())
    good = data["items"][0]
    data["items"] = [
        good | {"reason": "from_the_future"},
        good | {"expires_ns": 50},
        good | {"state": "saved"},
        good | {"session_id": None},
        good | {"duration_ms": "long"},
        good | {"segment_index": None},
        good | {"segment_index": -1},
        "not a row",
    ]
    (tmp_path / VIEW_FILENAME).write_text(json.dumps(data))

    view = read_view(tmp_path, 50)

    assert view is not None
    assert [item.reason for item in view.items] == ["other"]


@pytest.mark.parametrize(
    "content",
    ["[]", "{", '{"version": 2, "checked_ns": 1, "items": []}', "\x00\xff"],
    ids=["not_an_object", "truncated", "newer", "binary"],
)
def test_an_unreadable_view_is_none_and_warns_once(
    tmp_path: Path, content: str, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / VIEW_FILENAME).write_bytes(content.encode("latin-1"))

    assert read_view(tmp_path, 0) is None
    assert read_view(tmp_path, 0) is None

    assert len([r for r in caplog.records if r.name == view_module.__name__]) == 1


def test_a_folder_in_place_of_the_file_is_none(tmp_path: Path) -> None:
    (tmp_path / VIEW_FILENAME).mkdir()

    assert read_view(tmp_path, 0) is None


def test_the_reader_imports_without_cryptography() -> None:
    code = (
        "import sys; sys.modules['cryptography'] = None; "
        "import podcast_mcp.services.record.inbox.view"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)


def test_a_rejected_review_stays_listed_and_is_logged(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    rig.stage()
    no_capability(rig)
    monkeypatch.setattr(rig.broker, "report", lambda *_a: Rejected("bad_proof"))

    assert rig.pickup() == [InReview("recovered")]

    assert [item.reason for item in items(rig)] == ["recovered"]
    assert "the broker rejected a review: bad_proof" in caplog.text
