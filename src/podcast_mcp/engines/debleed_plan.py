"""Split de-bleed into a cache fill that needs no lock and a metadata-only apply.

``prepare_project_debleed`` runs the DSP and writes the content-addressed WAVs, then a
``plan_<cfg_hash>.json`` sidecar last. ``apply_prepared_debleed`` reads the plan for the
live ``cfg_hash`` and sets ``track.debleed``. It refuses with ``debleed_stale`` when no plan
matches, so a change to the audio or transcript between the two never applies old audio.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from podcast_mcp.engines.debleed_hybrid import HybridDebleedConfig
from podcast_mcp.engines.debleed_pipeline import (
    _DEFAULT_SAMPLE_RATE,
    DebleedTrackOutcome,
    _config_digest,
    _primary_transcript,
    _reconciled_transcripts,
    _resolve_track_offsets,
    _track_raw_path,
    _v2_state_digest,
    current_debleed_path,
    debleed_config_from_defaults,
    debleed_wav_path,
    run_debleed_dsp,
)
from podcast_mcp.engines.media_probe import probe_media
from podcast_mcp.models import EpisodeProject, Track, TrackDebleed, TrackRole, Transcript
from podcast_mcp.util.atomic_json import write_bytes_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import stamped_sha256
from podcast_mcp.util.progress import ProgressReporter
from podcast_mcp.util.progress.task import raise_if_cancel_requested, resolve_progress_task
from podcast_mcp.util.workspace_paths import workspace_relpath


class DebleedPlan(BaseModel, frozen=True):
    """What a prepared run decided for every live track; ``None`` is a clean, untouched track."""

    cfg_hash: str
    regime: str
    tracks: dict[str, TrackDebleed | None]


@dataclass(frozen=True)
class DebleedInputs:
    """Everything the de-bleed result depends on, resolved without running the DSP."""

    live_tracks: tuple[tuple[Track, Path], ...]
    skipped: tuple[DebleedTrackOutcome, ...]
    cfg: HybridDebleedConfig
    sample_rate: int
    shas: Mapping[str, str]
    offsets: Mapping[str, float]
    reconciled: Mapping[str, Transcript] | None
    cfg_hash: str


def plan_path(project: EpisodeProject, cfg_hash: str) -> Path:
    return project.artifacts_dir() / "debleed" / f"plan_{cfg_hash}.json"


def debleed_inputs(
    project: EpisodeProject,
    defaults: Mapping[str, Any] | None,
    step: Callable[[str], None] = lambda _message: None,
) -> DebleedInputs | list[DebleedTrackOutcome]:
    """The inputs to hash and run, or the outcomes when there is nothing to compute."""
    section = (defaults or {}).get("debleed")
    enabled = True if not isinstance(section, Mapping) else bool(section.get("enabled", True))
    dialogue = [t for t in project.tracks if t.role == TrackRole.DIALOGUE]
    if not enabled:
        return [DebleedTrackOutcome(t.id, "skipped", "disabled in config") for t in dialogue]
    live_tracks: list[tuple[Track, Path]] = []
    skipped: list[DebleedTrackOutcome] = []
    for track in dialogue:
        if track.debleed_disabled:
            skipped.append(DebleedTrackOutcome(track.id, "skipped", "track bypass enabled"))
        elif (raw_path := _track_raw_path(project, track)) is None:
            skipped.append(DebleedTrackOutcome(track.id, "skipped", "no media"))
        else:
            live_tracks.append((track, raw_path))
    if len(live_tracks) < 2:
        return skipped + [
            DebleedTrackOutcome(t.id, "skipped", "single dialogue track") for t, _ in live_tracks
        ]
    cfg = debleed_config_from_defaults(defaults)
    sample_rates = [
        info.sample_rate
        if (info := probe_media(p)) is not None and info.sample_rate
        else _DEFAULT_SAMPLE_RATE
        for _, p in live_tracks
    ]
    sr = max(sample_rates)
    shas: dict[str, str] = {}
    for track, path in live_tracks:
        step("Reading recordings")
        shas[track.id] = stamped_sha256(path)
    offsets = _resolve_track_offsets(project, live_tracks)
    reconciled = _reconciled_transcripts(project, live_tracks, shas)
    v2_digest = _v2_state_digest(project, live_tracks, reconciled)
    return DebleedInputs(
        live_tracks=tuple(live_tracks),
        skipped=tuple(skipped),
        cfg=cfg,
        sample_rate=sr,
        shas=shas,
        offsets=offsets,
        reconciled=reconciled,
        cfg_hash=_config_digest(cfg, shas, offsets, sr, v2_digest=v2_digest),
    )


def authored_digest(
    project: EpisodeProject, defaults: Mapping[str, Any] | None = None
) -> str | None:
    """The inputs' digest without what reconcile derives: bleed flags and settled state."""
    inputs = debleed_inputs(project, defaults)
    if isinstance(inputs, list):
        return None
    words = {
        track.id: [
            (w.start, w.end, w.ignored, w.suppressed if w.audibility_locked else None)
            for w in tr.words
        ]
        for track, _ in inputs.live_tracks
        if (tr := _primary_transcript(project, track.id)) is not None
    }
    beds = _v2_state_digest(project, inputs.live_tracks, {})
    return _config_digest(
        inputs.cfg,
        inputs.shas,
        inputs.offsets,
        inputs.sample_rate,
        v2_digest={"words": words, "beds": beds},
    )


