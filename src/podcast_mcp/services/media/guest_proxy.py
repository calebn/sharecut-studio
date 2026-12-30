from __future__ import annotations

import json
import logging
import math
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.clip_origin import origin_resolver
from podcast_mcp.engines.clips_ops import MuteIndex
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.heard_audio import Span, lane_spans, merge_spans
from podcast_mcp.engines.mute_regions import IgnoredWordRegions
from podcast_mcp.engines.source_proxy_audio import render_source_proxy_inputs
from podcast_mcp.models import EpisodeProject, load_project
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
from podcast_mcp.util.atomic_file import retry_windows_sharing
from podcast_mcp.util.atomic_json import copy_file_atomic, write_bytes_atomic, write_json_atomic
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.object_store import ObjectStoreClient
from podcast_mcp.util.pinned_media import open_pinned_media
from podcast_mcp.util.process import low_priority
from podcast_mcp.util.project_state import file_revision, project_file_path, render_lock
from podcast_mcp.util.wav import pcm_wav_header
from podcast_mcp.util.workspace_admission import WorkspaceRef, operation, project_ref

log = logging.getLogger(__name__)

GUEST_DIR = "guest"
OBJECT_PREFIX = "guest-proxy/"
_UPLOADS = "guest-uploads.json"
_MASK_REVISION = "guest-proxy-v1"
_SILENCE_RATE = 48_000
_BUILD_ATTEMPTS = 5
#: The background preparation works this long, then lets go of the project for a moment.
_TURN_SEC = 3.0
_YIELD_SEC = 0.2
#: After an edit stopped the preparation: the next edit often follows soon.
_SETTLE_SEC = 10.0
_preparing_lock = threading.Lock()
_preparing: dict[Path, threading.Thread] = {}
_CHUNK_ID = re.compile(r"(?:[0-9a-f]{16}|[0-9a-f]{64})\Z")


def _digest(payload: object) -> str:
    return short_digest(json.dumps(payload, sort_keys=True, separators=(",", ":")), 64)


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
        kept = merge_spans(spans)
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

    def payload(self, chunk_url: Callable[[str, str, int], str]) -> ProxyManifest:
        def descriptor(item: GuestArtifact) -> ProxyDescriptor:
            artifact = item.artifact
            return {
                "hash": item.hash,
                "chunk_sec": artifact.chunk_sec,
                "overlap_ms": artifact.overlap_ms,
                "chunk_count": artifact.chunk_count,
                "duration_sec": artifact.duration_sec,
                "chunk_hashes": list(item.chunk_ids),
                "urls": [
                    chunk_url(artifact.context_track_id, chunk_id, index)
                    for index, chunk_id in enumerate(item.chunk_ids)
                ],
            }

        generation = self.generation
        return {
            "revision": _digest(
                [
                    [(t, item.hash) for t, item in self.tracks.items()],
                    sorted(
                        (key, self.artifacts[value.artifact_id].hash, value.output_track_id)
                        for key, value in generation.occurrences.items()
                    ),
                ]
            ),
            "project_basis": generation.project_basis.model_dump(mode="json"),
            "tracks": {t: descriptor(item) for t, item in self.tracks.items()},
            "artifacts": {item.hash: descriptor(item) for item in self.artifacts.values()},
            "occurrences": {
                key: {
                    "artifactId": self.artifacts[value.artifact_id].hash,
                    "outputTrackId": value.output_track_id,
                    "bakesMutes": value.bakes_mutes,
                }
                for key, value in generation.occurrences.items()
            },
        }


def plan_guest(project: EpisodeProject, generation: ProxyManifestGeneration) -> GuestPlan:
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
            for clip, span in lane_spans(project, clips, mutes, ignored):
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
    return (
        _guest_directory(project, item.artifact.context_track_id) / f"{item.chunk_ids[index]}.mp3"
    )


