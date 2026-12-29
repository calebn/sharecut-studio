from __future__ import annotations

import os
import re
import uuid
import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.analysis_policy import AnalysisPolicy
from podcast_mcp.engines.audio_audit import (
    _processed_track_path,
    analyze_cleanup,
    analyze_gate_overreach,
    compute_word_audibility_map,
    detect_mains_hum,
    list_low_audibility_words,
    recommend_boundary_fades,
)
from podcast_mcp.engines.clip_sources import resolve_clip_audio_path
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.lane_words import requested_word_keys, transcript_word_key, word_key
from podcast_mcp.engines.mastering import LOUDNESS_GATE_FLOOR_LUFS, LOUDNESS_GATE_SEC
from podcast_mcp.engines.off_record import heard_project
from podcast_mcp.engines.play_audit import fresh_stem_hash, stem_hash_matches
from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.engines.reconciliation_state import mark_reconciliation_fresh
from podcast_mcp.engines.session_timeline import SessionTimeline, clip_source_to_timeline_shift
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.engines.window_render import RenderedLaneWindow
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.words_revision import set_word
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import ProgressReporter, resolve_progress
from podcast_mcp.util.project_state import FileRevision, file_revision
from podcast_mcp.util.wav import open_wav
from podcast_mcp.util.workspace_paths import resolve_within

_UNSAFE_TRACK_ID = re.compile(r"[/\\]|\.\.")


def low_audibility_words(
    project: EpisodeProject,
    *,
    track_id: str | None = None,
    progress: ProgressReporter | None = None,
    defaults: EffectiveConfig,
) -> list[dict[str, Any]]:
    project = heard_project(project)
    return list_low_audibility_words(
        project, track_id=track_id, progress=progress, defaults=defaults
    )


class DiagnosticsWindowError(ValueError):
    """Timeline window cannot be analyzed as one contiguous extract."""


def track_diagnostics_audio_path(project: EpisodeProject, track_id: str) -> Path:
    path = _processed_track_path(project, track_id)
    if path is None:
        track = project.track_by_id(track_id)
        if not track or not track.media:
            raise CodedValueError(
                f"no audio available for track {track_id!r}. Add or restore that track's audio first.",
                code="track_has_no_media",
            )
        path = Path(track.media.path)
        if not path.is_absolute():
            path = project.workspace_path() / path
    return path


def diagnostics_dir(project: EpisodeProject, track_id: str) -> Path:
    """Resolved ``artifacts/diagnostics/<track_id>/``, refusing path traversal."""
    if not track_id or _UNSAFE_TRACK_ID.search(track_id) or track_id in {".", ".."}:
        raise CodedValueError(
            f"unsafe track_id for diagnostics path: {track_id!r}. Use a track id from this project.",
            code="track_id_unsafe",
        )
    root = (project.artifacts_dir() / "diagnostics").resolve()
    try:
        out = resolve_within(root, str(root / track_id))
    except ValueError:
        raise CodedValueError(
            f"diagnostics path escaped artifacts: {track_id!r}. Use a track id from this project.",
            code="track_id_unsafe",
        ) from None
    out.mkdir(parents=True, exist_ok=True)
    return out


def _source_media_path(project: EpisodeProject, track_id: str) -> Path | None:
    track = project.track_by_id(track_id)
    if not track or not track.media:
        return None
    path = Path(track.media.path)
    if not path.is_absolute():
        path = project.workspace_path() / path
    return path if path.is_file() else None


@dataclass(frozen=True)
class _WindowExtract:
    path: Path
    start_sec: float
    end_sec: float
    revision: FileRevision | None = None
    stem_hash: str | None = None


