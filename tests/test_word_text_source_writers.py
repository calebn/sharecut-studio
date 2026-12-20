from __future__ import annotations

import difflib
import shutil
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from actors import CLI_PERSON, HOST_AGENT, HOST_PERSON, guest_actor
from fixtures.command_samples import OWN_AUTHOR, SAMPLES, build_fixture_project
from hold_support import held_items, host
from podcast_mcp.edits.transcript_replace import plan_transcript_replacement
from podcast_mcp.models import load_project, save_project
from podcast_mcp.project.history.author import history_author, share_history_author
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document_sync import DocumentCommand, DocumentSyncService
from podcast_mcp.services.document_sync.commands import (
    INTERACTIVE_COMMAND,
    command_context_for_share,
)
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.services.document_sync.registry import COMMANDS
from podcast_mcp.services.media import GlossaryLearnService
from podcast_mcp.util.binaries import FFmpegVersionProblem

pytestmark = pytest.mark.refine_gate

ACTOR_WRITTEN = frozenset(
    {
        "CorrectTranscriptWord",
        "CorrectTranscriptPhrase",
        "VerifyTranscript",
        "ApplyTranscriptCleanup",
        "ReplaceTranscriptMatches",
    }
)
AUTOMATED = frozenset({"ApplyWordList", "PrecorrectTranscript"})
OVERRIDES: dict[str, dict[str, Any]] = {
    "ApplyTranscriptCleanup": {
        "words": [{"word_index": 2, "text": "And"}],
        "phrases": [{"start_word_index": 3, "end_word_index": 4, "text": "Welcome Two"}],
    },
}
Words = list[list[tuple[str, str]]]


@pytest.fixture(autouse=True)
def _dispatcher_grant() -> Iterator[None]:
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_fixture_project(tmp_path_factory.mktemp("sources") / "template")


def _words(path: Path) -> Words:
    return [[(w.text, w.text_source) for w in tr.words] for tr in load_project(path).transcripts]


def _changed(before: Words, after: Words) -> list[str]:
    out: list[str] = []
    for old, new in zip(before, after, strict=True):
        matcher = difflib.SequenceMatcher(a=[t for t, _ in old], b=[t for t, _ in new])
        for tag, _i1, _i2, j1, j2 in matcher.get_opcodes():
            if tag != "equal":
                out.extend(source for _text, source in new[j1:j2])
    return out


@dataclass(frozen=True)
class Cell:
    path: Path
    svc: DocumentSyncService


def _cell(template: Path, tmp_path: Path, name: str, *, agent_review: str = "required") -> Cell:
    target = tmp_path / name
    shutil.copytree(template.parent, target)
    path = target / template.name
    project = load_project(path)
    project.meta.agent_review = agent_review  # type: ignore[assignment]
    save_project(project)
    GlossaryLearnService(ProjectWorkspace.open(path)).add("welcome", "Wellcome")
    return Cell(path, DocumentSyncService.open(path))


def _payload(cell: Cell, command_type: str) -> dict[str, Any]:
    payload = {**SAMPLES[command_type](cell.svc.ws.project), **OVERRIDES.get(command_type, {})}
    if command_type == "ReplaceTranscriptMatches":
        plan = plan_transcript_replacement(cell.svc.ws.project, "hello", "hi", match_case=False)
        payload["preview_token"] = plan.token
    return dict(validate_payload(command_type, payload))


def _command(cell: Cell, command_type: str, role: str, client: str) -> DocumentCommand:
    return DocumentCommand(
        type=command_type,  # type: ignore[arg-type]
        payload=_payload(cell, command_type),
        client_id=client,
        role=role,  # type: ignore[arg-type]
        client_seq=None,
    )


def _as_person(actor: Any) -> Callable[[Cell, str], None]:
    def run(cell: Cell, command_type: str) -> None:
        cell.svc.submit(
            _command(cell, command_type, "viewer", "w"),
            actor=actor,
            intent="apply",
            trusted_context=INTERACTIVE_COMMAND,
        )

    return run


