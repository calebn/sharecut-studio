"""Cross-run step reuse for ``precorrect_transcript`` via ``artifacts/precorrect/reuse.json`` (#2890).

``run_precorrect_transcript`` is a deterministic function of the workspace transcript
context (merged with global/show glossaries), the FFmpeg decoder build, ``AnalysisPolicy``,
relevant ``render``/``gate_fill`` config, dialogue/transcript media, fills, beds, sources,
rendered stems, timeline tracks/clips/sources/chains/envelopes/applied edits, transcript
words, and speaker-ID configuration, model state, and enrolled speaker profiles.

``artifacts/precorrect/reuse.json`` caches the converged input digest, summary, and
``transcript_precorrect_report.json`` SHA-256 when ``moved`` is False (no glossary/cross-track
edits, no new speaker profile enrollment, and no transcript/duration drift occurred during
the run). On a hit, rerunning ``precorrect_transcript`` marks ``REFINE_GATE`` pending and
returns ``"reused precorrect: <summary>"`` with zero audio decodes and zero mutations. Any
mismatch, symlink, unresolvable path, unknown decoder, missing/tampered report, or corrupt
sidecar fails closed and recomputes cleanly.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import math
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from podcast_mcp.edits.transcript_precorrect import PrecorrectResult

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.analysis_policy import AnalysisPolicy
from podcast_mcp.engines.reconciliation_state import audio_state_fingerprint
from podcast_mcp.engines.ungated_audio import ffmpeg_build_id
from podcast_mcp.models import EpisodeProject, TrackRole
from podcast_mcp.project.transcript_context import (
    TranscriptContext,
    context_to_dict,
    load_transcript_context,
)
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.tracks import dialogue_track_ids, existing_stem_path, stem_path
from podcast_mcp.util.workspace_paths import resolve_under_workspace

log = logging.getLogger(__name__)

# Bump whenever run_precorrect_transcript, run_glossary_pass, run_speaker_attribution,
# run_cross_track_sync, collect_anomalous_asr_duration_flags, or report/summary formatting
# changes output for identical inputs.
ALGO_VERSION = 1
REUSE_PREFIX = "reused precorrect: "


def reuse_sidecar_path(project: EpisodeProject) -> Path:
    """``artifacts/precorrect/reuse.json``, caching converged precorrection."""
    return project.artifacts_dir() / "precorrect" / "reuse.json"


def report_artifact_path(project: EpisodeProject) -> Path:
    """``artifacts/transcript_precorrect_report.json``, written by ``run_precorrect_transcript``."""
    return project.artifacts_dir() / "transcript_precorrect_report.json"


def _sidecar_parent_has_symlink(project: EpisodeProject, sidecar: Path) -> bool:
    ws_resolved = project.workspace_path().expanduser()
    try:
        rel = sidecar.parent.relative_to(ws_resolved)
    except ValueError:
        return True
    cur = ws_resolved
    for part in rel.parts:
        if part in ("", "."):
            continue
        cur = cur / part
        if cur.is_symlink():
            return True
    return False


def forget_precorrect_reuse(project: EpisodeProject) -> None:
    """Best-effort removal of ``artifacts/precorrect/reuse.json``."""
    sidecar = reuse_sidecar_path(project)
    if _sidecar_parent_has_symlink(project, sidecar):
        return
    try:
        sidecar.unlink(missing_ok=True)
    except OSError as exc:
        log.warning("could not remove precorrect reuse sidecar: %s", exc)


def _walk_has_symlink(ws_resolved: Path, parts: tuple[str, ...]) -> bool:
    cur = ws_resolved
    depth = 0
    for part in parts:
        if part in ("", "."):
            continue
        if part == "..":
            if depth == 0:
                return True
            cur = cur.parent
            depth -= 1
            continue
        cur = cur / part
        depth += 1
        if cur.is_symlink():
            return True
    return False


def _has_workspace_symlink(project: EpisodeProject, raw_path: str | Path) -> bool:
    """True when *raw_path* traverses or ends at a symlink, or lies outside the workspace."""
    raw = Path(raw_path).expanduser()
    ws_raw = Path(project.workspace_dir).expanduser()
    ws_resolved = project.workspace_path().expanduser()

    if raw.is_absolute():
        if raw.is_symlink():
            return True
        rel: Path | None = None
        for base in (ws_raw, ws_resolved):
            try:
                rel = raw.relative_to(base)
                break
            except ValueError:
                continue
        if rel is None:
            return True
        return _walk_has_symlink(ws_resolved, rel.parts)

    return _walk_has_symlink(ws_resolved, raw.parts)


def _resolve_regular_entry(
    project: EpisodeProject, raw_path: str | Path, *, want_dir: bool = False
) -> Path | None:
    raw_str = str(raw_path)
    if not raw_str:
        return None
    try:
        if _has_workspace_symlink(project, raw_path):
            return None
        resolved = resolve_under_workspace(project, raw_str)
        if resolved.is_symlink():
            return None
        st = resolved.lstat()
        if want_dir:
            if not stat.S_ISDIR(st.st_mode):
                return None
        elif not stat.S_ISREG(st.st_mode):
            return None
        return resolved
    except (OSError, ValueError, RuntimeError):
        return None


def _resolve_regular_file(project: EpisodeProject, raw_path: str | Path) -> Path | None:
    """Resolve *raw_path* under workspace; fail closed on symlinks, escapes, or non-regular files."""
    return _resolve_regular_entry(project, raw_path, want_dir=False)


def _resolve_regular_dir(project: EpisodeProject, raw_path: str | Path) -> Path | None:
    """Resolve *raw_path* under workspace; fail closed on symlinks, escapes, or non-directories."""
    return _resolve_regular_entry(project, raw_path, want_dir=True)


class _UnserializableConfigError(Exception):
    """Internal sentinel for config values that cannot be safely JSON-snapshotted."""


def _json_safe_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise _UnserializableConfigError("non-finite float in config snapshot")
        return value
    if isinstance(value, Mapping):
        return _json_safe_mapping(value)
    if isinstance(value, (list, tuple)):
        return [_json_safe_value(item) for item in value]
    raise _UnserializableConfigError(f"unsupported config value type: {type(value).__name__}")


def _json_safe_mapping(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise _UnserializableConfigError(
            f"expected mapping for config snapshot, got {type(raw).__name__}"
        )
    out: dict[str, Any] = {}
    for key, val in raw.items():
        if not isinstance(key, str):
            raise _UnserializableConfigError(
                f"expected string key in config snapshot, got {type(key).__name__}"
            )
        if key.startswith("_"):
            continue
        out[key] = _json_safe_value(val)
    return out


def _decoder_id() -> list[Any] | None:
    """The FFmpeg build used to decode audio, or None when unavailable (fail closed)."""
    try:
        build_id = ffmpeg_build_id()
    except (FFmpegPairResolutionError, OSError):
        return None
    try:
        return [_json_safe_value(item) for item in build_id]
    except _UnserializableConfigError:
        return None


def _stamp_workspace_file(
    project: EpisodeProject, ws_resolved: Path, path: Path
) -> list[Any] | None:
    resolved = _resolve_regular_file(project, path)
    if resolved is None:
        return None
    try:
        rel = resolved.relative_to(ws_resolved).as_posix()
        return [rel, list(file_stamp(resolved))]
    except (OSError, ValueError):
        return None


def _audio_stamps(
    project: EpisodeProject, defaults: EffectiveConfig
) -> tuple[list[Any], list[Any]] | None:
    """Collect full file stamps for referenced media/fills/beds/sources and fresh/existing stems."""
    from podcast_mcp.engines.audio_audit import _fresh_stem_path

    transcript_tracks = {tr.track_id for tr in project.transcripts}
    rels: set[str] = set()
    for track in project.tracks:
        if track.role != TrackRole.DIALOGUE and track.id not in transcript_tracks:
            continue
        if track.media is not None:
            rels.add(track.media.path)
        if track.gate_fill is not None:
            rels.add(track.gate_fill.path)
        if track.room_tone is not None:
            rels.add(track.room_tone.path)
    for source in project.sources:
        rels.add(source.path)

    media_stamps: list[Any] = []
    for rel in sorted(rels):
        resolved = _resolve_regular_file(project, rel)
        if resolved is None:
            return None
        try:
            stamp = list(file_stamp(resolved))
        except OSError:
            return None
        media_stamps.append([rel, stamp])

    ws_resolved = project.workspace_path().expanduser()
    stem_stamps: list[Any] = []
    for tid in sorted(dialogue_track_ids(project)):
        fresh = _fresh_stem_path(project, tid, defaults=defaults)
        fresh_entry: Any = None
        if fresh is not None:
            fresh_entry = _stamp_workspace_file(project, ws_resolved, fresh)
            if fresh_entry is None:
                return None

        raw_stem = stem_path(project, tid)
        if _has_workspace_symlink(project, raw_stem) or raw_stem.is_symlink():
            return None
        existing = existing_stem_path(project, tid)
        existing_entry: Any = None
        if existing is not None:
            existing_entry = _stamp_workspace_file(project, ws_resolved, existing)
            if existing_entry is None:
                return None

        stem_stamps.append([tid, fresh_entry, existing_entry])

    return media_stamps, stem_stamps


def _speaker_id_inputs(project: EpisodeProject, ctx: TranscriptContext) -> dict[str, Any] | None:
    """Capture speaker-ID backend, model file stamp, and enrolled profile file stamps."""
    from podcast_mcp import settings
    from podcast_mcp.edits import transcript_precorrect
    from podcast_mcp.engines.models.speaker_ecapa import (
        SpeakerEcapaMissingError,
        _pin,
        speaker_ecapa_override,
        speaker_ecapa_override_restriction,
        speaker_ecapa_path,
    )
    from podcast_mcp.engines.speaker_id import MOCK_BACKEND_ENV

    run_speaker, skip_reason = transcript_precorrect._should_run_speaker(project, ctx, [])
    if not run_speaker:
        return {"run": False, "skip_reason": skip_reason}

    backend_cfg = (getattr(ctx.speaker_id, "backend", None) or "auto").lower()
    mock_env = settings.text(MOCK_BACKEND_ENV).lower() == "mock"
    override = speaker_ecapa_override()
    restriction = speaker_ecapa_override_restriction()
    try:
        model_path = speaker_ecapa_path()
        pin_sha = _pin()[1] if override is None else None
    except (SpeakerEcapaMissingError, OSError):
        return None

    # Stamp the model file instead of hashing the ~83 MB ONNX binary on every check.
    model_stamp: list[Any] | None = None
    if model_path.is_file():
        try:
            model_stamp = list(file_stamp(model_path))
        except OSError:
            return None

    ws_resolved = project.workspace_path().expanduser()
    profiles_dir = project.artifacts_dir() / "speaker_profiles"
    if _has_workspace_symlink(project, profiles_dir):
        return None
    profile_stamps: list[Any] = []
    if profiles_dir.exists() or profiles_dir.is_symlink():
        resolved_dir = _resolve_regular_dir(project, profiles_dir)
        if resolved_dir is None:
            return None
        try:
            entries = sorted(resolved_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            return None
        for entry in entries:
            if entry.is_symlink():
                return None
            stamped = _stamp_workspace_file(project, ws_resolved, entry)
            if stamped is None:
                return None
            profile_stamps.append(stamped)

    return {
        "run": True,
        "backend": backend_cfg,
        "mock_env": mock_env,
        "override": str(override) if override is not None else None,
        "restriction": restriction,
        "pin_sha": pin_sha,
        "model_stamp": model_stamp,
        "profiles": profile_stamps,
    }


def precorrect_input_key(
    project: EpisodeProject,
    *,
    policy: AnalysisPolicy,
    defaults: EffectiveConfig,
) -> tuple[str, tuple[list[Any], list[Any]]] | None:
    """Return ``(digest, stamps)`` covering every input to ``run_precorrect_transcript``, or None."""
    ctx = load_transcript_context(project.workspace_path())
    decoder = _decoder_id()
    if decoder is None:
        return None
    stamps = _audio_stamps(project, defaults)
    if stamps is None:
        return None
    speaker_inputs = _speaker_id_inputs(project, ctx)
    if speaker_inputs is None:
        return None

    try:
        context_snapshot = _json_safe_value(context_to_dict(ctx))
        policy_snapshot = _json_safe_value(dataclasses.asdict(policy))
        render_cfg = _json_safe_mapping(defaults.get("render"))
        gate_fill_cfg = _json_safe_mapping(defaults.get("gate_fill"))
    except _UnserializableConfigError:
        return None

    payload: dict[str, Any] = {
        "algo": ALGO_VERSION,
        "context": context_snapshot,
        "policy": policy_snapshot,
        "decoder": decoder,
        "audio_fp": audio_state_fingerprint(project, defaults=defaults),
        "media_stamps": stamps[0],
        "stem_stamps": stamps[1],
        "render_cfg": render_cfg,
        "gate_fill_cfg": gate_fill_cfg,
        "tracks": [
            t.model_dump(mode="json", exclude={"balance_basis", "fader_db", "proxy"})
            for t in project.tracks
        ],
        "clips": [c.model_dump(mode="json") for c in project.clips],
        "sources": [s.model_dump(mode="json") for s in project.sources],
        "processing_chains": [ch.model_dump(mode="json") for ch in project.processing_chains],
        "automation_envelopes": [e.model_dump(mode="json") for e in project.automation_envelopes],
        "applied_edits": [e.model_dump(mode="json") for e in project.edit_decisions if e.applied],
        "duration_sec": project.timeline.duration_sec,
        "transcripts": [tr.model_dump(mode="json") for tr in project.transcripts],
        "speaker_id": speaker_inputs,
    }
    try:
        text = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest(), stamps


def _load_reusable_summary(project: EpisodeProject, *, expected_key: str) -> str | None:
    """Load and strictly validate cached summary and report SHA-256, or return None."""
    sidecar = _resolve_regular_file(project, reuse_sidecar_path(project))
    if sidecar is None:
        return None
    try:
        data = load_json_object(sidecar)
    except (ValueError, OSError):
        return None
    if not data:
        return None

    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version != ALGO_VERSION:
        return None
    if data.get("moved") is not False:
        return None
    stored_key = data.get("key")
    if not isinstance(stored_key, str) or stored_key != expected_key:
        return None
    summary = data.get("summary")
    if not isinstance(summary, str) or not summary:
        return None
    report_sha256 = data.get("report_sha256")
    if not isinstance(report_sha256, str) or not report_sha256:
        return None

    report_path = _resolve_regular_file(project, report_artifact_path(project))
    if report_path is None:
        return None
    try:
        if sha256_file(report_path) != report_sha256:
            return None
    except OSError:
        return None
    return summary


def format_precorrect_summary(result: PrecorrectResult) -> str:
    """Format the human-readable summary string for ``PrecorrectResult``."""
    parts = [
        f"{result.glossary_applied} glossary",
        f"{result.cross_track_applied} cross-track",
    ]
    if result.speaker_ran:
        speaker = result.report.get("speaker_attribution") or {}
        changed = speaker.get("attributions_changed")
        if changed is not None:
            parts.append(f"{changed} speaker attrs")
        else:
            parts.append("speaker ran")
    elif result.speaker_skipped_reason:
        parts.append(f"speaker skipped ({result.speaker_skipped_reason})")
    deferred = len(result.report.get("deferred_queue") or [])
    if deferred:
        parts.append(f"{deferred} deferred")
    return ", ".join(parts)


def precorrect_with_reuse(
    project: EpisodeProject,
    *,
    policy: AnalysisPolicy,
    defaults: EffectiveConfig,
) -> str:
    """Run ``precorrect_transcript`` with cross-run reuse via ``artifacts/precorrect/reuse.json``."""
    from podcast_mcp.edits import transcript_precorrect
    from podcast_mcp.edits.transcript_refine_status import REFINE_GATE

    before = precorrect_input_key(project, policy=policy, defaults=defaults)
    if before is not None:
        cached = _load_reusable_summary(project, expected_key=before[0])
        if cached is not None:
            REFINE_GATE.mark_pending(project)
            return f"{REUSE_PREFIX}{cached}"

    forget_precorrect_reuse(project)
    result = transcript_precorrect.run_precorrect_transcript(
        project, dry_run=False, policy=policy, defaults=defaults
    )
    summary = format_precorrect_summary(result)

    after = precorrect_input_key(project, policy=policy, defaults=defaults)
    if before is not None and after is not None and before[1] == after[1]:
        report_path = _resolve_regular_file(project, report_artifact_path(project))
        if report_path is not None:
            moved = (
                (before[0] != after[0])
                or (result.glossary_applied > 0)
                or (result.cross_track_applied > 0)
            )
            sidecar = reuse_sidecar_path(project)
            if _sidecar_parent_has_symlink(project, sidecar):
                log.warning("refusing to write precorrect reuse sidecar under symlinked directory")
            else:
                try:
                    write_json_atomic(
                        sidecar,
                        {
                            "version": ALGO_VERSION,
                            "key": after[0],
                            "moved": moved,
                            "report_sha256": sha256_file(report_path),
                            "summary": summary,
                        },
                    )
                except OSError as exc:
                    log.warning("could not write precorrect reuse sidecar: %s", exc)

    return summary
