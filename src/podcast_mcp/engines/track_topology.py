"""Which of four topologies a pair of tracks is (#5693).

Remote and mixed imports reach the pipeline looking alike, but need different handling:

* ``independent``: isolated mics, nothing to do.
* ``bleed``: one mic picks up the other speaker well under its own voice; the de-bleed
  stages remove it automatically.
* ``contains_peer``: one track carries the other speaker about as loud as its own voice,
  as a combined call recording (Zoom's mixed audio) does beside a clean local mic. That
  is not bleed: the host should swap in the solo file or extract with the peer track.
* ``duplicate``: both tracks carry both voices, as an accidental mixdown copy does.

The test reads level, not waveform, so a codec copy with a scrambled phase still counts.
Over the frames where the peer talks, the track's level is compared with the peer's at
the coupling lag: a constant offset means the track carries the peer. Where that offset
lands against the track's own speech level separates bleed (well under the voice) from a
combined recording (about as loud). A track only contains its peer when the peer never
talks while the track sits at its room floor. Every level is relative to the track's own
``LevelProfile``, so a recording's gain (J1, -12/-24 dB) moves nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np

from podcast_mcp.engines.debleed_envelope import (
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
# this under its speech level, so quiet tails and room swells do not vote.
PEER_VOICE_OVER_ROOM_DB = 12.0
PEER_VOICE_UNDER_SPEECH_DB = 15.0
# The track follows the peer when its level stays within this of a constant offset.
TRACKING_TOLERANCE_DB = 4.0
MIN_TRACKING_FRAC = 0.6
# Bleed sits 10 to 30 dB under the voice; a combined recording carries the peer within a
# few dB of it, since the call's own level control evens the two voices out. Two voices
# read a few dB apart at the same loudness, so the boundary leaves room on both sides.
CONTAINS_OVER_SPEECH_DB = -8.5
# The peer may talk this share of its time while the track sits at its room floor and
# the track still contains it (a codec dropout, a missed word).
MAX_PEER_UNCARRIED_FRAC = 0.1
MIN_PEER_VOICE_SEC = 3.0
# A track's own voice is read from where it talks alone, given this much of it.
MIN_OWN_VOICE_SEC = 1.0
VOICE_LEVEL_PERCENTILE = 90.0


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

    @property
    def carries_peer(self) -> bool:
        return self.coherent and self.tracking_frac >= MIN_TRACKING_FRAC

    @property
    def contains_peer(self) -> bool:
        return (
            self.carries_peer
            and self.peer_level_db is not None
            and self.peer_level_db >= CONTAINS_OVER_SPEECH_DB
            and self.uncarried_frac <= MAX_PEER_UNCARRIED_FRAC
        )


def _frame_db(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    ds, ds_sr = downsample_for_coupling(samples, sample_rate)
    frame = max(1, round(FRAME_SEC * ds_sr))
    return frame_rms_db(ds.astype(np.float64), frame, frame)


def _voice_level_db(frames_db: np.ndarray, profile: LevelProfile, solo: np.ndarray | None) -> float:
    """A track's speech level from its voiced frames, optionally only where it talks alone.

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


def _measure_direction(
    t_db: np.ndarray,
    p_db: np.ndarray,
    track_profile: LevelProfile,
    peer_profile: LevelProfile,
    coupling: PairBleedCoupling,
) -> _Direction:
    n = min(t_db.size, p_db.size)
    lag_ms = coupling.lag_ms if coupling.coherent else None
    lag_frames = round((lag_ms or 0.0) / 1000.0 / FRAME_SEC)
    p_shift = shift_frames(p_db[:n], lag_frames, fill=float(DIGITAL_SILENCE_DB))
    t = t_db[:n]
    peer_on = (p_shift >= peer_profile.room_db + PEER_VOICE_OVER_ROOM_DB) & (
        p_shift >= peer_profile.speech_db - PEER_VOICE_UNDER_SPEECH_DB
    )
    voice_sec = float(np.count_nonzero(peer_on)) * FRAME_SEC
    if voice_sec < MIN_PEER_VOICE_SEC or not track_profile.live:
        return _Direction(lag_ms, None, 0.0, 0.0, voice_sec, coupling.coherent)
    at_floor = t[peer_on] < track_profile.room_db + VOICE_FLOOR_OVER_ROOM_DB
    uncarried = float(np.mean(at_floor))
    diff = t[peer_on] - p_shift[peer_on]
    offset = float(np.median(diff))
    tracking = float(np.mean(np.abs(diff - offset) <= TRACKING_TOLERANCE_DB))
    peer_level = (
        offset
        + _voice_level_db(p_shift, peer_profile, None)
        - _voice_level_db(
            t, track_profile, p_shift < peer_profile.room_db + VOICE_FLOOR_OVER_ROOM_DB
        )
    )
    return _Direction(lag_ms, peer_level, tracking, uncarried, voice_sec, coupling.coherent)


def _kind(own: _Direction, other: _Direction) -> TopologyKind:
    if own.peer_level_db is None:
        return "unknown"
    if own.contains_peer:
        return "duplicate" if other.contains_peer else "contains_peer"
    if own.carries_peer:
        return "bleed"
    return "independent"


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
    fwd = _measure_direction(
        t_db,
        p_db,
        track_profile,
        peer_profile,
        estimate_pair_coupling(
            track,
            peer,
            sample_rate,
            track_profile,
            peer_profile,
            victim_id=track_id,
            peer_id=peer_id,
        ),
    )
    rev = _measure_direction(
        p_db,
        t_db,
        peer_profile,
        track_profile,
        estimate_pair_coupling(
            peer,
            track,
            sample_rate,
            peer_profile,
            track_profile,
            victim_id=peer_id,
            peer_id=track_id,
        ),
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
