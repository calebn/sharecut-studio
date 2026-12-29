"""Shared base classes for the document edit services."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any, TypeVar

from podcast_mcp.edits.chapter_rules import dropped_chapter_titles
from podcast_mcp.edits.cut_speech import (
    CutSpeechConfirmationResult,
    UnconfirmedCutSpeech,
)
from podcast_mcp.edits.pad_binder import bind_pending_pad_picks
from podcast_mcp.edits.ripple import RippleRemoval
from podcast_mcp.engines import room_tone_pool
from podcast_mcp.models import CutIntent, EditMode, EpisodeProject
from podcast_mcp.project.history.rollback import RollbackOutcome
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.delete_clips_results import (
    DeleteClipsApplied,
    DeleteClipsHeld,
)
from podcast_mcp.services.document.fill_room_tone_results import (
    FillRoomToneApplied,
    FillRoomToneUnchanged,
)
from podcast_mcp.services.document.shorten_word_gaps_results import (
    ShortenWordGapsApplied,
    ShortenWordGapsHeld,
    ShortenWordGapsUnchanged,
)
from podcast_mcp.util.tracks import resolve_track

log = logging.getLogger(__name__)

T = TypeVar("T")


class WorkspaceService:
    def __init__(self, workspace: ProjectWorkspace) -> None:
        self.ws = workspace

    def _resolve(self, track_id: str | None, speaker: str | None) -> str:
        return resolve_track(self.ws.project, track_id=track_id, speaker=speaker)


class CutMutatingService(WorkspaceService):
    def _binding(self, fn: Callable[[EpisodeProject], T]) -> Callable[[EpisodeProject], T]:
        """``fn``, then bind the room tone each pending padded cut will play (#3600)."""

        def bound(project: EpisodeProject) -> T:
            result = fn(project)
            bind_pending_pad_picks(project, defaults=self.ws.effective_config())
            return result

        return bound

    @contextmanager
    def _record_pools_after_success(self) -> Iterator[None]:
        """After a body that applied without raising, queue the project's missing room-tone pools.

        For a process that never loaded the project through the host (a CLI command, an MCP
        call): the next batch reads the pool, this one picked without it. A body that raises
        queues nothing.
        """
        yield
        try:
            room_tone_pool.schedule_room_tone_pools(self.ws.project)
        except Exception:
            log.debug("room tone pools not scheduled", exc_info=True)

    def _apply_cut(
        self,
        label: str,
        removal: RippleRemoval,
        *,
        operation: str,
        application_intent: CutIntent = CutIntent.PROGRAMMATIC,
        params: dict[str, Any] | None = None,
        ripple: bool = True,
        clip_ids: tuple[str, ...] = (),
    ) -> Mapping[str, Any]:
        from podcast_mcp.edits.cut_trim import TimelineCut, apply_timeline_cut

        def mutate(project: EpisodeProject) -> Mapping[str, Any]:
            before = list(project.editorial.chapters) if ripple else []
            report = apply_timeline_cut(
                project,
                TimelineCut(removal, EditMode.RIPPLE if ripple else EditMode.GAP, clip_ids),
                application_intent=application_intent,
                params=params or {},
                defaults=self.ws.effective_config(),
            )
            report["operation"] = operation
            if ripple:
                dropped = dropped_chapter_titles(before, project.editorial.chapters)
                if dropped:
                    report["dropped_chapter_titles"] = dropped
            return report

        return self._mutate_timeline_cut(label, operation, mutate, params or {})

    def _mutate_timeline_cut(
        self,
        label: str,
        operation: str,
        mutate: Callable[[EpisodeProject], T],
        params: dict[str, Any],
    ) -> T | CutSpeechConfirmationResult:
        return mutate_unless_cut_speech_held(self.ws, label, operation, mutate, params)


def mutate_unless_cut_speech_held(
    ws: ProjectWorkspace,
    label: str,
    operation: str,
    mutate: Callable[[EpisodeProject], T],
    params: dict[str, Any],
) -> T | CutSpeechConfirmationResult:
    """Run ``mutate`` as one history step; a held cut returns its confirmation and changes nothing."""
    restored = False

    def on_failure(outcome: RollbackOutcome) -> None:
        nonlocal restored
        restored = outcome is RollbackOutcome.RESTORED

    try:
        return ws.mutate(
            f"before {label}",
            f"after {label}",
            mutate,
            operation=operation,
            params=params or {},
            on_failure=on_failure,
        )
    except UnconfirmedCutSpeech as asked:
        if restored:
            return asked.confirmation.result(operation)
        raise


def delete_clips_result(out: Mapping[str, Any]) -> DeleteClipsApplied | DeleteClipsHeld:
    return DeleteClipsHeld(**out) if "needs_confirmation" in out else DeleteClipsApplied(**out)


def fill_room_tone_result(out: dict[str, Any]) -> FillRoomToneApplied | FillRoomToneUnchanged:
    return FillRoomToneUnchanged(**out) if "unchanged" in out else FillRoomToneApplied(**out)


def shorten_word_gaps_result(
    out: Mapping[str, Any],
) -> ShortenWordGapsApplied | ShortenWordGapsUnchanged | ShortenWordGapsHeld:
    if "needs_confirmation" in out:
        return ShortenWordGapsHeld(**out)
    if "unchanged" in out:
        return ShortenWordGapsUnchanged(**out)
    return ShortenWordGapsApplied(**out)
