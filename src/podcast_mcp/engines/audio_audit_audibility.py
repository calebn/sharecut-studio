"""Word-level audibility measurement, bleed classification, and flagged-word reports."""

from __future__ import annotations

import logging
import math
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines import audibility_reuse
from podcast_mcp.engines.analysis_policy import AnalysisPolicy
from podcast_mcp.engines.asr_timing import (
    ANOMALOUS_WORD_DURATION_REASON,
    word_duration_is_anomalous,
)
from podcast_mcp.engines.bleed_audibility_lag import copy_lag_at_timeline
from podcast_mcp.engines.lane_words import LaneTranscript, lanes_transcripts, word_timeline_window
from podcast_mcp.engines.pcm_cache import RMS_SAMPLE_RATE, TrackRmsCache, TrackRmsCacheSet
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.progress import ProgressReporter, resolve_progress_task
from podcast_mcp.util.tracks import dialogue_track_ids, track_audio_path

_LOG = logging.getLogger(__name__)

# Acoustic statuses that call for transcript suppression (used both for the flagged/
# bleed report and, via `word_targets`, for suggest-mode's suppression_recommendations).
_FLAGGED_STATUSES = ("inaudible", "bleed")

# Short words (about 40-100 ms) dilute in a span mean; read the loudest frame instead (#1594).
_SHORT_WORD_AUDIBILITY_MAX_SEC = 0.10
_SHORT_WORD_FRAME_SEC = 0.01
_MIN_WORD_RMS_DUR_SEC = 0.005


@dataclass(frozen=True, slots=True)
class _AudibilityContext:
    project: EpisodeProject
    st: SessionTimeline
    all_tracks: list[str]
    policy: AnalysisPolicy
    caches: TrackRmsCacheSet
    offsets: dict[str, float]
    floors: dict[str, float]
    speech_offsets: dict[str, float]
    inaudibility_floors: dict[str, float]
    defaults: EffectiveConfig

    def speech_if_quiet(
        self, tid: str, tl_start: float, tl_end: float, own_level: float | None
    ) -> float | None:
        if own_level is None or own_level >= self.floors.get(tid, -math.inf):
            return None
        from podcast_mcp.engines import audio_audit

        raw = audio_audit._speech_rms_for_track_at_timeline(
            self.project,
            tid,
            tl_start,
            tl_end,
            caches=self.caches,
            recorded_gain=False,
            defaults=self.defaults,
        )
        return None if raw is None else raw - self.speech_offsets.get(tid, 0.0)


def _classify_word_audibility(
    own_track_id: str,
    own_rms: float | None,
    track_rms: dict[str, float],
    *,
    policy: AnalysisPolicy,
    bleed_sources: Collection[str],
    voice_floors: dict[str, float],
    own_speech_level: float | None = None,
    inaudibility_floors: dict[str, float] | None = None,
) -> tuple[str, str | None]:
    """The acoustic verdict for one word window.

    A word is ``inaudible`` under its own track's voice floor and a mic is a bleed source
    only while it sounds above its own (``voice_floors``, effective dBFS per track; a
    track with no floor never judges a word inaudible).

    ``bleed`` needs a louder mic *and* a measured bleed path from that mic to this one
    (``bleed_sources``): a word quieter than another mic on a pair with no path is two
    people talking, not a copy, and keeps its own audibility (#774). A source mic's
    level is read at its copy lag (#1052). The levels stay in the row's
    ``track_rms_db`` for review.

    Bleed dominance uses full-band levels and floors. The inaudible verdict alone can use
    ``own_speech_level`` and ``inaudibility_floors`` (speech-band) so low-band room
    noise does not mask whispered speech (#1377).
    """
    if own_rms is None:
        return "inaudible", None

    dominant_tid = max(track_rms, key=lambda tid: track_rms.get(tid, -math.inf))
    dominant_rms = track_rms.get(dominant_tid, -math.inf)

    if dominant_tid != own_track_id and dominant_tid in bleed_sources:
        own_val = track_rms.get(own_track_id, own_rms)
        if dominant_rms - own_val >= policy.bleed_dominance_db and dominant_rms >= voice_floors.get(
            dominant_tid, -math.inf
        ):
            return "bleed", dominant_tid

    if own_rms < voice_floors.get(own_track_id, -math.inf):
        if (
            own_speech_level is not None
            and inaudibility_floors is not None
            and own_speech_level >= inaudibility_floors.get(own_track_id, -math.inf)
        ):
            return "audible", None
        return "inaudible", None

    return "audible", None