def _explicit_window_extract(
    project: EpisodeProject, track_id: str, start_sec: float, end_sec: float
) -> _WindowExtract:
    pieces = sorted(
        (
            span
            for span in SessionTimeline(project).lane_clip_spans(track_id)
            if min(end_sec, span.timeline_end) - max(start_sec, span.timeline_start) > SPAN_EPS_S
        ),
        key=lambda span: span.timeline_start,
    )
    problem = "timeline window is not a single source span (join or gap); DSP skipped"
    if not pieces:
        raise DiagnosticsWindowError(problem)
    first = pieces[0]
    shift = clip_source_to_timeline_shift(first)
    covered = start_sec
    for piece in pieces:
        if (
            piece.clip.source_id != first.clip.source_id
            or abs(clip_source_to_timeline_shift(piece) - shift) > SPAN_EPS_S
            or abs(max(start_sec, piece.timeline_start) - covered) > SPAN_EPS_S
        ):
            raise DiagnosticsWindowError(problem)
        covered = min(end_sec, piece.timeline_end)
    if abs(covered - end_sec) > SPAN_EPS_S:
        raise DiagnosticsWindowError(problem)
    track = project.track_by_id(track_id)
    if track is None:
        raise DiagnosticsWindowError("no fresh stem or source media for windowed DSP")
    try:
        path = resolve_clip_audio_path(project, track, first.clip)
        revision = file_revision(path)
    except FileNotFoundError:
        raise DiagnosticsWindowError("no fresh stem or source media for windowed DSP") from None
    return _WindowExtract(path, start_sec - shift, end_sec - shift, revision)


def _window_extract_spec(
    project: EpisodeProject,
    track_id: str,
    start_sec: float,
    end_sec: float,
    *,
    defaults: EffectiveConfig,
) -> _WindowExtract:
    """Select actual audio and its file-clock bounds for one diagnostic window."""
    stem = _processed_track_path(project, track_id)
    revision = file_revision(stem) if stem is not None else None
    if stem is not None and (stem_hash := fresh_stem_hash(project, track_id, defaults=defaults)):
        return _WindowExtract(stem, start_sec, end_sec, revision, stem_hash=stem_hash)

    if any(c.track_id == track_id for c in project.clips):
        return _explicit_window_extract(project, track_id, start_sec, end_sec)
    track = project.track_by_id(track_id)
    if track is not None and track.timeline_empty:
        raise DiagnosticsWindowError("timeline window has no placed audio; DSP skipped")
    if stem is not None:
        # Legacy clipless stems still support DSP. Their recording and clock are unproven.
        return _WindowExtract(stem, start_sec, end_sec)
    media = _source_media_path(project, track_id)
    if media is not None:
        return _WindowExtract(media, start_sec, end_sec, file_revision(media))
    raise DiagnosticsWindowError("no fresh stem or source media for windowed DSP")


def _window_clock_proven(extract: _WindowExtract, segment: Path) -> bool:
    if extract.revision is None or extract.start_sec < -SPAN_EPS_S:
        return False
    try:
        if file_revision(extract.path) != extract.revision:
            return False
        with open_wav(segment) as wav:
            rate = wav.getframerate()
            frames = wav.getnframes()
            requested_frames = (extract.end_sec - extract.start_sec) * rate
            # FFmpeg seeks and durations round independently to the sample grid.
            return rate > 0 and frames > 0 and abs(frames - requested_frames) <= 2
    except (OSError, EOFError, wave.Error):
        return False


