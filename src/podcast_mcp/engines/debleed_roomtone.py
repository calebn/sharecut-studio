"""Post-ASR off-speaker room-tone replacement stage (#5695 Phase 1 Variant 2).

Runs *after* pre-compression de-bleed, clean ASR transcription, and
``extract_room_tone_beds``. Replaces only confirmed multi-second off-speaker spans where:

1. At least one peer track has an uninterrupted speaking turn covering the span,
2. The victim track has zero non-suppressed recognized words (with edge padding), and
3. The victim track has low uncorrelated acoustic energy (preserving victim laughs,
   breaths, and un-transcribed backchannels).

Every threshold uses each track's :class:`~podcast_mcp.engines.level_profile.LevelProfile`
or ``DIGITAL_SILENCE_DB`` so decisions remain J1 (-12/-24 dB) gain-invariant. Tracks with
real room tone crossfade (30-50 ms) into their extracted room-tone bed; digitally gated
tracks (``room_db <= DIGITAL_SILENCE_DB + 1.0``) crossfade cleanly to silence.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

import numpy as np

from podcast_mcp.engines.debleed_env_lag import pair_env_lags
from podcast_mcp.engines.debleed_envelope import (
    DEFAULT_HOP_SEC,
    DEFAULT_WIN_SEC,
    PairBleedCoupling,
    envelope_to_db,
    normalized_frame_envelope,
    resolve_pair_couplings,
    resolve_profiles,
)
from podcast_mcp.engines.debleed_pair_frames import (
    FrameGrid,
    SharedFrames,
    track_envelopes,
    track_frames,
)
from podcast_mcp.engines.debleed_samples import Samples, SampleView, head
from podcast_mcp.engines.debleed_similarity import (
    Pair,
    compute_pair_similarity,
    resample_frame_curve,
)
from podcast_mcp.engines.level_profile import LevelProfile
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB
from podcast_mcp.util.parallel import map_in_order, ram_bounded_workers

_NUM_GUARD = 1e-12
_LIVE_FLOOR_FALLBACK_UNDER_REF_DB = 42.0


@runtime_checkable
class WordLike(Protocol):
    """Minimal transcript word interface consumed by :mod:`debleed_roomtone`."""

    @property
    def start(self) -> float: ...

    @property
    def end(self) -> float: ...

    @property
    def suppressed(self) -> bool: ...


@dataclass(frozen=True)
class WordTiming:
    """Plain word span for callers without project transcript models."""

    start: float
    end: float
    suppressed: bool = False


@dataclass(frozen=True)
class OffSpeakerRoomToneConfig:
    """Configuration for post-ASR off-speaker room-tone replacement."""

    min_span_sec: float = 2.0
    word_pad_sec: float = 0.35
    acoustic_pad_sec: float = 0.25
    min_acoustic_event_sec: float = 0.06
    max_peer_word_gap_sec: float = 1.2
    fade_sec: float = 0.04
    acoustic_over_room_margin_db: float = 8.0
    own_prob_protect_thresh: float = 0.35
    bleed_sim_confirm_thresh: float = 0.35
    bleed_corr_confirm_thresh: float = 0.45
    hop_sec: float = DEFAULT_HOP_SEC
    win_sec: float = DEFAULT_WIN_SEC


@dataclass(frozen=True)
class OffSpeakerRoomToneSpan:
    """One applied post-ASR off-speaker replacement span on ``track_id``."""

    track_id: str
    peer_track_id: str
    start_sec: float
    end_sec: float
    mode: str


def _victim_room_offset_db(profile: LevelProfile, v_db: np.ndarray) -> float:
    if profile.room_db > float(DIGITAL_SILENCE_DB) + 1.0:
        return profile.room_db - profile.live_reference_db
    live = v_db[v_db > float(DIGITAL_SILENCE_DB) + 1.0]
    if live.size == 0:
        return -_LIVE_FLOOR_FALLBACK_UNDER_REF_DB
    return min(float(np.percentile(live, 5.0)), -_LIVE_FLOOR_FALLBACK_UNDER_REF_DB)


def _filter_min_run_frames(mask: np.ndarray, min_frames: int) -> np.ndarray:
    """Keep only contiguous True runs of at least ``min_frames`` frames."""
    if min_frames <= 1 or mask.size == 0 or not np.any(mask):
        return mask.copy()
    edges = np.flatnonzero(np.diff(np.concatenate(([0], mask.astype(np.int8), [0]))))
    out = np.zeros_like(mask, dtype=bool)
    for s, e in zip(edges[0::2], edges[1::2], strict=True):
        if e - s >= min_frames:
            out[s:e] = True
    return out


def _dilate_mask(mask: np.ndarray, pad_frames: int) -> np.ndarray:
    if pad_frames <= 0 or mask.size == 0 or not np.any(mask):
        return mask.copy()
    padded = np.pad(mask.astype(np.int8), (pad_frames, pad_frames), constant_values=0)
    return np.lib.stride_tricks.sliding_window_view(padded, 2 * pad_frames + 1).max(axis=1) > 0


def _usable_word_spans(words: Sequence[WordLike]) -> list[tuple[float, float]]:
    """``(start, end)`` of the words that can make a speaking turn."""
    return [
        (max(0.0, float(w.start)), max(0.0, float(w.end)))
        for w in words
        if not w.suppressed and float(w.end) > float(w.start)
    ]


def _peer_turn_mask(
    words: Sequence[WordLike], n_frames: int, hop_sec: float, max_gap_sec: float
) -> np.ndarray:
    """Return frames where peer speaks an uninterrupted turn (bridging inter-word gaps)."""
    active_words = sorted(_usable_word_spans(words), key=lambda item: item[0])
    if not active_words or n_frames <= 0:
        return np.zeros(n_frames, dtype=bool)
    merged: list[list[float]] = [[active_words[0][0], active_words[0][1]]]
    for s, e in active_words[1:]:
        if s - merged[-1][1] <= max_gap_sec:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    mask = np.zeros(n_frames, dtype=bool)
    for s, e in merged:
        i0 = max(0, round(s / max(hop_sec, _NUM_GUARD)))
        i1 = min(n_frames, round(e / max(hop_sec, _NUM_GUARD)))
        if i1 > i0:
            mask[i0:i1] = True
    return mask


def _word_block_mask(
    words: Sequence[WordLike], n_frames: int, hop_sec: float, pad_sec: float
) -> np.ndarray:
    mask = np.zeros(n_frames, dtype=bool)
    for w in words:
        if w.suppressed:
            continue
        i0 = max(0, round((float(w.start) - pad_sec) / max(hop_sec, _NUM_GUARD)))
        i1 = min(n_frames, round((float(w.end) + pad_sec) / max(hop_sec, _NUM_GUARD)))
        if i1 > i0:
            mask[i0:i1] = True
    return mask


def _bed_window(bed: Samples, total: int, fade: int, lo: int, hi: int) -> np.ndarray:
    """Samples ``[lo, hi)`` of ``total`` samples of ``bed`` tiled with cosine joins, as float64.

    Deterministic: a bed at least ``total`` long is cut; a very short one repeats; otherwise tile
    ``k`` starts ``k * (bed.size - fade)`` samples in and fades in over ``fade`` samples across
    the tail of tile ``k - 1``. Only the bed samples ``[lo, hi)`` needs are read.
    """
    size = bed.size
    count = hi - lo
    if size == 0 or total <= 0:
        return np.zeros(count, dtype=np.float64)
    if size >= total:
        return np.array(bed[lo:hi], dtype=np.float64)
    if size <= max(2 * fade, 32):
        return np.asarray(bed[:size], dtype=np.float64)[np.arange(lo, hi) % size]

    step = size - fade
    out = np.empty(count, dtype=np.float64)
    for k in range(lo // step, (hi - 1) // step + 1):
        pos = k * step
        seg_lo, seg_hi = max(lo, pos), min(hi, pos + step)
        j0, j1 = seg_lo - pos, seg_hi - pos
        tile = np.array(bed[j0:j1], dtype=np.float64)
        blend = min(j1, fade) - j0 if k > 0 and fade > 0 else 0
        if blend > 0:
            overlap = min(fade, total - pos)
            fade_in = 0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, overlap)))[j0 : j0 + blend]
            prev = np.asarray(bed[j0 + step : j0 + step + blend], dtype=np.float64)
            tile[:blend] = prev * (1.0 - fade_in) + tile[:blend] * fade_in
        out[seg_lo - lo : seg_hi - lo] = tile
    return out


@dataclass(frozen=True)
class RoomToneTrack:
    """``base`` with each of ``ranges`` replaced under raised-cosine boundary crossfades.

    The fill is ``bed`` tiled over the range, or silence when ``bed`` is None. Nothing is
    written: a read renders only the samples it asks for, and any slicing gives the same ones.
    """

    base: Samples
    ranges: tuple[tuple[int, int], ...]
    bed: Samples | None
    fade_samples: int

    @property
    def size(self) -> int:
        return self.base.size

    def __getitem__(self, key: slice) -> np.ndarray:
        start, stop, _ = key.indices(self.size)
        stop = max(start, stop)
        out = np.array(self.base[start:stop])
        for lo, hi in self.ranges:
            a, b = max(lo, start), min(hi, stop)
            if a < b:
                out[a - start : b - start] = self._fill(out[a - start : b - start], lo, hi, a, b)
        return out

    def _fill(
        self, base_part: np.ndarray, range_lo: int, range_hi: int, part_lo: int, part_hi: int
    ) -> np.ndarray:
        span_len = range_hi - range_lo
        c_lo, c_hi = part_lo - range_lo, part_hi - range_lo
        fill = (
            np.zeros(c_hi - c_lo, dtype=np.float64)
            if self.bed is None
            else _bed_window(self.bed, span_len, self.fade_samples, c_lo, c_hi)
        )
        fade = min(self.fade_samples, span_len // 3)
        if fade <= 0:
            return fill
        ramp = 0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, fade)))
        under = np.asarray(base_part, dtype=np.float64)
        if c_lo < fade:
            end = min(c_hi, fade)
            r = ramp[c_lo:end]
            fill[: end - c_lo] = under[: end - c_lo] * (1.0 - r) + fill[: end - c_lo] * r
        tail = span_len - fade
        if c_hi > tail:
            begin = max(c_lo, tail)
            r = ramp[begin - tail : c_hi - tail]
            sl = slice(begin - c_lo, c_hi - c_lo)
            fill[sl] = fill[sl] * (1.0 - r) + under[sl] * r
        return fill

    def __array__(self, *_: object, **__: object) -> np.ndarray:
        raise TypeError("RoomToneTrack is read by slice; np.asarray would load all of it")


def _resolve_victim_bed(
    victim_id: str,
    track: Samples,
    v_db: np.ndarray,
    v_prof: LevelProfile,
    in_media: np.ndarray,
    excluded: np.ndarray,
    ctx: _RoomToneContext,
) -> tuple[str, Samples | None]:
    """The victim's fill mode and its bed, read lazily.

    The bed is a stretch of the victim's own track outside every peer turn, and a replaced
    span lies inside one, so patching spans never changes a bed sample.
    """
    cfg = ctx.cfg
    if v_prof.room_db <= float(DIGITAL_SILENCE_DB) + 1.0:
        return "silence", None
    ext_bed = ctx.room_tone_beds.get(victim_id) if ctx.room_tone_beds is not None else None
    if ext_bed is not None and ext_bed.size > 0:
        return "room_tone", ext_bed
    quiet = in_media & (~excluded) & (v_db > float(DIGITAL_SILENCE_DB) + 1.0)
    q_edges = np.flatnonzero(np.diff(np.concatenate(([0], quiet.astype(np.int8), [0]))))
    q_runs = [(int(s), int(e)) for s, e in zip(q_edges[0::2], q_edges[1::2], strict=True) if e > s]
    if not q_runs:
        return "silence", None
    best_s, best_e = max(q_runs, key=lambda r: r[1] - r[0])
    s0 = max(0, round(best_s * cfg.hop_sec * ctx.sample_rate))
    s1 = min(track.size, round(best_e * cfg.hop_sec * ctx.sample_rate))
    if ctx.active_ranges_samples is not None and victim_id in ctx.active_ranges_samples:
        lo, hi = ctx.active_ranges_samples[victim_id]
        s0, s1 = max(s0, lo), min(s1, min(track.size, hi))
    if s1 <= s0:
        return "silence", None
    return "room_tone", SampleView(track, s0, s1 - s0)


@dataclass(frozen=True)
class _RoomToneContext:
    track_ids: list[str]
    tracks: Mapping[str, Samples]
    detect_src: Mapping[str, Samples]
    words_by_track: Mapping[str, Sequence[WordLike]]
    prof_map: Mapping[str, LevelProfile]
    couplings: Mapping[tuple[str, str], PairBleedCoupling]
    room_tone_beds: Mapping[str, Samples] | None
    active_ranges_samples: Mapping[str, tuple[int, int]] | None
    total_samples: int
    sample_rate: int
    cfg: OffSpeakerRoomToneConfig
    env_lags: Mapping[Pair, float]
    envelopes: Mapping[str, np.ndarray]


def _compared_peers(
    victim_id: str,
    track_ids: Sequence[str],
    prof_map: Mapping[str, LevelProfile],
    couplings: Mapping[tuple[str, str], PairBleedCoupling],
    words_by_track: Mapping[str, Sequence[WordLike]],
) -> list[str]:
    """Live, coherently coupled peers of a live victim that have words to make a turn."""
    if not prof_map[victim_id].live:
        return []
    out: list[str] = []
    for peer_id in track_ids:
        if peer_id == victim_id or not prof_map[peer_id].live:
            continue
        if not _usable_word_spans(words_by_track.get(peer_id, ())):
            continue
        coupling = couplings.get((victim_id, peer_id))
        if coupling is not None and coupling.coherent:
            out.append(peer_id)
    return out


def _collect_peer_bleed_signals(
    victim_id: str,
    v_prof: LevelProfile,
    n_frames: int,
    ctx: _RoomToneContext,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, np.ndarray]]:
    """Aggregate coherent directional peer active turns, bleed confirmation, and own-speech."""
    cfg = ctx.cfg
    peer_turn_frames = np.zeros(n_frames, dtype=bool)
    matched_bleed = np.zeros(n_frames, dtype=bool)
    uncorr_own = np.zeros(n_frames, dtype=bool)
    per_peer_masks: dict[str, np.ndarray] = {}
    grid = FrameGrid(cfg.hop_sec, cfg.win_sec)
    v_src = head(ctx.detect_src[victim_id], ctx.total_samples)
    v_bands = None
    peers = _compared_peers(
        victim_id, ctx.track_ids, ctx.prof_map, ctx.couplings, ctx.words_by_track
    )
    for peer_id in peers:
        pair = (victim_id, peer_id)
        p_mask = _peer_turn_mask(
            ctx.words_by_track.get(peer_id, ()), n_frames, cfg.hop_sec, cfg.max_peer_word_gap_sec
        )
        if not np.any(p_mask):
            continue
        if v_bands is None:
            v_bands = track_frames(v_src, ctx.sample_rate, grid)
        sim = compute_pair_similarity(
            v_src,
            head(ctx.detect_src[peer_id], ctx.total_samples),
            ctx.sample_rate,
            v_prof,
            ctx.prof_map[peer_id],
            lag_ms=ctx.couplings[pair].lag_ms,
            grid=grid,
            env_lag_ms=ctx.env_lags[pair],
            shared=SharedFrames(ctx.envelopes[victim_id], ctx.envelopes[peer_id], v_bands),
        )
        if not sim.direction.allow_bleed:
            continue
        per_peer_masks[peer_id] = p_mask
        peer_turn_frames |= p_mask
        own_p = resample_frame_curve(sim.own_speech_prob, n_frames)
        sim_p = resample_frame_curve(sim.sim_bleed_prob, n_frames)
        corr_c = resample_frame_curve(sim.band_corr, n_frames)
        uncorr_c = resample_frame_curve(sim.uncorr_ratio, n_frames)
        matched_bleed |= p_mask & (
            (sim_p >= cfg.bleed_sim_confirm_thresh)
            | (corr_c >= cfg.bleed_corr_confirm_thresh)
            | (uncorr_c <= 0.25)
        )
        strong_bleed = (sim_p >= 0.70) & (corr_c >= 0.85)
        uncorr_own |= p_mask & (own_p >= cfg.own_prob_protect_thresh) & (~strong_bleed)
    return peer_turn_frames, matched_bleed, uncorr_own, per_peer_masks


def _in_media_mask(
    victim_id: str,
    n_frames: int,
    hop_sec: float,
    sample_rate: int,
    active_ranges_samples: Mapping[str, tuple[int, int]] | None,
) -> np.ndarray:
    """Boolean mask of frames strictly within ``victim_id``'s live unpadded media."""
    if active_ranges_samples is None or victim_id not in active_ranges_samples:
        return np.ones(n_frames, dtype=bool)
    lo_s, hi_s = active_ranges_samples[victim_id]
    hop_samples = max(1, round(sample_rate * hop_sec))
    starts = np.arange(n_frames) * hop_samples
    return (starts >= max(0, lo_s)) & ((starts + hop_samples) <= max(0, hi_s))


