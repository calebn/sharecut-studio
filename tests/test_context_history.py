"""Word-list, vocabulary and speaker-count changes are History steps a person can take back."""

from __future__ import annotations

import random
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from hold_support import host
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project
from podcast_mcp.project.transcript_context import load_transcript_context
from podcast_mcp.services.app.recent_projects import duplicate_project
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.media.transcript_precorrect import TranscriptPrecorrectService

OLDER = Path(__file__).parent / "fixtures" / "context_2_41"


@pytest.fixture
def older(tmp_path: Path) -> DocumentSyncService:
    """An episode made before the app kept these settings in the project."""
    shutil.copytree(OLDER, tmp_path / "ep")
    path = (tmp_path / "ep" / "project.sharecut").rename(tmp_path / "ep" / "episode.sharecut")
    return DocumentSyncService.open(path)


def _read(svc: DocumentSyncService) -> tuple[Any, ...]:
    ctx = load_transcript_context(load_project(Path(svc.ws.path)))
    return (
        tuple(ctx.terms),
        tuple(ctx.guest_names),
        tuple(sorted((r.match, r.replace) for r in ctx.learned_replacements)),
        ctx.speaker_id.expected_speaker_count,
    )


def _head(svc: DocumentSyncService) -> str:
    svc.ws.reload()
    return svc.ws.project.history.head_id()


def _steps(svc: DocumentSyncService) -> int:
    svc.ws.reload()
    return svc.ws.project.history.cursor


def _undo(svc: DocumentSyncService) -> None:
    host(svc, "UndoHistory", expected_head_id=_head(svc))


def _redo(svc: DocumentSyncService) -> None:
    host(svc, "RedoHistory", expected_head_id=_head(svc))


def _vocabulary(svc: DocumentSyncService, terms: list[str], names: list[str]) -> None:
    ctx = load_transcript_context(load_project(Path(svc.ws.path)))
    host(
        svc,
        "SetTranscriptVocabulary",
        terms=terms,
        guest_names=names,
        base_revision=ctx.vocabulary_revision,
    )


def _remove(svc: DocumentSyncService, match: str) -> None:
    ctx = load_transcript_context(load_project(Path(svc.ws.path)))
    (row,) = [r for r in ctx.learned_replacements if r.match == match]
    host(svc, "RemoveGlossaryEntry", entry_id=row.id, match=row.match, replace=row.replace)


def _yaml(svc: DocumentSyncService) -> bytes:
    return (Path(svc.ws.path).parent / "transcript_context.yaml").read_bytes()


def _hand_edit(svc: DocumentSyncService, **values: Any) -> None:
    path = Path(svc.ws.path).parent / "transcript_context.yaml"
    held = yaml.safe_load(path.read_text("utf-8"))
    path.write_text(yaml.safe_dump({**held, **values}), encoding="utf-8")


def test_an_older_episode_goes_back_to_its_files_values_one_change_at_a_time(
    older: DocumentSyncService,
) -> None:
    file_before = _yaml(older)
    seen = [_read(older)]
    assert seen[0] == (("Alpha",), ("Nadia",), (("wazoo", "Wazzu"),), 3)
    for change in (
        lambda: _vocabulary(older, ["Alpha", "Beta"], ["Nadia"]),
        lambda: host(older, "AddGlossaryEntry", heard="pie torch", corrected="PyTorch"),
        lambda: _remove(older, "wazoo"),
        lambda: host(older, "SetExpectedSpeakerCount", count=5),
    ):
        steps = _steps(older)
        change()
        assert _steps(older) == steps + 1
        seen.append(_read(older))
    assert len(set(seen)) == len(seen)

    for expected in reversed(seen[:-1]):
        _undo(older)
        assert _read(older) == expected
    _undo(older)  # past the first change, into the steps the older version recorded
    assert _read(older) == seen[0]
    assert load_project(Path(older.ws.path)).setup.context == {}
    _redo(older)
    for expected in seen[1:]:
        _redo(older)
        assert _read(older) == expected
    assert _read(DocumentSyncService.open(older.ws.path)) == seen[-1]
    assert _yaml(older) == file_before


def test_a_duplicate_keeps_the_settings_the_app_set(older: DocumentSyncService) -> None:
    _vocabulary(older, ["Alpha", "Beta"], ["Nadia"])
    host(older, "AddGlossaryEntry", heard="pie torch", corrected="PyTorch")
    _remove(older, "wazoo")
    host(older, "SetExpectedSpeakerCount", count=5)

    copy_file, _name = duplicate_project(older.ws.path)

    assert _read(DocumentSyncService.open(copy_file)) == _read(older)


