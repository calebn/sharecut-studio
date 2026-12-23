"""Read-only track topology report over every dialogue track pair (#5693).

Runs the level-based classifier in ``engines/track_topology.py`` on raw timeline audio,
so it needs no rendered stems and changes nothing. Clean mics and ordinary bleed are
listed in ``pairs`` only: de-bleed handles them on its own. A combined call recording
(one track carrying its peer's voice at full level) and a duplicate mixdown also become
``findings``, each with what the host can do about it and a short preview to listen to.
"""

from __future__ import annotations

import hashlib
from typing import Literal, NotRequired

import numpy as np
from typing_extensions import TypedDict

from podcast_mcp.engines.bleed_diagnose import DIAGNOSE_SAMPLE_RATE
from podcast_mcp.engines.level_profile import LevelProfile
from podcast_mcp.engines.topology_preview import (
    PreviewClip,
    PreviewVoice,
    pick_decision_preview,
    voice_masks,
)
from podcast_mcp.engines.track_topology import PairTopology, TopologyKind, classify_pair_topology
from podcast_mcp.engines.ungated_audio import raw_timeline_window
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.bleed_diagnose import (
    _resolve_pair_ids,
    _resolve_window_bounds,
    _track_level_profile,
)
from podcast_mcp.util.bounded_cache import BoundedCache

SCHEMA_VERSION: Literal["track_topology.v1"] = "track_topology.v1"
# Reading every pair of a long episode at once would hold the whole of each track in
# memory; the topology of a recording does not change halfway, so the first half hour
# answers it.
MAX_ANALYSIS_SEC = 1800.0

_PAIRS: BoundedCache[tuple[object, ...], tuple[PairTopology, PairTopology]] = BoundedCache(256)

FindingKind = Literal["combined_call_recording", "duplicate"]
ActionId = Literal["replace_with_solo_file", "extract_with_peer", "mute_one_copy"]


class PreviewClipWire(TypedDict):
    """A span of the finding's track to listen to, on the timeline."""

    voice: PreviewVoice
    start: float
    end: float


class TopologyPreviewWire(TypedDict):
    track_id: str
    clips: list[PreviewClipWire]


class PairTopologyWire(TypedDict):
    """How ``track_id`` relates to ``peer_id``."""

    track_id: str
    peer_id: str
    kind: TopologyKind
    lag_ms: float | None
    peer_level_db: float | None
    tracking_frac: float
    uncarried_frac: float
    peer_voice_sec: float
    preview: NotRequired[TopologyPreviewWire]


class TopologyActionWire(TypedDict):
    """One way to resolve a finding, and the tool that does it."""

    id: ActionId
    label: str
    recommended: bool
    tool: str
    note: str | None


class TopologyFindingWire(TypedDict):
    kind: FindingKind
    track_id: str
    peer_id: str
    message: str
    actions: list[TopologyActionWire]
    preview: TopologyPreviewWire


class TopologyWindowWire(TypedDict):
    clock: Literal["timeline"]
    start: float
    end: float
    truncated: bool


class TopologySummaryWire(TypedDict):
    pair_count: int
    finding_count: int


class TrackTopologyReport(TypedDict):
    """Top-level wire report returned by ``TrackTopologyService.report``."""

    schema: Literal["track_topology.v1"]
    window: TopologyWindowWire
    pairs: list[PairTopologyWire]
    findings: list[TopologyFindingWire]
    summary: TopologySummaryWire


def _round_opt(value: float | None, digits: int = 1) -> float | None:
    return None if value is None else round(value, digits)


def _pair_to_wire(pair: PairTopology) -> PairTopologyWire:
    return {
        "track_id": pair.track_id,
        "peer_id": pair.peer_id,
        "kind": pair.kind,
        "lag_ms": _round_opt(pair.lag_ms),
        "peer_level_db": _round_opt(pair.peer_level_db),
        "tracking_frac": round(pair.tracking_frac, 3),
        "uncarried_frac": round(pair.uncarried_frac, 3),
        "peer_voice_sec": round(pair.peer_voice_sec, 2),
    }


def _label(project: EpisodeProject, track_id: str) -> str:
    track = project.track_by_id(track_id)
    return track.label if track is not None and track.label else track_id


def _action(
    action_id: ActionId,
    label: str,
    tool: str,
    *,
    recommended: bool = False,
    note: str | None = None,
) -> TopologyActionWire:
    return {"id": action_id, "label": label, "recommended": recommended, "tool": tool, "note": note}


def _combined_finding(
    project: EpisodeProject, pair: PairTopology, preview: TopologyPreviewWire
) -> TopologyFindingWire:
    own, peer = _label(project, pair.track_id), _label(project, pair.peer_id)
    return {
        "kind": "combined_call_recording",
        "track_id": pair.track_id,
        "peer_id": pair.peer_id,
        "message": (
            f"“{own}” also carries {peer}'s voice at full level, like a combined call recording."
        ),
        "actions": [
            _action(
                "replace_with_solo_file",
                "Replace with solo file",
                "track_set_media_tool",
                recommended=True,
                note=f"Best quality, if you have a recording of only {own}'s mic.",
            ),
            _action(
                "extract_with_peer",
                f"Extract automatically using “{peer}”",
                "debleed_tracks_tool",
                note=f"Where both talk at once, some of {peer}'s voice can remain.",
            ),
        ],
        "preview": preview,
    }


