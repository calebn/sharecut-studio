"""Service mixin for reviewable pending chapter, ducking, and envelope proposals."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from podcast_mcp.edits.edit_reasons import (
    NL_CHAPTER_REASON,
    NL_DUCKING_REASON,
    NL_ENVELOPE_REASON,
)
from podcast_mcp.edits.pending_ops import (
    propose_chapter as domain_propose_chapter,
)
from podcast_mcp.edits.pending_ops import (
    propose_ducking as domain_propose_ducking,
)
from podcast_mcp.edits.pending_ops import (
    propose_envelope as domain_propose_envelope,
)
from podcast_mcp.models import DuckingProposal, EditDecision, EnvelopePoint

if TYPE_CHECKING:
    from podcast_mcp.services.app import ProjectWorkspace


class PendingOpsServiceMixin:
    """History-tracked proposal methods mixed into ``EditService``."""

    ws: ProjectWorkspace

    if TYPE_CHECKING:

        def _mutate_op(self, label: str, fn: Any, **kw: Any) -> Any: ...

    def propose_chapter(
        self,
        *,
        time: float,
        title: str,
        end: float | None = None,
        url: str | None = None,
        reason: str = NL_CHAPTER_REASON,
        author: str | None = None,
    ) -> EditDecision:
        """Propose a chapter marker as a pending decision without mutating ``chapters``."""
        params: dict[str, Any] = {"time": time, "title": title}
        if end is not None:
            params["end"] = end
        if url is not None:
            params["url"] = url
        return self._mutate_op(
            "propose chapter",
            lambda p: domain_propose_chapter(
                p,
                time=time,
                title=title,
                end=end,
                url=url,
                reason=reason,
                author=author,
            ),
            operation="propose_chapter",
            params=params,
        )

    def propose_ducking(
        self,
        *,
        proposal: DuckingProposal | None = None,
        track_ids: Sequence[str] | None = None,
        dialogue_track_ids: Sequence[str] | None = None,
        depth_db: float | None = None,
        reason: str = NL_DUCKING_REASON,
        author: str | None = None,
        **options: Any,
    ) -> EditDecision:
        """Propose music ducking as a pending decision without mutating envelopes."""
        return self._mutate_op(
            "propose ducking",
            lambda p: domain_propose_ducking(
                p,
                defaults=self.ws.effective_config(),
                proposal=proposal,
                track_ids=track_ids,
                dialogue_track_ids=dialogue_track_ids,
                depth_db=depth_db,
                reason=reason,
                author=author,
                **options,
            ),
            operation="propose_ducking",
            params={
                "track_ids": list(track_ids) if track_ids is not None else None,
                "dialogue_track_ids": (
                    list(dialogue_track_ids) if dialogue_track_ids is not None else None
                ),
                "depth_db": depth_db,
            },
        )

    def propose_envelope(
        self,
        *,
        track_id: str,
        points: Sequence[EnvelopePoint | Mapping[str, Any]],
        expected_points: Sequence[EnvelopePoint | Mapping[str, Any]] | None = None,
        reason: str = NL_ENVELOPE_REASON,
        author: str | None = None,
    ) -> EditDecision:
        """Propose a volume envelope change as a pending decision without mutating envelopes."""
        return self._mutate_op(
            "propose envelope",
            lambda p: domain_propose_envelope(
                p,
                track_id=track_id,
                points=points,
                expected_points=expected_points,
                reason=reason,
                author=author,
            ),
            operation="propose_envelope",
            params={"track_id": track_id, "point_count": len(points)},
        )