def audio_diagnostics_report(
    project: EpisodeProject,
    track_id: str,
    *,
    start_sec: float | None = None,
    end_sec: float | None = None,
    pngs: bool = True,
    stage_plots: Callable[[Path], Path] | None = None,
    prove_window_clock: bool = False,
    rendered_window: RenderedLaneWindow | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Spectrogram + waveform PNGs plus astats/hum health for one track (or a time window).

    When ``start_sec`` or ``end_sec`` is set, astats and hum run on the extracted
    window (same segment as the PNGs), not the full stem. A missing one is that end of the track.
    A whole track says what was ``measured``: the ``track`` as it plays, an ``old_render`` of it,
    or its ``recording``, which still holds what was cut. ``pngs=False`` skips
    spectrogram/waveform render (windowed numbers only). ``stage_plots`` can
    supply a private render directory while the report retains the final paths.
    ``prove_window_clock`` supplies internal evidence for aligning word bounds to the plot.
    """
    window: tuple[float, float] | None = None
    extract: _WindowExtract | None = None
    if start_sec is not None or end_sec is not None:
        first, last = _track_extent(project, track_id)
        start_sec = first if start_sec is None else start_sec
        end_sec = last if end_sec is None else end_sec
        if end_sec <= start_sec:
            raise CodedValueError(
                "end_sec must be after start_sec. Pick an end_sec later than start_sec.",
                code="range_end_before_start",
            )
        window = (start_sec, end_sec)
        if rendered_window is None:
            extract = _window_extract_spec(project, track_id, start_sec, end_sec, defaults=defaults)

    eng = FFmpegEngine()
    out_dir = diagnostics_dir(project, track_id)
    suffix = f"_{window[0]:.3f}_{window[1]:.3f}" if window else ""
    spectrogram_png = out_dir / f"spectrogram{suffix}.png"
    waveform_png = out_dir / f"waveform{suffix}.png"

    if rendered_window is not None:
        analysis_path = rendered_window.path
    elif extract is not None:
        analysis_path = extract.path
    else:
        analysis_path = track_diagnostics_audio_path(project, track_id)
    tmp_segment: Path | None = None
    astats: dict[str, Any] | None = None
    hum: dict[str, Any] | None = None
    loudness: dict[str, float | None] | None = None
    clock_proven = False
    try:
        if extract is not None:
            tmp_segment = out_dir / f".segment_{os.getpid()}_{uuid.uuid4().hex}.wav"
            eng.extract_segment(extract.path, tmp_segment, extract.start_sec, extract.end_sec)
            analysis_path = tmp_segment
            if prove_window_clock:
                clock_proven = _window_clock_proven(extract, tmp_segment) and (
                    extract.stem_hash is None
                    or stem_hash_matches(project, track_id, extract.stem_hash)
                )
        if pngs:
            plot_dir = stage_plots(out_dir) if stage_plots else out_dir
            eng.render_spectrogram(
                analysis_path, plot_dir / spectrogram_png.name, legend=window is None
            )
            eng.render_showwavespic(analysis_path, plot_dir / waveform_png.name)
        astats = FFmpegEngine.astats(analysis_path)
        hum = detect_mains_hum(analysis_path)
        if rendered_window is not None:
            levels = eng.measure_loudness_screen(analysis_path)
            if levels is not None:
                clock = rendered_window.clock
                integrated = levels["integrated_lufs"]
                duration = clock["frames"] / clock["sample_rate"]
                loudness = {
                    "integrated_lufs": integrated
                    if duration >= LOUDNESS_GATE_SEC and integrated > LOUDNESS_GATE_FLOOR_LUFS
                    else None,
                    "sample_peak_db": levels["sample_peak_db"],
                }
    finally:
        if tmp_segment is not None:
            tmp_segment.unlink(missing_ok=True)

    out: dict[str, Any] = {
        "track_id": track_id,
        "astats": astats,
        "hum": hum,
    }
    if rendered_window is not None:
        window = rendered_window.start, rendered_window.end
        out["_window_clock_proven"] = True
        out["window_render"] = {"clock": rendered_window.clock, "loudness": loudness}
    if prove_window_clock and extract is not None:
        out["_window_clock_proven"] = clock_proven
        out["_window_fresh_stem"] = extract.stem_hash is not None
    if pngs:
        out["spectrogram_png"] = str(spectrogram_png)
        out["waveform_png"] = str(waveform_png)
    if window is not None:
        out["window"] = {
            "clock": "timeline",
            "unit": "sec",
            "start": window[0],
            "end": window[1],
        }
    else:
        out["measured"] = _measured(project, track_id, defaults=defaults)
    return out


def _track_extent(project: EpisodeProject, track_id: str) -> tuple[float, float]:
    clips = [clip for clip in project.clips if clip.track_id == track_id]
    if not clips:
        return 0.0, timeline_duration_sec(project)
    return min(c.timeline_start for c in clips), max(c.timeline_end for c in clips)


def _measured(project: EpisodeProject, track_id: str, *, defaults: EffectiveConfig) -> str:
    if _processed_track_path(project, track_id) is None:
        return "recording"
    fresh = fresh_stem_hash(project, track_id, defaults=defaults)
    return "track" if fresh else "old_render"


def cleanup_analysis_report(
    project: EpisodeProject,
    *,
    track_id: str | None = None,
    policy: AnalysisPolicy | None = None,
    progress: ProgressReporter | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    project = heard_project(project)
    return analyze_cleanup(
        project, track_id=track_id, policy=policy, progress=progress, defaults=defaults
    )


def fade_recommendations(
    project: EpisodeProject,
    *,
    policy: AnalysisPolicy | None = None,
    track_id: str | None = None,
    defaults: EffectiveConfig,
) -> list[dict[str, Any]]:
    return recommend_boundary_fades(project, policy=policy, track_id=track_id, defaults=defaults)


def apply_fade_recommendations(
    project: EpisodeProject,
    recommendations: list[dict[str, Any]],
    *,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Apply recommended fades to adjacent clip pairs from recommend_boundary_fades.

    A clip that is gone is passed over, unless every named clip is.
    """
    from podcast_mcp.edits.join_modes import cap_fade_ms

    applied = 0
    for rec in recommendations:
        left_id = rec.get("left_clip_id")
        right_id = rec.get("clip_id")
        fin = int(rec.get("recommended_fade_in_ms", 20))
        fout = int(rec.get("recommended_fade_out_ms", 20))
        if left_id:
            clip = next((c for c in project.clips if c.id == left_id), None)
            if clip:
                clip.fade_out_ms = max(
                    clip.fade_out_ms, cap_fade_ms(project, clip.track_id, fout, defaults=defaults)
                )
                applied += 1
        if right_id:
            clip = next((c for c in project.clips if c.id == right_id), None)
            if clip:
                clip.fade_in_ms = max(
                    clip.fade_in_ms, cap_fade_ms(project, clip.track_id, fin, defaults=defaults)
                )
                applied += 1
    if not applied and any(
        rec.get("left_clip_id") or rec.get("clip_id") for rec in recommendations
    ):
        raise CodedValueError(
            "These fades were made for clips that have been split or removed since. Ask for new ones.",
            code="clip_not_found",
        )
    return {"applied_fade_updates": applied}


def suppress_low_audibility_words(
    project: EpisodeProject,
    *,
    track_id: str | None = None,
    word_keys: list[dict[str, Any]] | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """
    Set suppressed=True on low-audibility words (or explicit track_id/word_index list).

    An explicit ``word_keys`` list is a caller decision, not a heuristic: it locks
    the word (``audibility_locked``) so later reconcile/heuristic passes leave it
    alone (#781). The heuristic path (no ``word_keys``) routes through
    ``TranscriptWord.resolve_auto_suppression`` so it can't override a word a
    person or agent already locked unsuppressed.
    Rebuilds combined transcript so exports/search omit suppressed words.
    """
    explicit = word_keys is not None
    if word_keys is not None:
        targets = requested_word_keys(project, word_keys)
    else:
        flagged = list_low_audibility_words(project, track_id=track_id, defaults=defaults)
        targets = {word_key(f) for f in flagged}

    count = 0
    for tr in project.transcripts:
        for i, w in enumerate(tr.words):
            if transcript_word_key(tr, i) not in targets:
                continue
            if explicit:
                set_word(
                    tr, i, w.model_copy(update={"suppressed": True, "audibility_locked": True})
                )
                count += 1
            elif w.resolve_auto_suppression(True) != w.suppressed:
                set_word(tr, i, w.model_copy(update={"suppressed": True}))
                count += 1
    return {"suppressed_count": count}


def gate_overreach_report(
    project: EpisodeProject,
    track_id: str,
    *,
    policy: AnalysisPolicy | None = None,
    progress: ProgressReporter | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    project = heard_project(project)
    return analyze_gate_overreach(
        project, track_id, policy=policy, progress=progress, defaults=defaults
    )


def _filter_rows_by_time(
    rows: list[dict[str, Any]],
    *,
    start_sec: float | None = None,
    end_sec: float | None = None,
) -> list[dict[str, Any]]:
    out = rows
    if start_sec is not None:
        out = [r for r in out if r.get("start", 0) >= start_sec]
    if end_sec is not None:
        out = [r for r in out if r.get("start", 0) < end_sec]
    return out


def bleed_words(
    project: EpisodeProject,
    *,
    policy: AnalysisPolicy | None = None,
    track_id: str | None = None,
    start_sec: float | None = None,
    end_sec: float | None = None,
    progress: ProgressReporter | None = None,
    defaults: EffectiveConfig,
) -> list[dict[str, Any]]:
    project = heard_project(project)
    pol = policy or AnalysisPolicy.from_defaults(defaults=defaults)
    rows = [
        row
        for row in compute_word_audibility_map(
            project, track_id=track_id, policy=pol, progress=progress, defaults=defaults
        )
        if row["audibility_status"] == "bleed"
    ]
    return _filter_rows_by_time(rows, start_sec=start_sec, end_sec=end_sec)


def suppress_bleed_words(
    project: EpisodeProject,
    *,
    policy: AnalysisPolicy | None = None,
    track_id: str | None = None,
    word_keys: list[dict[str, Any]] | None = None,
    exclude_word_keys: list[dict[str, Any]] | None = None,
    start_sec: float | None = None,
    end_sec: float | None = None,
    dry_run: bool = True,
    progress: ProgressReporter | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """
    Suppress bleed-tagged words on the wrong track (metadata only).
    Dry-run returns candidates; apply sets suppressed=True.

    An explicit ``word_keys`` list is a caller decision, so it also locks the word
    against later reconcile/heuristic passes (#768). Heuristic-picked words (no
    ``word_keys``) are not locked: they are reconcile's own bleed verdict, and
    locking a heuristic guess would pin it forever instead of letting a later
    reconcile pass recompute it (#781).
    """
    pol = policy or AnalysisPolicy.from_defaults(defaults=defaults)
    reporter = resolve_progress(progress)
    explicit = word_keys is not None
    if word_keys is not None:
        targets = requested_word_keys(project, word_keys)
    else:
        flagged = bleed_words(
            project,
            policy=pol,
            track_id=track_id,
            start_sec=start_sec,
            end_sec=end_sec,
            progress=reporter,
            defaults=defaults,
        )
        targets = {word_key(f) for f in flagged}

    targets -= requested_word_keys(project, exclude_word_keys)
    already_suppressed = {
        transcript_word_key(tr, i)
        for tr in project.transcripts
        for i, w in enumerate(tr.words)
        if w.suppressed
    }
    targets -= already_suppressed
    if not explicit:
        # Apply skips a locked-unsuppressed word (resolve_auto_suppression), so
        # the heuristic preview must too, or it lists a word apply then leaves
        # alone (#781/#791's preview == apply rule, #802 review).
        locked_unsuppressed = {
            transcript_word_key(tr, i)
            for tr in project.transcripts
            for i, w in enumerate(tr.words)
            if w.audibility_locked and not w.suppressed
        }
        targets -= locked_unsuppressed

    candidates: list[dict[str, Any]] = []
    for tr in project.transcripts:
        if track_id and tr.track_id != track_id:
            continue
        for i, w in enumerate(tr.words):
            if transcript_word_key(tr, i) not in targets:
                continue
            candidates.append(
                {
                    "track_id": tr.track_id,
                    "source_id": tr.source_id,
                    "word_index": i,
                    "text": w.text,
                    "start": w.start,
                    "end": w.end,
                    "audibility_status": w.audibility_status,
                    "dominant_track": w.dominant_track,
                    "already_suppressed": w.suppressed,
                }
            )

    if dry_run:
        return {
            "dry_run": True,
            "candidate_count": len(candidates),
            "candidates": candidates,
        }

    count = 0
    for tr in project.transcripts:
        for i, w in enumerate(tr.words):
            if transcript_word_key(tr, i) not in targets or w.suppressed:
                continue
            if explicit:
                set_word(
                    tr, i, w.model_copy(update={"suppressed": True, "audibility_locked": True})
                )
                count += 1
            elif w.resolve_auto_suppression(True):
                set_word(tr, i, w.model_copy(update={"suppressed": True}))
                count += 1
    mark_reconciliation_fresh(project, defaults=defaults)
    return {
        "dry_run": False,
        "applied": True,
        "suppressed_count": count,
        "candidates": candidates,
    }
