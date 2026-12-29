from __future__ import annotations

import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from actors import HOST_AGENT, HTTP_AGENT, NAMED_AGENT, guest_actor
from fixtures.command_samples import (
    OTHER_EDIT,
    OWN_AUTHOR,
    OWN_EDIT,
    build_fixture_project,
    fixture_baseline,
)
from hold_support import agent_command, held_items, hold, host, host_reply
from pending_baseline import pending_baseline
from podcast_mcp.models import EditDecision, TrackRole, load_project, save_project
from podcast_mcp.models.actor import HostAgent, acting_as
from podcast_mcp.models.agent_policy import AgentReview, AllowOwn, Verdict
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_project_view
from podcast_mcp.services.document import EditService
from podcast_mcp.services.document_sync import (
    DocumentSyncService,
    submit_host_command_result,
)
from podcast_mcp.services.document_sync.actor_policy import verdict
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.services.document_sync.generic import describe_document_commands
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.services.document_sync.registry import COMMANDS
from podcast_mcp.util.coded_error import CodedPermissionError

AGENT = "agent:test"
OTHER_AGENT = "agent:other"
REVIEWABLE = (
    "StageTimeRangeCut",
    "StageTextMatchCut",
    "StageUtteranceCut",
    "StageWordsCut",
    "ApplyEditPlan",
    "ProposeChapter",
    "ProposeEnvelope",
    "ProposeDucking",
)


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_fixture_project(tmp_path_factory.mktemp("review") / "template")


@pytest.fixture
def cell(template: Path, tmp_path: Path) -> Callable[[AgentReview], DocumentSyncService]:
    count = 0

    def make(review: AgentReview) -> DocumentSyncService:
        nonlocal count
        count += 1
        target = tmp_path / f"cell{count}"
        shutil.copytree(template.parent, target)
        path = target / template.name
        set_review(path, review)
        return DocumentSyncService.open(path)

    return make


def set_review(path: Path, review: AgentReview) -> None:
    project = load_project(path)
    project.meta.agent_review = review
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project)


def _submit(
    svc: DocumentSyncService, actor: HostAgent, command_type: str, **override: Any
) -> dict[str, Any]:
    reply = svc.submit(agent_command(svc, command_type, **override), actor=actor)
    return dict(reply["command"]["payload"]["result"])


def _agent(
    svc: DocumentSyncService, command_type: str, actor: HostAgent = NAMED_AGENT, **override: Any
) -> str:
    try:
        _submit(svc, actor, command_type, **override)
    except CodedPermissionError as exc:
        return f"refused:{exc.code}"
    return "ran"


def _pending(svc: DocumentSyncService) -> list[EditDecision]:
    return [e for e in load_project(svc.ws.path).edit_decisions if not e.applied]


def _stage(svc: DocumentSyncService, actor: HostAgent = NAMED_AGENT, start: float = 5.0) -> str:
    before = {e.id for e in svc.ws.project.edit_decisions}
    _submit(
        svc,
        actor,
        "StageTimeRangeCut",
        track_id="c",
        start=start,
        end=start + 0.4,
        review_required=True,
    )
    (item,) = [e for e in svc.ws.project.edit_decisions if e.id not in before]
    return item.id


def _baseline(svc: DocumentSyncService, edit_id: str) -> dict[str, Any]:
    return pending_baseline(svc.ws.project, edit_id)


def _entries(svc: DocumentSyncService) -> list[Any]:
    return list(svc.ws.project.history.entries)


def _plant(svc: DocumentSyncService, **fields: Any) -> str:
    item = EditDecision(
        id=fields.pop("id"),
        track_id="c",
        start=fields.pop("start", 12.0),
        end=fields.pop("end", 12.4),
        review_required=True,
        applied=False,
        **fields,
    )
    svc.ws.project.edit_decisions.append(item)
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(svc.ws.project)
    return item.id


@pytest.mark.parametrize("review", ["required", "off"])
def test_a_hold_row_applies_at_off_and_is_held_at_required(
    cell: Callable[[AgentReview], DocumentSyncService], review: AgentReview
) -> None:
    svc = cell(review)
    gain = svc.ws.project.clips[0].gain_db
    steps = len(_entries(svc))
    _submit(svc, NAMED_AGENT, "SetClipGain")
    project = load_project(svc.ws.path)
    added = project.history.entries[steps:]
    if review == "off":
        assert project.clips[0].gain_db == -3.0 != gain
        assert [(e.operation, e.author) for e in added if e.operation] == [("set_clip_gain", AGENT)]
        assert not [e for e in project.edit_decisions if e.type.value == "command"]
    else:
        assert project.clips[0].gain_db == gain
        assert [e.operation for e in added if e.operation] == ["propose_command"]
        assert len([e for e in project.edit_decisions if e.type.value == "command"]) == 1


def _flipper(svc: DocumentSyncService, flips: list[AgentReview]) -> list[AgentReview]:
    seen: list[AgentReview] = []
    real_apply = svc._apply_saving_command
    real_lock = svc._journal_write_lock
    queue = list(flips)

    @contextmanager
    def lock() -> Iterator[Any]:
        if queue:
            set_review(svc.ws.path, queue.pop(0))
        with real_lock() as store:
            yield store

    def apply(command: Any, **kwargs: Any) -> Any:
        seen.append(kwargs["gate"].agent_review)
        return real_apply(command, **kwargs)

    svc._journal_write_lock = lock  # type: ignore[method-assign]
    svc._apply_saving_command = apply  # type: ignore[method-assign]
    return seen