def _voice_offsets(track_ids: Collection[str], caches: TrackRmsCacheSet) -> dict[str, float]:
    """Fixed per-track offset (dB) onto the common voice scale (``live_reference_db``, #1495, #5629)."""
    return {
        tid: cache.profile.live_reference_db
        for tid in track_ids
        if (cache := caches.get(tid)) is not None
    }


def _voice_floors(
    track_ids: Collection[str], caches: TrackRmsCacheSet, offsets: dict[str, float]
) -> dict[str, float]:
    return {
        tid: cache.profile.audibility_floor_db - offsets.get(tid, 0.0)
        for tid in track_ids
        if (cache := caches.get(tid)) is not None
    }


def _speech_voice_offsets(track_ids: Collection[str], caches: TrackRmsCacheSet) -> dict[str, float]:
    return {
        tid: cache.speech_profile.live_reference_db
        for tid in track_ids
        if (cache := caches.get(tid)) is not None
    }


def _inaudibility_floors(
    track_ids: Collection[str], caches: TrackRmsCacheSet, speech_offsets: dict[str, float]
) -> dict[str, float]:
    return {
        tid: cache.speech_profile.audibility_floor_db - speech_offsets.get(tid, 0.0)
        for tid in track_ids
        if (cache := caches.get(tid)) is not None
    }


def _track_levels(
    project: EpisodeProject,
    track_ids: list[str],
    t_start: float,
    t_end: float,
    lags: dict[str, float],
    caches: TrackRmsCacheSet,
    offsets: dict[str, float],
    *,
    word_dur: float | None = None,
    defaults: EffectiveConfig,
) -> dict[str, float]:
    """Each track's level for a timeline window on the voice scale, a lagged source read later."""
    from podcast_mcp.engines import audio_audit

    use_peak = (
        word_dur is not None and _MIN_WORD_RMS_DUR_SEC < word_dur <= _SHORT_WORD_AUDIBILITY_MAX_SEC
    )
    levels: dict[str, float] = {}
    for tid in track_ids:
        lag = lags.get(tid, 0.0)
        win_start, win_end = t_start + lag, t_end + lag
        if use_peak:
            frame_levels = audio_audit.timeline_frame_levels_db(
                project,
                tid,
                win_start,
                win_end,
                frame_sec=_SHORT_WORD_FRAME_SEC,
                hop_sec=_SHORT_WORD_FRAME_SEC,
                caches=caches,
                recorded_gain=False,
                defaults=defaults,
            )
            if frame_levels is not None and frame_levels.size:
                levels[tid] = float(frame_levels.max()) - offsets.get(tid, 0.0)
                continue
        rms = audio_audit._rms_for_track_at_timeline(
            project, tid, win_start, win_end, caches=caches, recorded_gain=False, defaults=defaults
        )
        if rms is not None:
            levels[tid] = rms - offsets.get(tid, 0.0)
    return levels


def compute_word_audibility_map(
    project: EpisodeProject,
    *,
    track_id: str | None = None,
    policy: AnalysisPolicy | None = None,
    progress: ProgressReporter | None = None,
    caches: TrackRmsCacheSet | None = None,
    defaults: EffectiveConfig,
) -> list[dict[str, Any]]:
    """Per-word audibility across all dialogue tracks at each word's timeline window.

    The ``inaudible`` verdict alone compares speech-band level to a speech-band floor so
    low-band room noise does not mask whispered speech (#1377). Bleed dominance still
    uses full-band levels and floors.

    A ``bleed`` verdict needs a measured path from the louder mic into the word's own
    (``TrackRmsCacheSet.echo_pairs``), so it needs rendered stems for both mics.

    A path's source is read at its copy lag (``TrackRmsCacheSet.copy_path``): a remote
    participant's own track can trail their voice on an in-room mic, so at 0 lag their
    copy reads as the mic owner's word and an owner's word just after them reads as
    theirs (#1052). The lag can only take a word the 0-lag reading leaves with its owner
    when the word also carries the source's fine spectrum, at least the copy's
    likeness: during crosstalk a soft own word sits under a louder peer at the lag but
    sounds like its own speaker. Such a word keeps its 0-lag verdict, ``reason:
    unlike_copy``. ``copy_lag_ms`` reports the lags used.

    A track without a cache is read window by window from its clips, with the same
    samples a cache serves (#1560). Voice floors and mic paths come from the caches, so a
    set with no cache for a track cannot judge ``inaudible`` or ``bleed`` there.
    """
    from podcast_mcp.engines import audio_audit

    pol = policy or AnalysisPolicy.from_defaults(defaults=defaults)
    if pol.transcript_mode == "off":
        return []

    caches = (
        caches
        if caches is not None
        else audio_audit.build_track_rms_caches(project, defaults=defaults)
    )
    if track_id is not None:
        return audio_audit._measure_word_audibility(
            project, track_id, pol, progress, caches, defaults
        )
    return audibility_reuse.shared_rows(
        project,
        lanes_transcripts(project, dialogue_track_ids(project)),
        identity=caches.audio_identity,
        policy=pol,
        defaults=defaults,
        build=lambda: audio_audit._measure_word_audibility(
            project, None, pol, progress, caches, defaults
        ),
    )


