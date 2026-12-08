from __future__ import annotations

import contextlib
import json
import math
import os
import re
import tempfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.play_audit import proxy_render_hash, track_render_hash
from podcast_mcp.engines.session_timeline import origin_resolver
from podcast_mcp.engines.source_proxy_audio import (
    SourceProxyInputs,
    SourceProxySelection,
    capture_source_proxy_inputs,
    render_source_proxy_inputs,
    validate_source_proxy_inputs,
)
from podcast_mcp.models.episode import (
    Clip,
    EpisodeProject,
    ProxyClipBasis,
    ProxyManifestGeneration,
    ProxyOccurrenceBinding,
    ProxyProjectBasis,
    ProxyPublishedArtifact,
    TrackProxy,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import proxy_media
from podcast_mcp.services.media.proxy_results import ProxyDescriptor, ProxyGeometry, ProxyManifest
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_directory import rename_noreplace
from podcast_mcp.util.atomic_json import copy_file_atomic
from podcast_mcp.util.batch_scope import frozen, frozen_state, unscoped
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError
from podcast_mcp.util.hashing import sha256_file, short_digest
from podcast_mcp.util.project_state import file_revision, render_lock
from podcast_mcp.util.tracks import dialogue_track_ids
from podcast_mcp.util.workspace_paths import resolve_within

_SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_HASH = re.compile(r"(?:[0-9a-f]{16}|[0-9a-f]{64})\Z")
_SERVICE_REVISION = "proxy-service-v1"
_HEAD_FIELD = {"history_head_id"}


def _digest(payload: Any) -> str:
    return short_digest(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False), 64
    )


def _not_found() -> CodedKeyError:
    return CodedKeyError("Proxy chunk is not available", code="proxy_not_found")


def _damaged() -> CodedValueError:
    return CodedValueError("Proxy artifact is incomplete or damaged", code="proxy_artifact_damaged")


def _safe_id(value: str) -> None:
    if not _SAFE_ID.fullmatch(value):
        raise _not_found()


def _proxy_root(project: EpisodeProject) -> Path:
    try:
        artifacts = resolve_within(project.workspace_path(), str(project.artifacts_dir()))
        root = resolve_within(artifacts, "proxy")
        if (artifacts / "proxy").is_symlink():
            raise _not_found()
        return root
    except ValueError:
        raise _not_found() from None


def artifact_directory(project: EpisodeProject, context: str, hash_: str) -> Path:
    _safe_id(context)
    if not _HASH.fullmatch(hash_):
        raise _not_found()
    root = _proxy_root(project)
    try:
        directory = resolve_within(root, f"{context}/{hash_}")
    except ValueError:
        raise _not_found() from None
    if (root / context).is_symlink() or (root / context / hash_).is_symlink():
        raise _not_found()
    return directory


def project_basis(project: EpisodeProject, defaults: EffectiveConfig) -> ProxyProjectBasis:
    """The project state a manifest's artifacts are built from.

    ``render_hashes`` holds, per track a manifest's artifacts read, a digest of
    ``proxy_render_hash`` (a legacy artifact's own input), ``track_render_hash`` (the clip
    media, gate fill and restore state a recording or occurrence reads) and the part of
    ``select_manifest`` that names the track as an artifact's context: whether it has a legacy
    artifact, which recordings and which restored clips read it. File contents and binaries are
    left to the artifacts' own input hashes.
    """
    origin = origin_resolver(project)
    selection = select_manifest(project, origin=origin)
    restored = set(selection.restored)
    restored_by = {clip.id: origin(clip) for clip in project.clips if clip.id in restored}
    return ProxyProjectBasis(
        history_head_id=project.history.head_id(),
        render_hashes={
            tid: short_digest(
                json.dumps(
                    [
                        proxy_render_hash(project, tid, defaults=defaults),
                        track_render_hash(project, tid, defaults=defaults),
                        tid in selection.legacy,
                        sorted({key[1] for key in selection.recordings.values() if key[0] == tid}),
                        sorted(cid for cid, context in restored_by.items() if context == tid),
                    ]
                )
            )
            for tid in selection.track_ids
        },
        clips={
            clip.id: ProxyClipBasis(
                track_id=clip.track_id,
                origin_track_id=origin(clip),
                source_id=clip.source_id,
                source_start=clip.source_start,
                source_end=clip.source_end,
                timeline_start=clip.timeline_start,
                timeline_end=clip.timeline_end,
            )
            for clip in project.clips
        },
    )


