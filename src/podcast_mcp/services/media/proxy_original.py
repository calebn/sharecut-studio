"""The host transport's Original proxy variant: raw recordings, the edit kept (#5713).

The Edited variant (``proxy_variants``) renders each track's FX stem. The Original variant
bypasses processing: the processing chain, the transcript gate and bleed restore are left out,
and the client schedules the same clips from ``project_basis.clips`` over the raw recording.
Chunks share the Edited geometry and encoder and sit on the recording's own clock.

Each artifact is content-addressed by the recording's bytes and the encoder's identity, so
editing the chain or the transcript keeps it and replacing the media moves it. It lives under
``artifacts/proxy-original/<hash>/`` beside a ``descriptor.json`` that is written last, so a
recording moved to another lane, or an undo, reuses it; nothing is recorded in the project file
and nothing goes to object storage.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import tempfile
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from typing_extensions import TypedDict

from podcast_mcp.engines.clip_origin import origin_resolver
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.mono_downmix import track_channels
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import proxy_media
from podcast_mcp.services.media.proxy_results import ProxyDescriptor, ProxyManifest
from podcast_mcp.services.media.proxy_variants import (
    _SAFE_ID,
    _digest,
    _not_found,
    _sync_directory,
    project_basis,
)
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_file import retry_windows_sharing
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.batch_scope import frozen_state, unscoped
from podcast_mcp.util.coded_error import CodedError, CodedKeyError, CodedValueError
from podcast_mcp.util.ffmpeg_policy import ffmpeg_policy
from podcast_mcp.util.fingerprint import FileStamp, file_stamp
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.process import is_in_process_media_tool
from podcast_mcp.util.project_state import render_lock
from podcast_mcp.util.tracks import dialogue_track_ids
from podcast_mcp.util.workspace_paths import (
    raise_if_freed,
    resolve_under_workspace,
    resolve_within,
)

_REVISION = "proxy-original-v1"
_ROOT = "proxy-original"
_DESCRIPTOR = "descriptor.json"
_BUILD_PREFIX = ".proxy-original-build-"
_EVICTED_PREFIX = ".proxy-original-evicted-"
_CONTENT_HASH = re.compile(r"[0-9a-f]{64}\Z")
_CHUNK_FILE = re.compile(r"\d{5}\.mp3\Z")
_DESCRIPTOR_TEMP = re.compile(r"\.descriptor\.json\.[^/]*\.tmp\Z")


class OriginalProxyManifest(ProxyManifest):
    mode: Literal["original"]


class EngineIdentity(TypedDict):
    """The encoder identity that enters every Original hash."""

    binaries: list[str | None]
    ffmpeg_policy: dict[str, Any]


class OriginalDescriptor(TypedDict):
    """``descriptor.json`` of one Original artifact directory."""

    hash: str
    chunk_sec: float
    overlap_ms: int
    chunk_count: int
    duration_sec: float
    chunk_sha256: list[str]
    recording_sha256: str


# sha256 of a recording or binary, keyed by its path and stat stamp: a chunk read must not
# hash a long recording again just to learn whether its hash is still current. The manifest
# build trusts it on POSIX only: Windows reports creation time as ctime, so an overwrite keeping
# size and mtime looks unchanged there. The chunk route trusts it everywhere, because the
# manifest it answers to rehashed the recording, and a miss only asks the client to refetch.
_DIGESTS: dict[tuple[str, FileStamp], str] = {}
_DIGESTS_LIMIT = 256
_DIGESTS_LOCK = threading.Lock()


def _inputs_changed() -> CodedValueError:
    return CodedValueError("Proxy inputs changed; retry", code="proxy_inputs_changed")


def _damaged() -> CodedValueError:
    return CodedValueError("Proxy artifact is incomplete or damaged", code="proxy_artifact_damaged")


def _file_digest(path: Path, *, trust_stamp: bool | None = None) -> str:
    stamp = file_stamp(path)
    key = str(path), stamp
    reuse = host_platform.current().is_posix if trust_stamp is None else trust_stamp
    with _DIGESTS_LOCK:
        cached = _DIGESTS.get(key) if reuse else None
    if cached is not None:
        return cached
    digest = sha256_file(path)
    if file_stamp(path) != stamp:
        raise _inputs_changed()
    if not reuse:
        return digest
    with _DIGESTS_LOCK:
        if len(_DIGESTS) >= _DIGESTS_LIMIT:
            _DIGESTS.clear()
        _DIGESTS[key] = digest
    return digest


def _engine_identity(engine: FFmpegEngine, *, trust_stamp: bool | None = None) -> EngineIdentity:
    """The binary and policy identity, read as ``SourceProxyInputs`` reads it."""
    binaries: list[str | None] = []
    for command in (engine.ffmpeg, engine.ffprobe):
        if is_in_process_media_tool(command):
            binaries.append(command)
            continue
        try:
            binaries.append(
                _file_digest(
                    Path(shutil.which(command) or command).absolute().resolve(),
                    trust_stamp=trust_stamp,
                )
            )
        except FileNotFoundError:
            binaries.append(None)
    return {"binaries": binaries, "ffmpeg_policy": ffmpeg_policy()}


def _proxy_hash(identity: EngineIdentity, recording: Path, sha256: str) -> str:
    """:func:`original_proxy_hash` of the file *recording*."""
    return original_proxy_hash(identity, sha256, track_channels(recording)[1])


def original_proxy_hash(identity: EngineIdentity, recording_sha256: str, shape: str = "") -> str:
    """The 64-hex address of one recording's raw chunks; no chain, gate or edit enters it.

    *shape* is what brings its channels together, for a recording that needs it.
    """
    return _digest(
        {
            "revision": _REVISION,
            "binaries": identity["binaries"],
            "ffmpeg_policy": identity["ffmpeg_policy"],
            "decode": "pcm_s16le",
            "codec": "mp3",
            "bitrate_kbps": proxy_media.PROXY_BITRATE_KBPS,
            "max_channels": 2,
            "chunk_sec": proxy_media.CHUNK_SEC,
            "overlap_ms": proxy_media.OVERLAP_MS,
            "recording": recording_sha256,
            **({"channels": shape} if shape else {}),
        }
    )


def _select(project: EpisodeProject) -> tuple[tuple[str, ...], dict[str, tuple[str, str]]]:
    """Track lanes (dialogue tracks with media, contexts of primary clips) and other recordings.

    As the Edited selection, except that a bleed-restored clip is placed like any other clip:
    with restore bypassed it plays its recording raw, on its context lane or bound to the
    other source it reads.
    """
    origin = origin_resolver(project)
    tracks = {
        k: None for k in dialogue_track_ids(project) if (t := project.track_by_id(k)) and t.media
    }
    recordings: dict[str, tuple[str, str]] = {}
    plays_primary: dict[tuple[str, str], bool] = {}
    for clip in project.clips:
        context = origin(clip)
        if clip.source_id is not None:
            key = context, clip.source_id
            if key not in plays_primary:
                plays_primary[key] = None in project.equivalent_source_ids(*key)
            if not plays_primary[key]:
                recordings[clip.id] = key
                continue
        tracks[context] = None
    return tuple(tracks), recordings


def _recording_path(project: EpisodeProject, track_id: str, source_id: str | None) -> Path:
    if source_id is None:
        track = project.track_by_id(track_id)
        if track is None:
            raise CodedKeyError("Track is not available", code="track_not_found")
        if track.media is None:
            raise CodedValueError(
                "Proxy track has no media. Add media to that track first.",
                code="track_has_no_media",
            )
        stored = track.media.path
    else:
        source = project.source_by_id(source_id)
        if source is None:
            raise CodedValueError(
                f"Source {source_id!r} is not in sources[]. Refresh the project or re-add the recording.",
                code="clip_source_missing",
            )
        stored = source.path
    try:
        path = resolve_under_workspace(project, stored)
    except ValueError:
        raise CodedValueError(
            "Recording is outside the workspace", code="invalid_arguments"
        ) from None
    raise_if_freed(project, path, f"track {track_id!r}")
    return path


@dataclass(frozen=True)
class _Want:
    """One recording read on one context lane, and the address its chunks should have."""

    track_id: str
    path: Path
    recording_sha256: str
    hash: str


@dataclass(frozen=True)
class OriginalArtifact:
    hash: str
    chunk_sec: float
    overlap_ms: int
    chunk_count: int
    duration_sec: float
    chunk_sha256: tuple[str, ...]
    recording_sha256: str

    def payload(self) -> OriginalDescriptor:
        return {
            "hash": self.hash,
            "chunk_sec": self.chunk_sec,
            "overlap_ms": self.overlap_ms,
            "chunk_count": self.chunk_count,
            "duration_sec": self.duration_sec,
            "chunk_sha256": list(self.chunk_sha256),
            "recording_sha256": self.recording_sha256,
        }


def _original_root(project: EpisodeProject) -> Path:
    try:
        artifacts = resolve_within(project.workspace_path(), str(project.artifacts_dir()))
        root = resolve_within(artifacts, _ROOT)
    except ValueError:
        raise _not_found() from None
    if (artifacts / _ROOT).is_symlink():
        raise _not_found()
    return root


def original_directory(project: EpisodeProject, hash_: str) -> Path:
    """``artifacts/proxy-original/<hash>``, refusing unsafe names and symlinks."""
    if not _CONTENT_HASH.fullmatch(hash_):
        raise _not_found()
    root = _original_root(project)
    try:
        directory = resolve_within(root, hash_)
    except ValueError:
        raise _not_found() from None
    if (root / hash_).is_symlink():
        raise _not_found()
    return directory


def _load(directory: Path, hash_: str) -> OriginalArtifact | None:
    """The descriptor of a complete directory, or None when it is missing or does not fit."""
    try:
        descriptor = directory / _DESCRIPTOR
        if directory.is_symlink() or descriptor.is_symlink() or not descriptor.is_file():
            return None
        raw = json.loads(descriptor.read_text(encoding="utf-8"))
        names = sorted(entry.name for entry in directory.iterdir())
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    count = raw.get("chunk_count")
    duration = raw.get("duration_sec")
    digests = raw.get("chunk_sha256")
    recording = raw.get("recording_sha256")
    if (
        raw.get("hash") != hash_
        or raw.get("chunk_sec") != proxy_media.CHUNK_SEC
        or raw.get("overlap_ms") != proxy_media.OVERLAP_MS
        or not isinstance(count, int)
        or isinstance(count, bool)
        or not isinstance(duration, (int, float))
        or isinstance(duration, bool)
        or not math.isfinite(duration)
        or duration <= 0
        or count != proxy_media.chunk_count_for(duration)
        or not isinstance(digests, list)
        or len(digests) != count
        or not all(isinstance(d, str) and _CONTENT_HASH.fullmatch(d) for d in digests)
        or not isinstance(recording, str)
        or not _CONTENT_HASH.fullmatch(recording)
        or names != sorted([_DESCRIPTOR, *(f"{i:05d}.mp3" for i in range(count))])
    ):
        return None
    return OriginalArtifact(
        hash_,
        proxy_media.CHUNK_SEC,
        proxy_media.OVERLAP_MS,
        count,
        float(duration),
        tuple(digests),
        recording,
    )


def _chunk_intact(chunk: Path, expected: str) -> bool:
    try:
        return (
            not chunk.is_symlink()
            and chunk.is_file()
            and chunk.stat().st_size > 0
            and sha256_file(chunk) == expected
        )
    except OSError:
        return False


def _holds_only_artifact_files(directory: Path) -> bool:
    return all(
        entry.is_file()
        and not entry.is_symlink()
        and (
            _CHUNK_FILE.fullmatch(entry.name)
            or entry.name == _DESCRIPTOR
            or _DESCRIPTOR_TEMP.fullmatch(entry.name)
        )
        for entry in directory.iterdir()
    )


def _discard(directory: Path) -> None:
    """Rename a directory aside, then remove it if it holds only artifact files."""
    try:
        if directory.is_symlink() or not directory.is_dir():
            return
        if not directory.name.startswith((_BUILD_PREFIX, _EVICTED_PREFIX)):
            # A unique name: an earlier eviction left behind must not keep this one in place.
            private = directory.parent / f"{_EVICTED_PREFIX}{directory.name}-{uuid.uuid4().hex}"
            os.rename(directory, private)
            directory = private
        if not _holds_only_artifact_files(directory):
            return
        for entry in list(directory.iterdir()):
            entry.unlink()
        directory.rmdir()
    except OSError:
        return


def _decode(engine: FFmpegEngine, recording: Path, wav: Path) -> None:
    """PCM of the recording's first audio stream, as the Edited render reads its source."""
    _, channels = track_channels(recording)
    shape = ["-af", channels] if channels else []
    engine.export_audio(recording, wav, codec="pcm_s16le", extra_args=["-map", "0:a:0", *shape])


