"""Storage, verification, cleanup, and payload helpers for published proxy variants."""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.timeline import (
    ProxyManifestGeneration,
    ProxyPublishedArtifact,
    TrackProxy,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import proxy_media
from podcast_mcp.services.media.proxy_results import ProxyDescriptor, ProxyGeometry, ProxyManifest
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError
from podcast_mcp.util.hashing import sha256_file, short_digest
from podcast_mcp.util.project_state import file_revision
from podcast_mcp.util.workspace_paths import resolve_within

_SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_HASH = re.compile(r"(?:[0-9a-f]{16}|[0-9a-f]{64})\Z")
_CHUNK_FILE = re.compile(r"\d{5}\.mp3\Z")
_EVICTED_PREFIX = ".proxy-evicted-"
_SERVICE_REVISION = "proxy-service-v1"
_HEAD_FIELD = {"history_head_id"}


def _digest(payload: object) -> str:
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


def _accepted(project: EpisodeProject) -> list[ProxyPublishedArtifact]:
    return [
        artifact
        for generation in project.render.proxy_manifests
        for artifact in [*generation.tracks.values(), *generation.artifacts.values()]
    ]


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


def _same_manifest_audio(left: ProxyManifestGeneration, right: ProxyManifestGeneration) -> bool:
    return (
        left.project_basis.render_hashes == right.project_basis.render_hashes
        and left.project_basis.clips == right.project_basis.clips
        and left.tracks == right.tracks
        and left.artifacts == right.artifacts
        and left.occurrences == right.occurrences
    )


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
) -> ProxyManifest:
    def descriptor(artifact: ProxyPublishedArtifact) -> ProxyDescriptor:
        return {
            "hash": artifact.hash,
            "chunk_sec": artifact.chunk_sec,
            "overlap_ms": artifact.overlap_ms,
            "chunk_count": artifact.chunk_count,
            "duration_sec": artifact.duration_sec,
            "urls": [
                chunk_url(artifact.context_track_id, artifact.hash, index)
                for index in range(artifact.chunk_count)
            ],
        }

    return {
        "revision": generation.revision,
        "project_basis": generation.project_basis.model_dump(mode="json"),
        "tracks": {t: descriptor(a) for t, a in generation.tracks.items()},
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