@dataclass(frozen=True)
class ManifestSelection:
    legacy: tuple[str, ...]
    restored: tuple[str, ...]
    recordings: dict[str, tuple[str, str]]
    # Every track an artifact reads: each context track, and a restored clip's own lane.
    track_ids: tuple[str, ...]


def select_manifest(
    project: EpisodeProject, *, origin: Callable[[Clip], str] | None = None
) -> ManifestSelection:
    """The selection for ``project``; a read-only block shares it between its readers."""
    return frozen(
        ("proxy_manifest", id(project)),
        lambda: _select(project, origin if origin is not None else origin_resolver(project)),
        keep=project,
    )


def _select(project: EpisodeProject, origin: Callable[[Clip], str]) -> ManifestSelection:
    legacy = {
        k: None for k in dialogue_track_ids(project) if (t := project.track_by_id(k)) and t.media
    }
    restored: list[str] = []
    recordings: dict[str, tuple[str, str]] = {}
    reads = dict.fromkeys(legacy)
    plays_primary: dict[tuple[str, str], bool] = {}
    for clip in project.clips:
        context = origin(clip)
        reads[context] = None
        if clip.bleed_restore is not None and clip.bleed_restore.regions:
            restored.append(clip.id)
            reads[clip.track_id] = None
            continue
        if clip.source_id is not None:
            key = context, clip.source_id
            if key not in plays_primary:
                plays_primary[key] = None in project.equivalent_source_ids(*key)
            if not plays_primary[key]:
                recordings[clip.id] = key
                continue
        legacy[context] = None
    return ManifestSelection(tuple(legacy), tuple(restored), recordings, tuple(reads))


@dataclass(frozen=True)
class ManifestInputs:
    legacy: dict[str, SourceProxyInputs]
    occurrences: dict[str, SourceProxyInputs]
    recordings: dict[tuple[str, str], SourceProxyInputs]
    clip_keys: dict[str, tuple[str, str]]

    def all(self) -> list[SourceProxyInputs]:
        return [*self.legacy.values(), *self.occurrences.values(), *self.recordings.values()]

    def artifacts(
        self, project: EpisodeProject, defaults: EffectiveConfig
    ) -> frozenset[tuple[str, str]]:
        """The (context track, input hash) of every artifact these inputs build."""
        return frozenset(
            (inputs.context_track_id, _input_hash(project, inputs, defaults))
            for inputs in self.all()
        )


def capture_manifest_inputs(
    project: EpisodeProject,
    engine: FFmpegEngine,
    defaults: EffectiveConfig,
    track_id: str | None = None,
) -> ManifestInputs:
    """Seal the inputs of a full manifest, or of one legacy track when ``track_id`` is set."""
    if track_id is not None:
        selection = ManifestSelection(
            legacy=(track_id,), restored=(), recordings={}, track_ids=(track_id,)
        )
    else:
        selection = select_manifest(project)
    captured = capture_source_proxy_inputs(
        project,
        SourceProxySelection(
            legacy=selection.legacy,
            occurrences=selection.restored,
            recordings=tuple(dict.fromkeys(selection.recordings.values())),
        ),
        engine,
        defaults=defaults,
    )
    return ManifestInputs(
        legacy=captured.legacy,
        occurrences=captured.occurrences,
        recordings=captured.recordings,
        clip_keys=dict(selection.recordings),
    )


def _geometry(proxy: TrackProxy) -> ProxyGeometry:
    return {
        "chunk_sec": proxy.chunk_sec,
        "overlap_ms": proxy.overlap_ms,
        "chunk_count": proxy.chunk_count,
        "duration_sec": proxy.duration_sec,
        "codec": proxy.codec,
        "bitrate_kbps": proxy.bitrate_kbps,
    }


def _content_hash(input_hash: str, proxy: TrackProxy, digests: list[str]) -> str:
    return _digest(
        {"revision": _SERVICE_REVISION, "input": input_hash, **_geometry(proxy), "chunks": digests}
    )


