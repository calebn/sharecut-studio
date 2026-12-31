from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, NotRequired, TypeVar, cast

from typing_extensions import TypedDict

from podcast_mcp.edits.camera_places import keep_places, only_places_differ, places_to_keep
from podcast_mcp.edits.timeline_moves import keep_for_history
from podcast_mcp.engines.history_stale import AudioStateBefore, mark_history_move_stale
from podcast_mcp.models import (
    EpisodeProject,
    HistoryEntry,
    ProjectStateSnapshot,
    SavedSnapshot,
    SourceRecording,
)
from podcast_mcp.models.actor import DEFAULT_AGENT_SLUG, agent_slug_of, is_guest_author
from podcast_mcp.models.history import LINK_WRITER_PARAM
from podcast_mcp.models.timeline import TimelineSection
from podcast_mcp.pipeline.run_dependencies import changed_project_facets, run_input_facets
from podcast_mcp.pipeline.runner import select_pipeline_steps
from podcast_mcp.project.history.diff import diff_snapshots
from podcast_mcp.project.history.manager import (
    START_TITLE,
    HistoryTarget,
    apply_snapshot_to_project,
    require_edit_head,
)
from podcast_mcp.project.history.moves import moves_between
from podcast_mcp.project.history.summary import format_history_group_title, summarize_diff
from podcast_mcp.project.merge import ConflictAdvice, ProjectMergeConflict, project_merge_data
from podcast_mcp.project.object_store import ObjectUnavailableError
from podcast_mcp.project.store import snapshot_from_project, snapshot_matches_live
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.history_results import (
    EmptyHistoryDiffResult,
    HistoryDiffResult,
    HistoryEntryResult,
    HistoryGroup,
    HistoryListResult,
    HistoryMoveRerenderedResult,
    HistoryMoveResult,
    HistoryPreviewResult,
    HistoryRestoreResult,
    HistoryStatusResult,
    InvalidatedRunNotice,
    MutationHistoryGroup,
    PopulatedHistoryDiffResult,
    SavedSnapshotResult,
    SnapshotHistoryGroup,
)
from podcast_mcp.services.pipeline import render_preview_result, rerender_preview
from podcast_mcp.services.session_sync import GUEST_FALLBACK_NAME
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.export_marker import (
    ActiveRunScope,
    active_merge_runs,
    merge_base_in_progress,
    merge_base_marker,
)

log = logging.getLogger(__name__)

T = TypeVar("T")


class RestoreParams(TypedDict):
    to_label: str
    to_operation: str | None
    to_params: dict[str, Any]
    to_title: str
    to_created_at: str
    cleared_undone: int
    snapshot_id: NotRequired[str]
    to_entry_id: NotRequired[str | None]


@dataclass(frozen=True)
class RestorePlan:
    label: str
    params: RestoreParams
    apply: Callable[[EpisodeProject], None]


_RECORDING = re.compile(r"^rec-(?P<session>[0-9a-f]{12})-\d+-[^-]+")


def _places_kept(project: EpisodeProject, target: HistoryTarget) -> set[str]:
    """The camera files that stay in sync by a place they got since ``target``."""
    if not project.timeline.cameras:
        return set()
    then = project.model_copy()
    then.timeline = TimelineSection.model_validate(target.snapshot.timeline)
    then.sources = [SourceRecording.model_validate(row) for row in target.snapshot.sources]
    kept = places_to_keep(then, project.timeline.cameras, project.sources)
    return {media_id for media_id, place in kept.items() if any(row.found for row in place.sync)}


def _comment_ids(review: dict[str, Any]) -> set[str]:
    return {
        str(comment.get("id"))
        for comment in review.get("comments") or []
        if isinstance(comment, dict) and comment.get("id") is not None
    }


def _recordings(snapshot: ProjectStateSnapshot) -> set[str]:
    """Each person's recorded takes in a snapshot, less those of a session that is a suggestion.

    Such a session keeps its row once it is decided, but not the takes that were not chosen.
    """
    suggested = {
        row.get("session_id") for row in snapshot.editorial.get("session_suggestions") or []
    }
    names = (str(row.get("id")) for row in snapshot.sources if isinstance(row, dict))
    found = filter(None, map(_RECORDING.match, names))
    return {match.group() for match in found if match["session"] not in suggested}


def _snapshot_result(saved: SavedSnapshot) -> SavedSnapshotResult:
    return SavedSnapshotResult(
        id=saved.id,
        name=saved.name,
        created_at=saved.created_at,
        author=saved.author,
        entry_id=saved.entry_id,
    )