@dataclass(frozen=True)
class _VictimPlan:
    """Where one victim's spans go and what fills them."""

    ranges: tuple[tuple[int, int], ...]
    bed: Samples | None
    fade_samples: int
    spans: tuple[OffSpeakerRoomToneSpan, ...]


def _plan_victim(victim_id: str, ctx: _RoomToneContext) -> _VictimPlan | None:
    cfg = ctx.cfg
    track = head(ctx.tracks[victim_id], ctx.total_samples)
    v_prof = ctx.prof_map[victim_id]
    if not v_prof.live:
        return None

    v_env, _ = normalized_frame_envelope(
        track, ctx.sample_rate, v_prof, hop_sec=cfg.hop_sec, win_sec=cfg.win_sec
    )
    n_frames = v_env.size
    v_db = envelope_to_db(v_env)
    in_media = _in_media_mask(
        victim_id, n_frames, cfg.hop_sec, ctx.sample_rate, ctx.active_ranges_samples
    )
    elevated = v_db >= _victim_room_offset_db(v_prof, v_db) + cfg.acoustic_over_room_margin_db
    peer_turn_frames, matched_bleed, uncorr_own, per_peer_masks = _collect_peer_bleed_signals(
        victim_id, v_prof, n_frames, ctx
    )
    if not np.any(peer_turn_frames & in_media & matched_bleed):
        return None

    min_event_frames = max(1, round(cfg.min_acoustic_event_sec / max(cfg.hop_sec, _NUM_GUARD)))
    pad_frames = max(0, round(cfg.acoustic_pad_sec / max(cfg.hop_sec, _NUM_GUARD)))
    min_frames = max(1, round(cfg.min_span_sec / max(cfg.hop_sec, _NUM_GUARD)))
    victim_uncorr = _filter_min_run_frames(
        elevated & (uncorr_own | (~matched_bleed)), min_event_frames
    )
    v_words = ctx.words_by_track.get(victim_id, ())
    word_block = _word_block_mask(v_words, n_frames, cfg.hop_sec, cfg.word_pad_sec)
    candidate = (
        in_media & peer_turn_frames & (~word_block) & (~_dilate_mask(victim_uncorr, pad_frames))
    )
    edges = np.flatnonzero(np.diff(np.concatenate(([0], candidate.astype(np.int8), [0]))))
    spans_idx = [
        (int(s), int(e))
        for s, e in zip(edges[0::2], edges[1::2], strict=True)
        if e - s >= min_frames and int(np.count_nonzero(matched_bleed[s:e])) >= min_event_frames
    ]
    if not spans_idx:
        return None

    excluded = elevated | peer_turn_frames | _word_block_mask(v_words, n_frames, cfg.hop_sec, 0.2)
    mode, bed = _resolve_victim_bed(victim_id, track, v_db, v_prof, in_media, excluded, ctx)
    ranges: list[tuple[int, int]] = []
    applied: list[OffSpeakerRoomToneSpan] = []
    for f0, f1 in spans_idx:
        s_sec = f0 * cfg.hop_sec
        e_sec = min(ctx.total_samples / ctx.sample_rate, f1 * cfg.hop_sec)
        i0, i1 = (
            max(0, round(s_sec * ctx.sample_rate)),
            min(ctx.total_samples, round(e_sec * ctx.sample_rate)),
        )
        if i1 <= i0:
            continue
        ranges.append((i0, i1))
        best_peer = max(
            per_peer_masks, key=lambda pid: int(np.count_nonzero(per_peer_masks[pid][f0:f1]))
        )
        applied.append(
            OffSpeakerRoomToneSpan(
                track_id=victim_id,
                peer_track_id=best_peer,
                start_sec=round(s_sec, 3),
                end_sec=round(e_sec, 3),
                mode=mode,
            )
        )
    return _VictimPlan(
        ranges=tuple(ranges),
        bed=bed,
        fade_samples=max(1, round(cfg.fade_sec * ctx.sample_rate)),
        spans=tuple(applied),
    )