def _input_hash(
    project: EpisodeProject, inputs: SourceProxyInputs, defaults: EffectiveConfig
) -> str:
    identity = inputs.identity_payload
    policy = {
        "revision": _SERVICE_REVISION,
        "binaries": identity["binaries"],
        "ffmpeg_policy": identity["ffmpeg_policy"],
        "codec": "mp3",
        "bitrate_kbps": proxy_media.PROXY_BITRATE_KBPS,
        "channels": 1,
        "chunk_sec": proxy_media.CHUNK_SEC,
        "overlap_ms": proxy_media.OVERLAP_MS,
    }
    if inputs.selector == "legacy":
        policy["legacy"] = proxy_render_hash(project, inputs.context_track_id, defaults=defaults)
    else:
        policy["source"] = inputs.input_hash
    return _digest(policy)


def _measure(directory: Path, proxy: TrackProxy) -> list[str]:
    if (
        proxy.chunk_count < 1
        or not math.isfinite(proxy.duration_sec)
        or proxy.duration_sec <= 0
        or not math.isfinite(proxy.chunk_sec)
        or proxy.chunk_sec <= 0
        or proxy.overlap_ms < 0
        or proxy.chunk_count
        != proxy_media.chunk_count_for(proxy.duration_sec, chunk_sec=proxy.chunk_sec)
        or proxy.codec != "mp3"
        or proxy.bitrate_kbps <= 0
        or directory.is_symlink()
    ):
        raise _damaged()
    try:
        expected = [f"{index:05d}.mp3" for index in range(proxy.chunk_count)]
        if sorted(entry.name for entry in directory.iterdir()) != expected:
            raise _damaged()
        digests = []
        for name in expected:
            chunk = directory / name
            if chunk.is_symlink() or not chunk.is_file() or chunk.stat().st_size <= 0:
                raise _damaged()
            before = file_revision(chunk)
            digests.append(sha256_file(chunk))
            if file_revision(chunk) != before:
                raise _damaged()
        return digests
    except OSError:
        raise _damaged() from None


def _verify(project: EpisodeProject, artifact: ProxyPublishedArtifact) -> None:
    path = artifact_directory(project, artifact.context_track_id, artifact.hash)
    if _measure(path, artifact) != artifact.chunk_sha256:
        raise _damaged()
    if (
        len(artifact.hash) == 64
        and _content_hash(artifact.input_hash, artifact, artifact.chunk_sha256) != artifact.hash
    ):
        raise _damaged()


def _sync_directory(directory: Path) -> None:
    if host_platform.current().is_posix:
        descriptor = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


@dataclass(frozen=True)
class _PreparedArtifact:
    inputs: SourceProxyInputs
    artifact: ProxyPublishedArtifact
    private_directory: Path | None = None

    def publish(self, project: EpisodeProject) -> None:
        artifact = self.artifact
        destination = artifact_directory(project, artifact.context_track_id, artifact.hash)
        if self.private_directory is not None:
            if _measure(self.private_directory, artifact) != artifact.chunk_sha256:
                raise _damaged()
            destination.parent.mkdir(parents=True, exist_ok=True)
            artifact_directory(project, artifact.context_track_id, artifact.hash)
            if not destination.exists():
                try:
                    if host_platform.current().is_nt:
                        os.rename(self.private_directory, destination)
                    else:
                        descriptor = os.open(
                            destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                        )
                        try:
                            rename_noreplace(
                                self.private_directory.name, destination.name, descriptor
                            )
                        finally:
                            os.close(descriptor)
                except FileExistsError:
                    pass
        _verify(project, artifact)
        for index in range(artifact.chunk_count):
            with (destination / f"{index:05d}.mp3").open("rb") as chunk:
                os.fsync(chunk.fileno())
        workspace = project.workspace_path().resolve()
        for directory in (destination, *destination.parents):
            _sync_directory(directory)
            if directory == workspace:
                break


def _accepted(project: EpisodeProject) -> list[ProxyPublishedArtifact]:
    return [
        artifact
        for generation in project.render.proxy_manifests
        for artifact in [*generation.tracks.values(), *generation.artifacts.values()]
    ]


_CHUNK_FILE = re.compile(r"\d{5}\.mp3\Z")


