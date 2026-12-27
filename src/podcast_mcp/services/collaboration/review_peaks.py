"""Episode loudness envelope for the guest overview strip (issue #3486).

Decodes the same frozen file ``GET /api/review/{token}/audio`` streams and caches the
512-column result next to the version (``artifacts/review/{vid}/peaks.json``). A frozen
version never changes, so the version id alone keys the cache. Numbers only: no paths,
stems or audio leave the host. Object-store-only versions give ``[]`` (no download).
A silent mix is cached as ``[]``; a decode error is not (it may pass), so it is retried.
"""

from __future__ import annotations

import json
import logging
import threading
import weakref
from pathlib import Path

from podcast_mcp.engines.asr_silence import peak_envelope
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.collaboration.guest_audio import review_mix_is_shareable
from podcast_mcp.services.collaboration.review_versions import get_version, review_artifacts_dir
from podcast_mcp.services.collaboration.share_access import open_share_workspace
from podcast_mcp.services.collaboration.share_capabilities import CAP_PLAY, has_capability
from podcast_mcp.services.media import review_guest_audio_path
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.coded_error import (
    CodedFileNotFoundError,
    CodedKeyError,
    CodedPermissionError,
    CodedValueError,
)
from podcast_mcp.util.peak_bins import bin_peaks

log = logging.getLogger(__name__)

PEAK_COUNT = 512
PEAKS_SIDECAR = "peaks.json"
PEAKS_DECODE_TIMEOUT_SEC = 60.0


_LOCKS: weakref.WeakValueDictionary[str, threading.Lock] = weakref.WeakValueDictionary()
_LOCKS_GUARD = threading.Lock()


def _flight_lock(sidecar: Path) -> threading.Lock:
    """One lock per sidecar path so concurrent first requests decode once."""
    key = str(sidecar)
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = _LOCKS[key] = threading.Lock()
        return lock


def _read_sidecar(path: Path) -> list[float] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if data == []:
        return []
    valid = (
        isinstance(data, list)
        and len(data) == PEAK_COUNT
        and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and 0.0 <= v <= 1.0
            for v in data
        )
    )
    return [float(v) for v in data] if valid else None


def episode_peaks(project: EpisodeProject, version_id: str) -> list[float]:
    """512 peaks (0..1) of the frozen review mix, from the sidecar when present.

    ``[]`` for an unknown version, a missing local file, a silent mix (cached) or a
    decode error (not cached).
    """
    try:
        get_version(project, version_id)
        audio = review_guest_audio_path(project, version_id)
    except (
        CodedKeyError,
        CodedValueError,
        CodedFileNotFoundError,
        KeyError,
        ValueError,
    ):
        return []
    except (OSError, RuntimeError):
        log.warning("review peaks: cannot resolve the frozen mix for %s", version_id, exc_info=True)
        return []
    sidecar = review_artifacts_dir(project) / version_id / PEAKS_SIDECAR
    cached = _read_sidecar(sidecar)
    if cached is not None:
        return cached
    with _flight_lock(sidecar):
        cached = _read_sidecar(sidecar)
        if cached is not None:
            return cached
        try:
            envelope, _rate = peak_envelope(audio, timeout_sec=PEAKS_DECODE_TIMEOUT_SEC)
        # The waveform is cosmetic and the audio untrusted: any decode failure (ffprobe
        # exit or timeout, ffmpeg exit, watchdog, short output) is "unavailable", not 500.
        except Exception:
            log.warning("review peaks: cannot decode frozen mix for %s", version_id, exc_info=True)
            return []
        peaks = bin_peaks(envelope, PEAK_COUNT)
        try:
            write_json_atomic(sidecar, peaks, compact=True)
        except (OSError, ValueError):
            log.warning("review peaks: cannot write sidecar for %s", version_id, exc_info=True)
        return peaks


def review_peaks_target(
    token: str, version_id: str | None = None
) -> tuple[EpisodeProject, str | None]:
    """Authorize a peaks read: the play capability, and a matching version when one is asked.

    Returns ``(project, version_id)``. Checked before any rate bucket or audio slot is
    taken, as ``/audio`` does.
    """
    row, ws = open_share_workspace(token)
    if not has_capability(row.get("capabilities"), CAP_PLAY):
        raise CodedPermissionError(
            "share does not allow playback", code="share_capability_required"
        )
    resolved = str(row["review_version_id"])
    if version_id is not None and version_id != resolved:
        raise CodedKeyError("this link does not play that version", code="review_version_mismatch")
    return ws.project, resolved if review_mix_is_shareable(row, ws, resolved) else None


def share_review_peaks(token: str, version_id: str | None = None) -> list[float]:
    """Peaks for the share's review version; needs the play capability like ``/audio``."""
    project, vid = review_peaks_target(token, version_id)
    return [] if vid is None else episode_peaks(project, vid)
