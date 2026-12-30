from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import yaml
from filelock import Timeout
from mcp.client import Client
from mcp.types import Implementation

from fixtures.command_samples import SAMPLES, build_fixture_project
from hold_support import head_seq, held_items, host, host_reply, journal, open_cell
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools.document import submit_document_command_tool
from podcast_mcp.models import load_project, save_project
from podcast_mcp.models.actor import without_actor
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.project import transcript_context as tc_module
from podcast_mcp.project.store import ProjectStore, WriteGrantKind, write_grant
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.actor_policy import verdict
from podcast_mcp.services.document_sync.handlers import context_writes
from podcast_mcp.services.document_sync.registry import COMMANDS
from podcast_mcp.services.media import (
    GlossaryLearnService,
    SpeakerService,
    TranscriptPrecorrectService,
)
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.project_state import ProjectBusyError

CLAUDE = Implementation(name="claude-code", version="1")
WRITERS = [
    ("SetTranscriptVocabulary", "set_transcript_vocabulary_tool"),
    ("AddGlossaryEntry", "add_glossary_entry_tool"),
    ("RemoveGlossaryEntry", "remove_glossary_entry_tool"),
    ("SetExpectedSpeakerCount", "speaker_set_count_tool"),
]


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_fixture_project(tmp_path_factory.mktemp("ctxw") / "template")


@pytest.fixture
def svc(template: Path, tmp_path: Path) -> DocumentSyncService:
    return open_cell(template, tmp_path)


def _sidecar(svc: DocumentSyncService) -> Path:
    return Path(svc.ws.path).parent / "transcript_context.yaml"


def _bytes(svc: DocumentSyncService) -> bytes | None:
    path = _sidecar(svc)
    return path.read_bytes() if path.exists() else None


def _set_review(svc: DocumentSyncService, review: str) -> None:
    project = load_project(Path(svc.ws.path))
    project.meta.agent_review = review  # type: ignore[assignment]
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project)
    svc.ws.reload()


async def _call(
    svc: DocumentSyncService, tool: str, *, error: bool = False, **arguments: Any
) -> Any:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            reply = await client.call_tool(tool, {"project_path": str(svc.ws.path), **arguments})
    assert (reply.is_error is True) is error, reply.content
    return reply if error else json.loads(reply.content[0].text)


def _approve(svc: DocumentSyncService, ids: list[str]) -> dict[str, Any]:
    return host(svc, "ApproveEdits", ids=ids)


def _pending(svc: DocumentSyncService) -> list[str]:
    return [e.id for e in load_project(Path(svc.ws.path)).edit_decisions if e.command_proposal]


def _rows(svc: DocumentSyncService, command_type: str, after: int = 0) -> list[dict[str, Any]]:
    return [r for r in journal(svc, after) if r["type"] == command_type]


def _entries(svc: DocumentSyncService) -> list[dict[str, Any]]:
    svc.ws.reload()
    return list(GlossaryLearnService(svc.ws).list()["entries"])


async def _hold_add(svc: DocumentSyncService) -> str:
    reply = await _call(svc, "add_glossary_entry_tool", heard="wazoo", corrected="Wazzu")
    (item_id,) = reply["proposal_ids"]
    svc.ws.reload()
    return str(item_id)


