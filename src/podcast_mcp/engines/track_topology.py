"""Which of four topologies a pair of tracks is (#5693).

Remote and mixed imports reach the pipeline looking alike, but need different handling:

* ``independent``: no steady copy of the peer found (isolated mics, or bleed too faint or
  smeared to follow); the de-bleed stages still run their own detection.
* ``bleed``: one mic picks up the other speaker well under its own voice; the de-bleed
  stages remove it automatically.
* ``contains_peer``: one track carries the other speaker about as loud as its own voice,
  as a combined call recording (Zoom's mixed audio) does beside a clean local mic. That
  is not bleed: the host should swap in the solo file or extract with the peer track.
* ``duplicate``: each track contains the other, as an accidental mixdown copy does.

The test reads level, not waveform, so a codec copy with a scrambled phase still counts.
Over the frames where the peer talks, the track's level is compared with the peer's at
the coupling lag: a constant offset means the track carries the peer. Where that offset
lands against the track's own speech level separates bleed (well under the voice) from a
combined recording (about as loud). A track only contains its peer when the peer never
talks while the track sits at its room floor. The peer only counts as talking where the
track does not lead it, so mutual bleed between two mics in one room is not read as the
peer. Every level is relative to the track's own voice and room floor, so a recording's
gain (J1, -12/-24 dB) moves nothing.

Once one side contains its peer, the other side is read again on only the peer's words
that copy cannot explain, with the lag searched again on them, so a clean mic beside a
combined recording reads independent or bleed. When both sides contain each other, the
one that misses more of the other's words is the clean side; neither missing any makes
a duplicate.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Literal

import numpy as np

from podcast_mcp.engines.debleed_envelope import (
    DEBLEED_MAX_LAG_SEC,
    PairBleedCoupling,
    downsample_for_coupling,
    estimate_pair_coupling,
    shift_frames,
)
from podcast_mcp.engines.level_profile import VOICE_FLOOR_OVER_ROOM_DB, LevelProfile
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, frame_rms_db

TopologyKind = Literal["independent", "bleed", "contains_peer", "duplicate", "unknown"]

FRAME_SEC = 0.02
# A peer frame counts as the peer talking this far over its room and no further than
# this under its voice level, so quiet tails, room swells and the track's own voice
# bleeding into the peer do not vote.
PEER_VOICE_OVER_ROOM_DB = 12.0
PEER_VOICE_UNDER_VOICE_DB = 25.0
# A frame where the track sits this much louder against its own voice than the peer does
# against its voice belongs to the track's speaker, even when it bleeds into the peer.
OWN_VOICE_DOMINANCE_DB = 9.0
# The track follows the peer when its level stays within this of a constant offset.
TRACKING_TOLERANCE_DB = 4.0
MIN_TRACKING_FRAC = 0.55
# Bleed sits 6 to 30 dB under the voice; a combined recording carries the peer from 3 dB
# under to 6 dB over it, since the call's own level control evens the voices out. The
# boundary sits between the two.
CONTAINS_OVER_VOICE_DB = -5.0
# The peer may talk this share of its time while the track sits at its room floor and
# the track still contains it (a codec dropout, a missed word).
MAX_PEER_UNCARRIED_FRAC = 0.1
MIN_PEER_VOICE_SEC = 3.0
# A track's own voice is read from where its speaker leads, given this much of it.
MIN_OWN_VOICE_SEC = 1.0
VOICE_LEVEL_PERCENTILE = 90.0
# A noise-gated track sits at digital silence between words; read it as this far under its
# voice so its evidence stays in range.
GATED_FLOOR_UNDER_VOICE_DB = 60.0
# A speaker leads for whole syllables; shorter leads are codec level swings on a copy.
MIN_LEAD_RUN_SEC = 0.1
# Copies of one mix carry every word of either speaker at one level; a combined recording's
# clean side misses, or only bleeds, the words only the combined side's owner said.
DUPLICATE_MAX_MISSED_SEC = 0.3
# On a combined pair's clean side, a lag found again on the peer's own words must track
# clearly better than a typical lag to count as a steady copy (bleed).
LAG_SEARCH_MIN_GAIN = 0.2


@dataclass(frozen=True)
class PairTopology:
    """How ``track_id`` relates to ``peer_id``, with the evidence behind it."""

    track_id: str
    peer_id: str
    kind: TopologyKind
    lag_ms: float | None
    # The peer's speech inside this track, relative to this track's own speech level.
    peer_level_db: float | None
    tracking_frac: float
    uncarried_frac: float
    peer_voice_sec: float


@dataclass(frozen=True)
class _Direction:
    lag_ms: float | None
    peer_level_db: float | None
    tracking_frac: float
    uncarried_frac: float
    peer_voice_sec: float
    coherent: bool
    # Frames the peer is shifted by, and the level the peer lands at inside the track.
    lag_frames: int = 0
    offset_db: float = 0.0
    # Peer voice the track holds far under its copy of the peer, in runs of a syllable or more.
    missed_sec: float = 0.0

    @property
    def carries_peer(self) -> bool:
        return self.coherent and self.tracking_frac >= MIN_TRACKING_FRAC

    @property
    def peer_at_voice_level(self) -> bool:
        return self.peer_level_db is not None and self.peer_level_db >= CONTAINS_OVER_VOICE_DB

    @property
    def contains_peer(self) -> bool:
        return (
            self.carries_peer
            and self.peer_at_voice_level
            and self.uncarried_frac <= MAX_PEER_UNCARRIED_FRAC
        )


def _frame_db(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    ds, ds_sr = downsample_for_coupling(samples, sample_rate)
    frame = max(1, round(FRAME_SEC * ds_sr))
    return frame_rms_db(ds.astype(np.float64), frame, frame)


def _voice_level_db(frames_db: np.ndarray, profile: LevelProfile, solo: np.ndarray | None) -> float:
    """A track's speech level from its voiced frames, optionally only where its speaker leads.

    Both sides of the comparison are measured the same way on the same frame grid, so the
    peer's level inside a track is read against the track's own voice and not against a
    profile that the peer's copy already raised.
    """
    voiced = frames_db >= profile.room_db + PEER_VOICE_OVER_ROOM_DB
    if solo is not None and np.count_nonzero(voiced & solo) * FRAME_SEC >= MIN_OWN_VOICE_SEC:
        voiced = voiced & solo
    if not np.any(voiced):
        return float(profile.speech_db)
    return float(np.percentile(frames_db[voiced], VOICE_LEVEL_PERCENTILE))


def _sustained(mask: np.ndarray) -> np.ndarray:
    """``mask`` with runs shorter than ``MIN_LEAD_RUN_SEC`` removed (a morphological opening)."""
    width = max(1, round(MIN_LEAD_RUN_SEC / FRAME_SEC))
    if mask.size < width:
        return np.zeros(mask.shape, dtype=bool)
    kernel = np.ones(width)
    core = np.convolve(mask.astype(np.float64), kernel, mode="same") >= width - 0.5
    return np.convolve(core.astype(np.float64), kernel, mode="same") > 0.5


def _peer_words_beyond_copy(t: np.ndarray, p: np.ndarray, copy: _Direction) -> np.ndarray:
    """Peer frames (on the peer's own grid) that the peer's copy of this track cannot explain.

    ``copy`` found the peer carrying this track ``copy.offset_db`` away at ``copy.lag_frames``.
    A frame is the peer's own word only where the peer stands well above that copy at every
    neighbouring alignment, so lags between frames and codec level swings stay explained.
    """
    predicted = np.full(p.size, float(DIGITAL_SILENCE_DB))
    for k in (-1, 0, 1):
        shifted = shift_frames(t, copy.lag_frames + k, fill=float(DIGITAL_SILENCE_DB))
        predicted = np.maximum(predicted, shifted)
    return p - (predicted + copy.offset_db) >= OWN_VOICE_DOMINANCE_DB


def _measure_direction(
    t_db: np.ndarray,
    p_db: np.ndarray,
    track_profile: LevelProfile,
    peer_profile: LevelProfile,
    coupling: PairBleedCoupling,
    explained_by: _Direction | None = None,
) -> _Direction:
    """How the track carries the peer.

    ``explained_by`` is the other direction once it found that the peer contains this track:
    only peer frames that copy cannot explain are the peer talking. The pair's coupling
    then mostly describes that copy, so the lag is searched again on those frames alone.
    """
    n = min(t_db.size, p_db.size)
    lag_ms = coupling.lag_ms if coupling.coherent else None
    if not (track_profile.live and peer_profile.live):
        return _Direction(lag_ms, None, 0.0, 0.0, 0.0, coupling.coherent)
    t, p = t_db[:n], p_db[:n]
    if explained_by is None:
        lag_frames = round((lag_ms or 0.0) / 1000.0 / FRAME_SEC)
        return _read_direction(t, p, track_profile, peer_profile, lag_frames, None, coupling)
    own_words = _peer_words_beyond_copy(t, p, explained_by)
    reach = round(DEBLEED_MAX_LAG_SEC / FRAME_SEC)
    reads = [
        _read_direction(t, p, track_profile, peer_profile, lag, own_words, coupling)
        for lag in range(-reach, reach + 1)
    ]
    known = [d for d in reads if d.peer_level_db is not None]
    if not known:
        return reads[reach]
    best = max(known, key=lambda d: d.tracking_frac)
    typical = float(np.median([d.tracking_frac for d in known]))
    lag = best.lag_frames * FRAME_SEC * 1000.0
    coherent = best.tracking_frac - typical >= LAG_SEARCH_MIN_GAIN
    return replace(best, lag_ms=lag if coherent else None, coherent=coherent)


def _read_direction(
    t: np.ndarray,
    p_db: np.ndarray,
    track_profile: LevelProfile,
    peer_profile: LevelProfile,
    lag_frames: int,
    own_words: np.ndarray | None,
    coupling: PairBleedCoupling,
) -> _Direction:
    """Read the track against the peer shifted by ``lag_frames``."""
    lag_ms = lag_frames * FRAME_SEC * 1000.0 if coupling.coherent else None
    if own_words is None:
        lag_ms = coupling.lag_ms if coupling.coherent else None
    p_shift = shift_frames(p_db, lag_frames, fill=float(DIGITAL_SILENCE_DB))
    words = None
    if own_words is not None:
        words = shift_frames(own_words, lag_frames, fill=0.0).astype(bool)
    # Beside a copy of this track, the peer's voice is read on its own words alone.
    peer_ref = _voice_level_db(p_shift, peer_profile, words)
    peer_rel = p_shift - peer_ref
    # The track's own voice is read where it clearly leads the peer, each against its own
    # voice: there the track's speaker talks, even while it bleeds into the peer.
    rough_ref = _voice_level_db(t, track_profile, None)
    leads = _sustained((t - rough_ref) - peer_rel > OWN_VOICE_DOMINANCE_DB)
    track_ref = _voice_level_db(t, track_profile, leads)
    # The peer talks where its track is near its own voice level and the track does not lead.
    peer_on = (
        (p_shift >= peer_profile.room_db + PEER_VOICE_OVER_ROOM_DB)
        & (peer_rel >= -PEER_VOICE_UNDER_VOICE_DB)
        & ((t - track_ref) - peer_rel <= OWN_VOICE_DOMINANCE_DB)
    )
    if words is not None:
        peer_on &= words
    voice_sec = float(np.count_nonzero(peer_on)) * FRAME_SEC
    if voice_sec < MIN_PEER_VOICE_SEC:
        return _Direction(lag_ms, None, 0.0, 0.0, voice_sec, coupling.coherent, lag_frames)
    at_floor = t[peer_on] < track_profile.room_db + VOICE_FLOOR_OVER_ROOM_DB
    uncarried = float(np.mean(at_floor))
    # A gated track drops to digital silence between words; a floor under its voice stands in.
    floor_db = max(track_profile.room_db, track_ref - GATED_FLOOR_UNDER_VOICE_DB)
    diff = np.maximum(t, floor_db) - p_shift
    offset = float(np.median(diff[peer_on]))
    tracking = float(np.mean(np.abs(diff[peer_on] - offset) <= TRACKING_TOLERANCE_DB))
    # Peer words the track holds far under where its copy of the peer sits, at every
    # neighbouring alignment and for a syllable or longer: words a copy of one mix would
    # carry and this track does not.
    near = t.copy()
    for k in (-1, 1):
        near = np.maximum(near, shift_frames(t, k, fill=float(DIGITAL_SILENCE_DB)))
    missed = peer_on & (np.maximum(near, floor_db) - p_shift - offset < -OWN_VOICE_DOMINANCE_DB)
    missed_sec = float(np.count_nonzero(_sustained(missed))) * FRAME_SEC
    peer_level = offset + peer_ref - track_ref
    return _Direction(
        lag_ms,
        peer_level,
        tracking,
        uncarried,
        voice_sec,
        coupling.coherent,
        lag_frames,
        offset,
        missed_sec,
    )


def _kind(own: _Direction, other: _Direction) -> TopologyKind:
    if own.peer_level_db is None:
        return "unknown"
    if own.contains_peer:
        return "duplicate" if other.contains_peer else "contains_peer"
    if own.carries_peer:
        # As loud as the voice but with peer words missing: a patchy combined recording
        # and loud bleed look alike, and only bleed would be cleaned automatically.
        return "unknown" if own.peer_at_voice_level else "bleed"
    return "independent"


def _resolve_containment(
    fwd: _Direction,
    rev: _Direction,
    remeasure_fwd: Callable[[_Direction], _Direction],
    remeasure_rev: Callable[[_Direction], _Direction],
) -> tuple[_Direction, _Direction]:
    """Re-read the other direction once one track contains its peer.

    Copies of one mix contain each other and never drop a word of either speaker. Otherwise
    the track that contains its peer is a combined recording, and it holds the clean
    track's own voice at its own level, so from the clean side those words look like the
    peer talking. Reading the clean side again on only the peer's words the copy cannot
    explain gives independent or bleed, or unknown when the peer says too little.
    """
    if fwd.contains_peer and rev.contains_peer:
        if max(fwd.missed_sec, rev.missed_sec) < DUPLICATE_MAX_MISSED_SEC:
            return fwd, rev
        # The clean side reads as containing only through its own words; the peer's
        # words it lacks show up as missed time.
        if fwd.missed_sec <= rev.missed_sec:
            return fwd, remeasure_rev(fwd)
        return remeasure_fwd(rev), rev
    if fwd.contains_peer:
        return fwd, remeasure_rev(fwd)
    if rev.contains_peer:
        return remeasure_fwd(rev), rev
    return fwd, rev


def classify_pair_topology(
    track: np.ndarray,
    peer: np.ndarray,
    sample_rate: int,
    track_profile: LevelProfile,
    peer_profile: LevelProfile,
    *,
    track_id: str = "track",
    peer_id: str = "peer",
) -> tuple[PairTopology, PairTopology]:
    """Classify both directions of a pair: ``(track vs peer, peer vs track)``."""
    t_db = _frame_db(np.asarray(track), sample_rate)
    p_db = _frame_db(np.asarray(peer), sample_rate)
    fwd_coupling = estimate_pair_coupling(
        track, peer, sample_rate, track_profile, peer_profile, victim_id=track_id, peer_id=peer_id
    )
    rev_coupling = estimate_pair_coupling(
        peer, track, sample_rate, peer_profile, track_profile, victim_id=peer_id, peer_id=track_id
    )
    fwd = _measure_direction(t_db, p_db, track_profile, peer_profile, fwd_coupling)
    rev = _measure_direction(p_db, t_db, peer_profile, track_profile, rev_coupling)
    fwd, rev = _resolve_containment(
        fwd,
        rev,
        lambda by: _measure_direction(t_db, p_db, track_profile, peer_profile, fwd_coupling, by),
        lambda by: _measure_direction(p_db, t_db, peer_profile, track_profile, rev_coupling, by),
    )

    def build(tid: str, pid: str, own: _Direction, other: _Direction) -> PairTopology:
        return PairTopology(
            track_id=tid,
            peer_id=pid,
            kind=_kind(own, other),
            lag_ms=own.lag_ms,
            peer_level_db=own.peer_level_db,
            tracking_frac=own.tracking_frac,
            uncarried_frac=own.uncarried_frac,
            peer_voice_sec=own.peer_voice_sec,
        )

    return build(track_id, peer_id, fwd, rev), build(peer_id, track_id, rev, fwd)
