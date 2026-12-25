"""Guest proxy audio: the accepted proxy artifacts with everything no clip plays zeroed."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import tempfile
import threading
import wave
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.clips_ops import MuteIndex, crossfade_borrow_sec
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.mute_regions import IgnoredWordRegions
from podcast_mcp.engines.session_timeline import origin_resolver
from podcast_mcp.engines.source_proxy_audio import render_source_proxy_inputs
from podcast_mcp.engines.timed_pieces import expand_timed_pieces
from podcast_mcp.models import Clip, EpisodeProject, load_project
from podcast_mcp.models.timeline import ProxyManifestGeneration, ProxyPublishedArtifact
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import proxy_media
from podcast_mcp.services.media.proxy_results import ProxyDescriptor, ProxyManifest
from podcast_mcp.services.media.proxy_variants import (
    _input_hash,
    _proxy_root,
    artifact_directory,
    capture_manifest_inputs,
    select_manifest,
)
from podcast_mcp.util.atomic_json import copy_file_atomic, write_json_atomic
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.object_store import ObjectStoreClient
from podcast_mcp.util.pinned_media import open_pinned_media
from podcast_mcp.util.project_state import render_lock
from podcast_mcp.util.workspace_admission import operation, project_ref

log = logging.getLogger(__name__)

GUEST_DIR = "guest"
OBJECT_PREFIX = "guest-proxy/"
_UPLOADS = "guest-uploads.json"
_MASK_REVISION = "guest-proxy-v1"
_CHUNK_ID = re.compile(r"(?:[0-9a-f]{16}|[0-9a-f]{64})\Z")

Span = tuple[float, float]


def _digest(payload: object) -> str:
    return short_digest(json.dumps(payload, sort_keys=True, separators=(",", ":")), 64)


def _merge(spans: Iterable[Span]) -> tuple[Span, ...]:
    out: list[Span] = []
    for start, end in sorted(spans):
        if end <= start:
            continue
        if out and start <= out[-1][1] + 1e-6:
            out[-1] = out[-1][0], max(out[-1][1], end)
        else:
            out.append((start, end))
    return tuple(out)


def _without(span: Span, silent: Iterable[Span]) -> Iterator[Span]:
    start, end = span
    for low, high in _merge(silent):
        if high <= start or low >= end:
            continue
        if low > start:
            yield start, low
        start = max(start, high)
    if end > start:
        yield start, end


def _chunk_window(artifact: ProxyPublishedArtifact, index: int) -> Span:
    return proxy_media.chunk_window(
        index,
        artifact.duration_sec,
        chunk_sec=artifact.chunk_sec,
        overlap_ms=artifact.overlap_ms,
    )


def _window_spans(spans: tuple[Span, ...], start: float, length: float) -> list[Span]:
    return [
        (round(max(low, start) - start, 6), round(min(high, start + length) - start, 6))
        for low, high in spans
        if min(high, start + length) > max(low, start)
    ]


@dataclass(frozen=True)
class GuestArtifact:
    artifact: ProxyPublishedArtifact
    spans: tuple[Span, ...]
    chunk_ids: tuple[str, ...]

    @property
    def hash(self) -> str:
        return _digest(self.chunk_ids)

    @classmethod
    def masked(cls, artifact: ProxyPublishedArtifact, spans: Iterable[Span]) -> GuestArtifact:
        kept = _merge(spans)
        ids = tuple(
            _digest(
                [
                    _MASK_REVISION,
                    artifact.hash,
                    index,
                    _window_spans(kept, *_chunk_window(artifact, index)),
                ]
            )
            for index in range(artifact.chunk_count)
        )
        return cls(artifact, kept, ids)


@dataclass(frozen=True)
class GuestPlan:
    generation: ProxyManifestGeneration
    tracks: dict[str, GuestArtifact]
    artifacts: dict[str, GuestArtifact]

    def all(self) -> list[GuestArtifact]:
        return [*self.tracks.values(), *self.artifacts.values()]


def _lane_spans(
    project: EpisodeProject, clips: list[Clip], mutes: MuteIndex, ignored: IgnoredWordRegions
) -> Iterator[tuple[Clip, Span]]:
    """Each source span a lane's clips play, crossfade borrows in and full mutes out."""
    pieces = expand_timed_pieces(sorted(clips, key=lambda c: c.timeline_start))[0]
    borrow = [0.0] * (len(pieces) + 1)
    for index in range(1, len(pieces)):
        borrow[index] = crossfade_borrow_sec(project, pieces[index - 1], pieces[index], mutes)
    for index, clip in enumerate(pieces):
        silent = [
            (r.start_s + r.fade_out_ms / 1000, r.end_s - r.fade_in_ms / 1000)
            for r in [*clip.mute_regions, *ignored.for_clip(clip)]
            if r.gain_db is None
        ]
        played = (
            clip.source_start - borrow[index] / clip.time_scale,
            clip.source_end + borrow[index + 1] / clip.time_scale,
        )
        for span in _without(played, silent):
            yield clip, span


