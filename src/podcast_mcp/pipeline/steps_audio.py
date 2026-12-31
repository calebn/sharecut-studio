"""Audio de-bleed, gate-fill, loudness-balance, stem rendering, and premix pipeline step helpers."""

from __future__ import annotations

import functools
import logging
import math
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig, mix_peak_ceiling_db
from podcast_mcp.engines.ffmpeg import logged_headroom_trim_db
from podcast_mcp.models import EpisodeProject, Track, TrackRole
from podcast_mcp.pipeline.mix_stems import (
    publish_and_clear_stem,
)
from podcast_mcp.pipeline.mix_stems import (
    refresh_non_dialogue_stems as _refresh_segment_lane_stems,
)
from podcast_mcp.util.atomic_render import render_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.parallel import run_parallel
from podcast_mcp.util.progress import ProgressTask, raise_if_cancel_requested, resolve_progress_task
from podcast_mcp.util.project_state import current_cancel_check
from podcast_mcp.util.tracks import STAGED_ROLES, tracks_with_audio

log = logging.getLogger(__name__)

StepSummary = str | None


def debleed_tracks(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    """Run pre-compression multitrack acoustic de-bleed across aligned dialogue tracks (#5631)."""
    from podcast_mcp.edits.pipeline_restorers import apply_and_archive_debleed
    from podcast_mcp.engines.debleed_pipeline import run_project_debleed

    dialogue = [t for t in project.tracks if t.role == TrackRole.DIALOGUE]
    prev_map = {
        t.id: t.debleed.model_copy(deep=True) if t.debleed is not None else None for t in dialogue
    }
    with resolve_progress_task(
        "debleed_tracks",
        "De-bleeding dialogue tracks",
        total=max(1, len(dialogue)),
        prefer_parent=True,
    ) as prog:
        raise_if_cancel_requested(current_cancel_check())
        prog.set_phase("debleed", f"De-bleeding {len(dialogue)} dialogue track(s)…")
        outcomes = run_project_debleed(project, defaults)
        prog.advance(max(1, len(dialogue)), message="De-bleed complete")

    updates = [
        (track, prev_map.get(track.id), track.debleed)
        for track in dialogue
        if prev_map.get(track.id) != track.debleed
    ]
    if updates:
        apply_and_archive_debleed(project, updates)

    applied = [o.track_id for o in outcomes if o.status == "applied"]
    cached = [o.track_id for o in outcomes if o.status == "cached"]
    unchanged = [o.track_id for o in outcomes if o.status == "unchanged"]
    skipped = [o.track_id for o in outcomes if o.status == "skipped"]
    return (
        f"{len(applied)} de-bled ({', '.join(applied) or 'none'}); "
        f"{len(cached)} cached; {len(unchanged)} clean; {len(skipped)} skipped"
    )


def fill_gate_holes(project: EpisodeProject, defaults: dict[str, Any]) -> StepSummary:
    from podcast_mcp.edits.gate_fill_reuse import fill_gate_holes_with_reuse

    return fill_gate_holes_with_reuse(project, defaults)


def _format_balance_summary(
    staged: list[tuple[Track, float, float, bool, str]],
    *,
    target: float,
    skipped: list[str],
    silent: list[Track],
    skip_details: list[str],
) -> str:
    skip_note = f"; not measured, gain kept: {', '.join(skipped)}" if skipped else ""
    if silent:
        skip_note += f"; nobody speaks there, back to 0 dB: {', '.join(t.id for t in silent)}"
    skip_detail = f"; skipped: {', '.join(skip_details)}" if skip_details else ""
    if not staged:
        reason = "no loudness measured" if not skip_details else "measurement unavailable"
        return f"0 tracks gain-staged ({reason}; target {target:g} LUFS){skip_note}{skip_detail}"
    reports = [
        f"{track.id} {round(lufs + gain, 1):g} LUFS ({gain:+.1f} dB{'' if gated else ', ungated'})"
        for track, gain, lufs, gated, _digest in staged
    ]
    how = "post-FX, speech-gated" if all(g for *_x, g, _d in staged) else "post-FX"
    return (
        f"{len(staged)} tracks gain-staged to {target:g} LUFS ({how}): "
        + ", ".join(reports)
        + skip_note
        + skip_detail
    )


def run_balance_tracks(
    project: EpisodeProject,
    defaults: dict[str, Any],
    *,
    ffmpeg_fn: Callable[[], Any],
) -> StepSummary:
    """Stage each dialogue track's ``gain_db`` so its post-FX own-speech loudness hits the target."""
    from podcast_mcp.edits.pipeline_restorers import apply_and_archive_balance
    from podcast_mcp.engines.balance import (
        balance_basis_digest,
        measure_speech,
        raised_in_silence,
        spoken_recordings,
    )

    eng = ffmpeg_fn()
    target = float(defaults.get("balance", {}).get("dialogue_lufs", -20.0))
    jobs = [t for t in project.tracks if t.role == TrackRole.DIALOGUE and t.media]
    outcomes: dict[int, tuple[Track, float, float, bool, str]] = {}
    pending: list[tuple[int, Track, str, Any, str]] = []
    skipped: list[str] = []
    wordless: list[str] = []
    skip_details: list[str] = []
    with resolve_progress_task(
        "balance_tracks", "Balancing track levels", total=max(1, len(jobs)), prefer_parent=True
    ) as prog:
        prog.set_phase("measure", f"Measuring {len(jobs)} tracks after FX…")
        done = 0
        for idx, track in enumerate(jobs):
            basis_digest = balance_basis_digest(project, track.id)
            if basis_digest is None:
                done += 1
                skip_details.append(f"{track.id}: media revision unavailable")
                prog.advance(
                    1,
                    message=f"Skipped {track.id}: media revision unavailable ({done}/{len(jobs)})",
                )
                continue
            spoken = spoken_recordings(project, track.id)
            if all(
                row.speech is None for row in spoken
            ):  # it says nothing, or every word of it was cut: nothing on the timeline to stage
                done += 1
                wordless.append(track.id)
                prog.advance(1, message=f"Skipped {track.id}: no kept speech ({done}/{len(jobs)})")
                continue
            basis = track.balance_basis
            if (
                basis is not None
                and basis.digest == basis_digest
                and math.isfinite(basis.measured_lufs)
            ):
                # Same digest, same measurement: only the target (not in the digest) can differ.
                done += 1
                prog.advance(1, message=f"Reused {track.id} measurement ({done}/{len(jobs)})")
                outcomes[idx] = (
                    track,
                    round(target - basis.measured_lufs, 2),
                    basis.measured_lufs,
                    basis.speech_gated,
                    basis_digest,
                )
                continue
            chain = next((c for c in project.processing_chains if c.track_id == track.id), None)
            # Envelope left out: its times are stem-clock mix automation, not level.
            af = eng.build_track_filter(chain, None)
            pending.append((idx, track, basis_digest, spoken, af))

        max_workers = defaults.get("performance", {}).get("max_workers")
        measurements = run_parallel(
            pending,
            lambda item: measure_speech(item[3], eng.measure_loudness_blocks, item[4]),
            max_workers=max_workers,
        )
        for (idx, track, basis_digest, _spoken, _af), measured in zip(
            pending, measurements, strict=True
        ):
            done += 1
            if measured.lufs is None:
                skipped.append(track.id)
                prog.advance(
                    1,
                    message=f"Skipped {track.id}: no loudness measured ({done}/{len(jobs)})",
                )
                continue
            if balance_basis_digest(project, track.id) != basis_digest:
                skip_details.append(f"{track.id}: measurement inputs changed during measurement")
                prog.advance(
                    1,
                    message=f"Skipped {track.id}: measurement inputs changed ({done}/{len(jobs)})",
                )
                continue
            prog.advance(1, message=f"Measured {track.id} ({done}/{len(jobs)})")
            outcomes[idx] = (
                track,
                round(target - measured.lufs, 2),
                measured.lufs,
                measured.speech_gated,
                basis_digest,
            )

    staged = [outcomes[i] for i in range(len(jobs)) if i in outcomes]
    # Apply only once every track is measured: a cancel or error mid-loop changes no gain.
    silent = raised_in_silence(project, wordless)
    apply_and_archive_balance(project, staged, target_lufs=target, silent=silent)
    skipped += [track_id for track_id in wordless if track_id not in {t.id for t in silent}]
    if skipped:
        log.warning(
            "balance_tracks: no loudness measured for %s; gain_db left unchanged",
            ", ".join(skipped),
        )
    return _format_balance_summary(
        staged, target=target, skipped=skipped, silent=silent, skip_details=skip_details
    )


def _stem_inputs_changed(
    project: EpisodeProject,
    expected: Mapping[str, str],
    render_roles: set[TrackRole],
    defaults: EffectiveConfig,
) -> bool:
    """Whether ``project`` would render other stems than ``expected`` describes.

    ``expected`` maps each published stem's track id to the ``track_render_hash`` it was
    rendered at (or found fresh at). ``track_render_hash`` leaves out the mix-only
    volume and mute, so saving those mid-render doesn't void the stems.
    """
    from podcast_mcp.engines.play_audit import track_render_hash

    audible = tracks_with_audio(project)
    live = {t.id for t in project.tracks if t.role in render_roles and t.id in audible}
    return live != expected.keys() or any(
        track_render_hash(project, tid, defaults=defaults) != h for tid, h in expected.items()
    )


def _saved_stem_inputs_changed(
    project: EpisodeProject,
    expected: Mapping[str, str],
    render_roles: set[TrackRole],
    defaults: EffectiveConfig,
) -> bool:
    """``_stem_inputs_changed`` against the project another writer saved meanwhile."""
    from podcast_mcp.project.io import open_project

    try:
        saved = open_project(project.workspace_path())[1]
    except (OSError, ValueError) as exc:
        # Gone, unreadable or half-written (pydantic and JSON errors are ValueErrors).
        log.warning("saved project unreadable after stem render; treating stems as stale: %s", exc)
        return True
    return _stem_inputs_changed(saved, expected, render_roles, defaults)


class StemInputsChangedError(RuntimeError):
    """An edit landed while the stems it changes were rendering."""


STEM_RENDER_STEPS = frozenset({"render_dialogue_stems", "assemble_timeline"})
_NOOP_STEM_SUMMARY = re.compile(r"0 rendered, \d+ cached \(\d+ total\)")

_RENDER_ROLES = {
    TrackRole.DIALOGUE,
    TrackRole.MUSIC,
    TrackRole.INTRO,
    TrackRole.OUTRO,
    TrackRole.SFX,
}


def _stem_render_summary(rendered: int, cached: int, total: int) -> str:
    return f"{rendered} rendered, {cached} cached ({total} total)"


def stem_render_was_noop(step: str, summary: StepSummary) -> bool:
    """True when a stem step rendered nothing; relies on stem_matches equalling stem_is_fresh (#2359)."""
    return (
        step in STEM_RENDER_STEPS
        and isinstance(summary, str)
        and _NOOP_STEM_SUMMARY.fullmatch(summary) is not None
    )


def _partition_cached_stems(
    project: EpisodeProject,
    out_dir: Path,
    defaults: dict[str, Any],
) -> tuple[Any, dict[str, Path], dict[str, str], set[str]]:
    from podcast_mcp.engines.play_audit import stem_fingerprint, stem_matches
    from podcast_mcp.util.project_state import project_file_revision, project_state_lock

    # Freshness comes from per-track fingerprints read under the state lock with no copy;
    # the project is deep-copied only when a stem must render (#358).
    # stem_fingerprint re-enters project_state_lock (an RLock) inside this hold.
    with project_state_lock(project):
        initial_revision = project_file_revision(project)
        audible = tracks_with_audio(project)
        fingerprints = {
            t.id: stem_fingerprint(project, t.id, defaults=defaults)
            for t in project.tracks
            if t.role in _RENDER_ROLES and t.id in audible
        }
    rendered: dict[str, Path] = {}
    expected: dict[str, str] = {}  # track id -> render hash its published stem matches
    stale: set[str] = set()
    # stem_matches reads the stem, its sidecar and its cached duration outside the state
    # lock, and a track counted fresh here is never re-rendered. The final
    # _stem_inputs_changed / _saved_stem_inputs_changed gate below is what rejects an edit
    # that lands after this check (test_stem_rejects_edit_to_a_cached_stem_during_render);
    # do not weaken that gate.
    for track_id, fingerprint in fingerprints.items():
        if stem_matches(project, track_id, fingerprint):
            rendered[track_id] = out_dir / f"{track_id}.wav"
            expected[track_id] = fingerprint.render_hash
        else:
            stale.add(track_id)
    return initial_revision, rendered, expected, stale


def run_render_track_stems(
    project: EpisodeProject,
    defaults: dict[str, Any],
    *,
    out_dir: Path,
    waveforms: bool,
    ffmpeg_fn: Callable[[], Any],
    schedule_waveforms_fn: Callable[..., Any],
    write_outputs_fn: Callable[[EpisodeProject, dict[str, Path]], None],
) -> StepSummary:
    from podcast_mcp.engines.play_audit import (
        clear_invalidations_if_current,
        publish_stem,
        track_render_hash,
    )
    from podcast_mcp.util.project_state import (
        live_project,
        project_file_revision,
        project_state_lock,
        snapshot_project,
    )

    # A pipeline step renders its private copy; concurrent edits land on the live project (#357).
    live = live_project(project)
    eng = ffmpeg_fn()
    out_dir.mkdir(parents=True, exist_ok=True)
    initial_revision, rendered, expected, stale = _partition_cached_stems(
        project, out_dir, defaults
    )
    render_project = snapshot_project(project) if stale else project
    to_render = [t for t in render_project.tracks if t.id in stale and t.role in _RENDER_ROLES]
    for track in to_render:
        expected[track.id] = track_render_hash(render_project, track.id, defaults=defaults)

    def render_one(track: Track) -> tuple[str, Path]:
        # Runs on a run_parallel worker: never call anything that takes render_lock here (the
        # file lock is thread-local, so it would wait on this step's own hold).
        # Publish WAV + hash from the snapshot; clear invalidations serially below.
        out = publish_stem(
            render_project,
            track.id,
            lambda tmp: eng.render_dialogue_track(render_project, track, tmp, defaults),
            clear_invalidations=False,
            defaults=defaults,
        )
        return track.id, out

    max_workers = defaults.get("performance", {}).get("max_workers")

    with resolve_progress_task(
        "render_stems",
        "Rendering track stems",
        total=max(1, len(to_render)) if to_render else None,
        prefer_parent=True,
    ) as prog:
        if to_render:
            prog.set_phase("render", f"Rendering {len(to_render)} stems…")
        else:
            prog.set_phase("cache", "All stems cached")
        for done, (track_id, out) in enumerate(
            run_parallel(to_render, render_one, max_workers=max_workers),
            start=1,
        ):
            rendered[track_id] = out
            # A mutation during rendering must keep its new cause journal.
            with project_state_lock(project):
                clear_invalidations_if_current(
                    project, render_project, track_id, current=live, defaults=defaults
                )
            if to_render:
                prog.advance(1, message=f"Stem {track_id} ({done}/{len(to_render)})")

    # This gate also covers the stems counted fresh without the lock above; keep it.
    with project_state_lock(project):
        if _stem_inputs_changed(live, expected, _RENDER_ROLES, defaults) or (
            project_file_revision(project) != initial_revision
            and _saved_stem_inputs_changed(project, expected, _RENDER_ROLES, defaults)
        ):
            raise StemInputsChangedError("project changed during stem rendering; retry the render")
        write_outputs_fn(project, rendered)
    if waveforms:
        schedule_waveforms_fn(project, list(rendered), defaults=defaults)
    cached = len(rendered) - len(to_render)
    return _stem_render_summary(len(to_render), cached, len(rendered))


def _music_tracks(project: EpisodeProject, rendered: Mapping[str, Any]) -> list[Track]:
    return [
        track
        for track in project.tracks
        if track.role in STAGED_ROLES and track.media and track.id in rendered
    ]


def _reusable_premix_summary(
    project: EpisodeProject,
    defaults: dict[str, Any],
    rendered: Mapping[str, Any],
    *,
    fades_merged: bool = False,
) -> str | None:
    from podcast_mcp.engines.play_audit import (
        mix_gains,
        premix_is_stale,
        premix_path,
        read_premix_hash,
        read_premix_trim_db,
        stem_blocks_premix_reuse,
    )

    if (not fades_merged and _music_tracks(project, rendered)) or not premix_path(
        project
    ).is_file():
        return None
    if read_premix_hash(project) is None or read_premix_trim_db(project) is None:
        return None
    if any(stem_blocks_premix_reuse(project, tid) for tid in mix_gains(project)):
        return None
    if premix_is_stale(project, defaults):
        return None
    return "reused premix.wav"


def run_mix_with_music(
    project: EpisodeProject,
    defaults: dict[str, Any],
    *,
    ffmpeg_fn: Callable[[], Any],
    assemble_fn: Callable[[EpisodeProject, dict[str, Any]], StepSummary],
    has_outputs_fn: Callable[[EpisodeProject], bool],
    read_rendered_fn: Callable[[EpisodeProject], dict[str, str]],
    refresh_lanes_fn: Callable[..., int] = _refresh_segment_lane_stems,
) -> StepSummary:
    from podcast_mcp.engines.music_mix import prepare_music_tracks
    from podcast_mcp.engines.play_audit import (
        clear_premix_hash,
        mix_gains,
        premix_path,
        write_premix_hash,
    )

    if not has_outputs_fn(project):
        # No reconciliation stale mark: see ensure_current_premix (#621).
        assemble_fn(project, defaults)
    rendered = read_rendered_fn(project)
    if any(tid not in rendered for tid in mix_gains(project)):
        assemble_fn(project, defaults)
        rendered = read_rendered_fn(project)
        missing = sorted(tid for tid in mix_gains(project) if tid not in rendered)
        if missing:
            raise CodedValueError(
                f"track {missing[0]!r} has no rendered stem, so it cannot be mixed. "
                "Run assemble_timeline first.",
                code="stem_missing",
            )
    reused = _reusable_premix_summary(project, defaults, rendered)
    if reused is not None:
        return reused
    eng = ffmpeg_fn()

    with resolve_progress_task(
        "mix_with_music",
        "Mixing with music",
        prefer_parent=True,
    ) as prog:
        lane_refreshed = refresh_lanes_fn(project, defaults, rendered, eng, prog=prog)
        prog.set_phase("envelopes", "Building music envelopes…")
        report = prepare_music_tracks(
            project,
            defaults,
            rendered,
            eng,
            music_tracks=_music_tracks(project, rendered),
            render_stem=lambda track: publish_and_clear_stem(
                project, track, eng, defaults=defaults
            ),
        )

        if not report.stems_rendered and not lane_refreshed:
            reused = _reusable_premix_summary(project, defaults, rendered, fades_merged=True)
            if reused is not None:
                return reused

        # The same set the staleness check compares against, less anything
        # this run has no stem for.
        mixed = {tid: gain for tid, gain in mix_gains(project).items() if tid in rendered}
        if not mixed:
            if any(track.id in rendered for track in project.tracks):
                raise CodedValueError(
                    "every track is muted in the mix; unmute one to mix",
                    code="pipeline_all_tracks_muted",
                )
            raise CodedValueError("no tracks to mix", code="pipeline_no_tracks_to_mix")

        prog.set_phase("mix", f"Mixing {len(mixed)} tracks…")
        inputs = [(Path(rendered[tid]), gain) for tid, gain in mixed.items()]
        # Mix beside it and swap in whole with the old hash dropped first (#356): a failed or
        # cancelled mix keeps the old premix and hash, and no reader pairs old hash, new bytes.
        ceiling = mix_peak_ceiling_db(defaults)
        peak = eng.mix_peak_db(inputs, ceiling)
        trim = logged_headroom_trim_db(peak, ceiling)
        mix_kwargs: dict[str, Any] = {"trim_db": trim}
        if peak is None:
            mix_kwargs["safety_ceiling_db"] = ceiling
        render_atomic(
            premix_path(project),
            lambda tmp: eng.mix_tracks(inputs, tmp, **mix_kwargs),
            before_replace=functools.partial(clear_premix_hash, project),
            reap_partials=True,
        )
        # An unmeasured peak used a safety limiter: record no trim, so the premix is not reused.
        write_premix_hash(
            project,
            mixed,
            trim_db=None if peak is None else trim,
            peak_ceiling_db=ceiling,
            defaults=defaults,
        )
        prog.message(f"{len(mixed)} tracks mixed")
    summary = f"{len(mixed)} tracks mixed, {report.music_envelopes} music envelopes"
    if lane_refreshed:
        noun = "stem" if lane_refreshed == 1 else "stems"
        summary += f", {lane_refreshed} segment lane {noun} refreshed"
    if report.duck_stale:
        summary += f", {report.duck_stale} fade points moved under ducking, re-run ducking"
    if report.legacy_replaced:
        summary += f", replaced {report.legacy_replaced} older fade points"
    return summary


def _media_seconds_reporter(
    task: ProgressTask, *, verb: str, pass_index: int = 0, passes: int = 1
) -> Callable[[float, float], None]:
    """ffmpeg ``-progress`` (done_sec, total_sec) -> whole media seconds on ``task``.

    ``passes`` full decodes of one input share a bar: pass ``pass_index`` (0-based)
    fills ``[i*T, (i+1)*T]`` of ``passes*T`` so the bar stays monotonic.

    A callback the engine reuses for another decode (the limiter's renders) starts
    again from 0 s; that run is named "``verb`` (pass N)" so the text never counts
    backwards under one label.
    """
    last = -1
    run = 1

    def report(done_sec: float, total_sec: float) -> None:
        nonlocal last, run
        per_pass = max(1, math.ceil(total_sec))
        whole = min(int(done_sec), per_pass)
        if last - 1 <= whole <= last:
            return  # same second, or one second of -progress jitter: never count back
        if whole < last:
            run += 1  # a larger drop is the engine starting another decode
        last = whole
        label = verb if run == 1 else f"{verb} (pass {run})"
        task.advance_to(
            pass_index * per_pass + whole,
            total=passes * per_pass,
            message=f"{label} {whole} of {per_pass} s",
        )

    return report
