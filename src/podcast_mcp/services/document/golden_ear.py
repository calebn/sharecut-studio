"""Blind A/B golden-ear harness for tighten leave-in vs edit listening.

Orchestrates ``EditService.propose_tighten`` and ``PlayService.play_pending_preview``
on a relocated project copy. Pair mapping lives in owner-only ``key.json``;
listener files live under ``listen/`` (``manifest.json`` is blinded).
"""

from __future__ import annotations

import csv
import io
import os
import random
import shutil
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import IO, cast

from pydantic import ValidationError

from podcast_mcp.edits.audio_cache import TrackAudioCache, build_track_audio_caches
from podcast_mcp.edits.pending_preview import resolve_pending_preview, validate_pad_sec
from podcast_mcp.edits.tighten_intensity import normalize_tighten_intensity
from podcast_mcp.engines.audio_audit import detect_mains_hum
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.models import EditDecision, EditDecisionType
from podcast_mcp.project.io import (
    require_episode_project_file,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.analysis_report_results import FfmpegAstats, MainsHum
from podcast_mcp.services.document.golden_ear_results import (
    AudioRoleEntry,
    BuildResult,
    JoinMetrics,
    JoinQualityWire,
    PairAudioDiagnostics,
    PairRow,
    WavPair,
)
from podcast_mcp.services.document.golden_ear_score import (
    ALLOWED_CLASSES as ALLOWED_CLASSES,
)
from podcast_mcp.services.document.golden_ear_score import (
    DEFAULT_LIMIT as DEFAULT_LIMIT,
)
from podcast_mcp.services.document.golden_ear_score import (
    GATED_N_FLOOR as GATED_N_FLOOR,
)
from podcast_mcp.services.document.golden_ear_score import (
    LISTEN_DIRNAME as LISTEN_DIRNAME,
)
from podcast_mcp.services.document.golden_ear_score import (
    PREFER_EDIT_GATED_MIN as PREFER_EDIT_GATED_MIN,
)
from podcast_mcp.services.document.golden_ear_score import (
    _normalize_leftover as _normalize_leftover,
)
from podcast_mcp.services.document.golden_ear_score import (
    _normalize_prefer as _normalize_prefer,
)
from podcast_mcp.services.document.golden_ear_score import (
    _read_answers as _read_answers,
)
from podcast_mcp.services.document.golden_ear_score import (
    min_gated_n_for as min_gated_n_for,
)
from podcast_mcp.services.document.golden_ear_score import (
    score_golden_ear as score_golden_ear,
)
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.atomic_json import copy_file_atomic, write_json_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.progress import progress_task
from podcast_mcp.util.wav import open_wav

from .edit import EditService
from .golden_ear_workspace import (
    _prepare_workspace,
    _publish_build_workspace,
    source_fingerprint,
)
from .play import PlayService
from .play_compose_results import AuditionContextReport
from .retake_census import RETAKE_CLASSES, RetakeCensus
from .timeline import TimelineService

MAX_LIMIT = 500
DEFAULT_PAD_SEC = 2.0
ANSWERS_FIELDS = ("pair_id", "prefer", "leftover_consonant", "notes")
JOIN_ERRORS = (OSError, ValueError, CalledProcessError)


def resolve_project_file(project: Path) -> Path:
    return require_episode_project_file(project)


def parse_classes(raw: str | tuple[str, ...] | list[str] | None) -> tuple[str, ...]:
    if raw is None:
        return ALLOWED_CLASSES
    if isinstance(raw, str):
        parts = tuple(p.strip().lower() for p in raw.split(",") if p.strip())
    else:
        parts = tuple(str(p).strip().lower() for p in raw if str(p).strip())
    if not parts:
        raise CodedValueError(
            "classes must include at least one of filler, pause, repetition, restart",
            code="golden_ear_classes_required",
        )
    unknown = [p for p in parts if p not in ALLOWED_CLASSES]
    if unknown:
        raise CodedValueError(
            f"unsupported classes {unknown!r}; use filler,pause,repetition,restart",
            code="golden_ear_classes_unsupported",
        )
    return parts


def bound_limit(limit: int) -> int:
    value = int(limit)
    if value < 1 or value > MAX_LIMIT:
        raise CodedValueError(
            f"limit must be between 1 and {MAX_LIMIT}", code="golden_ear_limit_out_of_range"
        )
    return value


def _reason_class(reason: str | None, classes: tuple[str, ...]) -> str | None:
    text = reason or ""
    for name in classes:
        if text.startswith(f"{name}:"):
            return name
    return None


def _gated(join_quality: JoinMetrics) -> bool:
    return str(join_quality.get("verdict") or "") == "pass"


def _candidate_decisions(
    decisions: list[EditDecision],
    classes: tuple[str, ...],
) -> list[EditDecision]:
    out: list[EditDecision] = []
    for edit in decisions:
        if edit.applied:
            continue
        if edit.type != EditDecisionType.REMOVE:
            continue
        if _reason_class(edit.reason, classes) is None:
            continue
        out.append(edit)
    return out


def _pair_id(index: int) -> str:
    return f"pair_{index:03d}"


def _write_answers_template(path: Path, pair_ids: list[str]) -> None:
    def write(handle: IO[bytes]) -> None:
        wrapper = io.TextIOWrapper(handle, encoding="utf-8", newline="")
        try:
            writer = csv.DictWriter(wrapper, fieldnames=list(ANSWERS_FIELDS))
            writer.writeheader()
            for pair_id in pair_ids:
                writer.writerow(
                    {
                        "pair_id": pair_id,
                        "prefer": "",
                        "leftover_consonant": "",
                        "notes": "",
                    }
                )
            wrapper.flush()
        finally:
            wrapper.detach()

    atomic_write(path, write)


def _wav_frames_and_rate(path: Path) -> tuple[int, int] | None:
    try:
        with open_wav(path) as handle:
            rate = handle.getframerate()
            return (handle.getnframes(), rate) if rate > 0 else None
    except (OSError, wave.Error):
        return None


def _equalize_clip_lengths(first: Path, second: Path) -> bool:
    """Pad the shorter clip with trailing silence to the longer one's frame count.

    Neither side is trimmed, so a blind listener cannot tell Current from
    Suggested by length whichever is longer. Return False if padding is required
    but fails.
    """
    first_size = _wav_frames_and_rate(first)
    second_size = _wav_frames_and_rate(second)
    if first_size is None or second_size is None or first_size == second_size:
        return True
    (short_path, (_, rate)), (_, (long_frames, _)) = sorted(
        ((first, first_size), (second, second_size)), key=lambda clip: clip[1][0]
    )
    engine = FFmpegEngine()
    ok, _ = engine.check_available()
    if not ok:
        return False
    padded = short_path.with_suffix(".pad.wav")
    try:
        engine.pad_end_silence(short_path, padded, long_frames / rate)
        os.replace(padded, short_path)
    except JOIN_ERRORS:
        padded.unlink(missing_ok=True)
        return False
    return True


def _publish_pair_dir(staging_dir: Path, dest_dir: Path) -> None:
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    os.replace(staging_dir, dest_dir)


def _render_pair_wavs(
    play: PlayService,
    edit: EditDecision,
    pair_dir: Path,
    *,
    pad_sec: float,
    rng: random.Random,
) -> WavPair | None:
    window = resolve_pending_preview(play.project, edit.id, pad_sec=pad_sec)
    if window.suggest_reason:
        return None
    leave = play.play_pending_preview(
        edit.id,
        mode="current",
        pad_sec=pad_sec,
        dry_run=True,
        rerender=False,
    )
    edited = play.play_pending_preview(
        edit.id,
        mode="suggested",
        pad_sec=pad_sec,
        dry_run=True,
        rerender=False,
    )
    staging = pair_dir.with_name(pair_dir.name + ".partial")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True, exist_ok=True)
    edit_is_two = bool(rng.randrange(2))
    leave_name = "2.wav" if not edit_is_two else "1.wav"
    edit_name = "2.wav" if edit_is_two else "1.wav"
    try:
        copy_file_atomic(leave.wav_path, staging / leave_name)
        copy_file_atomic(edited.wav_path, staging / edit_name)
        if not _equalize_clip_lengths(staging / leave_name, staging / edit_name):
            return None
        _publish_pair_dir(staging, pair_dir)
    finally:
        if staging.exists():
            try:
                shutil.rmtree(staging)
            except OSError as exc:
                # Fail the build rather than publish an incomplete listener pair.
                raise RuntimeError("Could not discard incomplete listener pair") from exc
    return {
        "leave_file": leave_name,
        "edit_file": edit_name,
        "play_start": window.play_start,
        "play_end": window.play_end,
    }


