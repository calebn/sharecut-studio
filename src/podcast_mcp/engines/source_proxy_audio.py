from __future__ import annotations

import json
import math
import shutil
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.audio import (
    At,
    MuteEnvelope,
    SourceAudio,
    SourceMuteEnvelope,
)
from podcast_mcp.engines.bleed_restore import (
    RESTORE_RENDER_REV,
    active_restore_regions,
)
from podcast_mcp.engines.clip_origin import origin_track_id_for_clip
from podcast_mcp.engines.clip_sources import gate_fill_paths, resolve_clip_audio_path
from podcast_mcp.engines.debleed_pipeline import (
    current_debleed_path,
    debleed_payload,
    resolve_effective_source_path,
)
from podcast_mcp.engines.effect_filters import MODEL_DIGEST, require_rnnoise_model
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.mono_downmix import track_channels
from podcast_mcp.engines.mute_regions import (
    IgnoredWordRegions,
    mute_spans_for_source_window,
)
from podcast_mcp.engines.room_tone_layout import _room_tone_under_mutes
from podcast_mcp.engines.timeline_render import SourceChainProcessing, render_source_with_chain
from podcast_mcp.models import Clip, EpisodeProject, ProcessingChain, ProcessingEffect, Track
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.ffmpeg_policy import ffmpeg_policy
from podcast_mcp.util.fingerprint import FileStamp, file_stamp
from podcast_mcp.util.hashing import sha256_file, short_digest
from podcast_mcp.util.host_platform import current as current_host_platform
from podcast_mcp.util.process import is_in_process_media_tool
from podcast_mcp.util.project_state import (
    FileRevision,
    file_revision,
    project_state_lock,
    render_lock,
    snapshot_project,
)
from podcast_mcp.util.workspace_paths import resolve_under_workspace

# ``document_sync.last_command`` is written by every web command.
_NON_AUDIBLE_SECTIONS = ("review", "history", "document_sync", "setup")


def _audible_state(project_json: str) -> dict[str, Any]:
    state = json.loads(project_json)
    for section in _NON_AUDIBLE_SECTIONS:
        state.pop(section, None)
    return state


class MediaDigests:
    """The SHA-256 of each file, read once while its stamp stays as it is.

    Windows can report the creation time as the change time, so a file is read each time there.
    """

    def __init__(self) -> None:
        self._reuse = current_host_platform().is_posix
        self._known: dict[tuple[Path, FileStamp], str] = {}

    def __call__(self, path: Path) -> str:
        if not self._reuse:
            return sha256_file(path)
        key = path, file_stamp(path)
        if key not in self._known:
            digest = sha256_file(path)
            if file_stamp(path) != key[1]:
                raise _inputs_changed()
            self._known[key] = digest
        return self._known[key]


class _ProjectReads:
    """One look at the project for many inputs: a long episode takes a second each time.

    Whoever shares it holds ``project_state_lock``, so *project* stays as it was read.
    """

    def __init__(self, project: EpisodeProject) -> None:
        self._project = project
        self._now: dict[str, Any] | None = None
        self._audible: dict[str, bool] = {}
        self._snapshots: dict[str, EpisodeProject] = {}

    def sounds_like(self, project_json: str) -> bool:
        if project_json not in self._audible:
            if self._now is None:
                self._now = _audible_state(self._project.model_dump_json())
            self._audible[project_json] = self._now == _audible_state(project_json)
        return self._audible[project_json]

    def snapshot(self, project_json: str) -> EpisodeProject:
        """What the inputs were taken from. It is shared: read it only."""
        if project_json not in self._snapshots:
            self._snapshots[project_json] = EpisodeProject.model_validate_json(
                project_json, by_name=True
            )
        return self._snapshots[project_json]


