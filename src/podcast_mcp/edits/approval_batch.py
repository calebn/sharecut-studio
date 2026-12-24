from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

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
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.models import EditDecision, EpisodeProject, SplitClipPair

_EDGE_SEC = 1e-6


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


def as_moved(project: EpisodeProject, edits: Iterable[EditDecision]) -> dict[str, EditDecision]:
    """``edits`` by id as they wait now: a cut moves them with the audio, into new decisions."""
    now = {e.id: e for e in project.edit_decisions}
    return {e.id: now[e.id] for e in edits}


def apply_splits(
    project: EpisodeProject, splits: Sequence[EditDecision], *, defaults: EffectiveConfig
) -> set[str]:
    applied_ids: set[str] = set()
    for edit in sorted(splits, key=lambda e: e.start, reverse=True):
        tids = [t for t in (edit.track_ids or ([edit.track_id] if edit.track_id else [])) if t]
        split_pairs: list[SplitClipPair] = []
        at = float(edit.start)
        lanes = {tid: clips_for_track(project, tid) for tid in tids}
        open_tids = [
            tid
            for tid, clips in lanes.items()
            if any(c.timeline_start + _EDGE_SEC < at < c.timeline_end - _EDGE_SEC for c in clips)
        ]
        on_an_edge = any(
            abs(edge - at) <= _EDGE_SEC
            for clips in lanes.values()
            for c in clips
            for edge in (c.timeline_start, c.timeline_end)
        )
        # A cut took the split's own spot: the seam it left is the split that was asked for.
        split_report: Mapping[str, Any] = {"affected_tracks": tids}
        if open_tids or not on_an_edge:
            split_report = split_clips_at(
                project,
                at,
                open_tids or tids,
                record_log=False,
                defaults=defaults,
                pairs_out=split_pairs,
            )
        archive_split_decision(project, edit, split_report, split_pairs)
        applied_ids.add(edit.id)
    return applied_ids
