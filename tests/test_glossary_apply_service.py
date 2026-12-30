from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

import podcast_mcp.project.history.session as history_session
from podcast_mcp.edits.transcript_correct import TranscriptTextChangedError
from podcast_mcp.models import Transcript, TranscriptWord, load_project, save_project
from podcast_mcp.models.transcript import ArchivedTranscriptWord
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HistoryService, TranscriptService
from podcast_mcp.services.document_sync import (
    DocumentConflictError,
    submit_host_command_result,
    submit_host_document_command,
)
from podcast_mcp.services.media import (
    GlossaryLearnService,
    TranscriptPrecorrectService,
    TranscriptRefineService,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.export_marker import merge_base_marker
from podcast_mcp.util.project_state import ProjectBusyError, project_commit_lock_path

OPERATION = "apply_word_list"


@pytest.fixture(autouse=True)
def _dispatcher_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _words(*texts: str, start: float = 0.0) -> list[TranscriptWord]:
    return [
        TranscriptWord(
            text=t,
            start=start + i * 0.5,
            end=start + i * 0.5 + 0.4,
            confidence=0.8,
            alignment_score=0.7,
        )
        for i, t in enumerate(texts)
    ]


@pytest.fixture
def path(minimal_project: Path) -> Path:
    project = load_project(minimal_project)
    project.transcripts = [
        Transcript(track_id="host", words=_words("so", "wazoo,", "won", "pie", "torch", "again")),
        Transcript(track_id="guest", words=_words("wazoo", "yes")),
        Transcript(track_id="host", source_id="take-b", words=_words("wazoo", "ok", start=40.0)),
    ]
    save_project(project)
    return minimal_project


def _texts(path: Path) -> list[list[str]]:
    return [[w.text for w in tr.words] for tr in load_project(path).transcripts]


def _learn(path: Path, *pairs: tuple[str, str]) -> list[str]:
    service = GlossaryLearnService(ProjectWorkspace.open(path))
    return [str(service.add(heard, fixed)["entry"]["id"]) for heard, fixed in pairs]


def _apply(path: Path, **payload: Any) -> dict[str, Any]:
    return dict(submit_host_command_result(path, "ApplyWordList", {"dry_run": False, **payload}))


def _preview(path: Path) -> dict[str, Any]:
    return dict(submit_host_command_result(path, "ApplyWordList", {"dry_run": True}))


def _operations(path: Path) -> list[str | None]:
    return [entry.operation for entry in load_project(path).history.entries]


def test_apply_fixes_every_transcript_and_returns_the_places_changed(path: Path) -> None:
    _learn(path, ("wazoo", "Wazzu"), ("pie torch", "PyTorch"))

    result = _apply(path)

    assert _texts(path) == [
        ["so", "Wazzu,", "won", "PyTorch", "again"],
        ["Wazzu", "yes"],
        ["Wazzu", "ok"],
    ]
    assert result["changed"] == 4
    assert result["dry_run"] is False
    assert [(t["track_id"], t["source_id"], t["changed"]) for t in result["transcripts"]] == [
        ("host", None, 2),
        ("guest", None, 1),
        ("host", "take-b", 1),
    ]
    assert {t["name"] for t in result["transcripts"]} <= {"host", "guest", "Host", "Guest"}


def _with_bleed_twin(path: Path) -> None:
    project = load_project(path)
    project.transcripts.append(
        Transcript(
            track_id="room",
            words=[
                TranscriptWord(
                    text="Wazoo.",
                    start=0.5,
                    end=0.9,
                    suppressed=True,
                    audibility_status="bleed",
                    dominant_track="host",
                )
            ],
        )
    )
    save_project(project)


def test_apply_rewrites_the_bleed_copy_counts_it_apart_and_undo_restores_it(path: Path) -> None:
    _with_bleed_twin(path)
    before = _texts(path)
    _learn(path, ("wazoo", "Wazzu"))

    preview = _preview(path)
    reply = submit_host_document_command(path, "ApplyWordList", {"dry_run": False})

    assert (preview["changed"], preview["bleed_copies"]) == (3, 1)
    result = reply["command"]["payload"]["result"]
    assert result["changed"] == 3 and result["bleed_copies"] == 1
    assert [t["track_id"] for t in result["transcripts"]] == ["host", "guest", "host"]
    assert _texts(path)[3] == ["Wazzu."]
    twin = load_project(path).transcripts[3].words[0]
    assert (twin.suppressed, twin.audibility_status, twin.dominant_track) == (True, "bleed", "host")

    HistoryService(ProjectWorkspace.open(path)).undo(expected_head_id=reply["history_head_id"])
    assert _texts(path) == before


def test_apply_fixes_the_words_of_a_cut_too_without_counting_them(path: Path) -> None:
    project = load_project(path)
    cut = _words("My", "wazoo", "pie", "torch", "wazoo's", start=2.5)
    project.transcripts[0].words[4:4] = [cut[2].model_copy()]
    project.transcripts[0].archived_words = [
        ArchivedTranscriptWord(ordinal=n, word=word) for n, word in enumerate(cut, 6)
    ]
    project.transcripts[0].archived_words[1].word.text_source = "person"
    save_project(project)
    _learn(path, ("wazoo", "Wazzu"), ("pie torch", "PyTorch"))

    assert _apply(path)["changed"] == 4
    entries = load_project(path).transcripts[0].archived_words
    assert [entry.word.text for entry in entries] == ["My", "wazoo", "PyTorch", "Wazzu's"]


def test_apply_keeps_timing_scores_and_flags_and_does_not_mark_the_transcript_edited(
    path: Path,
) -> None:
    project = load_project(path)
    project.transcripts[0].words[1].suspect_hallucination = True
    save_project(project)
    before = load_project(path).transcripts[0].words
    _learn(path, ("wazoo", "Wazzu"), ("pie torch", "PyTorch"))

    _apply(path)

    after = load_project(path).transcripts[0]
    assert (after.words[1].start, after.words[1].end) == (before[1].start, before[1].end)
    assert after.words[1].alignment_score == 0.7
    assert after.words[1].suspect_hallucination is True
    assert (after.words[3].start, after.words[3].end) == (before[3].start, before[4].end)
    assert after.words[3].alignment_score == 0.7
    assert after.user_edited is False


def test_apply_writes_no_precorrect_report_and_does_not_stale_reconciliation(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stale: list[object] = []
    monkeypatch.setattr(history_session, "mark_reconciliation_stale", stale.append)
    _learn(path, ("wazoo", "Wazzu"))

    _apply(path)

    assert stale == []
    assert not (load_project(path).artifacts_dir() / "transcript_precorrect_report.json").exists()


def test_apply_is_one_history_entry_that_undo_and_redo_move_and_rows_stay(path: Path) -> None:
    before = _texts(path)
    [row_id] = _learn(path, ("wazoo", "Wazzu"))
    entries_before = len(load_project(path).history.entries)

    reply = submit_host_document_command(path, "ApplyWordList", {"dry_run": False})

    history = load_project(path).history
    assert len(history.entries) == entries_before + 1
    assert [e.operation for e in history.entries[-1:]] == [OPERATION]
    assert history.entries[-1].label == "after applying the word list"
    assert reply["history_head_id"] == history.head_id()
    after = _texts(path)
    assert after != before

    service = HistoryService(ProjectWorkspace.open(path))
    service.undo(expected_head_id=reply["history_head_id"])
    assert _texts(path) == before
    ctx_ids = [r["id"] for r in GlossaryLearnService(ProjectWorkspace.open(path)).list()["entries"]]
    assert ctx_ids == [row_id]

    HistoryService(ProjectWorkspace.open(path)).redo()
    GlossaryLearnService(ProjectWorkspace.open(path)).remove(row_id)
    assert _texts(path) == after


def test_a_plan_with_nothing_to_change_leaves_history_alone_and_has_no_head(path: Path) -> None:
    _learn(path, ("absent", "Present"))
    ops = _operations(path)
    head = load_project(path).history.head_id()

    reply = submit_host_document_command(path, "ApplyWordList", {"dry_run": False})

    assert reply["history_head_id"] is None
    assert _operations(path) == ops
    assert load_project(path).history.head_id() == head
    assert reply["command"]["payload"]["result"]["changed"] == 0


def test_an_inactive_row_is_not_applied(path: Path) -> None:
    [row_id] = _learn(path, ("wazoo", "Wazzu"))
    TranscriptPrecorrectService(ProjectWorkspace.open(path)).update_context(
        values={"replacements": [{"match": "wazoo", "replace": "Wazoo!", "match_type": "word"}]}
    )
    listed = GlossaryLearnService(ProjectWorkspace.open(path)).list()["entries"]
    assert [(r["id"], r["active"]) for r in listed] == [(row_id, False)]

    assert _apply(path)["changed"] == 0
    assert _texts(path)[1] == ["wazoo", "yes"]


def test_a_two_to_one_phrase_leaves_a_stale_index_refused_by_the_text_guard(path: Path) -> None:
    _learn(path, ("pie torch", "PyTorch"))
    _apply(path)

    with pytest.raises(TranscriptTextChangedError) as refused:
        TranscriptService(ProjectWorkspace.open(path)).correct_word(
            "host", 4, "Torch", expected_text="torch"
        )
    assert refused.value.code == "transcript_changed"
    assert _texts(path)[0][4] == "again"


def test_apply_after_a_finished_refine_makes_it_stale_and_undo_clears_it(path: Path) -> None:
    refine = TranscriptRefineService(ProjectWorkspace.open(path))
    refine.mark_done(notes="reviewed", source="cli")
    assert refine.gate_status()["clear"] is True
    _learn(path, ("wazoo", "Wazzu"))

    preview = _preview(path)
    assert preview["refine_stale"] is True
    assert refine.gate_status()["clear"] is True

    applied = _apply(path)
    assert applied["refine_stale"] is True
    assert TranscriptRefineService(ProjectWorkspace.open(path)).gate_status()["stale"] is True

    HistoryService(ProjectWorkspace.open(path)).undo()
    status = TranscriptRefineService(ProjectWorkspace.open(path)).gate_status()
    assert status["stale"] is False and status["clear"] is True


def test_a_person_fixed_word_is_held_back_and_counted(path: Path) -> None:
    project = load_project(path)
    word = project.transcripts[1].words[0]
    word.confidence = 1.0
    word.alignment_score = 0.9
    word.text_source = "person"
    save_project(project)
    _learn(path, ("wazoo", "Wazzu"))

    result = _apply(path)

    assert result["held_back"] == 1
    assert result["held_back_unknown"] == 0
    assert result["changed"] == 2
    assert _texts(path)[1] == ["wazoo", "yes"]


def test_a_running_job_refuses_before_planning_and_writes_nothing(path: Path) -> None:
    _learn(path, ("wazoo", "Wazzu"))
    before = _texts(path)
    ops = _operations(path)

    with merge_base_marker(load_project(path)):
        with pytest.raises(CodedValueError) as refused:
            _apply(path)
        preview = _preview(path)

    assert refused.value.code == "job_running"
    assert "run or export" in str(refused.value)
    assert preview["changed"] == 3
    assert _texts(path) == before
    assert _operations(path) == ops


def test_a_held_project_lock_is_busy_and_leaves_no_partial_edit(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from filelock import FileLock

    from podcast_mcp.util import project_state

    _learn(path, ("wazoo", "Wazzu"))
    before = _texts(path)
    lock_path = project_commit_lock_path(load_project(path))
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with FileLock(str(lock_path)):
            held.set()
            release.wait(30)

    holder = threading.Thread(target=hold)
    holder.start()
    monkeypatch.setattr(project_state, "PROJECT_COMMIT_LOCK_TIMEOUT_SEC", 0.3)
    try:
        assert held.wait(30)
        with pytest.raises(ProjectBusyError):
            _apply(path)
    finally:
        release.set()
        holder.join(30)

    assert _texts(path) == before


def test_a_preview_changes_neither_the_project_nor_the_journal(path: Path) -> None:
    _learn(path, ("wazoo", "Wazzu"))
    project_bytes = path.read_bytes()
    journal = load_project(path).document_sync

    preview = _preview(path)

    assert preview["dry_run"] is True and preview["changed"] == 3
    assert preview["plan_token"]
    assert path.read_bytes() == project_bytes
    assert load_project(path).document_sync == journal


def test_a_changed_plan_is_refused_with_the_stale_code_and_nothing_is_written(path: Path) -> None:
    _learn(path, ("wazoo", "Wazzu"))
    token = _preview(path)["plan_token"]
    _learn(path, ("pie torch", "PyTorch"))
    before = _texts(path)

    with pytest.raises(DocumentConflictError) as refused:
        _apply(path, expected_plan_token=token)

    assert refused.value.code == "word_list_plan_stale"
    assert _texts(path) == before


def test_the_previewed_token_applies_exactly_that_plan(path: Path) -> None:
    _learn(path, ("wazoo", "Wazzu"))
    preview = _preview(path)

    applied = _apply(path, expected_plan_token=preview["plan_token"])

    assert applied["changed"] == preview["changed"]
    assert applied["plan_token"] == preview["plan_token"]


def test_the_applied_command_is_saved_as_the_last_command_and_a_future_type_still_loads(
    path: Path,
) -> None:
    _learn(path, ("wazoo", "Wazzu"))
    submit_host_document_command(path, "ApplyWordList", {"dry_run": False})
    saved = load_project(path).document_sync.last_command
    assert saved is not None and saved.type == "ApplyWordList"
    assert saved.payload["dry_run"] is False

    project = load_project(path)
    assert project.document_sync.last_command is not None
    project.document_sync.last_command.type = "SomeFutureCommand"
    save_project(project)
    reloaded = load_project(path).document_sync.last_command
    assert reloaded is not None and reloaded.type == "SomeFutureCommand"


def test_a_history_entry_with_an_operation_an_older_build_does_not_know_lists_and_undoes(
    path: Path,
) -> None:
    before = _texts(path)
    _learn(path, ("wazoo", "Wazzu"))
    reply = submit_host_document_command(path, "ApplyWordList", {"dry_run": False})
    project = load_project(path)
    project.history.entries[-1].operation = "an_operation_from_a_future_build"
    save_project(project)

    service = HistoryService(ProjectWorkspace.open(path))
    labels = [entry.label for entry in service.list_entries().entries]
    assert "after applying the word list" in labels
    service.undo(expected_head_id=reply["history_head_id"])
    assert _texts(path) == before
    service.redo()
    assert _texts(path) != before


def _post(client: Any, path: Path, seq: int, **payload: Any) -> Any:
    command = {
        "type": "ApplyWordList",
        "payload": payload,
        "client_id": "studio",
        "client_seq": seq,
        "role": "viewer",
    }
    return client.post(f"/api/document/command?path={path}", json=command)


def test_the_http_command_returns_the_result_the_head_and_the_refusal_codes(path: Path) -> None:
    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app

    client = TestClient(create_app())
    _learn(path, ("wazoo", "Wazzu"))

    preview = _post(client, path, 1, dry_run=True)
    assert preview.status_code == 200, preview.text
    result = preview.json()["command"]["payload"]["result"]
    assert (result["dry_run"], result["changed"]) == (True, 3)
    assert _texts(path)[1] == ["wazoo", "yes"]

    with merge_base_marker(load_project(path)):
        running = _post(client, path, 2, dry_run=False)
    assert running.headers["X-Sharecut-Error-Code"] == "job_running"
    assert running.status_code == 400

    stale = _post(client, path, 3, dry_run=False, expected_plan_token="0" * 64)
    assert stale.status_code == 409
    assert stale.headers["X-Sharecut-Error-Code"] == "word_list_plan_stale"

    applied = _post(client, path, 4, dry_run=False, expected_plan_token=result["plan_token"])
    assert applied.status_code == 200
    body = applied.json()
    assert body["command"]["payload"]["result"]["changed"] == 3
    assert body["history_head_id"] == load_project(path).history.head_id()
    assert _texts(path)[1] == ["Wazzu", "yes"]

    nothing = _post(client, path, 5, dry_run=False)
    assert nothing.status_code == 200
    assert nothing.json().get("history_head_id") is None


def test_a_confirmation_between_preview_and_apply_makes_the_plan_stale(path: Path) -> None:
    _learn(path, ("wazoo", "Wazzu"))
    token = _preview(path)["plan_token"]
    project = load_project(path)
    project.transcripts[1].words[0].text_source = "person"
    project.transcripts[1].words[0].confidence = 1.0
    save_project(project)

    with pytest.raises(DocumentConflictError) as refused:
        _apply(path, expected_plan_token=token)

    assert refused.value.code == "word_list_plan_stale"


def test_an_unknown_word_is_held_and_reported_apart_in_preview_and_apply(path: Path) -> None:
    project = load_project(path)
    project.transcripts[1].words[0].text_source = "unknown"
    project.transcripts[1].words[0].confidence = 1.0
    project.transcripts[0].words[1].text_source = "person"
    project.transcripts[0].words[1].confidence = 1.0
    save_project(project)
    _learn(path, ("wazoo", "Wazzu"))

    preview = _preview(path)
    result = _apply(path)

    assert (preview["held_back"], preview["held_back_unknown"]) == (2, 1)
    assert (result["held_back"], result["held_back_unknown"], result["changed"]) == (2, 1, 1)
    assert [tr.words[0].text_source for tr in load_project(path).transcripts][1] == "unknown"
    assert load_project(path).transcripts[2].words[0].text_source == "auto"


def test_undo_and_redo_of_a_correction_restore_and_reapply_the_source(path: Path) -> None:
    TranscriptService(ProjectWorkspace.open(path)).correct_word("guest", 1, "YES")
    assert load_project(path).transcripts[1].words[1].text_source == "person"

    HistoryService(ProjectWorkspace.open(path)).undo()
    undone = load_project(path).transcripts[1].words[1]
    assert (undone.text, undone.text_source) == ("yes", "asr")

    HistoryService(ProjectWorkspace.open(path)).redo()
    redone = load_project(path).transcripts[1].words[1]
    assert (redone.text, redone.text_source) == ("YES", "person")