def _encode(engine: FFmpegEngine, wav: Path, directory: Path) -> tuple[float, list[str]]:
    info = engine.probe(wav)
    duration = info.require_duration_sec()
    digests = []
    for index in range(proxy_media.chunk_count_for(duration)):
        output = directory / f"{index:05d}.mp3"
        proxy_media.encode_indexed_chunk(
            engine,
            wav,
            output,
            index,
            duration,
            channels=info.channels,
        )
        if output.stat().st_size <= 0:
            raise _damaged()
        digests.append(sha256_file(output))
    return duration, digests


def _build(
    project: EpisodeProject, engine: FFmpegEngine, want: _Want, temporary: Path
) -> OriginalArtifact:
    destination = original_directory(project, want.hash)
    destination.parent.mkdir(parents=True, exist_ok=True)
    original_directory(project, want.hash)
    private = Path(tempfile.mkdtemp(prefix=_BUILD_PREFIX, dir=destination.parent))
    try:
        stamp = file_stamp(want.path)
        if _file_digest(want.path) != want.recording_sha256:
            raise _inputs_changed()
        wav = temporary / f"{want.hash}.wav"
        _decode(engine, want.path, wav)
        duration, digests = _encode(engine, wav, private)
        wav.unlink()
        if file_stamp(want.path) != stamp:
            raise _inputs_changed()
        artifact = OriginalArtifact(
            want.hash,
            proxy_media.CHUNK_SEC,
            proxy_media.OVERLAP_MS,
            len(digests),
            duration,
            tuple(digests),
            want.recording_sha256,
        )
        # Written last: a directory without its descriptor is never served.
        write_json_atomic(private / _DESCRIPTOR, dict(artifact.payload()), compact=True)
        _sync_directory(private)
        try:
            retry_windows_sharing(lambda: os.rename(private, destination))
        except OSError:
            if _load(destination, want.hash) != artifact:
                raise
        _sync_directory(destination.parent)
        return artifact
    finally:
        _discard(private)


