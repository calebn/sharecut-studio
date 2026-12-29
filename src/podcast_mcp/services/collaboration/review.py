"""ReviewService - freeze review mix versions through the document dispatcher."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from podcast_mcp.models import EpisodeProject, load_project
from podcast_mcp.project.history.rollback import RollbackOutcome
from podcast_mcp.project.store import drop_orphaned_history
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review_shares import effective_review_version_id
from podcast_mcp.services.collaboration.review_versions import (
    DirectoryIdentity,
    MediaIdentity,
    TimelineSnapshot,
    attach_version,
    clean_created_version,
    discard_created_version,
    get_version,
    list_versions,
    promote_staged_version,
    set_active_version,
    stage_version,
    sweep_stale_quarantines,
    version_audio_path,
)
from podcast_mcp.services.collaboration.share_results import (
    ReviewActiveResult,
    ReviewVersionPlan,
    ReviewVersionRef,
    ReviewVersionResult,
    ReviewVersionView,
)
from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import FileStamp
from podcast_mcp.util.project_state import project_commit_lock, project_state_lock
from podcast_mcp.util.workspace_admission import operation, project_ref

if TYPE_CHECKING:
    from podcast_mcp.services.media import PicturePlan

log = logging.getLogger(__name__)


class ReviewService:
    def __init__(self, ws: ProjectWorkspace) -> None:
        self.ws = ws

    def list_versions(self) -> list[dict[str, Any]]:
        active = self.ws.project.review.active_version_id
        return [
            {**v.model_dump(), "active": v.id == active} for v in list_versions(self.ws.project)
        ]

    def get_version(self, version_id: str) -> ReviewVersionView:
        v = get_version(self.ws.project, version_id)
        return cast(
            ReviewVersionView,
            {
                **v.model_dump(),
                "active": v.id == self.ws.project.review.active_version_id,
                "audio_path": str(version_audio_path(self.ws.project, version_id)),
            },
        )

    def publish_moves_links(self, *, set_active: bool) -> bool:
        """Whether publishing a version now would change what a follow-latest link plays."""
        project = self.ws.project
        followed = effective_review_version_id(project, {"follow_latest": True})
        return set_active or followed != (project.review.active_version_id or "")

    def publish(
        self,
        *,
        label: str,
        prefer: str = "premix",
        set_active: bool = True,
    ) -> ReviewVersionResult:
        with operation(project_ref(self.ws.project)):
            project = self.ws.project
            created: tuple[Path, DirectoryIdentity] | None = None
            media_identity: MediaIdentity | None = None
            public: Path | None = None
            failure_outcome_received = False

            def remember_media(path: Path, identity: DirectoryIdentity) -> None:
                nonlocal created
                created = (path, identity)

            def remember_ready(identity: MediaIdentity) -> None:
                nonlocal media_identity
                media_identity = identity

            sweep_stale_quarantines(project)
            with project_state_lock(project):
                # Media creation (copy + MP3) stays outside the cross-process file lock, but
                # inside the in-process state lock: other threads on this workspace (mutations,
                # render snapshots, GUI requests) wait for the encode, which keeps stage +
                # attach atomic within this process.
                from podcast_mcp.services.collaboration.frozen_view import verified_premix_stamp

                # The premix is not checked again under the file lock: another process may
                # re-render it. The version's sha256 still matches its own copy.
                staged = verified_premix_stamp(self.ws)
                ver = stage_version(
                    project,
                    label=label,
                    prefer=prefer,
                    on_media_created=remember_media,
                    on_media_ready=remember_ready,
                    defaults=self.ws.effective_config(),
                    timeline_snapshot=partial(self._timeline_snapshot, staged),
                )
                recorded = created

                def handle_failure(outcome: RollbackOutcome) -> None:
                    nonlocal failure_outcome_received
                    failure_outcome_received = True
                    if (
                        outcome is RollbackOutcome.RESTORED
                        and recorded is not None
                        and public is not None
                    ):
                        self._clean_uncommitted_media(ver.id, public, recorded[1])
                    elif outcome in {RollbackOutcome.UNKNOWN, RollbackOutcome.KEPT}:
                        log.warning(
                            "Keeping review version media after failed publication (%s): %s",
                            outcome,
                            public,
                        )

                try:
                    with project_commit_lock(project):
                        assert recorded is not None
                        assert media_identity is not None
                        try:
                            public = promote_staged_version(
                                recorded[0], recorded[1], ver.id, expected_media=media_identity
                            )
                        except BaseException:
                            discard_created_version(recorded[0], recorded[1])
                            discard_created_version(recorded[0].with_name(ver.id), recorded[1])
                            raise

                        # attach_version only touches project.review, so the audio fingerprint
                        # is unchanged and run_mutation never auto-reconciles here; the commit
                        # lock hold stays short.
                        def mutate(p: EpisodeProject) -> ReviewVersionResult:
                            attach_version(p, ver, set_active=set_active)
                            return cast(ReviewVersionResult, ver.model_dump())

                        return submit_system_mutation(
                            self.ws,
                            "publish review version",
                            mutate,
                            mode="mutate",
                            client_id="system:review",
                            projection="full",
                            history=SystemHistorySpec(
                                before="before publish review version",
                                after="after publish review version",
                                on_failure=handle_failure,
                            ),
                        )
                except BaseException:
                    if not failure_outcome_received and recorded is not None:
                        if public is None:
                            discard_created_version(recorded[0], recorded[1])
                        else:
                            # Saved state or redo history may still reference the media.
                            log.warning(
                                "Keeping review version media without rollback outcome: %s", public
                            )
                    raise

    def stored_picture_plan(self, row: Mapping[str, Any]) -> PicturePlan | None:
        """The picture frozen with the timeline this link is served, or None for the live edit."""
        from podcast_mcp.services.collaboration.share_pause import snapshot_for_share
        from podcast_mcp.services.media import PicturePlan

        snapshot = snapshot_for_share(row, self.ws)
        raw = snapshot.get("picture") if snapshot is not None else None
        return PicturePlan.from_json(raw) if raw is not None else None

    def shared_picture_files(self) -> frozenset[str]:
        """The camera files, by ``quick_fp``, that links show from a frozen timeline.

        The edit may not have these cameras any more, so the preview cache has to be told.
        """
        return frozenset(
            fp for plan in self._link_plans() if plan is not None for fp in plan.quick_fps()
        )

    def shows_live_picture(self) -> bool:
        """Whether a link shows the cameras that the edit has now."""
        return any(plan is None for plan in self._link_plans())

    def _link_plans(self) -> Iterator[PicturePlan | None]:
        """What each link shows a picture from: a frozen plan, or None for the live edit."""
        for row in _picture_links(self.ws.project):
            served = {
                **row,
                "review_version_id": effective_review_version_id(self.ws.project, row),
            }
            try:
                yield self.stored_picture_plan(served)
            except CodedValueError:
                continue  # A link with a damaged plan shows no picture.

    def _timeline_snapshot(self, staged: FileStamp | None) -> TimelineSnapshot:
        """The guest-sanitized timeline frozen with this version (#3605).

        Built under ``publish``'s state lock from the in-memory project the premix was staged
        from: no reload, no write. Comments and history stay out (they are served live).
        """
        from podcast_mcp.services.collaboration.frozen_view import (
            build_timeline_snapshot,
            only_verified_spans,
        )
        from podcast_mcp.services.document import HistoryListResult
        from podcast_mcp.services.document_sync import dump_projection_in_place

        # No history is read: publishing must work with an unreadable history index.
        no_history = HistoryListResult(
            cursor=0,
            head_id="",
            can_undo=False,
            can_redo=False,
            entries=[],
            groups=[],
            snapshots=[],
        )
        dumped = dump_projection_in_place(
            self.ws, projection="full", audience="guest", history=no_history
        )
        return only_verified_spans(
            build_timeline_snapshot(dumped, self.ws.project), self.ws, staged
        )

    def _clean_uncommitted_media(
        self,
        version_id: str,
        created_dir: Path,
        identity: DirectoryIdentity,
    ) -> None:
        try:
            persisted = load_project(self.ws.path)
            drop_orphaned_history(persisted)
            self.ws.project = persisted
            if any(version.id == version_id for version in persisted.review.versions):
                return
            clean_created_version(created_dir, identity)
        except BaseException:
            log.warning("Could not clean uncommitted review version %s", created_dir, exc_info=True)

    @staticmethod
    def version_plan(project: EpisodeProject, version_id: str | None) -> ReviewVersionPlan:
        """What choosing ``version_id`` (None clears) does to links that follow the latest."""
        if version_id:
            get_version(project, version_id)
        versions = {v.id: v for v in project.review.versions}

        def ref(vid: str) -> ReviewVersionRef | None:
            return {"id": vid, "label": versions[vid].label} if vid in versions else None

        newest = project.review.versions[-1].id if versions else ""
        return {
            "version_id": version_id,
            "active_version_id": project.review.active_version_id,
            "plays_now": ref(effective_review_version_id(project, {"follow_latest": True})),
            "plays_after": ref(version_id or newest),
        }

    @staticmethod
    def choose_version(project: EpisodeProject, version_id: str | None) -> None:
        """Set the choice on ``project`` for a caller that commits it."""
        set_active_version(project, version_id)

    def set_active(self, version_id: str | None) -> ReviewActiveResult:
        def mutate(p: EpisodeProject) -> ReviewActiveResult:
            active = set_active_version(p, version_id)
            return {"active_version_id": active}

        return submit_system_mutation(
            self.ws,
            "set active review version",
            mutate,
            mode="mutate",
            client_id="system:review",
            projection="full",
            history=SystemHistorySpec(
                before="before set active review version",
                after="after set active review version",
            ),
        )


def _picture_links(project: EpisodeProject) -> list[Mapping[str, Any]]:
    """Links that show a picture, or can again: those guests can open, and those whose revoke
    can still be undone.

    The registry decides which links open. A copied project folder brings sidecar rows that
    open nothing (they have no token here), and a damaged sidecar can miss a link that does.
    """
    from podcast_mcp.services.collaboration.review_shares import list_shares, registry_only_shares
    from podcast_mcp.services.collaboration.share_registry import (
        share_hard_expired,
        utc_now,
        window_ended,
    )

    now = utc_now()
    listed = [
        row
        for row in list_shares(project)
        if row.get("token") or (row.get("restorable_until") and not window_ended(row, now))
    ]
    return [
        row
        for row in (*listed, *registry_only_shares(project.workspace_path()))
        if not row.get("deliver_listen") and not share_hard_expired(row, now=now)
    ]


def attach_guest_review_picture(
    out: dict[str, Any],
    ws: ProjectWorkspace,
    row: Mapping[str, Any],
) -> None:
    """Attach sanitized ``review_picture`` onto ``ShareProjectView`` when video review applies."""
    from podcast_mcp.services.collaboration.share_capabilities import GuestWords
    from podcast_mcp.services.collaboration.share_sanitize import guest_words
    from podcast_mcp.services.media import (
        VideoProxyService,
        plan_review_picture,
        shown_captions,
    )

    if not out.get("video_enabled"):
        return
    try:
        plan = ReviewService(ws).stored_picture_plan(row)
    except CodedValueError:
        log.warning("Leaving the picture out of a review link: its plan is damaged", exc_info=True)
        return
    rv = out.get("review_version") or {}
    plan = plan or plan_review_picture(ws.project)
    reads = guest_words(out.get("capabilities")) is not GuestWords.NONE
    picture = VideoProxyService(ws.path.parent).build_guest_review_picture(
        plan,
        token=str(out["token"]),
        video_enabled=True,
        deliver_listen=bool(row.get("deliver_listen")),
        capabilities=out.get("capabilities"),
        guest_mode=out.get("guest_mode"),
        frozen_review=bool(out.get("frozen_review_view")),
        review_version_id=rv.get("id"),
        review_version_label=rv.get("label"),
        captions=shown_captions(ws, plan.over, plan.shape) if reads else (),
    )
    if picture is not None:
        out["review_picture"] = picture