def _sweep_evicted(ws: ProjectWorkspace) -> None:
    with ws.transaction() as project:
        live = {(a.context_track_id, a.hash) for a in _accepted(project)}
        live |= {(t.id, t.proxy.hash) for t in project.tracks if t.proxy is not None}
        try:
            root = _proxy_root(project)
            contexts = sorted(root.iterdir())
        except (OSError, CodedKeyError):
            return
        for context in contexts:
            try:
                if (
                    context.is_symlink()
                    or not context.is_dir()
                    or not _SAFE_ID.fullmatch(context.name)
                ):
                    continue
                children = sorted(context.iterdir())
                for candidate in children:
                    if (
                        candidate.name.startswith(_EVICTED_PREFIX)
                        and not candidate.is_symlink()
                        and candidate.is_dir()
                    ):
                        _remove_chunk_directory(candidate)
                for candidate in children:
                    if (
                        (context.name, candidate.name) in live
                        or candidate.is_symlink()
                        or not candidate.is_dir()
                        or not _HASH.fullmatch(candidate.name)
                    ):
                        continue
                    directory = artifact_directory(project, context.name, candidate.name)
                    if not _holds_only_chunks(directory):
                        continue
                    private = context / f"{_EVICTED_PREFIX}{candidate.name}"
                    if private.exists() or private.is_symlink():
                        continue
                    try:
                        os.rename(directory, private)
                    except OSError:
                        continue
                    _remove_chunk_directory(private)
            except (OSError, CodedKeyError):
                continue


_EVICTED_PREFIX = ".proxy-evicted-"


def _holds_only_chunks(directory: Path) -> bool:
    return all(
        entry.is_file() and not entry.is_symlink() and _CHUNK_FILE.fullmatch(entry.name)
        for entry in directory.iterdir()
    )


def _remove_chunk_directory(directory: Path) -> None:
    try:
        if not _holds_only_chunks(directory):
            return
        for entry in list(directory.iterdir()):
            entry.unlink()
        directory.rmdir()
    except OSError:
        return


@dataclass(frozen=True)
class _EncodedChunks:
    directory: Path
    digests: tuple[str, ...]


def _share_accepted_chunks(
    project: EpisodeProject,
    artifact: ProxyPublishedArtifact,
    private: Path,
    accepted: list[ProxyPublishedArtifact],
) -> None:
    for donor in accepted:
        if (
            donor.context_track_id == artifact.context_track_id
            or donor.chunk_sha256 != artifact.chunk_sha256
            or _geometry(donor) != _geometry(artifact)
        ):
            continue
        try:
            _verify(project, donor)
        except (CodedValueError, CodedKeyError, OSError):
            continue
        source = artifact_directory(project, donor.context_track_id, donor.hash)
        staged_link = private / ".link"
        for index in range(artifact.chunk_count):
            name = f"{index:05d}.mp3"
            try:
                os.link(source / name, staged_link)
            except OSError:
                # The already encoded private copy remains available.
                continue
            os.replace(staged_link, private / name)
        return


