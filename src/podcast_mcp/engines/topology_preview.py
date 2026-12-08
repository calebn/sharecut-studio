"""A short decision preview for a combined call recording (#5693).

When one track turns out to carry its peer's speaker at full level, the host decides
between swapping in a solo file and extracting the voice automatically. Ten seconds of
that track around a turn handoff, with both voices in it, is enough to hear the problem.
When no ten seconds hold both (long monologues), two five-second clips stand in, one per
voice.

Who talks where is read from levels alone, like the classifier: the peer's speaker talks
where the clean peer track sits well over its room, and the track's own speaker talks
where the track does while the peer is quiet. A clip starts in a pause where one is
close, so it does not open mid-word.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np

from podcast_mcp.engines.debleed_envelope import downsample_for_coupling, shift_frames
from podcast_mcp.engines.level_profile import LevelProfile
from podcast_mcp.engines.track_topology import (
    FRAME_SEC,
    OWN_VOICE_DOMINANCE_DB,
    PEER_VOICE_OVER_ROOM_DB,
    VOICE_LEVEL_PERCENTILE,
)
from podcast_mcp.util.dsp import frame_rms_db

PreviewVoice = Literal["both", "peer", "own"]

PREVIEW_SEC = 10.0
FALLBACK_CLIP_SEC = 5.0
# Each voice needs this much talking for the ten-second preview to count as holding both.
MIN_VOICE_IN_PREVIEW_SEC = 2.0
# A fallback clip with less of its voice than this is left out.
MIN_VOICE_IN_CLIP_SEC = 1.0
# A clip may start this much earlier than the best spot when that lands it in a pause.
PAUSE_SNAP_SEC = 1.0
# Talk runs shorter than a syllable are level flicker, and words keep this much margin
# from the other speaker's, so a copy's lag or a word's tail is not read as the other voice.
_MIN_RUN_SEC = 0.1
_WORD_MARGIN_SEC = 0.1


@dataclass(frozen=True)
class PreviewClip:
    """A span of the track to play, in seconds from the start of the analysed audio."""

    voice: PreviewVoice
    start: float
    end: float


def _frames_db(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    ds, ds_sr = downsample_for_coupling(np.asarray(samples), sample_rate)
    frame = max(1, round(FRAME_SEC * ds_sr))
    return frame_rms_db(ds.astype(np.float64), frame, frame)


def _voice_db(frames_db: np.ndarray, profile: LevelProfile) -> float:
    voiced = frames_db[frames_db >= profile.room_db + PEER_VOICE_OVER_ROOM_DB]
    if voiced.size == 0:
        return float(profile.speech_db)
    return float(np.percentile(voiced, VOICE_LEVEL_PERCENTILE))


def _widen(mask: np.ndarray, frames: int) -> np.ndarray:
    if frames <= 0 or not mask.any():
        return mask.copy()
    kernel = np.ones(2 * frames + 1)
    return np.convolve(mask.astype(np.float64), kernel, mode="same") > 0.5


def _runs_only(mask: np.ndarray) -> np.ndarray:
    width = max(1, round(_MIN_RUN_SEC / FRAME_SEC))
    if mask.size < width:
        return np.zeros(mask.shape, dtype=bool)
    kernel = np.ones(width)
    core = np.convolve(mask.astype(np.float64), kernel, mode="same") >= width - 0.5
    return np.convolve(core.astype(np.float64), kernel, mode="same") > 0.5


def voice_masks(
    track: np.ndarray,
    peer: np.ndarray,
    sample_rate: int,
    track_profile: LevelProfile,
    peer_profile: LevelProfile,
    *,
    lag_ms: float | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """``(peer talks, own speaker talks alone)`` per frame, on the track's frame grid.

    ``lag_ms`` is how late the peer's copy sits in the track, as the classifier reports it.
    """
    t_db = _frames_db(track, sample_rate)
    p_db = _frames_db(peer, sample_rate)
    n = min(t_db.size, p_db.size)
    t_db, p_db = t_db[:n], p_db[:n]
    lag_frames = round((lag_ms or 0.0) / 1000.0 / FRAME_SEC)
    p_db = shift_frames(p_db, lag_frames, fill=float(np.min(p_db, initial=0.0)))
    # As in the classifier, a frame where the track leads the peer by a wide margin, each
    # against its own voice, is the track's speaker echoing into the peer's mic.
    leads = (t_db - _voice_db(t_db, track_profile)) - (
        p_db - _voice_db(p_db, peer_profile)
    ) > OWN_VOICE_DOMINANCE_DB
    peer_on = _runs_only((p_db >= peer_profile.room_db + PEER_VOICE_OVER_ROOM_DB) & ~leads)
    margin = max(1, round(_WORD_MARGIN_SEC / FRAME_SEC))
    own_on = (t_db >= track_profile.room_db + PEER_VOICE_OVER_ROOM_DB) & ~_widen(peer_on, margin)
    return peer_on, _runs_only(own_on)


def _window_sums(mask: np.ndarray, width: int) -> np.ndarray:
    csum = np.concatenate(([0], np.cumsum(mask.astype(np.int64))))
    return csum[width:] - csum[:-width]


def _snap_to_pause(start: int, ok: np.ndarray, quiet: np.ndarray) -> int:
    """The latest start at or before ``start``, within the snap reach, that sits in a pause
    and still passes ``ok``; ``start`` itself when none does."""
    reach = round(PAUSE_SNAP_SEC / FRAME_SEC)
    for cand in range(start, max(-1, start - reach - 1), -1):
        if quiet[cand] and ok[cand]:
            return cand
    return start


def _clip(voice: PreviewVoice, start: int, width: int, n: int) -> PreviewClip:
    end = min(n, start + width)
    return PreviewClip(voice, round(start * FRAME_SEC, 3), round(end * FRAME_SEC, 3))


def _best_window(
    scores: np.ndarray, floor_frames: float, quiet: np.ndarray, slack: int
) -> int | None:
    best = int(np.argmax(scores))
    if scores[best] < floor_frames:
        return None
    return _snap_to_pause(best, scores >= max(floor_frames, scores[best] - slack), quiet)


def pick_decision_preview(peer_on: np.ndarray, own_on: np.ndarray) -> tuple[PreviewClip, ...]:
    """One ten-second clip holding both voices, else up to two five-second clips, one each.

    Deterministic: the earliest of equally good spots wins. Two clips that land on one
    span become one ``both`` clip. Empty when neither voice talks long enough to hear.
    """
    n = min(peer_on.size, own_on.size)
    peer_on, own_on = peer_on[:n].astype(bool), own_on[:n].astype(bool)
    if n == 0:
        return ()
    quiet = ~(peer_on | own_on)
    slack = round(0.5 / FRAME_SEC)
    width = min(n, round(PREVIEW_SEC / FRAME_SEC))
    both = np.minimum(_window_sums(peer_on, width), _window_sums(own_on, width))
    start = _best_window(both, MIN_VOICE_IN_PREVIEW_SEC / FRAME_SEC, quiet, slack)
    if start is not None:
        return (_clip("both", start, width, n),)
    width = min(n, round(FALLBACK_CLIP_SEC / FRAME_SEC))
    clips: list[PreviewClip] = []
    voices: tuple[tuple[PreviewVoice, np.ndarray], ...] = (("peer", peer_on), ("own", own_on))
    for voice, mask in voices:
        start = _best_window(
            _window_sums(mask, width), MIN_VOICE_IN_CLIP_SEC / FRAME_SEC, quiet, slack
        )
        if start is not None:
            clips.append(_clip(voice, start, width, n))
    if len(clips) == 2 and (clips[0].start, clips[0].end) == (clips[1].start, clips[1].end):
        # One span serves both voices (a short recording, or masks that do not split).
        return (PreviewClip("both", clips[0].start, clips[0].end),)
    return tuple(clips)
