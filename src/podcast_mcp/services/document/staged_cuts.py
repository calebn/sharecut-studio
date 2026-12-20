"""Service mixin that stages cuts and edit plans, and applies them in the same step on request."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from podcast_mcp.edits import (
    apply_edit_plan,
    cut_text_match,
    cut_time_range,
    cut_utterance,
    cut_words,
)
from podcast_mcp.edits.edit_reasons import NL_RANGE_REASON
from podcast_mcp.edits.staged_approval import approve_staged
from podcast_mcp.edits.transcript_search import TranscriptMatch
from podcast_mcp.models import EditDecision, EpisodeProject

if TYPE_CHECKING:
    from podcast_mcp.services.app import ProjectWorkspace


class StagedCutsServiceMixin:
    """Cut staging methods mixed into ``EditService``.

    ``apply_now`` approves the cuts this call created (a cut that merged into an item already
    waiting leaves it waiting) inside the same history step, through the
    programmatic approval path, so an acoustic hold still leaves the cut pending.
    """

    ws: ProjectWorkspace

    if TYPE_CHECKING:

        def _require_refine_clear(self) -> None: ...

        def _mutate_refined(self, label: str, fn: Any) -> Any: ...

        def _mutate_op(self, label: str, fn: Any, **kw: Any) -> Any: ...

        def _binding(
            self, fn: Callable[[EpisodeProject], Any]
        ) -> Callable[[EpisodeProject], Any]: ...

        def search(
            self, query: str, *, track_id: str | None = ..., speaker: str | None = ...
        ) -> list[TranscriptMatch]: ...

    def _staged(
        self, make: Callable[[EpisodeProject], EditDecision | list[EditDecision]], apply_now: bool
    ) -> Callable[[EpisodeProject], list[EditDecision]]:
        def run(p: EpisodeProject) -> list[EditDecision]:
            waiting = {e.id for e in p.edit_decisions}
            made = make(p)
            decisions = made if isinstance(made, list) else [made]
            fresh = list(dict.fromkeys(d.id for d in decisions if d.id not in waiting))
            absorbed = waiting - {e.id for e in p.edit_decisions}
            if apply_now and fresh and not absorbed:
                approve_staged(p, fresh, defaults=self.ws.effective_config())
                applied = set(fresh) - {e.id for e in p.edit_decisions}
                return [d.model_copy(update={"applied": d.id in applied}) for d in decisions]
            return decisions

        return run

    def cut_time_range(
        self,
        track_id: str,
        start: float,
        end: float,
        *,
        reason: str = NL_RANGE_REASON,
        review_required: bool = True,
        use_inaudible_opt: bool | None = None,
        apply_now: bool = False,
    ) -> list[EditDecision]:
        stage = self._staged(
            lambda p: cut_time_range(
                p,
                track_id,
                start,
                end,
                reason=reason,
                review_required=review_required,
                use_inaudible_opt=use_inaudible_opt,
                defaults=self.ws.effective_config(),
            ),
            apply_now,
        )
        return self._mutate_refined("cut time range", stage)

    def cut_text_match(
        self,
        query: str,
        *,
        track_id: str | None = None,
        speaker: str | None = None,
        match_all: bool = False,
        review_required: bool = True,
        use_inaudible_opt: bool | None = None,
        apply_now: bool = False,
    ) -> list[EditDecision]:
        self._require_refine_clear()
        with self.ws.transaction():
            if not self.search(query, track_id=track_id, speaker=speaker):
                return []
            stage = self._staged(
                lambda p: cut_text_match(
                    p,
                    query,
                    track_id=track_id,
                    speaker=speaker,
                    match_all=match_all,
                    review_required=review_required,
                    use_inaudible_opt=use_inaudible_opt,
                    defaults=self.ws.effective_config(),
                ),
                apply_now,
            )
            return self._mutate_op("cut text match", self._binding(stage))

    def cut_utterance(
        self,
        utterance_index: int,
        *,
        review_required: bool = True,
        use_inaudible_opt: bool | None = None,
        apply_now: bool = False,
    ) -> list[EditDecision]:
        stage = self._staged(
            lambda p: cut_utterance(
                p,
                utterance_index,
                review_required=review_required,
                use_inaudible_opt=use_inaudible_opt,
                defaults=self.ws.effective_config(),
            ),
            apply_now,
        )
        return self._mutate_refined("cut utterance", stage)

    def cut_words(
        self,
        track_id: str,
        start_word_index: int,
        end_word_index: int,
        *,
        source_id: str | None = None,
        review_required: bool = True,
        use_inaudible_opt: bool | None = None,
        apply_now: bool = False,
    ) -> list[EditDecision]:
        stage = self._staged(
            lambda p: cut_words(
                p,
                track_id,
                start_word_index,
                end_word_index,
                source_id=source_id,
                review_required=review_required,
                use_inaudible_opt=use_inaudible_opt,
                defaults=self.ws.effective_config(),
            ),
            apply_now,
        )
        return self._mutate_refined("cut words", stage)

    def apply_plan(
        self,
        edits: list[dict[str, Any]],
        *,
        review_required: bool = True,
        use_inaudible_opt: bool | None = None,
        leave_held_pending: bool = False,
    ) -> list[EditDecision]:
        self._require_refine_clear()

        def mutate(p: EpisodeProject) -> list[EditDecision]:
            return apply_edit_plan(
                p,
                edits,
                review_required=review_required,
                use_inaudible_opt=use_inaudible_opt,
                leave_held_pending=leave_held_pending,
                defaults=self.ws.effective_config(),
            )

        return self._mutate_op("apply edit plan", self._binding(mutate))