def _as_agent(cell: Cell, command_type: str) -> None:
    command = _command(cell, command_type, "agent", "agent")
    cell.svc.submit(command, actor=HOST_AGENT)
    if pending := held_items(cell.svc):
        host(cell.svc, "ApproveEdits", ids=[pending[-1].id])


def _as_guest(cell: Cell, command_type: str) -> None:
    caps = capabilities_for_role("editor")
    cell.svc.submit(
        _command(cell, command_type, "guest", "g"),
        actor=guest_actor(caps, OWN_AUTHOR, client_id="g"),
        intent="apply",
        audience="guest",
        trusted_context=command_context_for_share(caps),
    )


def _handler(context: AbstractContextManager[None]) -> Callable[[Cell, str], None]:
    def run(cell: Cell, command_type: str) -> None:
        with context:
            COMMANDS[command_type].handler(cell.svc.ws, _payload(cell, command_type))

    return run


def _job(author: str) -> Callable[[Cell, str], None]:
    def run(cell: Cell, command_type: str) -> None:
        with history_author(author):
            COMMANDS[command_type].handler(cell.svc.ws, _payload(cell, command_type))

    return run


def _share_workspace(cell: Cell, command_type: str) -> None:
    with share_history_author("share:abc"):
        COMMANDS[command_type].handler(cell.svc.ws, _payload(cell, command_type))


ACTORS: dict[str, tuple[Callable[[Cell, str], None], str, str]] = {
    "studio_person": (_as_person(HOST_PERSON), "required", "person"),
    "cli_person": (_as_person(CLI_PERSON), "required", "person"),
    "agent_review_off": (_as_agent, "off", "agent"),
    "agent_required_then_approved": (_as_agent, "required", "agent"),
    "guest_editor": (_as_guest, "required", "person"),
    "share_workspace": (_share_workspace, "required", "person"),
    "job_agent": (_job("agent:x"), "required", "agent"),
    "job_system": (_job("system"), "required", "person"),
    "no_actor": (_handler(nullcontext()), "required", "person"),
}


def _run(
    template: Path, tmp_path: Path, actor: str, command_type: str
) -> tuple[Words, Words] | None:
    run, review, _ = ACTORS[actor]
    cell = _cell(template, tmp_path, f"{actor}-{command_type}", agent_review=review)
    before = _words(cell.path)
    try:
        run(cell, command_type)
    except FFmpegVersionProblem:
        pytest.skip("needs the pinned FFmpeg")
    except Exception:
        return None
    return before, _words(cell.path)


def test_every_command_that_changes_word_text_is_classified(template: Path, tmp_path: Path) -> None:
    observed: set[str] = set()
    for command_type in sorted(SAMPLES):
        result = _run(template, tmp_path, "studio_person", command_type)
        if result is not None and _changed(*result):
            observed.add(command_type)
    assert observed <= ACTOR_WRITTEN | AUTOMATED, sorted(observed - ACTOR_WRITTEN - AUTOMATED)
    assert observed >= ACTOR_WRITTEN, sorted(ACTOR_WRITTEN - observed)


@pytest.mark.parametrize("actor", sorted(ACTORS))
@pytest.mark.parametrize("command_type", sorted(ACTOR_WRITTEN))
def test_actor_written_text_carries_the_actors_source(
    template: Path, tmp_path: Path, actor: str, command_type: str
) -> None:
    result = _run(template, tmp_path, actor, command_type)
    expected = ACTORS[actor][2]
    if result is None:
        assert actor == "guest_editor"
        return
    assert (sources := _changed(*result)), (actor, command_type)
    assert set(sources) == {expected}, (actor, command_type)


@pytest.mark.parametrize("actor", sorted(ACTORS))
def test_the_word_list_apply_is_auto_under_every_actor(
    template: Path, tmp_path: Path, actor: str
) -> None:
    result = _run(template, tmp_path, actor, "ApplyWordList")
    if result is None:
        assert actor == "guest_editor"
        return
    assert set(_changed(*result)) == {"auto"}, actor