def _unmeasured_word_row(
    tid: str, source_id: str | None, i: int, w: Any, status: str, reason: str
) -> dict[str, Any]:
    return {
        "track_id": tid,
        "source_id": source_id,
        "word_index": i,
        "text": w.text,
        "start": w.start,
        "end": w.end,
        "own_rms_db": None,
        "track_rms_db": {},
        "audibility_status": status,
        "dominant_track": None,
        "suppressed": w.suppressed,
        "reason": reason,
    }


def _short_or_anomalous_row(
    tid: str, tr: Any, i: int, w: Any, max_word_sec: float
) -> dict[str, Any] | None:
    # Degenerate ASR timestamps (start==end) never produce an RMS window.
    # Isolated junk -> inaudible/suppress. Sandwiched between normal-duration
    # neighbors -> deferred so merge keeps glue words (e.g. "what").
    if w.end <= w.start + _MIN_WORD_RMS_DUR_SEC:
        sandwiched = (
            i > 0
            and i < len(tr.words) - 1
            and tr.words[i - 1].end > tr.words[i - 1].start + _MIN_WORD_RMS_DUR_SEC
            and tr.words[i + 1].end > tr.words[i + 1].start + _MIN_WORD_RMS_DUR_SEC
        )
        return _unmeasured_word_row(
            tid,
            tr.source_id,
            i,
            w,
            "deferred" if sandwiched else "inaudible",
            "sandwiched_zero_duration_word" if sandwiched else "zero_duration_word",
        )

    word_dur = w.end - w.start
    if word_duration_is_anomalous(word_dur, max_word_sec):
        # Full-span mean RMS on stretched ASR tokens is unreliable (speech +
        # silence + peer talk). Do not suppress from that mean.
        return _unmeasured_word_row(
            tid, tr.source_id, i, w, "deferred", ANOMALOUS_WORD_DURATION_REASON
        )
    return None


def _measure_single_word(
    ctx: _AudibilityContext,
    lane: LaneTranscript,
    i: int,
    w: Any,
    steady_lags: dict[str, float],
    segment_lags: dict[str, Any],
) -> dict[str, Any] | None:
    from podcast_mcp.engines import audio_audit

    tl_span = word_timeline_window(ctx.st, lane, w.start, w.end)
    if tl_span is None:
        return None
    tl_start, tl_end = tl_span
    tid, tr = lane.track_id, lane.transcript
    paths = ctx.caches.leak_paths(tid)
    word_dur = w.end - w.start
    tl_mid = (tl_start + tl_end) / 2
    lags = {
        src: copy_lag_at_timeline(ctx.project, ctx.caches, src, tid, tl_mid, lag_steps=segment_lags)
        for src in steady_lags
    }
    track_rms = audio_audit._track_levels(
        ctx.project,
        ctx.all_tracks,
        tl_start,
        tl_end,
        lags,
        ctx.caches,
        ctx.offsets,
        word_dur=word_dur,
        defaults=ctx.defaults,
    )
    own_rms = track_rms.get(tid)
    own_speech = ctx.speech_if_quiet(tid, tl_start, tl_end, own_rms)
    status, dominant = audio_audit._classify_word_audibility(
        tid,
        own_rms,
        track_rms,
        policy=ctx.policy,
        bleed_sources=paths,
        voice_floors=ctx.floors,
        own_speech_level=own_speech,
        inaudibility_floors=ctx.inaudibility_floors,
    )
    unlike_copy = False
    if status == "bleed" and dominant in lags:
        at_zero = audio_audit._track_levels(
            ctx.project,
            ctx.all_tracks,
            tl_start,
            tl_end,
            {},
            ctx.caches,
            ctx.offsets,
            word_dur=word_dur,
            defaults=ctx.defaults,
        )
        zero_speech = ctx.speech_if_quiet(tid, tl_start, tl_end, at_zero.get(tid))
        zero = audio_audit._classify_word_audibility(
            tid,
            at_zero.get(tid),
            at_zero,
            policy=ctx.policy,
            bleed_sources=paths,
            voice_floors=ctx.floors,
            own_speech_level=zero_speech,
            inaudibility_floors=ctx.inaudibility_floors,
        )
        unlike_copy = zero[0] != "bleed" and not paths[dominant].carries(
            ctx.caches.copy_match(dominant, tid, tl_start, tl_end, lag_sec=lags[dominant])
        )
        if unlike_copy:
            status, dominant = zero

    entry: dict[str, Any] = {
        "track_id": tid,
        "source_id": tr.source_id,
        "word_index": i,
        "text": w.text,
        "start": w.start,
        "end": w.end,
        "own_rms_db": round(own_rms, 2) if own_rms is not None else None,
        "track_rms_db": {k: round(v, 2) for k, v in track_rms.items()},
        "audibility_status": status,
        "dominant_track": dominant,
        "suppressed": w.suppressed,
    }
    if steady_lags:
        entry["copy_lag_ms"] = {k: round(v * 1000) for k, v in lags.items()}
    if status == "inaudible":
        entry["reason"] = "below_audibility_threshold"
    elif status == "bleed":
        entry["reason"] = "cross_track_bleed"
    elif unlike_copy:
        entry["reason"] = "unlike_copy"
    return entry