@pytest.mark.parametrize("supplied", ["replacements", "transcribe"])
def test_removing_what_the_show_file_supplies_records_no_step_and_keeps_redo(
    older: DocumentSyncService, supplied: str
) -> None:
    show = Path(older.ws.path).parent / "show_glossary.yaml"
    show.write_text(
        yaml.safe_dump(
            {
                "replacements": [{"match": "foo bar", "replace": "foobar"}],
                "transcribe": {"model": "small"},
            }
        ),
        encoding="utf-8",
    )
    _vocabulary(older, ["Alpha", "Beta"], ["Nadia"])
    _undo(older)
    steps, setup = _steps(older), older.ws.project.setup
    service = TranscriptPrecorrectService(ProjectWorkspace.open(older.ws.path))
    ctx = service.load_context()
    if supplied == "replacements":
        ctx.replacements = [r for r in ctx.replacements if r.match != "foo bar"]
    else:
        del ctx.transcribe["model"]

    service.set_context(ctx)

    assert (_steps(older), older.ws.project.setup) == (steps, setup)
    _redo(older)
    assert _read(older)[0] == ("Alpha", "Beta")


def test_a_hand_edit_between_writes_survives_undo_and_redo(older: DocumentSyncService) -> None:
    _vocabulary(older, ["Alpha", "Beta"], ["Nadia"])
    _hand_edit(older, terms=["Alpha", "Gamma"])
    assert _read(older)[0] == ("Alpha", "Gamma")

    _undo(older)
    assert _read(older)[0] == ("Alpha", "Gamma")
    _redo(older)
    assert _read(older)[0] == ("Alpha", "Gamma")

    _hand_edit(older, terms=["Alpha"])
    assert _read(older)[0] == ("Alpha", "Beta")


def test_undo_of_a_count_shows_a_hand_written_top_level_speaker_block_again(
    older: DocumentSyncService,
) -> None:
    (Path(older.ws.path).parent / "transcript_context.yaml").write_text(
        "speaker_id:\n  expected_speaker_count: 7\n", encoding="utf-8"
    )
    host(older, "SetExpectedSpeakerCount", count=2)
    assert _read(older)[3] == 2

    _undo(older)

    assert _read(older)[3] == 7


def test_go_back_to_a_named_snapshot_brings_the_word_list_back(
    older: DocumentSyncService,
) -> None:
    host(older, "SaveSnapshot", name="before the list changed")
    saved = _read(older)
    host(older, "AddGlossaryEntry", heard="pie torch", corrected="PyTorch")
    changed = _read(older)
    older.ws.reload()
    (snapshot,) = [
        s for s in older.ws.project.history.snapshots if s.name == "before the list changed"
    ]

    host(
        older,
        "RestoreHistory",
        target={"snapshot_id": snapshot.id},
        expected_head_id=_head(older),
    )
    assert _read(older) == saved

    _undo(older)
    assert _read(older) == changed


@pytest.mark.parametrize("seed", [3, 11, 29])
def test_a_mix_of_changes_undos_and_redos_reads_what_history_says(
    older: DocumentSyncService, seed: int
) -> None:
    rng = random.Random(seed)
    states = [_read(older)]
    at = 0
    for turn in range(24):
        kind = rng.choice(["terms", "add", "remove", "count", "undo", "undo", "redo"])
        rules = states[at][2]
        if kind == "undo" and at:
            _undo(older)
            at -= 1
        elif kind == "redo" and at + 1 < len(states):
            _redo(older)
            at += 1
        elif kind in ("undo", "redo"):
            continue
        else:
            if kind == "terms":
                _vocabulary(older, [f"Term{turn}"], list(states[at][1]))
            elif kind == "add":
                host(older, "AddGlossaryEntry", heard=f"heard{turn}", corrected=f"Fixed{turn}")
            elif kind == "remove" and rules:
                _remove(older, rng.choice(rules)[0])
            else:
                host(older, "SetExpectedSpeakerCount", count=rng.randint(1, 4))
            if _read(older) == states[at]:
                continue
            states[at + 1 :] = [_read(older)]
            at += 1
        assert _read(older) == states[at], (seed, turn, kind)


def test_the_studio_word_list_routes_answer_with_the_step_to_undo(
    older: DocumentSyncService,
) -> None:
    client = TestClient(create_app())
    path = str(older.ws.path)

    added = client.post(
        "/api/transcript/glossary",
        json={"path": path, "heard": "pie torch", "corrected": "PyTorch"},
    ).json()
    assert added["history_head_id"] == _head(older)
    head = older.ws.project.history.entries[older.ws.project.history.cursor]
    assert (head.operation, head.author.startswith("agent")) == ("add_glossary_entry", False)

    removed = client.delete(
        f"/api/transcript/glossary/{added['entry']['id']}", params={"path": path}
    ).json()
    assert removed["history_head_id"] == _head(older)

    again = client.delete(
        f"/api/transcript/glossary/{added['entry']['id']}", params={"path": path}
    ).json()
    assert again["history_head_id"] is None
