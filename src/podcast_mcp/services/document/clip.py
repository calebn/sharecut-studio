from __future__ import annotations

import builtins
import logging
from collections.abc import Callable, Collection, Sequence
from pathlib import Path
from typing import Literal

from podcast_mcp.clips import (
    add_manual_social_clip,
    approve_social_clips,
    clip_outputs,
    export_social_clips,
    format_social_clip_report,
    list_social_clips,
    propose_social_clips,
    record_exported_clips,
    reject_social_clips,
    social_clips_to_export,
    update_social_clip_details,
    update_social_clip_times,
)
from podcast_mcp.clips.heard import clips_as_heard as clips_as_heard
from podcast_mcp.engines.waveform_media import ensure_project_waveforms
from podcast_mcp.export.held_exports import CLIP_MISSING, missing_clips
from podcast_mcp.export.names import refuse_existing
from podcast_mcp.models import EpisodeProject, SocialClipCandidate
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.grounded_copy import GroundedCopyService
from podcast_mcp.services.media import restore_freed
from podcast_mcp.util.coded_error import CodedValueError


def _require_clips(project: EpisodeProject, requested: Sequence[str]) -> None:
    if missing_clips(project, list(requested)):
        raise CodedValueError(CLIP_MISSING, code="social_clip_not_found")


log = logging.getLogger(__name__)


class ClipService:
    def __init__(self, workspace: ProjectWorkspace) -> None:
        self.ws = workspace
        self._defaults = workspace.effective_config()

    def propose(
        self,
        *,
        platform: str | None = None,
        max_clips: int | None = None,
        replace_existing: Literal["unapproved", "all"] = "unapproved",
    ) -> list[SocialClipCandidate]:
        # Energy scoring reads only each track's own ``track:<id>`` pyramid. Build
        # missing ones inline (a no-op when ready) so the ranking never depends on
        # whether a background build has finished. Built outside the mutation lock.
        ensure_project_waveforms(
            self.ws.project, sources=False, defaults=self.ws.effective_config()
        )

        def mutate(p: EpisodeProject) -> list[SocialClipCandidate]:
            return propose_social_clips(
                p,
                self._defaults,
                platform=platform,
                max_clips=max_clips,
                replace_existing=replace_existing,
            )

        return self.ws.mutate(
            "before propose social clips",
            "after propose social clips",
            mutate,
        )

    def list(
        self,
        *,
        approved: bool | None = None,
        review_required: bool | None = None,
    ) -> list[SocialClipCandidate]:
        found = list_social_clips(
            self.ws.project, approved=approved, review_required=review_required
        )
        return clips_as_heard(self.ws.project, found)

    def approve(self, ids: Sequence[str]) -> int:
        def mutate(p: EpisodeProject) -> int:
            return approve_social_clips(p, list(ids))

        return self.ws.mutate(
            "before approve social clips",
            "after approve social clips",
            mutate,
        )

    def reject(self, ids: Sequence[str]) -> int:
        def mutate(p: EpisodeProject) -> int:
            return reject_social_clips(p, list(ids))

        return self.ws.mutate(
            "before reject social clips",
            "after reject social clips",
            mutate,
        )

    def add_manual(
        self,
        *,
        track_id: str,
        start: float,
        end: float,
        title: str | None = None,
    ) -> SocialClipCandidate:
        def mutate(p: EpisodeProject) -> SocialClipCandidate:
            return add_manual_social_clip(p, track_id=track_id, start=start, end=end, title=title)

        return self.ws.mutate(
            "before add social clip",
            "after add social clip",
            mutate,
        )

    def update_times(self, clip_id: str, *, start: float, end: float) -> SocialClipCandidate:
        def mutate(p: EpisodeProject) -> SocialClipCandidate:
            return update_social_clip_times(p, clip_id, start=start, end=end)

        return self.ws.mutate(
            "before update social clip",
            "after update social clip",
            mutate,
        )

    def update_details(
        self,
        clip_id: str,
        *,
        title: str | None = None,
        approved: bool | None = None,
    ) -> SocialClipCandidate:
        """Retitle and/or approve or unapprove one clip as a single undo step."""

        def mutate(p: EpisodeProject) -> SocialClipCandidate:
            return update_social_clip_details(p, clip_id, title=title, approved=approved)

        return self.ws.mutate(
            "before update social clip details",
            "after update social clip details",
            mutate,
        )

    def report(self) -> str:
        return format_social_clip_report(self.ws.project)

    # builtins.list because the `list` method above shadows the builtin in
    # this class's annotation scope.
    def export(
        self,
        ids: Sequence[str] | None = None,
        *,
        replaceable: Collection[str] | None = None,
        cancel_check: Callable[[], bool] | None = None,
        require_all_ids: bool = False,
    ) -> builtins.list[dict[str, str]]:
        """Write clips as audio, cut from a master mix of the episode as it is edited now."""
        from podcast_mcp.services.document_sync import submit_system_mutation
        from podcast_mcp.services.pipeline import refresh_master

        requested = list(ids) if ids is not None else None
        if require_all_ids and requested is not None:
            _require_clips(self.ws.project, requested)
        if not social_clips_to_export(self.ws.project, requested):
            return []
        if replaceable is not None:
            outputs = clip_outputs(self.ws.project, requested)
            refuse_existing((path for output in outputs for path in output.files), replaceable)
        restore_freed(self.ws, cancel_check=cancel_check)
        written: list[SocialClipCandidate] = []

        def write(mastered: Path) -> list[dict[str, str]]:
            if require_all_ids and requested is not None:
                _require_clips(self.ws.project, requested)
            clips = [clip.model_copy() for clip in self.ws.project.social_clip_candidates]
            project = self.ws.project.model_copy(update={"social_clip_candidates": clips})
            return export_social_clips(
                project,
                self._defaults,
                mastered,
                ids=requested,
                replaceable=replaceable,
                accepted_copy=GroundedCopyService(self.ws).accepted_clip_copy(),
                on_written=written.append,
            )

        def record() -> None:
            submit_system_mutation(
                self.ws,
                "export social clips",
                lambda project: record_exported_clips(project, written),
                mode="save",
                client_id="system:clips",
                projection="full",
                skip_if_unchanged=True,
            )

        try:
            files = refresh_master(self.ws, write, cancel_check=cancel_check)
        except BaseException:
            # The clips written before a cancel or an error are finished files too.
            if written:
                try:
                    record()
                except Exception:
                    log.exception("Could not record the clips exported before the export ended")
            raise
        record()
        return files