def plan_guest(project: EpisodeProject, generation: ProxyManifestGeneration) -> GuestPlan:
    """What a guest may hear of each artifact of ``generation`` on the timeline as it is now."""
    with batch_scope():
        origin = origin_resolver(project)
        selection = select_manifest(project, origin=origin)
        unbound = {*selection.restored, *selection.recordings}
        mutes = MuteIndex(project)
        ignored = IgnoredWordRegions(project)
        track_spans: dict[str, list[Span]] = {tid: [] for tid in generation.tracks}
        artifact_spans: dict[str, list[Span]] = {key: [] for key in generation.artifacts}
        origins = {origin(clip) for clip in project.clips}
        for track in project.tracks:
            clips = [c for c in project.clips if c.track_id == track.id]
            if track.muted:
                continue
            if not clips:
                if track.id in track_spans and not track.timeline_empty and track.id not in origins:
                    track_spans[track.id].append((0.0, generation.tracks[track.id].duration_sec))
                continue
            for clip, span in _lane_spans(project, clips, mutes, ignored):
                binding = generation.occurrences.get(clip.id)
                if binding is not None:
                    artifact_spans[binding.artifact_id].append(span)
                elif clip.id not in unbound:
                    track_spans.get(origin(clip), []).append(span)
    return GuestPlan(
        generation,
        {t: GuestArtifact.masked(a, track_spans[t]) for t, a in generation.tracks.items()},
        {k: GuestArtifact.masked(a, artifact_spans[k]) for k, a in generation.artifacts.items()},
    )


def _guest_directory(project: EpisodeProject, context: str) -> Path:
    directory = _proxy_root(project) / context / GUEST_DIR
    if directory.is_symlink() or directory.parent.is_symlink():
        raise CodedKeyError("Proxy chunk is not available", code="proxy_not_found")
    return directory


def guest_chunk_file(project: EpisodeProject, item: GuestArtifact, index: int) -> Path:
    return _guest_directory(project, item.artifact.context_track_id) / f"{item.chunk_ids[index]}.mp3"


def _lossless_base(
    project: EpisodeProject,
    artifact: ProxyPublishedArtifact,
    engine: FFmpegEngine,
    defaults: EffectiveConfig,
) -> Path:
    """The artifact's render before MP3, kept so a new mask never re-encodes from MP3."""
    path = _guest_directory(project, artifact.context_track_id) / f"{artifact.input_hash}.flac"
    if path.is_file():
        return path
    sealed = capture_manifest_inputs(project, engine, defaults)
    inputs = next(
        (
            candidate
            for candidate in sealed.all()
            if candidate.context_track_id == artifact.context_track_id
            and _input_hash(project, candidate, defaults) == artifact.input_hash
        ),
        None,
    )
    if inputs is None:
        raise CodedValueError("Proxy inputs changed; retry", code="proxy_inputs_changed")
    with tempfile.TemporaryDirectory(prefix=".base-", dir=path.parent) as temporary:
        wav = Path(temporary) / "render.wav"
        render_source_proxy_inputs(project, inputs, wav, engine=engine, defaults=defaults)
        rate, channels, chunks = engine.stream_pcm_f32(wav)
        flac = Path(temporary) / "base.flac"
        engine.encode_flac_f32(chunks, flac, sample_rate=rate, channels=channels)
        os.replace(flac, path)
    return path


def _write_masked_wav(path: Path, samples: np.ndarray, rate: int, spans: list[Span]) -> None:
    kept = np.zeros(len(samples), dtype=bool)
    for start, end in spans:
        kept[math.ceil(start * rate - 1e-6) : math.floor(end * rate + 1e-6)] = True
    pcm = np.clip(np.rint(samples * 32768.0), -32768, 32767).astype("<i2")
    pcm[~kept] = 0
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(pcm.shape[1])
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm.tobytes())


