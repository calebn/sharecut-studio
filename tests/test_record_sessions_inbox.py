"""Which waiting recordings reach a session's people, the rest of the screen, or nowhere (#5268)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import get_args

import pytest
from fastapi.testclient import TestClient
from tests.guest_inbox_rig import PCM, Rig, make_rig
from tests.test_guest_inbox_held_rows import shown

from podcast_mcp.engines.guest_inbox_wire import ROOM_TONE_TAKE_INDEX
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, record_artifacts_dir
from podcast_mcp.services.record.acked_landing import land_acked
from podcast_mcp.services.record.inbox.outcomes import About
from podcast_mcp.services.record.inbox.view import (
    VIEW_FILENAME,
    InboxView,
    ItemReason,
    ViewItem,
)
from podcast_mcp.services.record.sessions_inbox import (
    InboxFacts,
    InboxFactsBuilder,
    with_inbox,
)
from podcast_mcp.services.record.upload import sha256_hex
from podcast_mcp.services.record.upload_marks import InboxSegment

TAKE = About("s", "p", 0)


def facts(**over: object) -> InboxFacts:
    fields = {
        "settled": frozenset(),
        "removed": frozenset(),
        "tombstoned": frozenset(),
        "owed": {},
        "arrived": {},
    } | over
    return InboxFacts(**fields)


def person(pid: str = "p") -> dict:
    return {"participant_id": pid}


def sessions(*people: dict, **over: object) -> list[dict]:
    return [{"session_id": "s", "participants": list(people), "inbox_facts": facts(**over)}]


def item(reason: str = "queued", about: About | None = TAKE, **over) -> ViewItem:
    fields = {
        "envelope_id": "aa",
        "state": "waiting",
        "segment_index": 0,
        "duration_ms": 1000,
        "completed_ns": 0,
        "expires_ns": 10**9,
    } | over
    return ViewItem(reason=reason, about=about, **fields)


def placed(listed: list[dict], *items: ViewItem) -> tuple[list, list]:
    body = with_inbox(listed, InboxView(0, items))
    return (
        [i for s in body["sessions"] for p in s["participants"] for i in p["inbox"]],
        body["inbox_other"],
    )


@pytest.mark.parametrize("reason", get_args(ItemReason))
def test_only_the_envelope_the_disk_settled_or_the_host_dropped_goes(reason: str) -> None:
    for gone in (
        {"settled": frozenset({"aa"})},
        {"tombstoned": frozenset({0})},
        {"removed": frozenset({"p"})},
    ):
        assert placed(sessions(person(), **gone), item(reason)) == ([], [])
    kept, rest = placed(
        sessions(person(), settled=frozenset({"bb"}), tombstoned=frozenset({1})), item(reason)
    )
    assert len(kept) == 1 and rest == []


def test_what_no_listed_person_matches_goes_to_the_rest() -> None:
    unlisted = item(about=About("elsewhere", "p", 0), envelope_id="bb")
    absent = item("recovered", envelope_id="cc")
    unnamed = item("unmatched", None, envelope_id="dd", expires_ns=2 * 10**9)

    matched, rest = placed(sessions(person("other")), unnamed, unlisted, absent)

    assert matched == []
    assert [(i["envelope_id"], i["session_id"], i["kind"]) for i in rest] == [
        ("bb", None, "take"),
        ("cc", "s", "take"),
        ("dd", None, None),
    ]


def test_takes_that_have_not_arrived_and_have_no_line_are_named() -> None:
    listed = sessions(
        person(),
        owed={"p": {0: 1, 1: 2, 2: 1, 3: 2}},
        arrived={"p": frozenset({(1, 0)})},
    )
    lines = [item(about=About("s", "p", 2)), item(about=About("s", "p", 3), envelope_id="bb")]

    body = with_inbox(listed, InboxView(0, tuple(lines)))

    (shown,) = body["sessions"][0]["participants"]
    assert (shown["absent_takes"], shown["partly_absent_takes"]) == ([0], [1, 3])
    assert "inbox_facts" not in body["sessions"][0]


def test_dates_are_utc_and_no_view_is_empty() -> None:
    body = with_inbox(sessions(person()), InboxView(10**9, (item(),)))
    (shown,) = body["sessions"][0]["participants"][0]["inbox"]

    assert shown["delete_by"] == "1970-01-01T00:00:01+00:00"
    assert body["inbox_checked_at"] == "1970-01-01T00:00:01+00:00"
    empty = with_inbox(sessions(person()), None)
    assert (empty["inbox_other"], empty["inbox_checked_at"]) == ([], None)
    assert empty["sessions"][0]["participants"][0]["inbox"] == []


def test_the_route_answers_the_same_sessions_whatever_the_file_says(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make_rig(minimal_project, sample_wav, monkeypatch)
    rig.stage()
    next(rig.capabilities.folder.glob("*.json")).unlink()
    rig.pickup()
    client = TestClient(create_app(), base_url="http://127.0.0.1:8765")
    view = record_artifacts_dir(load_project(rig.project_file).workspace_dir) / VIEW_FILENAME

    def read() -> dict:
        response = client.get("/api/record/sessions", params={"path": str(rig.project_file)})
        assert response.status_code == 200, response.text
        return response.json()

    def people(body: dict) -> list:
        return [{**p, "inbox": []} for s in body["sessions"] for p in s["participants"]]

    listed = read()
    # The fake broker's clock is in the past, so its dates are over: move them forward.
    data = json.loads(view.read_text())
    data["items"][0]["expires_ns"] = 4 * 10**18
    view.write_text(json.dumps(data))
    shown = read()
    for content in ("[]", "{", json.dumps(data | {"version": 2})):
        view.write_text(content)
        body = read()
        assert people(body) == people(listed)
        assert (body["inbox_other"], body["inbox_checked_at"]) == ([], None)
    view.unlink()
    view.mkdir()
    assert people(read()) == people(listed)

    (entry,) = [i for s in shown["sessions"] for p in s["participants"] for i in p["inbox"]]
    assert (entry["reason"], entry["kind"], entry["take_index"]) == ("recovered", "take", 0)

    assert all("inbox_facts" not in s for s in listed["sessions"])


def note(take: int = 0, segment: int = 0, digest: str | None = "d1") -> InboxSegment:
    return InboxSegment("aa", take, "p", segment, digest)


def row(take: int, segment: int, digest: str) -> dict:
    return {"take_index": take, "segment_index": segment, "file_sha256": digest}


@pytest.mark.parametrize(
    ("noted", "rows", "landed", "settled"),
    [
        (note(), [row(0, 0, "d1")], {(0, 0)}, True),
        (note(segment=1), [row(0, 0, "d1")], {(0, 0)}, False),
        (note(), [row(0, 0, "d2")], {(0, 0)}, False),
        (note(digest=None), [row(0, 0, "d1")], {(0, 0)}, False),
        (note(), [row(0, 0, "d1")], set(), False),
        (note(), [], {(0, 0)}, False),
    ],
    ids=["landed", "other_segment", "other_digest", "no_digest", "not_landed", "no_row"],
)
def test_an_envelope_settles_only_by_its_exact_segment_and_digest(
    noted: InboxSegment, rows: list, landed: set, settled: bool
) -> None:
    builder = InboxFactsBuilder([noted], set(), frozenset(), [])
    builder.person("p", rows, landed, set(), {})

    assert (builder.facts().settled == {"aa"}) is settled


@pytest.mark.parametrize(("digest", "settled"), [("d1", True), ("d2", False)])
def test_room_tone_settles_only_by_the_same_saved_bed(digest: str, settled: bool) -> None:
    bed = {"participant_id": "p", "file_sha256": digest, "landed": True}
    builder = InboxFactsBuilder([note(ROOM_TONE_TAKE_INDEX)], set(), frozenset(), [bed])

    assert (builder.facts().settled == {"aa"}) is settled


@pytest.fixture
def rig(minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return make_rig(minimal_project, sample_wav, monkeypatch)


def test_a_recovered_line_goes_on_the_next_read_once_the_same_audio_is_sent(rig: Rig) -> None:
    next(rig.capabilities.folder.glob("*.json")).unlink()
    rig.stage()
    rig.pickup()
    person, reasons = shown(rig)
    assert reasons == ["recovered"]
    assert person["recovery_status"] == "incomplete"

    rig.direct_upload()
    land_acked(
        rig.workspace(),
        rig.uploader(),
        (rig.session_id, 0, rig.guest, 0),
        sha256_hex(rig.seal(PCM).wav),
        "keeper",
    )

    person, reasons = shown(rig)
    assert reasons == []
    assert person["recovery_status"] == "received"


def test_an_open_takes_line_stays(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make_rig(minimal_project, sample_wav, monkeypatch, stop=False)
    rig.stage()
    rig.pickup()

    assert shown(rig)[1] == ["take_open"]
