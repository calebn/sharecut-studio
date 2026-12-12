"""Shared base classes for the document edit services."""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any, TypeVar

from podcast_mcp.edits.cut_speech import (
    CutSpeechConfirmationResult,
    UnconfirmedCutSpeech,
)
from podcast_mcp.edits.pad_binder import bind_pending_pad_picks
from podcast_mcp.edits.ripple import RippleRemoval
from podcast_mcp.engines import room_tone
from podcast_mcp.models import CutIntent, EditMode, EpisodeProject
from podcast_mcp.project.history.rollback import RollbackOutcome
from podcast_mcp.services.app import ProjectWorkspace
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
            room_tone.schedule_room_tone_pools(self.ws.project)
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
        from podcast_mcp.edits.cut_application import TimelineCut, apply_timeline_cut

        def mutate(project: EpisodeProject) -> Mapping[str, Any]:
            before = tuple(c.title for c in project.editorial.chapters) if ripple else ()
            report = apply_timeline_cut(
                project,
                TimelineCut(removal, EditMode.RIPPLE if ripple else EditMode.GAP, clip_ids),
                application_intent=application_intent,
                params=params or {},
                defaults=self.ws.effective_config(),
            )
            report["operation"] = operation
            if ripple:
                remaining = Counter(before) - Counter(c.title for c in project.editorial.chapters)
                dropped = []
                for title in before:
                    if remaining[title] > 0:
                        dropped.append(title)
                        remaining[title] -= 1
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