def test_a_setting_flipped_to_required_after_the_read_holds_the_command(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("off")
    gain = svc.ws.project.clips[0].gain_db
    seen = _flipper(svc, ["required"])
    _submit(svc, NAMED_AGENT, "SetClipGain")
    assert seen == ["required"]
    project = load_project(svc.ws.path)
    assert project.clips[0].gain_db == gain
    assert [e.operation for e in project.history.entries if e.operation].count(
        "propose_command"
    ) == 1
    assert "set_clip_gain" not in [e.operation for e in project.history.entries]


def test_a_setting_flipped_to_off_after_the_read_applies_the_command(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("required")
    seen = _flipper(svc, ["off"])
    _submit(svc, NAMED_AGENT, "SetClipGain")
    assert seen == ["off"]
    assert load_project(svc.ws.path).clips[0].gain_db == -3.0
    assert not held_items(svc)


def test_a_setting_that_flips_twice_is_a_retryable_conflict(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("off")
    seen = _flipper(svc, ["required", "off"])
    steps = len(_entries(svc))
    with pytest.raises(DocumentConflictError) as caught:
        _submit(svc, NAMED_AGENT, "SetClipGain")
    assert caught.value.code == "agent_review_changed"
    assert seen == []
    assert len(load_project(svc.ws.path).history.entries) == steps


def test_the_recheck_never_touches_the_host_or_a_guest(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("off")
    seen = _flipper(svc, ["required"])
    host(svc, "SetClipGain", clip_id="first", gain_db=-2.0, expected={"gain_db": 0.0})
    assert len(seen) == 1


def test_update_pending_edit_is_own_only_at_off(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    assert verdict("host_agent", "UpdatePendingEdit") is Verdict.HOLD
    svc = cell("off")
    own = _stage(svc)
    update = {"id": own, "start": 5.1, "end": 5.3, "expected": _baseline(svc, own)}
    assert _agent(svc, "UpdatePendingEdit", **update) == "ran"
    for target in (OWN_EDIT, OTHER_EDIT):
        outcome = _agent(
            svc,
            "UpdatePendingEdit",
            id=target,
            start=1.0,
            end=1.4,
            expected=fixture_baseline(target),
        )
        assert outcome == "refused:actor_not_permitted", target


def test_an_unnamed_agent_updates_nothing_at_off(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("off")
    for actor in (HOST_AGENT, HTTP_AGENT):
        mine = _stage(svc, actor, start=7.0 if actor is HOST_AGENT else 8.0)
        outcome = _agent(
            svc,
            "UpdatePendingEdit",
            actor,
            id=mine,
            start=7.1,
            end=7.3,
            expected=_baseline(svc, mine),
        )
        assert outcome == "refused:actor_not_permitted"


def _approve(svc: DocumentSyncService, ids: list[str], actor: HostAgent = NAMED_AGENT) -> str:
    return _agent(svc, "ApproveEdits", actor, ids=ids)


def test_an_agent_approves_only_its_own_plain_item_at_off(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("off")
    mine = _stage(svc)
    clips = [c.model_dump() for c in svc.ws.project.clips]
    assert _approve(svc, [mine]) == "ran"
    after = load_project(svc.ws.path)
    assert mine not in [e.id for e in after.edit_decisions]
    assert [c.model_dump() for c in after.clips] != clips


def test_an_agent_cannot_approve_what_is_not_its_own_plain_item(
    cell: Callable[[AgentReview], DocumentSyncService], template: Path, tmp_path: Path
) -> None:
    svc = cell("required")
    svc.submit(agent_command(svc, "SetEnvelope", "held-by-test"), actor=NAMED_AGENT)
    (command_item,) = held_items(svc)
    set_review(svc.ws.path, "off")
    svc = DocumentSyncService.open(svc.ws.path)
    ranged = _submit_range(svc)
    other = _plant(svc, id="other-slug", author=OTHER_AGENT)
    stage_by_unnamed = _stage(svc, HOST_AGENT, start=9.0)
    unnamed_http = _stage(svc, HTTP_AGENT, start=10.0)
    mine = _stage(svc)
    pending = {e.id for e in svc.ws.project.edit_decisions}
    for target in (command_item.id, ranged, other, OWN_EDIT, OTHER_EDIT):
        assert _approve(svc, [target]) == "refused:actor_not_permitted", target
    assert _approve(svc, [mine, OTHER_EDIT]) == "refused:actor_not_permitted"
    assert _approve(svc, [stage_by_unnamed], HOST_AGENT) == "refused:actor_not_permitted"
    assert _approve(svc, [unnamed_http], HTTP_AGENT) == "refused:actor_not_permitted"
    assert {e.id for e in load_project(svc.ws.path).edit_decisions} == pending


def _submit_range(svc: DocumentSyncService) -> str:
    before = {e.id for e in svc.ws.project.edit_decisions}
    _submit(svc, NAMED_AGENT, "EditSelectedRange")
    (item,) = [e for e in svc.ws.project.edit_decisions if e.id not in before]
    assert item.reason == "agent:range"
    return item.id


def test_every_agent_approve_is_refused_at_required(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("required")
    mine = _plant(svc, id="mine", author=AGENT)
    assert _approve(svc, [mine]) == "refused:actor_not_permitted"
    assert _approve(svc, [OTHER_EDIT]) == "refused:actor_not_permitted"


def _undo(svc: DocumentSyncService, actor: HostAgent = NAMED_AGENT) -> str:
    return _agent(svc, "UndoHistory", actor, expected_head_id=svc.ws.project.history.head_id())


def _redo(svc: DocumentSyncService, actor: HostAgent = NAMED_AGENT) -> str:
    return _agent(svc, "RedoHistory", actor, expected_head_id=svc.ws.project.history.head_id())


def test_an_agent_undoes_and_redoes_only_its_own_head_step_at_off(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("off")
    _submit(svc, NAMED_AGENT, "SetClipGain")
    assert _undo(svc) == "ran"
    assert load_project(svc.ws.path).clips[0].gain_db == 0.0
    assert _redo(svc) == "ran"
    assert load_project(svc.ws.path).clips[0].gain_db == -3.0


def test_an_agent_cannot_move_a_step_it_did_not_write_or_undo(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("off")
    host(svc, "SetClipGain", clip_id="first", gain_db=-1.0, expected={"gain_db": 0.0})
    assert _undo(svc) == "refused:actor_not_permitted"
    host(svc, "UndoHistory", expected_head_id=svc.ws.project.history.head_id())
    assert _redo(svc) == "refused:actor_not_permitted"
    _submit(svc, NAMED_AGENT, "SetClipGain")
    host(svc, "UndoHistory", expected_head_id=svc.ws.project.history.head_id())
    assert _redo(svc) == "refused:actor_not_permitted"
    guest = guest_actor(capabilities_for_role("editor"), OWN_AUTHOR)
    assert guest.capabilities
    assert _undo(svc) == "refused:actor_not_permitted"


def test_unnamed_agents_and_required_move_no_history(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("off")
    _submit(svc, HOST_AGENT, "SetClipGain")
    assert _undo(svc, HOST_AGENT) == "refused:actor_not_permitted"
    _submit(svc, HTTP_AGENT, "SetClipFade")
    assert _undo(svc, HTTP_AGENT) == "refused:actor_not_permitted"
    required = cell("required")
    assert _undo(required) == "refused:actor_not_permitted"
    assert _redo(required) == "refused:actor_not_permitted"


def _payload(command_type: str, **extra: Any) -> dict[str, Any]:
    plan = {"edits": [{"track_id": "c", "start": 5.0, "end": 5.5}]}
    bodies: dict[str, dict[str, Any]] = {
        "StageTimeRangeCut": {"track_id": "c", "start": 5.0, "end": 5.5},
        "StageTextMatchCut": {"query": "welcome"},
        "StageUtteranceCut": {"utterance_index": 0},
        "StageWordsCut": {"track_id": "a", "start_word_index": 1, "end_word_index": 2},
        "ApplyEditPlan": plan,
        "ProposeChapter": {"time": 5.0, "title": "Next", "end": 6.0, "url": "https://x.test/c"},
        "ProposeEnvelope": {"track_id": "a", "points": [{"id": "p9", "time": 1.0, "value": 0.5}]},
        "ProposeDucking": {"track_ids": ["b"], "dialogue_track_ids": ["a"]},
    }
    return {**bodies[command_type], **extra}


def _through_tools(
    svc: DocumentSyncService, command_type: str, **extra: Any
) -> tuple[Any, list[EditDecision]]:
    if command_type == "ProposeDucking":
        project = load_project(svc.ws.path)
        project.tracks[1].role = TrackRole.MUSIC
        with write_grant(WriteGrantKind.DISPATCHER):
            save_project(project)
    before = {e.id for e in load_project(svc.ws.path).edit_decisions}
    with acting_as(NAMED_AGENT):
        result = submit_host_command_result(
            str(svc.ws.path),
            command_type,
            _payload(command_type, **extra),  # type: ignore[arg-type]
        )
    after = load_project(svc.ws.path)
    return result, [e for e in after.edit_decisions if e.id not in before]


STAGED = REVIEWABLE[:5]
PROPOSED = REVIEWABLE[5:]


def _only_track_a_speaks(svc: DocumentSyncService) -> None:
    project = load_project(svc.ws.path)
    project.transcript_data.per_track = [
        t for t in project.transcript_data.per_track if t.track_id == "a"
    ]
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project)


def _agent_items(svc: DocumentSyncService) -> list[EditDecision]:
    return [e for e in load_project(svc.ws.path).edit_decisions if e.author == AGENT]


@pytest.mark.parametrize("command_type", STAGED)
def test_reviewable_types_never_leave_an_orphan_at_off(
    cell: Callable[[AgentReview], DocumentSyncService], command_type: str
) -> None:
    svc = cell("off")
    _only_track_a_speaks(svc)
    before = load_project(svc.ws.path)
    steps = len(before.history.entries)
    result, added = _through_tools(svc, command_type)
    after = load_project(svc.ws.path)
    assert result["status"] == "applied"
    assert [c.model_dump() for c in after.clips] != [c.model_dump() for c in before.clips]
    assert [e.author for e in after.history.entries[steps:] if e.author != "system"] == [AGENT]
    assert not [e for e in _agent_items(svc) if not e.applied and not e.review_required]
    assert not added

    asked = cell("off")
    _only_track_a_speaks(asked)
    clips = [c.model_dump() for c in asked.ws.project.clips]
    result, pending = _through_tools(asked, command_type, review_required=True)
    assert result["status"] == "pending_host_approval"
    assert pending
    assert all(e.review_required and not e.applied and e.author == AGENT for e in pending)
    assert [c.model_dump() for c in load_project(asked.ws.path).clips] == clips


@pytest.mark.parametrize("command_type", STAGED[1:4])
def test_a_cut_the_acoustic_check_holds_stays_queued_and_is_not_reported_applied(
    cell: Callable[[AgentReview], DocumentSyncService], command_type: str
) -> None:
    svc = cell("off")
    clips = [c.model_dump() for c in svc.ws.project.clips]
    result, pending = _through_tools(svc, command_type)
    assert result["status"] != "applied"
    assert pending
    assert all(e.review_required and not e.applied and e.author == AGENT for e in pending)
    assert [c.model_dump() for c in load_project(svc.ws.path).clips] == clips


def test_a_plan_entry_under_a_review_request_pends_whatever_it_says_about_applied(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("off")
    _only_track_a_speaks(svc)
    clips = [c.model_dump() for c in svc.ws.project.clips]
    edits = [{"track_id": "a", "start": 1.0, "end": 1.4, "applied": True}]
    result, pending = _through_tools(svc, "ApplyEditPlan", edits=edits, review_required=True)
    assert result["status"] == "pending_host_approval"
    assert [(e.review_required, e.applied) for e in pending] == [(True, False)]
    assert [c.model_dump() for c in load_project(svc.ws.path).clips] == clips


def test_a_plan_applies_only_the_entries_that_did_not_ask_for_review_at_off(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("off")
    _only_track_a_speaks(svc)
    edits = [
        {"track_id": "a", "start": 1.0, "end": 1.4},
        {"track_id": "a", "start": 3.0, "end": 3.4, "review_required": True},
        {"track_id": "a", "start": 4.5, "end": 4.9, "applied": False},
    ]
    _, pending = _through_tools(svc, "ApplyEditPlan", edits=edits)
    assert len(pending) == 2
    assert all(e.start > 2 for e in pending)
    assert all(e.review_required and not e.applied for e in pending)
    assert not [e for e in _agent_items(svc) if not e.applied and not e.review_required]


@pytest.mark.parametrize("command_type", PROPOSED)
def test_proposed_types_apply_at_off_unless_the_agent_asks_for_review(
    cell: Callable[[AgentReview], DocumentSyncService], command_type: str
) -> None:
    applied = cell("off")
    before = load_project(applied.ws.path)
    result, added = _through_tools(applied, command_type)
    after = load_project(applied.ws.path)
    assert result["status"] == "applied" and result["pending"] is False
    assert not added
    assert [e.operation for e in after.history.entries if e.operation][-1] != "propose_command"
    changed = (
        after.editorial.chapters != before.editorial.chapters
        or after.mix.model_dump_json() != before.mix.model_dump_json()
    )
    assert changed or command_type == "ProposeDucking"
    asked = cell("off")
    result, pending = _through_tools(asked, command_type, review_required=True)
    assert result["status"] == "pending_review"
    assert pending
    assert all(e.review_required and not e.applied and e.author == AGENT for e in pending)


@pytest.mark.parametrize("command_type", REVIEWABLE)
def test_reviewable_types_pend_at_required_even_when_the_agent_says_false(
    cell: Callable[[AgentReview], DocumentSyncService], command_type: str
) -> None:
    for index, extra in enumerate(({}, {"review_required": False})):
        svc = cell("required")
        clips = [c.model_dump() for c in svc.ws.project.clips]
        chapters = list(svc.ws.project.editorial.chapters)
        _, added = _through_tools(svc, command_type, **extra)
        assert added, index
        assert all(e.review_required and not e.applied and e.author == AGENT for e in added)
        after = load_project(svc.ws.path)
        assert [c.model_dump() for c in after.clips] == clips
        assert after.editorial.chapters == chapters


def test_a_plan_entry_that_asks_for_review_pends_at_off(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("off")
    plan = {"edits": [{"track_id": "c", "start": 5.0, "end": 5.5, "review_required": True}]}
    _, added = _through_tools(svc, "ApplyEditPlan", **plan)
    assert [(e.review_required, e.applied) for e in added] == [(True, False)]


def test_a_chapter_proposed_at_off_keeps_its_end_and_url_and_is_one_agent_step(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("off")
    steps = len(_entries(svc))
    _through_tools(svc, "ProposeChapter")
    project = load_project(svc.ws.path)
    chapter = [c for c in project.editorial.chapters if c.title == "Next"]
    assert [(c.time, c.image_url) for c in chapter] == [(5.0, "https://x.test/c")]
    record = project.editorial.edit_log[-1]
    assert (record.params["end"], record.params["url"]) == (6.0, "https://x.test/c")
    added = [e for e in project.history.entries[steps:] if e.operation]
    assert [(e.operation, e.author) for e in added] == [("add_chapter", AGENT)]
    assert not [e for e in project.edit_decisions if e.chapter_proposal is not None]
    asked = cell("off")
    _through_tools(asked, "ProposeChapter", review_required=True)
    (item,) = [e for e in load_project(asked.ws.path).edit_decisions if e.chapter_proposal]
    assert (item.chapter_proposal.end, item.chapter_proposal.url) == (6.0, "https://x.test/c")


def test_a_person_keeps_their_own_review_choice_at_off(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("off")
    reply = host_reply(svc, "ProposeChapter", time=5.0, title="Next")
    assert reply["command"]["payload"]["result"]["pending"] is True


def test_the_override_flag_is_refused_from_an_agent_outside_a_hold(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    carrying = sorted(
        t for t, s in COMMANDS.items() if "override_audio_checks" in s.payload.model_fields
    )
    assert carrying
    for review in ("required", "off"):
        svc = cell(review)  # type: ignore[arg-type]
        for command_type in carrying:
            rule = verdict("host_agent", command_type, agent_review=review)  # type: ignore[arg-type]
            outcome = _agent_override(svc, command_type)
            if rule is Verdict.HOLD:
                assert outcome != "refused:actor_not_permitted", (command_type, review)
            else:
                assert outcome == "refused:actor_not_permitted", (command_type, review, rule)


def _agent_override(svc: DocumentSyncService, command_type: str) -> str:
    if command_type == "ApproveEdits":
        return _agent(svc, command_type, ids=[_stage(svc)], override_audio_checks=True)
    return _agent(svc, command_type, override_audio_checks=True)


def test_an_own_approve_with_the_override_flag_is_refused_at_off(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("off")
    mine = _stage(svc)
    assert (
        _agent(svc, "ApproveEdits", ids=[mine], override_audio_checks=True)
        == "refused:actor_not_permitted"
    )
    assert mine in [e.id for e in load_project(svc.ws.path).edit_decisions]


def test_an_item_held_at_required_still_replays_after_the_file_flips_to_off(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("required")
    item = hold(svc, "SetEnvelope")
    set_review(svc.ws.path, "off")
    svc = DocumentSyncService.open(svc.ws.path)
    result = host(svc, "ApproveEdits", ids=[item])
    assert result["approved_ids"] == [item] and result["held"] == []
    assert held_items(svc) == []


def test_a_held_type_this_build_does_not_know_stays_pending_and_keeps_the_click(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("required")
    known = hold(svc, "SetEnvelope")
    with write_grant(WriteGrantKind.DISPATCHER):
        unknown = EditService(svc.ws).propose_command(
            command_type="CommandFromANewerBuild",
            payload={},
            proposed_command_id="stored-newer",
            summary="Held CommandFromANewerBuild",
            overrides_audio_checks=False,
            span=None,
            track_ids=[],
            author=AGENT,
        )
    result = host(svc, "ApproveEdits", ids=[unknown.id, known])
    assert [(h["id"], h["code"]) for h in result["held"]] == [
        (unknown.id, "document_command_unknown")
    ]
    assert result["approved_ids"] == [known]
    assert [e.id for e in held_items(svc)] == [unknown.id]


def test_replay_is_pinned_to_required_for_a_type_that_was_never_holdable(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("off")
    with write_grant(WriteGrantKind.DISPATCHER):
        decision = EditService(svc.ws).propose_command(
            command_type="UndoHistory",
            payload={"expected_head_id": svc.ws.project.history.head_id()},
            proposed_command_id="stored-undo",
            summary="Held UndoHistory",
            overrides_audio_checks=False,
            span=None,
            track_ids=[],
            author=AGENT,
        )
    result = host(svc, "ApproveEdits", ids=[decision.id])
    assert [(h["id"], h["code"]) for h in result["held"]] == [(decision.id, "command_not_held")]


def test_guests_see_an_applied_agent_cut_with_a_generic_reason_and_nothing_pending(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("off")
    applied = _stage(svc, start=5.0)
    _approve(svc, [applied])
    pending = _stage(svc, start=6.0)
    view = _guest_view(svc)
    ids = [r["id"] for r in view["applied_edits"]["records"]]
    assert applied in str(view["applied_edits"]) or ids
    reasons = {str(r.get("reason")) for r in view["applied_edits"]["records"]}
    assert not any(r.startswith("agent:") for r in reasons)
    assert all("applied_by" not in r for r in view["applied_edits"]["records"])
    assert "agent:" not in str(view["applied_edits"])
    assert pending not in str(view["pending_edits"])
    assert view["history"]["entries"] == []
    assert "agent_review" not in view["meta"]


def _guest_view(svc: DocumentSyncService) -> dict[str, Any]:
    from podcast_mcp.gui.assembler import build_project_view

    raw = build_project_view(svc.ws, audience="host").model_dump(mode="json")
    return dict(sanitize_guest_project_view(raw))


def test_describe_columns_equal_the_table() -> None:
    rows = {r.type: r.model_dump() for r in describe_document_commands()}
    assert set(rows) == set(COMMANDS)
    for command_type, spec in COMMANDS.items():
        row = rows[command_type]
        assert row["agent_outcome"] == verdict("host_agent", command_type).value
        assert (
            row["agent_outcome_off"]
            == verdict("host_agent", command_type, agent_review="off").value
        )
        reason = getattr(spec.agent, "reason", None)
        assert row["agent_reason"] == reason
    for command_type in ("ApproveEdits", "UpdatePendingEdit", "UndoHistory", "RedoHistory"):
        assert rows[command_type]["agent_outcome_off"] == Verdict.ALLOW_OWN.value
    assert isinstance(COMMANDS["ApproveEdits"].agent_off, AllowOwn)
    assert rows["ApproveEdits"]["agent_reason_off"] == COMMANDS["ApproveEdits"].agent_off.reason
    assert "own" in str(rows["ApproveEdits"]["agent_reason_off"])
    assert rows["ProposeChapter"]["agent_reason_off"] == (
        "applies at off; credited to the agent and undoable in History"
    )
    assert rows["RestoreHistory"]["agent_reason_off"] == rows["RestoreHistory"]["agent_reason"]
    assert rows["RestoreHistory"]["agent_reason_off"]
    assert rows["EditSelectedRange"]["agent_reason_off"] is None


def test_only_the_named_commands_carry_an_explicit_off_rule() -> None:
    explicit = sorted(t for t, s in COMMANDS.items() if s.agent_off is not None)
    assert explicit == [
        "AddGlossaryEntry",
        "ApproveEdits",
        "AssignRecordTrack",
        "ClearReviewApproval",
        "DeleteSnapshot",
        "DeleteSocialClip",
        "EditSelectedRange",
        "OpenNetworkViewer",
        "RedoHistory",
        "RejectSocialClips",
        "RemoveGlossaryEntry",
        "RenameSnapshot",
        "RestoreAppliedEdit",
        "RestoreClipBleed",
        "SetActiveReviewVersion",
        "SetExpectedSpeakerCount",
        "SetTranscriptVocabulary",
        "StampReviewGate",
        "UndoHistory",
        "UpdatePendingEdit",
        "UpdateSocialClip",
        "UpdateSocialClipDetails",
    ]


def test_nothing_the_off_column_refuses_ever_applies(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("off")
    for command_type in (
        "RestoreHistory",
        "ProposeCommand",
        "ApplySuggestedActions",
        "ApproveSocialClips",
    ):
        assert verdict("host_agent", command_type, agent_review="off") is Verdict.REFUSE
        assert _agent(svc, command_type) == "refused:actor_not_permitted"


@pytest.mark.parametrize("intent", [None, "apply", "propose"])
@pytest.mark.parametrize("actor", [NAMED_AGENT, HTTP_AGENT])
def test_an_agent_range_stays_a_proposal_at_off_whatever_the_intent(
    cell: Callable[[AgentReview], DocumentSyncService], actor: HostAgent, intent: Any
) -> None:
    assert verdict("host_agent", "EditSelectedRange", agent_review="off") is Verdict.PROPOSE
    assert verdict("host_agent", "EditSelectedRange") is Verdict.PROPOSE
    svc = cell("off")
    log = len(svc.ws.project.editorial.edit_log)
    before = {e.id for e in svc.ws.project.edit_decisions}
    reply = svc.submit(agent_command(svc, "EditSelectedRange"), actor=actor, intent=intent)
    assert reply["command"]["payload"]["result"]["proposed"] is True
    project = load_project(svc.ws.path)
    added = [e for e in project.edit_decisions if e.id not in before]
    assert [e.reason for e in added] == ["agent:range"]
    assert len(project.editorial.edit_log) == log


def test_items_queued_at_required_stay_for_the_host_after_the_flip(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("required")
    staged = _stage(svc)
    _, (chapter,) = _through_tools(svc, "ProposeChapter")
    clips = [c.model_dump() for c in svc.ws.project.clips]
    chapters = list(svc.ws.project.editorial.chapters)
    set_review(svc.ws.path, "off")
    svc = DocumentSyncService.open(svc.ws.path)
    for target in (staged, chapter.id):
        assert _approve(svc, [target]) == "refused:actor_not_permitted", target
    after = load_project(svc.ws.path)
    assert {staged, chapter.id} <= {e.id for e in after.edit_decisions if not e.applied}
    assert [c.model_dump() for c in after.clips] == clips
    assert after.editorial.chapters == chapters


def test_an_agent_approves_an_item_it_queued_at_off_and_not_an_unstamped_one(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("off")
    mine = _stage(svc)
    assert next(e for e in svc.ws.project.edit_decisions if e.id == mine).queued_under == "off"
    unstamped = _plant(svc, id="unstamped", author=AGENT)
    assert _approve(svc, [unstamped]) == "refused:actor_not_permitted"
    assert _approve(svc, [mine]) == "ran"
    assert unstamped in [e.id for e in load_project(svc.ws.path).edit_decisions]


def _host_applied_cut(svc: DocumentSyncService, start: float = 6.0) -> str:
    before = {e.id for e in svc.ws.project.edit_decisions}
    host(svc, "StageTimeRangeCut", track_id="c", start=start, end=start + 0.4, review_required=True)
    (item,) = [e for e in svc.ws.project.edit_decisions if e.id not in before]
    host(svc, "ApproveEdits", ids=[item.id])
    return svc.ws.project.editorial.edit_log[-1].id


def test_an_agent_restores_only_edits_it_applied_at_off(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    assert verdict("host_agent", "RestoreAppliedEdit") is Verdict.HOLD
    assert verdict("host_agent", "RestoreAppliedEdit", agent_review="off") is Verdict.ALLOW_OWN
    svc = cell("off")
    theirs = _host_applied_cut(svc)
    assert svc.ws.project.editorial.edit_log[-1].applied_by == "host"
    log = [r.id for r in svc.ws.project.editorial.edit_log]
    assert _agent(svc, "RestoreAppliedEdit", ids=[theirs]) == "refused:actor_not_permitted"
    assert [r.id for r in load_project(svc.ws.path).editorial.edit_log] == log
    mine = _stage(svc, start=8.0)
    assert _approve(svc, [mine]) == "ran"
    record = load_project(svc.ws.path).editorial.edit_log[-1]
    assert record.applied_by == AGENT
    assert _agent(svc, "RestoreAppliedEdit", ids=[record.id]) == "ran"
    assert record.id not in [r.id for r in load_project(svc.ws.path).editorial.edit_log]
    assert load_project(svc.ws.path).history.entries[-1].author == AGENT


def test_an_applied_edit_with_no_applied_by_is_never_the_agents_to_restore(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("off")
    mine = _stage(svc, start=8.0)
    assert _approve(svc, [mine]) == "ran"
    svc.ws.project.editorial.edit_log[-1].applied_by = None
    record_id = svc.ws.project.editorial.edit_log[-1].id
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(svc.ws.project)
    svc = DocumentSyncService.open(svc.ws.path)
    assert _agent(svc, "RestoreAppliedEdit", ids=[record_id]) == "refused:actor_not_permitted"


def _snapshot_id(svc: DocumentSyncService, name: str) -> str:
    saved = svc.ws.history().snapshot_named(svc.ws.project, name)
    return saved.id


def test_an_agent_deletes_or_renames_only_its_own_snapshot_at_off(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    for command_type in ("RenameSnapshot", "DeleteSnapshot"):
        assert verdict("host_agent", command_type) is Verdict.HOLD
        assert verdict("host_agent", command_type, agent_review="off") is Verdict.ALLOW_OWN
    svc = cell("off")
    host(svc, "SaveSnapshot", name="theirs")
    theirs = _snapshot_id(svc, "theirs")
    assert (
        _agent(svc, "RenameSnapshot", snapshot_id=theirs, name="mine")
        == "refused:actor_not_permitted"
    )
    assert _agent(svc, "DeleteSnapshot", snapshot_id=theirs) == "refused:actor_not_permitted"
    assert _snapshot_id(svc, "theirs") == theirs
    assert _agent(svc, "SaveSnapshot", name="agents") == "ran"
    mine = _snapshot_id(svc, "agents")
    assert _agent(svc, "RenameSnapshot", snapshot_id=mine, name="renamed") == "ran"
    assert _snapshot_id(svc, "renamed") == mine
    assert _agent(svc, "DeleteSnapshot", snapshot_id=mine) == "ran"
    assert _agent(svc, "UndeleteSnapshot", snapshot_id=mine) == "ran"
    assert _snapshot_id(svc, "renamed") == mine


@pytest.mark.parametrize("by", [None, "person", "agent"])
def test_an_agent_feed_pin_reads_as_the_agent(
    cell: Callable[[AgentReview], DocumentSyncService], by: str | None
) -> None:
    svc = cell("off")
    extra = {} if by is None else {"by": by}
    command = agent_command(svc, "SetFeedField", key="item.title", value="Pinned")
    payload = {k: v for k, v in command.payload.items() if k != "by"} | extra
    svc.submit(
        replace(command, payload=dict(validate_payload("SetFeedField", payload))),
        actor=NAMED_AGENT,
    )
    assert load_project(svc.ws.path).feed.pins["item.title"].by == "agent"


def test_an_agent_may_undo_a_host_approved_replay_of_its_own_held_command(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("required")
    _submit(svc, NAMED_AGENT, "SetClipGain", clip_id="first", gain_db=-4.0)
    held = held_items(svc)[-1].id
    set_review(svc.ws.path, "off")
    svc = DocumentSyncService.open(svc.ws.path)
    host(svc, "ApproveEdits", ids=[held])
    assert load_project(svc.ws.path).clips[0].gain_db == -4.0
    assert _undo(svc) == "ran"
    assert load_project(svc.ws.path).clips[0].gain_db == 0.0


@pytest.mark.parametrize("review", ["required", "off"])
def test_the_own_only_rows_hold_a_foreign_target_at_required_and_refuse_it_at_off(
    cell: Callable[[AgentReview], DocumentSyncService], review: AgentReview
) -> None:
    svc = cell(review)
    theirs = _host_applied_cut(svc)
    host(svc, "SaveSnapshot", name="theirs")
    snapshot = _snapshot_id(svc, "theirs")
    log = [r.id for r in svc.ws.project.editorial.edit_log]
    attempts = {
        "RestoreAppliedEdit": {"ids": [theirs]},
        "RenameSnapshot": {"snapshot_id": snapshot, "name": "taken"},
        "DeleteSnapshot": {"snapshot_id": snapshot},
    }
    for command_type, override in attempts.items():
        before = len(held_items(svc))
        outcome = _agent(svc, command_type, **override)
        if review == "off":
            assert outcome == "refused:actor_not_permitted", command_type
            assert len(held_items(svc)) == before
        else:
            assert outcome == "ran", command_type
            assert len(held_items(svc)) == before + 1
    after = load_project(svc.ws.path)
    assert [r.id for r in after.editorial.edit_log] == log
    assert _snapshot_id(svc, "theirs") == snapshot


@pytest.mark.parametrize("by", ["host", "Guest Alice"])
def test_an_agent_credits_a_resolution_and_a_completion_to_itself(
    cell: Callable[[AgentReview], DocumentSyncService], by: str
) -> None:
    svc = cell("off")
    for command_type in ("ResolveComment", "SetActionDone"):
        command = agent_command(svc, command_type)
        payload = command.payload | {"by": by}
        svc.submit(
            replace(command, payload=dict(validate_payload(command_type, payload))),
            actor=NAMED_AGENT,
        )
    comment = next(c for c in load_project(svc.ws.path).comments if c.resolved)
    assert comment.resolved_by == AGENT
    assert [a.completed_by for a in comment.action_items if a.done] == [AGENT]


FORGED_CREDITS = [
    ("ResolveComment", "Caleb (host)"),
    ("SetActionDone", "Guest Alice"),
    ("SetFeedField", "person"),
]


def _assert_agent_credit(svc: DocumentSyncService, command_type: str) -> None:
    project = load_project(svc.ws.path)
    if command_type == "SetFeedField":
        assert project.feed.pins["item.title"].by == "agent"
    elif command_type == "ResolveComment":
        assert [c.resolved_by for c in project.comments if c.resolved] == [AGENT]
    else:
        done = [a.completed_by for c in project.comments for a in c.action_items if a.done]
        assert done == [AGENT]


def _forged(svc: DocumentSyncService, command_type: str, by: str) -> dict[str, Any]:
    extra = {"key": "item.title", "value": "Pinned"} if command_type == "SetFeedField" else {}
    return {**agent_command(svc, command_type, **extra).payload, "by": by}


@pytest.mark.parametrize(("command_type", "by"), FORGED_CREDITS)
def test_a_held_credit_is_the_agent_on_the_card_and_after_the_host_approves(
    cell: Callable[[AgentReview], DocumentSyncService], command_type: str, by: str
) -> None:
    svc = cell("required")
    command = agent_command(svc, command_type)
    forged = replace(command, payload=_forged(svc, command_type, by))
    svc.submit(forged, actor=NAMED_AGENT)
    item = held_items(svc)[-1]
    assert item.command_proposal is not None
    assert item.command_proposal.payload["by"] in (AGENT, "agent")
    assert by not in item.reason
    host(svc, "ApproveEdits", ids=[item.id])
    _assert_agent_credit(svc, command_type)


@pytest.mark.parametrize(("command_type", "by"), FORGED_CREDITS)
def test_an_item_stored_with_a_forged_credit_replays_credited_to_its_agent(
    cell: Callable[[AgentReview], DocumentSyncService], command_type: str, by: str
) -> None:
    svc = cell("required")
    with write_grant(WriteGrantKind.DISPATCHER):
        decision = EditService(svc.ws).propose_command(
            command_type=command_type,
            payload=_forged(svc, command_type, by),
            proposed_command_id=f"stored-{command_type}",
            summary=f"Held {command_type}",
            overrides_audio_checks=False,
            span=None,
            track_ids=[],
            author=AGENT,
        )
    host(svc, "ApproveEdits", ids=[decision.id])
    _assert_agent_credit(svc, command_type)


def test_a_caller_supplied_review_waiver_never_survives_at_required(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("required")
    clips = [c.model_dump() for c in svc.ws.project.clips]
    command = replace(
        agent_command(svc, "StageTimeRangeCut", track_id="c", start=5.0, end=5.4),
        payload={"track_id": "c", "start": 5.0, "end": 5.4, "_review_waived": True},
    )
    svc.submit(command, actor=NAMED_AGENT)
    after = load_project(svc.ws.path)
    assert [c.model_dump() for c in after.clips] == clips
    assert [e for e in _pending(svc) if e.author == AGENT] != []


@pytest.mark.parametrize("review", ["required", "off"])
def test_a_caller_supplied_review_waiver_never_survives_for_a_guest_editor(
    cell: Callable[[AgentReview], DocumentSyncService], review: AgentReview
) -> None:
    svc = cell(review)
    clips = [c.model_dump() for c in svc.ws.project.clips]
    command = replace(
        agent_command(svc, "StageTimeRangeCut", track_id="c", start=5.0, end=5.4),
        payload={"track_id": "c", "start": 5.0, "end": 5.4, "_review_waived": True},
    )
    svc.submit(command, actor=guest_actor(capabilities_for_role("editor"), OWN_AUTHOR))
    after = load_project(svc.ws.path)
    assert [c.model_dump() for c in after.clips] == clips
    assert [e for e in _pending(svc) if e.author != AGENT] != []


def test_an_apply_now_stage_at_off_leaves_an_item_queued_at_required_pending(
    cell: Callable[[AgentReview], DocumentSyncService],
) -> None:
    svc = cell("required")
    held = _stage(svc, start=5.0)
    set_review(svc.ws.path, "off")
    svc = DocumentSyncService.open(svc.ws.path)
    command = agent_command(svc, "StageTimeRangeCut", track_id="c", start=5.4, end=5.8)
    command.payload.pop("review_required", None)
    svc.submit(command, actor=NAMED_AGENT)
    pending = [e for e in _pending(svc) if e.author == AGENT]
    assert [(e.id, e.queued_under) for e in pending] == [(held, "required")]
