"""The source rows ``ingest consolidate`` writes for the files it extracted."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.edits.camera_places import follow_copy, followed_ids, forget_recordings
from podcast_mcp.engines.camera_frame import camera_syncs
from podcast_mcp.ingest.consolidate import (
    ConsolidateResult,
    output_stem,
    speaker_ids,
    speaker_slug,
)
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.storage_carry import with_remote_copy
from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.models.video import camera_name
from podcast_mcp.services.media.copy_sound import compare_copy, known_distance
from podcast_mcp.util.workspace_paths import resolve_under_workspace, resolve_within


def _unused_id(preferred: str, taken: set[str]) -> str:
    """A kept bucket record is merged by id, so a new recording never takes its id."""
    candidate, n = preferred, 2
    while candidate in taken:
        candidate, n = f"{preferred}_{n}", n + 1
    return candidate


def earlier_outputs(project: EpisodeProject) -> set[str]:
    """The files an earlier consolidate extracted, which this run may rewrite.

    One with a bucket copy is not among them, nor one that any other source also names, nor one
    that a camera follows: the new file is compared with it.
    """
    sources, followed = project.sources, followed_ids(project)
    made: set[str] = set()
    others: set[str] = set()
    for source in sources:
        path = Path(source.path)
        extracted = (
            source.speaker is not None
            and re.match(rf"{speaker_slug(source.speaker)}(_\d+)?_src", source.id) is not None
            and source.label == path.name
            and path.parent == Path("raw")
            and not with_remote_copy([source])
            and source.id not in followed
        )
        (made if extracted else others).add(source.path)
    return made - others


_SAME_LENGTH_SEC = 0.01
"""How far the lengths of one recording, extracted twice, may be apart."""

_NUMBERED = re.compile(r"_src(\d+)(_\d+)?$")


def kept_sources(project: EpisodeProject) -> list[SourceRecording]:
    """What a new consolidate leaves in the project: sources with a bucket copy, and the files of
    cameras and overlays."""
    timeline = project.timeline
    shown = {media.source_id for camera in timeline.cameras for media in camera.media}
    for overlay in timeline.program.overlays:
        shown |= {overlay.ref, overlay.sound.ref if overlay.sound else overlay.ref}
    in_bucket = {source.id for source in with_remote_copy(project.sources)}
    return [s for s in project.sources if s.id in in_bucket or s.id in shown]


@dataclass(frozen=True)
class CamerasBefore:
    """The recordings and the cameras in sync with them, before a consolidate writes new ones."""

    sources: tuple[SourceRecording, ...]
    synced: frozenset[str]

    @classmethod
    def of(cls, project: EpisodeProject) -> CamerasBefore:
        return cls(tuple(project.sources), _synced_files(project))

    def extracted_again(
        self, project: EpisodeProject, made: Sequence[SourceRecording]
    ) -> Iterator[tuple[SourceRecording, SourceRecording, Path, Path]]:
        """Each recording that a camera follows with the one of *made* that comes in its place,
        and their files."""
        followed = followed_ids(project)
        # The new ones come first.
        by_file = {_file_of(source): source for source in reversed(made)}
        for old in self.sources:
            file = _file_of(old) if old.id in followed else None
            new = by_file.get(file) if file is not None else None
            if new is not None and _same_length(old, new):
                was, now = (resolve_under_workspace(project, s.path) for s in (old, new))
                yield old, new, was, now

    def follow(self, project: EpisodeProject, *, trimmed: bool) -> list[str]:
        """Let cameras follow a recording that was only extracted again, and forget where they were
        by any other. The line for those that have to be synced again.

        A *trimmed* one begins at another second."""
        again: set[str] = set()
        for old, new, was, now in () if trimmed else self.extracted_again(project, project.sources):
            later = known_distance(was, now)
            if later is not None:
                again.add(new.id)
                follow_copy(project, {old.id}, new.id, later)
        there = {source.id for source in with_remote_copy(project.sources)} | again
        forget_recordings(project, {old.id for old in self.sources} - there)
        lost = self.synced - _synced_files(project)
        cameras = project.timeline.cameras
        names = [camera_name(c, cameras) for c in cameras if any(m.id in lost for m in c.media)]
        if not names:
            return []
        one = len(names) == 1
        return [
            f"{', '.join(names)} {'is' if one else 'are'} not in sync any more. "
            f"Sync {'it' if one else 'them'} in Video, Cameras."
        ]


def compare_extracted_again(
    project: EpisodeProject,
    result: ConsolidateResult,
    ws_path: Path,
    durations: Mapping[Path, float],
) -> None:
    """Compare what cameras follow with the files that come in its place, before the edit."""
    if result.session_trimmed or not followed_ids(project):
        return
    made = consolidated_sources(result, ws_path, durations, kept_sources(project))
    for _, _, was, now in CamerasBefore.of(project).extracted_again(project, made):
        compare_copy(project, was, now)


def _synced_files(project: EpisodeProject) -> frozenset[str]:
    cameras = project.timeline.cameras
    return frozenset(media_id for camera in cameras for media_id in camera_syncs(project, camera))


def _file_of(source: SourceRecording) -> tuple[str, str] | None:
    """Whose extracted file *source* is, and which of theirs."""
    number = _NUMBERED.search(source.id)
    return (source.speaker, number[1]) if source.speaker and number else None


def _same_length(one: SourceRecording, other: SourceRecording) -> bool:
    if one.duration_sec is None or other.duration_sec is None:
        return False
    return abs(one.duration_sec - other.duration_sec) <= _SAME_LENGTH_SEC


def consolidated_sources(
    result: ConsolidateResult,
    ws_path: Path,
    durations: Mapping[Path, float],
    kept: Sequence[SourceRecording],
) -> list[SourceRecording]:
    """One row per extracted file, under an id that no ``kept`` row holds.

    The id carries the number of a numbered file name.
    """
    taken = {source.id for source in kept}
    track_ids = speaker_ids(result.speaker_tracks)
    made: list[SourceRecording] = []
    for alignment in result.alignments:
        for i, aligned in enumerate(alignment.sources):
            src_path = aligned.source
            try:
                rel = str(resolve_within(ws_path, str(src_path)).relative_to(ws_path))
                rel = rel.replace("\\", "/")
            except ValueError:
                rel = src_path.name
            number = Path(rel).stem.removeprefix(output_stem(alignment.name, i))
            made.append(
                SourceRecording(
                    id=_unused_id(f"{track_ids[alignment.name]}_src{i}{number}", taken),
                    path=rel,
                    speaker=alignment.name,
                    label=src_path.name,
                    offset_sec=result.cross_speaker_offsets.get(alignment.name, 0.0),
                    duration_sec=durations[src_path],
                )
            )
    return made
