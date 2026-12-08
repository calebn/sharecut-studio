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
"""

from __future__ import annotations

from collections.abc import Callable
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
    peer frames that copy explains are this track's own voice, not the peer talking.
    """
    n = min(t_db.size, p_db.size)
    lag_ms = coupling.lag_ms if coupling.coherent else None
    if not (track_profile.live and peer_profile.live):
        return _Direction(lag_ms, None, 0.0, 0.0, 0.0, coupling.coherent)
    if explained_by is not None:
        lag_frames = -explained_by.lag_frames
        lag_ms = None if explained_by.lag_ms is None else -explained_by.lag_ms
    else:
        lag_frames = round((lag_ms or 0.0) / 1000.0 / FRAME_SEC)
    p_shift = shift_frames(p_db[:n], lag_frames, fill=float(DIGITAL_SILENCE_DB))
    t = t_db[:n]
    peer_ref = _voice_level_db(p_shift, peer_profile, None)
    peer_rel = p_shift - peer_ref
    # The track's own voice is read where it clearly leads the peer, each against its own
    # voice: there the track's speaker talks, even while it bleeds into the peer.
    rough_ref = _voice_level_db(t, track_profile, None)
    leads = (t - rough_ref) - peer_rel > OWN_VOICE_DOMINANCE_DB
    if explained_by is not None:
        explained = p_shift - (t + explained_by.offset_db) <= TRACKING_TOLERANCE_DB
        leads = leads | (explained & (t >= track_profile.room_db + PEER_VOICE_OVER_ROOM_DB))
    else:
        explained = np.zeros(n, dtype=bool)
    track_ref = _voice_level_db(t, track_profile, leads)
    # The peer talks where its track is near its own voice level and the track does not lead.
    peer_on = (
        (p_shift >= peer_profile.room_db + PEER_VOICE_OVER_ROOM_DB)
        & (peer_rel >= -PEER_VOICE_UNDER_VOICE_DB)
        & ((t - track_ref) - peer_rel <= OWN_VOICE_DOMINANCE_DB)
        & ~explained
    )
    voice_sec = float(np.count_nonzero(peer_on)) * FRAME_SEC
    if voice_sec < MIN_PEER_VOICE_SEC:
        return _Direction(lag_ms, None, 0.0, 0.0, voice_sec, coupling.coherent, lag_frames)
    at_floor = t[peer_on] < track_profile.room_db + VOICE_FLOOR_OVER_ROOM_DB
    uncarried = float(np.mean(at_floor))
    # A gated track drops to digital silence between words; a floor under its voice stands in.
    floor_db = max(track_profile.room_db, track_ref - GATED_FLOOR_UNDER_VOICE_DB)
    diff = np.maximum(t[peer_on], floor_db) - p_shift[peer_on]
    offset = float(np.median(diff))
    tracking = float(np.mean(np.abs(diff - offset) <= TRACKING_TOLERANCE_DB))
    peer_level = offset + peer_ref - track_ref
    coherent = coupling.coherent or explained_by is not None
    return _Direction(
        lag_ms, peer_level, tracking, uncarried, voice_sec, coherent, lag_frames, offset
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

    A combined recording holds the clean track's own voice, so from the clean track's side
    its own words look like the peer talking at voice level. Dropping the peer frames the
    containing copy explains leaves only the peer's own words: the clean track then reads
    as independent or bleed. With a few such words, too few to measure, it reads unknown.
    With none, or when the other track contains its peer as well, the two are copies of
    one mix.
    """
    split: list[tuple[_Direction, _Direction, _Direction]] = []
    thin: list[tuple[_Direction, _Direction]] = []
    for own, before, remeasure, as_pair in (
        (fwd, rev, remeasure_rev, lambda o, r: (o, r)),
        (rev, fwd, remeasure_fwd, lambda o, r: (r, o)),
    ):
        if not own.contains_peer:
            continue
        other = remeasure(own)
        if other.peer_level_db is None:
            # Copies of one mix never have a peer word while the other track is silent; a
            # combined recording beside a clean mic has the clean speaker's own words.
            if before.uncarried_frac * before.peer_voice_sec >= MIN_OWN_VOICE_SEC:
                thin.append(as_pair(own, other))
        elif not other.contains_peer:
            split.append((own, *as_pair(own, other)))
    if split:
        _, f, r = max(split, key=lambda c: c[0].tracking_frac)
        return f, r
    if thin:
        return thin[0]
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