_ARGS = {
    "set_transcript_vocabulary_tool": {
        "terms": ["Wazzu"],
        "guest_names": ["Ada"],
        "base_revision": None,
    },
    "add_glossary_entry_tool": {"heard": "wazoo", "corrected": "Wazzu"},
    "speaker_set_count_tool": {"expected_speaker_count": 3},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", sorted(_ARGS))
async def test_each_context_tool_holds_for_an_agent_and_writes_nothing(
    svc: DocumentSyncService, tool: str
) -> None:
    before = _bytes(svc)
    reply = await _call(svc, tool, **_ARGS[tool])
    assert reply["status"] == "pending_host_approval"
    assert len(reply["proposal_ids"]) == 1
    assert _bytes(svc) == before
    assert _pending(svc) == reply["proposal_ids"]


@pytest.mark.asyncio
async def test_a_held_glossary_add_has_no_entry_id_and_the_list_has_one_after_approval(
    svc: DocumentSyncService,
) -> None:
    reply = await _call(svc, "add_glossary_entry_tool", heard="wazoo", corrected="Wazzu")
    assert "entry" not in reply
    assert "entry_id" not in json.dumps(reply)
    svc.ws.reload()
    assert _entries(svc) == []
    _approve(svc, reply["proposal_ids"])
    (entry,) = _entries(svc)
    assert entry["id"]
    assert (entry["match"], entry["replace"]) == ("wazoo", "Wazzu")


@pytest.mark.asyncio
async def test_approving_held_context_writes_applies_each_with_no_history_step(
    svc: DocumentSyncService,
) -> None:
    ids: list[str] = []
    for tool in sorted(_ARGS):
        ids += (await _call(svc, tool, **_ARGS[tool]))["proposal_ids"]
        svc.ws.reload()
    steps = len(svc.ws.project.history.entries)
    seq0 = head_seq(svc)
    result = _approve(svc, ids)
    assert sorted(result["approved_ids"]) == sorted(ids)
    assert held_items(svc) == []
    assert len(svc.ws.project.history.entries) == steps
    text = _sidecar(svc).read_text("utf-8")
    assert "Wazzu" in text
    assert "Ada" in text
    assert "expected_speaker_count: 3" in text
    for command_type in ("SetTranscriptVocabulary", "AddGlossaryEntry", "SetExpectedSpeakerCount"):
        assert len(_rows(svc, command_type, seq0)) == 1
    assert all(any(i in r.decision_ids for r in svc.ws.project.editorial.edit_log) for i in ids)
    proposals = _rows(svc, "ProposeCommand")
    assert {r["audit"]["actor_author"] for r in proposals} == {"agent:claude-code"}


@pytest.mark.asyncio
async def test_a_held_remove_deletes_the_entry_only_when_approved(
    svc: DocumentSyncService,
) -> None:
    _approve(svc, [await _hold_add(svc)])
    (entry,) = _entries(svc)
    held = await _call(svc, "remove_glossary_entry_tool", entry_id=entry["id"])
    assert held["status"] == "pending_host_approval"
    assert len(_entries(svc)) == 1
    _approve(svc, held["proposal_ids"])
    assert _entries(svc) == []


@pytest.mark.asyncio
async def test_a_second_approval_finds_nothing(svc: DocumentSyncService) -> None:
    item_id = await _hold_add(svc)
    _approve(svc, [item_id])
    stamped = _bytes(svc)
    seq0 = head_seq(svc)
    assert _approve(svc, [item_id]) == {"count": 0}
    assert _rows(svc, "AddGlossaryEntry", seq0) == []
    assert _bytes(svc) == stamped


@pytest.mark.asyncio
async def test_a_rule_already_listed_and_an_entry_already_gone_are_answered_without_holding(
    svc: DocumentSyncService,
) -> None:
    _approve(svc, [await _hold_add(svc)])
    again = await _call(svc, "add_glossary_entry_tool", heard="wazoo", corrected="Wazzu")
    assert again["already"] is True
    gone = await _call(svc, "remove_glossary_entry_tool", entry_id="nothing-here")
    assert gone["removed"] is False
    assert _pending(svc) == []


@pytest.mark.asyncio
async def test_a_rule_that_cannot_be_learned_is_refused_before_holding(
    svc: DocumentSyncService,
) -> None:
    reply = await _call(svc, "add_glossary_entry_tool", error=True, heard="a", corrected="b")
    assert reply.structured_content["error_code"] == "glossary_not_learnable"
    assert _pending(svc) == []


@pytest.mark.asyncio
async def test_a_stale_vocabulary_revision_is_refused_before_holding(
    svc: DocumentSyncService,
) -> None:
    host(svc, "SetTranscriptVocabulary", terms=["First"], guest_names=[], base_revision=None)
    reply = await _call(
        svc,
        "set_transcript_vocabulary_tool",
        error=True,
        terms=["Second"],
        guest_names=[],
        base_revision=None,
    )
    assert reply.structured_content["error_code"] == "vocabulary_conflict"
    assert _pending(svc) == []


@pytest.mark.asyncio
async def test_a_vocabulary_change_after_the_hold_keeps_the_item_pending(
    svc: DocumentSyncService,
) -> None:
    (item_id,) = (
        await _call(
            svc, "set_transcript_vocabulary_tool", **_ARGS["set_transcript_vocabulary_tool"]
        )
    )["proposal_ids"]
    svc.ws.reload()
    host(svc, "SetTranscriptVocabulary", terms=["Other"], guest_names=[], base_revision=None)
    before = _bytes(svc)
    result = _approve(svc, [item_id])
    assert [h["code"] for h in result["held"]] == ["vocabulary_conflict"]
    assert _pending(svc) == [item_id]
    assert _bytes(svc) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("generic", [False, True])
@pytest.mark.parametrize("revised", [False, True])
@pytest.mark.parametrize("edited", ["terms", "guest_names"])
async def test_a_hand_edit_after_the_hold_is_kept_and_the_item_stays_pending(
    svc: DocumentSyncService, edited: str, revised: bool, generic: bool
) -> None:
    if revised:
        host(svc, "SetTranscriptVocabulary", terms=["A"], guest_names=["Bo"], base_revision=None)
    else:
        _sidecar(svc).write_text("terms: [A]\nguest_names: [Bo]\n", encoding="utf-8")
    saved = yaml.safe_load(_sidecar(svc).read_text("utf-8"))
    asked = {
        "terms": ["A", "Zed"],
        "guest_names": ["Bo"],
        "base_revision": saved.get("vocabulary_revision"),
    }
    if generic:
        item_id = await _hold_generic(svc, "SetTranscriptVocabulary", **asked)
    else:
        (item_id,) = (await _call(svc, "set_transcript_vocabulary_tool", **asked))["proposal_ids"]
        svc.ws.reload()
    saved[edited].append("Typed by the host")
    _sidecar(svc).write_text(yaml.safe_dump(saved), encoding="utf-8")
    before = _bytes(svc)
    result = _approve(svc, [item_id])
    assert [h["code"] for h in result["held"]] == ["vocabulary_conflict"]
    assert _pending(svc) == [item_id]
    assert _bytes(svc) == before


@pytest.mark.asyncio
async def test_an_item_held_before_the_lists_were_pinned_still_applies(
    svc: DocumentSyncService,
) -> None:
    item_id = await _hold_generic(
        svc, "SetTranscriptVocabulary", terms=["Zed"], guest_names=[], base_revision=None
    )
    project = load_project(Path(svc.ws.path))
    (item,) = [e for e in project.edit_decisions if e.id == item_id]
    assert item.command_proposal is not None
    unpinned = {"terms": ["Zed"], "guest_names": [], "base_revision": None}
    item.command_proposal = item.command_proposal.model_copy(update={"payload": unpinned})
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project)
    svc.ws.reload()
    assert _approve(svc, [item_id])["approved_ids"] == [item_id]
    assert "Zed" in _sidecar(svc).read_text("utf-8")


