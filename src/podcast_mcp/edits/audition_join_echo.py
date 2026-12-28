"""Audition hypotheses measured from audio: speech cut at a join, and same-room echo."""

from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Iterator, Mapping
from statistics import median
from typing import Any, Literal

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.audition_hypotheses import _clock_window, _hypothesis
from podcast_mcp.edits.join_speech import SpeechCrossing, speech_crossings_in_window
from podcast_mcp.edits.trim_suggestion import check_suggested_trim
from podcast_mcp.engines.bleed_echo import EchoConfig, EchoPairProfile, echo_profiles
from podcast_mcp.engines.bleed_echo_window import echo_profiles_from_windows
from podcast_mcp.engines.clips_ops import is_session_join
from podcast_mcp.engines.window_render import RenderedLaneWindow
from podcast_mcp.models import EditMode, EpisodeProject
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.tracks import dialogue_track_ids

_SKIP_ECHO: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "_audition_skip_echo", default=False
)


@contextlib.contextmanager
def skip_echo_hypotheses() -> Iterator[None]:
    """Skip stem echo-profile scans inside ``build_audition_context`` (e.g., suggested compare side)."""
    token = _SKIP_ECHO.set(True)
    try:
        yield
    finally:
        _SKIP_ECHO.reset(token)


JOIN_LISTEN_PAD_SEC = 1.0


def _speech_cut_fix(c: SpeechCrossing, session_join: bool) -> dict[str, Any]:
    """The one command that restores the clipped audio, as arguments an agent can pass."""
    return {
        "tool": "trim_clip_edge_tool",
        "clip_id": c.clip_id,
        "edge": "in" if c.direction == "clipped_onset" else "out",
        "source_sec": round(c.suggested_source_sec, 3),
        "mode": (EditMode.RIPPLE if session_join else EditMode.GAP).value,
    }


def _speech_cut_meaning(
    c: SpeechCrossing,
    session_join: bool,
    suggested_sec: float | None = None,
    held: list[str] | None = None,
) -> str:
    suggested_sec = c.suggested_source_sec if suggested_sec is None else suggested_sec
    onset = c.direction == "clipped_onset"
    edge = "starts" if onset else "ends"
    where = (
        f"voice from source {c.voice_edge_source_sec:.2f}s, clip in-point {c.cut_source_sec:.2f}s"
        if onset
        else f"voice to source {c.voice_edge_source_sec:.2f}s, clip out-point {c.cut_source_sec:.2f}s"
    )
    head = (
        f"{c.track_id}: clip {edge} {c.removed_ms:.0f} ms "
        f"{'into' if onset else 'before the end of'} voiced speech ({where})"
    )
    if c.asr_disagrees:
        words = []
        if c.asr_prev_word is not None and c.asr_prev_end_sec is not None:
            words.append(f"'{c.asr_prev_word}' ends {c.asr_prev_end_sec:.2f}s")
        if c.asr_next_word is not None and c.asr_next_start_sec is not None:
            words.append(f"'{c.asr_next_word}' starts {c.asr_next_start_sec:.2f}s")
        lag = f", {c.asr_lag_ms:.0f} ms off the voice edge" if c.asr_lag_ms is not None else ""
        asr = f"; the transcript puts the cut between words ({'; '.join(words) or 'no word nearby'}{lag}): word times disagree with the audio here"
    else:
        asr = "; a transcript word covers the cut"
    move = (
        f"trim the in-point back to {suggested_sec:.2f}s"
        if onset
        else f"extend the out-point to {suggested_sec:.2f}s"
    )
    scope = (
        " on every track (trim_clip_edge_tool mode=ripple; this join is a session-wide cut,"
        " so every track's edge moves with it)"
        if session_join
        else f" on clip {c.clip_id} (trim_clip_edge_tool mode=gap; this edge is track-local,"
        " so only it moves; use mode=ripple when the next clip leaves no room)"
    )
    advice = (
        f"speech_crosses_cut: {head}{asr}. {move}{scope}, or move the cut to a handoff silence."
    )
    if held:
        advice += (
            f" The trim's own audio check holds this edge ({'; '.join(held)}) and no edge with"
            " a little more air passes: listen with play_audio_tool, then apply it with"
            " override_audio_checks=true, or move the cut to a handoff silence."
        )
    return advice


