from __future__ import annotations

import json
import logging
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

log = logging.getLogger(__name__)

from podcast_mcp import settings
from podcast_mcp.engines.align import load_mono_window
from podcast_mcp.engines.analysis_policy import AnalysisPolicy
from podcast_mcp.engines.media_probe import has_several_audio_streams
from podcast_mcp.engines.speaker_id_audio import (
    ENROLL_CHUNK_MIN_SEC,
    MIN_EMBED_SEC,
    _WavWindowReader,
    collect_enrollment_chunks,
    decode_window_bounds,
    plan_enrollment_chunks,
    resolve_source_audio,
    select_enrollment_windows,
)
from podcast_mcp.engines.speaker_id_backends import (
    MOCK_BACKEND_ENV,
    SPEAKER_UNAVAILABLE_MESSAGE,
    MockSpeakerBackend,
    OnnxEcapaBackend,
    SpeakerBackend,
    SpeakerBackendUnavailable,
    SpeakerModelMissing,
    SpeakerProfile,
    WindowScore,
    _cosine_similarity,
    _drop_superseded_profiles,
    _FirstBleedWindowIndex,
    _load_profile_files,
    _override_unusable,
    _rank_scores,
    _speaker_model_missing,
    classify_track_role,
    profile_cache_path,
    profile_home_track,
)
from podcast_mcp.engines.speaker_id_ops import (
    SpeakerOps,
    apply_window_labels,
    build_profile_entries,
    compare_window_tracks,
    extend_speaker_gap_intervals,
    infer_expected_speaker_count,
    run_bleed_attribution,
    run_home_speaker_gate,
)
from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.transcript_context import SpeakerIdConfig, TranscriptContext
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.progress import (
    ProgressReporter,
    resolve_progress_task,
)
from podcast_mcp.util.project_state import file_revision_key
from podcast_mcp.util.tracks import dialogue_track_ids

__all__ = [
    "MOCK_BACKEND_ENV",
    "SPEAKER_UNAVAILABLE_MESSAGE",
    "MockSpeakerBackend",
    "OnnxEcapaBackend",
    "RoleMemo",
    "SpeakerBackend",
    "SpeakerBackendUnavailable",
    "SpeakerModelMissing",
    "SpeakerProfile",
    "WindowScore",
    "_FirstBleedWindowIndex",
    "_WavWindowReader",
    "_bleed_windows",
    "_classify_role",
    "_content_digest",
    "_cosine_similarity",
    "_override_unusable",
    "_profile_content_key",
    "_profile_media_key",
    "_profile_stem_status",
    "_profile_stem_valid",
    "_rank_scores",
    "_read_window",
    "_speaker_model_missing",
    "_speech_regions",
    "_stem_path",
    "_stem_path_and_source",
    "assess_speaker_cut_role",
    "classify_track_role",
    "compare_window",
    "enroll_segment",
    "enroll_track",
    "extend_intervals_with_speaker_gaps",
    "label_track_home_speaker",
    "label_window",
    "list_profiles",
    "load_all_profiles",
    "load_profile",
    "profile_cache_path",
    "profile_home_track",
    "resolve_expected_speaker_count",
    "resolve_speaker_backend",
    "run_speaker_attribution",
    "score_window",
    "speaker_doctor",
]


class RoleMemo(dict[tuple[str, str | None, float, float], dict[str, Any] | None]):
    """Scored windows for one analysis pass, plus the one backend that scored them.

    A bare ``resolve_speaker_backend()`` builds a fresh ONNX session on every call, so each
    memo miss would otherwise load the model again; pool threads share this backend instead.
    """

    def __init__(self) -> None:
        super().__init__()
        self._backend: SpeakerBackend | None = None
        self._lock = threading.Lock()

    def backend(self) -> SpeakerBackend:
        with self._lock:
            if self._backend is None:
                self._backend = resolve_speaker_backend()
            return self._backend


# Shortest span worth embedding: below it the pinned networks cannot pad the input.
_MIN_EMBED_SEC = MIN_EMBED_SEC