def _prepare(
    project: EpisodeProject,
    inputs: SourceProxyInputs,
    engine: FFmpegEngine,
    temporary: Path,
    *,
    legacy: bool,
    defaults: EffectiveConfig,
    encodes: dict[str, _EncodedChunks] | None,
) -> _PreparedArtifact:
    input_hash = _input_hash(project, inputs, defaults)
    accepted = _accepted(project)
    for artifact in accepted:
        if (
            artifact.context_track_id == inputs.context_track_id
            and artifact.input_hash == input_hash
        ):
            _verify(project, artifact)
            return _PreparedArtifact(inputs, artifact.model_copy(deep=True))
    track = project.track_by_id(inputs.context_track_id)
    current = track.proxy if legacy and track is not None else None
    if current is not None:
        exact = next(
            (
                a
                for a in accepted
                if a.context_track_id == inputs.context_track_id and a.hash == current.hash
            ),
            None,
        )
        if exact is not None:
            _verify(project, exact)
        bootstrap = not project.render.proxy_manifests and current.hash == proxy_render_hash(
            project, inputs.context_track_id, defaults=defaults
        )
        if bootstrap or len(current.hash) == 64:
            try:
                digests = _measure(
                    artifact_directory(project, inputs.context_track_id, current.hash), current
                )
            except CodedValueError:
                if bootstrap or exact is not None:
                    raise
                digests = []
            if bootstrap or (
                digests and _content_hash(input_hash, current, digests) == current.hash
            ):
                return _PreparedArtifact(
                    inputs,
                    ProxyPublishedArtifact(
                        **current.model_dump(),
                        context_track_id=inputs.context_track_id,
                        input_hash=input_hash,
                        chunk_sha256=digests,
                    ),
                )
    wav = temporary / "render.wav"
    render_source_proxy_inputs(project, inputs, wav, engine=engine, defaults=defaults)
    duration = engine.probe(wav).require_duration_sec()
    count = proxy_media.chunk_count_for(duration, chunk_sec=proxy_media.CHUNK_SEC)
    descriptor = TrackProxy(
        hash="0" * 64,
        chunk_sec=proxy_media.CHUNK_SEC,
        overlap_ms=proxy_media.OVERLAP_MS,
        chunk_count=count,
        duration_sec=duration,
        bitrate_kbps=proxy_media.PROXY_BITRATE_KBPS,
    )
    encode_key = None
    donor = None
    if encodes is not None:
        identity = inputs.identity_payload
        encode_key = _digest(
            {
                "wav": sha256_file(wav),
                "binaries": identity["binaries"],
                "ffmpeg_policy": identity["ffmpeg_policy"],
                **_geometry(descriptor),
            }
        )
        donor = encodes.get(encode_key)
    root = _proxy_root(project)
    _safe_id(inputs.context_track_id)
    parent = root / inputs.context_track_id
    artifact_directory(project, inputs.context_track_id, descriptor.hash)
    parent.mkdir(parents=True, exist_ok=True)
    private = Path(tempfile.mkdtemp(prefix=".proxy-", dir=parent))
    try:
        for index in range(count):
            output = private / f"{index:05d}.mp3"
            if donor is None:
                start, duration_chunk = proxy_media.chunk_window(
                    index,
                    duration,
                    chunk_sec=descriptor.chunk_sec,
                    overlap_ms=descriptor.overlap_ms,
                )
                proxy_media._encode_chunk(
                    engine, wav, output, start, duration_chunk, bitrate_kbps=descriptor.bitrate_kbps
                )
                with output.open("rb") as handle:
                    os.fsync(handle.fileno())
            else:
                source = donor.directory / output.name
                try:
                    os.link(source, output)
                except OSError:
                    copy_file_atomic(source, output)
        wav.unlink()
        digests = _measure(private, descriptor)
        if donor is not None and tuple(digests) != donor.digests:
            raise _damaged()
        descriptor.hash = _content_hash(input_hash, descriptor, digests)
        artifact = ProxyPublishedArtifact(
            **descriptor.model_dump(),
            context_track_id=inputs.context_track_id,
            input_hash=input_hash,
            chunk_sha256=digests,
        )
        if donor is None:
            _share_accepted_chunks(project, artifact, private, accepted)
        _sync_directory(private)
        if encodes is not None and encode_key is not None and donor is None:
            encodes[encode_key] = _EncodedChunks(private, tuple(digests))
        return _PreparedArtifact(inputs, artifact, private)
    except BaseException:
        _remove_private(private)
        raise


def _remove_private(directory: Path) -> None:
    if directory.exists():
        for chunk in directory.iterdir():
            chunk.unlink()
        directory.rmdir()


def _legacy_descriptor(
    artifact: ProxyPublishedArtifact, current: TrackProxy | None = None
) -> TrackProxy:
    result = TrackProxy.model_validate(artifact.model_dump())
    if current is not None and current.hash == result.hash:
        result.object_store_prefix = current.object_store_prefix
        result.object_store_uploaded_at = current.object_store_uploaded_at
    return result


def _save_confirmed(ws: ProjectWorkspace, expected: EpisodeProject) -> None:
    from podcast_mcp.services.document_sync import submit_system_mutation

    try:
        submit_system_mutation(
            ws,
            "save proxy manifest",
            lambda _p: None,
            mode="save",
            client_id="system:proxy",
            projection="shell",
        )
    except BaseException:
        saved = ws.discard_changes()
        if saved.model_dump(
            mode="json", exclude={"document_sync": {"last_command"}}
        ) != expected.model_dump(mode="json", exclude={"document_sync": {"last_command"}}):
            raise


def _same_manifest_audio(left: ProxyManifestGeneration, right: ProxyManifestGeneration) -> bool:
    return (
        left.project_basis.render_hashes == right.project_basis.render_hashes
        and left.project_basis.clips == right.project_basis.clips
        and left.tracks == right.tracks
        and left.artifacts == right.artifacts
        and left.occurrences == right.occurrences
    )


