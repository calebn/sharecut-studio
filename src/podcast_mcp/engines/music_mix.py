"""Loudness staging, acoustic speech-activity detection, and envelope composition for music mix.

Keeps ``pipeline/steps.py::mix_with_music`` thin and isolates the pure/audio math:
- Dialogue loudness reference (energy mean of audible dialogue stems + output gain).
- Track-relative acoustic speech-span fallback where a dialogue recording has no transcript.
- Idempotent source-media loudness staging of music/intro/outro tracks to ``mix.music_under_vo_db``
  and ``mix.duck_db`` (preserving ``track.fader_db`` for user trim).
- Envelope composition combining proportional whole-stem fades (``mix:fade:``) with automatic
  speech ducking (``mix:duck:g:`` / ``mix:duck:b:``), while leaving explicit ``ApplyDucking``
  dips (``duck:g:`` / ``duck:b:``) and user-authored points untouched.
"""

from __future__ import annotations

import logging
import math
import wave
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np

from podcast_mcp.engines.ducking import (
    BASE_PREFIX,
    DEFAULT_ATTACK_SEC,
    DEFAULT_HOLD_SEC,
    DEFAULT_MIN_GAP_SEC,
    DEFAULT_RELEASE_SEC,
    GENERATED_PREFIX,
    MIX_DUCK_BASE_PREFIX,
    MIX_DUCK_GENERATED_PREFIX,
    DuckingParams,
    EnvPoint,
    dialogue_activity,
    parse_lowered,
    plan_envelope,
    unread_ranges,
)
from podcast_mcp.engines.envelope_fades import merge_fades
from podcast_mcp.engines.envelope_ids import DIP_SEAM_PREFIX, is_pristine
from podcast_mcp.engines.level_profile import (
    LEVEL_FRAME_SEC,
    VOICE_FLOOR_OVER_ROOM_DB,
    LevelProfile,
    frame_levels_db,
    room_floor_db,
    speech_level_db,
)
from podcast_mcp.engines.play_audit import stem_fingerprint, stem_matches
from podcast_mcp.engines.ranges import merge_timeline_ranges
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    EpisodeProject,
    Track,
    TrackRole,
)
from podcast_mcp.models.pending_ops import ENVELOPE_POINTS_MAX
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB
from podcast_mcp.util.intervals import intersect_intervals
from podcast_mcp.util.progress import raise_if_cancel_requested
from podcast_mcp.util.project_state import current_cancel_check
from podcast_mcp.util.tracks import SEGMENT_SOURCE_PREFIX, stem_path, track_audio_path
from podcast_mcp.util.wav import open_wav
from podcast_mcp.util.wav_pcm import decode_integer_pcm_mono

log = logging.getLogger("podcast_mcp.engines.music_mix")

DEFAULT_MUSIC_UNDER_VO_DB = -18.0
DEFAULT_DUCK_DEPTH_DB = -10.0
DEFAULT_DIALOGUE_TARGET_LUFS = -20.0
MIN_STAGE_GAIN_DB = -60.0
MAX_STAGE_GAIN_DB = 24.0
_SPEECH_MERGE_GAP_SEC = 0.15
_SPEECH_MIN_RUN_SEC = 0.05
_LOUD_PERCENTILE = 99.0
_QUIET_PERCENTILE = 2.0
_MIN_LIVE_SEC = 0.05
_FLAT_EPS = 1e-9


class DialogueLoudness(NamedTuple):
    """Dialogue reference loudness in LUFS, or None when staging should be skipped."""

    lufs: float | None
    measured: bool


class DialogueActivity(NamedTuple):
    """Speech intervals across audible dialogue tracks plus continuous-speech indicator."""

    spans: list[tuple[float, float]]
    continuous_speech: bool


class MusicMixReport(NamedTuple):
    """Counters returned by :func:`prepare_music_tracks` for step summaries and reuse."""

    music_envelopes: int
    duck_stale: int
    legacy_replaced: int
    stems_rendered: int


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    out = float(value)
    return out if math.isfinite(out) else None


def _finite_float(value: Any, fallback: float) -> float:
    parsed = _finite_number(value)
    return fallback if parsed is None else parsed