def _pair_audition_context(
    play: PlayService, wavs: WavPair
) -> tuple[AuditionContextReport | None, str | None]:
    """Build owner-only diagnostics, recording failures without unblinding listeners."""
    try:
        return (
            play.audition_context(
                float(wavs["play_start"]),
                float(wavs["play_end"]),
                detail="summary",
                include_dsp=False,
            ),
            None,
        )
    except JOIN_ERRORS as exc:
        return None, f"{type(exc).__name__}: {exc}"


def _audio_role_entry(
    engine: FFmpegEngine, filename: str, pair_dir: Path, image_path: Path, image_relative: Path
) -> AudioRoleEntry:
    audio_path = pair_dir / filename
    entry: AudioRoleEntry = {"file": filename}
    try:
        astats = cast(FfmpegAstats, FFmpegEngine.astats(audio_path))
        entry["astats"] = astats
        if not any(value is not None for value in astats.values()):
            entry["error"] = "astats unavailable: no metrics"
        entry["hum"] = cast(MainsHum, detect_mains_hum(audio_path))
        engine.render_showwavespic(audio_path, image_path)
        entry["waveform_png"] = str(image_relative)
    except JOIN_ERRORS as exc:
        image_path.unlink(missing_ok=True)
        entry["error"] = f"{type(exc).__name__}: {exc}"
    return entry


