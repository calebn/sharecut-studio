from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest
import yaml

import podcast_mcp.project.transcript_context as tc_module
from podcast_mcp.edits.glossary_learn import LEARNED_LIST_LIMIT, learned_id
from podcast_mcp.models import Transcript, TranscriptWord, load_project, save_project
from podcast_mcp.project.transcript_context import (
    LearnedReplacement,
    TranscriptContext,
    load_transcript_context,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.guest_transcript_ops import guest_save_vocabulary
from podcast_mcp.services.media import (
    GlossaryConflictError,
    GlossaryFullError,
    GlossaryLearnService,
    GlossaryNotLearnableError,
    SpeakerService,
    TranscriptContextBusyError,
    TranscriptPrecorrectService,
)

CONTEXT_FILE = "transcript_context.yaml"


def _words(*texts: str) -> list[TranscriptWord]:
    return [
        TranscriptWord(text=t, start=i * 0.5, end=i * 0.5 + 0.4, confidence=0.8)
        for i, t in enumerate(texts)
    ]


@pytest.fixture
def ws(minimal_project: Path) -> ProjectWorkspace:
    project = load_project(minimal_project)
    project.transcripts = [
        Transcript(track_id="host", words=_words("so", "wazoo,", "won", "and", "wazoo", "again"))
    ]
    save_project(project)
    return ProjectWorkspace.open(minimal_project)


def _yaml(ws: ProjectWorkspace) -> dict[str, Any]:
    path = ws.project.workspace_path() / CONTEXT_FILE
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _ids(ws: ProjectWorkspace) -> list[str]:
    return [
        row.id for row in load_transcript_context(ws.project.workspace_path()).learned_replacements
    ]


def test_add_and_remove_round_trip_leaves_other_keys_alone(ws: ProjectWorkspace) -> None:
    TranscriptPrecorrectService(ws).update_context(
        values={
            "show_title": "Show",
            "replacements": [{"match": "teh", "replace": "the", "match_type": "word"}],
        },
        terms=["Alpha"],
    )
    before = _yaml(ws)
    service = GlossaryLearnService(ws)

    added = service.add("wazoo", "Wazzu")
    assert added["added"] is True and added["already"] is False
    entry = added["entry"]
    assert entry["id"] == learned_id("wazoo", "Wazzu")
    assert entry["scope"] == "episode"
    after_add = _yaml(ws)
    assert {k: v for k, v in after_add.items() if k != "learned_replacements"} == before
    assert [r["id"] for r in after_add["learned_replacements"]] == [entry["id"]]

    removed = service.remove(entry["id"])
    assert removed["removed"] is True and removed["entry"] == entry
    assert {k: v for k, v in _yaml(ws).items() if k != "learned_replacements"} == before
    assert _yaml(ws)["learned_replacements"] == []


def test_add_never_changes_the_vocabulary_revision(ws: ProjectWorkspace) -> None:
    precorrect = TranscriptPrecorrectService(ws)
    precorrect.update_context(terms=["Alpha"])
    revision = precorrect.get_vocabulary()["revision"]
    GlossaryLearnService(ws).add("wazoo", "Wazzu")
    assert precorrect.get_vocabulary()["revision"] == revision


def test_add_twice_is_already_and_writes_once(ws: ProjectWorkspace) -> None:
    service = GlossaryLearnService(ws)
    first = service.add("wazoo", "Wazzu")
    second = service.add("Wazoo", "Wazzu")
    assert (second["added"], second["already"]) == (False, True)
    assert second["entry"]["id"] == first["entry"]["id"]
    assert second["entry"]["added_at"] == first["entry"]["added_at"]
    assert len(service.list()["entries"]) == 1


def test_add_after_the_token_is_preserved_is_already_and_writes_nothing(
    ws: ProjectWorkspace,
) -> None:
    service = GlossaryLearnService(ws)
    first = service.add("wazoo", "Wazzu")
    TranscriptPrecorrectService(ws).update_context(values={"preserve_tokens": ["wazoo"]})
    before = _yaml(ws)
    again = service.add("wazoo", "Wazzu")
    assert (again["added"], again["already"]) == (False, True)
    assert again["entry"] == first["entry"]
    assert _yaml(ws) == before
    with pytest.raises(GlossaryNotLearnableError):
        service.add("wazoo", "Wazu")


def test_list_marks_a_row_a_hand_rule_overrides_as_inactive(ws: ProjectWorkspace) -> None:
    service = GlossaryLearnService(ws)
    service.add("wazoo", "Wazzu")
    service.add("cube cuddle", "kubectl")
    TranscriptPrecorrectService(ws).update_context(
        values={"replacements": [{"match": "wazzu", "replace": "Wazoo", "match_type": "word"}]}
    )
    listed = service.list()["entries"]
    assert {row["match"]: row["active"] for row in listed} == {"wazoo": False, "cube cuddle": True}


def test_refusals_raise_coded_errors(ws: ProjectWorkspace) -> None:
    service = GlossaryLearnService(ws)
    with pytest.raises(GlossaryNotLearnableError) as refused:
        service.add("the", "Thea")
    assert (refused.value.code, refused.value.reason, refused.value.http_status) == (
        "glossary_not_learnable",
        "common_word",
        422,
    )
    service.add("wazoo", "Wazzu")
    with pytest.raises(GlossaryConflictError) as conflict:
        service.add("wazoo", "Wazu")
    assert conflict.value.code == "glossary_conflict"
    assert conflict.value.http_status == 409
    assert "'wazoo' already becomes 'Wazzu'" in str(conflict.value)


def test_add_judges_again_under_the_lock(ws: ProjectWorkspace) -> None:
    service = GlossaryLearnService(ws)
    assert service.suggest("wazoo", "Wazzu")["suggest"] is True
    TranscriptPrecorrectService(ws).update_context(
        values={"replacements": [{"match": "wazoo", "replace": "Wazoo", "match_type": "word"}]}
    )
    with pytest.raises(GlossaryConflictError):
        service.add("wazoo", "Wazzu")
    assert service.list()["entries"] == []


def test_cap_of_200(ws: ProjectWorkspace) -> None:
    rows = [
        LearnedReplacement(f"id{i:03d}", f"zzword{i}", f"Zzword{i}x", "word", "2026-01-01")
        for i in range(LEARNED_LIST_LIMIT)
    ]
    tc_module.write_learned_replacements(ws.project.workspace_path(), rows)
    service = GlossaryLearnService(ws)
    with pytest.raises(GlossaryFullError) as full:
        service.add("wazoo", "Wazzu")
    assert (full.value.code, full.value.http_status) == ("glossary_full", 409)
    assert service.suggest("wazoo", "Wazzu")["reason"] == "list_full"
    assert service.list()["limit"] == LEARNED_LIST_LIMIT
    assert len(service.list()["entries"]) == LEARNED_LIST_LIMIT


def test_remove_is_idempotent_and_exact(ws: ProjectWorkspace) -> None:
    service = GlossaryLearnService(ws)
    entry = service.add("wazoo", "Wazzu")["entry"]
    assert service.remove("nosuchid") == {"removed": False, "entry": None}
    assert service.remove(entry["id"])["removed"] is True
    assert service.remove(entry["id"]) == {"removed": False, "entry": None}


def test_held_lock_raises_busy(ws: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tc_module, "CONTEXT_LOCK_TIMEOUT_SEC", 0.05)
    started = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with tc_module.context_lock(ws.project.workspace_path()):
            started.set()
            release.wait(timeout=5)

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        assert started.wait(timeout=5)
        service = GlossaryLearnService(ws)
        with pytest.raises(TranscriptContextBusyError):
            service.add("wazoo", "Wazzu")
        with pytest.raises(TranscriptContextBusyError):
            service.remove("anything")
    finally:
        release.set()
        thread.join(timeout=5)


def test_suggest_reports_entry_reason_and_occurrences(ws: ProjectWorkspace) -> None:
    service = GlossaryLearnService(ws)
    offer = service.suggest("wazoo", "Wazzu")
    assert offer["suggest"] is True and offer["reason"] is None and offer["scope"] == "episode"
    assert offer["occurrences"] == 2
    assert offer["entry"] is not None and offer["entry"]["added_at"] == ""
    ws.project.transcripts[0].words[1] = (
        ws.project.transcripts[0].words[1].model_copy(update={"suppressed": True})
    )
    assert service.suggest("wazoo", "Wazzu")["occurrences"] == 1
    refused = service.suggest("the", "Thea")
    assert (refused["suggest"], refused["reason"]) == (False, "common_word")
    assert refused["entry"] is not None


def test_suggest_marks_already_and_keeps_the_stored_time(ws: ProjectWorkspace) -> None:
    service = GlossaryLearnService(ws)
    added = service.add("wazoo", "Wazzu")["entry"]
    offer = service.suggest("wazoo", "Wazzu")
    assert (offer["suggest"], offer["already"], offer["reason"]) == (False, True, "already")
    assert offer["entry"] == added


def test_suggest_and_list_write_nothing(ws: ProjectWorkspace) -> None:
    service = GlossaryLearnService(ws)
    service.suggest("wazoo", "Wazzu")
    service.list()
    assert not (ws.project.workspace_path() / CONTEXT_FILE).exists()


def test_learned_rows_survive_every_context_writer(ws: ProjectWorkspace) -> None:
    precorrect = TranscriptPrecorrectService(ws)
    precorrect.update_context(terms=["Alpha"])
    GlossaryLearnService(ws).add("wazoo", "Wazzu")
    ids = _ids(ws)
    assert len(ids) == 1

    precorrect.update_context(values={"show_title": "Show"}, terms=["Beta"])
    assert _ids(ws) == ids

    ctx = load_transcript_context(ws.project.workspace_path(), defaults=ws.effective_config())
    ctx.show_title = "Other"
    precorrect.set_context(ctx)
    assert _ids(ws) == ids

    revision = precorrect.get_vocabulary()["revision"]
    precorrect.set_vocabulary(terms=["Gamma"], guest_names=["Ana"], base_revision=revision)
    assert _ids(ws) == ids

    SpeakerService(ws).set_expected_speaker_count(2)
    assert _ids(ws) == ids

    revision = precorrect.get_vocabulary()["revision"]
    guest_save_vocabulary(ws, "guest", terms=["Delta"], guest_names=[], base_revision=revision)
    assert _ids(ws) == ids
    assert _yaml(ws)["terms"] == ["Delta"]


def test_learned_rule_still_applies_after_a_vocabulary_save(ws: ProjectWorkspace) -> None:
    from podcast_mcp.edits.transcript_precorrect import run_glossary_pass

    GlossaryLearnService(ws).add("wazoo", "Wazzu")
    precorrect = TranscriptPrecorrectService(ws)
    precorrect.set_vocabulary(
        terms=["Alpha"], guest_names=[], base_revision=precorrect.get_vocabulary()["revision"]
    )
    report = run_glossary_pass(ws.project, precorrect.load_context(), dry_run=False)
    assert report["count"] == 2
    assert [w.text for w in ws.project.transcripts[0].words] == [
        "so",
        "Wazzu,",
        "won",
        "and",
        "Wazzu",
        "again",
    ]
    assert all(fix["learned"] is True for fix in report["fixes"])


def test_generic_context_writers_cannot_write_learned_rows(ws: ProjectWorkspace) -> None:
    precorrect = TranscriptPrecorrectService(ws)
    precorrect.update_context(
        values={
            "learned_replacements": [
                {"id": "x", "match": "the", "replace": "Thea", "match_type": "word", "added_at": ""}
            ]
        }
    )
    assert _ids(ws) == []
    entry = GlossaryLearnService(ws).add("wazoo", "Wazzu")["entry"]
    precorrect.set_context(TranscriptContext())
    assert _ids(ws) == [entry["id"]]
    precorrect.update_context(
        values={"learned_replacements": [{"match": "a", "replace": "b", "match_type": "word"}]}
    )
    assert _ids(ws) == [entry["id"]]


def test_a_hand_edited_row_id_is_recomputed_on_load(ws: ProjectWorkspace) -> None:
    path = ws.project.workspace_path() / CONTEXT_FILE
    row = {
        "id": "stored00id00",
        "match": "wazoo",
        "replace": "Wazzu",
        "match_type": "word",
        "added_at": "",
    }
    path.write_text(yaml.safe_dump({"learned_replacements": [row, dict(row, id="other")]}))
    assert _ids(ws) == [learned_id("wazoo", "Wazzu")]
    assert GlossaryLearnService(ws).remove("stored00id00")["removed"] is False