def extract_integrated_lufs(report: Any) -> tuple[float | None, bool]:
    """Return ``(integrated_lufs, is_unmeasurable_real_audio)`` from a loudness report.

    Guards against ``None``, non-numeric mock returns, ``bool``, non-finite numbers, and the
    EBU R128 ungated sentinel (``integrated_threshold_lufs > integrated_lufs``, produced for
    digital silence or clips shorter than one 400 ms momentary block).
    """
    if report is None:
        return None, False
    raw_lufs: Any
    raw_thresh: Any
    if isinstance(report, Mapping):
        raw_lufs = report.get("integrated_lufs")
        raw_thresh = report.get("integrated_threshold_lufs")
    else:
        raw_lufs = getattr(report, "integrated_lufs", None)
        raw_thresh = getattr(report, "integrated_threshold_lufs", None)
    lufs = _finite_number(raw_lufs)
    if lufs is None:
        return None, False
    thresh = _finite_number(raw_thresh)
    if thresh is not None and thresh > lufs:
        return None, True
    return lufs, False


def _audible_dialogue_tracks(project: EpisodeProject, rendered: Mapping[str, Any]) -> list[Track]:
    return [
        track
        for track in project.tracks
        if track.role == TrackRole.DIALOGUE and not track.muted and track.id in rendered
    ]


def _plays_only_segments(project: EpisodeProject, track_id: str) -> bool:
    names = [clip.source_id or "" for clip in project.clips if clip.track_id == track_id]
    return bool(names) and all(name.startswith(SEGMENT_SOURCE_PREFIX) for name in names)


def measure_dialogue_lufs(
    project: EpisodeProject,
    rendered: Mapping[str, Any],
    eng: Any,
    defaults: Mapping[str, Any],
) -> DialogueLoudness:
    """Measure combined effective loudness (LUFS) of unmuted dialogue stems.

    Returns ``DialogueLoudness(None, False)`` when there are no audible dialogue tracks or
    when the engine yields no numeric loudness measurement (e.g. mocked engine). Falls back
    to ``balance.dialogue_lufs`` only when real dialogue audio was unmeasurable (silent or
    shorter than one 400 ms EBU R128 block).
    """
    dialogue_tracks = _audible_dialogue_tracks(project, rendered)
    if not dialogue_tracks:
        return DialogueLoudness(None, False)
    # A lane of a saved segment can hold the music of a voice-over.
    dialogue_tracks = [
        track for track in dialogue_tracks if not _plays_only_segments(project, track.id)
    ] or dialogue_tracks
    measured_values: list[float] = []
    saw_silent_real = False
    for track in dialogue_tracks:
        stem = Path(str(rendered[track.id]))
        if not stem.is_file():
            continue
        lufs, silent_real = extract_integrated_lufs(eng.measure_loudness_full(stem))
        if lufs is not None:
            measured_values.append(lufs + track.output_gain_db)
        elif silent_real:
            saw_silent_real = True
    if measured_values:
        mean_power = sum(10.0 ** (val / 10.0) for val in measured_values) / len(measured_values)
        return DialogueLoudness(10.0 * math.log10(mean_power), True)
    if saw_silent_real:
        balance_cfg = defaults.get("balance", {})
        fallback = _finite_float(
            balance_cfg.get("dialogue_lufs") if isinstance(balance_cfg, Mapping) else None,
            DEFAULT_DIALOGUE_TARGET_LUFS,
        )
        return DialogueLoudness(fallback, False)
    return DialogueLoudness(None, False)