def _pair_audio_diagnostics(
    pair_dir: Path, wavs: WavPair, diagnostics_dir: Path, pair_id: str
) -> PairAudioDiagnostics:
    """Analyze only the two rendered WAVs; keep images outside the listen pack."""
    engine = FFmpegEngine()

    def entry(role: str, filename: str) -> AudioRoleEntry:
        return _audio_role_entry(
            engine,
            str(filename),
            pair_dir,
            diagnostics_dir / f"{role}.png",
            Path("diagnostics") / pair_id / f"{role}.png",
        )

    return {
        "source": "rendered_pair_wavs",
        "current": entry("current", wavs["leave_file"]),
        "suggested": entry("suggested", wavs["edit_file"]),
    }


def _join_metrics(
    edit_svc: EditService,
    edit: EditDecision,
    audio_caches: dict[str, TrackAudioCache] | None,
) -> JoinMetrics:
    try:
        return cast(
            JoinQualityWire,
            TimelineService(edit_svc.ws)
            .join_quality(
                track_id=edit.track_id,
                cut_start=edit.start,
                cut_end=edit.end,
                timebase="source",
                audio_caches=audio_caches,
            )
            .model_dump(),
        )
    except ValidationError:
        raise
    except JOIN_ERRORS as exc:
        return {"verdict": "error", "error": f"{type(exc).__name__}: {exc}"}


def _out_has_content(out: Path) -> bool:
    if not out.exists():
        return False
    try:
        next(out.iterdir())
    except StopIteration:
        return False
    return True


def answers_have_preferences(path: Path) -> bool:
    if not path.is_file():
        return False
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            if (row.get("prefer") or "").strip():
                return True
    return False


