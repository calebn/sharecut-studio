"""Source-anchored live timestamp mentions inside comment and reply text (#3127)."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import NamedTuple, Protocol

from podcast_mcp.edits.comment_anchor_points import (
    anchor_interval_to_sources,
    resolve_point_anchors,
)
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import (
    CommentReply,
    CommentSourceAnchor,
    CommentTimeMention,
    EpisodeProject,
)


class _RemappedIntervalLike(Protocol):
    @property
    def start(self) -> float: ...


# Match standalone m:ss, mm:ss, or h:mm:ss timestamps; reject AM/PM, decimals,
# version numbers, and colon-adjacent strings (e.g. URLs/ports).
_TIMESTAMP_RE = re.compile(
    r"(?<![\w.:/])"
    r"(?:(?P<hours>\d{1,2}):(?P<h_minutes>[0-5]\d):(?P<h_seconds>[0-5]\d)"
    r"|(?P<minutes>\d{1,2}):(?P<seconds>[0-5]\d))"
    r"(?![\w:/]|\.\d)"
    r"(?!\s*[ap]\.?m\.?(?!\w))",
    re.IGNORECASE,
)


def _match_seconds(match: re.Match[str]) -> float:
    hours_raw = match.group("hours")
    if hours_raw is not None:
        hours = int(hours_raw)
        minutes = int(match.group("h_minutes"))
        seconds = int(match.group("h_seconds"))
        return float(hours * 3600 + minutes * 60 + seconds)
    minutes = int(match.group("minutes"))
    seconds = int(match.group("seconds"))
    return float(minutes * 60 + seconds)


def _mention_matches_text(
    mention: CommentTimeMention, body: str, reply_bodies: Mapping[str, str]
) -> bool:
    target = body if mention.reply_id is None else reply_bodies.get(mention.reply_id)
    if target is None or mention.char_end > len(target):
        return False
    return target[mention.char_start : mention.char_end] == mention.original_text


class TypedTime(NamedTuple):
    """Where a time typed in a text is, the audio that it names, and whether that was cut."""

    sec: float
    anchors: list[CommentSourceAnchor]
    audio_removed: bool = False


def extract_comment_time_mentions(
    project: EpisodeProject,
    body: str,
    *,
    timeline: SessionTimeline | None = None,
    reply_id: str | None = None,
    known: Sequence[CommentTimeMention] = (),
    look_up: Callable[[float], TypedTime] | None = None,
) -> list[CommentTimeMention]:
    """Parse standalone timestamps in ``body`` and keep those backed by source audio.

    A time that the text had before its edit, one of ``known``, stays at the audio it names.
    With ``look_up`` they are times of another show, which it takes to those of ``project``.
    """
    if not body:
        return []
    if look_up is None:
        tl = timeline or SessionTimeline(project)

        def look_up(sec: float) -> TypedTime:
            return TypedTime(
                sec, anchor_interval_to_sources(project, sec, None, track_ids=[], timeline=tl)
            )

    mentions: list[CommentTimeMention] = []
    left = list(known)
    for match in _TIMESTAMP_RE.finditer(body):
        same = next((row for row in left if row.original_text == match.group(0)), None)
        if same is not None:
            left.remove(same)
            span = {"char_start": match.start(), "char_end": match.end()}
            mentions.append(same.model_copy(update=span))
            continue
        sec, anchors, removed = look_up(_match_seconds(match))
        if not anchors and not removed:
            continue
        mentions.append(
            CommentTimeMention(
                char_start=match.start(),
                char_end=match.end(),
                original_text=match.group(0),
                reply_id=reply_id,
                timeline_sec=sec,
                audio_removed=removed,
                source_anchors=anchors,
            )
        )
    return mentions


def resolve_comment_time_mentions(
    tl: SessionTimeline,
    body: str,
    replies: Sequence[CommentReply],
    mentions: Sequence[CommentTimeMention],
) -> list[CommentTimeMention]:
    """Project valid ``mentions`` onto the current ``SessionTimeline``."""
    if not mentions:
        return []
    reply_bodies = {reply.id: reply.body for reply in replies}
    resolved: list[CommentTimeMention] = []
    for mention in mentions:
        if not _mention_matches_text(mention, body, reply_bodies):
            continue
        if not mention.source_anchors:
            resolved.append(mention)
            continue
        new_sec = resolve_point_anchors(tl, mention.source_anchors, mention.timeline_sec)
        if new_sec is not None:
            if mention.audio_removed or mention.timeline_sec != new_sec:
                resolved.append(
                    mention.model_copy(update={"timeline_sec": new_sec, "audio_removed": False})
                )
            else:
                resolved.append(mention)
        elif not mention.audio_removed:
            resolved.append(mention.model_copy(update={"audio_removed": True}))
        else:
            resolved.append(mention)
    return resolved


def remap_removed_mentions_for_cut(
    mentions: Sequence[CommentTimeMention],
    cuts: Sequence[tuple[float, float]],
    remap_interval: Callable[[float, float | None, float, float], _RemappedIntervalLike | None],
) -> list[CommentTimeMention]:
    """Pin removed time mentions at the cut point and shift later/existing pins across cuts."""
    if not mentions or not cuts:
        return list(mentions)

    out = list(mentions)
    for cut_start, cut_end in sorted(cuts, key=lambda r: r[0], reverse=True):
        next_out: list[CommentTimeMention] = []
        for mention in out:
            remapped = remap_interval(mention.timeline_sec, None, cut_start, cut_end)
            if remapped is None:
                if mention.source_anchors or mention.audio_removed:
                    next_out.append(
                        mention.model_copy(
                            update={"timeline_sec": max(0.0, cut_start), "audio_removed": True}
                        )
                    )
                else:
                    next_out.append(mention)
            else:
                next_out.append(mention.model_copy(update={"timeline_sec": remapped.start}))
        out = next_out
    return out


MentionKey = tuple[str, str | None, int, int]


def reanchor_mentions_for_replace(
    project: EpisodeProject,
    tl: SessionTimeline,
    body: str,
    replies: Sequence[CommentReply],
    mentions: Sequence[CommentTimeMention],
    *,
    comment_id: str = "",
    touched_mention_keys: Collection[MentionKey] | None = None,
) -> list[CommentTimeMention]:
    """Rebind replaced ``mentions`` onto replacement audio at their remapped timeline position."""
    if not mentions:
        return []
    reply_bodies = {reply.id: reply.body for reply in replies}
    out: list[CommentTimeMention] = []
    for mention in mentions:
        if not _mention_matches_text(mention, body, reply_bodies):
            continue
        if not (mention.source_anchors or mention.audio_removed):
            out.append(mention)
            continue
        new_sec = resolve_point_anchors(tl, mention.source_anchors, mention.timeline_sec)
        if new_sec is not None:
            out.append(
                mention.model_copy(update={"timeline_sec": new_sec, "audio_removed": False})
                if mention.audio_removed or mention.timeline_sec != new_sec
                else mention
            )
            continue
        key: MentionKey = (comment_id, mention.reply_id, mention.char_start, mention.char_end)
        should_rebind = (
            key in touched_mention_keys
            if touched_mention_keys is not None
            else not mention.audio_removed
        )
        if not should_rebind:
            out.append(mention)
            continue
        anchors = anchor_interval_to_sources(
            project,
            mention.timeline_sec,
            None,
            track_ids=[],
            timeline=tl,
        )
        out.append(
            mention.model_copy(
                update={
                    "source_anchors": anchors,
                    "audio_removed": not anchors,
                }
            )
        )
    return out