def _lossless_base(
    project: EpisodeProject,
    artifact: ProxyPublishedArtifact,
    engine: FFmpegEngine,
    defaults: EffectiveConfig,
) -> Path:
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
        retry_windows_sharing(lambda: os.replace(flac, path))
    return path


def _write_masked_wav(path: Path, samples: np.ndarray, rate: int, spans: list[Span]) -> None:
    kept = np.zeros(len(samples), dtype=bool)
    for start, end in spans:
        kept[math.ceil(start * rate - 1e-6) : math.floor(end * rate + 1e-6)] = True
    pcm = np.clip(np.rint(samples * 32768.0), -32768, 32767).astype("<i2")
    pcm[~kept] = 0
    header = pcm_wav_header(pcm.nbytes, sample_rate=rate, channels=pcm.shape[1])
    write_bytes_atomic(path, header + pcm.tobytes())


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
            if spans:
                base = _lossless_base(project, artifact, engine, defaults)
                source = engine.probe(base)
                rate, channels = source.sample_rate, source.channels
                samples = engine.decode_window_f32(
                    base, round(start * rate), round(length * rate), rate, channels
                )
            else:
                rate, channels = _SILENCE_RATE, 1
                samples = np.zeros((round(length * rate), channels), dtype=np.float32)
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
        retry_windows_sharing(lambda: os.replace(staged, output))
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


def _changed_meanwhile(error: CodedValueError) -> bool:
    """Whether a build stopped because someone edited the episode, so another try can succeed."""
    return error.code in {"proxy_inputs_changed", "bleed_restore_inputs_changed"}


def guest_manifest(ws: ProjectWorkspace) -> GuestPlan:
    for _ in range(_BUILD_ATTEMPTS - 1):
        try:
            return _build_guest_manifest(ws)
        except CodedValueError as error:
            if not _changed_meanwhile(error):
                raise
    return _build_guest_manifest(ws)


def _current_plan(ws: ProjectWorkspace) -> tuple[EpisodeProject, GuestPlan]:
    from podcast_mcp.services.media import ensure_proxy_manifest

    generation = ensure_proxy_manifest(ws)
    with ws.transaction() as current:
        project = current.model_copy(deep=True)
    return project, plan_guest(project, generation)


def _build_guest_manifest(ws: ProjectWorkspace) -> GuestPlan:
    with render_lock(ws.project):
        project, plan = _current_plan(ws)
        engine = FFmpegEngine()
        defaults = ws.effective_config()
        for item in plan.all():
            for index in range(item.artifact.chunk_count):
                _materialize_chunk(project, item, index, engine, defaults)
        if plan.all():
            _prune_local(project, plan)
    return plan