def resolve_speaker_backend(
    backend_name: str | None = None,
    *,
    prefer_mock: bool = False,
) -> SpeakerBackend:
    if prefer_mock:
        return MockSpeakerBackend()
    name = (backend_name or "auto").lower()
    if name == "mock":
        return MockSpeakerBackend()
    if name not in ("ecapa-onnx", "auto"):
        raise ImportError(f"speaker backend unavailable: {name}")
    from podcast_mcp.engines.models.speaker_ecapa import (
        speaker_ecapa_override,
        speaker_ecapa_override_restriction,
        speaker_ecapa_problem,
    )

    if (restriction := speaker_ecapa_override_restriction()) is not None:
        raise SpeakerBackendUnavailable(restriction)
    problem = speaker_ecapa_problem(memoize=True)
    override = speaker_ecapa_override()
    if problem is None:
        onnx = OnnxEcapaBackend()
        if override is None:
            return onnx  # the pinned file is hash-checked; a user's own file is not
        try:
            onnx.check_loads()
            return onnx
        except Exception as exc:
            log.warning("speaker model override does not load (%s)", exc)
            problem = str(exc)
    # The mock's embeddings are made up. Only an explicit request gets them, so a
    # build without the model reports "unavailable" instead of a made-up result.
    if name == "auto" and settings.text(MOCK_BACKEND_ENV).lower() == "mock":
        return MockSpeakerBackend()
    if override is None:
        raise _speaker_model_missing()
    raise _override_unusable(problem)


def _stem_path_and_source(
    project: EpisodeProject,
    track_id: str,
    source_id: str | None = None,
) -> tuple[Path | None, str | None]:
    return resolve_source_audio(project, track_id, source_id)


def _stem_path(
    project: EpisodeProject,
    track_id: str,
    source_id: str | None = None,
) -> Path | None:
    path, _ = _stem_path_and_source(project, track_id, source_id)
    return path


def _profile_media_key(path: Path) -> str:
    """``file_revision_key``, marked ``:a0`` for media whose first audio stream is the one read."""
    key = file_revision_key(path)
    return f"{key}:a0" if has_several_audio_streams(path) else key


@lru_cache(maxsize=64)
def _content_digest(identity: tuple[str, str]) -> str:
    """Digest of the file at ``identity[0]``; the revision key in ``identity[1]`` keys the memo."""
    return sha256_file(Path(identity[0]))


def _profile_content_key(path: Path) -> str:
    """Location-independent identity of a stem: size, full-file digest and the ``:a0`` marker."""
    digest = _content_digest((str(path), file_revision_key(path)))
    key = f"{path.stat().st_size}:{digest}"
    return f"{key}:a0" if has_several_audio_streams(path) else key


def _profile_stem_status(project: EpisodeProject, profile: SpeakerProfile) -> str:
    if profile.audio_source is not None and profile.audio_source != "raw":
        return "stem_changed"
    path, _ = _stem_path_and_source(project, profile.track_id, profile.source_id)
    if path is None:
        return "stem_missing"
    if profile.stem_hash == _profile_media_key(path):
        return "ok"
    if profile.stem_content is None:
        return "legacy_key"
    # A copy changes device, inode and mtime but not size, so a size mismatch skips the hash.
    if profile.stem_content.split(":", 1)[0] != str(path.stat().st_size):
        return "stem_changed"
    if profile.stem_content == _profile_content_key(path):
        return "ok"
    return "stem_changed"


def _profile_stem_valid(project: EpisodeProject, profile: SpeakerProfile) -> bool:
    return _profile_stem_status(project, profile) == "ok"


def resolve_expected_speaker_count(
    project: EpisodeProject, cfg: SpeakerIdConfig
) -> tuple[int | None, str]:
    return infer_expected_speaker_count(project, cfg, load_profiles_fn=load_all_profiles)


_warned_stale: set[tuple[str, tuple[str, ...]]] = set()