@pytest.mark.asyncio
async def test_an_old_term_over_the_limit_does_not_refuse_a_new_guest_name(
    svc: DocumentSyncService,
) -> None:
    long = "x" * 120
    _sidecar(svc).write_text(f"terms: [{long}]\n", encoding="utf-8")
    asked = {"terms": [long], "guest_names": ["Ana"], "base_revision": None}
    (item_id,) = (await _call(svc, "set_transcript_vocabulary_tool", **asked))["proposal_ids"]
    svc.ws.reload()
    assert _approve(svc, [item_id])["approved_ids"] == [item_id]
    saved = yaml.safe_load(_sidecar(svc).read_text("utf-8"))
    assert (saved["terms"], saved["guest_names"]) == ([long], ["Ana"])


@pytest.mark.parametrize(
    ("terms", "names", "text"),
    [
        (["A", "B", "Zed"], ["Bo"], "add 1 term: Zed"),
        (["B"], ["Bo", "Cy"], "remove 1 term, add 1 guest name: removing A; adding Cy"),
        (
            ["Y", "Z"],
            [],
            "remove 2 terms and 1 guest name, add 2 terms: removing A, B, Bo; adding Y, Z",
        ),
        (["B", "A"], ["Bo"], "same terms and guest names, in a new order or spacing"),
    ],
)
def test_a_held_vocabulary_names_what_it_adds_and_removes(
    terms: list[str], names: list[str], text: str
) -> None:
    pinned = {"base_revision": None, "base_terms": ["A", " B "], "base_guest_names": ["Bo"]}
    summary = COMMANDS["SetTranscriptVocabulary"].describe(
        {"terms": terms, "guest_names": names, **pinned}
    )
    assert summary.text == f"Change the transcript vocabulary: {text}"