def _current_chunk(
    project: EpisodeProject, track_id: str, index: int, chunk_id: str | None
) -> GuestArtifact:
    """The current guest audio that holds this chunk, or a refusal."""
    missing = CodedKeyError("Proxy chunk is not available", code="proxy_not_found")
    if chunk_id is None or not _CHUNK_ID.fullmatch(chunk_id) or index < 0:
        raise missing
    generations = project.render.proxy_manifests
    plan = plan_guest(project, generations[0]) if generations else None
    items = [
        item for item in (plan.all() if plan else []) if item.artifact.context_track_id == track_id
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
    return found


def guest_chunk_path(ws: ProjectWorkspace, track_id: str, index: int, chunk_id: str | None) -> Path:
    with ws.transaction() as project:
        found = _current_chunk(project, track_id, index, chunk_id)
        path = guest_chunk_file(project, found, index)
        if path.is_file():
            return path
        snapshot = project.model_copy(deep=True)
    with render_lock(ws.project):
        return _materialize_chunk(snapshot, found, index, FFmpegEngine(), ws.effective_config())


def uploaded_chunk_key(
    ws: ProjectWorkspace, track_id: str, index: int, chunk_id: str | None
) -> str | None:
    """The object key of a current chunk that is in object storage, else None."""
    with ws.transaction() as project:
        _current_chunk(project, track_id, index, chunk_id)
        key = f"{guest_object_prefix(project, track_id)}{chunk_id}.mp3"
        return key if key in uploaded_keys(project) else None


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


def _current_keys(project: EpisodeProject, plan: GuestPlan) -> Mapping[str, Path]:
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
    ws: ProjectWorkspace, plan: GuestPlan, client: ObjectStoreClient, track_id: str
) -> list[str]:
    project = ws.project
    prefix = guest_object_prefix(project, track_id)
    item = plan.tracks[track_id]
    with render_lock(project):
        with ws.transaction() as latest:
            generations = latest.render.proxy_manifests
            replanned = (
                plan_guest(latest, generations[0]).tracks.get(track_id) if generations else None
            )
        if replanned is None or replanned.chunk_ids != item.chunk_ids:
            raise CodedValueError("Proxy inputs changed; retry", code="proxy_inputs_changed")
        current = _current_keys(project, plan)
        keys = uploaded_keys(project)
        wanted = [f"{prefix}{chunk_id}.mp3" for chunk_id in item.chunk_ids]
        for key in wanted:
            if key in keys:
                continue
            with open_pinned_media(current[key]) as source:
                client.upload_fileobj(source, key)
            keys.add(key)
            _save_uploaded(project, keys)
        delete_guest_objects(
            project, client, {k for k in keys if k.startswith(prefix)} - set(wanted)
        )
    return wanted


def prune_guest_objects(project: EpisodeProject, client: ObjectStoreClient) -> None:
    with render_lock(project):
        if not uploaded_keys(project):
            return
        project = load_project(project_file_path(project.workspace_path()))
        generations = project.render.proxy_manifests
        current = (
            set(_current_keys(project, plan_guest(project, generations[0])))
            if generations
            else set()
        )
        delete_guest_objects(project, client, uploaded_keys(project) - current)


def _prepare_in_turns(ws_path: Path, ref: WorkspaceRef | Path) -> bool:
    """Encode what a live link plays now; False when the project changed before it was done.

    Studio's own playback audio comes first, in one go, unless Studio made it already. From there
    an export or a move of the folder gets its turn every few seconds.
    """
    with operation(ref):
        ws = ProjectWorkspace.open(ws_path)
        try:
            project, plan = _current_plan(ws)
        except CodedValueError as error:
            if _changed_meanwhile(error):
                return False
            raise
        defaults = ws.effective_config()
    revision = ws.loaded_file_revision
    engine = FFmpegEngine()
    chunks = [(item, index) for item in plan.all() for index in range(item.artifact.chunk_count)]
    while chunks:
        time.sleep(_YIELD_SEC)
        with operation(ref), render_lock(project):
            if file_revision(ws_path) != revision:
                return False
            over = time.monotonic() + _TURN_SEC
            _materialize_chunk(project, *chunks.pop(), engine, defaults)
            while chunks and time.monotonic() < over:
                _materialize_chunk(project, *chunks.pop(), engine, defaults)
    return True


def prepare_guest_manifest(ws_path: Path, project: EpisodeProject) -> None:
    """Encode in the background what a live link plays, so the guest's first Play is quick."""
    ref = project_ref(project)

    def run() -> None:
        try:
            with low_priority():
                for _ in range(_BUILD_ATTEMPTS):
                    if _prepare_in_turns(ws_path, ref):
                        return
                    time.sleep(_SETTLE_SEC)
            log.info("Guest audio is not prepared yet: the episode keeps changing")
        except Exception:
            log.warning("Guest audio preparation failed; the first Play makes it", exc_info=True)

    with _preparing_lock:
        thread = _preparing.get(ws_path)
        if thread is None or not thread.is_alive():
            _preparing[ws_path] = thread = threading.Thread(
                target=run, name="guest-proxy-prepare", daemon=True
            )
            thread.start()


def schedule_guest_object_prune(ws_path: Path, project: EpisodeProject) -> None:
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