@dataclass(frozen=True)
class _Dependencies:
    project_json: str
    media: tuple[tuple[Path, FileRevision | None, str | None], ...]
    gate_context: tuple[str, str] | None
    bindings: tuple[tuple[Path, Path], ...]

    @classmethod
    def capture(
        cls,
        project: EpisodeProject,
        paths: tuple[Path, ...],
        context_track_id: str,
        bindings: tuple[tuple[Path, Path], ...],
        *,
        defaults: EffectiveConfig,
        project_json: str,
        digests: MediaDigests,
    ) -> _Dependencies:
        _ = defaults
        track = project.track_by_id(context_track_id)
        gate_context = None
        if track is not None and (track.debleed is not None or track.debleed_disabled):
            payload = debleed_payload(project, track)
            debleed_p = current_debleed_path(project, track)
            if debleed_p is not None:
                paths += (debleed_p.resolve(),)
            gate_context = context_track_id, json.dumps(payload, sort_keys=True)
        media = []
        for path in sorted(set(paths)):
            try:
                revision, digest = file_revision(path), digests(path)
            except FileNotFoundError:
                revision, digest = None, None
            media.append((path, revision, digest))
        return cls(
            project_json,
            tuple(media),
            gate_context,
            bindings,
        )

    def validate(
        self,
        project: EpisodeProject,
        *,
        defaults: EffectiveConfig,
        read_digest: Callable[[Path], str] | None = None,
        reads: _ProjectReads | None = None,
    ) -> None:
        _ = defaults
        digest_file = read_digest or sha256_file
        with project_state_lock(project):
            if not (reads or _ProjectReads(project)).sounds_like(self.project_json):
                raise _inputs_changed()
            if any(logical.resolve() != sealed for logical, sealed in self.bindings):
                raise _inputs_changed()
            if self.gate_context is not None:
                track_id, payload = self.gate_context
                track = project.track_by_id(track_id)
                cur = debleed_payload(project, track) if track is not None else {}
                if json.dumps(cur, sort_keys=True) != payload:
                    raise _inputs_changed()
            for path, revision, digest in self.media:
                try:
                    changed = file_revision(path) != revision or digest_file(path) != digest
                except FileNotFoundError:
                    changed = revision is not None or digest is not None
                if changed:
                    raise _inputs_changed()


def _inputs_changed() -> CodedValueError:
    return CodedValueError(
        "Source proxy inputs changed while rendering", code="bleed_restore_inputs_changed"
    )


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _seal_restore_payload(
    clip: Clip,
    regions: tuple[tuple[float, float], ...],
    ordinary: tuple[MuteEnvelope, ...],
    room: tuple[At, ...],
    content: Callable[[Path | None], str | None],
) -> dict[str, Any]:
    return {
        "anchors": [(r.start_s, r.end_s) for r in clip.bleed_restore.regions]
        if clip.bleed_restore
        else [],
        "active": regions,
        "membership": (clip.source_start, clip.source_end) if regions else None,
        "ordinary": [asdict(e) for e in ordinary],
        "automatic": [],
        "room": [
            {
                "source_id": tile.audio.source_id,
                "sha256": content(tile.audio.path),
                "start": tile.start_sec,
                "source_start": tile.audio.src_start,
                "source_end": tile.audio.src_end,
                "fade_in": tile.audio.fade_in_sec,
                "fade_out": tile.audio.fade_out_sec,
            }
            for tile in room
            if isinstance(tile.audio, SourceAudio)
        ],
    }


@dataclass(frozen=True)
class _SealTracks:
    clip: Clip | None
    context: Track
    destination: Track
    has_restore: bool
    bypassed_auto_reduction: bool
    affected: bool


@dataclass(frozen=True)
class _CollectedMedia:
    source: Path
    primary: Path | None
    fill: Path | None
    recording_id: str | None
    regions: tuple[tuple[float, float], ...]
    room: tuple[At, ...]
    ordinary: tuple[MuteEnvelope, ...]
    paths: tuple[Path, ...]
    bindings: tuple[tuple[Path, Path], ...]


@dataclass(frozen=True)
class _ChainAndBinaries:
    recipe: str
    semantic_chain: ProcessingChain | None
    models: list[tuple[ProcessingEffect, Path]]
    bundled_tools: list[str]
    binary_bindings: list[tuple[Path, Path]]
    paths: tuple[Path, ...]
    bindings: tuple[tuple[Path, Path], ...]


