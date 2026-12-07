"""Per-track prosody profile cache: compute once (pipeline), read many (audition context).

``engines/prosody.py`` computes; this module owns the cache file naming (mirrors the
ASR transcript cache: ``transcripts/prosody/{track_id}_{audio16}_{inputs16}.json``),
audio-identity reuse (``edits.transcript_reuse.audio_identity``), and the
timeline-mapped window handed to ``audition_context`` (see #196) and the GUI overlay
reader (:func:`prosody_overlay`, #719).

The reader (:func:`load_track_profile`) never hashes audio: it lists this track's
cache files (one after the writer prunes), picks the newest, and compares its stored
``audio_size``/``audio_mtime_ns`` against ``stat()`` plus a words fingerprint (memoized
in memory on the transcript's words revision by :func:`track_words_fingerprint`, #729),
and, when the caller passes its staged ``prosody.*`` params, compares the stored
``params`` with them (``params=None``, i.e. nothing staged, trusts the stored params).
The writer (:func:`run_prosody_analysis`) is the only thing that hashes audio or
reruns Praat, and refreshes those stat fields on a reuse (e.g. a touch with no content
change).
"""

from __future__ import annotations

import bisect
import contextlib
import json
import logging
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.transcript_reuse import audio_identity
from podcast_mcp.engines.dynamics_calibration import (
    f0_p10_from_prosody_segments,
    file_f0_p10_hz,
)
from podcast_mcp.engines.gate_fill import current_gate_fill_path
from podcast_mcp.engines.level_profile import LevelProfile
from podcast_mcp.engines.media_probe import has_several_audio_streams
from podcast_mcp.engines.prosody import (
    ProsodyParams,
    WordSpan,
    analyze_prosody_file,
    parselmouth_version,
)
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.transcribe import TranscribeJob, cache_id_part, track_transcribe_job
from podcast_mcp.models import EpisodeProject, Transcript
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.file_locks import hold_shared_file_lock
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.intervals import HalfOpenIntervalIndex
from podcast_mcp.util.progress import raise_if_cancel_requested, resolve_progress_task
from podcast_mcp.util.project_state import prosody_lock_path
from podcast_mcp.util.timebase import SourceSec, TimelineSec, timeline_span_dicts
from podcast_mcp.util.tracks import dialogue_track_ids
from podcast_mcp.util.wer import normalize_token
from podcast_mcp.util.workspace_paths import resolve_cache_file

log = logging.getLogger(__name__)

PROFILE_SCHEMA = "prosody_profile.v1"
ALGORITHM_VERSION = (
    5  # 5: wordless-track segments start at the track's own audibility floor (#1443)
)
MAX_WINDOW_SEGMENTS = 6
# Waiters time out only behind a track tens of hours long at ~0.31s/audio-min (docs/pipeline.md).
PROSODY_LOCK_TIMEOUT_SEC = 600.0
OVERLAY_SCHEMA = "prosody_overlay.v1"
_OVERLAY_UNAVAILABLE_HINT = "The cached prosody profile could not be read; re-run analyze_prosody."
_ENERGY_THIRD_KEYS = ("start_third_db", "mid_third_db", "end_third_db")
_WORD_MATCH_TOLERANCE_SEC = 0.25
# ``_{audio16}_{inputs16}.json`` after the track's cache id, so ``host`` never matches ``host_b``.
_PROFILE_SUFFIX_RE = re.compile(r"_[0-9a-f]{16}_[0-9a-f]{16}\.json")
_WORDS_FP_MEMO_KEY = "prosody.words_fingerprint"


def prosody_dir(project: EpisodeProject) -> Path:
    return project.transcripts_dir() / "prosody"


def _transcript_spans(tr: Transcript | None) -> list[WordSpan]:
    """Word timings for a transcript: not suppressed, not a suspected hallucination."""
    if tr is None:
        return []
    return [
        WordSpan(w.text, w.start, w.end)
        for w in tr.words
        if not w.suppressed and not w.suspect_hallucination
    ]


def profile_words(project: EpisodeProject, track_id: str) -> list[WordSpan]:
    """Word timings for ``track_id``: not suppressed, not a suspected hallucination."""
    return _transcript_spans(project.transcript_for_source(track_id, None))