def _ensure_artifact(
    project: EpisodeProject, engine: FFmpegEngine, want: _Want, temporary: Path
) -> OriginalArtifact:
    directory = original_directory(project, want.hash)
    if directory.exists():
        artifact = _load(directory, want.hash)
        if (
            artifact is not None
            and artifact.recording_sha256 == want.recording_sha256
            and all(
                _chunk_intact(directory / f"{i:05d}.mp3", digest)
                for i, digest in enumerate(artifact.chunk_sha256)
            )
        ):
            return artifact
        _discard(directory)
        if directory.exists():
            raise _damaged()
    return _build(project, engine, want, temporary)


@dataclass(frozen=True)
class _Plan:
    tracks: dict[str, _Want]
    recordings: dict[str, _Want]


def _plan(project: EpisodeProject, identity: EngineIdentity) -> _Plan:
    track_ids, recordings = _select(project)

    def want(track_id: str, source_id: str | None) -> _Want:
        if not _SAFE_ID.fullmatch(track_id):
            raise _not_found()
        path = _recording_path(project, track_id, source_id)
        digest = _file_digest(path)
        return _Want(track_id, path, digest, _proxy_hash(identity, path, digest))

    by_key: dict[tuple[str, str], _Want] = {}
    for key in recordings.values():
        if key not in by_key:
            by_key[key] = want(*key)
    return _Plan(
        tracks={tid: want(tid, None) for tid in track_ids},
        recordings={clip_id: by_key[key] for clip_id, key in recordings.items()},
    )


