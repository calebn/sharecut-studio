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
from collections.abc import Mapping
from pathlib import Path
from typing import IO, Any, cast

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
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.atomic_json import copy_file_atomic, load_json_object, write_json_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.progress import progress_task
from podcast_mcp.util.wav import open_wav

from .edit import EditService
from .golden_ear_results import (
    AcceptanceRollup,
    AudioRoleEntry,
    BuildResult,
    JoinMetrics,
    JoinQualityWire,
    PairAudioDiagnostics,
    PairRow,
    PerClassRollups,
    ScoreReport,
    WavPair,
)
from .golden_ear_workspace import (
    _prepare_workspace,
    _publish_build_workspace,
    source_fingerprint,
)
from .play import PlayService
from .play_compose_results import AuditionContextReport
from .retake_census import RETAKE_CLASSES, RetakeCensus
from .timeline import TimelineService

DEFAULT_LIMIT = 40
MAX_LIMIT = 500
DEFAULT_PAD_SEC = 2.0
# Repetition/restart proposals use the same pending-preview A/B harness as
# fillers and pauses.  They remain review-required in the tighten path.
ALLOWED_CLASSES = ("filler", "pause", "repetition", "restart")
PREFER_EDIT_GATED_MIN = 0.90
GATED_N_FLOOR = 2
ANSWERS_FIELDS = ("pair_id", "prefer", "leftover_consonant", "notes")
LISTEN_DIRNAME = "listen"
JOIN_ERRORS = (OSError, ValueError, CalledProcessError)
_PREFER_TIE = frozenset({"tie", "same", "either"})
_LEFTOVER_YES = frozenset({"yes", "y", "true", "1"})
_LEFTOVER_NO = frozenset({"no", "n", "false", "0"})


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


