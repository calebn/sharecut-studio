"""What holds a completed cut back before its copy is adopted."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from podcast_mcp.edits import cut_effects, cut_placement, cut_policy, cut_safety, verdict_cache
from podcast_mcp.edits.cut_speech import CutSpeechConfirmation, UnconfirmedCutSpeech
from podcast_mcp.engines.ffmpeg import LateMpegAudioError
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.editorial import ExactRangeTarget
from podcast_mcp.util.process import SubprocessError


@dataclass(frozen=True)
class CompletedHoldContext:
    """Optional scope, safety, and measurement inputs for ``_completed_holds``."""

    manual_ids: frozenset[str] = frozenset()
    pauses: Mapping[str, cut_safety.HeldPause | cut_placement.CutRejected | None] | None = None
    contributors_by_clip: Mapping[str, frozenset[str]] | None = None
    join: cut_policy.CutJoin | None = None
    observation: cut_safety.SourceCutObservations | None = None
    pads: Sequence[cut_effects.PadEffect] = ()
    peers: cut_safety.PeerObservations | None = None
    owned: bool = True
    exact_ranges: Mapping[str, ExactRangeTarget] | None = None
    mode: cut_policy.CutMode | None = None
    measured: cut_safety.MeasuredSources | None = None


_DEFAULT_HOLD_CONTEXT = CompletedHoldContext()


def _completed_holds(
    before: EpisodeProject,
    candidate: EpisodeProject,
    ids: frozenset[str],
    *,
    defaults: dict[str, Any],
    context: CompletedHoldContext = _DEFAULT_HOLD_CONTEXT,
) -> list[cut_placement.CutScopeHold]:
    manual_ids = context.manual_ids
    pads = context.pads
    mode = context.mode
    placement = [
        hold
        for edit_id in sorted(ids)
        if (
            hold := cut_safety.complete_effect_placement(
                before,
                candidate,
                edit_id,
                context.observation,
                pads,
                (context.exact_ranges or {}).get(edit_id),
            )
        )
        is not None
    ]
    if placement:
        placement = cut_safety.apply_safety_actions(
            before, placement, manual_ids=manual_ids, mode=mode
        )
        if placement:
            return placement
    if context.peers is not None:
        peer = cut_safety._peer_policy(
            context.peers, edit_id=next(iter(ids)), manual=ids <= manual_ids, owned=context.owned
        )
        edit = next((item for item in before.edit_decisions if item.id in ids), None)
        peer_mode = mode or (cut_policy.edit_time_behavior(edit) if edit is not None else "ripple")
        if isinstance(peer, CutSpeechConfirmation):
            policy = cut_policy.action_for_safety_observation("peer_speech", peer_mode)
            if policy.action == "review":
                raise UnconfirmedCutSpeech(peer)
        elif peer is not None:
            peer_holds = cut_safety.apply_safety_actions(
                before, [peer], manual_ids=manual_ids, mode=peer_mode
            )
            if peer_holds:
                return peer_holds
    if ids <= manual_ids:
        return []
    unavailable: dict[str, cut_safety.UnavailableAudioFinding] = {}
    try:
        effects = cut_effects.completed_audio_effects(
            before,
            candidate,
            ids,
            defaults=defaults,
            contributors_by_clip=context.contributors_by_clip,
            introduced_clips=frozenset(clip_id for pad in pads for clip_id in pad.clip_ids),
        )
    except cut_placement.DuplicateSourceOccurrence:
        return cut_safety.apply_safety_actions(
            before,
            [cut_placement.CutScopeHold(edit_id, (), "source_geometry") for edit_id in ids],
            manual_ids=manual_ids,
            mode=mode,
        )
    except LateMpegAudioError:
        verdict_cache.mark_unstable()
        effects = ()
        unavailable = dict.fromkeys(ids, "late_mpeg_audio")
    except (OSError, ValueError, SubprocessError):
        verdict_cache.mark_unstable()
        effects = ()
        unavailable = dict.fromkeys(ids, "audio_unavailable")
    return cut_safety.apply_safety_actions(
        before,
        cut_safety.complete_effect_acoustics(
            before,
            effects,
            defaults=defaults,
            manual_ids=manual_ids,
            pauses=context.pauses,
            join=context.join,
            unavailable=unavailable,
            measured=context.measured,
        ),
        manual_ids=manual_ids,
        mode=mode,
    )