def load_all_profiles(project: EpisodeProject) -> dict[str, SpeakerProfile]:
    out: dict[str, SpeakerProfile] = {}
    stale: list[str] = []
    for sid, prof in _load_profile_files(project).items():
        if not _profile_stem_valid(project, prof):
            log.debug("skipping stale speaker profile %s", prof.speaker_id)
            if _profile_stem_status(project, prof) != "stem_missing":
                stale.append(sid)
            continue
        out[sid] = prof
    if stale:
        marker = (str(project.workspace_path()), tuple(sorted(stale)))
        if marker not in _warned_stale:
            _warned_stale.add(marker)
            log.warning(
                "%d speaker profile(s) are out of date (%s); re-enroll with `podcast speaker enroll`",
                len(stale),
                ", ".join(sorted(stale)),
            )
    return out


def load_profile(project: EpisodeProject, identity_or_track_id: str) -> SpeakerProfile | None:
    path, _ = _stem_path_and_source(project, identity_or_track_id)
    if path is not None:
        cache = profile_cache_path(project, identity_or_track_id, _profile_media_key(path))
        if cache.is_file():
            prof = SpeakerProfile.from_dict(json.loads(cache.read_text(encoding="utf-8")))
            if _profile_stem_valid(project, prof):
                return prof
    for prof in _load_profile_files(project).values():
        if not _profile_stem_valid(project, prof):
            continue
        if prof.speaker_id == identity_or_track_id:
            return prof
        if prof.track_id == identity_or_track_id:
            return prof
        if profile_home_track(prof) == identity_or_track_id:
            return prof
    return None


def list_profiles(project: EpisodeProject) -> list[dict[str, Any]]:
    return build_profile_entries(project, status_fn=_profile_stem_status)


def _save_profile(project: EpisodeProject, profile: SpeakerProfile, stem_hash: str) -> Path:
    cache = profile_cache_path(project, profile.speaker_id, stem_hash)
    write_json_atomic(cache, profile.to_dict())
    _drop_superseded_profiles(cache, profile)
    return cache


def enroll_track(
    project: EpisodeProject,
    track_id: str,
    cfg: SpeakerIdConfig,
    backend: SpeakerBackend,
    *,
    progress: ProgressReporter | None = None,
    source_id: str | None = None,
) -> SpeakerProfile | None:
    tr = (
        project.transcript_for_source(track_id, source_id)
        if source_id is not None
        else project.transcript_for_track(track_id)
    )
    if not tr:
        return None
    effective_source_id = source_id if source_id is not None else tr.source_id
    path, audio_source = _stem_path_and_source(project, track_id, effective_source_id)
    if path is None:
        return None

    windows = select_enrollment_windows(
        tr.words,
        min_confidence=cfg.min_enrollment_confidence,
        min_word_sec=_MIN_EMBED_SEC,
    )
    chunks = plan_enrollment_chunks(
        windows,
        cfg.min_enrollment_sec,
        min_chunk_sec=ENROLL_CHUNK_MIN_SEC,
        min_span_sec=_MIN_EMBED_SEC,
    )
    if not chunks:
        return None

    total = 0.0
    embeddings: list[np.ndarray] = []
    reader = _WavWindowReader.open(path)
    try:
        for chunk_samples, chunk_dur in collect_enrollment_chunks(
            chunks,
            sample_rate=cfg.sample_rate,
            read_span=lambda start, dur: _read_window(path, start, dur, cfg.sample_rate, reader),
        ):
            embeddings.append(backend.embed(chunk_samples, cfg.sample_rate))
            total += chunk_dur
    finally:
        if reader is not None:
            reader.close()

    if not embeddings:
        return None

    mean_emb = np.mean(np.stack(embeddings), axis=0)
    stem = _profile_media_key(path)
    profile = SpeakerProfile(
        speaker_id=track_id,
        track_id=track_id,
        embedding=mean_emb.tolist(),
        enrollment_sec=total,
        stem_hash=stem,
        confidence=min(1.0, total / cfg.min_enrollment_sec),
        home_track_id=track_id,
        audio_source=audio_source,
        stem_content=_profile_content_key(path),
        source_id=effective_source_id,
    )
    _save_profile(project, profile, stem)
    text = f"Enrolled {track_id} ({total:.1f}s)"
    with resolve_progress_task(
        "speaker-enroll",
        "Speaker enrollment",
        prefer_parent=True,
        progress=progress,
    ) as task:
        task.message(text)
    return profile


