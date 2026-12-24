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

from podcast_mcp.engines.guest_inbox_wire import ROOM_TONE_TAKE_INDEX, CapabilityId
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record.inbox.facts import FactsUnreadable, load_facts, session_state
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
    assert got.stored == {} and got.removed_participants == frozenset()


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


def test_a_removed_person_is_reported(project: EpisodeProject) -> None:
    write_session(project, participants=[participant(removed=True)])
    assert facts(project).removed_participants == {GUEST}


def test_unreadable_summaries_raise(project: EpisodeProject) -> None:
    (project.workspace_path() / "artifacts" / "record_session_summaries.json").write_text("{")
    with pytest.raises(FactsUnreadable):
        session_state(project, SESSION)
