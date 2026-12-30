"""Document-plane writes to transcript_context.yaml, the sidecar no History step covers."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from typing import Any

from filelock import Timeout

from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.history.session import settle_without_step, settling_item
from podcast_mcp.project.transcript_context import context_lock
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.services.media import (
    GlossaryLearnService,
    SpeakerService,
    TranscriptContextBusyError,
    TranscriptPrecorrectService,
    VocabularyConflictError,
)
from podcast_mcp.util.atomic_json import write_bytes_atomic, write_text_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import TRANSCRIPT_CONTEXT_BUSY_MESSAGE

CONTEXT_FILE = "transcript_context.yaml"


@contextmanager
def _context_sidecar(ws: ProjectWorkspace) -> Iterator[None]:
    workspace = ws.project.workspace_path()
    path = workspace / CONTEXT_FILE
    with ExitStack() as held:
        try:
            held.enter_context(context_lock(workspace))
        except Timeout as exc:
            raise TranscriptContextBusyError(TRANSCRIPT_CONTEXT_BUSY_MESSAGE) from exc
        before = path.read_bytes() if path.exists() else None
        try:
            yield
        except BaseException:
            if (path.read_bytes() if path.exists() else None) != before:
                if before is None:
                    path.unlink(missing_ok=True)
                else:
                    write_bytes_atomic(path, before)
            raise


@contextmanager
def _approval_mark(project: EpisodeProject) -> Iterator[bool]:
    """Mark the approval while it writes; yield whether an earlier one of this item left its mark.

    Only an app that stopped leaves one, so an approval that then finds nothing to change counts
    as done.
    """
    item = settling_item()
    if item is None:
        yield False
        return
    # The id comes from the project file, which anyone can write: it never names a path.
    mark = project.artifacts_dir() / "approving" / sha256(item.encode()).hexdigest()
    stopped = mark.exists()
    write_text_atomic(mark, "")
    try:
        yield stopped
    except BaseException:
        if not stopped:
            mark.unlink(missing_ok=True)
        raise
    mark.unlink(missing_ok=True)


def _write(ws: ProjectWorkspace, run: Callable[[bool], Mapping[str, Any]]) -> Mapping[str, Any]:
    with ws.transaction() as project, _approval_mark(project) as stopped, _context_sidecar(ws):
        result = run(stopped)
        if result.get("unchanged") is True:
            if not stopped:
                return result
            result = {key: value for key, value in result.items() if key != "unchanged"}
        settle_without_step(project)
        ws.save()
    return result


def set_transcript_vocabulary(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    def run(stopped: bool) -> Mapping[str, Any]:
        service = TranscriptPrecorrectService(ws)
        if stopped:
            saved = service.get_vocabulary()
            # If the stopped approval saved it, the revision and lists it was asked on are gone.
            if not service.check_vocabulary(
                terms=p["terms"], guest_names=p["guest_names"], base_revision=saved["revision"]
            ):
                return {**saved, "unchanged": True}
        try:
            view = service.set_vocabulary(
                terms=p["terms"],
                guest_names=p["guest_names"],
                base_revision=p["base_revision"],
                base_terms=p.get("base_terms"),
                base_guest_names=p.get("base_guest_names"),
            )
            return {**view, "unchanged": True} if view["revision"] == p["base_revision"] else view
        except VocabularyConflictError as exc:
            raise DocumentConflictError.wrapping(exc, code=exc.code) from exc

    return _write(ws, run)


def add_glossary_entry(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    def run(_stopped: bool) -> Mapping[str, Any]:
        result = GlossaryLearnService(ws).add(p["heard"], p["corrected"])
        return {**result, "unchanged": True} if result["already"] else result

    return _write(ws, run)


def remove_glossary_entry(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    def run(_stopped: bool) -> Mapping[str, Any]:
        service = GlossaryLearnService(ws)
        row = service.entry(p["entry_id"])
        if row is not None and (row["match"], row["replace"]) != (p["match"], p["replace"]):
            raise CodedValueError(
                "The entry does not match the rule this item names", code="glossary_entry_mismatch"
            )
        result = service.remove(p["entry_id"])
        return result if result["removed"] else {**result, "unchanged": True}

    return _write(ws, run)


def set_expected_speaker_count(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return _write(ws, lambda _: SpeakerService(ws).set_expected_speaker_count(p["count"]))
