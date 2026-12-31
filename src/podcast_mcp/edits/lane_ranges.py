"""Move what a speaker split's lane plays in a stretch of the timeline to another lane."""

from __future__ import annotations

from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.join_splice_dsp import is_room_tone_pad_clip
from podcast_mcp.edits.speaker_split import LaneSpanMove, move_lane_span, split_lane
from podcast_mcp.engines.room_tone_pads import logged_pad_spans
from podcast_mcp.engines.session_timeline import clip_timeline_overlap_to_source
from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.intervals import intersect_intervals, merge_intervals

_EPS = 1e-6

Span = tuple[float, float]


def _refuse_other_audio(project: EpisodeProject, lane: str, clips: list[Clip]) -> None:
    """A take or an added sound has no copy on the other lanes. A cut's room tone stays put."""
    pads = logged_pad_spans(project, lane)
    added = {c.source_id for c in clips if not is_room_tone_pad_clip(c, lane, pad_spans=pads)}
    if added:
        raise CodedValueError(
            "This range also plays audio that is not part of the split. Select only words of the "
            "split recording, or drag that clip to the other track.",
            code="speaker_move_lane_span_take"
            if added & project.editorial.accepted_take_sources()
            else "speaker_move_lane_span_other_audio",
        )


def line_spans(project: EpisodeProject, lane: str, start: float, end: float) -> list[Span]:
    """The seconds of the split recording that ``lane`` plays between two times.

    What cuts took out in between belongs to the line, unless it plays somewhere else now.
    """

    def during(clips: list[Clip]) -> list[tuple[Clip, float, float]]:
        times = [(c, max(start, c.timeline_start), min(end, c.timeline_end)) for c in clips]
        return [(clip, a, b) for clip, a, b in times if b > a + _EPS]

    plays = split_lane(project, lane)
    _refuse_other_audio(project, lane, [clip for clip, _, _ in during(list(plays.others))])
    found = [clip_timeline_overlap_to_source(*at) for at in during(plays.clips)]
    if not (played := merge_intervals([span for span in found if span is not None], gap=_EPS)):
        raise CodedValueError(
            "The track plays nothing of the split recording in this range. Select some of its words.",
            code="speaker_move_lane_span_timeline",
        )
    own = project.equivalent_source_ids(lane, None)
    elsewhere = [
        (clip.source_start, clip.source_end)
        for clip in [*plays.clips, *(c for c in project.clips if c.source_id)]
        if clip.source_id in own
    ]
    spans = played[:1]
    for span in played[1:]:
        cut = (spans[-1][1], span[0])
        if any(b - a > _EPS for a, b in intersect_intervals([cut], elsewhere)):
            spans.append(span)
        else:
            spans[-1] = (spans[-1][0], span[1])
    return spans


def move_lane_range(
    project: EpisodeProject,
    from_lane: str,
    to_lane: str,
    start: float,
    end: float,
    *,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """:func:`move_lane_span` for what plays between two times of the timeline."""
    spans = line_spans(project, from_lane, start, end)
    moved = [
        move_lane_span(project, LaneSpanMove(from_lane, to_lane, *span), defaults=defaults)
        for span in spans
    ]
    first, last = moved[0], moved[-1]
    ends = {key: last["mute_region"][key] for key in ("end_s", "fade_in_ms")}
    return {
        **first,
        "source_end": last["source_end"],
        "mute_region": {**first["mute_region"], **ends},
        "words_moved": sum(result["words_moved"] for result in moved),
    }