def words_fingerprint(words: list[WordSpan]) -> str:
    """A short hash of word text+timing, stable regardless of list order."""
    rows = sorted((round(w.start, 3), round(w.end, 3), w.text) for w in words)
    payload = json.dumps(rows, separators=(",", ":"))
    return short_digest(payload)


def track_words_fingerprint(project: EpisodeProject, track_id: str) -> str:
    """``words_fingerprint(profile_words(project, track_id))``, memoized on the transcript (#729).

    Recomputed (an O(words) sort + sha256, tens of ms at ~18k words) only after a
    transcript words change in this process (``Transcript.memoize_words``), so an
    in-place edit such as ``refresh_silence_flags`` is never missed. The revision is
    process-wide: a words edit on any other track or project also forces one recompute
    here.

    Callers must own ``project`` for the call (a per-request ``EpisodeProject``, as
    ``audition_context``, :func:`prosody_overlay` (``GET /api/project/prosody``) and the
    guest share route build today) or hold
    ``util.project_state.project_state_lock(project)`` while another thread may edit its
    words in place; see ``TranscriptWords.memoized``.
    """
    tr = project.transcript_for_source(track_id, None)
    if tr is None:
        return words_fingerprint([])
    return tr.memoize_words(_WORDS_FP_MEMO_KEY, lambda: words_fingerprint(_transcript_spans(tr)))


def _track_gate_fill(project: EpisodeProject, track_id: str) -> tuple[Path | None, str | None]:
    track = project.track_by_id(track_id)
    if track is None:
        return None, None
    fill_path = current_gate_fill_path(project, track)
    if fill_path is None:
        return None, None
    try:
        stamp = file_stamp(fill_path)
    except OSError:
        return None, None
    return fill_path, f"{fill_path.name}:{stamp.size}:{stamp.mtime_ns}"


def inputs_key(params: ProsodyParams, words_fp: str, *, gate_fill_key: str | None = None) -> str:
    data: dict[str, Any] = {
        "algo_version": ALGORITHM_VERSION,
        "params": params.key(),
        "parselmouth": parselmouth_version(),
        "words": words_fp,
    }
    if gate_fill_key is not None:
        data["gate_fill"] = gate_fill_key
    payload = json.dumps(data, sort_keys=True)
    return short_digest(payload)


def profile_path(project: EpisodeProject, track_id: str, audio16: str, inputs16: str) -> Path:
    name = f"{cache_id_part(track_id)}_{audio16}_{inputs16}.json"
    return resolve_cache_file(prosody_dir(project), name, kind="prosody", cache_id=track_id)


def _lock_path(project: EpisodeProject, track_id: str) -> Path:
    lock = prosody_lock_path(prosody_dir(project), cache_id_part(track_id))
    return resolve_cache_file(lock.parent, lock.name, kind="prosody", cache_id=track_id)


@dataclass
class ProsodyProfile:
    """One track's cached prosody profile. No absolute paths are stored in it."""

    track_id: str
    schema: str = PROFILE_SCHEMA
    audio_sha256: str | None = None
    audio_size: int | None = None
    audio_mtime_ns: int | None = None
    words_fingerprint: str = ""
    algorithm_version: int = 0
    params: dict[str, Any] = field(default_factory=dict)
    engine: dict[str, Any] = field(default_factory=dict)
    segments: list[dict[str, Any]] = field(default_factory=list)
    computed_at: float = 0.0
    audio_stream: int | None = None
    gate_fill_key: str | None = None

    def to_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "schema": self.schema,
            "track_id": self.track_id,
            "audio_sha256": self.audio_sha256,
            "audio_size": self.audio_size,
            "audio_mtime_ns": self.audio_mtime_ns,
            "words_fingerprint": self.words_fingerprint,
            "algorithm_version": self.algorithm_version,
            "params": self.params,
            "engine": self.engine,
            "segments": self.segments,
            "computed_at": self.computed_at,
        }
        if self.audio_stream is not None:
            data["audio_stream"] = self.audio_stream
        if self.gate_fill_key is not None:
            data["gate_fill_key"] = self.gate_fill_key
        return data

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> ProsodyProfile:
        return cls(
            track_id=str(data.get("track_id", "")),
            schema=str(data.get("schema", PROFILE_SCHEMA)),
            audio_sha256=data.get("audio_sha256"),
            audio_size=data.get("audio_size"),
            audio_mtime_ns=data.get("audio_mtime_ns"),
            words_fingerprint=str(data.get("words_fingerprint", "")),
            algorithm_version=int(data.get("algorithm_version") or 0),
            params=dict(data.get("params") or {}),
            engine=dict(data.get("engine") or {}),
            segments=list(data.get("segments") or []),
            computed_at=float(data.get("computed_at") or 0.0),
            audio_stream=data.get("audio_stream"),
            gate_fill_key=data.get("gate_fill_key"),
        )


