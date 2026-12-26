"""Project state as pickup facts: unreadable or missing data never refuses (#5268)."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.guest_inbox_host import (
    GUEST,
    SESSION,
    FakeRevocations,
    make_project,
    participant,
    take,
    write_session,
)

from podcast_mcp.engines.guest_inbox_pickup import Removal
from podcast_mcp.engines.guest_inbox_wire import ROOM_TONE_TAKE_INDEX, CapabilityId
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record.inbox.facts import FactsUnreadable, load_facts, session_state
from podcast_mcp.services.record.state import REMOVED_SEND_MS
from podcast_mcp.services.record.upload import RecordUploadService


@pytest.fixture
def project(tmp_path: Path) -> EpisodeProject:
    return make_project(tmp_path / "ws")


def facts(project: EpisodeProject, take_index: int = 0, pid: str = GUEST):
    return load_facts(
        project,
        RecordUploadService(project),
        FakeRevocations(),
        CapabilityId(b"c" * 16),
        None,
        (SESSION, take_index, pid, 0),
    )


def test_an_ended_session_gives_consent_for_its_takes(project: EpisodeProject) -> None:
    got = facts(project)
    assert got.known_sessions == {SESSION}
    assert got.consented == {(SESSION, 0, GUEST)}
    assert got.stored == {} and got.removal is None


@pytest.mark.parametrize("missing", ["session", "person", "take"])
def test_a_missing_session_person_or_take_is_unknown(project: EpisodeProject, missing: str) -> None:
    if missing == "session":
        (project.workspace_path() / "artifacts" / "record_session_summaries.json").unlink()
    got = facts(
        project,
        take_index=7 if missing == "take" else 0,
        pid="p_bb" if missing == "person" else GUEST,
    )
    assert got.known_sessions == frozenset()


def test_room_tone_needs_a_consented_take_that_still_exists(project: EpisodeProject) -> None:
    write_session(project, takes=[take(0), take(1, consented=())])
    key = (SESSION, ROOM_TONE_TAKE_INDEX, GUEST)
    assert key in facts(project, ROOM_TONE_TAKE_INDEX).consented
    RecordUploadService(project).tombstone_take(SESSION, 0)
    after = facts(project, ROOM_TONE_TAKE_INDEX)
    assert key not in after.consented
    assert after.tombstoned_takes == {(SESSION, 0)}


REMOVED_AT = 40_000
"""Thirty seconds into take 0 of ``take()``, which starts at 10 000."""


def _agreed_until_removed(index: int = 0, **extra: object) -> dict:
    """A take whose roster the removal stripped, keeping the guest's consent window."""
    window = {"start_wall_ms": 10_000 + index * 100_000, "end_wall_ms": REMOVED_AT}
    return {**take(index, consented=()), "consent_windows": {GUEST: [window]}, **extra}


def test_a_removed_persons_grant_comes_from_the_saved_summary(project: EpisodeProject) -> None:
    write_session(
        project,
        participants=[participant(removed=True, removed_wall_ms=REMOVED_AT)],
        takes=[_agreed_until_removed()],
    )
    got = facts(project)
    assert got.removal == Removal(REMOVED_AT, REMOVED_AT + REMOVED_SEND_MS, (30_000, 30_500))
    assert got.consented == {(SESSION, 0, GUEST)}
    assert (SESSION, ROOM_TONE_TAKE_INDEX, GUEST) in facts(project, ROOM_TONE_TAKE_INDEX).consented


def test_a_pause_at_the_removal_widens_the_cut(project: EpisodeProject) -> None:
    pauses = [{"seq": 1, "pause_wall_ms": 20_000}]
    write_session(
        project,
        participants=[participant(removed=True, removed_wall_ms=REMOVED_AT)],
        takes=[_agreed_until_removed(stopped_wall_ms=None, pauses=pauses)],
    )
    assert facts(project).removal == Removal(
        REMOVED_AT, REMOVED_AT + REMOVED_SEND_MS, (10_500, 10_500)
    )


@pytest.mark.parametrize("who", ["producer", "declined"])
def test_a_removed_person_with_nothing_to_send_has_no_grant(
    project: EpisodeProject, who: str
) -> None:
    extra = {"role": "producer"} if who == "producer" else {}
    write_session(
        project,
        participants=[participant(removed=True, removed_wall_ms=REMOVED_AT, **extra)],
        takes=[_agreed_until_removed() if who == "producer" else take(0, consented=())],
    )
    got = facts(project)
    assert got.removal == Removal(REMOVED_AT, REMOVED_AT + REMOVED_SEND_MS, None)
    assert got.consented == frozenset()


def test_a_removal_without_a_time_says_so(project: EpisodeProject) -> None:
    write_session(project, participants=[participant(removed=True)])
    assert facts(project).removal == Removal(None, None, None)


def test_unreadable_summaries_raise(project: EpisodeProject) -> None:
    (project.workspace_path() / "artifacts" / "record_session_summaries.json").write_text("{")
    with pytest.raises(FactsUnreadable):
        session_state(project, SESSION)