def apply_off_speaker_room_tone_replacement(
    tracks: Mapping[str, Samples],
    words_by_track: Mapping[str, Sequence[WordLike]],
    sample_rate: int,
    *,
    raw_tracks: Mapping[str, Samples] | None = None,
    profiles: Mapping[str, LevelProfile] | None = None,
    room_tone_beds: Mapping[str, Samples] | None = None,
    couplings: Mapping[tuple[str, str], PairBleedCoupling] | None = None,
    active_ranges_samples: Mapping[str, tuple[int, int]] | None = None,
    config: OffSpeakerRoomToneConfig | None = None,
) -> tuple[dict[str, Samples], tuple[OffSpeakerRoomToneSpan, ...]]:
    """Plan post-ASR off-speaker room-tone replacement across de-bled dialogue tracks.

    Only confirmed multi-second stretches where a peer speaks uninterruptedly, the victim
    has zero non-suppressed recognized words, and uncorrelated acoustic energy is low
    (preserving victim laughs, breaths, and backchannels) are replaced. Writes nothing:
    returns the tracks, with each replaced one read through :class:`RoomToneTrack` over its
    input, and the replaced spans.
    """
    cfg = config or OffSpeakerRoomToneConfig()
    track_ids = list(tracks.keys())
    if len(track_ids) < 2 or sample_rate <= 0:
        return dict(tracks), ()
    total_samples = min(tracks[tid].size for tid in track_ids)
    if total_samples <= 0:
        return dict(tracks), ()

    detect_src = raw_tracks if raw_tracks is not None else tracks
    prof_map = resolve_profiles(detect_src, sample_rate, profiles)
    resolved_cpls = resolve_pair_couplings(
        detect_src, sample_rate, prof_map, total_samples, couplings=couplings
    )
    frames = total_samples // max(1, round(cfg.hop_sec * sample_rate))
    live = sum(1 for tid in track_ids if prof_map[tid].live)
    bytes_per_victim_plan = (192 << 20) + 600 * frames
    workers = ram_bounded_workers(live, bytes_per_victim_plan)
    sources = {tid: head(detect_src[tid], total_samples) for tid in track_ids}
    pairs = [
        (victim_id, peer_id)
        for victim_id in track_ids
        for peer_id in _compared_peers(
            victim_id, track_ids, prof_map, resolved_cpls, words_by_track
        )
    ]
    env_lags = pair_env_lags(sources, sample_rate, pairs, max_workers=workers)
    envelopes = track_envelopes(
        {tid: sources[tid] for pair in pairs for tid in pair},
        sample_rate,
        prof_map,
        FrameGrid(cfg.hop_sec, cfg.win_sec),
        max_workers=workers,
    )
    ctx = _RoomToneContext(
        track_ids=track_ids,
        tracks=tracks,
        detect_src=detect_src,
        words_by_track=words_by_track,
        prof_map=prof_map,
        couplings=resolved_cpls,
        room_tone_beds=room_tone_beds,
        active_ranges_samples=active_ranges_samples,
        total_samples=total_samples,
        sample_rate=sample_rate,
        cfg=cfg,
        env_lags=env_lags,
        envelopes=envelopes,
    )
    planned = map_in_order(track_ids, lambda tid: _plan_victim(tid, ctx), max_workers=workers)
    plans = dict(zip(track_ids, planned, strict=True))
    replaced: dict[str, Samples] = dict(tracks)
    applied_spans: list[OffSpeakerRoomToneSpan] = []
    for victim_id, plan in plans.items():
        if plan is None:
            continue
        replaced[victim_id] = RoomToneTrack(
            tracks[victim_id], plan.ranges, plan.bed, plan.fade_samples
        )
        applied_spans.extend(plan.spans)
    return replaced, tuple(applied_spans)
