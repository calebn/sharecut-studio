"""Sparse-speaker (< 1% talking) voice-offset elevation for word audibility (#5629).

``LevelProfile.loud_db`` is the 99th percentile of live 10 ms frames. When a speaker talks
for less than 1% of the live audio over steady room tone or dense peer bleed, ``loud_db``
locks onto the room/bleed instead of their voice. Elevating their offset to the 90th
percentile (matching ``LevelProfile.speech_db``) of their own-dominant spoken words above
``loud_db + VOICE_FLOOR_OVER_ROOM_DB`` restores the common voice scale—only after
confirming both frame-level and word-level sparsity so a normal speaker with an isolated
loud exclamation never shifts their voice offset.
"""

from __future__ import annotations

import math

import numpy as np

from podcast_mcp.engines.lane_words import LaneTranscript, lanes_transcripts, word_timeline_window
from podcast_mcp.engines.level_profile import LOUD_OVER_SPEECH_DB, VOICE_FLOOR_OVER_ROOM_DB
from podcast_mcp.engines.pcm_cache import TrackRmsCache, TrackRmsCacheSet
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, frame_rms_db

_MIN_WORD_RMS_DUR_SEC = 0.005
# 100 ms non-overlapping frames smooth sub-frame room lag (~3 ms) at burst edges.
_SPARSE_FRAME_SEC = 0.10
# Matches ``LevelProfile.loud_db`` being p99 of live frames: a speaker with >= 1% own-dominant
# speech already anchors ``loud_db`` on their own voice.
_SPARSE_MAX_LIVE_FRACTION = 0.01
# Margin on the initial voice scale above any leak source to count a frame or word as the
# track's own voice rather than a bleed copy (whose ratio sits near 0 dB).
_SPARSE_OWN_DOMINANCE_DB = 1.5
# Match ``LevelProfile._SPEECH_PERCENTILE`` (90th percentile) so elevated sparse tracks
# sit on the same full-voice reference scale as normal speakers' ``speech_db``.
_SPARSE_SPEECH_PERCENTILE = 90.0


def _track_frame_levels(
    caches: TrackRmsCacheSet,
    frame_cache: dict[str, np.ndarray],
    track_id: str,
) -> np.ndarray | None:
    if track_id not in frame_cache:
        cache = caches.get(track_id)
        if cache is None:
            return None
        frame = max(1, round(cache.sample_rate * _SPARSE_FRAME_SEC))
        frame_cache[track_id] = frame_rms_db(
            cache.samples, frame, frame, floor_db=DIGITAL_SILENCE_DB
        )
    return frame_cache[track_id]


def _normal_own_dominant_frame_stats(
    tid: str,
    cache: TrackRmsCache,
    caches: TrackRmsCacheSet,
    offsets: dict[str, float],
    frame_cache: dict[str, np.ndarray],
    *,
    base: float,
    cutoff: float,
) -> tuple[int, int]:
    """Return ``(own_dominant_normal_frames, live_frames)`` on the 100 ms grid."""
    lv = _track_frame_levels(caches, frame_cache, tid)
    if lv is None or lv.size == 0:
        return 0, 0
    n_live = int(np.count_nonzero(lv > DIGITAL_SILENCE_DB))
    if n_live == 0:
        return 0, 0
    body_floor = max(cache.profile.voice_floor_db, base - 2.0 * LOUD_OVER_SPEECH_DB)
    own_dom = (lv >= body_floor) & (lv <= cutoff)
    own_v = lv - base
    for src, path in caches.leak_paths(tid).items():
        src_cache = caches.get(src)
        slv = _track_frame_levels(caches, frame_cache, src)
        if src_cache is None or slv is None:
            continue
        shift = round(
            (path.lag_sec + cache.timeline_offset_sec - src_cache.timeline_offset_sec)
            / _SPARSE_FRAME_SEC
        )
        peer_v = np.full(lv.size, -math.inf, dtype=np.float64)
        src_offset = offsets.get(src, src_cache.profile.live_reference_db)
        # Neighbor-max (+/- 1 frame) absorbs sub-frame acoustic room lag at burst edges.
        for delta in (-1, 0, 1):
            s = shift + delta
            lo = max(0, -s)
            hi = min(lv.size, slv.size - s)
            if hi > lo:
                np.maximum(
                    peer_v[lo:hi],
                    slv[lo + s : hi + s] - src_offset,
                    out=peer_v[lo:hi],
                )
        own_dom &= (own_v - peer_v) > _SPARSE_OWN_DOMINANCE_DB
    return int(np.count_nonzero(own_dom)), n_live


