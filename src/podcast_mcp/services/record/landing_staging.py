"""Staged-session and start-of-episode guards for landing and discard."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from podcast_mcp.edits.insert_anchor import (
    pending_anchor_holder,
)
from podcast_mcp.edits.session_suggestions import (
    session_suggestion_for,
    stage_comments,
    staged_comment_ids,
)
from podcast_mcp.models import (
    EpisodeProject,
    InsertAnchor,
    StagedComment,
)
from podcast_mcp.services.record.landing_base import LandingBase
from podcast_mcp.services.record.landing_errors import (
    InsertAnchorTakenError,
    SessionSuggestionClosedError,
    TakeNotLastError,
)
from podcast_mcp.services.record.landing_math import (
    record_source_prefix,
)
from podcast_mcp.services.record.landing_place import (
    closed_message,
)
from podcast_mcp.services.record.landing_start import (
    close_start_tail,
    is_start_session,
)
from podcast_mcp.services.record.live_comments_results import LiveCommentRow
from podcast_mcp.services.record.state import (
    RecordSnapshot,
)


class LandingStaging(LandingBase):
    def _close_start_tail(self, project: EpisodeProject, extent_before: float) -> bool:
        """After dropping clips of a session that starts the episode, take back the time they filled."""
        if not is_start_session(project, self.session_id):
            return False
        defaults = self.workspace.effective_config()
        closed = close_start_tail(
            project,
            self.session_id,
            extent_before,
            defaults=defaults,
            keep_comment_ids=self._own_comment_ids(self._snapshot()),
        )
        return closed

    def _require_last_take(self, project: EpisodeProject, take: int) -> None:
        """A session that starts the episode gives time back only from its end, so only its last take can go."""
        if not is_start_session(project, self.session_id):
            return
        prefix = record_source_prefix(self.session_id)
        later = {
            int(found.group(1))
            for clip in project.clips
            if (clip.source_id or "").startswith(prefix)
            and (found := re.match(r"(\d+)-", (clip.source_id or "")[len(prefix) :]))
            and int(found.group(1)) > take
        }
        if later:
            raise TakeNotLastError(
                f"Take {take} is not the last take of this session, which starts the episode, so "
                f"discarding it would leave a hole before take {min(later)}. Discard the later "
                "takes first, or undo back to before them."
            )

    def _own_comment_ids(self, snap: RecordSnapshot) -> set[str]:
        """Every live comment of this room; they sit inside its own audio, so a start gap leaves them."""
        return {
            comment_id
            for take in snap.takes
            for comment_id in self._comments.ids_for_take(self.session_id, take.take_index)
        }

    def _suggestion_closed(self) -> bool:
        suggestion = session_suggestion_for(self.workspace.project, self.session_id)
        return suggestion is not None and suggestion.status != "pending"

    def _refuse_closed(self, refuse: bool) -> None:
        if not refuse:
            return
        suggestion = session_suggestion_for(self.workspace.project, self.session_id)
        if suggestion is not None:
            raise SessionSuggestionClosedError(closed_message(suggestion))

    def _refuse_taken_anchor(self, project: EpisodeProject, anchor: InsertAnchor | None) -> None:
        holder = (
            pending_anchor_holder(project, anchor, self.session_id) if anchor is not None else None
        )
        if holder is not None:
            raise InsertAnchorTakenError(
                f"Session {holder.session_number} is already staged at this spot. "
                "Accept or skip it first, or record at another spot."
            )

    def _unstaged_comments(
        self, rows: list[LiveCommentRow], copied: Sequence[Mapping[str, Any]]
    ) -> list[LiveCommentRow]:
        """Live comments a staged land still has to hold: their take has a staged segment, they do not."""
        suggestion = session_suggestion_for(self.workspace.project, self.session_id)
        held = staged_comment_ids(suggestion) if suggestion is not None else set()
        takes = {take.take_index for take in suggestion.takes} if suggestion is not None else set()
        takes |= {int(item["take_index"]) for item in copied}
        return [
            row
            for row in rows
            if str(row["comment_id"]) not in held and int(row["take_index"]) in takes
        ]

    def _hold_comments(
        self,
        project: EpisodeProject,
        rows: list[LiveCommentRow],
        offsets: Mapping[int, float],
        anchor_s: float,
    ) -> list[dict[str, Any]]:
        suggestion = session_suggestion_for(project, self.session_id)
        if suggestion is None:
            return []
        held = staged_comment_ids(suggestion)
        fresh = [row for row in rows if str(row["comment_id"]) not in held]
        stage_comments(
            suggestion,
            [
                (
                    int(row["take_index"]),
                    StagedComment(
                        id=str(row["comment_id"]),
                        body=str(row["body"]),
                        author=str(row["author"]),
                        visibility="hosts" if row.get("visibility") == "hosts" else None,
                        recording_ms=int(row["recording_ms"]),
                        timeline_offset_s=max(
                            offsets.get(int(row["take_index"]), 0.0) - anchor_s, 0.0
                        ),
                    ),
                )
                for row in fresh
            ],
        )
        after = staged_comment_ids(suggestion)
        return [
            {"id": str(row["comment_id"]), "take_index": int(row["take_index"])}
            for row in fresh
            if str(row["comment_id"]) in after
        ]