def _measure_word_audibility(
    project: EpisodeProject,
    track_id: str | None,
    pol: AnalysisPolicy,
    progress: ProgressReporter | None,
    caches: TrackRmsCacheSet,
    defaults: EffectiveConfig,
) -> list[dict[str, Any]]:
    from podcast_mcp.engines import audio_audit

    st = SessionTimeline(project, frozen=True)
    out: list[dict[str, Any]] = []
    all_tracks = dialogue_track_ids(project)
    targets = [track_id] if track_id else all_tracks
    offsets = audio_audit._elevate_sparse_voice_offsets(
        project,
        st,
        all_tracks,
        caches,
        audio_audit._voice_offsets(all_tracks, caches),
        pol.max_word_audibility_sec,
    )
    speech_offsets = audio_audit._speech_voice_offsets(all_tracks, caches)
    ctx = _AudibilityContext(
        project=project,
        st=st,
        all_tracks=all_tracks,
        policy=pol,
        caches=caches,
        offsets=offsets,
        floors=audio_audit._voice_floors(all_tracks, caches, offsets),
        speech_offsets=speech_offsets,
        inaudibility_floors=audio_audit._inaudibility_floors(all_tracks, caches, speech_offsets),
        defaults=defaults,
    )
    lanes = lanes_transcripts(project, targets)
    total_words = sum(len(lane.transcript.words) for lane in lanes)

    with resolve_progress_task(
        "audibility",
        "Analyzing word audibility",
        total=total_words or None,
        prefer_parent=False,
        progress=progress,
    ) as task:
        done = 0

        def _tick() -> None:
            if done % 50 == 0 or done == total_words:
                task.advance_to(done, total=total_words)

        for lane in lanes:
            tid, tr = lane.track_id, lane.transcript
            paths = caches.leak_paths(tid)
            steady_lags = {src: path.lag_sec for src, path in paths.items() if path.lag_sec}
            segment_lags = {src: caches.lane_lag_steps(project, src) for src in steady_lags}
            for i, w in enumerate(tr.words):
                row = _short_or_anomalous_row(tid, tr, i, w, pol.max_word_audibility_sec)
                if row is None:
                    row = _measure_single_word(ctx, lane, i, w, steady_lags, segment_lags)
                if row is not None:
                    out.append(row)
                done += 1
                _tick()
    return out


def list_bleed_words(
    project: EpisodeProject,
    *,
    track_id: str | None = None,
    policy: AnalysisPolicy | None = None,
    defaults: EffectiveConfig,
) -> list[dict[str, Any]]:
    from podcast_mcp.engines import audio_audit

    return [
        row
        for row in audio_audit.compute_word_audibility_map(
            project, track_id=track_id, policy=policy, defaults=defaults
        )
        if row["audibility_status"] == "bleed"
    ]


def list_flagged_words(
    project: EpisodeProject,
    *,
    track_id: str | None = None,
    policy: AnalysisPolicy | None = None,
    progress: ProgressReporter | None = None,
    caches: TrackRmsCacheSet | None = None,
    defaults: EffectiveConfig,
) -> list[dict[str, Any]]:
    from podcast_mcp.engines import audio_audit

    return [
        row
        for row in audio_audit.compute_word_audibility_map(
            project,
            track_id=track_id,
            policy=policy,
            progress=progress,
            caches=caches,
            defaults=defaults,
        )
        if row["audibility_status"] in _FLAGGED_STATUSES
    ]