def enroll_segment(
    project: EpisodeProject,
    speaker_id: str,
    track_id: str,
    start_sec: float,
    end_sec: float,
    cfg: SpeakerIdConfig,
    backend: SpeakerBackend,
    *,
    home_track_id: str | None = None,
    progress: ProgressReporter | None = None,
    source_id: str | None = None,
) -> SpeakerProfile | None:
    path, audio_source = _stem_path_and_source(project, track_id, source_id)
    if path is None or end_sec <= start_sec:
        return None
    dur = end_sec - start_sec
    if dur < cfg.min_window_sec:
        return None
    samples = load_mono_window(
        path,
        start_sec=start_sec,
        duration_sec=dur,
        sample_rate=cfg.sample_rate,
        antialias=True,
    )
    emb = backend.embed(samples, cfg.sample_rate)
    stem = _profile_media_key(path)
    profile = SpeakerProfile(
        speaker_id=speaker_id,
        track_id=track_id,
        embedding=emb.tolist(),
        enrollment_sec=dur,
        stem_hash=stem,
        confidence=min(1.0, dur / cfg.min_enrollment_sec),
        home_track_id=home_track_id or track_id,
        source_start=start_sec,
        source_end=end_sec,
        audio_source=audio_source,
        stem_content=_profile_content_key(path),
        source_id=source_id,
    )
    _save_profile(project, profile, stem)
    text = f"Enrolled {speaker_id} from {track_id} [{start_sec:.2f}-{end_sec:.2f}]"
    with resolve_progress_task(
        "speaker-enroll",
        "Speaker enrollment",
        prefer_parent=True,
        progress=progress,
    ) as task:
        task.message(text)
    return profile


def _read_window(
    path: Path, start: float, duration: float, rate: int, reader: _WavWindowReader | None
) -> np.ndarray:
    if reader is not None:
        samples = reader.window(start, duration, rate)
        if samples.size:
            return samples
    return load_mono_window(
        path, start_sec=start, duration_sec=duration, sample_rate=rate, antialias=True
    )


def _decode_window_samples(
    path: Path,
    start_sec: float,
    end_sec: float,
    cfg: SpeakerIdConfig,
    snapshot: _WavWindowReader | None = None,
) -> np.ndarray:
    decode_start, decode_dur = decode_window_bounds(start_sec, end_sec, cfg.min_window_sec)
    return _read_window(path, decode_start, decode_dur, cfg.sample_rate, snapshot)


def score_window(
    project: EpisodeProject,
    track_id: str,
    start_sec: float,
    end_sec: float,
    cfg: SpeakerIdConfig,
    backend: SpeakerBackend,
    profiles: dict[str, SpeakerProfile] | None = None,
    *,
    snapshot: _WavWindowReader | None = None,
    source_id: str | None = None,
) -> WindowScore | None:
    path = _stem_path(project, track_id, source_id)
    if path is None:
        return None
    samples = _decode_window_samples(path, start_sec, end_sec, cfg, snapshot)
    emb = backend.embed(samples, cfg.sample_rate)
    profs = profiles if profiles is not None else load_all_profiles(project)
    if not profs and profiles is None:
        for tid in dialogue_track_ids(project):
            p = load_profile(project, tid)
            if p:
                profs[p.speaker_id] = p
    if not profs:
        return None

    scores, best_id, margin, best_home = _rank_scores(emb, profs)
    return WindowScore(
        track_id=track_id,
        start_sec=start_sec,
        end_sec=end_sec,
        scores=scores,
        best_track_id=best_home,
        best_identity=best_id,
        margin=margin,
    )


