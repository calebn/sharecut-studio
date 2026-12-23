"""A self-contained copy of a saved project: ``episode.sharecut`` and the blobs it names.

Since 2.30 the project file holds only references to its words, so the file alone does not
open. This zip does: unzip it into an empty folder and open the ``episode.sharecut`` in it.
History is not included, matching what the raw file download held.
"""

from __future__ import annotations

import json
from pathlib import Path

from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME
from podcast_mcp.project.io import open_project
from podcast_mcp.project.object_store import OBJECTS_DIRNAME, ObjectStore
from podcast_mcp.project.transcript_objects import referenced_objects
from podcast_mcp.util.project_state import project_commit_lock
from podcast_mcp.util.zip_stream import ZipMember, stored_zip_chunks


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
        members = [saved]
        for sha256 in sorted(referenced_objects(json.loads(project_file.read_bytes()))):
            store.get(sha256)
            members.append(ZipMember.of(f"{OBJECTS_DIRNAME}/{sha256}", store.path(sha256)))
        data = b"".join(stored_zip_chunks(members))
    return data, saved.mtime_ns / 1_000_000_000