def _materialize_chunk(
    project: EpisodeProject,
    item: GuestArtifact,
    index: int,
    engine: FFmpegEngine,
    defaults: EffectiveConfig,
) -> Path:
    output = guest_chunk_file(project, item, index)
    if output.is_file():
        return output
    artifact = item.artifact
    host = (
        artifact_directory(project, artifact.context_track_id, artifact.hash) / f"{index:05d}.mp3"
    )
    start, length = _chunk_window(artifact, index)
    spans = _window_spans(item.spans, start, length)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".chunk-", dir=output.parent) as temporary:
        staged = Path(temporary) / output.name
        if len(spans) == 1 and spans[0][0] <= 1e-6 and spans[0][1] >= length - 1e-3:
            try:
                os.link(host, staged)
            except OSError:
                copy_file_atomic(host, staged)
        else:
            info = engine.probe(host)
            rate, channels = info.sample_rate, proxy_media.proxy_channel_count(info.channels)
            frames = round(length * rate)
            if spans:
                base = _lossless_base(project, artifact, engine, defaults)
                source = engine.probe(base)
                rate, channels = source.sample_rate, source.channels
                samples = engine.decode_window_f32(
                    base, round(start * rate), round(length * rate), rate, channels
                )
            else:
                samples = np.zeros((frames, channels), dtype=np.float32)
            wav = Path(temporary) / "masked.wav"
            _write_masked_wav(wav, samples, rate, spans)
            proxy_media.encode_indexed_chunk(
                engine,
                wav,
                staged,
                0,
                len(samples) / rate,
                chunk_sec=len(samples) / rate,
                overlap_ms=0,
                channels=channels,
            )
        os.replace(staged, output)
    return output


def _prune_local(project: EpisodeProject, plan: GuestPlan) -> None:
    wanted: dict[str, set[str]] = {}
    for item in plan.all():
        names = wanted.setdefault(item.artifact.context_track_id, set())
        names.update(f"{chunk_id}.mp3" for chunk_id in item.chunk_ids)
        names.add(f"{item.artifact.input_hash}.flac")
    for context in _proxy_root(project).iterdir():
        directory = context / GUEST_DIR
        if context.is_symlink() or directory.is_symlink() or not directory.is_dir():
            continue
        for entry in directory.iterdir():
            if entry.is_file() and entry.name not in wanted.get(context.name, set()):
                entry.unlink(missing_ok=True)


def guest_manifest(ws: ProjectWorkspace) -> GuestPlan:
    """Build every guest chunk the current timeline needs and drop the superseded ones."""
    from podcast_mcp.services.media import ensure_proxy_manifest

    with render_lock(ws.project):
        generation = ensure_proxy_manifest(ws)
        with ws.transaction() as current:
            project = current.model_copy(deep=True)
        plan = plan_guest(project, generation)
        engine = FFmpegEngine()
        defaults = ws.effective_config()
        for item in plan.all():
            for index in range(item.artifact.chunk_count):
                _materialize_chunk(project, item, index, engine, defaults)
        if plan.all():
            _prune_local(project, plan)
    return plan


def guest_chunk_path(ws: ProjectWorkspace, track_id: str, index: int, chunk_id: str | None) -> Path:
    """The chunk ``chunk_id`` only while the timeline as it is now still calls for it."""
    missing = CodedKeyError("Proxy chunk is not available", code="proxy_not_found")
    if chunk_id is None or not _CHUNK_ID.fullmatch(chunk_id) or index < 0:
        raise missing
    with ws.transaction() as project:
        generations = project.render.proxy_manifests
        plan = plan_guest(project, generations[0]) if generations else None
        items = [
            item
            for item in (plan.all() if plan else [])
            if item.artifact.context_track_id == track_id
        ]
        if not items:
            raise missing
        found = next((item for item in items if chunk_id in item.chunk_ids), None)
        if found is None:
            raise CodedKeyError(
                "Proxy generation is no longer available", code="proxy_generation_unavailable"
            )
        if index >= len(found.chunk_ids) or found.chunk_ids[index] != chunk_id:
            raise missing
        path = guest_chunk_file(project, found, index)
        if path.is_file():
            return path
        snapshot = project.model_copy(deep=True)
    with render_lock(ws.project):
        return _materialize_chunk(snapshot, found, index, FFmpegEngine(), ws.effective_config())