def min_gated_n_for(limit: int) -> int:
    return 1 if int(limit) < GATED_N_FLOOR else GATED_N_FLOOR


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
    cap = bound_limit(limit)
    tier = normalize_tighten_intensity(intensity)
    pad = validate_pad_sec(pad_sec)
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
    dest_file = _prepare_workspace(src_file, out, staging)
    ws = ProjectWorkspace.open(dest_file)
    edit_svc = EditService(ws)
    play = PlayService(ws)
    edit_svc.propose_tighten(intensity=tier)
    census = RetakeCensus(ws.project, pad_sec=pad) if retake_census else None
    candidates = _candidate_decisions(list(ws.project.edit_decisions), class_names)
    rng = random.Random(seed)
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
    with progress_task("golden-ear-build", "Golden-ear pairs", total=cap) as task:
        task.set_phase("render", "Render leave-in and edited windows")
        for edit in candidates:
            if len(pairs) >= cap:
                break
            pair_id = _pair_id(len(pairs))
            pair_dir = listen_root / pair_id
            row = _render_candidate_pair(
                play,
                edit_svc,
                edit,
                pair_dir,
                diagnostics_dir=staging / "diagnostics" / pair_id,
                pad_sec=pad,
                rng=rng,
                census=census,
                audio_caches=audio_caches,
                class_names=class_names,
            )
            if row is None:
                skipped += 1
                continue
            pairs.append(row)
            task.advance(1, message=pair_id)
    key = {
        "intensity": tier,
        "source_project": str(src_file),
        "source_fingerprint": source_fingerprint(src_file),
        "workspace": str(out / "workspace"),
        "listen_dir": str(out / LISTEN_DIRNAME),
        "pad_sec": pad,
        "classes": list(class_names),
        "limit": cap,
        "seed": seed,
        "skipped_unsuggestable": skipped,
        "pair_count": len(pairs),
        "min_gated_n": min_gated_n_for(cap),
        "pairs": pairs,
    }
    manifest = {
        "pad_sec": pad,
        "classes": list(class_names),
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
    _publish_build_workspace(staging, out)
    return {
        "out_dir": str(out),
        "listen_dir": str(out / LISTEN_DIRNAME),
        "pair_count": len(pairs),
        "skipped_unsuggestable": skipped,
        "workspace": str(out / "workspace"),
    }


def _normalize_prefer(raw: str, meta: Mapping[str, Any]) -> str | None:
    text = raw.strip().lower().replace("_", "-").replace(" ", "")
    if not text:
        return None
    if text in _PREFER_TIE:
        return "tie"
    if text in {"1", "2"}:
        filename = f"{text}.wav"
        if filename == str(meta.get("edit_file") or ""):
            return "edit"
        if filename == str(meta.get("leave_file") or ""):
            return "leave-in"
        return None
    return None


def _normalize_leftover(raw: str) -> bool | None:
    text = raw.strip().lower()
    if text in _LEFTOVER_YES:
        return True
    if text in _LEFTOVER_NO:
        return False
    return None


def _read_answers(answers_path: Path) -> Mapping[str, Mapping[str, str | None]]:
    rows: dict[str, Mapping[str, str | None]] = {}
    with answers_path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            pair_id = (row.get("pair_id") or "").strip()
            if not pair_id or pair_id in rows:
                continue
            rows[pair_id] = row
    return rows


def score_golden_ear(out_dir: Path, answers: Path) -> ScoreReport:
    """Score a filled answers CSV against ``key.json`` in ``out_dir``."""
    root = Path(out_dir).expanduser().resolve()
    key_path = root / "key.json"
    key = load_json_object(key_path)
    if key is None:
        raise FileNotFoundError(f"missing key.json in {root}")
    pair_list = list(key.get("pairs") or [])
    pairs = {str(row["id"]): row for row in pair_list}
    pair_count = int(key.get("pair_count") or len(pair_list))
    limit = int(key.get("limit") or DEFAULT_LIMIT)
    min_gated_n = int(key.get("min_gated_n") or min_gated_n_for(limit))
    answers_path = Path(answers).expanduser()
    if not answers_path.is_absolute():
        answers_path = root / answers_path
    if not answers_path.is_file():
        listen_fallback = root / LISTEN_DIRNAME / "answers.csv"
        if listen_fallback.is_file() and answers_path.name == "answers.csv":
            answers_path = listen_fallback
        else:
            raise FileNotFoundError(f"answers file not found: {answers_path}")

    answer_rows = _read_answers(answers_path)
    scored: list[dict[str, Any]] = []
    missing_n = 0
    leftover_fails = 0
    incomplete = False
    for pair_id, meta in pairs.items():
        row = answer_rows.get(pair_id) or {}
        prefer = _normalize_prefer(row.get("prefer") or "", meta)
        leftover = _normalize_leftover(row.get("leftover_consonant") or "")
        missing = prefer is None
        answered = prefer is not None and leftover is not None
        if missing:
            missing_n += 1
            incomplete = True
            prefer = "leave-in"
        if leftover is None:
            leftover = True
            leftover_fails += 1
            incomplete = True
        elif leftover:
            leftover_fails += 1
        scored.append(
            {
                "id": pair_id,
                "prefer": prefer,
                "missing": missing,
                "answered": answered,
                "leftover_consonant": leftover,
                "class": meta.get("class") or "filler",
                "reason": meta.get("reason") or "",
                "track_id": meta.get("track_id") or "",
                "gated": bool(meta.get("gated")),
                "notes": row.get("notes") or "",
            }
        )

    def _rate(rows: list[dict[str, Any]]) -> float | None:
        if not rows:
            return None
        return sum(1 for r in rows if r["prefer"] == "edit") / len(rows)

    def _acceptance_rollup(rows: list[dict[str, Any]]) -> AcceptanceRollup:
        answered = [row for row in rows if row["answered"]]
        return {
            "n": len(rows),
            "answered_n": len(answered),
            "missing_n": len(rows) - len(answered),
            "prefer_edit": _rate(rows),
            "prefer_edit_answered": _rate(answered),
            "ties": sum(1 for row in rows if row["prefer"] == "tie"),
            "leftover_consonant_fails": sum(1 for row in rows if row["leftover_consonant"]),
        }

    gated_rows = [r for r in scored if r["gated"]]
    per_class: dict[str, AcceptanceRollup] = {}
    for name in ALLOWED_CLASSES:
        class_rows = [r for r in scored if r["class"] == name]
        per_class[name] = {
            **_acceptance_rollup(class_rows),
        }
    per_reason = {
        reason: _acceptance_rollup([row for row in scored if row["reason"] == reason])
        for reason in sorted({row["reason"] for row in scored})
    }
    per_track = {
        track_id: _acceptance_rollup([row for row in scored if row["track_id"] == track_id])
        for track_id in sorted({row["track_id"] for row in scored})
    }
    prefer_edit_gated = _rate(gated_rows)
    prefer_edit_all = _rate(scored)
    gated_n = len(gated_rows)
    gated_in_key = sum(1 for row in pair_list if row.get("gated"))
    gated_bar = (
        prefer_edit_gated is not None
        and prefer_edit_gated >= PREFER_EDIT_GATED_MIN
        and gated_n >= min_gated_n
        and gated_in_key >= min_gated_n
    )
    leftover_bar = leftover_fails == 0
    complete_bar = missing_n == 0 and not incomplete
    passed = gated_bar and leftover_bar and complete_bar
    fail_reasons: list[str] = []
    if not gated_bar:
        if prefer_edit_gated is None:
            fail_reasons.append("no gated answers")
        elif gated_n < min_gated_n or gated_in_key < min_gated_n:
            fail_reasons.append(
                f"gated_n={gated_n} gated_in_key={gated_in_key} below min_gated_n={min_gated_n}"
            )
        else:
            fail_reasons.append("gated prefer-edit below 90%")
    if not leftover_bar:
        fail_reasons.append(f"{leftover_fails} leftover-consonant fail(s)")
    if missing_n:
        fail_reasons.append(f"missing_n={missing_n} pair_count={pair_count}")
    elif incomplete:
        fail_reasons.append("incomplete leftover_consonant answers")
    if not passed:
        fail_reasons.append(
            f"pair_count={pair_count} gated_n={gated_n} n_answers={len(scored) - missing_n}"
        )
    report: ScoreReport = {
        "n_answers": len(scored) - missing_n,
        "gated_n": gated_n,
        "all_n": len(scored),
        "pair_count": pair_count,
        "missing_n": missing_n,
        "min_gated_n": min_gated_n,
        "prefer_edit_all": prefer_edit_all,
        "prefer_edit_gated": prefer_edit_gated,
        "per_class": cast(PerClassRollups, per_class),
        "per_reason": per_reason,
        "per_track": per_track,
        "leftover_consonant_fails": leftover_fails,
        "bar": (
            f"prefer-edit on gated cuts >= {PREFER_EDIT_GATED_MIN:.0%} "
            f"with gated_n >= {min_gated_n} and zero leftover-consonant fails"
        ),
        "pass": passed,
        "fail_reasons": fail_reasons,
    }
    return report
