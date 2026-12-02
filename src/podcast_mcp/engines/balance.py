from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from podcast_mcp.engines.ffmpeg.render_filters import track_filter_af
from podcast_mcp.engines.media_probe import has_several_audio_streams
from podcast_mcp.models.episode import EpisodeProject, Track
from podcast_mcp.util.binaries import (
    FFmpegPairResolutionError,
    in_process_identity,
    resolve_ffmpeg_pair,
)
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.project_state import file_revision

BALANCE_SEMANTICS_REVISION = 1


def kept_speech_intervals(
    project: EpisodeProject, track_id: str
) -> list[tuple[float, float]] | None:
    from podcast_mcp.engines.clips_ops import clips_for_track
    from podcast_mcp.engines.transcript_gated_play import source_word_intervals
    from podcast_mcp.util.intervals import intersect_intervals

    speech = source_word_intervals(project, track_id, 0.0, math.inf)
    kept = [
        (clip.source_start, clip.source_end)
        for clip in clips_for_track(project, track_id)
        if not clip.source_id and clip.source_end > clip.source_start
    ]
    if not speech or not kept:
        return speech
    return intersect_intervals(speech, kept) or None


def _measurement_identity() -> dict[str, object]:
    """What besides the track's own inputs decides the measured loudness.

    The gating constants of ``util.loudness`` (read at call time) and the FFmpeg build that
    runs ebur128 and the chain filters. The binary's path is left out so a moved project
    keeps its basis; its size and mtime stand in for a same-version rebuild.
    """
    from podcast_mcp.util import loudness

    gating = [
        loudness.ABS_GATE_LUFS,
        loudness.REL_GATE_LU,
        loudness.BLOCK_SEC,
        loudness.MIN_SPEECH_BLOCKS,
    ]
    try:
        pair = resolve_ffmpeg_pair()
        if pair.is_in_process:
            ffmpeg: object = list(in_process_identity())
        else:
            ffmpeg = [list(pair.version), list(file_stamp(Path(pair.ffmpeg)).content)]
    except (FFmpegPairResolutionError, OSError):
        ffmpeg = None  # no usable FFmpeg: nothing can be measured or reused anyway
    return {"gating": gating, "ffmpeg": ffmpeg}


def balance_basis_digest(project: EpisodeProject, track_id: str) -> str | None:
    track = project.track_by_id(track_id)
    if track is None or track.media is None:
        return None
    path = Path(track.media.path)
    if not path.is_absolute():
        path = project.workspace_path() / path
    try:
        revision = file_revision(path)
    except OSError:
        return None
    chain = next((item for item in project.processing_chains if item.track_id == track_id), None)
    payload = {
        "revision": BALANCE_SEMANTICS_REVISION,
        "track_id": track_id,
        "media_revision": revision,
        "af": track_filter_af(chain),
        "kept_speech": kept_speech_intervals(project, track_id),
        "measurement": _measurement_identity(),
    }
    if has_several_audio_streams(path):
        payload["audio_stream"] = 0
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def balance_status(project: EpisodeProject, track: Track) -> dict[str, bool | float | None]:
    basis = track.balance_basis
    return {
        "stale": None if basis is None else balance_basis_digest(project, track.id) != basis.digest,
        "speech_gated": None if basis is None else basis.speech_gated,
        "measured_lufs": None if basis is None else basis.measured_lufs,
    }
