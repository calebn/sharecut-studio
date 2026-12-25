from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from podcast_mcp.engines.effect_filters import require_rnnoise_model
from podcast_mcp.engines.ffmpeg.render_filters import track_filter_af
from podcast_mcp.engines.media_probe import has_several_audio_streams
from podcast_mcp.engines.split_lanes import given_spans
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.timeline import ProcessingChain, Track
from podcast_mcp.util.binaries import (
    FFmpegPairResolutionError,
    in_process_identity,
    resolve_ffmpeg_pair,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.intervals import subtract_intervals
from podcast_mcp.util.model_missing import ModelMissing

BALANCE_SEMANTICS_REVISION = 1

# Stands in for the digest of a chain that cannot render; a stored digest is hex, so it never matches.
UNRENDERABLE_CHAIN = "unrenderable-chain"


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


def own_blocks(
    project: EpisodeProject, track_id: str, blocks: list[tuple[float, float]]
) -> list[tuple[float, float]]:
    """``blocks`` of ``track_id``'s file, less those a speaker split gave to another lane."""
    from podcast_mcp.util.loudness import blocks_within

    given = given_spans(project, track_id)
    own = subtract_intervals([(0.0, math.inf)], given)
    return blocks_within(blocks, own) if given else blocks


def _rewrite_stamp(path: Path) -> list[int]:
    """Size, mtime and ctime: ctime cannot be set back, so an in-place rewrite moves it."""
    stamp = file_stamp(path)
    return [*stamp.content, stamp.ctime_ns]


def _arnndn_models(chain: ProcessingChain | None) -> list[list[int] | None]:
    """The stamp of each active arnndn model file, resolved as the formatter resolves it.

    The filter string holds only the model's path; a file rewritten in place moves the stamp.
    """
    models: list[list[int] | None] = []
    for effect in chain.effects if chain else ():
        if effect.bypass or effect.effect != "arnndn":
            continue
        model = effect.params.get("model") or str(require_rnnoise_model())
        try:
            models.append(_rewrite_stamp(Path(model)))
        except OSError:
            models.append(None)
    return models


def _measurement_identity() -> dict[str, object]:
    """What besides the track's own inputs decides the measured loudness.

    The gating constants of ``util.loudness`` (read at call time) and the FFmpeg build that
    runs ebur128 and the chain filters. The binary's path is left out so a moved project
    keeps its basis; its size, mtime and ctime stand in for a same-version rebuild.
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
            ffmpeg = [list(pair.version), _rewrite_stamp(Path(pair.ffmpeg))]
    except (FFmpegPairResolutionError, OSError):
        ffmpeg = None  # no usable FFmpeg: nothing can be measured or reused anyway
    return {"gating": gating, "ffmpeg": ffmpeg}


def balance_basis_digest(project: EpisodeProject, track_id: str) -> str | None:
    """The digest of everything that decides the track's measurement.

    None when the media is unreadable. A chain that cannot render yields ``UNRENDERABLE_CHAIN``
    so readers report the basis stale and the step reaches the measurement, which raises for
    that track exactly as it always did.
    """
    track = project.track_by_id(track_id)
    if track is None or track.media is None:
        return None
    path = Path(track.media.path)
    if not path.is_absolute():
        path = project.workspace_path() / path
    try:
        stamp = file_stamp(path)
    except OSError:
        return None
    chain = next((item for item in project.processing_chains if item.track_id == track_id), None)
    try:
        af = track_filter_af(chain)
        arnndn_models = _arnndn_models(chain)
    except (ModelMissing, CodedValueError, OSError):
        return UNRENDERABLE_CHAIN
    payload = {
        "revision": BALANCE_SEMANTICS_REVISION,
        "track_id": track_id,
        "media_revision": [*stamp.revision, stamp.ctime_ns],
        "af": af,
        "arnndn_models": arnndn_models,
        "kept_speech": kept_speech_intervals(project, track_id),
        "measurement": _measurement_identity(),
    }
    if given := given_spans(project, track_id):
        payload["given"] = given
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
