from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.cut_placement import CutScopeHold
from podcast_mcp.edits.cut_speech import (
    CutSpeechConfirmation,
    UnconfirmedCutSpeech,
    confirmation_for,
    merge_cut_speech,
)
from podcast_mcp.edits.decisions import AskedEdits, HeldEdit
from podcast_mcp.edits.source_removals import ScopeChangedAtApproval, speakers_by_track
from podcast_mcp.edits.split_restorer import archive_split_decision
from podcast_mcp.edits.timeline_ops import split_clips_at
from podcast_mcp.models import EditDecision, EpisodeProject, SplitClipPair


@dataclass
class LeftWaiting:
    held: list[CutScopeHold] = field(default_factory=list)
    asked: list[CutSpeechConfirmation] = field(default_factory=list)
    asked_ids: list[str] = field(default_factory=list)
    demoted: list[str] = field(default_factory=list)

    def pending_ids(self) -> tuple[str, ...]:
        return (*self.asked_ids, *(h.edit_id for h in self.held))


def report_waiting(
    project: EpisodeProject,
    waiting: LeftWaiting,
    *,
    leaned_on: bool,
    labels: Mapping[str, str],
    fades: Mapping[str, float],
    held_out: list[HeldEdit] | None,
    asked_out: list[AskedEdits] | None,
) -> None:
    if waiting.asked:
        confirmation = confirmation_for(merge_cut_speech([a.speech for a in waiting.asked]))
        if asked_out is None or held_out is None or leaned_on:
            raise UnconfirmedCutSpeech(confirmation)
        asked_out.append(AskedEdits(tuple(waiting.asked_ids), confirmation))
    if held_out is not None and waiting.demoted and not leaned_on:
        held_out.extend(
            HeldEdit(
                edit_id,
                labels.get(edit_id, ""),
                "it sits right beside a held cut, so it waits with it",
                "waits_with_held",
            )
            for edit_id in waiting.demoted
        )
    held = waiting.held
    if held:
        error = ScopeChangedAtApproval(
            held,
            speakers_by_track(project),
            {h.edit_id: labels[h.edit_id] for h in held if h.edit_id in labels},
            {h.edit_id: fades[h.edit_id] for h in held if h.edit_id in fades},
        )
        if held_out is None or leaned_on:
            raise error
        held_out.extend(
            HeldEdit(h.edit_id, labels.get(h.edit_id, ""), error.reason_for(h), h.reason)
            for h in held
        )


def apply_splits(
    project: EpisodeProject, splits: Sequence[EditDecision], *, defaults: EffectiveConfig
) -> set[str]:
    applied_ids: set[str] = set()
    for edit in sorted(splits, key=lambda e: e.start, reverse=True):
        tids = [t for t in (edit.track_ids or ([edit.track_id] if edit.track_id else [])) if t]
        split_pairs: list[SplitClipPair] = []
        split_report = split_clips_at(
            project,
            float(edit.start),
            tids,
            record_log=False,
            defaults=defaults,
            pairs_out=split_pairs,
        )
        archive_split_decision(project, edit, split_report, split_pairs)
        applied_ids.add(edit.id)
    return applied_ids
