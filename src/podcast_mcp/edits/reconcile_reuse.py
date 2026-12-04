"""Cross-run and post-assemble pass-2 step reuse for ``reconcile_transcript`` (#2890).

``reconcile_transcript``'s verdict is a pure function of the project's dialogue audio
(raw media/sources, gate fills, room-tone beds, and any fresh rendered stems), the FFmpeg
decoder build, ``AnalysisPolicy``, relevant ``render``/``gate_fill`` config, timeline
tracks/clips/sources/chains/envelopes/applied edits, transcript words, and
``combined_transcript``.

``artifacts/reconcile/reuse.json`` caches the input digest and converged counts left by a
finished run when ``reconciliation_stale`` is False and ``last_reconciliation_hash`` matches
``audio_state_fingerprint``. On a hit, rerunning ``reconcile_transcript`` (including pass 2
after a no-op ``assemble_timeline``) returns the converged counts with zero audio decodes
and zero project mutations. Any mismatch, symlink, unresolvable path, unknown decoder, or
corrupt sidecar fails closed and recomputes cleanly.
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
from typing import Any, TypeGuard

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.analysis_policy import AnalysisPolicy
from podcast_mcp.engines.reconciliation_state import audio_state_fingerprint
from podcast_mcp.engines.ungated_audio import ffmpeg_build_id
from podcast_mcp.models import EpisodeProject, TrackRole
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.tracks import dialogue_track_ids
from podcast_mcp.util.workspace_paths import resolve_under_workspace

log = logging.getLogger(__name__)

# Bump whenever reconcile_transcript, compute_word_audibility_map, word_targets,
# overlap_text_match_losers, or rebuild_combined changes output for identical inputs.
ALGO_VERSION = 1
_SUPPORTED_MODES = frozenset({"reconcile", "flag", "suggest"})


def reuse_sidecar_path(project: EpisodeProject) -> Path:
    """``artifacts/reconcile/reuse.json``, caching converged transcript reconciliation."""
    return project.artifacts_dir() / "reconcile" / "reuse.json"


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


def forget_reconcile_reuse(project: EpisodeProject) -> None:
    """Best-effort removal of ``artifacts/reconcile/reuse.json``."""
    sidecar = reuse_sidecar_path(project)
    if _sidecar_parent_has_symlink(project, sidecar):
        return
    try:
        sidecar.unlink(missing_ok=True)
    except OSError as exc:
        log.warning("could not remove reconcile reuse sidecar: %s", exc)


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
        cur = ws_resolved
        for part in rel.parts:
            if part in ("", "."):
                continue
            cur = cur / part
            if part == ".." or cur.is_symlink():
                return True
        return False

    cur = ws_resolved
    for part in raw.parts:
        if part in ("", "."):
            continue
        cur = cur / part
        if part != ".." and cur.is_symlink():
            return True
    return False


def _resolve_regular_file(project: EpisodeProject, raw_path: str | Path) -> Path | None:
    """Resolve *raw_path* under workspace; fail closed on symlinks, escapes, or non-regular files."""
    raw_str = str(raw_path)
    if not raw_str:
        return None
    try:
        if _has_workspace_symlink(project, raw_path):
            return None
        resolved = resolve_under_workspace(project, raw_str)
        if resolved.is_symlink() or not resolved.is_file():
            return None
        st = resolved.lstat()
        if not stat.S_ISREG(st.st_mode):
            return None
        return resolved
    except (OSError, ValueError, RuntimeError):
        return None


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


def _audio_stamps(
    project: EpisodeProject, defaults: EffectiveConfig
) -> tuple[list[Any], list[Any]] | None:
    """Collect full file stamps for all referenced media/fills/beds/sources and fresh stems."""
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
        stem = _fresh_stem_path(project, tid, defaults=defaults)
        if stem is None:
            stem_stamps.append([tid, None])
            continue
        resolved_stem = _resolve_regular_file(project, stem)
        if resolved_stem is None:
            return None
        try:
            stem_rel = resolved_stem.relative_to(ws_resolved).as_posix()
            stamp = list(file_stamp(resolved_stem))
        except (OSError, ValueError):
            return None
        stem_stamps.append([tid, stem_rel, stamp])

    return media_stamps, stem_stamps


def reconcile_input_key(
    project: EpisodeProject,
    *,
    policy: AnalysisPolicy,
    defaults: EffectiveConfig,
    audio_fp: str | None = None,
) -> tuple[str, str, tuple[list[Any], list[Any]]] | None:
    """Return ``(digest, audio_fp, stamps)`` covering every input to reconciliation, or None."""
    if policy.transcript_mode not in _SUPPORTED_MODES:
        return None
    decoder = _decoder_id()
    if decoder is None:
        return None
    stamps = _audio_stamps(project, defaults)
    if stamps is None:
        return None
    try:
        render_cfg = _json_safe_mapping(defaults.get("render"))
        gate_fill_cfg = _json_safe_mapping(defaults.get("gate_fill"))
    except _UnserializableConfigError:
        return None

    fp = audio_state_fingerprint(project, defaults=defaults) if audio_fp is None else audio_fp
    combined_digest = (
        hashlib.sha256(project.combined_transcript.model_dump_json().encode("utf-8")).hexdigest()
        if project.combined_transcript is not None
        else None
    )
    payload: dict[str, Any] = {
        "algo": ALGO_VERSION,
        "audio_fp": fp,
        "policy": dataclasses.asdict(policy),
        "decoder": decoder,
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
        "transcripts": [
            [
                tr.track_id,
                tr.source_id,
                [
                    [
                        w.text,
                        w.start,
                        w.end,
                        w.confidence,
                        w.ignored,
                        w.audibility_locked,
                        w.suppressed,
                        w.audibility_status,
                        w.dominant_track,
                        w.suspect_hallucination,
                    ]
                    for w in tr.words
                ],
            ]
            for tr in project.transcripts
        ],
        "combined_digest": combined_digest,
    }
    try:
        text = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest(), fp, stamps


def _is_non_bool_nonneg_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _load_reusable_counts(
    project: EpisodeProject, *, expected_key: str, mode: str
) -> dict[str, int] | None:
    """Load and strictly validate cached counts from ``reuse.json``, or return None."""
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
    if not _is_non_bool_nonneg_int(version) or version != ALGO_VERSION:
        return None

    stored_key = data.get("key")
    stored_mode = data.get("mode")
    if not isinstance(stored_key, str) or stored_key != expected_key:
        return None
    if not isinstance(stored_mode, str) or stored_mode != mode:
        return None

    suppress_count = data.get("suppress_count")
    unsuppress_count = data.get("unsuppress_count")
    reattribute_count = data.get("reattribute_count")
    if not (
        _is_non_bool_nonneg_int(suppress_count)
        and _is_non_bool_nonneg_int(unsuppress_count)
        and _is_non_bool_nonneg_int(reattribute_count)
    ):
        return None

    if mode == "reconcile" and (
        suppress_count != 0 or unsuppress_count != 0 or reattribute_count != 0
    ):
        return None

    return {
        "suppress_count": suppress_count,
        "unsuppress_count": unsuppress_count,
        "reattribute_count": reattribute_count,
        "status_updates": 0,
    }


def reconcile_with_reuse(
    project: EpisodeProject,
    *,
    policy: AnalysisPolicy,
    defaults: EffectiveConfig,
    allow_record: bool = True,
) -> dict[str, Any]:
    """Run ``reconcile_transcript`` step with cross-run and post-assemble pass-2 reuse."""
    from podcast_mcp.edits import transcript_reconcile

    if policy.transcript_mode == "off":
        forget_reconcile_reuse(project)
        return {
            "suppress_count": 0,
            "unsuppress_count": 0,
            "reattribute_count": 0,
            "status_updates": 0,
            "applied": False,
            "reused": False,
        }

    before = reconcile_input_key(project, policy=policy, defaults=defaults)
    if (
        before is not None
        and not project.reconciliation_stale
        and project.last_reconciliation_hash == before[1]
        and project.combined_transcript is not None
    ):
        cached = _load_reusable_counts(project, expected_key=before[0], mode=policy.transcript_mode)
        if cached is not None:
            return {**cached, "applied": True, "reused": True}

    forget_reconcile_reuse(project)
    result = transcript_reconcile.run_reconciliation(
        project, policy=policy, dry_run=None, defaults=defaults
    )

    if (
        allow_record
        and policy.transcript_mode in _SUPPORTED_MODES
        and project.combined_transcript is not None
        and not project.reconciliation_stale
    ):
        after = reconcile_input_key(project, policy=policy, defaults=defaults)
        if (
            after is not None
            and project.last_reconciliation_hash == after[1]
            and before is not None
            and before[2] == after[2]
        ):
            if policy.transcript_mode == "reconcile":
                suppress_count = 0
                unsuppress_count = 0
                reattribute_count = 0
            else:
                suppress_count = int(result.get("suppress_count", 0))
                unsuppress_count = int(result.get("unsuppress_count", 0))
                reattribute_count = int(result.get("reattribute_count", 0))
            sidecar = reuse_sidecar_path(project)
            if _sidecar_parent_has_symlink(project, sidecar):
                log.warning("refusing to write reconcile reuse sidecar under symlinked directory")
            else:
                try:
                    write_json_atomic(
                        sidecar,
                        {
                            "version": ALGO_VERSION,
                            "key": after[0],
                            "mode": policy.transcript_mode,
                            "suppress_count": suppress_count,
                            "unsuppress_count": unsuppress_count,
                            "reattribute_count": reattribute_count,
                        },
                    )
                except OSError as exc:
                    log.warning("could not write reconcile reuse sidecar: %s", exc)

    return result