def elevate_sparse_voice_offsets(
    project: EpisodeProject,
    st: SessionTimeline,
    track_ids: list[str],
    caches: TrackRmsCacheSet,
    offsets: dict[str, float],
    max_word_sec: float,
) -> dict[str, float]:
    """Lift a genuinely sparse (< 1% talking) track's offset when its own words clear ``loud_db``."""
    elevated = dict(offsets)
    lanes_by_tid: dict[str, list[LaneTranscript]] = {}
    for lane in lanes_transcripts(project, track_ids):
        lanes_by_tid.setdefault(lane.track_id, []).append(lane)
    frame_cache: dict[str, np.ndarray] = {}

    # Two passes let an upstream sparse source (no leak paths) elevate before a downstream
    # sparse mic compares its words against that source's voice-scale level.
    remaining = list(lanes_by_tid)
    for _ in range(2):
        next_remaining: list[str] = []
        changed = False
        for tid in remaining:
            cache = caches.get(tid)
            if cache is None or not cache.profile.live:
                continue
            base = elevated.get(tid, cache.profile.live_reference_db)
            cutoff = cache.profile.loud_db + VOICE_FLOOR_OVER_ROOM_DB
            measured: list[tuple[tuple[float, float], float, float]] = []
            has_high = False
            for lane in lanes_by_tid[tid]:
                for w in lane.transcript.words:
                    dur = w.end - w.start
                    if not (_MIN_WORD_RMS_DUR_SEC < dur <= max_word_sec):
                        continue
                    span = word_timeline_window(st, lane, w.start, w.end)
                    if span is None:
                        continue
                    rms = cache.rms_db(*span)
                    if rms is None:
                        continue
                    measured.append((span, dur, rms))
                    if rms > cutoff:
                        has_high = True
            if not has_high:
                continue

            n_band, n_live = _normal_own_dominant_frame_stats(
                tid,
                cache,
                caches,
                elevated,
                frame_cache,
                base=base,
                cutoff=cutoff,
            )
            if n_live == 0 or n_band >= _SPARSE_MAX_LIVE_FRACTION * n_live:
                next_remaining.append(tid)
                continue

            leaks = caches.leak_paths(tid)
            high_own_rms: list[float] = []
            high_own_dur = 0.0
            low_own_dur = 0.0
            for span, dur, rms in measured:
                own_word_v = rms - base
                max_leak_v = -math.inf
                for src, path in leaks.items():
                    src_cache = caches.get(src)
                    if src_cache is None:
                        continue
                    src_rms = src_cache.rms_db(span[0] + path.lag_sec, span[1] + path.lag_sec)
                    if src_rms is not None:
                        src_offset = elevated.get(src, src_cache.profile.live_reference_db)
                        max_leak_v = max(max_leak_v, src_rms - src_offset)
                if own_word_v - max_leak_v <= _SPARSE_OWN_DOMINANCE_DB:
                    continue
                if rms > cutoff:
                    high_own_rms.append(rms)
                    high_own_dur += dur
                else:
                    low_own_dur += dur

            live_sec = n_live * _SPARSE_FRAME_SEC
            if (
                high_own_rms
                and low_own_dur < _SPARSE_MAX_LIVE_FRACTION * live_sec
                and low_own_dur < high_own_dur
                and n_band * _SPARSE_FRAME_SEC < high_own_dur
            ):
                new_offset = max(
                    base, float(np.percentile(high_own_rms, _SPARSE_SPEECH_PERCENTILE))
                )
                if new_offset > base:
                    elevated[tid] = new_offset
                    changed = True
            else:
                next_remaining.append(tid)
        if not changed or not next_remaining:
            break
        remaining = next_remaining
    return elevated