def _render_candidate_pair(
    play: PlayService,
    edit_svc: EditService,
    edit: EditDecision,
    pair_dir: Path,
    *,
    diagnostics_dir: Path,
    pad_sec: float,
    rng: random.Random,
    census: RetakeCensus | None,
    audio_caches: dict[str, TrackAudioCache],
    class_names: tuple[str, ...],
) -> PairRow | None:
    """Render one candidate with its private QA row, or retain a census failure."""
    if census is not None and not census.renderable(edit.id):
        return None
    try:
        wavs = _render_pair_wavs(play, edit, pair_dir, pad_sec=pad_sec, rng=rng)
    except ValidationError:
        raise
    except (OSError, ValueError, KeyError, CalledProcessError) as exc:
        if census is None:
            raise
        census.render_failed(edit.id, f"{type(exc).__name__}: {exc}")
        return None
    if wavs is None:
        if census is not None:
            census.render_failed(edit.id, "Suggested pair not rendered")
        return None
    join_quality = _join_metrics(edit_svc, edit, audio_caches)
    reason_class = _reason_class(edit.reason, class_names) or "filler"
    audition_context, audition_context_error = _pair_audition_context(play, wavs)
    pair_id = pair_dir.name
    pair_diagnostics = _pair_audio_diagnostics(pair_dir, wavs, diagnostics_dir, pair_id)
    row = cast(
        PairRow,
        {
            "id": pair_id,
            "edit_id": edit.id,
            "reason": edit.reason,
            "class": reason_class,
            "track_id": edit.track_id,
            "start": edit.start,
            "end": edit.end,
            "gated": _gated(join_quality),
            "join_quality": join_quality,
            "audition_context": audition_context,
            "audition_context_source": "project_timeline_metadata_only",
            "pair_diagnostics": pair_diagnostics,
            **(
                {"audition_context_error": audition_context_error}
                if audition_context_error is not None
                else {}
            ),
            **wavs,
        },
    )
    if census is not None:
        census.rendered(row, pair_dir)
    return row


@dataclass(frozen=True)
class _BuildRunSpec:
    src_file: Path
    out: Path
    class_names: tuple[str, ...]
    cap: int
    tier: str
    pad: float
    seed: int | None


def _prepare_build_staging(out: Path, *, force: bool) -> Path:
    for answers in (out / LISTEN_DIRNAME / "answers.csv", out / "answers.csv"):
        if answers_have_preferences(answers) and not force:
            raise FileExistsError(
                f"filled answers.csv present; pass force=True to rebuild: {answers}"
            )
    if _out_has_content(out) and not force:
        raise FileExistsError(f"non-empty --out; pass force=True to rebuild: {out}")
    if force:
        (out / "key.json").unlink(missing_ok=True)
    staging = out.parent / f".{out.name}.staging"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True, exist_ok=True)
    return staging


def _render_build_pairs(
    ws: ProjectWorkspace,
    play: PlayService,
    edit_svc: EditService,
    staging: Path,
    spec: _BuildRunSpec,
    census: RetakeCensus | None,
) -> tuple[list[PairRow], int]:
    candidates = _candidate_decisions(list(ws.project.edit_decisions), spec.class_names)
    rng = random.Random(spec.seed)
    rng.shuffle(candidates)
    listen_root = staging / LISTEN_DIRNAME
    listen_root.mkdir(parents=True, exist_ok=True)
    track_ids = {
        edit.track_id
        for edit in candidates
        if edit.track_id is not None and (census is None or census.renderable(edit.id))
    }
    audio_caches = build_track_audio_caches(ws.project, track_ids) if track_ids else {}
    pairs: list[PairRow] = []
    skipped = 0
    with progress_task("golden-ear-build", "Golden-ear pairs", total=spec.cap) as task:
        task.set_phase("render", "Render leave-in and edited windows")
        for edit in candidates:
            if len(pairs) >= spec.cap:
                break
            pair_id = _pair_id(len(pairs))
            row = _render_candidate_pair(
                play,
                edit_svc,
                edit,
                listen_root / pair_id,
                diagnostics_dir=staging / "diagnostics" / pair_id,
                pad_sec=spec.pad,
                rng=rng,
                census=census,
                audio_caches=audio_caches,
                class_names=spec.class_names,
            )
            if row is None:
                skipped += 1
                continue
            pairs.append(row)
            task.advance(1, message=pair_id)
    return pairs, skipped


