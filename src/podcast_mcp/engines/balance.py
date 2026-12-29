from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.engines.effect_filters import require_rnnoise_model
from podcast_mcp.engines.ffmpeg.render_filters import track_filter_af
from podcast_mcp.engines.media_probe import has_several_audio_streams
from podcast_mcp.engines.split_lanes import given_spans
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.timeline import Clip, ProcessingChain, Track
from podcast_mcp.models.transcript import Transcript
from podcast_mcp.util.binaries import (
    FFmpegPairResolutionError,
    in_process_identity,
    resolve_ffmpeg_pair,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.intervals import subtract_intervals
from podcast_mcp.util.loudness import GatedLoudness, blocks_within, pooled_speech_lufs
from podcast_mcp.util.model_missing import ModelMissing
from podcast_mcp.util.tracks import (
    SEGMENT_SOURCE_PREFIX,
    recording_audio_path,
    track_audio_path,
)

BALANCE_SEMANTICS_REVISION = 2

# Stands in for the digest of a chain that cannot render; a stored digest is hex, so it never matches.
UNRENDERABLE_CHAIN = "unrenderable-chain"


@dataclass(frozen=True)
class SpokenRecording:
    """A recording whose speech decides its track's level."""

    path: Path
    speech: list[tuple[float, float]] | None
    """The words its clips keep; empty without a transcript, None when they keep none."""
    given: list[tuple[float, float]]
    """Seconds a speaker split gave to another lane."""


def spoken_recordings(project: EpisodeProject, track_id: str) -> list[SpokenRecording]:
    """The track's own file, then each other recording of this speaker on it: takes and pickups.

    Room tone, a saved segment and a clip dragged from another speaker's lane don't count.
    """
    from podcast_mcp.engines.clips_ops import clips_for_track

    names = {None, *project.equivalent_source_ids(track_id, None)}
    main: list[Clip] = []
    others: dict[str, list[Clip]] = {}
    for clip in clips_for_track(project, track_id):
        if clip.source_id is None or clip.source_id in names:
            main.append(clip)
        else:
            others.setdefault(clip.source_id, []).append(clip)
    words = {t.source_id: t for t in project.transcripts if t.track_id == track_id}
    own = _spoken_here(project, track_id, others, words)
    first_words = next((t for source_id, t in words.items() if source_id in names), None)
    first = SpokenRecording(
        track_audio_path(project, track_id),
        _kept_speech(first_words, main) if main or not own else None,
        given_spans(project, track_id),
    )
    return [first] + [
        SpokenRecording(
            recording_audio_path(project, track_id, source_id, from_project=True),
            _kept_speech(words.get(source_id), clips),
            [],
        )
        for source_id, clips in own.items()
    ]


def _spoken_here(
    project: EpisodeProject,
    track_id: str,
    clips: dict[str, list[Clip]],
    words: Mapping[str | None, Transcript],
) -> dict[str, list[Clip]]:
    from podcast_mcp.engines.clip_origin import lane_player
    from podcast_mcp.engines.dragged_clips import is_pad

    if not clips:
        return clips
    plays = lane_player(project)
    others = [track.id for track in project.tracks if track.id != track_id]

    def dragged_here(clip: Clip) -> bool:
        try:
            return any(plays(clip, other) for other in others)
        except ValueError:  # another track's file lies outside the workspace
            return False

    elsewhere = {t.source_id for t in project.transcripts if t.track_id != track_id}
    return {
        source_id: rows
        for source_id, rows in clips.items()
        if project.source_by_id(source_id) is not None
        and not (is_pad(rows[0]) or source_id.startswith(SEGMENT_SOURCE_PREFIX))
        and (source_id in words or not (source_id in elsewhere or dragged_here(rows[0])))
    }


def _kept_speech(
    transcript: Transcript | None, clips: list[Clip]
) -> list[tuple[float, float]] | None:
    from podcast_mcp.engines.transcript_gated_play import word_spans
    from podcast_mcp.util.intervals import intersect_intervals

    if transcript is None:
        return []
    speech = word_spans(transcript, 0.0, math.inf)
    if not speech:  # the speaker says nothing here: all there is to hear is the others' bleed
        return None
    kept = [(c.source_start, c.source_end) for c in clips if c.source_end > c.source_start]
    if not kept:
        return speech
    return intersect_intervals(speech, kept) or None


def raised_in_silence(project: EpisodeProject, track_ids: Iterable[str]) -> list[Track]:
    """Those of ``track_ids`` that Balance once raised by the others' bleed: nobody speaks there."""
    from podcast_mcp.engines.transcript_gated_play import word_spans

    speaks = {t.track_id for t in project.transcripts if word_spans(t, 0.0, math.inf)}
    named = [project.track_by_id(track_id) for track_id in track_ids]
    return [t for t in named if t and t.balance_basis is not None and t.id not in speaks]


def measure_speech(
    recordings: list[SpokenRecording],
    blocks: Callable[[Path, str | None], list[tuple[float, float]]],
    af: str | None,
) -> GatedLoudness:
    """How loud the speaker is after ``af`` over all ``recordings``: one gain plays them all."""
    return pooled_speech_lufs(
        [
            (own_blocks(row, blocks(row.path, af)), row.speech)
            for row in recordings
            if row.speech is not None
        ]
    )


def own_blocks(
    recording: SpokenRecording, blocks: list[tuple[float, float]]
) -> list[tuple[float, float]]:
    """``blocks`` of the recording, less those a speaker split gave to another lane."""
    if not recording.given:
        return blocks
    return blocks_within(blocks, subtract_intervals([(0.0, math.inf)], recording.given))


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
    try:
        main, *takes = spoken_recordings(project, track_id)
        stamp = file_stamp(main.path)
        heard = [_heard(take) for take in takes]
    except (OSError, ValueError):  # a file is gone, or its path leads out of the workspace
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
        "kept_speech": main.speech,
        "measurement": _measurement_identity(),
    }
    if main.given:
        payload["given"] = main.given
    if has_several_audio_streams(main.path):
        payload["audio_stream"] = 0
    if heard:
        payload["takes"] = heard
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _heard(take: SpokenRecording) -> dict[str, object]:
    stamp = file_stamp(take.path)
    heard: dict[str, object] = {
        "media_revision": [*stamp.revision, stamp.ctime_ns],
        "kept_speech": take.speech,
    }
    if has_several_audio_streams(take.path):
        heard["audio_stream"] = 0
    return heard


def balance_status(project: EpisodeProject, track: Track) -> dict[str, bool | float | None]:
    basis = track.balance_basis
    return {
        "stale": None if basis is None else balance_basis_digest(project, track.id) != basis.digest,
        "speech_gated": None if basis is None else basis.speech_gated,
        "measured_lufs": None if basis is None else basis.measured_lufs,
    }