def _ensure(ws: ProjectWorkspace, track_id: str | None) -> ProxyManifestGeneration | TrackProxy:
    with render_lock(ws.project):
        engine = FFmpegEngine()
        defaults = ws.effective_config()
        prepared: list[_PreparedArtifact] = []
        try:
            with ws.transaction() as current:
                snapshot = current.model_copy(deep=True)
                with unscoped(), frozen_state(fresh=True):
                    basis = project_basis(snapshot, defaults)
                ids = dialogue_track_ids(snapshot) if track_id is None else [track_id]
                for tid in ids:
                    _safe_id(tid)
                    if snapshot.track_by_id(tid) is None:
                        raise CodedKeyError("Track is not available", code="track_not_found")
                sealed = capture_manifest_inputs(snapshot, engine, defaults, track_id)
            all_inputs = sealed.all()
            source_counts = Counter(inputs.source for inputs in all_inputs)
            encodes: dict[Path, dict[str, _EncodedChunks]] = {
                source: {} for source, count in source_counts.items() if count > 1
            }
            with tempfile.TemporaryDirectory(prefix="proxy-wav-") as temporary:
                tracks = {}
                artifacts = {}
                occurrences = {}
                for tid, inputs in sealed.legacy.items():
                    item = _prepare(
                        snapshot,
                        inputs,
                        engine,
                        Path(temporary),
                        legacy=True,
                        defaults=defaults,
                        encodes=encodes.get(inputs.source),
                    )
                    prepared.append(item)
                    tracks[tid] = item.artifact
                for clip_id, inputs in sealed.occurrences.items():
                    input_hash = _input_hash(snapshot, inputs, defaults)
                    candidate = next(
                        (
                            p
                            for p in prepared
                            if p.inputs.selector == "occurrence"
                            and p.artifact.input_hash == input_hash
                        ),
                        None,
                    )
                    if candidate is None:
                        candidate = _prepare(
                            snapshot,
                            inputs,
                            engine,
                            Path(temporary),
                            legacy=False,
                            defaults=defaults,
                            encodes=encodes.get(inputs.source),
                        )
                        prepared.append(candidate)
                    artifacts[candidate.artifact.hash] = candidate.artifact
                    occurrences[clip_id] = ProxyOccurrenceBinding(
                        artifact_id=candidate.artifact.hash,
                        output_track_id=inputs.context_track_id,
                        bakes_mutes=inputs.bakes_mutes,
                    )
                prepared_recordings = {}
                for key, inputs in sealed.recordings.items():
                    item = _prepare(
                        snapshot,
                        inputs,
                        engine,
                        Path(temporary),
                        legacy=False,
                        defaults=defaults,
                        encodes=encodes.get(inputs.source),
                    )
                    prepared.append(item)
                    prepared_recordings[key] = item.artifact
                    artifacts[item.artifact.hash] = item.artifact
                for clip_id, key in sealed.clip_keys.items():
                    occurrences[clip_id] = ProxyOccurrenceBinding(
                        artifact_id=prepared_recordings[key].hash,
                        output_track_id=key[0],
                        bakes_mutes=False,
                    )
                payload = {
                    "project_basis": basis.model_dump(mode="json", exclude=_HEAD_FIELD),
                    "tracks": {k: v.model_dump(mode="json") for k, v in tracks.items()},
                    "artifacts": {k: v.model_dump(mode="json") for k, v in artifacts.items()},
                    "occurrences": {k: v.model_dump(mode="json") for k, v in occurrences.items()},
                }
                new_generation = ProxyManifestGeneration(
                    revision=_digest(payload),
                    project_basis=basis,
                    tracks=tracks,
                    artifacts=artifacts,
                    occurrences=occurrences,
                )
                with ws.transaction() as current:
                    with unscoped(), frozen_state(fresh=True):
                        current_basis = project_basis(current, defaults)
                    if current_basis.model_dump(exclude=_HEAD_FIELD) != basis.model_dump(
                        exclude=_HEAD_FIELD
                    ):
                        raise CodedValueError(
                            "Proxy inputs changed; retry", code="proxy_inputs_changed"
                        )
                    validate_source_proxy_inputs(current, all_inputs, engine, defaults=defaults)
                    for item in prepared:
                        item.publish(current)
                    before = current.model_dump(mode="json")
                    for tid, artifact in tracks.items():
                        track = current.track_by_id(tid)
                        assert track is not None
                        track.proxy = _legacy_descriptor(artifact, track.proxy)
                    if track_id is None:
                        generations = current.render.proxy_manifests
                        generation = next(
                            (
                                prior
                                for prior in generations
                                if _same_manifest_audio(prior, new_generation)
                            ),
                            new_generation.model_copy(update={"project_basis": current_basis}),
                        )
                        if not generations or generations[0].revision != generation.revision:
                            current.render.proxy_manifests = [
                                generation,
                                *[g for g in generations if g.revision != generation.revision],
                            ][:2]
                    committed = current.model_dump(mode="json") != before
                    if committed:
                        _save_confirmed(ws, current.model_copy(deep=True))
                    if track_id is None:
                        result: ProxyManifestGeneration | TrackProxy = generation
                    else:
                        track = current.track_by_id(track_id)
                        assert track is not None and track.proxy is not None
                        result = track.proxy.model_copy(deep=True)
                if committed:
                    with contextlib.suppress(Exception):
                        _sweep_evicted(ws)
                return result
        finally:
            for item in prepared:
                if item.private_directory is not None:
                    _remove_private(item.private_directory)