def _duplicate_finding(
    project: EpisodeProject, pair: PairTopology, preview: TopologyPreviewWire
) -> TopologyFindingWire:
    own, peer = _label(project, pair.track_id), _label(project, pair.peer_id)
    return {
        "kind": "duplicate",
        "track_id": pair.track_id,
        "peer_id": pair.peer_id,
        "message": f"“{own}” and “{peer}” hold the same mix of both voices, like two copies of one recording.",
        "actions": [
            _action(
                "replace_with_solo_file",
                "Replace with solo files",
                "track_set_media_tool",
                recommended=True,
                note="Each person's own mic keeps the voices apart.",
            ),
            _action(
                "mute_one_copy",
                f"Mute “{peer}”",
                "track_set_mute_tool",
                note="Plays the episode from one copy, so neither voice doubles.",
            ),
        ],
        "preview": preview,
    }


def _preview(
    track_id: str,
    track: np.ndarray,
    peer: np.ndarray,
    profiles: tuple[LevelProfile, LevelProfile],
    lag_ms: float | None,
    offset_sec: float,
    *,
    duplicate: bool,
) -> TopologyPreviewWire:
    peer_on, own_on = voice_masks(
        track, peer, DIAGNOSE_SAMPLE_RATE, profiles[0], profiles[1], lag_ms=lag_ms
    )
    if duplicate:
        # Both copies carry both voices: any ten seconds of talking holds them.
        peer_on = own_on = peer_on | own_on
    clips: tuple[PreviewClip, ...] = pick_decision_preview(peer_on, own_on)
    return {
        "track_id": track_id,
        "clips": [
            {
                "voice": c.voice,
                "start": round(offset_sec + c.start, 3),
                "end": round(offset_sec + c.end, 3),
            }
            for c in clips
        ],
    }


def _empty_report(start: float | None, end: float | None) -> TrackTopologyReport:
    """Fewer than two dialogue tracks with audio: nothing to pair, nothing decoded."""
    win_start = max(0.0, float(start or 0.0))
    return {
        "schema": SCHEMA_VERSION,
        "window": {
            "clock": "timeline",
            "start": round(win_start, 3),
            "end": round(max(win_start, float(end if end is not None else win_start)), 3),
            "truncated": False,
        },
        "pairs": [],
        "findings": [],
        "summary": {"pair_count": 0, "finding_count": 0},
    }


class TrackTopologyService:
    """Classify how each dialogue track pair relates, over a workspace."""

    def __init__(self, ws: ProjectWorkspace) -> None:
        self._ws = ws

    def report(
        self, *, start: float | None = None, end: float | None = None
    ) -> TrackTopologyReport:
        """Classify every dialogue track pair across ``[start, end]`` of the timeline.

        One report runs at a time in this process, so callers queued behind one report mostly
        find its pairs already classified. Nothing under the lock may wait for a project's
        edits: the lock is shared by every project.
        """
        with _PAIRS.lock:
            return self._report(self._ws.project, start, end)

    def _report(
        self, project: EpisodeProject, start: float | None, end: float | None
    ) -> TrackTopologyReport:
        dialogue_ids, pair_ids = _resolve_pair_ids(project, None, None)
        if not pair_ids:
            return _empty_report(start, end)
        win_start, win_end = _resolve_window_bounds(project, dialogue_ids, start, end)
        truncated = end is None and win_end - win_start > MAX_ANALYSIS_SEC
        if truncated:
            win_end = win_start + MAX_ANALYSIS_SEC
        audio: dict[str, np.ndarray] = {}
        profiles: dict[str, LevelProfile] = {}
        for tid in dialogue_ids:
            audio[tid] = np.asarray(
                raw_timeline_window(
                    project,
                    tid,
                    win_start,
                    win_end,
                    sample_rate=DIAGNOSE_SAMPLE_RATE,
                    prefer_debleed=True,
                ),
                dtype=np.float32,
            )
            profiles[tid] = _track_level_profile(project, tid, audio[tid], DIAGNOSE_SAMPLE_RATE)

        heard = {
            tid: (tid, profiles[tid], hashlib.blake2b(audio[tid]).digest()) for tid in dialogue_ids
        }
        pairs: list[PairTopologyWire] = []
        findings: list[TopologyFindingWire] = []
        for a, b in pair_ids:
            if a > b:
                continue
            key = (heard[a], heard[b])
            known = _PAIRS.get(key)
            if known is None:
                known = classify_pair_topology(
                    audio[a],
                    audio[b],
                    DIAGNOSE_SAMPLE_RATE,
                    profiles[a],
                    profiles[b],
                    track_id=a,
                    peer_id=b,
                )
                _PAIRS.put(key, known)
            fwd, rev = known
            for own in (fwd, rev):
                wire = _pair_to_wire(own)
                is_strong_bleed = (
                    own.kind == "bleed"
                    and own.peer_level_db is not None
                    and own.peer_level_db >= -15.0
                )
                if (
                    own.kind == "contains_peer"
                    or (own is fwd and own.kind == "duplicate")
                    or is_strong_bleed
                ):
                    tid, pid = own.track_id, own.peer_id
                    preview = _preview(
                        tid,
                        audio[tid],
                        audio[pid],
                        (profiles[tid], profiles[pid]),
                        own.lag_ms,
                        win_start,
                        duplicate=own.kind == "duplicate",
                    )
                    if is_strong_bleed:
                        wire["preview"] = preview
                    else:
                        build = (
                            _combined_finding if own.kind == "contains_peer" else _duplicate_finding
                        )
                        findings.append(build(project, own, preview))
                pairs.append(wire)
        return {
            "schema": SCHEMA_VERSION,
            "window": {
                "clock": "timeline",
                "start": round(win_start, 3),
                "end": round(win_end, 3),
                "truncated": truncated,
            },
            "pairs": pairs,
            "findings": findings,
            "summary": {"pair_count": len(pairs) // 2, "finding_count": len(findings)},
        }
