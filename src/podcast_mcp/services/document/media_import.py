"""Pure stage-before-commit, planning, and rollback helpers for external media imports."""

from __future__ import annotations

import logging
import unicodedata
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

from podcast_mcp.engines.track_ids import slug_track_id
from podcast_mcp.engines.track_media import media_asset_from_path
from podcast_mcp.engines.video_identity import is_video_media_path
from podcast_mcp.models import EpisodeProject, MediaAsset, TrackRole
from podcast_mcp.project.store import commit_landed
from podcast_mcp.services.media import (
    StagedMediaItem,
    add_video_sound,
    ensure_audio_in_workspace,
    is_reserved_raw_path,
    load_staged_item,
    one_side_in_workspace,
)
from podcast_mcp.util.coded_error import CodedFileNotFoundError, CodedValueError
from podcast_mcp.util.plain_text import is_hidden_char, trim_name
from podcast_mcp.util.text import is_utf8
from podcast_mcp.util.tracks import unknown_track

log = logging.getLogger(__name__)

_ONE_SIDE = (
    "The two sides of {} canceled each other out, which loses the voice on one speaker and in "
    "the transcript. ShareCut kept one side, so it is mono now."
)


@dataclass(frozen=True)
class PlannedImportItem:
    """Validated target track plan for one staged media file in an import batch."""

    staged: StagedMediaItem
    track_id: str
    replace_existing: bool
    label: str
    role: TrackRole
    speaker: str


def _validate_names(*, label: str | None, speaker: str | None) -> None:
    for field, value in (("track label", label), ("speaker name", speaker)):
        if value is not None and not is_utf8(value):
            raise CodedValueError(
                f"The {field} contains a character that cannot be saved. "
                f"Re-enter the {field} and try again.",
                code="invalid_request",
            )


def _unique_id(preferred: str, taken: set[str]) -> str:
    base = slug_track_id(preferred)
    if base not in taken:
        taken.add(base)
        return base
    i = 2
    while f"{base}_{i}" in taken:
        i += 1
    tid = f"{base}_{i}"
    taken.add(tid)
    return tid


class StagedAudio(NamedTuple):
    """An audio file that is in the project folder and not in the show yet."""

    path: Path
    store: str
    media: MediaAsset
    #: The import made the file, so it goes again when the commit doesn't land.
    is_new: bool
    #: What to tell of a video file (which sound track it is, what is missing), or of an audio
    #: file whose two sides canceled each other out.
    note: str | None = None


def stage_external_audio_for_commit(
    workspace_dir: Path,
    file_path: str,
    reserved: Collection[str],
    *,
    locked: bool = False,
) -> StagedAudio:
    """Validate and probe *file_path* BEFORE copying into ``raw/`` or taking the commit lock.

    Of a video file it takes the sound, and of a file whose two sides cancel each other out one
    side. That can take minutes, so with the project *locked* already a file of the project
    folder is the track's audio as it is.
    """
    audio_in = Path(file_path).expanduser().resolve()
    if not audio_in.is_file():
        raise CodedFileNotFoundError(
            f"audio file not found: {audio_in.name}", code="file_not_found"
        )
    ws_dir = workspace_dir.expanduser().resolve()
    if is_video_media_path(audio_in) and not locked:
        made = add_video_sound(ws_dir, audio_in, reserved)
        return StagedAudio(made.path, made.media.path, made.media, True, made.note)
    probed = media_asset_from_path(audio_in, store_path="")
    if not locked and (one_side := one_side_in_workspace(ws_dir, audio_in, reserved)):
        store = one_side.relative_to(ws_dir).as_posix()
        media = media_asset_from_path(one_side, store_path=store)
        return StagedAudio(one_side, store, media, True, _ONE_SIDE.format(audio_in.name))
    audio, store = ensure_audio_in_workspace(ws_dir, audio_in, reserved)
    media = MediaAsset(
        path=store,
        duration_sec=probed.duration_sec,
        sample_rate=probed.sample_rate,
        channels=probed.channels,
    )
    return StagedAudio(audio, store, media, audio != audio_in)