def _sweep(project: EpisodeProject, keep: set[str]) -> None:
    """Remove every original directory this manifest does not use, and leftover builds."""
    try:
        root = _original_root(project)
        candidates = sorted(root.iterdir()) if root.is_dir() else []
    except (OSError, CodedError):
        return
    for candidate in candidates:
        try:
            if candidate.is_symlink() or not candidate.is_dir():
                continue
            stale = _CONTENT_HASH.fullmatch(candidate.name) and candidate.name not in keep
            if stale or candidate.name.startswith((_BUILD_PREFIX, _EVICTED_PREFIX)):
                _discard(candidate)
        except OSError:
            continue


def original_proxy_manifest(
    ws: ProjectWorkspace, chunk_url: Callable[[str, str, int], str]
) -> OriginalProxyManifest:
    """Build or reuse the Original chunks and return the manifest, Edited's shape plus ``mode``."""
    defaults = ws.effective_config()
    engine = FFmpegEngine()
    with render_lock(ws.project):
        with ws.transaction() as current:
            snapshot = current.model_copy(deep=True)
            with unscoped(), frozen_state(fresh=True):
                basis = project_basis(snapshot, defaults)
        plan = _plan(snapshot, _engine_identity(engine))
        built: dict[str, OriginalArtifact] = {}
        with tempfile.TemporaryDirectory(prefix="proxy-original-wav-") as temporary:
            for want in [*plan.tracks.values(), *plan.recordings.values()]:
                if want.hash not in built:
                    built[want.hash] = _ensure_artifact(snapshot, engine, want, Path(temporary))
        _sweep(snapshot, set(built))

    def descriptor(artifact: OriginalArtifact, track_id: str) -> ProxyDescriptor:
        return {
            "hash": artifact.hash,
            "chunk_sec": artifact.chunk_sec,
            "overlap_ms": artifact.overlap_ms,
            "chunk_count": artifact.chunk_count,
            "duration_sec": artifact.duration_sec,
            "urls": [chunk_url(track_id, artifact.hash, i) for i in range(artifact.chunk_count)],
        }

    identity = {
        "mode": "original",
        "project_basis": basis.model_dump(mode="json", exclude={"history_head_id"}),
        "tracks": {tid: want.hash for tid, want in plan.tracks.items()},
        "occurrences": {cid: [w.track_id, w.hash] for cid, w in plan.recordings.items()},
    }
    return {
        "mode": "original",
        "revision": _digest(identity),
        "project_basis": basis.model_dump(mode="json"),
        "tracks": {tid: descriptor(built[want.hash], tid) for tid, want in plan.tracks.items()},
        "artifacts": {
            w.hash: descriptor(built[w.hash], w.track_id) for w in plan.recordings.values()
        },
        "occurrences": {
            cid: {"artifactId": w.hash, "outputTrackId": w.track_id, "bakesMutes": False}
            for cid, w in plan.recordings.items()
        },
    }


