"""Exact-range target: snapshot the geometry and media seals a range edit was made against, and
check they still hold (the cut modules below cut_application resolve a range from here)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping, Sequence
from contextlib import suppress
from functools import cached_property
from pathlib import Path

from podcast_mcp.edits.clip_range_seal import UNSENT_CLIP_FIELDS, clip_range_seal
from podcast_mcp.engines.clip_sources import resolve_clip_audio_path
from podcast_mcp.models import (
    Clip,
    ClipJoinMode,
    EpisodeProject,
    Track,
)
from podcast_mcp.models.editorial import ExactRangeTarget, RangeInterval
from podcast_mcp.models.video import RemoteCopy
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.fingerprint import stamped_sha256
from podcast_mcp.util.project_state import file_revision
from podcast_mcp.util.tracks import track_audio_path
from podcast_mcp.util.workspace_paths import resolve_under_workspace

WORDS_SCOPE = "selected_words"
"""``EditDecision.scope`` of a range chosen as words of the script, not drawn on a lane."""
_HEARD_SEC = 1e-5
# A fade this short is the seam a split, a cut, its pad or its Restore leaves, not one somebody
# drew. The longest is the fade in after a padded filler (``filler_post_pad_fade_in_max_ms``).
SEAM_FADE_MS = 120


class RangeChangedError(CodedError, ValueError):
    """The selected occurrences changed; the whole action needs reselection."""

    code = "range_changed"


class _BucketRecords:
    """A project's bucket copy records, by stored path and (built once, on demand) by
    resolved path."""

    def __init__(self, project: EpisodeProject) -> None:
        self._project = project
        self.stored = {
            s.path: s.storage.remote
            for s in project.sources
            if s.storage is not None and s.storage.remote is not None
        }

    @cached_property
    def resolved(self) -> dict[Path, RemoteCopy]:
        found: dict[Path, RemoteCopy] = {}
        for stored, remote in self.stored.items():
            with suppress(ValueError, OSError):
                found[resolve_under_workspace(self._project, stored)] = remote
        return found


def _bucket_identity(
    project: EpisodeProject, records: _BucketRecords, track: Track, source_id: str | None
) -> tuple[str, str] | None:
    """``(path, sha256)`` for an original with a bucket copy, when it is freed or still holds
    that copy's bytes: freeing and restoring it then keeps one seal. Otherwise ``None``, and
    the file on disk identifies the media."""
    if source_id:
        source = project.source_by_id(source_id)
        stored = source.path if source else None
    else:
        stored = track.media.path if track.media else None
    if not records.stored or stored is None:
        return None
    try:
        path = resolve_under_workspace(project, stored)
        remote = records.stored.get(stored) or records.resolved.get(path)
        if remote is None:
            return None
        held = stamped_sha256(path) == remote.sha256 if path.is_file() else remote.released
    except (ValueError, OSError):
        return None
    return (str(path), f"sha256:{remote.sha256}") if held else None


# What identifies each recording a track plays: its file and that file's revision.
LaneMedia = dict[str | None, tuple[str, object]]


def lane_media(project: EpisodeProject, track_id: str) -> LaneMedia:
    track = project.track_by_id(track_id)
    if track is None:
        raise RangeChangedError("Selected tracks changed. Select the range again.")
    one_clip_per_source = {c.source_id: c for c in project.clips if c.track_id == track_id}
    clips: list[Clip | None] = list(one_clip_per_source.values())
    media: LaneMedia = {}
    records = _BucketRecords(project)
    for clip in clips or [None]:
        source_id = clip.source_id if clip else None
        recorded = _bucket_identity(project, records, track, source_id)
        if recorded is not None:
            media[source_id] = recorded
            continue
        try:
            path = (
                resolve_clip_audio_path(project, track, clip)
                if clip
                else track_audio_path(project, track_id)
            )
            try:
                revision = file_revision(path)
            except OSError:
                revision = None
            media[source_id] = (str(path), revision)
        except (ValueError, OSError):
            media[source_id] = (str(track.media), None)
    return media


def media_seal(media: LaneMedia) -> str:
    raw = json.dumps(sorted(set(media.values()), key=str), sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def range_media_seal(project: EpisodeProject, track_id: str) -> str:
    return media_seal(lane_media(project, track_id))


def range_geometry(
    project: EpisodeProject, intervals: list[RangeInterval], track_ids: list[str]
) -> list[Clip]:
    if any(project.track_by_id(t) is None for t in track_ids):
        raise RangeChangedError("Selected tracks changed. Select the range again.")
    clips = list(project.clips)
    for tid in track_ids:
        track = project.track_by_id(tid)
        if (
            track
            and track.media
            and not track.timeline_empty
            and not any(c.track_id == tid for c in clips)
        ):
            duration = track.media.duration_sec
            if duration is not None and duration > 0:
                clips.append(
                    Clip(
                        id=f"clip_{tid}_full",
                        track_id=tid,
                        source_start=0,
                        source_end=duration,
                        timeline_start=0,
                    )
                )
    return sorted(
        (
            c.model_copy(deep=True)
            for c in clips
            if c.track_id in track_ids
            and any(c.timeline_start < r.end and c.timeline_end > r.start for r in intervals)
        ),
        key=lambda c: c.id,
    )


def selected_ranges(
    project: EpisodeProject, targets: Sequence[ExactRangeTarget]
) -> list[ExactRangeTarget]:
    """``targets`` as a client sent them, with the clip fields it does not send filled in.

    A client that knows of such fields adds the :func:`clip_range_seal` of each selected clip
    that has one to its track's media seal: ``<media>+<seal>.<seal>``, by clip id. They are
    filled in from ``project`` while those seals still hold. Otherwise the target stays as it
    was sent, and :func:`resolve_range` refuses it.
    """
    current = {clip.id: clip for clip in project.clips}

    def filled(clip: Clip) -> Clip:
        now = current[clip.id]
        missing = [f for f in UNSENT_CLIP_FIELDS if f not in clip.model_fields_set]
        return clip.model_copy(update={field: getattr(now, field) for field in missing}, deep=True)

    def with_unsent(target: ExactRangeTarget) -> ExactRangeTarget:
        media_seals = dict(target.media_seals)
        lanes = set()
        for track_id, sent in target.media_seals.items():
            media, sealed, seals = sent.partition("+")
            if not sealed:
                continue
            ids = sorted(c.id for c in target.clips if c.track_id == track_id and c.id in current)
            if seals == ".".join(filter(None, (clip_range_seal(current[i]) for i in ids))):
                media_seals[track_id] = media
                lanes.add(track_id)
        clips = [filled(c) if c.track_id in lanes and c.id in current else c for c in target.clips]
        return target.model_copy(update={"clips": clips, "media_seals": media_seals})

    return [with_unsent(target) for target in targets]


def resolve_range(project: EpisodeProject, target: ExactRangeTarget) -> ExactRangeTarget:
    for tid in target.track_ids:
        track = project.track_by_id(tid)
        if (
            track
            and track.media
            and not track.timeline_empty
            and track.media.duration_sec is None
            and not any(c.track_id == tid for c in project.clips)
        ):
            raise RangeChangedError(
                "Selected lane duration is unavailable. Select lanes with known media bounds."
            )
    actual = range_geometry(project, target.intervals, target.track_ids)
    if actual != sorted(target.clips, key=lambda c: c.id) or target.media_seals != {
        t: range_media_seal(project, t) for t in target.track_ids
    }:
        raise RangeChangedError("Selected audio changed. Select the range again.")
    return target.model_copy(update={"clips": actual}, deep=True)


def range_is_current(project: EpisodeProject, target: ExactRangeTarget) -> bool:
    try:
        resolve_range(project, target)
    except RangeChangedError:
        return False
    return True


def build_range_target(
    project: EpisodeProject, intervals: list[RangeInterval], track_ids: list[str]
) -> ExactRangeTarget:
    """Snapshot the existing geometry and file-revision seals for an exact edit."""
    return ExactRangeTarget(
        intervals=intervals,
        track_ids=track_ids,
        clips=range_geometry(project, intervals, track_ids),
        media_seals={tid: range_media_seal(project, tid) for tid in track_ids},
    )


# What a row describes, and its numbers: from, to and whatever else must match.
_Row = tuple[tuple[object, ...], tuple[float, ...]]


def _near(a: Sequence[float], b: Sequence[float]) -> bool:
    return len(a) == len(b) and all(abs(x - y) <= _HEARD_SEC for x, y in zip(a, b, strict=True))


def _clip_edges(clip: Clip, interval: RangeInterval) -> Iterator[_Row]:
    """The fades of ``clip`` heard in ``interval``, but for the ones a seam has."""
    length = interval.end - interval.start
    head, tail = clip.timeline_start - interval.start, interval.end - clip.timeline_end
    for side, depth, fade_ms, look in (
        ("in", head, clip.fade_in_ms, (clip.fade_in_curve, clip.join_in_mode)),
        ("out", tail, clip.fade_out_ms, (clip.fade_out_curve,)),
    ):
        plain = fade_ms <= SEAM_FADE_MS and ClipJoinMode.CROSSFADE not in look
        fade_sec = min(fade_ms / 1000, clip.timeline_end - clip.timeline_start)
        reaches = _HEARD_SEC - fade_sec < depth < length - _HEARD_SEC
        if reaches and not plain:
            yield (side, fade_ms, *look), (depth, depth)


def _heard(clips: Sequence[Clip], intervals: Sequence[RangeInterval]) -> list[_Row]:
    """What plays inside each interval, whatever clips a cut elsewhere left it in."""
    rows: list[_Row] = []
    for n, interval in enumerate(intervals):
        for clip in clips:
            lane = (n, clip.track_id, clip.source_id)
            scale = clip.time_scale
            for src_a, src_b, tl_a in clip.virtual_pieces():
                left = max(tl_a, interval.start)
                right = min(tl_a + (src_b - src_a) * scale, interval.end)
                if right - left <= _HEARD_SEC:
                    continue
                source, source_end = (src_a + (t - tl_a) / scale for t in (left, right))
                left, right = left - interval.start, right - interval.start
                look = (clip.gain_db, clip.auto_reduction, scale)
                rows.append((("plays", *lane, *look), (left, right, source - left / scale)))
                rows += (
                    (("muted", *lane, mute.model_dump_json()), (0.0, 0.0))
                    for mute in clip.mute_regions
                    if mute.start_s < source_end and mute.end_s > source
                )
                rows += (
                    (("bleed", *lane), (max(r.start_s, source), min(r.end_s, source_end)))
                    for r in (clip.bleed_restore.regions if clip.bleed_restore else ())
                    if r.start_s < source_end and r.end_s > source
                )
            rows += (((*lane, *key), at) for key, at in _clip_edges(clip, interval))
    return _joined(rows)


def _joined(rows: list[_Row]) -> list[_Row]:
    """``rows`` in order, with the ones that go on where the last one stopped made into one."""
    out: list[_Row] = []
    for key, (left, right, *rest) in sorted(rows, key=lambda row: (repr(row[0]), row[1])):
        if out and out[-1][0] == key:
            start, end, *before = out[-1][1]
            if abs(end - left) <= _HEARD_SEC and _near(before, rest):
                out[-1] = key, (start, right, *before)
                continue
        out.append((key, (left, right, *rest)))
    return out


def _same_audio(a: Sequence[_Row], b: Sequence[_Row]) -> bool:
    return len(a) == len(b) and all(
        x[0] == y[0] and _near(x[1], y[1]) for x, y in zip(a, b, strict=True)
    )


def plays_alike(a: Sequence[Clip], b: Sequence[Clip]) -> bool:
    """Whether the clips of two lanes play one recording alike, whatever is muted in them."""
    whole = [RangeInterval(start=0.0, end=1e9)]
    bare: dict[str, object] = {"track_id": "", "source_id": None, "mute_regions": []}
    plain = [[c.model_copy(update=bare) for c in clips] for clips in (a, b)]
    return _same_audio(*(_heard(clips, whole) for clips in plain))


def moved_range(
    project: EpisodeProject, target: ExactRangeTarget, intervals: list[RangeInterval]
) -> ExactRangeTarget | None:
    """``target`` at ``intervals``, or ``None`` unless the same audio plays there.

    Its media seals stay, so a recording that changed since still refuses it.
    """
    with suppress(RangeChangedError):
        clips = range_geometry(project, intervals, target.track_ids)
        if clips == target.clips and intervals == target.intervals:
            return target
        if _same_audio(_heard(target.clips, target.intervals), _heard(clips, intervals)):
            return target.model_copy(update={"intervals": intervals, "clips": clips})
    return None


def restored_range(
    project: EpisodeProject, target: ExactRangeTarget, start: float, end: float
) -> ExactRangeTarget | None:
    """``target`` where its own audio plays again in ``[start, end]``, which a Restore put back.

    ``None`` when that audio plays in more than one place: any of them could be the one meant.
    """
    first = target.intervals[0].start
    clip = min(target.clips, key=lambda c: (c.timeline_start, c.id), default=None)
    if clip is None:
        return None
    at = max(first, clip.timeline_start)
    source = clip.timeline_to_source(at)
    lane = [
        c
        for c in project.clips
        if (c.track_id, c.source_id) == (clip.track_id, clip.source_id)
        and source is not None
        and c.source_start <= source < c.source_end
    ]
    if source is None or len(lane) != 1:
        return None
    if (found := lane[0].source_to_timeline(source)) is None:
        return None
    intervals = [
        RangeInterval(start=max(0.0, i.start + found - at), end=i.end + found - at)
        for i in target.intervals
    ]
    if not any(i.start < end and i.end > start for i in intervals):
        return None
    return moved_range(project, target, intervals)


def sealed_again(
    project: EpisodeProject,
    target: ExactRangeTarget,
    before: Mapping[str, LaneMedia],
    now: Mapping[str, LaneMedia],
) -> ExactRangeTarget:
    """``target`` sealed again after an edit, unless that changed a recording the range plays.

    ``before`` and ``now`` are what its lanes played around the edit. A seal covers every
    recording on a lane, so an edit that adds or takes away another one changes it.
    """
    for tid in target.track_ids:
        if tid not in now or target.media_seals.get(tid) != media_seal(before.get(tid, {})):
            return target
    for clip in target.clips:
        recording = before[clip.track_id].get(clip.source_id)
        if recording is None or recording != now[clip.track_id].get(clip.source_id):
            return target
    # A range the edit cut into gets the new seals too: it still does not match the clips, and
    # does again once Restore puts its audio back.
    here = moved_range(project, target, target.intervals) or target
    seals = {tid: media_seal(now[tid]) for tid in target.track_ids}
    if here is target and seals == target.media_seals:
        return target
    return here.model_copy(update={"media_seals": seals})
