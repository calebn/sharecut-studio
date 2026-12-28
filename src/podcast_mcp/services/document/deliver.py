"""Deliver stage derived status and per-episode output skipping."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from types import MappingProxyType
from typing import Literal, cast

from podcast_mcp.export.render_record import edit_head_matches_record, inspect_export_currency
from podcast_mcp.feed.grounded_copy_store import read_grounded_copy
from podcast_mcp.feed.inputs import feed_path
from podcast_mcp.models import workspace_artifacts_dir
from podcast_mcp.models.deliver_skip import DELIVER_SKIP_OUTPUTS, DeliverSkipOutput
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.deliver_results import (
    DeliverOutputId,
    DeliverOutputRowView,
    DeliverStatusView,
)
from podcast_mcp.services.document.feed import FeedService
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.export_marker import export_in_progress
from podcast_mcp.util.guest_render import guest_render_enabled
from podcast_mcp.util.progress import ProgressTask, resolve_progress_task

_SKIP_SET = frozenset(DELIVER_SKIP_OUTPUTS)
_GUEST_OUTPUTS: frozenset[DeliverSkipOutput] = frozenset({"chapters", "feed"})

_TITLES: dict[DeliverOutputId, str] = {
    "episode": "Episode file",
    "chapters": "Chapters",
    "listen": "Listen link",
    "feed": "Show notes and feed",
    "clips": "Clips",
}


@contextmanager
def _progress(phase: str, headline: str) -> Iterator[ProgressTask]:
    with resolve_progress_task("deliver", "Deliver status", prefer_parent=True) as task:
        task.set_phase(phase, headline)
        yield task


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _has_live_listen_link(ws: ProjectWorkspace) -> bool:
    from podcast_mcp.services.collaboration import ShareService

    workspace = ws.project.workspace_path()
    shares_path = workspace_artifacts_dir(workspace) / "review" / "shares.json"
    if not shares_path.is_file() and not ShareService.has_listen_registry_activity(workspace):
        return False

    for row in ShareService(ws).list_presented(tracked=True):
        if row.get("usable") and row.get("tracked") is True:
            return True
    return False


def _grounded_show_note_counts(workspace: Path) -> tuple[int, int, int]:
    """Return ``(pending, accepted, non_rejected)`` for stored grounded show-note proposals."""
    try:
        doc = read_grounded_copy(workspace)
    except CodedValueError:
        return 0, 0, 0
    pending = sum(1 for note in doc.show_notes if note.status == "pending")
    accepted = sum(1 for note in doc.show_notes if note.status == "accepted")
    return pending, accepted, pending + accepted


def deliver_outputs_empty(
    ws: ProjectWorkspace,
    *,
    include_host_only: bool = True,
) -> Mapping[DeliverSkipOutput, bool]:
    """Return whether each optional Deliver output currently holds nothing."""
    project = ws.project
    _, accepted_notes, active_notes = _grounded_show_note_counts(project.workspace_path())
    grounded_count = active_notes if include_host_only else accepted_notes
    empty: dict[DeliverSkipOutput, bool] = {
        "chapters": len(project.editorial.chapters) == 0,
        "feed": (
            not feed_path(project).is_file()
            and not project.feed.pins
            and project.feed.show_id is None
            and grounded_count == 0
        ),
    }
    if include_host_only:
        empty["listen"] = not _has_live_listen_link(ws)
        empty["clips"] = len(project.social.clip_candidates) == 0
    return MappingProxyType(empty)


def _episode_status(
    ws: ProjectWorkspace,
    *,
    allow_export: bool,
) -> tuple[Literal["queued", "running", "done", "needs-you"], str, bool]:
    project = ws.project
    has_audio = any(clip.source_end > clip.source_start for clip in project.clips)
    if not has_audio:
        return "queued", "No audio yet", False
    currency = inspect_export_currency(
        project, running=export_in_progress(project.workspace_path())
    )
    if currency.status == "running":
        return "running", "Exporting", False
    if currency.status == "none":
        return "queued", "Never exported", allow_export
    if currency.status == "unrecorded":
        record_head = (currency.record or {}).get("edit_head_id")
        if isinstance(record_head, str) and not edit_head_matches_record(project, record_head):
            return "needs-you", "Edited since export", allow_export
        return "done", "Exported", False
    if currency.status == "edited":
        return "needs-you", "Edited since export", allow_export
    if currency.status == "needs_redoing":
        return "needs-you", "Export needs redoing", allow_export
    return "done", "Exported", False


def _chapters_row(
    project: EpisodeProject,
    *,
    skipped: bool,
    holds_nothing: bool,
) -> DeliverOutputRowView:
    if skipped:
        return DeliverOutputRowView(
            id="chapters",
            title=_TITLES["chapters"],
            need="optional",
            state="queued",
            status="Skipped for this episode",
            skipped=True,
            holds_nothing=holds_nothing,
        )
    count = len(project.chapters)
    state: Literal["queued", "done"] = "queued" if count == 0 else "done"
    status = "Optional · helps listeners skip around" if count == 0 else _plural(count, "chapter")
    return DeliverOutputRowView(
        id="chapters",
        title=_TITLES["chapters"],
        need="optional",
        state=state,
        status=status,
        skipped=False,
        holds_nothing=holds_nothing,
    )


def _listen_row(
    ws: ProjectWorkspace,
    *,
    exported: bool,
    skipped: bool,
    holds_nothing: bool,
) -> tuple[DeliverOutputRowView, bool]:
    if skipped:
        return (
            DeliverOutputRowView(
                id="listen",
                title=_TITLES["listen"],
                need="optional",
                state="queued",
                status="Skipped for this episode",
                skipped=True,
                holds_nothing=holds_nothing,
            ),
            False,
        )
    from podcast_mcp.services.collaboration import ShareService

    for row in ShareService(ws).list_presented():
        if row.get("usable") and row.get("tracked") is True:
            label = row.get("review_version_label")
            made = f"Pinned to {label}" if label else "Link made"
            opened = "opened" if row.get("last_used_at") else "not opened yet"
            return (
                DeliverOutputRowView(
                    id="listen",
                    title=_TITLES["listen"],
                    need="optional",
                    state="done",
                    status=f"{made} · {opened}",
                    skipped=False,
                    holds_nothing=holds_nothing,
                ),
                False,
            )
    return (
        DeliverOutputRowView(
            id="listen",
            title=_TITLES["listen"],
            need="optional",
            state="queued",
            status="Optional · a link people can play",
            skipped=False,
            holds_nothing=holds_nothing,
        ),
        exported,
    )


def _make_feed_row(
    *,
    state: Literal["queued", "running", "done", "needs-you"],
    status: str,
    skipped: bool,
    holds_nothing: bool,
) -> DeliverOutputRowView:
    return DeliverOutputRowView(
        id="feed",
        title=_TITLES["feed"],
        need="optional",
        state=state,
        status=status,
        skipped=skipped,
        holds_nothing=holds_nothing,
    )


def _feed_row(
    ws: ProjectWorkspace,
    *,
    skipped: bool,
    holds_nothing: bool,
    include_host_only: bool = True,
) -> tuple[DeliverOutputRowView, bool]:
    if skipped:
        return (
            _make_feed_row(
                state="queued",
                status="Skipped for this episode",
                skipped=True,
                holds_nothing=holds_nothing,
            ),
            False,
        )
    view = FeedService(ws).read()
    blockers = sum(1 for f in view.findings if f.severity == "blocker")
    warnings = sum(1 for f in view.findings if f.severity == "warn")
    pending_notes = (
        _grounded_show_note_counts(ws.project.workspace_path())[0] if include_host_only else 0
    )
    pending_label = (
        f"{_plural(pending_notes, 'note proposal')} to review" if pending_notes > 0 else ""
    )

    def _finish(
        state: Literal["queued", "running", "done", "needs-you"],
        status: str,
        wants_next: bool,
    ) -> tuple[DeliverOutputRowView, bool]:
        if pending_label:
            status = f"{status} · {pending_label}"
            state = "needs-you"
            wants_next = True
        return (
            _make_feed_row(
                state=state,
                status=status,
                skipped=False,
                holds_nothing=holds_nothing,
            ),
            wants_next,
        )

    if view.show.kind == "none":
        if pending_label:
            return (
                _make_feed_row(
                    state="needs-you",
                    status=pending_label,
                    skipped=False,
                    holds_nothing=holds_nothing,
                ),
                True,
            )
        return (
            _make_feed_row(
                state="queued",
                status="Optional · name your show once, then it fills in",
                skipped=False,
                holds_nothing=holds_nothing,
            ),
            False,
        )
    if view.show.kind == "choose":
        return _finish("queued", "Choose a show", False)
    if view.file == "none":
        detail = _plural(blockers, "blocker") if blockers > 0 else "Needs an export first"
        return _finish(
            "needs-you" if blockers > 0 else "queued",
            f"Feed file not written · {detail}",
            blockers > 0,
        )
    if view.file == "stale":
        return _finish("needs-you", "Feed file is out of date", True)
    if blockers > 0:
        return _finish(
            "needs-you",
            f"Feed file is up to date · {_plural(blockers, 'blocker')}",
            True,
        )
    status = "Feed file is up to date"
    if warnings > 0:
        status += f" · {warnings} worth fixing"
    return _finish("done", status, False)


def _clips_row(
    project: EpisodeProject,
    *,
    skipped: bool,
    holds_nothing: bool,
) -> tuple[DeliverOutputRowView, bool]:
    if skipped:
        return (
            DeliverOutputRowView(
                id="clips",
                title=_TITLES["clips"],
                need="optional",
                state="queued",
                status="Skipped for this episode",
                skipped=True,
                holds_nothing=holds_nothing,
            ),
            False,
        )
    candidates = project.social.clip_candidates
    if not candidates:
        return (
            DeliverOutputRowView(
                id="clips",
                title=_TITLES["clips"],
                need="optional",
                state="queued",
                status="Optional · short clips to share",
                skipped=False,
                holds_nothing=holds_nothing,
            ),
            False,
        )
    approved = sum(1 for c in candidates if c.approved)
    ideas = len(candidates) - approved
    to_decide = f"{_plural(ideas, 'idea')} to decide"
    if approved == 0:
        return (
            DeliverOutputRowView(
                id="clips",
                title=_TITLES["clips"],
                need="optional",
                state="queued",
                status=to_decide,
                skipped=False,
                holds_nothing=holds_nothing,
            ),
            True,
        )
    to_export = f"{_plural(approved, 'clip')} to export"
    return (
        DeliverOutputRowView(
            id="clips",
            title=_TITLES["clips"],
            need="optional",
            state="done",
            status=f"{to_export} · {to_decide}" if ideas > 0 else to_export,
            skipped=False,
            holds_nothing=holds_nothing,
        ),
        ideas > 0,
    )


def parse_deliver_skip_output(output: str) -> DeliverSkipOutput:
    if output not in _SKIP_SET:
        raise CodedValueError(f"{output} cannot be skipped", code="invalid_deliver_output")
    return cast("DeliverSkipOutput", output)


def apply_deliver_skip(
    project: EpisodeProject, target: DeliverSkipOutput, skip: bool
) -> list[DeliverSkipOutput]:
    current = list(project.editorial.deliver_skip)
    if skip:
        if target not in current:
            current.append(target)
    else:
        current = [item for item in current if item != target]
    project.editorial.deliver_skip = current
    return list(project.editorial.deliver_skip)


class DeliverService:
    """Derived Deliver output status."""

    def __init__(self, ws: ProjectWorkspace) -> None:
        self.ws = ws

    def status(self, *, role: Literal["host", "editor"] = "host") -> DeliverStatusView:
        with _progress("status", "Reading Deliver status"):
            self.ws.reload()
            project = self.ws.project
            is_host = role == "host"
            empty = deliver_outputs_empty(self.ws, include_host_only=is_host)
            raw_skip = list(project.editorial.deliver_skip)
            visible_skip = (
                raw_skip if is_host else [item for item in raw_skip if item in _GUEST_OUTPUTS]
            )
            skip_set = frozenset(visible_skip)

            def is_skipped(oid: DeliverSkipOutput) -> bool:
                return oid in skip_set and bool(empty.get(oid, False))

            ep_state, ep_status, ep_next = _episode_status(
                self.ws, allow_export=is_host or guest_render_enabled()
            )
            rows: list[DeliverOutputRowView] = [
                DeliverOutputRowView(
                    id="episode",
                    title=_TITLES["episode"],
                    need="required",
                    state=ep_state,
                    status=ep_status,
                    skipped=False,
                    holds_nothing=None,
                ),
                _chapters_row(
                    project,
                    skipped=is_skipped("chapters"),
                    holds_nothing=empty["chapters"],
                ),
            ]
            next_candidates: list[tuple[DeliverOutputId, bool]] = [("episode", ep_next)]

            if is_host:
                listen_row, listen_next = _listen_row(
                    self.ws,
                    exported=ep_state == "done",
                    skipped=is_skipped("listen"),
                    holds_nothing=empty["listen"],
                )
                rows.append(listen_row)
                next_candidates.append(("listen", listen_next))

            feed_row, feed_next = _feed_row(
                self.ws,
                skipped=is_skipped("feed"),
                holds_nothing=empty["feed"],
                include_host_only=is_host,
            )
            rows.append(feed_row)
            next_candidates.append(("feed", feed_next))

            if is_host:
                clips_row, clips_next = _clips_row(
                    project,
                    skipped=is_skipped("clips"),
                    holds_nothing=empty["clips"],
                )
                rows.append(clips_row)
                next_candidates.append(("clips", clips_next))

            next_id: DeliverOutputId | None = None
            if ep_state != "running":
                for cid, wants_next in next_candidates:
                    if wants_next:
                        next_id = cid
                        break

            return DeliverStatusView(
                rows=rows,
                deliver_skip=visible_skip,
                next=next_id,
            )
