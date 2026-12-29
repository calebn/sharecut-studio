"""What keeps an assistant from replacing a file that nothing can bring back.

A writer that picks its own output name either rebuilds what the project already says (stems,
caches, reports), or takes a free name, or calls ``refuse_agent_replace`` on the name first.
"""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path

from podcast_mcp.engines.speaker_id import list_profiles
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.actor import must_ask
from podcast_mcp.models.irreversible import IRREVERSIBLE, Effect
from podcast_mcp.util.atomic_file import name_taken
from podcast_mcp.util.coded_error import CodedPermissionError


def refuse_agent_replace(path: Path, instead: str) -> None:
    if must_ask(Effect.REPLACE_FILE) and name_taken(path):
        raise CodedPermissionError(
            f"{path} is already there, and an assistant does not replace it: "
            f"{IRREVERSIBLE[Effect.REPLACE_FILE]}. Nothing was changed. {instead}",
            code="actor_not_permitted",
        )


def refuse_agent_voiceprint(
    project: EpisodeProject, wanted: Collection[tuple[str | None, str]]
) -> None:
    """Keep a voiceprint made from a range someone picked: nothing else records the range.

    ``wanted`` holds the (speaker, track) pairs about to be enrolled.
    """
    if not must_ask(Effect.REPLACE_FILE):
        return  # list_profiles raises on a damaged profile, which a person's enroll replaces.
    for row in list_profiles(project):
        if row["source_start"] is not None and (row["speaker_id"], row["track_id"]) in wanted:
            refuse_agent_replace(
                Path(row["path"]),
                f"It is {row['speaker_id']}'s voice from {row['source_start']:.2f} to "
                f"{row['source_end']:.2f} s of {row['track_id']}. Use another speaker id, or ask "
                "the host to enroll it.",
            )
