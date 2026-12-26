"""An assistant's held copy or get-back of originals: what the host is asked for, what the card
says, and that the episode still uses the same bucket when it is approved.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.restore_on_demand import fetchable_paths
from podcast_mcp.services.media.storage_profiles import ByoProfileStore
from podcast_mcp.services.media.storage_summary import tally_of, uncopied
from podcast_mcp.services.media.storage_sync import StorageSyncError, byo_target, location_of
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.size_text import size_text

TransferDirection = Literal["copy", "fetch"]

TARGET_CHANGED = (
    "This episode's bucket is no longer the one this was asked for, or can't be used on this "
    "computer. Reject it and ask again, or do it yourself."
)


class HeldTransfer:
    """The ``TransferOriginals`` payload, its check at approval and its card."""

    @staticmethod
    def plan(project_path: str, direction: TransferDirection) -> dict[str, Any] | None:
        """The ``TransferOriginals`` payload, or ``None`` when there is nothing to fetch.

        Refuses as the transfer itself would when the project has no bucket this computer can use.
        """
        project = ProjectWorkspace.open(project_path, adopt=False).project
        store = ByoProfileStore()
        profile, config = byo_target(project.storage, store, None)
        if direction == "copy":
            tally = uncopied(project, store)
        elif paths := fetchable_paths(project, store):
            tally = tally_of(project, store, paths)
        else:
            return None
        return {
            "direction": direction,
            "profile": profile,
            "bucket_id": location_of(config).bucket_id(),
            "files": tally["count"],
            "bytes": tally["bytes"],
        }

    @staticmethod
    def check_target(project: EpisodeProject, payload: Mapping[str, Any]) -> None:
        """Refuse with ``storage_target_changed`` unless the profile and bucket are the asked ones."""
        try:
            profile, config = byo_target(project.storage, ByoProfileStore(), None)
        except StorageSyncError as exc:
            raise CodedValueError(TARGET_CHANGED, code="storage_target_changed") from exc
        if (profile, location_of(config).bucket_id()) != (payload["profile"], payload["bucket_id"]):
            raise CodedValueError(TARGET_CHANGED, code="storage_target_changed")

    @staticmethod
    def summary(payload: Mapping[str, Any]) -> str:
        count, profile = payload["files"], payload["profile"]
        originals = f"{count} original{'' if count == 1 else 's'} ({size_text(payload['bytes'])})"
        if payload["direction"] == "fetch":
            return f'Fetch {originals} from "{profile}"'
        if not count:
            return f'Check the copies in "{profile}" and copy anything new'
        return f'Copy {originals} to "{profile}"'

    @staticmethod
    def details(payload: Mapping[str, Any]) -> list[str]:
        if payload["direction"] == "fetch":
            return [
                "Fetches every original that is only in your bucket when you approve; the count is "
                "from when this was asked.",
                "Never replaces a file on this computer.",
            ]
        return [
            "Copies every original not in your bucket yet; the count is from when this was asked.",
            "ShareCut has no command that removes them from the bucket. Nothing on this computer is "
            "deleted.",
        ]