def ensure_proxy_manifest(ws: ProjectWorkspace) -> ProxyManifestGeneration:
    result = _ensure(ws, None)
    assert isinstance(result, ProxyManifestGeneration)
    return result


def ensure_legacy_proxy(ws: ProjectWorkspace, track_id: str) -> TrackProxy:
    result = _ensure(ws, track_id)
    assert isinstance(result, TrackProxy)
    return result


def accepted_proxy_chunk_path(
    ws: ProjectWorkspace,
    context_track_id: str,
    chunk_idx: int,
    *,
    expected_hash: str | None,
) -> Path:
    _safe_id(context_track_id)
    bad_idx = not isinstance(chunk_idx, int) or isinstance(chunk_idx, bool) or chunk_idx < 0
    if expected_hash is None or not _HASH.fullmatch(expected_hash) or bad_idx:
        raise _not_found()
    with ws.transaction() as project:
        accepted = _accepted(project)
        matching = [
            a
            for a in accepted
            if a.context_track_id == context_track_id and a.hash == expected_hash
        ]
        if not matching:
            if any(a.context_track_id == context_track_id for a in accepted):
                raise CodedKeyError(
                    "Proxy generation is no longer available", code="proxy_generation_unavailable"
                )
            raise _not_found()
        artifact = matching[0]
        if chunk_idx >= artifact.chunk_count:
            raise _not_found()
        path = artifact_directory(project, context_track_id, expected_hash) / f"{chunk_idx:05d}.mp3"
        try:
            _verify(project, artifact)
        except (CodedValueError, OSError):
            raise _not_found() from None
        return path


def proxy_manifest_payload(
    generation: ProxyManifestGeneration,
    chunk_url: Callable[[str, str, int], str],
    *,
    legacy_urls: dict[str, list[str]] | None = None,
) -> ProxyManifest:
    def descriptor(
        artifact: ProxyPublishedArtifact, urls: list[str] | None = None
    ) -> ProxyDescriptor:
        return {
            "hash": artifact.hash,
            "chunk_sec": artifact.chunk_sec,
            "overlap_ms": artifact.overlap_ms,
            "chunk_count": artifact.chunk_count,
            "duration_sec": artifact.duration_sec,
            "urls": urls
            if urls is not None
            else [
                chunk_url(artifact.context_track_id, artifact.hash, index)
                for index in range(artifact.chunk_count)
            ],
        }

    urls = legacy_urls or {}
    return {
        "revision": generation.revision,
        "project_basis": generation.project_basis.model_dump(mode="json"),
        "tracks": {t: descriptor(a, urls.get(t)) for t, a in generation.tracks.items()},
        "artifacts": {key: descriptor(artifact) for key, artifact in generation.artifacts.items()},
        "occurrences": {
            key: {
                "artifactId": value.artifact_id,
                "outputTrackId": value.output_track_id,
                "bakesMutes": value.bakes_mutes,
            }
            for key, value in generation.occurrences.items()
        },
    }
