"""A self-contained copy of a saved project: ``episode.sharecut`` and the blobs it names.

Since 2.28 the project file holds only references to its words, so the file alone does not
open. This zip does: unzip it into an empty folder and open the ``episode.sharecut`` in it.
History is not included, matching what the raw file download held.
"""

from __future__ import annotations

import io
import json
import os
import zipfile
from pathlib import Path

from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME
from podcast_mcp.project.object_store import OBJECTS_DIRNAME, ObjectStore
from podcast_mcp.project.store import ProjectStore
from podcast_mcp.project.transcript_objects import referenced_objects
from podcast_mcp.util.project_state import project_commit_lock


def project_archive(project_file: Path) -> tuple[bytes, float]:
    """The zip of the project as last saved, and when that file was saved (its mtime).

    The file and its blobs are read under the commit lock, so no commit or sweep can change
    them between the two. A project that does not open, or a blob that is missing or
    damaged, raises ``ProjectUnreadableError`` rather than producing a copy that would not
    open. Raises ``FileNotFoundError`` / ``OSError`` when the file cannot be read.
    """
    project = ProjectStore(project_file).load()
    store = ObjectStore(project_file.parent)
    buffer = io.BytesIO()
    with project_commit_lock(project), zipfile.ZipFile(buffer, "w") as archive:
        with project_file.open("rb") as handle:
            data = handle.read()
            saved_at = os.fstat(handle.fileno()).st_mtime
        archive.writestr(EPISODE_PROJECT_FILENAME, data, compress_type=zipfile.ZIP_DEFLATED)
        for sha256 in sorted(referenced_objects(json.loads(data))):
            store.get(sha256)
            archive.writestr(f"{OBJECTS_DIRNAME}/{sha256}", store.path(sha256).read_bytes())
    return buffer.getvalue(), saved_at