def guest_manifest_payload(
    plan: GuestPlan,
    chunk_url: Callable[[str, str, int], str],
    *,
    track_urls: dict[str, list[str]] | None = None,
) -> ProxyManifest:
    def descriptor(item: GuestArtifact, urls: list[str] | None = None) -> ProxyDescriptor:
        artifact = item.artifact
        return {
            "hash": item.hash,
            "chunk_sec": artifact.chunk_sec,
            "overlap_ms": artifact.overlap_ms,
            "chunk_count": artifact.chunk_count,
            "duration_sec": artifact.duration_sec,
            "chunk_hashes": list(item.chunk_ids),
            "urls": urls
            if urls is not None
            else [
                chunk_url(artifact.context_track_id, chunk_id, index)
                for index, chunk_id in enumerate(item.chunk_ids)
            ],
        }

    signed = track_urls or {}
    generation = plan.generation
    return {
        "revision": _digest(
            [
                [(t, item.hash) for t, item in plan.tracks.items()],
                sorted(
                    (key, plan.artifacts[value.artifact_id].hash, value.output_track_id)
                    for key, value in generation.occurrences.items()
                ),
            ]
        ),
        "project_basis": generation.project_basis.model_dump(mode="json"),
        "tracks": {t: descriptor(item, signed.get(t)) for t, item in plan.tracks.items()},
        "artifacts": {item.hash: descriptor(item) for item in plan.artifacts.values()},
        "occurrences": {
            key: {
                "artifactId": plan.artifacts[value.artifact_id].hash,
                "outputTrackId": value.output_track_id,
                "bakesMutes": value.bakes_mutes,
            }
            for key, value in generation.occurrences.items()
        },
    }


def guest_object_prefix(project: EpisodeProject, track_id: str) -> str:
    workspace = short_digest(str(project.workspace_path().resolve()), 16)
    return f"{OBJECT_PREFIX}{workspace}/{track_id}/"


def uploaded_keys(project: EpisodeProject) -> set[str]:
    try:
        loaded = json.loads((_proxy_root(project) / _UPLOADS).read_text(encoding="utf-8"))
    except (OSError, ValueError, CodedKeyError):
        return set()
    return {key for key in loaded if isinstance(key, str)} if isinstance(loaded, list) else set()


def _save_uploaded(project: EpisodeProject, keys: set[str]) -> None:
    write_json_atomic(_proxy_root(project) / _UPLOADS, sorted(keys))


def _current_keys(project: EpisodeProject, plan: GuestPlan) -> dict[str, Path]:
    return {
        f"{guest_object_prefix(project, tid)}{item.chunk_ids[index]}.mp3": guest_chunk_file(
            project, item, index
        )
        for tid, item in plan.tracks.items()
        for index in range(item.artifact.chunk_count)
    }


def delete_guest_objects(
    project: EpisodeProject, client: ObjectStoreClient, doomed: set[str]
) -> bool:
    """Delete ``doomed`` keys and forget the ones that went; False when any stayed."""
    keys = uploaded_keys(project)
    failed = False
    for key in sorted(doomed & keys):
        try:
            client.delete_object(key)
        except Exception:
            log.warning("Failed to delete object storage proxy object %s", key, exc_info=True)
            failed = True
            continue
        keys.discard(key)
        _save_uploaded(project, keys)
    return not failed


def sync_guest_objects(
    project: EpisodeProject, plan: GuestPlan, client: ObjectStoreClient, track_id: str
) -> list[str]:
    """Upload a track's current chunks, then delete the ones they supersede."""
    prefix = guest_object_prefix(project, track_id)
    item = plan.tracks[track_id]
    with render_lock(project):
        current = _current_keys(project, plan)
        keys = uploaded_keys(project)
        wanted = [f"{prefix}{chunk_id}.mp3" for chunk_id in item.chunk_ids]
        for key in wanted:
            if key in keys:
                continue
            try:
                source = open_pinned_media(current[key])
            except FileNotFoundError as exc:
                raise FileNotFoundError(f"missing proxy chunk: {current[key]}") from exc
            with source:
                client.upload_fileobj(source, key)
            keys.add(key)
            _save_uploaded(project, keys)
        delete_guest_objects(
            project, client, {k for k in keys if k.startswith(prefix)} - set(wanted)
        )
    return wanted


def prune_guest_objects(project: EpisodeProject, client: ObjectStoreClient) -> None:
    """Delete every uploaded chunk the timeline no longer calls for, without encoding."""
    if not uploaded_keys(project):
        return
    with render_lock(project):
        generations = project.render.proxy_manifests
        current = (
            set(_current_keys(project, plan_guest(project, generations[0])))
            if generations
            else set()
        )
        delete_guest_objects(project, client, uploaded_keys(project) - current)


def schedule_guest_object_prune(ws_path: Path, project: EpisodeProject) -> None:
    """After an edit, delete superseded bucket chunks off the edit path."""
    if not (project.artifacts_dir() / "proxy" / _UPLOADS).is_file():
        return
    ref = project_ref(project)

    def run() -> None:
        try:
            with operation(ref):
                proxy_media.prune_guest_proxy_objects(load_project(ws_path))
        except Exception:
            log.warning("Guest proxy object prune failed", exc_info=True)

    threading.Thread(target=run, name="guest-proxy-prune", daemon=True).start()
