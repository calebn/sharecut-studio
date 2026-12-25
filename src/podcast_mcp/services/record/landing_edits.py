"""Land a take that arrives after the session was edited where the edits put it."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.record_placement import ClipSpan
from podcast_mcp.edits.session_cuts import (
    FollowedTake,
    SessionEdits,
    edits_since,
    keep_followed,
)
from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.services.record.landing_math import record_source_id, record_source_prefix
from podcast_mcp.services.record.landing_plan import LandInputs
from podcast_mcp.services.record.landing_spans import clip_spans_for
from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID

SpansFor = Callable[[float], list[ClipSpan]]


@dataclass(frozen=True)
class LandedEdits:
    """What was done to a session's landed takes, for the files that arrive later."""

    project: EpisodeProject
    since: SessionEdits
    takes: frozenset[int]
    defaults: EffectiveConfig

    def follow(
        self, track_id: str, source_id: str, spans: Sequence[ClipSpan], take: int
    ) -> FollowedTake | None:
        """None for a take nobody has landed yet: it lands where it was recorded."""
        if take not in self.takes:
            return None
        return self.since.follow(self.project, track_id, source_id, spans, defaults=self.defaults)

    def spans_for(self, spans_for: SpansFor, take: int) -> SpansFor:
        def followed(duration_s: float) -> list[ClipSpan]:
            spans = spans_for(duration_s)
            found = self.follow("", "", spans, take)
            if found is None:
                return spans
            return [ClipSpan(c.source_start, c.source_end, c.timeline_start) for c in found.clips]

        return followed


def session_edits(
    project: EpisodeProject,
    inputs: LandInputs,
    session_id: str,
    arriving: Collection[str],
    *,
    defaults: EffectiveConfig,
) -> LandedEdits | None:
    """None before the first land, for a session placed into a range, or when it can't be told.

    The source ids *arriving* may be on the timeline already, from before. They don't say where
    they belong themselves.
    """
    if inputs.snap.target.kind not in ("end", "start"):
        return None
    playing = {clip.source_id for clip in project.clips}
    if not any(
        (source_id or "").startswith(record_source_prefix(session_id)) for source_id in playing
    ):
        return None
    recorded: dict[str, list[ClipSpan]] = {}
    people: dict[str, list[str]] = {HOST_PARTICIPANT_ID: []}
    takes = set()
    for row in inputs.segments:
        person, take = str(row["participant_id"]), int(row["take_index"])
        source_id = record_source_id(session_id, take, person, int(row["segment_index"]))
        source = project.source_by_id(source_id)
        if source is None or source.duration_sec is None or take not in inputs.offsets:
            continue
        spans_for = clip_spans_for(
            inputs.snap.takes, take, int(row.get("join_offset_ms") or 0), inputs.offsets[take]
        )
        takes.add(take)  # Also one that was cut whole: Restore can bring it back.
        if source_id in arriving:
            continue
        recorded[source_id] = spans_for(source.duration_sec)
        people.setdefault(person, []).append(source_id)
    since = edits_since(project, recorded, list(people.values()), defaults=defaults)
    return None if since is None else LandedEdits(project, since, frozenset(takes), defaults)


def follow_edits(items: Iterable[dict[str, Any]], edits: LandedEdits | None) -> None:
    """Give each copied file of a take that is already there its place after the edits."""
    if edits is None:
        return
    for item in items:
        take, recorded = int(item["take_index"]), item["recorded_spans_for"]
        item["spans_for"] = edits.spans_for(recorded, take)
        item["spans"] = item["spans_for"](float(item["duration_s"]))
        item["edits"] = edits


def finish_followed(
    project: EpisodeProject,
    item: Mapping[str, Any],
    track_id: str,
    source_id: str,
    clips: Sequence[Clip],
) -> None:
    """After placing *item*: the fades of its cuts, and what Restore needs."""
    edits: LandedEdits | None = item.get("edits")
    if edits is None:
        return
    spans = item["recorded_spans_for"](float(item["duration_s"]))
    take = edits.follow(track_id, source_id, spans, int(item["take_index"]))
    if take is not None:
        keep_followed(project, track_id, clips, take)