def _resolve_seal_tracks(
    snapshot: EpisodeProject,
    *,
    track_id: str | None,
    clip_id: str | None,
) -> _SealTracks:
    clip = next((c for c in snapshot.clips if c.id == clip_id), None)
    if clip_id is not None and clip is None:
        raise CodedValueError(
            f"clip {clip_id!r} not found. Refresh the project and pick the clip again.",
            code="clip_not_found",
        )
    context_id = origin_track_id_for_clip(snapshot, clip) if clip is not None else track_id
    context = snapshot.track_by_id(context_id) if context_id is not None else None
    destination = snapshot.track_by_id(clip.track_id) if clip is not None else context
    if destination is None or context is None:
        raise CodedValueError(
            "Source proxy track is missing. Refresh the project and pick the track again.",
            code="track_not_found",
        )
    has_restore = (
        clip is not None
        and clip.auto_reduction
        and clip.bleed_restore is not None
        and bool(clip.bleed_restore.regions)
    )
    bypassed_auto_reduction = clip is not None and not clip.auto_reduction
    return _SealTracks(
        clip=clip,
        context=context,
        destination=destination,
        has_restore=has_restore,
        bypassed_auto_reduction=bypassed_auto_reduction,
        affected=has_restore or bypassed_auto_reduction,
    )


def _recording_path(snapshot: EpisodeProject, track: Track, source_id: str | None) -> Path:
    recording = snapshot.source_by_id(source_id) if source_id else track.media
    if recording is None:
        raise _inputs_changed()
    return snapshot.workspace_path() / Path(recording.path).expanduser()


def _resolve_source_audio(
    snapshot: EpisodeProject,
    tracks: _SealTracks,
    *,
    source_id: str | None,
) -> Path:
    if tracks.affected and tracks.clip is not None:
        return resolve_clip_audio_path(snapshot, tracks.destination, tracks.clip)
    if source_id is not None:
        selected = snapshot.source_by_id(source_id)
        if selected is None:
            raise CodedValueError(
                f"Source {source_id!r} is not in sources[]. Refresh the project or re-add the recording.",
                code="clip_source_missing",
            )
        return resolve_under_workspace(snapshot, selected.path)
    if tracks.context.media is not None:
        return resolve_under_workspace(snapshot, tracks.context.media.path)
    raise CodedValueError(
        "Source proxy context has no media. Add media to that track first.",
        code="track_has_no_media",
    )


def _collect_proxy_media(
    snapshot: EpisodeProject,
    tracks: _SealTracks,
    *,
    source_id: str | None,
) -> _CollectedMedia:
    clip = tracks.clip
    context = tracks.context
    destination = tracks.destination
    recording_id = clip.source_id if tracks.affected and clip else source_id
    source = _resolve_source_audio(snapshot, tracks, source_id=source_id)
    regions = (
        active_restore_regions(clip, source) if tracks.has_restore and clip is not None else ()
    )
    bindings: tuple[tuple[Path, Path], ...] = (
        (
            _recording_path(snapshot, destination if tracks.affected else context, recording_id),
            source,
        ),
    )
    fill = gate_fill_paths(snapshot, context, [source])[0]
    room = (
        tuple(
            _room_tone_under_mutes(snapshot, destination, clip, clip.source_start, clip.source_end)
        )
        if regions and clip is not None
        else ()
    )
    paths: tuple[Path, ...] = (
        (source,)
        + ((fill,) if fill else ())
        + tuple(tile.audio.path for tile in room if isinstance(tile.audio, SourceAudio))
    )
    primary: Path | None = None
    if context.media is not None:
        primary = resolve_under_workspace(snapshot, context.media.path)
        paths += (primary,)
        bindings += ((_recording_path(snapshot, context, None), primary),)
    bindings += tuple(
        (_recording_path(snapshot, destination, tile.audio.source_id), tile.audio.path)
        for tile in room
        if isinstance(tile.audio, SourceAudio)
    )
    if fill is not None and context.gate_fill is not None:
        bindings += ((snapshot.workspace_path() / Path(context.gate_fill.path).expanduser(), fill),)
    ordinary = (
        mute_spans_for_source_window(
            clip, 0, math.inf, extra=IgnoredWordRegions(snapshot).for_render(clip)
        )
        if regions and clip is not None
        else ()
    )
    return _CollectedMedia(
        source=source,
        primary=primary,
        fill=fill,
        recording_id=recording_id,
        regions=regions,
        room=room,
        ordinary=ordinary,
        paths=paths,
        bindings=bindings,
    )