def _write_build_artifacts(
    staging: Path,
    spec: _BuildRunSpec,
    pairs: list[PairRow],
    skipped: int,
    census: RetakeCensus | None,
) -> BuildResult:
    listen_root = staging / LISTEN_DIRNAME
    key = {
        "intensity": spec.tier,
        "source_project": str(spec.src_file),
        "source_fingerprint": source_fingerprint(spec.src_file),
        "workspace": str(spec.out / "workspace"),
        "listen_dir": str(spec.out / LISTEN_DIRNAME),
        "pad_sec": spec.pad,
        "classes": list(spec.class_names),
        "limit": spec.cap,
        "seed": spec.seed,
        "skipped_unsuggestable": skipped,
        "pair_count": len(pairs),
        "min_gated_n": min_gated_n_for(spec.cap),
        "pairs": pairs,
    }
    manifest = {
        "pad_sec": spec.pad,
        "classes": list(spec.class_names),
        "pair_count": len(pairs),
        "pairs": [{"id": row["id"]} for row in pairs],
        "owner_only": False,
        "instructions": "Listen to 1.wav vs 2.wav. Fill prefer=1|2|tie and leftover_consonant=yes|no.",
    }
    write_json_atomic(staging / "key.json", key)
    if census is not None:
        census.write(
            staging,
            run={
                name: key[name]
                for name in (
                    "source_fingerprint",
                    "intensity",
                    "classes",
                    "limit",
                    "seed",
                    "pad_sec",
                )
            },
        )
    write_json_atomic(listen_root / "manifest.json", manifest)
    _write_answers_template(listen_root / "answers.csv", [row["id"] for row in pairs])
    _publish_build_workspace(staging, spec.out)
    return {
        "out_dir": str(spec.out),
        "listen_dir": str(spec.out / LISTEN_DIRNAME),
        "pair_count": len(pairs),
        "skipped_unsuggestable": skipped,
        "workspace": str(spec.out / "workspace"),
    }


def build_golden_ear(
    project: Path,
    out_dir: Path,
    *,
    limit: int = DEFAULT_LIMIT,
    classes: str | tuple[str, ...] | None = None,
    seed: int | None = None,
    pad_sec: float = DEFAULT_PAD_SEC,
    force: bool = False,
    intensity: str | None = None,
    retake_census: bool = False,
) -> BuildResult:
    """Propose (no apply) on a relocated copy and write blinded A/B pairs.

    ``intensity`` (light/medium/aggressive) picks the tighten preset to evaluate;
    it is recorded only in the owner's ``key.json``, never the listener manifest.
    """
    src_file = require_episode_project_file(project)
    out = Path(out_dir).expanduser().resolve()
    class_names = parse_classes(classes)
    if retake_census and (
        len(class_names) != len(RETAKE_CLASSES) or set(class_names) != set(RETAKE_CLASSES)
    ):
        raise CodedValueError(
            "retake census requires both repetition and restart classes only",
            code="retake_census_classes_required",
        )
    spec = _BuildRunSpec(
        src_file=src_file,
        out=out,
        class_names=class_names,
        cap=bound_limit(limit),
        tier=normalize_tighten_intensity(intensity),
        pad=validate_pad_sec(pad_sec),
        seed=seed,
    )
    staging = _prepare_build_staging(out, force=force)
    dest_file = _prepare_workspace(src_file, out, staging)
    ws = ProjectWorkspace.open(dest_file)
    edit_svc = EditService(ws)
    play = PlayService(ws)
    edit_svc.propose_tighten(intensity=spec.tier)
    census = RetakeCensus(ws.project, pad_sec=spec.pad) if retake_census else None
    pairs, skipped = _render_build_pairs(ws, play, edit_svc, staging, spec, census)
    return _write_build_artifacts(staging, spec, pairs, skipped, census)