def refuse_reserved_name(project: EpisodeProject, rel_path: str) -> None:
    """Inside the commit, refuse a new copy whose name a source took while it was being made."""
    if is_reserved_raw_path(rel_path, {source.path for source in project.sources}):
        raise CodedValueError(
            "The project changed while the audio was being imported. Import it again.",
            code="import_name_taken",
        )


def rollback_uncommitted_raw_files(
    project: EpisodeProject,
    revision_before: Any,
    newly_created: list[Path],
) -> None:
    """Unlink ONLY files newly created in ``raw/`` when the project commit did not land."""
    if not newly_created:
        return
    if commit_landed(project, revision_before) is True:
        return
    for raw_path in newly_created:
        try:
            raw_path.unlink(missing_ok=True)
        except OSError:
            log.warning("Could not unlink uncommitted raw file %s", raw_path)


def plan_media_import_batch(
    project: EpisodeProject,
    batch_id: str,
    raw_items: list[Mapping[str, Any]],
) -> list[PlannedImportItem]:
    """Validate all staged items and resolve deterministic track targets before touching ``raw/``."""
    if not raw_items:
        raise CodedValueError("ImportMediaBatch requires at least one item", code="invalid_request")
    workspace_dir = project.workspace_path()
    taken_ids = {t.id for t in project.tracks}
    taken_names = {_name_key(name) for t in project.tracks for name in (t.speaker, t.label) if name}
    seen_replace: set[str] = set()
    plans: list[PlannedImportItem] = []

    for raw in raw_items:
        stage_id = str(raw["stage_id"])
        staged = load_staged_item(workspace_dir, batch_id, stage_id)
        replace_existing = bool(raw.get("replace_existing", False))
        raw_tid = raw.get("track_id")
        raw_label = str(raw["label"]) if raw.get("label") is not None else None
        raw_speaker = str(raw["speaker"]) if raw.get("speaker") is not None else None
        _validate_names(label=raw_label, speaker=raw_speaker)
        role_val = raw.get("role") or TrackRole.DIALOGUE
        role = role_val if isinstance(role_val, TrackRole) else TrackRole(str(role_val))
        stem = Path(staged.filename).stem or "track"

        if replace_existing:
            if not raw_tid or not str(raw_tid).strip():
                raise CodedValueError(
                    "replace_existing item requires track_id", code="invalid_request"
                )
            tid = str(raw_tid).strip()
            existing = project.track_by_id(tid)
            if existing is None:
                raise unknown_track(tid)
            if tid in seen_replace:
                raise CodedValueError(
                    f"duplicate replacement target: {tid}", code="duplicate_track_target"
                )
            seen_replace.add(tid)
            plans.append(
                PlannedImportItem(
                    staged=staged,
                    track_id=tid,
                    replace_existing=True,
                    label=raw_label or existing.label or tid,
                    role=existing.role,
                    speaker=raw_speaker or existing.speaker or tid,
                )
            )
        else:
            preferred = str(raw_tid) if raw_tid is not None else (raw_label or stem)
            tid = _unique_id(preferred, taken_ids)
            plans.append(
                PlannedImportItem(
                    staged=staged,
                    track_id=tid,
                    replace_existing=False,
                    label=raw_label or stem or tid,
                    role=role,
                    speaker=raw_speaker or _speaker_of(raw_label or stem, tid, taken_names),
                )
            )
    return plans


def _name_key(name: str) -> str:
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", name).casefold())


def _speaker_of(name: str, track_id: str, taken: set[str]) -> str:
    """Who speaks in a new file: its ID, or its name where the ID can't hold all the letters.

    Two files of one name are two people, so the second one is numbered. *taken* holds the
    names in use and gets this one.
    """
    shown = "".join(char for char in name if not is_hidden_char(char) or char.isspace())
    shown = unicodedata.normalize("NFC", " ".join(trim_name(shown).split()))
    if shown.isascii():
        return track_id
    speaker, n = shown, 2
    while _name_key(speaker) in taken:
        speaker, n = f"{shown} {n}", n + 1
    taken.add(_name_key(speaker))
    return speaker
