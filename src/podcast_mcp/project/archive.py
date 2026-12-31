"""A self-contained copy of a saved project: ``episode.sharecut``, the blobs it names, and
what a person did that is kept beside it.

Since 2.30 the project file holds only references to its words, so the file alone does not
open. This zip does: unzip it into an empty folder and open the ``episode.sharecut`` in it.
History is not included, so a suggestion that waits for approval is taken over as if it was
made just now, as Duplicate does.
"""

from __future__ import annotations

import contextlib
import json
import tempfile
from pathlib import Path

from podcast_mcp.models.agent_review_choice import keep_chosen_review
from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME
from podcast_mcp.models.episode_setup import without_align_sign_off
from podcast_mcp.models.history import ProjectHistory
from podcast_mcp.project.io import open_project, take_held_over
from podcast_mcp.project.object_store import OBJECTS_DIRNAME, ObjectStore
from podcast_mcp.project.transcript_objects import referenced_objects
from podcast_mcp.util.atomic_json import write_bytes_atomic, write_json_atomic
from podcast_mcp.util.project_state import project_commit_lock
from podcast_mcp.util.zip_stream import ZipMember, stored_zip_chunks

_KEPT_BESIDE_IT = (
    "transcript_context.yaml",
    "show_glossary.yaml",
    "artifacts/deliver/grounded_copy.json",
    "artifacts/transcript_refine_status.json",
)
"""The word list, the written show notes, and the transcript check that is done."""


def _beside_it(folder: Path, scratch: Path) -> list[ZipMember]:
    """Those files as they are now, copied to *scratch*: the commit lock doesn't cover them.

    One that is a link, or can't be read, is left out rather than failing the download.
    """
    members = []
    for number, name in enumerate(_KEPT_BESIDE_IT):
        copy = scratch / str(number)
        with contextlib.suppress(OSError):
            if not (folder / name).is_symlink():
                write_bytes_atomic(copy, (folder / name).read_bytes())
                members.append(ZipMember.of(name, copy))
    return members


def _without_history(project_file: Path, scratch: Path) -> ZipMember:
    """The project file as it opens without its ``history/`` folder."""
    data = json.loads(project_file.read_bytes())
    keep_chosen_review(data, project_file.parent)  # the download has no journal
    take_held_over(data, project_file)
    without_align_sign_off(data)
    data["history"] = ProjectHistory().model_dump(mode="json")
    copy = scratch / EPISODE_PROJECT_FILENAME
    write_json_atomic(copy, data, compact=True, ensure_ascii=False)
    return ZipMember.of(EPISODE_PROJECT_FILENAME, copy)


def project_archive(project_file: Path) -> tuple[bytes, float]:
    """The zip of the project as last saved, and when that file was saved (its mtime).

    The file and its blobs are read under the commit lock, so no commit or sweep can change
    them between the two. A project that does not open, or a blob that is missing or
    damaged, raises ``ProjectUnreadableError`` rather than producing a copy that would not
    open. Raises ``FileNotFoundError`` / ``OSError`` when the file cannot be read.
    """
    _, project = open_project(project_file)
    store = ObjectStore(project_file.parent)
    with project_commit_lock(project):
        saved = ZipMember.of(EPISODE_PROJECT_FILENAME, project_file)
        members = []
        for sha256 in sorted(referenced_objects(json.loads(project_file.read_bytes()))):
            store.get(sha256)
            members.append(ZipMember.of(f"{OBJECTS_DIRNAME}/{sha256}", store.path(sha256)))
        with tempfile.TemporaryDirectory() as scratch:
            folder = Path(scratch).resolve()
            members.insert(0, _without_history(project_file, folder))
            members += _beside_it(project_file.parent, folder)
            data = b"".join(stored_zip_chunks(members))
    return data, saved.mtime_ns / 1_000_000_000
