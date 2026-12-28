"""Typed audition hypotheses: the catalog, row builders and suggested listens."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.edits.tighten_reasons import is_acoustic_filler_reason
from podcast_mcp.engines.audio_audit import clipping_indicated

_GLOBAL_HYPOTHESIS_CODES = frozenset(
    {
        "stale_render",
        "stale_reconciliation",
        "uneven_transcript_density",
        "edits_in_window",
    }
)


HYPOTHESIS_CATALOG: dict[str, dict[str, Any]] = {
    "stale_render": {
        "severity": "warn",
        "confidence": "measured",
        "autonomy": "auto_ok",
        "skill": None,
        "tools": ["render_preview"],
        "meaning": (
            "Stems and/or premix are stale relative to the current timeline; "
            "play may not match these captions."
        ),
    },
    "stale_reconciliation": {
        "severity": "warn",
        "confidence": "measured",
        "autonomy": "auto_ok",
        "skill": "podcast-transcript-reconcile",
        "tools": ["reconcile_transcript_tool"],
        "meaning": "Transcript reconciliation is stale versus current audio state.",
    },
    "edits_in_window": {
        "severity": "info",
        "confidence": "measured",
        "autonomy": "needs_approval",
        "skill": "podcast-edit-natural-language",
        "tools": ["play_pending_preview_tool"],
        "meaning": "Pending or applied edits overlap this window.",
    },
    "acoustic_gap_filler": {
        "severity": "info",
        "confidence": "heuristic",
        "autonomy": "needs_approval",
        "skill": "podcast-tighten-dialogue",
        "tools": ["play_pending_preview_tool"],
        "meaning": "A local DSP candidate found voiced audio inside an ASR gap; review before cutting.",
    },
    "suppressed_only_track": {
        "severity": "info",
        "confidence": "measured",
        "autonomy": "needs_approval",
        "skill": "podcast-mute-bleed",
        "tools": ["debleed_tracks_tool", "diagnose_bleed_tool"],
        "meaning": "This track's words in the window are all suppressed (bleed smell).",
    },
    "clip_skew": {
        "severity": "warn",
        "confidence": "measured",
        "autonomy": "needs_approval",
        "skill": None,
        "tools": ["trim_clip_edge_tool"],
        "meaning": (
            "Dialogue tracks have drifted apart relative to their alignment: a single-track "
            "ripple (a trim or cut on one track only) moved that track's later clips."
        ),
    },
    "muted_track_speaking": {
        "severity": "warn",
        "confidence": "measured",
        "autonomy": "present_only",
        "skill": None,
        "tools": [],
        "meaning": "Track is muted but has caption words in this window; confirm intent.",
    },
    "uneven_transcript_density": {
        "severity": "info",
        "confidence": "heuristic",
        "autonomy": "present_only",
        "skill": None,
        "tools": [],
        "meaning": (
            "One track has a full line while another has only fragments "
            "in this window (bleed or desync smell)."
        ),
    },
    "hum_in_window": {
        "severity": "warn",
        "confidence": "measured",
        "autonomy": "needs_approval",
        "skill": "podcast-audio-cleanup",
        "tools": ["audio_diagnostics_tool"],
        "meaning": "Mains hum detected in this window on the named track.",
    },
    "clipping_in_window": {
        "severity": "warn",
        "confidence": "measured",
        "autonomy": "needs_approval",
        "skill": "podcast-audio-cleanup",
        "tools": ["audio_diagnostics_tool"],
        "meaning": "Clipping indicators (peak/flat-factor) in this window on the named track.",
    },
    "dsp_unavailable": {
        "severity": "info",
        "confidence": "measured",
        "autonomy": "present_only",
        "skill": None,
        "tools": ["audio_diagnostics_tool"],
        "meaning": "Windowed astats/hum could not run for this span; do not treat the window as clean.",
    },
    "speech_crosses_cut": {
        "severity": "warn",
        "confidence": "measured",
        "autonomy": "needs_approval",
        "skill": "podcast-inaudible-cuts",
        "tools": ["trim_clip_edge_tool", "suggest_handoff_cut_tool", "play_audio_tool"],
        "meaning": (
            "Voiced speech runs through a clip edge at this join: the cut removed the start "
            "(clipped onset) or the end (clipped tail) of a phrase."
        ),
    },
    "retained_bleed_misalignment": {
        "severity": "warn",
        "confidence": "measured",
        "autonomy": "needs_approval",
        "skill": "podcast-mute-bleed",
        "tools": [
            "play_compose_tool",
            "diagnose_bleed_tool",
            "debleed_tracks_tool",
        ],
        "meaning": (
            "A local delayed copy remains audible. Diagnose before-vs-after bleed and "
            "run pre-compression de-bleed on the aligned dialogue tracks."
        ),
    },
    "echo_risk": {
        "severity": "warn",
        "confidence": "measured",
        "autonomy": "needs_approval",
        "skill": "podcast-mute-bleed",
        "tools": ["play_compose_tool", "debleed_tracks_tool", "diagnose_bleed_tool"],
        "meaning": (
            "One dialogue mic carries a delayed, attenuated copy of another speaker "
            "(same-room bleed): the mix doubles that voice."
        ),
    },
}


MAX_SUGGESTED_LISTEN = 4


ECHO_LISTEN_PAD_SEC = 1.5


def _clock_window(start: float, end: float) -> dict[str, Any]:
    return {"clock": "timeline", "unit": "sec", "start": start, "end": end}


def _hypothesis(
    code: str,
    *,
    tracks: list[str],
    window: dict[str, Any],
    evidence: dict[str, Any],
    meaning: str | None = None,
) -> dict[str, Any]:
    spec = HYPOTHESIS_CATALOG[code]
    return {
        "code": code,
        "severity": spec["severity"],
        "confidence": spec["confidence"],
        "tracks": list(tracks),
        "window": dict(window),
        "evidence": evidence,
        "meaning": meaning or spec["meaning"],
        "next": {
            "listen": None,
            "tools": list(spec.get("tools") or []),
            "fix": {"skill": spec.get("skill"), "autonomy": spec["autonomy"]},
        },
    }


def _clip_skew_hypothesis(
    skew: Mapping[str, Any], window: dict[str, Any], skew_warn_sec: float
) -> dict[str, Any]:
    skewed_pairs = [p for p in skew["pairs"] if p["skewed"]]
    return _hypothesis(
        "clip_skew",
        tracks=sorted({t for p in skewed_pairs for t in (p["track_a"], p["track_b"])}),
        window=window,
        evidence={"pairs": skewed_pairs, "threshold_sec": skew_warn_sec},
        meaning="clip_skew: " + "; ".join(skew["warnings"]),
    )


def _build_hypotheses(
    *,
    window: dict[str, Any],
    tracks_out: list[dict[str, Any]],
    render_status: dict[str, Any],
    edits: dict[str, Any],
    track_ids: list[str],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if render_status.get("needs_rerender"):
        out.append(
            _hypothesis(
                "stale_render",
                tracks=list(track_ids),
                window=window,
                evidence={
                    "premix_exists": render_status.get("premix_exists"),
                    "needs_rerender": True,
                },
            )
        )
    if render_status.get("reconciliation_stale"):
        out.append(
            _hypothesis(
                "stale_reconciliation",
                tracks=list(track_ids),
                window=window,
                evidence={"reconciliation_stale": True},
            )
        )
    pending = edits.get("pending") or []
    applied = edits.get("applied") or []
    if pending or applied:
        out.append(
            _hypothesis(
                "edits_in_window",
                tracks=sorted(
                    {
                        *(e.get("track_id") for e in pending if e.get("track_id")),
                        *(tid for e in applied for tid in (e.get("track_ids") or [])),
                    }
                )
                or list(track_ids),
                window=window,
                evidence={"pending": len(pending), "applied": len(applied)},
                meaning=(
                    f"edits_in_window: {len(pending)} pending, "
                    f"{len(applied)} applied overlapping this span"
                ),
            )
        )
        for e in pending:
            if not is_acoustic_filler_reason(e.get("reason")):
                continue
            # The edit's own span (not the whole audition window) so the reviewer
            # can seek straight to the candidate.
            span_keys = ("timeline_start", "timeline_end", "source_start", "source_end")
            out.append(
                _hypothesis(
                    "acoustic_gap_filler",
                    tracks=[e["track_id"]] if e.get("track_id") else list(track_ids),
                    window=window,
                    evidence={
                        "edit_id": e.get("id"),
                        "reason": e.get("reason"),
                        **{key: e[key] for key in span_keys if e.get(key) is not None},
                    },
                )
            )
    for t in tracks_out:
        if t.get("suppressed_only"):
            out.append(
                _hypothesis(
                    "suppressed_only_track",
                    tracks=[t["track_id"]],
                    window=window,
                    evidence={"suppressed_only": True},
                )
            )
        if t.get("muted") and (t.get("text") or "").strip():
            out.append(
                _hypothesis(
                    "muted_track_speaking",
                    tracks=[t["track_id"]],
                    window=window,
                    evidence={"muted": True, "word_count": t.get("word_count")},
                )
            )
    dense = [t for t in tracks_out if t["word_count"] >= 8]
    sparse = [t for t in tracks_out if 0 < t["word_count"] <= 3]
    if dense and sparse:
        out.append(
            _hypothesis(
                "uneven_transcript_density",
                tracks=[t["track_id"] for t in dense + sparse],
                window=window,
                evidence={
                    "dense": [t["track_id"] for t in dense],
                    "sparse": [t["track_id"] for t in sparse],
                },
            )
        )
    return out


def _visual_hypotheses(
    window: dict[str, Any],
    visuals: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for vis in visuals:
        tid = vis.get("track_id")
        if not tid:
            continue
        if vis.get("dsp_unavailable") or vis.get("error"):
            reason = vis.get("reason") or vis.get("error") or "dsp_failed"
            out.append(
                _hypothesis(
                    "dsp_unavailable",
                    tracks=[tid],
                    window=window,
                    evidence={"reason": str(reason)[:200]},
                )
            )
            continue
        hum = vis.get("hum") or {}
        if hum.get("hum_detected"):
            out.append(
                _hypothesis(
                    "hum_in_window",
                    tracks=[tid],
                    window=window,
                    evidence={
                        "hum_detected": True,
                        "dominant_frequency": hum.get("dominant_frequency"),
                        "energy_ratios": hum.get("energy_ratios"),
                    },
                )
            )
        astats = vis.get("astats") or {}
        if clipping_indicated(astats):
            out.append(
                _hypothesis(
                    "clipping_in_window",
                    tracks=[tid],
                    window=window,
                    evidence={
                        "peak_level_db": astats.get("peak_level_db"),
                        "flat_factor": astats.get("flat_factor"),
                        "peak_count": astats.get("peak_count"),
                    },
                )
            )
    return out


def _build_suggested_listen(
    hypotheses: list[dict[str, Any]],
    window: dict[str, Any],
    dialogue_ids: list[str],
) -> list[dict[str, Any]]:
    start, end = float(window["start"]), float(window["end"])
    entries: list[dict[str, Any]] = [
        {
            "id": "sl-1",
            "why": "Hear what the listener hears in this window",
            "source": "premix",
            "start": start,
            "end": end,
            "clock": "timeline",
        }
    ]
    track_specific = [h for h in hypotheses if h["code"] not in _GLOBAL_HYPOTHESIS_CODES]
    compose_ids: list[str] = []
    seen_compose: set[str] = set()
    for h in track_specific:
        for tid in h.get("tracks") or []:
            if tid in dialogue_ids and tid not in seen_compose:
                seen_compose.add(tid)
                compose_ids.append(tid)
    if len(compose_ids) >= 2 and len(entries) < MAX_SUGGESTED_LISTEN:
        entries.append(
            {
                "id": f"sl-{len(entries) + 1}",
                "why": "Hear the named tracks together without the rest of the premix",
                "track_ids": compose_ids,
                "tier": "processed",
                "start": start,
                "end": end,
                "clock": "timeline",
            }
        )
    for h in track_specific:
        examples = (h.get("evidence") or {}).get("examples") or []
        if h["code"] != "echo_risk" or not examples or len(entries) >= MAX_SUGGESTED_LISTEN:
            continue
        source, bleed = h["tracks"]
        entries.append(
            {
                "id": f"sl-{len(entries) + 1}",
                "why": f"Hear {source} doubled in {bleed} at the strongest example",
                "track_ids": [source, bleed],
                "pair": [source, bleed],
                "tier": "processed",
                "start": max(0.0, float(examples[0]) - ECHO_LISTEN_PAD_SEC),
                "end": float(examples[0]) + ECHO_LISTEN_PAD_SEC,
                "clock": "timeline",
            }
        )
    warn_tracks: list[str] = []
    seen_warn: set[str] = set()
    for h in track_specific:
        if h.get("severity") not in ("warn", "error"):
            continue
        for tid in h.get("tracks") or []:
            if tid in dialogue_ids and tid not in seen_warn:
                seen_warn.add(tid)
                warn_tracks.append(tid)
    for tid in warn_tracks:
        if len(entries) >= MAX_SUGGESTED_LISTEN:
            break
        entries.append(
            {
                "id": f"sl-{len(entries) + 1}",
                "why": f"Isolate {tid} with FX+edits",
                "source": f"processed:{tid}",
                "start": start,
                "end": end,
                "clock": "timeline",
            }
        )
    return entries


def _attach_listen_refs(
    hypotheses: list[dict[str, Any]],
    suggested: list[dict[str, Any]],
) -> None:
    premix_id = next((s["id"] for s in suggested if s.get("source") == "premix"), None)
    compose_id = next((s["id"] for s in suggested if s.get("track_ids")), None)
    isolate_by_track = {
        s["source"].split(":", 1)[1]: s["id"]
        for s in suggested
        if isinstance(s.get("source"), str) and s["source"].startswith("processed:")
    }
    pair_listen = {tuple(s["pair"]): s["id"] for s in suggested if s.get("pair")}
    for h in hypotheses:
        tracks = h.get("tracks") or []
        listen = premix_id
        if tuple(tracks) in pair_listen:
            listen = pair_listen[tuple(tracks)]
        elif len(tracks) == 1 and tracks[0] in isolate_by_track:
            listen = isolate_by_track[tracks[0]]
        elif len(tracks) >= 2 and compose_id:
            listen = compose_id
        h["next"]["listen"] = listen


def _warning_line(hypothesis: dict[str, Any]) -> str:
    code = hypothesis["code"]
    meaning = hypothesis.get("meaning") or ""
    if meaning.startswith(f"{code}:"):
        return meaning
    return f"{code}: {meaning}"