def test_a_long_held_vocabulary_keeps_every_count_when_the_line_is_cut() -> None:
    removed = [f"removed term number {n}" for n in range(12)]
    summary = COMMANDS["SetTranscriptVocabulary"].describe(
        {
            "terms": ["Zed"],
            "guest_names": ["Ana"],
            "base_revision": None,
            "base_terms": removed,
            "base_guest_names": [],
        }
    )
    assert summary.text.startswith(
        "Change the transcript vocabulary: remove 12 terms, add 1 term and 1 guest name: "
    )
    assert summary.text.endswith("…")


@pytest.mark.asyncio
async def test_a_hand_typed_number_or_no_is_read_as_text_by_an_assistant_and_the_host(
    svc: DocumentSyncService,
) -> None:
    _sidecar(svc).write_text("terms: [1984]\nguest_names: [No]\n", encoding="utf-8")
    asked = {"terms": ["1984", "Zed"], "guest_names": ["False"], "base_revision": None}
    (item_id,) = (await _call(svc, "set_transcript_vocabulary_tool", **asked))["proposal_ids"]
    svc.ws.reload()
    assert _approve(svc, [item_id])["approved_ids"] == [item_id]
    _sidecar(svc).write_text("terms: [1984]\nguest_names: [No]\n", encoding="utf-8")
    TranscriptPrecorrectService(svc.ws).update_context(values={"show_title": "Show"})
    saved = yaml.safe_load(_sidecar(svc).read_text("utf-8"))
    assert (saved["terms"], saved["guest_names"]) == (["1984"], ["False"])