def _collect_chain_and_binaries(
    snapshot: EpisodeProject,
    context_id: str,
    engine: FFmpegEngine,
) -> _ChainAndBinaries:
    chain = next((c for c in snapshot.processing_chains if c.track_id == context_id), None)
    recipe = engine.build_track_filter(chain, None)
    semantic_chain = chain.model_copy(deep=True) if chain is not None else None
    models: list[tuple[ProcessingEffect, Path]] = []
    paths: list[Path] = []
    bindings: list[tuple[Path, Path]] = []
    if chain is not None and semantic_chain is not None:
        for effect, semantic_effect in zip(chain.effects, semantic_chain.effects, strict=True):
            if not effect.bypass and effect.effect == "arnndn":
                logical = (
                    Path(str(effect.params["model"])).expanduser()
                    if effect.params.get("model")
                    else require_rnnoise_model()
                )
                sealed = logical.resolve()
                paths.append(sealed)
                bindings.append((logical, sealed))
                models.append((semantic_effect, sealed))
    bundled_tools: list[str] = []
    binary_bindings: list[tuple[Path, Path]] = []
    for command in (engine.ffmpeg, engine.ffprobe):
        if is_in_process_media_tool(command):
            bundled_tools.append(command)
        else:
            logical = Path(shutil.which(command) or command).absolute()
            binary_bindings.append((logical, logical.resolve()))
    paths.extend(sealed for _, sealed in binary_bindings)
    bindings.extend(binary_bindings)
    return _ChainAndBinaries(
        recipe=recipe,
        semantic_chain=semantic_chain,
        models=models,
        bundled_tools=bundled_tools,
        binary_bindings=binary_bindings,
        paths=tuple(paths),
        bindings=tuple(bindings),
    )


def _build_sealed_payload(
    tracks: _SealTracks,
    media: _CollectedMedia,
    chain_info: _ChainAndBinaries,
    dependencies: _Dependencies,
    engine: FFmpegEngine,
) -> dict[str, Any]:
    digests = {path: digest for path, _, digest in dependencies.media}
    for semantic_effect, model in chain_info.models:
        semantic_effect.params["model"] = MODEL_DIGEST + str(digests[model])
    if (
        media.regions
        and tracks.clip is not None
        and tracks.clip.bleed_restore is not None
        and sha256_file(media.source) != tracks.clip.bleed_restore.source_sha256
    ):
        raise _inputs_changed()

    def content(path: Path | None) -> str | None:
        return digests[path.resolve()] if path is not None else None

    debleed_identity = (
        json.loads(dependencies.gate_context[1]) if dependencies.gate_context is not None else None
    )
    payload: dict[str, Any] = {
        "revision": "source-proxy-inputs-v4",
        "clock_policy": "packed-source-proxy-v1",
        "restore_revision": RESTORE_RENDER_REV,
        "baseline_encoding": "pcm_s16le",
        "ffmpeg_policy": ffmpeg_policy(),
        "binaries": [
            *chain_info.bundled_tools,
            *(content(sealed) for _, sealed in chain_info.binary_bindings),
        ],
        "context_track_id": tracks.context.id,
        "recording": {
            "source_id": media.recording_id,
            "primary_track_id": None if media.recording_id else tracks.context.id,
            "sha256": content(media.source),
        },
        "context_primary": content(media.primary),
        "fill": content(media.fill),
        "recipe": engine.build_track_filter(chain_info.semantic_chain, None),
        "debleed": debleed_identity,
    }
    if shape := track_channels(media.source)[1]:
        payload["channels"] = shape
    if tracks.bypassed_auto_reduction:
        payload["auto_reduction"] = False
    if tracks.has_restore and tracks.clip is not None:
        payload["restore"] = _seal_restore_payload(
            tracks.clip, media.regions, media.ordinary, media.room, content
        )
    return payload