@batch_scope()
def _speech_cut_hypotheses(
    project: EpisodeProject,
    track_ids: list[str],
    timeline_start: float,
    timeline_end: float,
    *,
    defaults: EffectiveConfig,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for c in speech_crossings_in_window(project, track_ids, timeline_start, timeline_end):
        edge: Literal["in", "out"] = "in" if c.direction == "clipped_onset" else "out"
        session_join = is_session_join(project, c.join_timeline_sec, edge)
        fix = _speech_cut_fix(c, session_join)
        checked = check_suggested_trim(
            project,
            clip_id=c.clip_id,
            edge=edge,
            source_sec=c.suggested_source_sec,
            mode=EditMode(fix["mode"]),
            defaults=defaults,
        )
        fix["source_sec"] = round(checked.source_sec, 3)
        out.append(
            _hypothesis(
                "speech_crosses_cut",
                tracks=[c.track_id],
                window=_clock_window(
                    max(0.0, c.join_timeline_sec - JOIN_LISTEN_PAD_SEC),
                    c.join_timeline_sec + JOIN_LISTEN_PAD_SEC,
                ),
                evidence={
                    **c.to_dict(),
                    "session_join": session_join,
                    "fix": fix,
                    "fix_check": checked.to_dict(),
                },
                meaning=_speech_cut_meaning(
                    c, session_join, checked.source_sec, checked.held or None
                ),
            )
        )
    return out


def _echo_meaning(p: EchoPairProfile) -> str:
    lag = p.lag_phrase()
    level = f"{p.level_db:.0f} dB down" if p.level_db is not None else "at an unmeasured level"
    example = f" (e.g. {p.examples[0]:.1f}s)" if p.examples else ""
    return (
        f"echo_risk: {p.bleed_track_id} carries {p.source_track_id}'s voice {level} at {lag} "
        f"in {p.consistent_frames} of {p.copy_frames} correlated frames over timeline "
        f"{p.span_start:.0f}-{p.span_end:.0f}s{example}: same-room bleed doubles "
        f"{p.source_track_id} in the mix. Inspect verified removal and retained-bleed alignment "
        f"(podcast-mute-bleed) or check mic placement."
    )


def _profiles_with_rendered_fallback(
    project: EpisodeProject,
    timeline_start: float,
    timeline_end: float,
    *,
    config: EchoConfig,
    rendered_lanes: Mapping[str, RenderedLaneWindow] | None,
    defaults: EffectiveConfig,
) -> tuple[list[EchoPairProfile], bool]:
    """Read fresh-stem echo profiles, falling back to ``rendered_lanes`` when stems are stale."""
    profiles, skipped = echo_profiles(
        project,
        start_sec=timeline_start,
        end_sec=timeline_end,
        config=config,
        defaults=defaults,
    )
    if not skipped or not rendered_lanes:
        return profiles, bool(skipped)
    dialogue_ids = set(dialogue_track_ids(project))
    windows = {
        tid: (lane.path, lane.start, lane.end)
        for tid, lane in rendered_lanes.items()
        if tid in dialogue_ids and lane.path.is_file()
    }
    if len(windows) < 2:
        return profiles, True
    window_profiles = echo_profiles_from_windows(windows, project=project, config=config)
    if not window_profiles:
        return profiles, True
    measured_pairs = {(p.source_track_id, p.bleed_track_id) for p in profiles}
    merged = [
        *profiles,
        *(
            p
            for p in window_profiles
            if (p.source_track_id, p.bleed_track_id) not in measured_pairs
        ),
    ]
    covered = {p.source_track_id for p in window_profiles} | {
        p.bleed_track_id for p in window_profiles
    }
    still_skipped = any(tid not in covered for tid in skipped)
    return merged, still_skipped


def _echo_hypotheses(
    project: EpisodeProject,
    window: dict[str, Any],
    timeline_start: float,
    timeline_end: float,
    *,
    rendered_lanes: Mapping[str, RenderedLaneWindow] | None = None,
    defaults: EffectiveConfig,
) -> tuple[list[dict[str, Any]], bool]:
    """``echo_risk`` per directed mic pair, and whether any dialogue track remained unmeasured."""
    if _SKIP_ECHO.get():
        return [], False
    cfg = EchoConfig()
    profiles, skipped = _profiles_with_rendered_fallback(
        project,
        timeline_start,
        timeline_end,
        config=cfg,
        rendered_lanes=rendered_lanes,
        defaults=defaults,
    )
    out = [
        _hypothesis(
            "echo_risk",
            tracks=[p.source_track_id, p.bleed_track_id],
            window=window,
            evidence=p.to_dict(cfg),
            meaning=_echo_meaning(p),
        )
        for p in profiles
        if p.echo_risk(cfg)
    ]
    local_config = EchoConfig(
        measure_long_delays=True,
        analysis_span_sec=min(60.0, max(30.0, timeline_end - timeline_start)),
    )
    local_profiles, local_skipped = _profiles_with_rendered_fallback(
        project,
        timeline_start,
        timeline_end,
        config=local_config,
        rendered_lanes=rendered_lanes,
        defaults=defaults,
    )
    for profile in local_profiles:
        local_rows = [
            row
            for row in profile.long_delay_regions
            if row.start < timeline_end and row.end > timeline_start
        ]
        supported = [row for row in local_rows if row.supported and row.lag_ms is not None]
        lags = [row.lag_ms for row in supported if row.lag_ms is not None]
        if not lags or not any(abs(lag) > 10 for lag in lags):
            continue
        evidence = profile.to_dict(local_config)
        evidence["long_delay_regions"] = [
            row.to_dict() for row in supported[: local_config.max_examples]
        ]
        evidence["long_delay_summary"] = {
            "measured_windows": len(local_rows),
            "supported_windows": len(supported),
            "lag_ms": median(lags),
            "owner_absence_proven": False,
        }
        out.append(
            _hypothesis(
                "retained_bleed_misalignment",
                tracks=[profile.source_track_id, profile.bleed_track_id],
                window=window,
                evidence=evidence,
            )
        )
    return out, bool(skipped or local_skipped)