def _cached_outcomes(
    project: EpisodeProject, inputs: DebleedInputs
) -> list[DebleedTrackOutcome] | None:
    """Outcomes when every live track already carries the live ``cfg_hash``, else ``None``."""
    live = inputs.live_tracks
    if not any(t.debleed is not None and t.debleed.config_hash == inputs.cfg_hash for t, _ in live):
        return None
    if not all(
        t.debleed is None
        or (
            t.debleed.config_hash == inputs.cfg_hash
            and current_debleed_path(project, t) is not None
        )
        for t, _ in live
    ):
        return None
    return [*inputs.skipped] + [
        DebleedTrackOutcome(t.id, "cached", None, t.debleed)
        if t.debleed is not None
        else DebleedTrackOutcome(t.id, "unchanged", "clean track untouched")
        for t, _ in live
    ]


def _ready_plan(project: EpisodeProject, inputs: DebleedInputs) -> DebleedPlan | None:
    """The live ``cfg_hash``'s plan when it is readable and each entry names its own WAV and inputs."""
    try:
        plan = DebleedPlan.model_validate_json(plan_path(project, inputs.cfg_hash).read_bytes())
    except (OSError, ValidationError):
        return None
    if plan.cfg_hash != inputs.cfg_hash or any(
        t.id not in plan.tracks for t, _ in inputs.live_tracks
    ):
        return None
    for tid, meta in plan.tracks.items():
        wav = debleed_wav_path(project, tid, inputs.cfg_hash)
        if meta is not None and not (
            wav.is_file()
            and meta.path.replace("\\", "/") == workspace_relpath(project, wav)
            and (meta.config_hash, meta.source_sha256) == (inputs.cfg_hash, inputs.shas.get(tid))
        ):
            return None
    return plan


def prepare_project_debleed(
    project: EpisodeProject,
    defaults: Mapping[str, Any] | None = None,
    *,
    force: bool = False,
    progress: ProgressReporter | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> list[DebleedTrackOutcome] | None:
    """Fill the de-bleed cache; the skipped outcomes when there is nothing to run on."""
    dialogue = [t for t in project.tracks if t.role == TrackRole.DIALOGUE]
    with resolve_progress_task(
        "debleed", "Removing bleed", total=2 * len(dialogue) + 3, progress=progress
    ) as task:

        def step(message: str) -> None:
            raise_if_cancel_requested(cancel_check)
            task.advance(1, message=message)

        inputs = debleed_inputs(project, defaults, step)
        if isinstance(inputs, list):
            return inputs
        if not force and (
            _cached_outcomes(project, inputs) is not None or _ready_plan(project, inputs)
        ):
            return None
        regime, written = run_debleed_dsp(
            project,
            inputs.live_tracks,
            inputs.shas,
            inputs.offsets,
            inputs.reconciled,
            inputs.cfg,
            inputs.cfg_hash,
            inputs.sample_rate,
            step,
        )
        plan = DebleedPlan(cfg_hash=inputs.cfg_hash, regime=regime, tracks=written)
        write_bytes_atomic(plan_path(project, inputs.cfg_hash), plan.model_dump_json().encode())
    return None


def apply_prepared_debleed(
    project: EpisodeProject,
    defaults: Mapping[str, Any] | None = None,
    *,
    force: bool = False,
) -> list[DebleedTrackOutcome]:
    """Set ``track.debleed`` from the prepared plan, or raise ``debleed_stale`` when none fits."""
    inputs = debleed_inputs(project, defaults)
    if isinstance(inputs, list):
        return inputs
    if not force and (cached := _cached_outcomes(project, inputs)) is not None:
        return cached
    plan = _ready_plan(project, inputs)
    if plan is None:
        raise CodedValueError(
            "The recordings, clips or transcript changed since bleed removal was prepared, or it "
            "was never prepared; approve or run it again",
            code="debleed_stale",
        )
    outcomes = list(inputs.skipped)
    for track, _ in inputs.live_tracks:
        meta = plan.tracks[track.id]
        track.debleed = meta.model_copy(deep=True) if meta is not None else None
        status: Literal["applied", "unchanged"] = "applied" if meta is not None else "unchanged"
        reason = None if meta is not None else "clean track untouched"
        outcomes.append(DebleedTrackOutcome(track.id, status, reason, track.debleed))
    return outcomes