class _Writer(TypedDict):
    agent: str | None
    guest: str | None


def _link_writer(entry: HistoryEntry) -> tuple[str | None, bool]:
    """The name kept with a step made through a link, and whether an assistant made it."""
    kept = (entry.params or {}).get(LINK_WRITER_PARAM)
    if not isinstance(kept, dict):
        return None, False
    name = kept.get("name")
    named = isinstance(name, str) and name not in ("", GUEST_FALLBACK_NAME)
    return name if named else None, kept.get("assistant") is True


def _names_on_links(entries: list[HistoryEntry]) -> Mapping[str, str]:
    """The name of each link's writer, where every named step of the link has the same one."""
    seen: dict[str, set[str]] = {}
    for entry in entries:
        if entry.author is not None and (name := _link_writer(entry)[0]):
            seen.setdefault(entry.author, set()).add(name)
    return {author: next(iter(names)) for author, names in seen.items() if len(names) == 1}


def _writer_of(entry: HistoryEntry, names: Mapping[str, str]) -> _Writer:
    if entry.author is None or not is_guest_author(entry.author):
        return {"agent": agent_slug_of(entry.author), "guest": None}
    name, assistant = _link_writer(entry)
    # An assistant has no name of its own; a person without one may be anybody on the link.
    borrowed = names.get(entry.author) if assistant else None
    return {
        "agent": DEFAULT_AGENT_SLUG if assistant else None,
        "guest": name or borrowed or "a guest",
    }


def _group_history_entries(entries: list[HistoryEntry]) -> list[HistoryGroup]:
    names = _names_on_links(entries)
    groups: list[HistoryGroup] = []
    i = 0
    while i < len(entries):
        entry = entries[i]
        if (
            i + 1 < len(entries)
            and entry.label.startswith("before ")
            and entries[i + 1].label.startswith("after ")
        ):
            after = entries[i + 1]
            label = after.label.removeprefix("after ")
            groups.append(
                MutationHistoryGroup(
                    before_index=i,
                    after_index=i + 1,
                    before_id=entry.id,
                    after_id=after.id,
                    label=label,
                    operation=after.operation,
                    params=after.asked,
                    created_at=after.created_at,
                    **_writer_of(after, names),
                    title=format_history_group_title(
                        kind="mutation",
                        label=label,
                        operation=after.operation,
                        params=after.asked or {},
                    ),
                )
            )
            i += 2
        else:
            groups.append(
                SnapshotHistoryGroup(
                    index=i,
                    id=entry.id,
                    label=entry.label,
                    operation=entry.operation,
                    params=entry.asked,
                    created_at=entry.created_at,
                    **_writer_of(entry, names),
                    title=format_history_group_title(
                        kind="snapshot",
                        label=entry.label,
                        operation=entry.operation,
                        params=entry.asked or {},
                    ),
                )
            )
            i += 1
    return groups


class HistoryRerenderError(CodedError, RuntimeError):
    """A history move was saved, but re-rendering its preview failed."""

    code = "rerender_failed"


# A history move with ``rerender=True`` raises these after the move is saved; their
# message says to re-render the preview, not to repeat the move. Adapters map them to
# a user-facing error (CLI exit 1, document-plane 409).
HISTORY_RERENDER_ERRORS: tuple[type[CodedError], ...] = (
    ProjectMergeConflict,
    HistoryRerenderError,
)


_MOVE_VERB: dict[Literal["undo", "redo", "goto"], str] = {
    "undo": "Undid",
    "redo": "Redid",
    "goto": "Changed",
}
_RUN_NOUN: dict[str, str] = {
    "pipeline": "processing",
    "render_preview": "preview render",
    "export": "export",
    "render_final": "export",
}