@dataclass(frozen=True)
class SourceProxyInputs:
    """Sealed source inputs shared by semantic identity, rendering, and publication."""

    selector: Literal["legacy", "recording", "occurrence"]
    clip_id: str | None
    context_track_id: str
    source: Path
    fill: Path | None
    affected: bool
    regions: tuple[tuple[float, float], ...]
    source_start: float
    source_end: float
    ordinary: tuple[MuteEnvelope, ...]
    automatic: tuple[SourceMuteEnvelope, ...]
    room: tuple[At, ...]
    recipe: str
    engine_commands: tuple[str, str]
    dependencies: _Dependencies
    identity_json: str

    @property
    def identity_payload(self) -> dict[str, Any]:
        return json.loads(self.identity_json)

    @property
    def input_hash(self) -> str:
        return short_digest(self.identity_json, 64)

    @property
    def bakes_mutes(self) -> bool:
        return False

    @classmethod
    def capture_occurrence(
        cls,
        project: EpisodeProject,
        clip_id: str,
        engine: FFmpegEngine,
        *,
        defaults: EffectiveConfig,
    ) -> SourceProxyInputs:
        return capture_source_proxy_inputs(
            project, SourceProxySelection(occurrences=(clip_id,)), engine, defaults=defaults
        ).occurrences[clip_id]

    @classmethod
    def _seal(
        cls,
        snapshot: EpisodeProject,
        engine: FFmpegEngine,
        *,
        track_id: str | None = None,
        clip_id: str | None = None,
        source_id: str | None = None,
        defaults: EffectiveConfig,
        project_json: str,
        digests: MediaDigests,
    ) -> SourceProxyInputs:
        """Not checked against a project that changed meanwhile: whoever calls this does it."""
        tracks = _resolve_seal_tracks(snapshot, track_id=track_id, clip_id=clip_id)
        media = _collect_proxy_media(snapshot, tracks, source_id=source_id)
        chain_info = _collect_chain_and_binaries(snapshot, tracks.context.id, engine)
        dependencies = _Dependencies.capture(
            snapshot,
            media.paths + chain_info.paths,
            tracks.context.id,
            media.bindings + chain_info.bindings,
            defaults=defaults,
            project_json=project_json,
            digests=digests,
        )
        payload = _build_sealed_payload(tracks, media, chain_info, dependencies, engine)
        clip = tracks.clip
        return cls(
            "occurrence" if clip is not None else "recording" if source_id else "legacy",
            clip_id,
            tracks.context.id,
            media.source,
            media.fill,
            tracks.affected,
            media.regions,
            clip.source_start if clip else 0,
            clip.source_end if clip else 0,
            media.ordinary,
            (),
            media.room,
            chain_info.recipe,
            (engine.ffmpeg, engine.ffprobe),
            dependencies,
            _canonical(payload),
        )

    def validate(
        self,
        project: EpisodeProject,
        engine: FFmpegEngine,
        *,
        defaults: EffectiveConfig,
        read_digest: Callable[[Path], str] | None = None,
        reads: _ProjectReads | None = None,
        _snapshot: EpisodeProject | None = None,
    ) -> None:
        self.dependencies.validate(project, defaults=defaults, read_digest=read_digest, reads=reads)
        if (
            engine.ffmpeg,
            engine.ffprobe,
        ) != self.engine_commands or ffmpeg_policy() != self.identity_payload["ffmpeg_policy"]:
            raise _inputs_changed()
        snapshot = _snapshot
        if snapshot is None:
            snapshot = (reads or _ProjectReads(project)).snapshot(self.dependencies.project_json)
        context = snapshot.track_by_id(self.context_track_id)
        if context is None:
            raise _inputs_changed()
        chain = next((c for c in snapshot.processing_chains if c.track_id == context.id), None)
        try:
            recipe = engine.build_track_filter(chain, None)
            fill = gate_fill_paths(snapshot, context, [self.source])[0]
        except OSError as error:
            raise _inputs_changed() from error
        if recipe != self.recipe or fill != self.fill:
            raise _inputs_changed()


@dataclass(frozen=True)
class SourceProxySelection:
    legacy: tuple[str, ...] = ()
    occurrences: tuple[str, ...] = ()
    recordings: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class CapturedSourceProxyInputs:
    legacy: dict[str, SourceProxyInputs]
    occurrences: dict[str, SourceProxyInputs]
    recordings: dict[tuple[str, str], SourceProxyInputs]

    def all(self) -> list[SourceProxyInputs]:
        return [*self.legacy.values(), *self.occurrences.values(), *self.recordings.values()]


