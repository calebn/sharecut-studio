"""Keep the share links of an episode whose folder was moved outside the app."""

from __future__ import annotations

import logging
from pathlib import Path

from podcast_mcp.services.collaboration.review_shares import shares_path_for_workspace
from podcast_mcp.services.collaboration.share_registry import get_share_registry
from podcast_mcp.services.collaboration.share_rows import read_rows

log = logging.getLogger(__name__)


def follow_moved_episode(old_file: Path, new_file: Path) -> bool:
    """Point the links of ``old_file``'s folder at the one ``new_file`` is in; say if any went.

    Only when the old file is gone and the new folder lists every one of its links: a copy
    takes none over while the episode it was made of is there, nor does another episode, nor a
    copy from before the last link was made, since who may open a link is saved in the folder.
    A failure leaves the links as they were and never keeps the episode from opening.
    """
    old, new = old_file.parent, new_file.parent
    try:
        if old == new or old_file.exists():
            return False
        registry = get_share_registry()
        links = {row["id"] for row in registry.list_active_for_workspace(str(old))}
        links |= {row["id"] for row in registry.list_pending(str(old))}  # Undo brings these back
        listed = {row.get("id") for row in read_rows(shares_path_for_workspace(new))} - {None}
        return bool(links) and links <= listed and registry.rebase_workspace(str(old), str(new)) > 0
    except Exception:
        log.warning("Could not carry share links along to a found episode", exc_info=True)
        return False
