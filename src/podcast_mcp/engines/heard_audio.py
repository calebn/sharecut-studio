from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping, Sequence

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.clip_origin import origin_resolver
from podcast_mcp.engines.clips_ops import MuteIndex, crossfade_borrow_sec
from podcast_mcp.engines.mute_regions import IgnoredWordRegions, ignored_word_regions
from podcast_mcp.engines.play_audit import mix_gains, premix_is_stale, premix_path, stem_is_fresh
from podcast_mcp.engines.session_timeline import clip_source_at_timeline
from podcast_mcp.engines.timed_pieces import expand_timed_pieces
from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.hashing import short_digest

_WHOLE_RECORDING_SEC = 1e9
_TOLERANCE_SEC = 0.001

Span = tuple[float, float]


def merge_spans(spans: Iterable[Span]) -> tuple[Span, ...]:
    out: list[Span] = []
    for start, end in sorted(spans):
        if end <= start:
            continue
        if out and start <= out[-1][1] + 1e-6:
            out[-1] = out[-1][0], max(out[-1][1], end)
        else:
            out.append((start, end))
    return tuple(out)


def without_spans(span: Span, silent: Iterable[Span]) -> Iterator[Span]:
    start, end = span
    for low, high in merge_spans(silent):
        if high <= start or low >= end:
            continue
        if low > start:
            yield start, low
        start = max(start, high)
    if end > start:
        yield start, end


def lane_spans(
    project: EpisodeProject, clips: list[Clip], mutes: MuteIndex, ignored: IgnoredWordRegions
) -> Iterator[tuple[Clip, Span]]:
    pieces = expand_timed_pieces(sorted(clips, key=lambda c: c.timeline_start))[0]
    borrow = [0.0] * (len(pieces) + 1)
    for index in range(1, len(pieces)):
        borrow[index] = crossfade_borrow_sec(project, pieces[index - 1], pieces[index], mutes)
    for index, clip in enumerate(pieces):
        silent = [
            (r.start_s + r.fade_out_ms / 1000, r.end_s - r.fade_in_ms / 1000)
            for r in [*clip.mute_regions, *ignored.for_render(clip)]
            if r.gain_db is None
        ]
        played = (
            clip.source_start - borrow[index] / clip.time_scale,
            clip.source_end + borrow[index + 1] / clip.time_scale,
        )
        for span in without_spans(played, silent):
            yield clip, span


def source_key(project: EpisodeProject, track_id: str, source_id: str | None) -> str:
    source = None if source_id is None else project.source_by_id(source_id)
    names = () if source_id is None else project.equivalent_source_ids(track_id, source_id)
    if source is not None and None not in names:
        path = source.path
    else:
        track = project.track_by_id(track_id)
        path = track.media.path if track is not None and track.media is not None else ""
    return short_digest(json.dumps([track_id, path]), 64)


def _within_window(clip: Clip, span: Span, window: Span) -> Span:
    low, high = (clip_source_at_timeline(clip, at) for at in window)
    return max(span[0], low), min(span[1], high)


def heard_pieces(project: EpisodeProject) -> Iterator[tuple[Clip, Span]]:
    with batch_scope():
        mutes = MuteIndex(project)
        ignored = ignored_word_regions(project)
        for track in project.tracks:
            if track.muted:
                continue
            clips = [c for c in project.clips if c.track_id == track.id]
            yield from lane_spans(project, clips, mutes, ignored)


def heard_spans(project: EpisodeProject, window: Span | None = None) -> dict[str, list[Span]]:
    spans: dict[str, list[Span]] = {}
    with batch_scope():
        origin = origin_resolver(project)
        origins = {origin(clip) for clip in project.clips}
        placed = {clip.track_id for clip in project.clips}
        for track in project.tracks:
            if track.muted or track.id in placed:
                continue
            if track.media and not track.timeline_empty and track.id not in origins:
                key = source_key(project, track.id, None)
                spans.setdefault(key, []).append((0.0, _WHOLE_RECORDING_SEC))
        for clip, span in heard_pieces(project):
            key = source_key(project, origin(clip), clip.source_id)
            heard = span if window is None else _within_window(clip, span, window)
            spans.setdefault(key, []).append(heard)
    return {key: list(merge_spans(found)) for key, found in spans.items()}


def recording_spans(
    project: EpisodeProject, heard: Mapping[str, Iterable[Sequence[float]]]
) -> dict[str, tuple[Span, ...]]:
    track_ids = [track.id for track in project.tracks]
    recordings: list[tuple[str, list[str], str | None]] = [
        (f"track:{track.id}", [track.id], None) for track in project.tracks if track.media
    ]
    recordings += [(f"source:{source.id}", track_ids, source.id) for source in project.sources]
    out: dict[str, tuple[Span, ...]] = {}
    for ref, owners, source_id in recordings:
        keys = {source_key(project, track_id, source_id) for track_id in owners}
        out[ref] = merge_spans((start, end) for key in keys for start, end in heard.get(key, ()))
    return out


def heard_within(
    published: Mapping[str, Iterable[Sequence[float]]],
    shared: Mapping[str, Iterable[Sequence[float]]],
) -> bool:
    return all(
        high - low <= _TOLERANCE_SEC
        for key, spans in published.items()
        for start, end in spans
        for low, high in without_spans((start, end), [(a, b) for a, b in shared.get(key, ())])
    )


def premix_matches_timeline(project: EpisodeProject, defaults: EffectiveConfig) -> bool:
    return (
        premix_path(project).is_file()
        and not premix_is_stale(project, defaults)
        and all(stem_is_fresh(project, tid, defaults=defaults) for tid in mix_gains(project))
    )
