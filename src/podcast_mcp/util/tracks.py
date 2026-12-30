from __future__ import annotations

from pathlib import Path
from typing import Literal

from podcast_mcp.models import EpisodeProject, Track, TrackRole
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError
from podcast_mcp.util.workspace_paths import resolve_under_workspace

CleanedFile = Literal["debleed", "gate_fill"]
# A source copied in with a library segment: this, then the hash of its audio.
SEGMENT_SOURCE_PREFIX = "seg_"
#: The mix fades tracks of these roles that have a recording, and sets their gain from it.
STAGED_ROLES = frozenset({TrackRole.MUSIC, TrackRole.INTRO, TrackRole.OUTRO})


def unknown_track(track_id: str, project: EpisodeProject | None = None) -> CodedValueError:
    """The refusal for a ``track_id`` the project does not have (raise it).

    With *project* it names the tracks there are.
    """
    known = ", ".join(f"{t.id} ({t.speaker or t.label})" for t in project.tracks) if project else ""
    return CodedValueError(
        f"unknown track_id: {track_id!r}" + (f"; available: {known}" if known else ""),
        code="track_not_found",
    )


def tracks_with_audio(project: EpisodeProject) -> set[str]:
    """Ids of the tracks that make sound: a recording, or a clip with a file of its own.

    A clip placed from a segment has one, and so has a copy of it, which has no ``segment_ref``.
    """
    ids = {t.id for t in project.tracks if t.media is not None}
    files = {source.id for source in project.sources}
    ids.update(
        c.track_id for c in project.clips if c.segment_ref is not None or c.source_id in files
    )
    return ids


def track_has_audio(project: EpisodeProject, track: Track) -> bool:
    """Whether ``track`` makes sound: it has media, or a clip with a file of its own."""
    return track.media is not None or track.id in tracks_with_audio(project)


def stem_path(project: EpisodeProject, track_id: str) -> Path:
    """Canonical rendered track stem path, whether or not it exists yet."""
    return project.artifacts_dir() / "tracks" / f"{track_id}.wav"


def existing_stem_path(project: EpisodeProject, track_id: str) -> Path | None:
    """Return the rendered stem only when it exists."""
    path = stem_path(project, track_id)
    return path if path.is_file() else None


def cleaned_file_missing(project: EpisodeProject, stored: str) -> bool:
    """Whether a de-bleed or gate-fill file that the project names is not on disk."""
    try:
        return not resolve_under_workspace(project, stored.replace("\\", "/")).is_file()
    except ValueError:
        return True


def missing_cleaned_files(project: EpisodeProject, track: Track) -> list[CleanedFile]:
    """The cleaning that *track* has on but plays without, because its file is gone.

    Only for a voice track: Prepare cleans no other, so it could not make the file again.
    """
    if track.role is not TrackRole.DIALOGUE:
        return []
    on: dict[CleanedFile, str | None] = {
        "debleed": track.debleed.path if track.debleed and not track.debleed_disabled else None,
        "gate_fill": track.gate_fill.path if track.gate_fill else None,
    }
    return [name for name, path in on.items() if path and cleaned_file_missing(project, path)]


_WITHOUT_CLEANED_FILE: dict[CleanedFile, str] = {
    "debleed": "the bleed removal file is missing, so the raw recording was exported",
    "gate_fill": "the gap fill file is missing, so its gaps were exported as they are",
}


def cleaned_file_warnings(project: EpisodeProject) -> list[str]:
    """What an export says about each track that plays without its cleaning."""
    return [
        f"{track.label}: {_WITHOUT_CLEANED_FILE[name]}. Run Prepare and export again."
        for track in project.tracks
        for name in missing_cleaned_files(project, track)
    ]


def track_audio_path(project: EpisodeProject, track_id: str) -> Path:
    """Resolve a dialogue track's raw source audio file path."""
    track = project.track_by_id(track_id)
    if not track:
        raise unknown_track(track_id)
    if not track.media:
        raise CodedValueError(f"track {track_id!r} has no media", code="track_has_no_media")
    src = Path(track.media.path)
    if not src.is_absolute():
        src = project.workspace_path() / src
    return src


def resolve_track(
    project: EpisodeProject,
    *,
    track_id: str | None = None,
    speaker: str | None = None,
) -> str:
    """Resolve track_id from explicit id or speaker/label alias."""
    if track_id:
        if project.track_by_id(track_id):
            return track_id
        raise unknown_track(track_id)

    if not speaker:
        raise CodedValueError("track_id or speaker is required", code="missing_argument")

    key = speaker.strip().lower()
    matches: list[Track] = []
    for t in project.tracks:
        if (
            (t.speaker and t.speaker.strip().lower() == key)
            or t.label.strip().lower() == key
            or key in t.id.lower()
        ):
            matches.append(t)

    if len(matches) == 1:
        return matches[0].id
    if len(matches) > 1:
        ids = ", ".join(t.id for t in matches)
        raise CodedValueError(
            f"ambiguous speaker {speaker!r}; matches: {ids}", code="ambiguous_speaker"
        )

    raise CodedValueError(
        f"no track for speaker {speaker!r}; available: "
        + ", ".join(f"{t.id} ({t.speaker or t.label})" for t in project.tracks),
        code="track_not_found",
    )


def wordless_tracks(project: EpisodeProject) -> frozenset[str]:
    """Tracks set to Music or SFX: what was transcribed on them earlier is not somebody talking.

    They keep their words, so that setting one back to Voice brings them back.
    """
    return frozenset(t.id for t in project.tracks if t.role in (TrackRole.MUSIC, TrackRole.SFX))


def dialogue_track_ids(project: EpisodeProject) -> list[str]:
    """Every dialogue track id, muted or not.

    A saved mute is mix state, not timeline membership: edits, analysis and
    render caches cover muted tracks so they stay in sync for an unmute.
    """
    return [t.id for t in project.tracks if t.role == TrackRole.DIALOGUE]


def plays_only_segments(project: EpisodeProject, track_id: str) -> bool:
    """Whether a lane holds nothing but saved segments, such as an ad or a cold open."""
    names = [clip.source_id or "" for clip in project.clips if clip.track_id == track_id]
    return bool(names) and all(name.startswith(SEGMENT_SOURCE_PREFIX) for name in names)


def mixed_dialogue_track_ids(project: EpisodeProject) -> list[str]:
    """Dialogue track ids the mix plays (the saved mute leaves a track out)."""
    return [t.id for t in project.tracks if t.role == TrackRole.DIALOGUE and not t.muted]


def recording_audio_path(
    project: EpisodeProject,
    track_id: str,
    source_id: str | None,
    *,
    from_project: bool = False,
) -> Path:
    """Resolve exact raw recording media; None selects the track's primary media.

    ``from_project`` says *source_id* came from the project's own clips, not from a
    request: an unlisted one is then a data inconsistency (``clip_source_missing``,
    never read as a vanished request target), where a request's is ``source_not_found``.
    """
    if source_id is None:
        return resolve_under_workspace(project, str(track_audio_path(project, track_id)))
    if project.track_by_id(track_id) is None:
        raise CodedKeyError(f"unknown track {track_id!r}", code="track_not_found")
    source = project.source_by_id(source_id)
    if source is None:
        message = f"unknown source recording {source_id!r}"
        if from_project:
            raise CodedValueError(message, code="clip_source_missing")
        raise CodedKeyError(message, code="source_not_found")
    return resolve_under_workspace(project, source.path)
