"""The gates approval runs, shared by ``approve`` and the preview that lists what it would do."""

from __future__ import annotations

from typing import TYPE_CHECKING

from podcast_mcp.config.defaults import unsure_word_confidence
from podcast_mcp.edits.decisions import AskedEdits, HeldEdit
from podcast_mcp.edits.pending_ops import is_pending_op
from podcast_mcp.edits.source_removals import ScopeChangedAtApproval
from podcast_mcp.edits.transcript_refine_status import TranscriptRefineRequiredError
from podcast_mcp.edits.unsure_words import hold_unsure_cuts
from podcast_mcp.models import EpisodeProject

if TYPE_CHECKING:
    from podcast_mcp.services.app import ProjectWorkspace


class ApprovalGatesMixin:
    """Approval gates mixed into ``EditService``."""

    ws: ProjectWorkspace

    if TYPE_CHECKING:

        def _require_refine_clear(self) -> None: ...

    def _check_edits(
        self,
        scratch: EpisodeProject,
        wanted: list[str],
        held: list[HeldEdit],
        asked: list[AskedEdits],
        *,
        skip_unsure: bool = False,
    ) -> bool:
        """``approve`` on a copy, through its gates in its order; True when it refuses the call."""
        from podcast_mcp.edits.cut_application import approve_edits as apply_on_copy

        if skip_unsure:
            line = unsure_word_confidence(self.ws.effective_config())
            wanted = hold_unsure_cuts(scratch, wanted, line, held)
            if not wanted:
                return False
        if self._all_unplayed(wanted, held):
            return False
        try:
            self._require_refine_for(scratch, wanted)
        except TranscriptRefineRequiredError as refused:
            held.extend(
                HeldEdit(e.id, self._edit_label(e.id), str(refused), refused.code)
                for e in scratch.edit_decisions
                if e.id in wanted
            )
            return True
        try:
            apply_on_copy(
                scratch, wanted, held_out=held, asked_out=asked, defaults=self.ws.effective_config()
            )
        except ScopeChangedAtApproval as refused:
            # A batch that is not partial still refuses whole on a hold;
            # for a listing, name each hold instead of failing.
            listed = {item.edit_id for item in held}
            held.extend(
                HeldEdit(
                    hold.edit_id,
                    refused.cuts.get(hold.edit_id) or self._edit_label(hold.edit_id),
                    refused.reason_for(hold),
                    hold.reason,
                )
                for hold in refused.held
                if hold.edit_id not in listed
            )
        return False

    def _require_refine_for(self, project: EpisodeProject, ids: list[str]) -> None:
        selected = [e for e in project.edit_decisions if e.id in ids]
        if not selected or any(e.exact_range is None and not is_pending_op(e) for e in selected):
            self._require_refine_clear()

    def _all_unplayed(self, ids: list[str], held_out: list[HeldEdit]) -> bool:
        """True (after listing them as held) when every selected proposal's audio is cut away."""
        from podcast_mcp.edits.decisions import unplayed_pending_ids
        from podcast_mcp.edits.source_removals import STALE_REASON

        project = self.ws.project
        selected = {e.id for e in project.edit_decisions if e.id in set(ids)}
        stale = set(unplayed_pending_ids(project, selected))
        if not selected or stale != selected:
            return False
        held_out.extend(
            HeldEdit(i, self._edit_label(i), STALE_REASON, "stale") for i in sorted(stale)
        )
        return True

    def _edit_label(self, edit_id: str) -> str:
        from podcast_mcp.edits.source_removals import cut_label

        edit = next((e for e in self.ws.project.edit_decisions if e.id == edit_id), None)
        return cut_label(self.ws.project, edit) if edit is not None else edit_id
