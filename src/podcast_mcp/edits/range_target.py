"""Exact-range target: snapshot the geometry and media seals a range edit was made against, and
check they still hold (the cut modules below cut_application resolve a range from here)."""

from __future__ import annotations

import hashlib
import json
from contextlib import suppress
from functools import cached_property
from pathlib import Path

from podcast_mcp.engines.timeline_render import resolve_clip_audio_path
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    Track,
)
from podcast_mcp.models.editorial import ExactRangeTarget, RangeInterval
from podcast_mcp.models.video import RemoteCopy
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.fingerprint import stamped_sha256
from podcast_mcp.util.project_state import file_revision
from podcast_mcp.util.tracks import track_audio_path
from podcast_mcp.util.workspace_paths import resolve_under_workspace


class RangeChangedError(CodedError, ValueError):
    """The selected occurrences changed; the whole action needs reselection."""

    code = "range_changed"


class _BucketRecords:
    """A project's bucket copy records, by stored path and (built once, on demand) by
    resolved path."""

    def __init__(self, project: EpisodeProject) -> None:
        self._project = project
        self.stored = {
            s.path: s.storage.remote
            for s in project.sources
            if s.storage is not None and s.storage.remote is not None
        }

    @cached_property
    def resolved(self) -> dict[Path, RemoteCopy]:
        found: dict[Path, RemoteCopy] = {}
        for stored, remote in self.stored.items():
            with suppress(ValueError, OSError):
                found[resolve_under_workspace(self._project, stored)] = remote
        return found


def _bucket_identity(
    project: EpisodeProject, records: _BucketRecords, track: Track, source_id: str | None
) -> tuple[str, str] | None:
    """``(path, sha256)`` for an original with a bucket copy, when it is freed or still holds
    that copy's bytes: freeing and restoring it then keeps one seal. Otherwise ``None``, and
    the file on disk identifies the media."""
    if source_id:
        source = project.source_by_id(source_id)
        stored = source.path if source else None
    else:
        stored = track.media.path if track.media else None
    if not records.stored or stored is None:
        return None
    try:
        path = resolve_under_workspace(project, stored)
        remote = records.stored.get(stored) or records.resolved.get(path)
        if remote is None:
            return None
        held = stamped_sha256(path) == remote.sha256 if path.is_file() else remote.released
    except (ValueError, OSError):
        return None
    return (str(path), f"sha256:{remote.sha256}") if held else None


def range_media_seal(project: EpisodeProject, track_id: str) -> str:
    track = project.track_by_id(track_id)
    if track is None:
        raise RangeChangedError("Selected tracks changed. Select the range again.")
    one_clip_per_source = {c.source_id: c for c in project.clips if c.track_id == track_id}
    clips: list[Clip | None] = list(one_clip_per_source.values())
    identities: list[tuple[str, object]] = []
    records = _BucketRecords(project)
    for clip in clips or [None]:
        recorded = _bucket_identity(project, records, track, clip.source_id if clip else None)
        if recorded is not None:
            identities.append(recorded)
            continue
        try:
            path = (
                resolve_clip_audio_path(project, track, clip)
                if clip
                else track_audio_path(project, track_id)
            )
            try:
                revision = file_revision(path)
            except OSError:
                revision = None
            identities.append((str(path), revision))
        except (ValueError, OSError):
            identities.append((str(track.media), None))
    raw = json.dumps(sorted(set(identities), key=str), sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def range_geometry(
    project: EpisodeProject, intervals: list[RangeInterval], track_ids: list[str]
) -> list[Clip]:
    if any(project.track_by_id(t) is None for t in track_ids):
        raise RangeChangedError("Selected tracks changed. Select the range again.")
    clips = list(project.clips)
    for tid in track_ids:
        track = project.track_by_id(tid)
        if (
            track
            and track.media
            and not track.timeline_empty
            and not any(c.track_id == tid for c in clips)
        ):
            duration = track.media.duration_sec
            if duration is not None and duration > 0:
                clips.append(
                    Clip(
                        id=f"clip_{tid}_full",
                        track_id=tid,
                        source_start=0,
                        source_end=duration,
                        timeline_start=0,
                    )
                )
    return sorted(
        (
            c.model_copy(deep=True)
            for c in clips
            if c.track_id in track_ids
            and any(c.timeline_start < r.end and c.timeline_end > r.start for r in intervals)
        ),
        key=lambda c: c.id,
    )


def resolve_range(project: EpisodeProject, target: ExactRangeTarget) -> ExactRangeTarget:
    for tid in target.track_ids:
        track = project.track_by_id(tid)
        if (
            track
            and track.media
            and not track.timeline_empty
            and track.media.duration_sec is None
            and not any(c.track_id == tid for c in project.clips)
        ):
            raise RangeChangedError(
                "Selected lane duration is unavailable. Select lanes with known media bounds."
            )
    actual = range_geometry(project, target.intervals, target.track_ids)
    if actual != sorted(target.clips, key=lambda c: c.id) or target.media_seals != {
        t: range_media_seal(project, t) for t in target.track_ids
    }:
        raise RangeChangedError("Selected audio changed. Select the range again.")
    return target.model_copy(update={"clips": actual}, deep=True)


def range_is_current(project: EpisodeProject, target: ExactRangeTarget) -> bool:
    try:
        resolve_range(project, target)
    except RangeChangedError:
        return False
    return True


def build_range_target(
    project: EpisodeProject, intervals: list[RangeInterval], track_ids: list[str]
) -> ExactRangeTarget:
    """Snapshot the existing geometry and file-revision seals for an exact edit."""
    return ExactRangeTarget(
        intervals=intervals,
        track_ids=track_ids,
        clips=range_geometry(project, intervals, track_ids),
        media_seals={tid: range_media_seal(project, tid) for tid in track_ids},
    )


def _shifted(time: float, spans: list[tuple[float, float]]) -> float:
    return time - sum(min(end, time) - start for start, end in spans if start < time)


def remap_pending_ranges(
    published: EpisodeProject,
    candidate: EpisodeProject,
    spans: list[tuple[float, float]],
    skip_ids: frozenset[str],
    moved_track_ids: frozenset[str],
) -> None:
    for edit in candidate.edit_decisions:
        target = edit.exact_range
        if target is None or edit.applied or edit.id in skip_ids:
            continue
        if (
            not set(target.track_ids) <= moved_track_ids
            or any(
                iv.start < end and iv.end > start for iv in target.intervals for start, end in spans
            )
            or not range_is_current(published, target)
        ):
            continue
        intervals = [
            RangeInterval(start=_shifted(iv.start, spans), end=_shifted(iv.end, spans))
            for iv in target.intervals
        ]
        edit.exact_range = target.model_copy(
            update={
                "intervals": intervals,
                "clips": range_geometry(candidate, intervals, target.track_ids),
                "media_seals": {t: range_media_seal(candidate, t) for t in target.track_ids},
            },
            deep=True,
        )
        edit.start = _shifted(edit.start, spans)
        edit.end = _shifted(edit.end, spans)
