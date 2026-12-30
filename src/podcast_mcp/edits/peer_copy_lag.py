"""The copy lag between two dialogue mics, as the audibility verdicts measure it (#1052, #1073).

A remote participant's own track can trail their voice on an in-room mic. A rule that asks
whether a peer is speaking where a track sounds must read the peer that much later, or it
sees the peer's silence and misses the voice that is on the mic.
"""

from __future__ import annotations

import threading

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.audio_audit import build_reconciliation_caches
from podcast_mcp.engines.pcm_cache import TrackRmsCacheSet
from podcast_mcp.models import EpisodeProject


class PeerCopyLags:
    """``TrackRmsCacheSet.path_lag_sec`` over a project, decoded and measured on first use.

    Safe to share across the threads that gather candidates: the decode happens once.
    Holds ``project`` read-only without eagerly deep-copying it; callers must not mutate
    ``project`` while worker threads call :meth:`sec`, so worker builds pass
    ``private_copy=True`` without taking the project lock (#1471, #2364).
    """

    def __init__(self, project: EpisodeProject) -> None:
        self._project = project
        self._caches: TrackRmsCacheSet | None = None
        self._lags: dict[tuple[str, str], float] = {}
        self._lock = threading.Lock()

    def sec(self, source_track_id: str, bleed_track_id: str, *, defaults: EffectiveConfig) -> float:
        """How far ``source_track_id``'s own track trails its copy on ``bleed_track_id``'s mic."""
        key = (source_track_id, bleed_track_id)
        lag = self._lags.get(key)
        if lag is not None:
            return lag
        with self._lock:
            if (lag := self._lags.get(key)) is not None:
                return lag
            if self._caches is None:
                self._caches = build_reconciliation_caches(
                    self._project, private_copy=True, defaults=defaults
                )
            lag = self._caches.path_lag_sec(source_track_id, bleed_track_id)
            self._lags[key] = lag
            return lag