def detect_wav_speech_spans(path: Path) -> tuple[list[tuple[float, float]], bool]:
    """Detect active speech spans in a PCM WAV using track-relative ``LevelProfile`` floors.

    Returns ``(spans, continuous_uncontrasted)``. When the recording has no quiet/speech
    contrast (for example a constant-amplitude continuous tone), ``spans`` is empty and
    ``continuous_uncontrasted`` is True so callers can keep envelopes clean while still
    staging music under continuous voice.
    """
    if not path.is_file():
        return [], False
    try:
        with open_wav(path) as reader:
            width = reader.getsampwidth()
            channels = reader.getnchannels()
            sample_rate = reader.getframerate()
            raw = reader.readframes(reader.getnframes())
    except (OSError, EOFError, wave.Error, ValueError):
        return [], False
    if sample_rate <= 0 or width not in (1, 2, 3, 4) or channels < 1 or not raw:
        return [], False
    samples = decode_integer_pcm_mono(raw, width=width, channels=channels)
    if samples.size == 0:
        return [], False
    levels = frame_levels_db(samples, sample_rate)
    if levels.size == 0:
        return [], False
    live = levels[levels > DIGITAL_SILENCE_DB]
    speech_db = speech_level_db(levels, min_live_sec=_MIN_LIVE_SEC)
    if speech_db is None or live.size == 0:
        return [], False
    loud_db = float(np.percentile(live, _LOUD_PERCENTILE))
    quiet_db = room_floor_db(levels, percentile=_QUIET_PERCENTILE)
    profile = LevelProfile(room_db=quiet_db, speech_db=speech_db, loud_db=loud_db)
    if not profile.has_contrast:
        return [], True
    active_floor = max(profile.voice_floor_db, quiet_db + VOICE_FLOOR_OVER_ROOM_DB)
    active = levels >= active_floor
    return _runs_from_mask(active, LEVEL_FRAME_SEC), False


def _runs_from_mask(active: np.ndarray, frame_sec: float) -> list[tuple[float, float]]:
    raw_spans: list[tuple[float, float]] = []
    start_idx: int | None = None
    for idx, is_active in enumerate(active.tolist()):
        if is_active and start_idx is None:
            start_idx = idx
        elif not is_active and start_idx is not None:
            raw_spans.append((start_idx * frame_sec, idx * frame_sec))
            start_idx = None
    if start_idx is not None:
        raw_spans.append((start_idx * frame_sec, len(active) * frame_sec))
    if not raw_spans:
        return []
    merged: list[tuple[float, float]] = [raw_spans[0]]
    for start, end in raw_spans[1:]:
        prev_start, prev_end = merged[-1]
        if start - prev_end < _SPEECH_MERGE_GAP_SEC:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return [(s, e) for s, e in merged if e - s >= _SPEECH_MIN_RUN_SEC]


def detect_dialogue_speech_spans(
    project: EpisodeProject, rendered: Mapping[str, Any]
) -> DialogueActivity:
    """Return active dialogue speech spans.

    They are those of the transcript's words, and those heard in the stem where a recording has
    no transcript, or everywhere when no transcript has words.
    """
    dialogue_tracks = _audible_dialogue_tracks(project, rendered)
    if not dialogue_tracks:
        return DialogueActivity([], False)
    spans = dialogue_activity(project, [t.id for t in dialogue_tracks])
    if spans:
        for track in dialogue_tracks:
            if unread := unread_ranges(project, track.id):
                # A stem without contrast is as likely room noise as speech, so it adds nothing.
                heard, _continuous = detect_wav_speech_spans(Path(str(rendered[track.id])))
                spans.extend(intersect_intervals(heard, unread))
        return DialogueActivity(merge_timeline_ranges(sorted(spans)), False)
    continuous = False
    for track in dialogue_tracks:
        track_spans, is_continuous = detect_wav_speech_spans(Path(str(rendered[track.id])))
        spans.extend(track_spans)
        continuous = continuous or is_continuous
    if spans:
        return DialogueActivity(merge_timeline_ranges(sorted(spans)), False)
    return DialogueActivity([], continuous)


def _has_explicit_ducking(points: Sequence[EnvPoint]) -> bool:
    return any(point.id.startswith((GENERATED_PREFIX, BASE_PREFIX)) for point in points)


def _has_overlapping_speech(spans: Sequence[tuple[float, float]], dur: float) -> bool:
    return dur > 0.0 and any(
        math.isfinite(start) and math.isfinite(end) and min(end, dur) > max(start, 0.0)
        for start, end in spans
    )