class HistoryService:
    def __init__(self, workspace: ProjectWorkspace) -> None:
        self.ws = workspace
        self._mgr = workspace.history()

    def undo(
        self, *, rerender: bool = False, expected_head_id: str | None = None
    ) -> HistoryMoveResult | HistoryMoveRerenderedResult:
        """Undo the head entry. ``expected_head_id`` refuses with ``StaleHistoryError``
        (``history_stale``) unless that entry is still the head, so an edit that landed
        after the caller looked is never the one reverted. An Approve all pass that asked Cut
        anyway comes back whole (``HistoryManager.apply_undo``)."""
        return self._move(
            "undo",
            lambda project: self._mgr.apply_undo(
                project, expected_head_id=expected_head_id, guest=self.ws.share_author
            ),
            rerender=rerender,
        )

    def redo(
        self, *, rerender: bool = False, expected_head_id: str | None = None
    ) -> HistoryMoveResult | HistoryMoveRerenderedResult:
        """Redo the next entry. ``expected_head_id`` must be the head exactly: unlike
        ``undo``, preview renders after it are not accepted."""
        return self._move(
            "redo",
            lambda project: self._mgr.apply_redo(
                project, expected_head_id=expected_head_id, guest=self.ws.share_author
            ),
            rerender=rerender,
        )

    def goto(
        self, index: int, *, rerender: bool = False
    ) -> HistoryMoveResult | HistoryMoveRerenderedResult:
        """Jump to ``index``. Internal (A/B play, suggested actions): no adapter exposes it."""
        return self._move(
            "goto", lambda project: self._mgr.apply_goto(project, index), rerender=rerender
        )

    def _move(
        self,
        action: Literal["undo", "redo", "goto"],
        move: Callable[[EpisodeProject], object],
        *,
        rerender: bool,
    ) -> HistoryMoveResult | HistoryMoveRerenderedResult:
        """Commit a history move with its stale marks; optionally re-render the preview.

        The move and its stale marks are saved in one step inside ``ProjectWorkspace.transaction()``,
        so no other writer commits between them and is overwritten. The stale marks cover
        only what the move changed (#424): reconciliation only when the restored audio
        state's fingerprint differs, and the render cause journal only for dialogue tracks
        whose render hash moved. A render takes seconds, so it runs between
        ``checkpoint()`` and ``save_merged()``: an edit another request commits meanwhile is
        merged in, not overwritten (#493). If the render or the merge fails, the move stays
        saved, so the error says to re-render the preview, not to repeat the move. A failed
        render also discards its unsaved changes from the workspace.

        Returns ``status()`` read after the save. When a concurrent edit was merged in,
        its cursor is the ``after merging concurrent edits`` entry, not the move's target.
        """

        def has_active_run(project: EpisodeProject) -> bool:
            from podcast_mcp.services.jobs import studio_job_manager

            jobs = studio_job_manager()
            if jobs is not None and jobs.active_run_for_project(self.ws.path) is not None:
                return True
            return bool(active_merge_runs(project.workspace_path()))

        def moved(
            project: EpisodeProject,
        ) -> tuple[bool, dict[str, Any] | None, dict[str, Any] | None]:
            before = AudioStateBefore.capture(project, defaults=self.ws.effective_config())
            before_data = project_merge_data(project) if has_active_run(project) else None
            entry = self._mgr.entry_moved(project, action)
            move(project)
            mark_history_move_stale(project, before, defaults=self.ws.effective_config())
            after_data = project_merge_data(project) if before_data is not None else None
            return entry is not None and is_guest_author(entry.author), before_data, after_data

        guest_step, before_data, after_data = self._saved(moved)
        invalidated_run = (
            self._invalidate_dependent_run(action, before_data, after_data)
            if before_data is not None and after_data is not None
            else None
        )
        if not rerender:
            return HistoryMoveResult(
                **self.status().model_dump(),
                guest_step=guest_step,
                invalidated_run=invalidated_run,
            )
        # save() recorded the revision it wrote, so checkpoint() keeps this copy (equal to the
        # saved file) and uses that file, stale marks included, as the merge base.
        with merge_base_marker(self.ws.project, scope=ActiveRunScope(kind="render_preview")):
            return self._rerendered(action, guest_step, invalidated_run)

    def _invalidate_dependent_run(
        self,
        action: Literal["undo", "redo", "goto"],
        before_data: dict[str, Any],
        after_data: dict[str, Any],
    ) -> InvalidatedRunNotice | None:
        from podcast_mcp.services.jobs import studio_job_manager

        changed_facets = changed_project_facets(before_data, after_data)
        if not changed_facets:
            return None
        jobs = studio_job_manager()
        job = jobs.active_run_for_project(self.ws.path) if jobs is not None else None
        checked_job_id: str | None = None
        if job is not None and jobs is not None:
            checked_job_id = job.id
            remaining_steps: list[str] | None = None
            if job.kind == "pipeline":
                try:
                    selected = [
                        name
                        for name, _ in select_pipeline_steps(
                            job.from_step, job.only_step, set(job.skip_steps)
                        )
                    ]
                except CodedValueError:
                    selected = None
                with job._lock:
                    completed = sum(1 for step in job.steps if step.status == "ok")
                remaining_steps = selected[completed:] if selected is not None else None
            if changed_facets & run_input_facets(job.kind, remaining_steps):
                noun = _RUN_NOUN.get(job.kind, "processing")
                message = (
                    f"{_MOVE_VERB[action]} a change the running {noun} used, "
                    "so it stopped. Run again to update it."
                )
                jobs.cancel_for_dependency(job.id, message)
                notice_kind = cast(Literal["pipeline", "render_preview", "export"], job.kind)
                return InvalidatedRunNotice(
                    kind=notice_kind,
                    job_id=job.id,
                    from_step=job.from_step,
                    only_step=job.only_step,
                    skip_steps=list(job.skip_steps),
                    unattended=job.unattended,
                    can_rerun=True,
                    message=message,
                )
        for run in active_merge_runs(self.ws.project.workspace_path()):
            run_job_id = run.get("job_id")
            if checked_job_id is not None and run_job_id == checked_job_id:
                continue
            raw_kind = str(run.get("kind") or "pipeline")
            ext_remaining: list[str] | None = None
            if raw_kind == "pipeline":
                raw_steps = run.get("steps")
                completed = int(run.get("completed_steps") or 0)
                if isinstance(raw_steps, list):
                    ext_remaining = [str(s) for s in raw_steps[completed:]]
            if not (changed_facets & run_input_facets(raw_kind, ext_remaining)):
                continue
            ext_kind: Literal["pipeline", "render_preview", "export"] = (
                "render_preview"
                if raw_kind == "render_preview"
                else "export"
                if raw_kind in ("export", "render_final")
                else "pipeline"
            )
            noun = _RUN_NOUN.get(raw_kind, "processing")
            message = f"The running {noun} used this change and needs to be run again."
            return InvalidatedRunNotice(
                kind=ext_kind,
                job_id=run_job_id if isinstance(run_job_id, str) else None,
                from_step=run["from_step"] if isinstance(run.get("from_step"), str) else None,
                only_step=run["only_step"] if isinstance(run.get("only_step"), str) else None,
                skip_steps=[str(s) for s in (run.get("skip_steps") or []) if isinstance(s, str)],
                unattended=bool(run.get("unattended", True)),
                can_rerun=True,
                message=message,
            )
        return None

    def _rerendered(
        self,
        action: Literal["undo", "redo", "goto"],
        guest_step: bool,
        invalidated_run: InvalidatedRunNotice | None = None,
    ) -> HistoryMoveRerenderedResult:
        try:
            project = self.ws.checkpoint()
            rerender_preview(project, defaults=self.ws.effective_config())
            preview = json.loads(
                render_preview_result(project, rerender=False, defaults=self.ws.effective_config())
            )
        except Exception as exc:
            # The move is saved; drop the render's partial in-memory state (and the
            # checkpoint) so a reused workspace matches the file.
            self.ws.discard_changes()
            # The refusal reaches agents (owner and guest MCP, the document plane's 409);
            # the render's own error may name host paths, so it stays in the log and as the
            # cause, never in the message.
            log.warning("Re-rendering the preview after a history %s failed", action, exc_info=exc)
            raise HistoryRerenderError(
                f"the {action} is saved, but re-rendering the preview failed; "
                f"re-render the preview instead of repeating the {action}"
            ) from exc
        self.ws.save_merged(
            advice=ConflictAdvice(
                retry=f"The {action} is saved. Re-render the preview instead of repeating "
                f"the {action}.",
                undo_redo="Check history status before re-rendering the preview.",
            ),
            required_facets=run_input_facets("render_preview"),
        )
        return HistoryMoveRerenderedResult(
            **self.status().model_dump(),
            preview=preview,
            guest_step=guest_step,
            invalidated_run=invalidated_run,
        )

    def _saved(self, change: Callable[[EpisodeProject], T]) -> T:
        with self.ws.transaction() as project:
            result = change(project)
            self.ws.save()
            return result

    def _apply_target(
        self,
        into: EpisodeProject,
        target: HistoryTarget,
        entry_id: str | None,
        snapshot_id: str | None,
    ) -> None:
        """Apply ``target``; a blob a sweep removed since the read gets one fresh read.

        A camera keeps the place it got since, where ``target`` has none as good (#6041)."""
        cameras, sources = into.timeline.cameras, into.sources
        shots = into.timeline.program.shots
        try:
            apply_snapshot_to_project(into, target.snapshot, keep_review_versions=True)
        except ObjectUnavailableError:
            fresh = self._mgr.target(self.ws.project, entry_id=entry_id, snapshot_id=snapshot_id)
            apply_snapshot_to_project(into, fresh.snapshot, keep_review_versions=True)
        keep_places(into, cameras, sources, shots)

    def _reached(
        self,
        project: EpisodeProject,
        target: HistoryTarget,
        entry_id: str | None,
        snapshot_id: str | None,
    ) -> tuple[ProjectStateSnapshot, set[str]]:
        """The state that going back to ``target`` gives, where what is saved without a step stays,
        and the camera files that keep the place they got since."""
        # Going back puts whole new sections in, but writes into these two.
        apart = {"meta": project.meta.model_copy(), "render": project.render.model_copy()}
        shown = project.model_copy(update=apart)
        try:
            self._apply_target(shown, target, entry_id, snapshot_id)
        except ObjectUnavailableError:
            return target.snapshot, set()
        return snapshot_from_project(shown), _places_kept(project, target)

    def _already_here(
        self, project: EpisodeProject, reached: ProjectStateSnapshot, kept: set[str]
    ) -> str | None:
        """Why going back would change nothing, or None where it does."""
        if not snapshot_matches_live(reached, snapshot_from_project(project)):
            return None
        kept_only = only_places_differ(project.timeline.cameras, kept)
        return kept_only or "The project already matches this point."

    def plan_restore(
        self,
        project: EpisodeProject,
        *,
        entry_id: str | None,
        snapshot_id: str | None,
        expected_head_id: str,
    ) -> RestorePlan:
        # Decision D-history-go-back-is-a-step (docs/history.md): a new step, never a cursor move.
        require_edit_head(project.history, "go back", expected_head_id)
        if merge_base_in_progress(project.workspace_path()):
            raise CodedValueError(
                "Wait for the pipeline run or export to finish, then go back.",
                code="history_job_running",
            )
        target = self._mgr.target(project, entry_id=entry_id, snapshot_id=snapshot_id)
        reached = self._reached(project, target, entry_id, snapshot_id)
        if (reason := self._already_here(project, *reached)) is not None:
            raise CodedValueError(reason, code="history_already_here")
        defaults = self.ws.effective_config()

        def apply(current: EpisodeProject) -> None:
            before = AudioStateBefore.capture(current, defaults=defaults)
            self._apply_target(current, target, entry_id, snapshot_id)
            now = current.history.head_id()
            here = target.saved.entry_id if target.saved is not None else target.entry_id
            keep_for_history(current, moves_between(current.history, now, here or ""))
            mark_history_move_stale(current, before, defaults=defaults)

        return RestorePlan(
            label="go back",
            params=self._restore_params(project, target),
            apply=apply,
        )

    def _restore_params(self, project: EpisodeProject, target: HistoryTarget) -> RestoreParams:
        params: RestoreParams = {
            "to_label": target.label,
            "to_operation": target.operation,
            "to_params": target.params,
            "to_title": f'snapshot "{target.saved.name}"'
            if target.saved is not None
            else target.label
            if target.label == START_TITLE
            else format_history_group_title(
                kind="mutation",
                label=target.label,
                operation=target.operation,
                params=target.params,
            ),
            "to_created_at": target.created_at,
            "cleared_undone": self._mgr.undone_steps(project),
        }
        if target.saved is not None:
            params["snapshot_id"] = target.saved.id
        else:
            params["to_entry_id"] = target.entry_id
        return params

    def restored(self, plan: RestorePlan) -> HistoryRestoreResult:
        return HistoryRestoreResult(
            **self.status().model_dump(),
            to_label=plan.params["to_title"],
            cleared_undone=plan.params["cleared_undone"],
        )

    def preview(self, *, entry_id: str | None, snapshot_id: str | None) -> HistoryPreviewResult:
        project = self.ws.project
        target = self._mgr.target(project, entry_id=entry_id, snapshot_id=snapshot_id)
        now = snapshot_from_project(project)
        reached, kept = self._reached(project, target, entry_id, snapshot_id)
        already_here = self._already_here(project, reached, kept)
        return HistoryPreviewResult(
            entry_id=target.entry_id,
            snapshot_id=target.saved.id if target.saved else None,
            label=target.label,
            operation=target.operation,
            params=target.params,
            created_at=target.created_at,
            summary=summarize_diff(diff_snapshots(reached, now)),
            cleared_undone=self._mgr.undone_steps(project),
            comments_removed=len(_comment_ids(now.review) - _comment_ids(reached.review)),
            recordings_removed=len(_recordings(now) - _recordings(reached)),
            camera_places_kept=len(kept),
            already_here=already_here is not None,
            already_here_reason=already_here,
        )

    def preview_project(self, *, entry_id: str | None, snapshot_id: str | None) -> EpisodeProject:
        project = self.ws.project
        target = self._mgr.target(project, entry_id=entry_id, snapshot_id=snapshot_id)
        shown = project.model_copy(deep=True)
        self._apply_target(shown, target, entry_id, snapshot_id)
        return shown

    def save_snapshot(self, name: str, *, entry_id: str | None = None) -> SavedSnapshotResult:
        def save(project: EpisodeProject) -> tuple[EpisodeProject, SavedSnapshot, list[str]]:
            snapshot = (
                self._mgr.target(project, entry_id=entry_id, snapshot_id=None).snapshot
                if entry_id is not None
                else snapshot_from_project(project)
            )
            return (project, *self._mgr.save_snapshot(project, name, snapshot, entry_id))

        project, saved, expired = self._saved(save)
        self._mgr.remove_saved_files(project, expired)
        return _snapshot_result(saved)

    def rename_snapshot(self, snapshot_id: str, name: str) -> SavedSnapshotResult:
        return self._saved(
            lambda project: _snapshot_result(self._mgr.rename_snapshot(project, snapshot_id, name))
        )

    def delete_snapshot(self, snapshot_id: str) -> SavedSnapshotResult:
        return self._saved(
            lambda project: _snapshot_result(self._mgr.delete_snapshot(project, snapshot_id))
        )

    def undelete_snapshot(self, snapshot_id: str) -> SavedSnapshotResult:
        return self._saved(
            lambda project: _snapshot_result(self._mgr.undelete_snapshot(project, snapshot_id))
        )

    def snapshot_id_named(self, name: str) -> str:
        return self._mgr.snapshot_named(self.ws.project, name).id

    def status(self) -> HistoryStatusResult:
        status = self._mgr.status(self.ws.project)
        return HistoryStatusResult(
            cursor=status.cursor,
            total=status.total,
            can_undo=status.can_undo,
            can_redo=status.can_redo,
            current_label=status.current_label,
            head_id=status.head_id,
        )

    def list_entries(self) -> HistoryListResult:
        status = self._mgr.status(self.ws.project)
        entries = self._mgr.list_entries(self.ws.project)
        names = _names_on_links(entries)
        flat = [
            HistoryEntryResult(
                index=i,
                id=e.id,
                label=e.label,
                created_at=e.created_at,
                operation=e.operation,
                params=e.asked,
                **_writer_of(e, names),
                current=i == status.cursor,
            )
            for i, e in enumerate(entries)
        ]
        return HistoryListResult(
            cursor=status.cursor,
            head_id=status.head_id,
            can_undo=status.can_undo,
            can_redo=status.can_redo,
            entries=flat,
            groups=_group_history_entries(entries),
            snapshots=[
                _snapshot_result(saved) for saved in self._mgr.list_snapshots(self.ws.project)
            ],
        )

    def diff(
        self,
        from_index: int | None = None,
        to_index: int | None = None,
    ) -> HistoryDiffResult:
        history = self._mgr._load_index(self.ws.project)
        entries = history.entries
        if not entries:
            return EmptyHistoryDiffResult(
                diff={},
                summary=[],
                from_index=None,
                to_index=None,
            )
        to_idx = history.cursor if to_index is None else to_index
        from_idx = to_idx - 1 if from_index is None else from_index
        if from_idx < 0 or to_idx < 0 or from_idx >= len(entries) or to_idx >= len(entries):
            raise CodedValueError(
                "history diff index out of range", code="history_index_out_of_range"
            )
        before = self._mgr._read_step(self.ws.project, entries[from_idx])
        after = self._mgr._read_step(self.ws.project, entries[to_idx])
        raw = diff_snapshots(before, after)
        after_entry = entries[to_idx]
        return PopulatedHistoryDiffResult(
            from_index=from_idx,
            to_index=to_idx,
            from_label=entries[from_idx].label,
            to_label=after_entry.label,
            operation=after_entry.operation,
            params=after_entry.asked,
            diff=raw,
            summary=summarize_diff(
                raw,
                operation=after_entry.operation,
                params=after_entry.asked or {},
                label=after_entry.label,
            ),
        )