def _classify_role(
    ws: WindowScore | None,
    track_id: str,
    cfg: SpeakerIdConfig,
) -> tuple[str, str | None]:
    return classify_track_role(ws, track_id, cfg)


def _live_ops() -> SpeakerOps:
    return SpeakerOps(
        score_window=score_window,
        classify_role=_classify_role,
        speech_regions=_speech_regions,
        enroll_track=enroll_track,
    )


def compare_window(
    project: EpisodeProject,
    start_sec: float,
    end_sec: float,
    cfg: SpeakerIdConfig,
    backend: SpeakerBackend,
    *,
    track_ids: list[str] | None = None,
    source_id: str | None = None,
) -> dict[str, Any]:
    expected_info = resolve_expected_speaker_count(project, cfg)
    profiles = load_all_profiles(project)
    targets = track_ids or dialogue_track_ids(project)
    return compare_window_tracks(
        project,
        targets,
        (start_sec, end_sec),
        cfg,
        backend,
        profiles,
        ops=_live_ops(),
        expected_info=expected_info,
        source_id=source_id,
    )


def label_window(
    project: EpisodeProject,
    track_id: str,
    start_sec: float,
    end_sec: float,
    cfg: SpeakerIdConfig,
    backend: SpeakerBackend,
    *,
    dry_run: bool = True,
    source_id: str | None = None,
) -> dict[str, Any]:
    tr = (
        project.transcript_for_source(track_id, source_id)
        if source_id is not None
        else project.transcript_for_track(track_id)
    )
    effective_source_id = source_id if source_id is not None else (tr.source_id if tr else None)
    ws = score_window(
        project,
        track_id,
        start_sec,
        end_sec,
        cfg,
        backend,
        source_id=effective_source_id,
    )
    if ws is None:
        return {"labeled": 0, "error": "could not score window"}
    role, _ = _classify_role(ws, track_id, cfg)
    if role == "uncertain":
        return {"labeled": 0, "role": role, "score": ws.to_dict()}

    if not tr:
        return {"labeled": 0, "error": "no transcript"}

    changed = apply_window_labels(
        tr, track_id, (start_sec, end_sec), ws, role, cfg, dry_run=dry_run
    )
    return {
        "labeled": changed,
        "role": role,
        "dry_run": dry_run,
        "score": ws.to_dict(),
    }


def assess_speaker_cut_role(
    project: EpisodeProject,
    cut_track_id: str,
    src_start: float,
    src_end: float,
    cfg: SpeakerIdConfig,
    backend: SpeakerBackend | None = None,
    *,
    profiles: dict[str, SpeakerProfile] | None = None,
    role_memo: RoleMemo | None = None,
    source_id: str | None = None,
) -> dict[str, Any] | None:
    """Classify a cut window as own, bleed or uncertain.

    ``role_memo`` is a cache the caller owns for one analysis pass: a pass holds one set of
    profiles, config and stems, so a window asked about twice (the bleed guard, then the
    cut-scope checks) is embedded once. Threads may race to fill a key, which only costs a
    duplicate embedding. Never share it across passes or with a different config or backend.
    """
    memo_key = (cut_track_id, source_id, src_start, src_end)
    if role_memo is not None and memo_key in role_memo:
        return role_memo[memo_key]
    if profiles is None:
        profiles = load_all_profiles(project)
    if not profiles:
        return None
    eng = backend or (role_memo.backend() if role_memo is not None else resolve_speaker_backend())
    ws = score_window(
        project,
        cut_track_id,
        src_start,
        src_end,
        cfg,
        eng,
        profiles=profiles,
        source_id=source_id,
    )
    if ws is None:
        if role_memo is not None:
            role_memo[memo_key] = None
        return None
    role, match_id = _classify_role(ws, cut_track_id, cfg)
    result = {
        "role": role,
        "match_identity": match_id,
        "match_home_track": ws.best_track_id if role == "bleed" else cut_track_id,
        "margin": ws.margin,
    }
    if role_memo is not None:
        role_memo[memo_key] = result
    return result