def _restore_mix_duck(points: Sequence[EnvPoint]) -> list[EnvPoint]:
    """Strip pristine ``mix:duck:g:`` and dip seam points and restore ``mix:duck:b:`` points to base."""
    out: list[EnvPoint] = []
    for point in points:
        if any(
            is_pristine(prefix, *point) for prefix in (MIX_DUCK_GENERATED_PREFIX, DIP_SEAM_PREFIX)
        ):
            continue
        if point.id.startswith(MIX_DUCK_BASE_PREFIX):
            parsed = parse_lowered(point.id)
            if parsed is not None:
                original_id, original_val, written_val = parsed
                restored_val = (
                    original_val if abs(point.value - written_val) <= _FLAT_EPS else point.value
                )
                out.append(EnvPoint(original_id, point.time, restored_val))
                continue
        out.append(point)
    return out


def _tag_mix_duck(points: Sequence[EnvPoint]) -> list[EnvPoint]:
    out: list[EnvPoint] = []
    for point in points:
        if point.id.startswith(GENERATED_PREFIX):
            out.append(
                EnvPoint(
                    MIX_DUCK_GENERATED_PREFIX + point.id[len(GENERATED_PREFIX) :],
                    point.time,
                    point.value,
                )
            )
        elif point.id.startswith(BASE_PREFIX):
            out.append(
                EnvPoint(
                    MIX_DUCK_BASE_PREFIX + point.id[len(BASE_PREFIX) :],
                    point.time,
                    point.value,
                )
            )
        else:
            out.append(point)
    return out


def compose_music_envelope(
    current_points: Sequence[EnvPoint],
    dur: float,
    fade_in: float,
    fade_out: float,
    *,
    speech_spans: Sequence[tuple[float, float]],
    duck_db: float,
    has_dialogue: bool,
) -> tuple[list[EnvPoint], int, int, bool]:
    """Merge whole-stem fades and (when no explicit ``ApplyDucking`` exists) automatic ducking.

    Returns ``(points, replaced_under_duck, replaced_legacy, auto_duck_applied)``.
    """
    if _has_explicit_ducking(current_points):
        merged = merge_fades(current_points, dur, fade_in, fade_out)
        return merged.points, merged.replaced_under_duck, merged.replaced_legacy, False
    restored = _restore_mix_duck(current_points)
    merged = merge_fades(restored, dur, fade_in, fade_out)
    points = merged.points
    auto_duck_applied = False
    if has_dialogue and speech_spans and duck_db < 0.0 and dur > 0.0:
        params = DuckingParams(
            depth_db=duck_db,
            attack_sec=DEFAULT_ATTACK_SEC,
            hold_sec=DEFAULT_HOLD_SEC,
            release_sec=DEFAULT_RELEASE_SEC,
            min_gap_sec=DEFAULT_MIN_GAP_SEC,
        )
        try:
            plan = plan_envelope(speech_spans, points, params, dur, max_points=ENVELOPE_POINTS_MAX)
        except CodedValueError:
            log.warning("Automatic music ducking skipped: envelope point cap exceeded")
        else:
            if plan.regions:
                points = _tag_mix_duck(plan.points)
                auto_duck_applied = True
    return points, merged.replaced_under_duck, merged.replaced_legacy, auto_duck_applied


def stage_music_track_gain(
    project: EpisodeProject,
    track: Track,
    eng: Any,
    dialogue_lufs: float,
    mix_cfg: Mapping[str, Any],
    *,
    apply_unducked_headroom: bool,
    explicit_ducking: bool = False,
) -> bool:
    """Measure un-enveloped source media and stage ``track.gain_db`` idempotently.

    Preserves ``track.fader_db`` untouched. Returns True when ``track.gain_db`` changed.
    When ``explicit_ducking`` is True, stages unducked unity to ``dialogue_lufs`` so
    explicit ``ApplyDucking`` dips (default ``mix.music_under_vo_db`` or custom ``depth_db``)
    land at ``dialogue_lufs + depth_db`` without double-attenuating.
    """
    if track.media is None:
        return False
    source_path = track_audio_path(project, track.id)
    if not source_path.is_file():
        return False
    music_lufs, _ = extract_integrated_lufs(eng.measure_loudness_full(source_path))
    if music_lufs is None:
        return False
    if explicit_ducking:
        target_unducked_lufs = dialogue_lufs
    else:
        music_under_vo_db = _finite_float(
            mix_cfg.get("music_under_vo_db"), DEFAULT_MUSIC_UNDER_VO_DB
        )
        duck_db = min(0.0, _finite_float(mix_cfg.get("duck_db"), DEFAULT_DUCK_DEPTH_DB))
        target_under_vo_lufs = dialogue_lufs + music_under_vo_db
        target_unducked_lufs = (
            target_under_vo_lufs - duck_db
            if apply_unducked_headroom and duck_db < 0.0
            else target_under_vo_lufs
        )
    desired_gain_db = round(
        max(MIN_STAGE_GAIN_DB, min(MAX_STAGE_GAIN_DB, target_unducked_lufs - music_lufs)),
        2,
    )
    if track.gain_db == desired_gain_db:
        return False
    track.gain_db = desired_gain_db
    return True