def _track_has_gate(project: EpisodeProject, track_id: str) -> bool:
    chain = next((c for c in project.processing_chains if c.track_id == track_id), None)
    if not chain:
        return False
    return any(e.effect == "agate" and not e.bypass for e in chain.effects)


def _probe_low_audibility_rms(
    project: EpisodeProject,
    lane: LaneTranscript,
    w: Any,
    st: SessionTimeline,
    proc_cache: TrackRmsCache | None,
    caches: TrackRmsCacheSet,
    floor_db: float | None,
    defaults: EffectiveConfig,
) -> tuple[bool, float | None, float | None]:
    """Read word RMS and voice floor for ``list_low_audibility_words``."""
    from podcast_mcp.engines import audio_audit

    tid = lane.track_id
    word_dur = w.end - w.start
    if proc_cache is not None:
        tl_span = word_timeline_window(st, lane, w.start, w.end)
        if tl_span is None:
            return False, None, floor_db
        if _MIN_WORD_RMS_DUR_SEC < word_dur <= _SHORT_WORD_AUDIBILITY_MAX_SEC:
            frame_levels = audio_audit.timeline_frame_levels_db(
                project,
                tid,
                tl_span[0],
                tl_span[1],
                frame_sec=_SHORT_WORD_FRAME_SEC,
                hop_sec=_SHORT_WORD_FRAME_SEC,
                caches=caches,
                defaults=defaults,
            )
            if frame_levels is not None and frame_levels.size:
                return True, float(frame_levels.max()), floor_db
        return True, proc_cache.rms_db(tl_span[0], tl_span[1]), floor_db

    try:
        path = track_audio_path(project, tid)
        rms = audio_audit.measure_window_rms_db(path, w.start, w.end)
        if floor_db is None:
            floor_db = audio_audit.file_level_profile(
                path, sample_rate=RMS_SAMPLE_RATE
            ).audibility_floor_db
        return True, rms, floor_db
    except Exception:
        _LOG.debug("Word RMS probe failed for %s", tid, exc_info=True)
        return False, None, floor_db


def list_low_audibility_words(
    project: EpisodeProject,
    *,
    track_id: str | None = None,
    progress: ProgressReporter | None = None,
    caches: TrackRmsCacheSet | None = None,
    defaults: EffectiveConfig,
) -> list[dict[str, Any]]:
    """Flag transcript words whose timeline windows are under their track's voice floor."""
    from podcast_mcp.engines import audio_audit

    caches = (
        caches
        if caches is not None
        else audio_audit.build_track_rms_caches(project, defaults=defaults)
    )
    st = SessionTimeline(project, frozen=True)
    out: list[dict[str, Any]] = []
    tracks = [track_id] if track_id else dialogue_track_ids(project)
    lanes = lanes_transcripts(project, tracks)
    total_words = sum(len([w for w in lane.transcript.words if not w.suppressed]) for lane in lanes)

    with resolve_progress_task(
        "low-audibility",
        "Scanning low audibility",
        total=total_words or None,
        prefer_parent=False,
        progress=progress,
    ) as task:
        done = 0

        def _tick() -> None:
            if done % 50 == 0 or done == total_words:
                task.advance_to(done, total=total_words)

        for lane in lanes:
            tid, tr = lane.track_id, lane.transcript
            proc_cache = caches.get(tid)
            floor_db: float | None = proc_cache.profile.audibility_floor_db if proc_cache else None
            for i, w in enumerate(tr.words):
                if w.suppressed:
                    continue
                ok, rms, floor_db = _probe_low_audibility_rms(
                    project, lane, w, st, proc_cache, caches, floor_db, defaults
                )
                done += 1
                _tick()
                if not ok or rms is None or floor_db is None or rms >= floor_db:
                    continue
                ctx_before = " ".join(
                    x.text for x in tr.words[max(0, i - 3) : i] if not x.suppressed
                )
                ctx_after = " ".join(
                    x.text for x in tr.words[i + 1 : min(len(tr.words), i + 4)] if not x.suppressed
                )
                out.append(
                    {
                        "track_id": tid,
                        "source_id": tr.source_id,
                        "word_index": i,
                        "text": w.text,
                        "start": w.start,
                        "end": w.end,
                        "rms_db": round(rms, 2),
                        "threshold_db": round(floor_db, 2),
                        "context_before": ctx_before,
                        "context_after": ctx_after,
                        "reason": "below_audibility_threshold",
                    }
                )

    return out