@pytest.mark.asyncio
async def test_a_failed_save_restores_the_sidecar_and_a_reapproval_applies_once(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    item_id = await _hold_add(svc)
    before = _bytes(svc)
    real = ProjectStore.commit
    calls: list[int] = []

    def flaky(self: ProjectStore, *args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise OSError("disk full")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(tc_module, "CONTEXT_LOCK_TIMEOUT_SEC", 0.1)
    workspace = svc.ws.project.workspace_path()
    outsider: list[bool] = []

    def try_lock() -> None:
        try:
            with tc_module.context_lock(workspace):
                outsider.append(True)
        except Timeout:
            outsider.append(False)

    def locked_flaky(self: ProjectStore, *args: Any, **kwargs: Any) -> Any:
        if not calls:
            thread = threading.Thread(target=try_lock)
            thread.start()
            thread.join(timeout=5)
        return flaky(self, *args, **kwargs)

    monkeypatch.setattr(ProjectStore, "commit", locked_flaky)
    seq0 = head_seq(svc)
    first = _approve(svc, [item_id])
    assert outsider == [False]
    assert first.get("approved_ids", []) == []
    assert _pending(svc) == [item_id]
    assert _bytes(svc) == before
    assert _entries(svc) == []
    second = _approve(svc, [item_id])
    assert second["approved_ids"] == [item_id]
    assert len(_rows(svc, "AddGlossaryEntry", seq0)) == 1
    assert len(_entries(svc)) == 1


@pytest.mark.asyncio
async def test_a_failed_save_puts_an_edited_sidecar_back_byte_for_byte(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    host(svc, "SetExpectedSpeakerCount", count=2)
    before = _bytes(svc)
    assert before is not None
    (item_id,) = (await _call(svc, "speaker_set_count_tool", expected_speaker_count=5))[
        "proposal_ids"
    ]
    svc.ws.reload()

    def broken(self: ProjectStore, *args: Any, **kwargs: Any) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(ProjectStore, "commit", broken)
    _approve(svc, [item_id])
    assert _bytes(svc) == before
    assert _pending(svc) == [item_id]


@pytest.mark.asyncio
async def test_a_held_vocabulary_approval_times_out_cleanly_while_the_context_lock_is_held(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    (item_id,) = (
        await _call(
            svc, "set_transcript_vocabulary_tool", **_ARGS["set_transcript_vocabulary_tool"]
        )
    )["proposal_ids"]
    svc.ws.reload()
    monkeypatch.setattr(tc_module, "CONTEXT_LOCK_TIMEOUT_SEC", 0.1)
    workspace = svc.ws.project.workspace_path()
    started, release = threading.Event(), threading.Event()

    def hold_lock() -> None:
        with tc_module.context_lock(workspace):
            started.set()
            release.wait(timeout=10)

    thread = threading.Thread(target=hold_lock)
    thread.start()
    try:
        assert started.wait(timeout=5)
        began = time.monotonic()
        result = _approve(svc, [item_id])
        assert time.monotonic() - began < 5
        assert result.get("approved_ids", []) == []
        assert [h["code"] for h in result["held"]] == ["replay_failed"]
        assert "busy" in result["held"][0]["reason"]
        assert _pending(svc) == [item_id]
        assert _bytes(svc) is None
    finally:
        release.set()
        thread.join(timeout=5)
    assert _approve(svc, [item_id])["approved_ids"] == [item_id]
    assert "Wazzu" in _sidecar(svc).read_text("utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", sorted(_ARGS))
async def test_each_context_tool_waits_at_off(svc: DocumentSyncService, tool: str) -> None:
    _set_review(svc, "off")
    before = _bytes(svc)
    reply = await _call(svc, tool, **_ARGS[tool])
    assert reply["status"] == "pending_host_approval"
    assert _pending(svc) == reply["proposal_ids"]
    assert _bytes(svc) == before


@pytest.mark.asyncio
async def test_a_removal_at_off_waits(svc: DocumentSyncService) -> None:
    _approve(svc, [await _hold_add(svc)])
    (entry,) = _entries(svc)
    _set_review(svc, "off")
    reply = await _call(svc, "remove_glossary_entry_tool", entry_id=entry["id"])
    assert reply["status"] == "pending_host_approval"
    assert _entries(svc) == [entry]


@pytest.mark.asyncio
async def test_an_agent_count_is_stamped_agent_and_a_split_will_not_trust_it(
    svc: DocumentSyncService,
) -> None:
    (item_id,) = (await _call(svc, "speaker_set_count_tool", expected_speaker_count=3))[
        "proposal_ids"
    ]
    svc.ws.reload()
    _approve(svc, [item_id])
    assert "speaker_count_source: agent" in _sidecar(svc).read_text("utf-8")
    track = svc.ws.project.tracks[0].id
    with pytest.raises(CodedValueError) as refused:
        SpeakerService(svc.ws).check_split(track, speaker_count=None)
    assert refused.value.code == "speaker_split_count_required"


@pytest.mark.asyncio
async def test_an_agent_count_approved_at_off_is_stamped_agent(svc: DocumentSyncService) -> None:
    _set_review(svc, "off")
    reply = await _call(svc, "speaker_set_count_tool", expected_speaker_count=4)
    _approve(svc, reply["proposal_ids"])
    assert "speaker_count_source: agent" in _sidecar(svc).read_text("utf-8")


def test_a_host_person_count_is_stamped_user(svc: DocumentSyncService) -> None:
    result = host(svc, "SetExpectedSpeakerCount", count=2)
    assert result["speaker_count_source"] == "user"
    assert "speaker_count_source: user" in _sidecar(svc).read_text("utf-8")


@pytest.mark.parametrize(
    ("command_type", "payload", "fragment"),
    [
        ("SetTranscriptVocabulary", {"terms": [], "guest_names": []}, "base_revision"),
        ("SetExpectedSpeakerCount", {"count": 0}, "count"),
        ("SetExpectedSpeakerCount", {"count": 2, "source": "user"}, "source"),
        ("AddGlossaryEntry", {"heard": "", "corrected": "x"}, "heard"),
        ("RemoveGlossaryEntry", {"entry_id": "", "match": "a", "replace": "b"}, "entry_id"),
        ("RemoveGlossaryEntry", {"entry_id": "x", "match": "", "replace": "b"}, "match"),
    ],
)
def test_a_generic_submit_without_its_pins_is_invalid(
    svc: DocumentSyncService, command_type: str, payload: dict[str, Any], fragment: str
) -> None:
    with without_actor():
        with pytest.raises(CodedError) as refused:
            submit_document_command_tool(str(svc.ws.path), command_type, payload)
    assert fragment in str(refused.value)
    assert _pending(svc) == []


@pytest.mark.parametrize("command_type", [t for t, _ in WRITERS])
def test_a_guest_cannot_write_the_context(command_type: str) -> None:
    for role in ("guest_viewer", "guest_commenter", "guest_editor"):
        assert verdict(role, command_type) is Verdict.REFUSE
    assert verdict("host_agent", command_type) is Verdict.HOLD
    assert verdict("host_agent", command_type, agent_review="off") is Verdict.HOLD


def test_the_held_labels_lead_with_the_effect() -> None:
    commands = (
        "SetTranscriptVocabulary",
        "AddGlossaryEntry",
        "RemoveGlossaryEntry",
        "SetExpectedSpeakerCount",
    )
    labels = {t: COMMANDS[t].describe(SAMPLES[t](None)).text for t in commands}
    assert labels == {
        "SetTranscriptVocabulary": (
            "Replace the transcript vocabulary with 1 term and 0 guest names (Wazzu);"
            " terms not listed are removed"
        ),
        "AddGlossaryEntry": "Add to the word list: 'wazoo' becomes 'Wazzu'",
        "RemoveGlossaryEntry": "Remove from the word list: 'wazoo' becomes 'Wazzu'",
        "SetExpectedSpeakerCount": (
            "Set the expected speaker count to 2"
            " (recorded as the assistant's count; a split still asks for the count)"
        ),
    }


def test_a_host_write_applies_without_an_epilogue(svc: DocumentSyncService) -> None:
    seq0 = head_seq(svc)
    reply = host_reply(svc, "AddGlossaryEntry", heard="wazoo", corrected="Wazzu")
    assert reply["command"]["payload"]["result"]["added"] is True
    assert len(_rows(svc, "AddGlossaryEntry", seq0)) == 1
    assert held_items(svc) == []


async def _hold_generic(svc: DocumentSyncService, command_type: str, **payload: Any) -> str:
    reply = await _call(
        svc, "submit_document_command_tool", command_type=command_type, payload=payload
    )
    (item_id,) = reply["proposal_ids"]
    svc.ws.reload()
    return str(item_id)


@pytest.mark.asyncio
async def test_a_forged_rule_on_a_generic_remove_is_refused_at_approval(
    svc: DocumentSyncService,
) -> None:
    _approve(svc, [await _hold_add(svc)])
    (entry,) = _entries(svc)
    item_id = await _hold_generic(
        svc, "RemoveGlossaryEntry", entry_id=entry["id"], match="harmless", replace="fine"
    )
    result = _approve(svc, [item_id])
    assert [h["code"] for h in result["held"]] == ["glossary_entry_mismatch"]
    assert _pending(svc) == [item_id]
    assert [e["id"] for e in _entries(svc)] == [entry["id"]]


@pytest.mark.asyncio
async def test_a_rule_the_host_added_meanwhile_keeps_the_add_pending(
    svc: DocumentSyncService,
) -> None:
    item_id = await _hold_add(svc)
    host(svc, "AddGlossaryEntry", heard="wazoo", corrected="Wazzu")
    before = _bytes(svc)
    seq0 = head_seq(svc)
    result = _approve(svc, [item_id])
    assert [h["code"] for h in result["held"]] == ["replay_not_applied"]
    assert _pending(svc) == [item_id]
    assert _bytes(svc) == before
    assert {r["audit"]["outcome"] for r in _rows(svc, "AddGlossaryEntry", seq0)} == {"unchanged"}


@pytest.mark.asyncio
async def test_an_entry_the_host_removed_meanwhile_keeps_the_remove_pending(
    svc: DocumentSyncService,
) -> None:
    _approve(svc, [await _hold_add(svc)])
    (entry,) = _entries(svc)
    held = await _call(svc, "remove_glossary_entry_tool", entry_id=entry["id"])
    svc.ws.reload()
    host(svc, "RemoveGlossaryEntry", entry_id=entry["id"], match="wazoo", replace="Wazzu")
    before = _bytes(svc)
    seq0 = head_seq(svc)
    result = _approve(svc, held["proposal_ids"])
    assert [h["code"] for h in result["held"]] == ["replay_not_applied"]
    assert _pending(svc) == held["proposal_ids"]
    assert _bytes(svc) == before
    assert {r["audit"]["outcome"] for r in _rows(svc, "RemoveGlossaryEntry", seq0)} == {"unchanged"}


@pytest.mark.asyncio
@pytest.mark.parametrize("mark_left", [True, False])
async def test_only_a_stopped_approval_that_left_its_mark_is_approved_again(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch, mark_left: bool
) -> None:
    item_id = await _hold_add(svc)

    class Stopped(BaseException):
        pass

    def stop(_project: object) -> None:
        raise Stopped

    with monkeypatch.context() as patch:
        # A stopped app runs no rollback and no clean-up.
        patch.setattr(context_writes, "settle_without_step", stop)
        patch.setattr(context_writes, "write_bytes_atomic", lambda *_a: None)
        patch.setattr(Path, "unlink", lambda *_a, **_k: None)
        with pytest.raises(Stopped):
            _approve(svc, [item_id])
    svc.ws.reload()
    assert [e["replace"] for e in _entries(svc)] == ["Wazzu"]
    assert _pending(svc) == [item_id]
    (mark,) = (svc.ws.project.artifacts_dir() / "approving").iterdir()
    if not mark_left:
        mark.unlink()

    result = _approve(svc, [item_id])

    if mark_left:
        assert (result["approved_ids"], result["held"], _pending(svc)) == ([item_id], [], [])
        assert not mark.exists()
    else:
        assert [h["code"] for h in result["held"]] == ["replay_not_applied"]
        assert _pending(svc) == [item_id]


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["absolute", "relative"])
async def test_a_tampered_item_id_never_names_a_file_outside_the_marks(
    svc: DocumentSyncService, tmp_path: Path, shape: str
) -> None:
    await _hold_add(svc)
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me", encoding="utf-8")
    marks = svc.ws.project.artifacts_dir() / "approving"
    hostile = str(victim) if shape == "absolute" else os.path.relpath(victim, marks)
    marks.mkdir(parents=True, exist_ok=True)
    project = load_project(Path(svc.ws.path))
    (item,) = [e for e in project.edit_decisions if e.command_proposal]
    item.id = hostile
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project)
    svc.ws.reload()

    result = _approve(svc, [hostile])

    assert result["approved_ids"] == [hostile], result
    assert victim.read_text(encoding="utf-8") == "keep me"


@pytest.mark.asyncio
async def test_a_vocabulary_that_changes_nothing_is_answered_without_holding(
    svc: DocumentSyncService,
) -> None:
    view = host(svc, "SetTranscriptVocabulary", terms=["Wazzu"], guest_names=[], base_revision=None)
    reply = await _call(
        svc,
        "set_transcript_vocabulary_tool",
        terms=["Wazzu"],
        guest_names=[],
        base_revision=view["revision"],
    )
    assert reply["terms"] == ["Wazzu"]
    assert "proposal_ids" not in reply
    assert _pending(svc) == []


@pytest.mark.asyncio
async def test_a_generic_no_op_vocabulary_stays_to_be_rejected(svc: DocumentSyncService) -> None:
    view = host(svc, "SetTranscriptVocabulary", terms=["Wazzu"], guest_names=[], base_revision=None)
    item_id = await _hold_generic(
        svc,
        "SetTranscriptVocabulary",
        terms=["Wazzu"],
        guest_names=[],
        base_revision=view["revision"],
    )
    result = _approve(svc, [item_id])
    assert [h["code"] for h in result["held"]] == ["replay_not_applied"]
    assert _pending(svc) == [item_id]


@pytest.mark.asyncio
async def test_a_project_busy_save_is_not_reported_as_context_busy(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    item_id = await _hold_add(svc)

    def busy(self: ProjectStore, *args: Any, **kwargs: Any) -> Any:
        raise ProjectBusyError("project is busy")

    monkeypatch.setattr(ProjectStore, "commit", busy)
    result = _approve(svc, [item_id])
    assert result.get("approved_ids", []) == []
    assert all("Transcript context is busy" not in h["reason"] for h in result["held"])
    assert _pending(svc) == [item_id]