def extend_intervals_with_speaker_gaps(
    project: EpisodeProject,
    track_id: str,
    intervals: list[tuple[float, float]],
    cfg: SpeakerIdConfig,
    backend: SpeakerBackend | None = None,
) -> list[tuple[float, float]]:
    if not intervals or cfg.max_speaker_gap_sec <= 0:
        return intervals
    if not load_all_profiles(project):
        return intervals
    eng = backend or resolve_speaker_backend()
    return extend_speaker_gap_intervals(project, track_id, intervals, cfg, eng, ops=_live_ops())


def _bleed_windows(
    project: EpisodeProject, cfg: SpeakerIdConfig
) -> list[tuple[str, int, float, float, str | None]]:
    windows: list[tuple[str, int, float, float, str | None]] = []
    for tr in project.transcripts:
        for i, w in enumerate(tr.words):
            if w.audibility_status != "bleed":
                continue
            if w.end - w.start < cfg.min_window_sec:
                continue
            windows.append((tr.track_id, i, w.start, w.end, tr.source_id))
    return windows


def _speech_regions(project: EpisodeProject, track_id: str) -> list[tuple[float, float]]:
    tr = project.transcript_for_track(track_id)
    if not tr or not tr.words:
        return []
    spans: list[tuple[float, float]] = []
    for w in tr.words:
        if w.suppressed:
            continue
        if w.end <= w.start:
            continue
        spans.append((w.start, w.end))
    if not spans:
        return []
    spans.sort()
    merged: list[tuple[float, float]] = [spans[0]]
    for start, end in spans[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end + 0.05:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def label_track_home_speaker(
    project: EpisodeProject,
    cfg: SpeakerIdConfig,
    backend: SpeakerBackend,
    *,
    track_ids: list[str] | None = None,
    dry_run: bool = True,
    progress: ProgressReporter | None = None,
) -> dict[str, Any]:
    """Slide windows over speech regions and suppress non-home speaker spans."""
    profiles = load_all_profiles(project)
    if not profiles:
        return {"suppressed": 0, "error": "no profiles"}
    expected_info = resolve_expected_speaker_count(project, cfg)
    targets = track_ids or dialogue_track_ids(project)
    return run_home_speaker_gate(
        project,
        targets,
        cfg,
        backend,
        profiles,
        ops=_live_ops(),
        expected_info=expected_info,
        dry_run=dry_run,
        progress=progress,
    )


def run_speaker_attribution(
    project: EpisodeProject,
    ctx: TranscriptContext,
    *,
    dry_run: bool = True,
    policy: AnalysisPolicy | None = None,
    progress: ProgressReporter | None = None,
    backend: SpeakerBackend | None = None,
) -> dict[str, Any]:
    cfg = ctx.speaker_id
    eng = backend or resolve_speaker_backend()
    expected_info = resolve_expected_speaker_count(project, cfg)
    profiles: dict[str, SpeakerProfile] = load_all_profiles(project)
    windows = _bleed_windows(project, cfg)
    return run_bleed_attribution(
        project,
        cfg,
        eng,
        profiles,
        windows,
        ops=_live_ops(),
        expected_info=expected_info,
        dry_run=dry_run,
        progress=progress,
    )


def speaker_doctor() -> dict[str, Any]:
    available: list[str] = []
    # The mock is listed only when it was opted into: it is not a backend to recommend.
    names = ["ecapa-onnx"]
    if settings.text(MOCK_BACKEND_ENV).lower() == "mock":
        names.append("mock")
    for name in names:
        try:
            b = resolve_speaker_backend(name)
            if b.name() not in available:
                available.append(b.name())
        except ImportError:
            pass
    recommended = available[0] if available else None
    return {
        "available_backends": available,
        "recommended": recommended,
    }
