"""Apply a show kit to an episode: one ``InsertSegment`` per entry, in the kit's order."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from podcast_mcp.edits.segment_insert import timeline_end
from podcast_mcp.models import EpisodeProject
from podcast_mcp.segments.kit import KitFile, KitStore
from podcast_mcp.segments.kit_summary import ResolvedEntry, resolve_kit
from podcast_mcp.segments.store import SegmentStore
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.kit_offer import report_kit_offer
from podcast_mcp.services.document.read_only_open import open_read_only
from podcast_mcp.services.document.segment_insert import (
    preview_segment_insert_on,
    timeline_revision,
)
from podcast_mcp.services.document.segment_insert_results import SegmentInsertApplied
from podcast_mcp.services.document_sync import submit_segment_insert
from podcast_mcp.util.coded_error import CodedError, CodedValueError


def _end(project: EpisodeProject) -> float:
    return float(timeline_end(project))


def _plan_token(kit: KitFile, entries: Sequence[ResolvedEntry], revision: str) -> str:
    plan = (
        revision,
        kit.id,
        kit.version,
        kit.content_sha256,
        [(entry.version, entry.content_sha256) for entry in entries],
    )
    digest = hashlib.sha256(json.dumps(plan, separators=(",", ":")).encode()).hexdigest()
    return f"kit-plan-{digest}"


def _stale_plan() -> CodedValueError:
    return CodedValueError(
        "The show kit plan changed. Run the dry run again and review what will move before applying.",
        code="kit_plan_changed",
    )


def _not_offered() -> CodedValueError:
    return CodedValueError(
        "This episode is no longer offered that kit. Reload to see what is available.",
        code="kit_not_offered",
    )


class KitApplyFailedError(CodedError, OSError):
    """An uncoded file failure while applying a kit entry; its outcome is uncertain."""

    code = "kit_apply_failed"


class KitApplyReport(BaseModel):
    """What applying a kit did (``dry_run`` false) or would do (true); ``wire()`` is the JSON."""

    kit_id: str
    kit_version: int
    timeline_duration_before_sec: float
    timeline_duration_after_sec: float
    dry_run: bool
    entries: list[dict[str, Any]]
    undo_steps: int | None = None
    plan_token: str | None = None

    def wire(self) -> Mapping[str, Any]:
        data = self.model_dump()
        if self.undo_steps is None:
            data.pop("undo_steps")
        if self.plan_token is None:
            data.pop("plan_token")
        return data


def submit_kit_apply(
    project_path: str | Path,
    kit_id: str,
    *,
    kit_version: int | None = None,
    dry_run: bool = False,
    expected_plan_token: str | None = None,
    expected_revision: str | None = None,
    client_id: str = "mcp-agent",
) -> KitApplyReport:
    """Apply a show kit to an episode, one ``InsertSegment`` per entry, in the kit's order.

    Refused before the first write: an unknown kit, a segment or pinned version missing from
    the library (every such entry is named), a segment whose audio changed, and any refusal
    the whole kit meets when it is run on a copy of the project first (position, media).
    Not covered by that copy: a failure of the write itself (disk, lock, document conflict).
    A coded refusal stops with the same code and a message naming the entry and how many
    earlier entries were applied (each is its own undo step). An uncoded file failure is
    ``kit_apply_failed`` and reports how many earlier calls completed; the failing entry
    may already have changed the episode. Check the episode and History before retrying,
    because retrying the whole kit can insert entries again. ``start`` and ``end`` are read when each entry
    runs, so ``end`` is the end after the earlier entries have rippled. Each entry is its own
    undo step (there is no compound document command), so undoing a whole kit takes one
    ``history_undo`` per entry. A dry run is that copy run and nothing else: it writes
    nothing, not even a legacy file rename. It reports a ``plan_token`` for the initial
    timeline and the resolved kit. Pass it back as ``expected_plan_token`` to refuse a
    changed plan before the first entry; only the timeline is rechecked under that
    entry's document lock. A dry run ignores the expected token. Errors: ``kit_unknown``,
    ``kit_segment_missing``, ``kit_plan_changed``, ``kit_apply_failed``, plus those of
    :func:`submit_segment_insert`.
    """
    kits = KitStore()
    segments = SegmentStore()
    kit = kits.get(kit_id, kit_version)
    resolved = resolve_kit(kit, segments)
    ws = ProjectWorkspace.open(project_path, adopt=False)
    revision = expected_revision
    if revision is None and (dry_run or expected_plan_token is not None):
        revision = timeline_revision(ws.project)
    plan_token = _plan_token(kit, resolved, revision) if revision is not None else None
    if not dry_run and expected_plan_token is not None and expected_plan_token != plan_token:
        raise _stale_plan()
    trial = ws.project.model_copy(deep=True)
    before = _end(trial)
    previews: list[dict[str, Any]] = []
    for position, item in enumerate(resolved, start=1):
        try:
            report, trial = preview_segment_insert_on(
                ws,
                trial,
                item.entry.segment_id,
                item.entry.at,
                version=item.version,
                store=segments,
                placement="ripple",
            )
        except CodedError as exc:
            raise _entry_error(exc, position, len(resolved), item.entry.label(), 0) from exc
        previews.append({"position": position, "note": item.entry.note, **report.model_dump()})
    if dry_run:
        return KitApplyReport(
            kit_id=kit.id,
            kit_version=kit.version,
            timeline_duration_before_sec=before,
            timeline_duration_after_sec=_end(trial),
            dry_run=True,
            entries=previews,
            plan_token=plan_token,
        )
    # One InsertSegment per entry, no compound command: docs/segments.md#decisions
    applied: list[dict[str, Any]] = []
    for position, item in enumerate(resolved, start=1):
        try:
            result = submit_segment_insert(
                project_path,
                item.entry.segment_id,
                item.entry.at,
                version=item.version,
                client_id=client_id,
                placement="ripple",
                expected_revision=revision if position == 1 else None,
            )
        except CodedError as exc:
            if position == 1 and revision is not None and exc.code == "segment_timeline_changed":
                raise _stale_plan() from exc
            raise _entry_error(
                exc, position, len(resolved), item.entry.label(), len(applied)
            ) from exc
        except OSError as exc:
            completed = (
                f"{len(applied)} earlier entr{'y' if len(applied) == 1 else 'ies'} completed."
                if applied
                else "No earlier entries completed."
            )
            raise KitApplyFailedError(
                f"Kit entry {position} of {len(resolved)} ({item.entry.label()}) could not "
                f"finish because a file operation failed. {completed} "
                "This entry may already have changed the episode. "
                "Check the episode and History before retrying the kit; "
                "retrying can insert entries again."
            ) from exc
        applied.append(
            {
                "position": position,
                "note": item.entry.note,
                **result.model_dump(),
                "history_head_id": (
                    result.history_head_id if isinstance(result, SegmentInsertApplied) else None
                ),
            }
        )
    final = ProjectWorkspace.open(project_path, adopt=False)
    return KitApplyReport(
        kit_id=kit.id,
        kit_version=kit.version,
        timeline_duration_before_sec=before,
        timeline_duration_after_sec=_end(final.project),
        dry_run=False,
        entries=applied,
        undo_steps=len(applied),
    )


def submit_offered_kit_apply(
    project_path: str | Path, kit_id: str, *, kit_version: int, client_id: str
) -> KitApplyReport:
    """Apply a kit only while the episode is still offered it (Studio's "Add them").

    The revision is read before the offer is rechecked, and the first entry applies only at
    that revision, so two requests, or another process's apply in between, add the kit once.
    The checked ``kit_version`` is applied even if a newer one is saved meanwhile.
    """
    revision = timeline_revision(open_read_only(project_path).project)
    offer = report_kit_offer(project_path, KitStore(), SegmentStore())
    offered = next((kit for kit in offer["kits"] if kit["id"] == kit_id), None)
    if offer["reason"] != "offer" or offered is None:
        raise _not_offered()
    if offered["version"] != kit_version:
        raise CodedValueError(
            "The show kit changed since it was offered. Reload to see the latest.",
            code="kit_changed",
        )
    try:
        return submit_kit_apply(
            project_path,
            kit_id,
            kit_version=kit_version,
            expected_revision=revision,
            client_id=client_id,
        )
    except CodedValueError as exc:
        if exc.code != "kit_plan_changed":
            raise
        raise _not_offered() from exc


def _entry_error(
    exc: CodedError, position: int, total: int, label: str, applied: int
) -> CodedValueError:
    """The same code, with the entry named and how many entries already went in."""
    tail = (
        f" {applied} earlier entr{'y was' if applied == 1 else 'ies were'} already applied;"
        " open History to undo "
        f"{'it' if applied == 1 else 'them'}, each entry is its own step."
        if applied
        else " Nothing was changed."
    )
    return CodedValueError(
        f"Kit entry {position} of {total} ({label}) failed: {exc}{tail}", code=exc.code
    )
