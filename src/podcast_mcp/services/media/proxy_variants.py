from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.clip_origin import origin_resolver
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.play_audit import proxy_render_hash
from podcast_mcp.engines.proxy_artifact_hash import recording_bindings, track_artifact_hash
from podcast_mcp.engines.source_proxy_audio import (
    MediaDigests,
    SourceProxyInputs,
    SourceProxySelection,
    capture_source_proxy_inputs,
    render_source_proxy_inputs,
    validate_source_proxy_inputs,
)
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.proxy_basis import ProxyClipBasis, ProxyProjectBasis
from podcast_mcp.models.timeline import (
    Clip,
    ProxyManifestGeneration,
    ProxyOccurrenceBinding,
    ProxyPublishedArtifact,
    TrackProxy,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import proxy_media
from podcast_mcp.services.media.proxy_variants_store import _EVICTED_PREFIX as _EVICTED_PREFIX
from podcast_mcp.services.media.proxy_variants_store import (
    _HEAD_FIELD,
    _SERVICE_REVISION,
    _accepted,
    _content_hash,
    _damaged,
    _EncodedChunks,
    _geometry,
    _legacy_descriptor,
    _measure,
    _remove_private,
    _safe_id,
    _same_manifest_audio,
    _share_accepted_chunks,
    _sweep_evicted,
    _verify,
)
from podcast_mcp.services.media.proxy_variants_store import _SAFE_ID as _SAFE_ID
from podcast_mcp.services.media.proxy_variants_store import _digest as _digest
from podcast_mcp.services.media.proxy_variants_store import _not_found as _not_found
from podcast_mcp.services.media.proxy_variants_store import _proxy_root as _proxy_root
from podcast_mcp.services.media.proxy_variants_store import (
    accepted_proxy_chunk_path as accepted_proxy_chunk_path,
)
from podcast_mcp.services.media.proxy_variants_store import artifact_directory as artifact_directory
from podcast_mcp.services.media.proxy_variants_store import (
    proxy_manifest_payload as proxy_manifest_payload,
)
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_directory import rename_noreplace
from podcast_mcp.util.atomic_file import fsync_file, retry_windows_sharing
from podcast_mcp.util.atomic_json import copy_file_atomic
from podcast_mcp.util.batch_scope import frozen, frozen_state, unscoped
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError
from podcast_mcp.util.hashing import sha256_file, short_digest
from podcast_mcp.util.project_state import render_lock
from podcast_mcp.util.tracks import dialogue_track_ids


def proxy_render_hashes(
    project: EpisodeProject,
    defaults: EffectiveConfig,
    *,
    origin: Callable[[Clip], str] | None = None,
    selection: ManifestSelection | None = None,
) -> Mapping[str, str]:
    """Per-track render hashes matching :attr:`ProxyProjectBasis.render_hashes` without building clips."""
    with frozen_state():
        resolved_origin = origin if origin is not None else origin_resolver(project)
        resolved_selection = (
            selection if selection is not None else select_manifest(project, origin=resolved_origin)
        )
        restored = set(resolved_selection.restored)
        restored_by_track: dict[str, list[str]] = {}
        if restored:
            restored_by = {
                clip.id: resolved_origin(clip) for clip in project.clips if clip.id in restored
            }
            for cid, context in restored_by.items():
                restored_by_track.setdefault(context, []).append(cid)
        legacy = set(resolved_selection.legacy)
        recordings = resolved_selection.recordings
        return {
            tid: short_digest(
                json.dumps(
                    [
                        proxy_render_hash(project, tid, defaults=defaults),
                        track_artifact_hash(project, tid, defaults=defaults),
                        tid in legacy,
                        recording_bindings(recordings, tid),
                        sorted(restored_by_track.get(tid, ())),
                    ]
                )
            )
            for tid in resolved_selection.track_ids
        }


def project_basis(project: EpisodeProject, defaults: EffectiveConfig) -> ProxyProjectBasis:
    """The project state a manifest's artifacts are built from.

    ``render_hashes`` holds, per track a manifest's artifacts read, a digest of
    ``proxy_render_hash`` (a legacy artifact's own input), ``track_artifact_hash`` (clip media,
    gate fill and restore state, no layout) and the part of ``select_manifest`` that names the
    track as an artifact's context (a legacy artifact, the recordings and restored clips that
    read it). File contents and binaries are left to the artifacts' own input hashes.
    """
    with frozen_state():
        raw_origin = origin_resolver(project)
        origins: dict[int, str] = {}

        def origin(clip: Clip) -> str:
            key = id(clip)
            resolved = origins.get(key)
            if resolved is None:
                resolved = raw_origin(clip)
                origins[key] = resolved
            return resolved

        selection = select_manifest(project, origin=origin)
        render_hashes = dict(
            proxy_render_hashes(project, defaults, origin=origin, selection=selection)
        )
        clips = {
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
        }
        head_id = project.history.head_id()
        if isinstance(head_id, str) and len(head_id) >= 1:
            return ProxyProjectBasis.model_construct(
                history_head_id=head_id,
                render_hashes=render_hashes,
                clips=clips,
            )
        return ProxyProjectBasis(
            history_head_id=head_id,
            render_hashes=render_hashes,
            clips=clips,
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
        if not clip.auto_reduction or (clip.bleed_restore and clip.bleed_restore.regions):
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
    digests: MediaDigests | None = None,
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
        digests=digests,
    )
    return ManifestInputs(
        legacy=captured.legacy,
        occurrences=captured.occurrences,
        recordings=captured.recordings,
        clip_keys=dict(selection.recordings),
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
        "max_channels": 2,
        "chunk_sec": proxy_media.CHUNK_SEC,
        "overlap_ms": proxy_media.OVERLAP_MS,
    }
    if inputs.selector == "legacy":
        policy["legacy"] = proxy_render_hash(project, inputs.context_track_id, defaults=defaults)
    else:
        policy["source"] = inputs.input_hash
    return _digest(policy)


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
                        private = self.private_directory
                        retry_windows_sharing(lambda: os.rename(private, destination))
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
            fsync_file(destination / f"{index:05d}.mp3")
        workspace = project.workspace_path().resolve()
        for directory in (destination, *destination.parents):
            _sync_directory(directory)
            if directory == workspace:
                break


def _reuse_prepared_artifact(
    project: EpisodeProject,
    inputs: SourceProxyInputs,
    input_hash: str,
    accepted: list[ProxyPublishedArtifact],
    *,
    legacy: bool,
    defaults: EffectiveConfig,
) -> _PreparedArtifact | None:
    for artifact in accepted:
        if (
            artifact.context_track_id == inputs.context_track_id
            and artifact.input_hash == input_hash
        ):
            _verify(project, artifact)
            return _PreparedArtifact(inputs, artifact.model_copy(deep=True))
    track = project.track_by_id(inputs.context_track_id)
    current = track.proxy if legacy and track is not None else None
    if current is None:
        return None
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
    if not bootstrap and len(current.hash) != 64:
        return None
    try:
        digests = _measure(
            artifact_directory(project, inputs.context_track_id, current.hash), current
        )
    except CodedValueError:
        if bootstrap or exact is not None:
            raise
        digests = []
    if bootstrap or (digests and _content_hash(input_hash, current, digests) == current.hash):
        return _PreparedArtifact(
            inputs,
            ProxyPublishedArtifact(
                **current.model_dump(),
                context_track_id=inputs.context_track_id,
                input_hash=input_hash,
                chunk_sha256=digests,
            ),
        )
    return None


def _encode_fresh_artifact(
    project: EpisodeProject,
    inputs: SourceProxyInputs,
    input_hash: str,
    accepted: list[ProxyPublishedArtifact],
    engine: FFmpegEngine,
    temporary: Path,
    *,
    defaults: EffectiveConfig,
    encodes: dict[str, _EncodedChunks] | None,
) -> _PreparedArtifact:
    wav = temporary / "render.wav"
    render_source_proxy_inputs(project, inputs, wav, engine=engine, defaults=defaults)
    info = engine.probe(wav)
    duration = info.require_duration_sec()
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
                proxy_media.encode_indexed_chunk(
                    engine, wav, output, index, duration, channels=info.channels
                )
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
    reused = _reuse_prepared_artifact(
        project, inputs, input_hash, accepted, legacy=legacy, defaults=defaults
    )
    if reused is not None:
        return reused
    return _encode_fresh_artifact(
        project,
        inputs,
        input_hash,
        accepted,
        engine,
        temporary,
        defaults=defaults,
        encodes=encodes,
    )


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


@dataclass(frozen=True)
class _PreparedManifest:
    basis: ProxyProjectBasis
    all_inputs: list[SourceProxyInputs]
    prepared: list[_PreparedArtifact]
    tracks: dict[str, ProxyPublishedArtifact]
    new_generation: ProxyManifestGeneration


def _capture_manifest_snapshot(
    ws: ProjectWorkspace,
    engine: FFmpegEngine,
    defaults: EffectiveConfig,
    track_id: str | None,
    digests: MediaDigests | None = None,
) -> tuple[EpisodeProject, ProxyProjectBasis, ManifestInputs]:
    with ws.transaction() as current:
        snapshot = current.model_copy(deep=True)
        with unscoped(), frozen_state(fresh=True):
            basis = project_basis(snapshot, defaults)
        ids = dialogue_track_ids(snapshot) if track_id is None else [track_id]
        for tid in ids:
            _safe_id(tid)
            if snapshot.track_by_id(tid) is None:
                raise CodedKeyError("Track is not available", code="track_not_found")
    # Outside the lock, for an edit would wait while all audio is read: the commit checks the
    # inputs against the project as it is then.
    sealed = capture_manifest_inputs(snapshot, engine, defaults, track_id, digests)
    return snapshot, basis, sealed


def _build_manifest_generation(
    snapshot: EpisodeProject,
    sealed: ManifestInputs,
    basis: ProxyProjectBasis,
    engine: FFmpegEngine,
    temporary: Path,
    prepared: list[_PreparedArtifact],
    *,
    defaults: EffectiveConfig,
    encodes: dict[Path, dict[str, _EncodedChunks]],
) -> tuple[dict[str, ProxyPublishedArtifact], ProxyManifestGeneration]:
    tracks: dict[str, ProxyPublishedArtifact] = {}
    artifacts: dict[str, ProxyPublishedArtifact] = {}
    occurrences: dict[str, ProxyOccurrenceBinding] = {}
    for tid, inputs in sealed.legacy.items():
        item = _prepare(
            snapshot,
            inputs,
            engine,
            temporary,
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
                if p.inputs.selector == "occurrence" and p.artifact.input_hash == input_hash
            ),
            None,
        )
        if candidate is None:
            candidate = _prepare(
                snapshot,
                inputs,
                engine,
                temporary,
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
    prepared_recordings: dict[tuple[str, str], ProxyPublishedArtifact] = {}
    for key, inputs in sealed.recordings.items():
        item = _prepare(
            snapshot,
            inputs,
            engine,
            temporary,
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
    return tracks, new_generation


def _commit_manifest_generation(
    ws: ProjectWorkspace,
    engine: FFmpegEngine,
    defaults: EffectiveConfig,
    track_id: str | None,
    manifest: _PreparedManifest,
    digests: MediaDigests,
) -> tuple[ProxyManifestGeneration | TrackProxy, bool]:
    with ws.transaction() as current:
        with unscoped(), frozen_state(fresh=True):
            current_basis = project_basis(current, defaults)
        if current_basis.model_dump(exclude=_HEAD_FIELD) != manifest.basis.model_dump(
            exclude=_HEAD_FIELD
        ):
            raise CodedValueError("Proxy inputs changed; retry", code="proxy_inputs_changed")
        validate_source_proxy_inputs(
            current, manifest.all_inputs, engine, defaults=defaults, digests=digests
        )
        for item in manifest.prepared:
            item.publish(current)
        before = current.model_dump(mode="json")
        for tid, artifact in manifest.tracks.items():
            track = current.track_by_id(tid)
            assert track is not None
            track.proxy = _legacy_descriptor(artifact, track.proxy)
        if track_id is None:
            generations = current.render.proxy_manifests
            generation = next(
                (
                    prior
                    for prior in generations
                    if _same_manifest_audio(prior, manifest.new_generation)
                ),
                manifest.new_generation.model_copy(update={"project_basis": current_basis}),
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
    return result, committed


def _ensure(ws: ProjectWorkspace, track_id: str | None) -> ProxyManifestGeneration | TrackProxy:
    with render_lock(ws.project):
        engine = FFmpegEngine()
        defaults = ws.effective_config()
        prepared: list[_PreparedArtifact] = []
        try:
            digests = MediaDigests()
            snapshot, basis, sealed = _capture_manifest_snapshot(
                ws, engine, defaults, track_id, digests
            )
            all_inputs = sealed.all()
            source_counts = Counter(inputs.source for inputs in all_inputs)
            encodes: dict[Path, dict[str, _EncodedChunks]] = {
                source: {} for source, count in source_counts.items() if count > 1
            }
            with tempfile.TemporaryDirectory(prefix="proxy-wav-") as temporary:
                tracks, new_generation = _build_manifest_generation(
                    snapshot,
                    sealed,
                    basis,
                    engine,
                    Path(temporary),
                    prepared,
                    defaults=defaults,
                    encodes=encodes,
                )
                result, committed = _commit_manifest_generation(
                    ws,
                    engine,
                    defaults,
                    track_id,
                    _PreparedManifest(
                        basis=basis,
                        all_inputs=all_inputs,
                        prepared=prepared,
                        tracks=tracks,
                        new_generation=new_generation,
                    ),
                    digests,
                )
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
