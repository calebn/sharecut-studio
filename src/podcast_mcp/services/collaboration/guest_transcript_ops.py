"""The Editor's transcript work, shared by the HTTP twins and the guest MCP tools.

Each function is the body of a ``transcript_*`` row of ``GUEST_OWNER_ROUTES``, taking the share's
workspace and the already-validated fields of its request. A refusal is a ``GuestRefusal``: the
HTTP adapter sends its status and code with the approved guest copy for that code, and a guest MCP
tool sends the code with the same copy. Nothing here takes a path from a client.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict
from typing import Any

from podcast_mcp.edits.review_gate import ShareSource
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.guest_project_ops import guest_only_keys, guest_refusal
from podcast_mcp.services.collaboration.guest_results import (
    GuestExportFileEntry,
    GuestExportTranscriptView,
    GuestRefineView,
    GuestVocabularyView,
)
from podcast_mcp.services.collaboration.share_capabilities import SHARE_ACTOR_PREFIX
from podcast_mcp.services.document import (
    ExportBusyError,
    TranscriptEmptyError,
    TranscriptService,
    TranscriptTimingChangedError,
    WordTimingTarget,
)
from podcast_mcp.services.media import (
    TranscriptChangedSinceReviewError,
    TranscriptPrecorrectService,
    TranscriptRefineService,
    VocabularyConflictError,
)
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.progress import resolve_progress_task

log = logging.getLogger(__name__)

GUEST_NOTE_PREFIX = "From an Editor link: "
GUEST_VOCABULARY_KEYS = (
    "terms",
    "guest_names",
    "prompt_limit",
    "revision",
    "needs_retranscription",
)
# What the transcript check shows a guest; the gate's report also names a sidecar path and the
# stored fingerprint, which stay on the host.
GUEST_REFINE_KEYS = (
    "status",
    "clear",
    "stale",
    "mode",
    "fingerprint",
    "source",
    "notes",
    "updated_at",
    "hint",
    "low_confidence_words",
    "low_confidence_threshold",
)
GUEST_EXPORT_KEYS = ("language", "turns", "duration_sec", "preview", "cue_sample", "files", "text")
GUEST_EXPORT_FILE_KEYS = ("format", "name", "bytes", "language", "written", "current")
# A transcript write is refused, not queued, while two are running; guests may hold at most
# one of the two global slots so a host write is never starved. A dry run writes nothing.
EXPORT_SLOTS = threading.BoundedSemaphore(2)
GUEST_EXPORT_SLOTS = threading.BoundedSemaphore(1)


@contextmanager
def export_slot(*, guest: bool, active: bool = True) -> Iterator[None]:
    """Acquire a transcript-export concurrency slot (guest cap 1 of global 2) when *active*."""
    if not active:
        yield
        return
    guest_slots = GUEST_EXPORT_SLOTS
    global_slots = EXPORT_SLOTS
    if guest and not guest_slots.acquire(blocking=False):
        raise guest_refusal(503, "export_busy")
    if not global_slots.acquire(blocking=False):
        if guest:
            guest_slots.release()
            raise guest_refusal(503, "export_busy")
        raise ExportBusyError(
            "Another export of this project is running. Try again when it finishes."
        )
    try:
        yield
    finally:
        global_slots.release()
        if guest:
            guest_slots.release()


def _guest_note(text: str | None) -> str | None:
    stripped = (text or "").strip()
    return f"{GUEST_NOTE_PREFIX}{stripped}" if stripped else None


def _refine_view(report: Mapping[str, Any]) -> GuestRefineView:
    source = report.get("source")
    guest = isinstance(source, str) and source.startswith(SHARE_ACTOR_PREFIX)
    missing = [key for key in GUEST_REFINE_KEYS if key not in report]
    if missing:
        raise RuntimeError(f"transcript check report lacks {missing}")
    view = {key: report[key] for key in GUEST_REFINE_KEYS}
    # The host's notes are never shown, nor an Editor's own.
    return {
        "status": view["status"],
        "clear": view["clear"],
        "stale": view["stale"],
        "mode": view["mode"],
        "fingerprint": view["fingerprint"],
        "source": "guest" if guest else source,
        "notes": "",
        "updated_at": view["updated_at"],
        "hint": view["hint"],
        "low_confidence_words": view["low_confidence_words"],
        "low_confidence_threshold": view["low_confidence_threshold"],
    }


def _vocabulary_view(row: Mapping[str, Any]) -> GuestVocabularyView:
    view = guest_only_keys(row, GUEST_VOCABULARY_KEYS)
    return {
        "terms": view["terms"],
        "guest_names": view["guest_names"],
        "prompt_limit": view["prompt_limit"],
        "revision": view["revision"],
        "needs_retranscription": view["needs_retranscription"],
    }


def guest_vocabulary(ws: ProjectWorkspace) -> GuestVocabularyView:
    return _vocabulary_view(TranscriptPrecorrectService.vocabulary_status(ws.path))


def guest_save_vocabulary(
    ws: ProjectWorkspace,
    who: str,
    *,
    terms: list[str],
    guest_names: list[str],
    base_revision: str | None,
) -> GuestVocabularyView:
    try:
        saved = TranscriptPrecorrectService(ws).set_vocabulary(
            terms=terms, guest_names=guest_names, base_revision=base_revision
        )
    except VocabularyConflictError as exc:
        raise guest_refusal(409, "vocabulary_conflict") from exc
    log.info("guest vocabulary saved by=%s", who)
    return _vocabulary_view(saved)


def guest_refine_status(ws: ProjectWorkspace) -> GuestRefineView:
    return _refine_view(TranscriptRefineService(ws).gate_status())


def guest_refine_done(
    ws: ProjectWorkspace,
    source: ShareSource,
    *,
    notes: str | None,
    expected_fingerprint: str | None,
) -> GuestRefineView:
    try:
        report = TranscriptRefineService(ws).mark_checked(
            notes=_guest_note(notes), source=source, expected_fingerprint=expected_fingerprint
        )
    except TranscriptChangedSinceReviewError as exc:
        raise guest_refusal(409, "transcript_changed") from exc
    return _refine_view(report)


def guest_refine_waive(
    ws: ProjectWorkspace, source: ShareSource, *, reason: str
) -> GuestRefineView:
    return _refine_view(
        TranscriptRefineService(ws).waive_if_needed(reason=_guest_note(reason) or "", source=source)
    )


def guest_replacement_preview(
    ws: ProjectWorkspace, *, search: str, replacement: str, match_case: bool
) -> Mapping[str, Any]:
    return (
        TranscriptService(ws)
        .preview_transcript_replacement(search, replacement, match_case=match_case)
        .model_dump()
    )


def guest_word_timing_context(
    ws: ProjectWorkspace,
    *,
    target: Mapping[str, Any],
    expected_text: str,
    expected_start: float,
    expected_end: float,
) -> Mapping[str, Any]:
    try:
        return (
            TranscriptService(ws)
            .word_timing_context(
                WordTimingTarget(**target),
                expected_text=expected_text,
                expected_start=expected_start,
                expected_end=expected_end,
            )
            .model_dump()
        )
    except TranscriptTimingChangedError as exc:
        raise guest_refusal(409, "transcript_timing_changed") from exc
    except CodedError:
        # Load-bearing: CodedKeyError and CodedFileNotFoundError are KeyError and
        # FileNotFoundError too, and must keep their own code, not become word_not_found.
        raise
    except (KeyError, FileNotFoundError) as exc:
        raise guest_refusal(404, "word_not_found") from exc


def guest_export_transcript(
    ws: ProjectWorkspace,
    who: str,
    *,
    formats: Sequence[str],
    dry_run: bool,
    with_text: bool,
) -> GuestExportTranscriptView:
    """Writes into the project's export folder; guests cap at 1 of 2 global slots so host stays free."""
    writes = not dry_run
    try:
        with (
            export_slot(guest=True, active=writes),
            resolve_progress_task(
                "guest_transcript_export", "Exporting transcript", prefer_parent=True
            ) as task,
        ):
            task.set_phase(
                "write" if writes else "preview",
                "Writing transcript files…" if writes else "Previewing transcript export…",
            )
            result = TranscriptService(ws).export(formats, dry_run=dry_run, with_text=with_text)
    except ExportBusyError as exc:
        raise guest_refusal(503, "export_busy") from exc
    except TranscriptEmptyError as exc:
        raise guest_refusal(409, "transcript_empty") from exc
    if writes:
        log.info("guest transcript export by=%s formats=%s", who, ",".join(formats))
    view = guest_only_keys(asdict(result), GUEST_EXPORT_KEYS)
    files: list[GuestExportFileEntry] = []
    for raw_file in view["files"]:
        file_row = guest_only_keys(raw_file, GUEST_EXPORT_FILE_KEYS)
        files.append(
            {
                "format": file_row["format"],
                "name": file_row["name"],
                "bytes": file_row["bytes"],
                "language": file_row["language"],
                "written": file_row["written"],
                "current": file_row["current"],
            }
        )
    return {
        "language": view["language"],
        "turns": view["turns"],
        "duration_sec": view["duration_sec"],
        "preview": view["preview"],
        "cue_sample": view["cue_sample"],
        "files": files,
        "text": view["text"],
    }
