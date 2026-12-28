from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.mute_regions import (
    mute_regions_payload,
    nonlinear_fade_curves_payload,
)
from podcast_mcp.engines.play_audit import dialogue_render_hashes, envelope_audio_payload
from podcast_mcp.models import Clip, EpisodeProject, FadeCurve
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.tracks import dialogue_track_ids

_DEFAULT_CLIP_FINGERPRINT_JSON = '{"fade_in_ms":0,"fade_out_ms":0,"mute_regions":[]}'


def _clip_fingerprint_json(clip: Clip) -> str:
    if (
        not clip.mute_regions
        and not clip.gain_db
        and clip.fade_in_curve is FadeCurve.LINEAR
        and clip.fade_out_curve is FadeCurve.LINEAR
        and type(clip.fade_in_ms) is int
        and type(clip.fade_out_ms) is int
    ):
        if clip.fade_in_ms == 0 and clip.fade_out_ms == 0:
            return _DEFAULT_CLIP_FINGERPRINT_JSON
        return (
            f'{{"fade_in_ms":{clip.fade_in_ms},"fade_out_ms":{clip.fade_out_ms},"mute_regions":[]}}'
        )
    payload: dict[str, Any] = {
        "fade_in_ms": clip.fade_in_ms,
        "fade_out_ms": clip.fade_out_ms,
        "mute_regions": mute_regions_payload(clip.mute_regions),
    }
    if clip.gain_db:
        payload["gain_db"] = clip.gain_db
    if curves := nonlinear_fade_curves_payload(clip):
        payload.update(curves)
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def audio_state_fingerprint(
    project: EpisodeProject,
    render_hashes: Mapping[str, str] | None = None,
    *,
    defaults: EffectiveConfig,
) -> str:
    """Hash of the audio state reconciliation measures: dialogue tracks only.

    ``render_hashes`` is this project's ``dialogue_render_hashes`` when the caller already
    has it; passing it skips hashing every dialogue track a second time. It must be
    computed from this same state: the track set always comes from the project, so a
    map missing a dialogue track raises ``KeyError``, but a stale hash value would go
    unnoticed.
    """
    hashes = (
        dialogue_render_hashes(project, defaults=defaults)
        if render_hashes is None
        else render_hashes
    )
    parts: list[str] = []
    dialogue = sorted(dialogue_track_ids(project))
    dialogue_set = set(dialogue)
    clips_by_track: dict[str, list[Clip]] = {}
    for clip in project.clips:
        if clip.track_id in dialogue_set:
            clips_by_track.setdefault(clip.track_id, []).append(clip)
    for tid in dialogue:
        parts.append(hashes[tid])
        if project.track_by_id(tid):
            for clip in sorted(clips_by_track.get(tid, ()), key=lambda c: c.id):
                parts.append(_clip_fingerprint_json(clip))
    envelopes = (e for e in project.automation_envelopes if e.track_id in dialogue_set)
    for env in sorted(envelopes, key=lambda e: e.track_id):
        parts.append(json.dumps(envelope_audio_payload(env), sort_keys=True, separators=(",", ":")))
    raw = "|".join(parts)
    return short_digest(raw)


def reconciliation_is_stale(
    project: EpisodeProject, fingerprint: str | None = None, *, defaults: EffectiveConfig
) -> bool:
    """``fingerprint`` is this state's ``audio_state_fingerprint`` when the caller has it."""
    stored = project.last_reconciliation_hash
    if project.reconciliation_stale or stored is None:
        return True
    fp = audio_state_fingerprint(project, defaults=defaults) if fingerprint is None else fingerprint
    return fp != stored


def reconciliation_status(
    project: EpisodeProject,
    render_hashes: Mapping[str, str] | None = None,
    *,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    fp = audio_state_fingerprint(project, render_hashes, defaults=defaults)
    stale = reconciliation_is_stale(project, fp, defaults=defaults)
    return {
        "stale": stale,
        "fingerprint": fp,
        "last_reconciliation_hash": project.last_reconciliation_hash,
        "reconciliation_stale_flag": project.reconciliation_stale,
    }


def mark_reconciliation_stale(project: EpisodeProject) -> None:
    project.reconciliation_stale = True


def mark_reconciliation_fresh(project: EpisodeProject, *, defaults: EffectiveConfig) -> None:
    project.last_reconciliation_hash = audio_state_fingerprint(project, defaults=defaults)
    project.reconciliation_stale = False