def capture_source_proxy_inputs(
    project: EpisodeProject,
    selection: SourceProxySelection,
    engine: FFmpegEngine,
    *,
    defaults: EffectiveConfig,
    digests: MediaDigests | None = None,
) -> CapturedSourceProxyInputs:
    if not (selection.legacy or selection.occurrences or selection.recordings):
        return CapturedSourceProxyInputs(legacy={}, occurrences={}, recordings={})
    snapshot = snapshot_project(project)
    project_json = snapshot.model_dump_json()
    read = digests or MediaDigests()

    def seal(
        *, track_id: str | None = None, clip_id: str | None = None, source_id: str | None = None
    ) -> SourceProxyInputs:
        return SourceProxyInputs._seal(
            snapshot,
            engine,
            track_id=track_id,
            clip_id=clip_id,
            source_id=source_id,
            defaults=defaults,
            project_json=project_json,
            digests=read,
        )

    captured = CapturedSourceProxyInputs(
        legacy={tid: seal(track_id=tid) for tid in selection.legacy},
        occurrences={clip_id: seal(clip_id=clip_id) for clip_id in selection.occurrences},
        recordings={key: seal(track_id=key[0], source_id=key[1]) for key in selection.recordings},
    )
    validate_source_proxy_inputs(project, captured.all(), engine, defaults=defaults, digests=read)
    return captured


def validate_source_proxy_inputs(
    project: EpisodeProject,
    captures: Iterable[SourceProxyInputs],
    engine: FFmpegEngine,
    *,
    defaults: EffectiveConfig,
    digests: MediaDigests | None = None,
) -> None:
    """Revalidate one manifest. *digests* is what the same request has read already."""
    read_digest = digests or MediaDigests()
    with project_state_lock(project):
        reads = _ProjectReads(project)
        for inputs in captures:
            inputs.validate(
                project, engine, defaults=defaults, read_digest=read_digest, reads=reads
            )


def render_source_proxy_inputs(
    project: EpisodeProject,
    inputs: SourceProxyInputs,
    output_path: Path,
    *,
    engine: FFmpegEngine,
    defaults: EffectiveConfig,
) -> Path:
    """Render precisely one sealed legacy or occurrence capture."""
    with render_lock(project):
        snapshot = EpisodeProject.model_validate_json(
            inputs.dependencies.project_json, by_name=True
        )
        context = snapshot.track_by_id(inputs.context_track_id)
        if context is None:
            raise _inputs_changed()
        if output_path.resolve() in {path.resolve() for path, _, _ in inputs.dependencies.media}:
            raise CodedValueError(
                "Source proxy output must not replace an input", code="invalid_arguments"
            )

        def validate() -> None:
            inputs.validate(project, engine, defaults=defaults, _snapshot=snapshot)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".source-proxy-", dir=output_path.parent) as temporary:
            directory = Path(temporary)
            baseline = directory / "baseline.wav"
            validate()
            clip_obj = (
                next((c for c in snapshot.clips if c.id == inputs.clip_id), None)
                if inputs.clip_id
                else None
            )
            effective_src = resolve_effective_source_path(
                snapshot, context, clip_obj, inputs.source
            )
            render_source_with_chain(
                snapshot,
                context,
                baseline,
                engine=engine,
                selected_source_path=effective_src,
                processing=SourceChainProcessing(inputs.recipe, inputs.fill),
                defaults=defaults,
            )
            validate()
            with project_state_lock(project):
                validate()
                publish_completed_file(baseline, output_path, before_replace=validate)
    return output_path


def render_source_proxy_restore(
    project: EpisodeProject,
    clip_id: str,
    output_path: Path,
    *,
    engine: FFmpegEngine | None = None,
    defaults: EffectiveConfig,
) -> Path:
    """Render one occurrence's bounded source variant without publishing a proxy manifest."""
    eng = engine or FFmpegEngine()
    with render_lock(project):
        inputs = SourceProxyInputs.capture_occurrence(project, clip_id, eng, defaults=defaults)
        return render_source_proxy_inputs(
            project, inputs, output_path, engine=eng, defaults=defaults
        )