def _write_volume_envelope(
    project: EpisodeProject, track_id: str, points: list[AutomationPoint]
) -> None:
    current = project.volume_envelope_for(track_id)
    if current is None:
        if points:
            project.automation_envelopes.append(
                AutomationEnvelope(track_id=track_id, points=points)
            )
    elif points != current.points:
        index = next(i for i, env in enumerate(project.automation_envelopes) if env is current)
        project.automation_envelopes[index] = AutomationEnvelope(
            track_id=track_id, parameter=current.parameter, points=points
        )


def prepare_music_tracks(
    project: EpisodeProject,
    defaults: dict[str, Any],
    rendered: dict[str, Any],
    eng: Any,
    *,
    music_tracks: Sequence[Track],
    render_stem: Callable[[Track], Path],
) -> MusicMixReport:
    """Build fade/duck envelopes, stage music loudness, and re-render stale music stems."""
    if not music_tracks:
        return MusicMixReport(0, 0, 0, 0)
    mix_cfg = defaults.get("mix", {})
    fade_in = float(mix_cfg.get("fade_in_sec", 2.0))
    fade_out = float(mix_cfg.get("fade_out_sec", 3.0))
    duck_db = min(0.0, _finite_float(mix_cfg.get("duck_db"), DEFAULT_DUCK_DEPTH_DB))
    dialogue = measure_dialogue_lufs(project, rendered, eng, defaults)
    activity = (
        detect_dialogue_speech_spans(project, rendered)
        if dialogue.lufs is not None
        else DialogueActivity([], False)
    )

    music_envelopes = 0
    duck_stale = 0
    legacy_replaced = 0
    stems_rendered = 0
    for track in music_tracks:
        path = Path(str(rendered[track.id]))
        dur = float(eng.probe(path).duration_sec)
        current = project.volume_envelope_for(track.id)
        current_pts = (
            [EnvPoint(pt.id, pt.time, pt.value) for pt in current.points] if current else []
        )
        composed, replaced_under, replaced_legacy, auto_duck = compose_music_envelope(
            current_pts,
            dur,
            fade_in,
            fade_out,
            speech_spans=activity.spans,
            duck_db=duck_db,
            has_dialogue=dialogue.lufs is not None,
        )
        duck_stale += replaced_under
        legacy_replaced += replaced_legacy
        points = [AutomationPoint(id=pt.id, time=pt.time, value=pt.value) for pt in composed]
        _write_volume_envelope(project, track.id, points)
        if dialogue.lufs is not None:
            explicit_ducking = _has_explicit_ducking(composed)
            apply_unducked_headroom = auto_duck or (
                not _has_overlapping_speech(activity.spans, dur) and not activity.continuous_speech
            )
            stage_music_track_gain(
                project,
                track,
                eng,
                dialogue.lufs,
                mix_cfg,
                apply_unducked_headroom=apply_unducked_headroom,
                explicit_ducking=explicit_ducking,
            )
        fingerprint = stem_fingerprint(project, track.id, defaults=defaults)
        if stem_matches(project, track.id, fingerprint):
            out = stem_path(project, track.id)
        else:
            raise_if_cancel_requested(current_cancel_check())
            out = render_stem(track)
            stems_rendered += 1
        rendered[track.id] = str(out)
        music_envelopes += 1
    return MusicMixReport(music_envelopes, duck_stale, legacy_replaced, stems_rendered)