def _current_hashes(project: EpisodeProject, engine: FFmpegEngine, track_id: str) -> set[str]:
    """Every Original hash ``track_id`` reads now: its own media and the recordings on its lane."""
    _, recordings = _select(project)
    keys = [(track_id, None), *{key for key in recordings.values() if key[0] == track_id}]
    try:
        identity = _engine_identity(engine, trust_stamp=True)
    except (CodedError, OSError):
        return set()
    hashes = set()
    for tid, source_id in keys:
        try:
            path = _recording_path(project, tid, source_id)
            digest = _file_digest(path, trust_stamp=True)
            hashes.add(_proxy_hash(identity, path, digest))
        except (CodedError, OSError):
            continue
    return hashes


def original_proxy_chunk_path(
    ws: ProjectWorkspace, track_id: str, proxy_hash: str, chunk_idx: int
) -> Path:
    """One verified Original chunk of a hash ``track_id`` currently reads."""
    bad_idx = not isinstance(chunk_idx, int) or isinstance(chunk_idx, bool) or chunk_idx < 0
    if not _SAFE_ID.fullmatch(track_id) or not _CONTENT_HASH.fullmatch(proxy_hash) or bad_idx:
        raise _not_found()
    with ws.transaction() as current:
        if current.track_by_id(track_id) is None:
            raise _not_found()
        snapshot = current.model_copy(deep=True)
    # A hash the track no longer reads, or whose chunks were swept or damaged, is a
    # generation the client must refetch the manifest for; the manifest rebuilds it.
    unavailable = CodedKeyError(
        "Proxy generation is no longer available", code="proxy_generation_unavailable"
    )
    if proxy_hash not in _current_hashes(snapshot, FFmpegEngine(), track_id):
        raise unavailable
    directory = original_directory(snapshot, proxy_hash)
    artifact = _load(directory, proxy_hash)
    if artifact is None:
        raise unavailable
    if chunk_idx >= artifact.chunk_count:
        raise _not_found()
    chunk = directory / f"{chunk_idx:05d}.mp3"
    if not _chunk_intact(chunk, artifact.chunk_sha256[chunk_idx]):
        raise unavailable
    return chunk
