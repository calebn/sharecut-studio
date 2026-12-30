"""Probe audio and attach a full-span clip to a track (shared by episode + ingest)."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Iterator
from pathlib import Path

from podcast_mcp.engines.clips_ops import new_clip_id, set_track_clips
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.media_probe import unplayable_told
from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.engines.video_segment_leads import take_off_rows
from podcast_mcp.models import Clip, EpisodeProject, MediaAsset, Track
from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.models.video import MediaStorage
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.workspace_paths import resolve_under_workspace, resolve_within


def media_asset_from_path(audio_path: Path, *, store_path: str) -> MediaAsset:
    """ffprobe *audio_path* and return a MediaAsset with *store_path* as the project path."""
    with unplayable_told(Path(audio_path)):
        probe = FFmpegEngine().probe(Path(audio_path))
    return MediaAsset(
        path=store_path,
        duration_sec=probe.require_duration_sec(),
        sample_rate=probe.sample_rate,
        channels=probe.channels,
    )


def full_span_clip(track_id: str, duration_sec: float) -> Clip:
    return Clip(
        id=new_clip_id(),
        track_id=track_id,
        source_start=0.0,
        source_end=float(duration_sec),
        timeline_start=0.0,
    )


def refresh_timeline_duration(project: EpisodeProject) -> None:
    if project.clips:
        project.timeline.duration_sec = max(c.timeline_end for c in project.clips)
    else:
        project.timeline.duration_sec = None


def clip_media_duration(project: EpisodeProject, track: Track, clip: Clip) -> float:
    """File length ``clip`` reads: source recording, else lane media, else ``source_end``."""
    media_dur = float(clip.source_end) if clip.source_end > clip.source_start else 0.0
    if track.media and track.media.duration_sec:
        media_dur = float(track.media.duration_sec)
    if clip.source_id:
        src = project.source_by_id(clip.source_id)
        if src and src.duration_sec:
            media_dur = float(src.duration_sec)
    return media_dur


def uncovered_tracks(project: EpisodeProject) -> Iterator[tuple[Track, MediaAsset]]:
    """Tracks whose audio no source names, such as an import made before imports had one.

    A lane whose clips all read their own sources (consolidated ingest) plays a mixdown, which is
    not an original.
    """
    root = project.workspace_path()
    covered = {(root / source.path).resolve() for source in project.sources}
    for track in project.tracks:
        media = track.media
        if media is None or (root / media.path).resolve() in covered:
            continue
        clips = [clip for clip in project.clips if clip.track_id == track.id]
        if clips and all(clip.source_id for clip in clips):
            continue
        yield track, media


def is_regenerated_path(project_dir: Path, path: Path) -> bool:
    """Whether ``path`` is under a folder whose files a render or export rewrites."""
    return any(
        path.is_relative_to((project_dir / name).resolve()) for name in ("artifacts", "export")
    )


def register_media_sources(project: EpisodeProject) -> list[SourceRecording]:
    """Give each uncovered track file in the project folder a source, so storage can copy it.

    A missing file, one outside the folder and a regenerated one get none. The id is random: a
    bucket record is merged by id, so an id must never come to name another file.
    """
    root = project.workspace_path().resolve()
    made: list[SourceRecording] = []
    for track, media in list(uncovered_tracks(project)):
        try:
            local = resolve_under_workspace(project, media.path)
        except ValueError:
            continue
        if not local.is_file() or is_regenerated_path(root, local):
            continue
        if any((root / source.path).resolve() == local for source in made):
            continue
        made.append(
            SourceRecording(
                id=f"src_{uuid.uuid4().hex[:8]}",
                path=media.path,
                label=track.label,
                speaker=track.speaker,
                duration_sec=media.duration_sec,
                sample_rate=media.sample_rate,
                channels=media.channels,
            )
        )
    project.sources.extend(made)
    return made


def _audio_fp(project: EpisodeProject, path: str) -> str | None:
    try:
        return compute_quick_fp(resolve_under_workspace(project, path)).digest
    except (OSError, ValueError):
        return None


def record_audio(project: EpisodeProject, path: str) -> set[str]:
    changed: set[str] = set()
    if (digest := _audio_fp(project, path)) is None:
        return changed
    for source in project.sources:
        if source.path == path and source.video is None:
            storage = source.storage or MediaStorage(mode="copy")
            if storage.quick_fp not in (None, digest):
                changed.add(source.id)
            source.storage = storage.model_copy(update={"quick_fp": digest})
    return changed


def attach_audio(project: EpisodeProject, path: str) -> None:
    stale = record_audio(project, path)
    for camera in project.timeline.cameras:
        for media in camera.media:
            take_off_rows(media, stale)


def holds_recorded_audio(
    project: EpisodeProject, path: Path, sources: Iterable[SourceRecording]
) -> bool:
    root = project.workspace_path()
    recorded = {
        source.storage.quick_fp
        for source in sources
        if source.storage is not None and (root / source.path).resolve() == path.resolve()
    }
    return _audio_fp(project, str(path)) in recorded - {None}


def apply_full_span_media_asset(
    project: EpisodeProject,
    track: Track,
    media: MediaAsset,
) -> MediaAsset:
    """Attach a pre-probed *media* asset and replace *track*'s clips with one full-span clip."""
    track.media = media
    duration = float(media.duration_sec or 0.0)
    set_track_clips(project, track.id, [full_span_clip(track.id, duration)])
    refresh_timeline_duration(project)
    register_media_sources(project)
    attach_audio(project, media.path)
    return media


def apply_full_span_media(
    project: EpisodeProject,
    track: Track,
    *,
    store_path: str,
    audio_path: Path,
) -> MediaAsset:
    """Set *track*.media from probe and replace that track's clips with one full-span clip."""
    media = media_asset_from_path(audio_path, store_path=store_path)
    return apply_full_span_media_asset(project, track, media)


def resolve_workspace_raw_audio(workspace_dir: Path, rel_path: str) -> Path:
    """Resolve *rel_path* to a file under workspace ``raw/``.

    Rejects absolute paths, ``..`` segments, and anything outside ``raw/``.
    """
    raw_rel = rel_path.replace("\\", "/").strip()
    candidate = Path(raw_rel)
    if not raw_rel or candidate.is_absolute():
        raise CodedValueError(
            "rel_path must be a relative path under raw/", code="raw_path_invalid"
        )
    parts = candidate.parts
    if ".." in parts or parts[0] != "raw":
        raise CodedValueError(
            "rel_path must be a relative path under raw/", code="raw_path_invalid"
        )
    try:
        ws = workspace_dir.expanduser().resolve()
        raw_root = resolve_within(ws, "raw")
        return resolve_within(raw_root, raw_rel, base=ws)
    except ValueError:
        raise CodedValueError(
            "rel_path must be a relative path under raw/", code="raw_path_invalid"
        ) from None