@dataclass
class ProsodyRunResult:
    computed: list[str] = field(default_factory=list)
    reused: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    compute_sec: float = 0.0
    unavailable: bool = False

    def summary(self) -> str:
        if self.unavailable:
            return (
                "skipped (praat-parselmouth not installed; "
                "install the 'prosody' extra to compute prosody profiles)"
            )
        parts = [f"{len(self.computed)} computed", f"{len(self.reused)} reused"]
        if self.skipped:
            parts.append(f"{len(self.skipped)} skipped")
        parts.append(f"{self.compute_sec:.1f}s")
        return ", ".join(parts)


def _track_profile_paths(project: EpisodeProject, track_id: str) -> list[Path]:
    """This track's cache files only (exact ``{id}_{audio16}_{inputs16}.json`` names)."""
    stem = cache_id_part(track_id)
    directory = prosody_dir(project)
    if not directory.is_dir():
        return []
    return [
        p
        for p in directory.glob(f"{stem}_*.json")
        if _PROFILE_SUFFIX_RE.fullmatch(p.name[len(stem) :])
    ]


def _existing_profile(project: EpisodeProject, track_id: str) -> ProsodyProfile | None:
    stamped: list[tuple[int, Path]] = []
    for path in _track_profile_paths(project, track_id):
        try:
            stamped.append((file_stamp(path).mtime_ns, path))
        except OSError:  # removed between listing and stat (a concurrent prune)
            continue
    for _mtime, path in sorted(stamped, reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("schema") != PROFILE_SCHEMA:
            continue
        return ProsodyProfile.from_json(data)
    return None


def _prune_superseded(project: EpisodeProject, track_id: str, keep: Path) -> None:
    """Delete this track's other cache files once ``keep`` is written."""
    for path in _track_profile_paths(project, track_id):
        if path.name != keep.name:
            with contextlib.suppress(OSError):
                path.unlink()


def _engine_matches(profile: ProsodyProfile) -> bool:
    """The profile came from this algorithm and, when installed, this parselmouth."""
    if profile.algorithm_version != ALGORITHM_VERSION:
        return False
    installed = parselmouth_version()
    return installed is None or profile.engine.get("version") == installed


def _stream_matches(profile: ProsodyProfile, path: Path) -> bool:
    """The profile was read from the first audio stream when ``path`` has several."""
    return profile.audio_stream == (0 if has_several_audio_streams(path) else None)


def _analyze_track(
    project: EpisodeProject,
    track_id: str,
    job: TranscribeJob,
    params: ProsodyParams,
    cancel_check: Callable[[], bool] | None = None,
) -> Literal["computed", "reused"]:
    """Compute or reuse one track's profile under a per-track lock, then prune."""
    lock_path = _lock_path(project, track_id)
    with hold_shared_file_lock(lock_path, timeout=PROSODY_LOCK_TIMEOUT_SEC):
        existing = _existing_profile(project, track_id)
        sha, (size, mtime_ns) = audio_identity(job, existing)
        words = profile_words(project, track_id)
        words_fp = words_fingerprint(words)
        fill_path, gate_fill_key = _track_gate_fill(project, track_id)
        fill_stamp = file_stamp(fill_path).content if fill_path is not None else None
        path = profile_path(
            project,
            track_id,
            sha[:16],
            inputs_key(params, words_fp, gate_fill_key=gate_fill_key),
        )
        outcome: Literal["computed", "reused"]
        if (
            existing is not None
            and existing.audio_sha256 == sha
            and existing.words_fingerprint == words_fp
            and existing.params == params.key()
            and existing.gate_fill_key == gate_fill_key
            and _engine_matches(existing)
            and _stream_matches(existing, job.audio)
        ):
            existing.audio_size = size
            existing.audio_mtime_ns = mtime_ns
            write_json_atomic(path, existing.to_json())
            outcome = "reused"
        else:
            analysis = analyze_prosody_file(
                job.audio, words, params, cancel_check=cancel_check, fill_path=fill_path
            )
            if file_stamp(job.audio).content != (size, mtime_ns) or (
                fill_path is not None and file_stamp(fill_path).content != fill_stamp
            ):
                # Rewritten after hashing (e.g. between the two no-transcript decodes):
                # the profile no longer matches the audio identity it would be cached under.
                raise RuntimeError(
                    f"{track_id}: media changed during prosody analysis; re-run the step"
                )
            profile = ProsodyProfile(
                track_id=track_id,
                audio_sha256=sha,
                audio_size=size,
                audio_mtime_ns=mtime_ns,
                words_fingerprint=words_fp,
                algorithm_version=ALGORITHM_VERSION,
                params=params.key(),
                engine=analysis["engine"],
                segments=analysis["segments"],
                computed_at=time.time(),
                audio_stream=0 if has_several_audio_streams(job.audio) else None,
                gate_fill_key=gate_fill_key,
            )
            write_json_atomic(path, profile.to_json())
            outcome = "computed"
        _prune_superseded(project, track_id, keep=path)
        return outcome


def run_prosody_analysis(
    project: EpisodeProject,
    defaults: EffectiveConfig,
) -> ProsodyRunResult:
    """Compute (or reuse) each dialogue track's prosody profile.

    A no-op (``ProsodyRunResult(unavailable=True)``) when ``praat-parselmouth`` is
    not installed. Reads primary track media only (not per-clip sources).
    """

    params = ProsodyParams.from_defaults(defaults)
    if parselmouth_version() is None:
        return ProsodyRunResult(unavailable=True)

    cancel_check = defaults.get("_pipeline_cancel_check")
    if cancel_check is not None and not callable(cancel_check):
        cancel_check = None

    track_ids = dialogue_track_ids(project)
    result = ProsodyRunResult()
    started = time.monotonic()

    with resolve_progress_task(
        "analyze_prosody",
        "Analyzing prosody",
        total=len(track_ids) or None,
        prefer_parent=True,
    ) as task:
        for n, track_id in enumerate(track_ids, start=1):
            raise_if_cancel_requested(cancel_check, "Prosody analysis cancelled")
            task.set_phase("track", track_id)
            try:
                job: TranscribeJob = track_transcribe_job(project, track_id)
            except ValueError:
                result.skipped.append(track_id)
                task.advance(n, total=len(track_ids), message=f"{track_id}: no media")
                continue

            outcome = _analyze_track(project, track_id, job, params, cancel_check)
            (result.computed if outcome == "computed" else result.reused).append(track_id)
            message = "analyzed" if outcome == "computed" else "reused"
            task.advance(n, total=len(track_ids), message=f"{track_id}: {message}")

    result.compute_sec = time.monotonic() - started
    return result


@dataclass(frozen=True)
class ProfileLookup:
    profile: ProsodyProfile | None
    status: Literal["fresh", "stale", "missing"]
    hint: str | None = None


def load_track_profile(
    project: EpisodeProject, track_id: str, *, params: ProsodyParams | None = None
) -> ProfileLookup:
    """Read the newest cached profile for ``track_id`` without hashing audio.

    Per call: a listing of this track's cache files (normally one, since
    :func:`run_prosody_analysis` prunes superseded profiles), one JSON read, one
    ``stat`` of the media, and a words fingerprint of the track's transcript
    (:func:`track_words_fingerprint`, memoized on the transcript's in-process words
    revision (#729): O(words) only the first time after any words change in this
    process, O(1) after), checked cheapest first. No Praat run and no audio decode.
    When ``params`` is given (the staged pipeline working set's ``prosody.*`` settings),
    it also compares the stored ``params`` with it. ``None`` (nothing staged) trusts the
    stored params, because the working set is process-local and an unstaged process
    cannot know what the last run used.

    Same threading contract as :func:`track_words_fingerprint`: pass a project this call
    owns, or hold ``project_state_lock(project)`` while other threads may edit its words.
    """
    profile = _existing_profile(project, track_id)
    if profile is None:
        return ProfileLookup(
            None,
            "missing",
            "No prosody profile yet; run the pipeline's analyze_prosody step "
            "(podcast pipeline run --only analyze_prosody, after reconcile/precorrect) or enable "
            "prosody.enabled and re-run the pipeline.",
        )
    if not _engine_matches(profile):
        return ProfileLookup(
            profile,
            "stale",
            "Prosody algorithm or engine changed since the profile was computed; "
            "re-run analyze_prosody.",
        )
    if params is not None and profile.params != params.key():
        return ProfileLookup(
            profile,
            "stale",
            "The staged prosody.* settings differ from the ones the profile was computed "
            "with; re-run analyze_prosody.",
        )
    track = project.track_by_id(track_id)
    if track is None or not track.media:
        return ProfileLookup(profile, "stale", "Track has no media; re-run analyze_prosody.")
    try:
        from podcast_mcp.util.tracks import track_audio_path

        media = track_audio_path(project, track_id)
        stamp = file_stamp(media)
    except (OSError, ValueError):
        return ProfileLookup(profile, "stale", "Track media is unreadable; re-run analyze_prosody.")
    if not _stream_matches(profile, media):
        return ProfileLookup(
            profile,
            "stale",
            "Re-run analyze_prosody: the profile was read from the default audio stream.",
        )
    if (profile.audio_size, profile.audio_mtime_ns) != stamp.content:
        return ProfileLookup(
            profile,
            "stale",
            "Track audio changed since the profile was computed; re-run analyze_prosody.",
        )
    _, current_gate_fill_key = _track_gate_fill(project, track_id)
    if profile.gate_fill_key != current_gate_fill_key:
        return ProfileLookup(
            profile,
            "stale",
            "Track gate fill changed since the profile was computed; re-run analyze_prosody.",
        )
    if profile.words_fingerprint != track_words_fingerprint(project, track_id):
        return ProfileLookup(
            profile,
            "stale",
            "Transcript changed since the profile was computed; re-run analyze_prosody.",
        )
    return ProfileLookup(profile, "fresh")


def track_f0_p10_hz(
    project: EpisodeProject,
    track_id: str,
    *,
    audio_path: Path | None = None,
    profile: LevelProfile | None = None,
) -> float | None:
    """Return speaker F0 10th percentile (Hz) from cached prosody, else direct audio YIN.

    Reads a fresh cached :class:`ProsodyProfile` first (using segment ``f0.p10_hz`` or,
    for older cached profiles without it, the 10th percentile across segment
    ``f0.median_hz``). Falls back to :func:`file_f0_p10_hz` when no fresh prosody
    profile is cached (for example when ``analyze_prosody`` was skipped or
    ``praat-parselmouth`` is not installed).
    """
    lookup = load_track_profile(project, track_id)
    if lookup.status == "fresh" and lookup.profile is not None:
        cached = f0_p10_from_prosody_segments(lookup.profile.segments)
        if cached is not None:
            return cached
    target = audio_path
    if target is None:
        from podcast_mcp.util.tracks import track_audio_path

        try:
            target = track_audio_path(project, track_id)
        except ValueError:
            return None
    if not target.is_file():
        return None
    return file_f0_p10_hz(target, profile=profile)


def _segment_line(segment: dict[str, Any]) -> str:
    f0 = segment.get("f0", {})
    rate = segment.get("rate", {})
    energy = segment.get("energy", {})
    vq = segment.get("voice_quality", {})
    parts = [
        f"F0 {f0.get('mean_hz', 0.0):.0f}Hz (±{f0.get('sd_st', 0.0):.1f}st)",
        f"rate {rate.get('speech_rate', 0.0):.1f} syll/s",
        f"energy {energy.get('trend', 'flat')} ({energy.get('drop_db', 0.0):.1f}dB)",
        f"HNR {vq.get('hnr_db', 0.0):.0f}dB",
    ]
    flags = [
        name
        for name, is_set in (
            ("jitter", vq.get("jitter_high")),
            ("shimmer", vq.get("shimmer_high")),
        )
        if is_set
    ]
    if flags:
        parts.append("high " + "/".join(flags))
    return ", ".join(parts)


def prosody_window(
    project: EpisodeProject,
    st: SessionTimeline,
    track_id: str,
    source_spans: list[tuple[SourceSec, SourceSec]],
    *,
    params: ProsodyParams | None = None,
) -> dict[str, Any]:
    """The prosody segments overlapping ``source_spans``, mapped to the timeline.

    Returns ``{"status": "missing"|"stale", "hint": ...}`` when no fresh profile is
    cached. Caps at :data:`MAX_WINDOW_SEGMENTS` segments (``truncated`` marks more).
    """
    lookup = load_track_profile(project, track_id, params=params)
    if lookup.status != "fresh" or lookup.profile is None:
        out: dict[str, Any] = {"status": lookup.status}
        if lookup.hint:
            out["hint"] = lookup.hint
        return out

    index = HalfOpenIntervalIndex.build((float(a), float(b)) for a, b in source_spans)
    overlapping = [
        seg
        for seg in lookup.profile.segments
        if index.overlaps(float(seg["start"]), float(seg["end"]))
    ]
    truncated = len(overlapping) > MAX_WINDOW_SEGMENTS
    shown = overlapping[:MAX_WINDOW_SEGMENTS]

    out_segments: list[dict[str, Any]] = []
    for seg in shown:
        tl_start = st.source_to_timeline(track_id, SourceSec(seg["start"]))
        tl_end = st.source_to_timeline(track_id, SourceSec(seg["end"]))
        prominent = []
        for w in seg.get("prominent_words", []):
            tl = st.source_to_timeline(track_id, SourceSec(w["start"]))
            if tl is None:
                continue
            prominent.append({**w, "timeline_start": float(tl)})
        boundaries = []
        for b in seg.get("boundaries", []):
            tl = st.source_to_timeline(track_id, SourceSec(b["time"]))
            if tl is None:
                continue
            boundaries.append({**b, "timeline_time": float(tl)})
        out_segments.append(
            {
                "source_start": seg["start"],
                "source_end": seg["end"],
                "timeline_start": float(tl_start) if tl_start is not None else None,
                "timeline_end": float(tl_end) if tl_end is not None else None,
                "f0": seg.get("f0"),
                "rate": seg.get("rate"),
                "pauses": seg.get("pauses"),
                "energy": seg.get("energy"),
                "voice_quality": seg.get("voice_quality"),
                "prominent_words": prominent,
                "boundaries": boundaries,
                "line": _segment_line(seg),
            }
        )

    return {
        "status": "fresh",
        "segments": out_segments,
        "truncated": truncated,
    }


def _timing_key(start: float, end: float) -> tuple[float, float]:
    return (round(float(start), 6), round(float(end), 6))


class _TranscriptWordLookup:
    """Transcript ``word_index`` (the GUI's, see ``gui/mapper.py``) for a cached prominent word.

    Exact source timing first (first wins). Otherwise the nearest word with the same
    normalized text whose start is within ``_WORD_MATCH_TOLERANCE_SEC``, so a stale
    profile still marks words that a re-alignment re-timed (#732 review).
    """

    def __init__(self, project: EpisodeProject, track_id: str) -> None:
        tr = project.transcript_for_track(track_id)
        words = tr.words if tr is not None else []
        self._exact: dict[tuple[float, float], int] = {}
        for i, w in enumerate(words):
            self._exact.setdefault(_timing_key(w.start, w.end), i)
        self._by_start = sorted((float(w.start), i) for i, w in enumerate(words))
        self._starts = [start for start, _ in self._by_start]
        self._texts = [normalize_token(w.text) for w in words]

    def index_of(self, start: float, end: float, text: str) -> int | None:
        hit = self._exact.get(_timing_key(start, end))
        if hit is not None:
            return hit
        norm = normalize_token(text)
        if not norm:
            return None
        lo = bisect.bisect_left(self._starts, start - _WORD_MATCH_TOLERANCE_SEC)
        hi = bisect.bisect_right(self._starts, start + _WORD_MATCH_TOLERANCE_SEC)
        best: tuple[float, int] | None = None
        for word_start, i in self._by_start[lo:hi]:
            if self._texts[i] != norm:
                continue
            dist = abs(word_start - start)
            if best is None or dist < best[0]:
                best = (dist, i)
        return best[1] if best is not None else None


def _segment_source_spans(seg: dict[str, Any]) -> list[tuple[SourceSec, SourceSec]]:
    """The segment's source span, then its three energy thirds."""
    start, end = float(seg["start"]), float(seg["end"])
    step = (end - start) / 3.0
    return [(SourceSec(start), SourceSec(end))] + [
        (SourceSec(start + i * step), SourceSec(start + (i + 1) * step)) for i in range(3)
    ]


def _overlay_segment(
    seg: dict[str, Any], mapped: Sequence[list[tuple[TimelineSec, TimelineSec]]]
) -> dict[str, Any] | None:
    """One segment's row from its four mapped spans (whole, then thirds); None when fully cut."""
    if not mapped[0]:
        return None
    energy = seg.get("energy") or {}
    return {
        "source_start": float(seg["start"]),
        "source_end": float(seg["end"]),
        "spans": timeline_span_dicts(mapped[0]),
        "energy_thirds": [
            {"db": float(energy.get(key, 0.0)), "spans": timeline_span_dicts(spans)}
            for key, spans in zip(_ENERGY_THIRD_KEYS, mapped[1:], strict=True)
        ],
        "trend": str(energy.get("trend", "flat")),
        "drop_db": float(energy.get("drop_db", 0.0)),
        "line": _segment_line(seg),
    }


def _empty_overlay_track(track_id: str, status: str, hint: str | None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "track_id": track_id,
        "status": status,
        "segments": [],
        "boundaries": [],
        "prominent_words": [],
        "energy_db": None,
    }
    if hint:
        out["hint"] = hint
    return out


def _overlay_track(
    project: EpisodeProject, st: SessionTimeline, track_id: str, params: ProsodyParams | None
) -> dict[str, Any]:
    lookup = load_track_profile(project, track_id, params=params)
    if lookup.profile is None:
        return _empty_overlay_track(track_id, lookup.status, lookup.hint)
    words_lookup = _TranscriptWordLookup(project, track_id)
    out = _empty_overlay_track(track_id, lookup.status, lookup.hint)
    segments = lookup.profile.segments
    mapped = st.map_source_spans(
        track_id, [span for seg in segments for span in _segment_source_spans(seg)]
    )
    boundaries = [b for seg in segments for b in seg.get("boundaries") or []]
    words = [w for seg in segments for w in seg.get("prominent_words") or []]
    points = st.sources_to_timeline(
        track_id,
        [SourceSec(float(b["time"])) for b in boundaries]
        + [SourceSec(float(w["start"])) for w in words],
    )
    boundary_tl, word_tl = points[: len(boundaries)], points[len(boundaries) :]
    dbs: list[float] = []
    for i, seg in enumerate(segments):
        row = _overlay_segment(seg, mapped[4 * i : 4 * i + 4])
        if row is not None:
            out["segments"].append(row)
            # 0.0 is the engine's "unmeasured" fallback, not a level; keep it out of the range.
            dbs.extend(t["db"] for t in row["energy_thirds"] if t["db"] > 0.0)
    out["boundaries"] = [
        {
            "timeline_sec": float(tl),
            "strength": float(b.get("strength", 0.0)),
            "kind": str(b.get("kind", "word_gap")),
            "pause_sec": float(b.get("pause_sec", 0.0)),
        }
        for b, tl in zip(boundaries, boundary_tl, strict=True)
        if tl is not None
    ]
    out["prominent_words"] = [
        {
            "text": str(w.get("text", "")),
            "score": float(w.get("score", 0.0)),
            "word_index": words_lookup.index_of(
                float(w["start"]), float(w["end"]), str(w.get("text", ""))
            ),
            "timeline_sec": float(tl) if tl is not None else None,
        }
        for w, tl in zip(words, word_tl, strict=True)
    ]
    if dbs:
        out["energy_db"] = {"min": min(dbs), "max": max(dbs)}
    return out


def prosody_overlay(
    project: EpisodeProject, *, params: ProsodyParams | None = None
) -> dict[str, Any]:
    """Every dialogue track's cached prosody profile mapped to the timeline, for the DAW overlay (#719).

    Reads the ``analyze_prosody`` cache only (never Praat). ``fresh`` and ``stale`` tracks carry
    data (the GUI dims stale ones); ``missing`` / ``unavailable`` carry a ``hint`` and empty lists.
    A cache file that cannot be read or parsed becomes ``unavailable`` with a fixed hint (no
    exception text, no paths).
    """
    st = SessionTimeline(project)
    tracks: list[dict[str, Any]] = []
    for track_id in dialogue_track_ids(project):
        try:
            tracks.append(_overlay_track(project, st, track_id, params))
        except (OSError, ValueError, KeyError, TypeError):
            # KeyError/TypeError: a hand-edited or truncated-but-valid cache file.
            tracks.append(_empty_overlay_track(track_id, "unavailable", _OVERLAY_UNAVAILABLE_HINT))
    return {"schema": OVERLAY_SCHEMA, "tracks": tracks}
