"""Reuse of an apply-time cut verdict (#1958).

Checking a source remove for approval observes the neighbourhood of the cut (peer speech,
acoustic edges, pauses) and then checks the written result. That is nearly all the cost of an
approval, and it depends on the audio, words, configuration and clips near the cut, and on
each track's whole-track level profile before the batch (the batch-base profile, #2357). The key
hashes the audio, words, configuration and clips near the cut and a digest of that base profile
(``base_profile``, from ``cut_proof.BatchBase.stamp``: a digest of the inputs of that profile,
built without decoding audio), so an entry made under a base whose inputs differ, such as the
idle warm's before pending mutes are applied, is never reused under another.
An entry keeps the observation and the outcome under that key.

A hit never skips what depends on the live timeline: the placement and the cut itself are
written again, and the written result and room-tone pads must equal what the entry recorded,
or the full check runs. A pause check also reads the edit log's pad records (#2439), which the
key hashes (``_pad_records_seen``). A key that cannot be built, or an outcome reached through an
unreadable file, is never stored. ``PODCAST_VERDICT_VERIFY=1`` rechecks every hit in full
and fails if it differs.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import threading
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cache
from itertools import accumulate, pairwise
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from podcast_mcp import settings
from podcast_mcp.edits import cut_policy
from podcast_mcp.edits.cut_placement import (
    PAD_SAMPLE_UNRESOLVED_ERRORS,
    CutRejected,
    HeldPauseSpan,
    held_pause_observation_span,
    is_pad_record,
    pad_sample_range,
    pad_sample_recording,
    pad_sample_well_formed,
    pause_neighbours,
    pause_words,
)
from podcast_mcp.edits.cut_quality import fade_reach_sec
from podcast_mcp.edits.cut_speech import SourceExtent, _chosen_on_timeline
from podcast_mcp.edits.tighten_reasons import is_pause_reason
from podcast_mcp.engines.clip_origin import origin_resolver
from podcast_mcp.engines.clips_ops import (
    MuteIndex,
    clips_for_track,
    crossfade_borrow_limit_sec,
    crossfade_ms_at_join,
    join_render_fields,
)
from podcast_mcp.engines.session_timeline import (
    SessionTimeline,
    clip_timeline_overlap_to_source,
)
from podcast_mcp.engines.timed_pieces import expand_timed_clips
from podcast_mcp.engines.track_placement import shell_micro_fade_ms
from podcast_mcp.models import ClipJoinMode, EditDecisionType, FadeCurve
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.fingerprint import file_stamp

if TYPE_CHECKING:
    from podcast_mcp.edits.cut_placement import CutScopeHold
    from podcast_mcp.edits.cut_safety import SourceCutObservations
    from podcast_mcp.edits.cut_speech import CutSpeechConfirmation
    from podcast_mcp.models import Clip, EditDecision, EpisodeProject, Transcript, TranscriptWord

ENABLE_ENV = "PODCAST_VERDICT_CACHE"
VERIFY_ENV = "PODCAST_VERDICT_VERIFY"
READ_SEC = 6.0
# What a stored verdict means. "batch-base-profile": every check of a batch read each track's level
# profile as it stood before the batch (#2357); before, a check after an applied cut read the
# profile of the track as that cut left it. The store lives in one process, so this guards only a
# process in which the constant changes (tests); the profile is in the key as ``base_profile``.
# "...-unjudged-long-fades": a clip fade of ``LONG_FADE_SEC`` or more is not a ramp the check
# assesses as an effect of a cut (#3732); a verdict made before judged it and may hold a cut it
# would now apply.
SEMANTICS = "batch-base-profile-unjudged-long-fades"
PAUSE_REACH_FLOOR_SEC = 13.0
LONG_FADE_NO_CACHE_SEC = 1.0
# The render rounds the seam, borrow and window start independently to frames.
# Keep a small guard on the unrounded side without probing audio for a cache key.
_OUTSIDE_JOIN_GRID_SLACK_SEC = 0.001
_ENTRIES = 512


@dataclass(frozen=True)
class CachedVerdict:
    observation: SourceCutObservations
    outcome: CutSpeechConfirmation | CutScopeHold | None
    written: str
    pads: str


_STORE: BoundedCache[str, CachedVerdict] = BoundedCache(_ENTRIES)
_unstable: ContextVar[list[bool] | None] = ContextVar("verdict_unstable", default=None)


_approving = 0
_approving_lock = threading.Lock()


@contextlib.contextmanager
def approving() -> Iterator[None]:
    """Marks an approval as running, so a background warm stops and leaves the rest to it."""
    global _approving
    with _approving_lock:
        _approving += 1
    try:
        yield
    finally:
        with _approving_lock:
            _approving -= 1


def approval_running() -> bool:
    return _approving > 0


def enabled() -> bool:
    return settings.flag(ENABLE_ENV, default=True) or settings.flag(VERIFY_ENV)


def verifying() -> bool:
    return settings.flag(VERIFY_ENV)


@contextlib.contextmanager
def recording() -> Iterator[list[bool]]:
    """Collects whether a check read an unreadable file; such an outcome is not stored."""
    marks: list[bool] = []
    token = _unstable.set(marks)
    try:
        yield marks
    finally:
        _unstable.reset(token)


def mark_unstable() -> None:
    marks = _unstable.get()
    if marks is not None:
        marks.append(True)


def lookup(key: str | None) -> CachedVerdict | None:
    return _STORE.get(key) if key is not None else None


def store(key: str | None, entry: CachedVerdict, marks: Sequence[bool]) -> None:
    if key is not None and not marks:
        _STORE.put(key, entry)


def written_digest(written: Any) -> str:
    return _digest(written)


def pads_digest(pads: Sequence[Any]) -> str:
    return _digest(
        [
            (
                pad.edit_id,
                _pad_plan(pad.plan),
            )
            for pad in pads
        ]
    )


def _pad_plan(plan: Any) -> Any:
    return (plan.at_time, plan.seconds, plan.lanes)


def _digest(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=repr)
    return hashlib.sha256(raw.encode()).hexdigest()


def _is_pause(edit: EditDecision) -> bool:
    return is_pause_reason(edit.reason)


def _held_pause_span(
    project: EpisodeProject, edit: EditDecision, span: tuple[float, float], defaults: dict[str, Any]
) -> HeldPauseSpan | None:
    """The span a held pause is observed over; ``None`` for any other edit or a rejected pause."""
    if not _is_pause(edit) or edit.track_id is None:
        return None
    words = pause_words(project, edit.track_id, edit.start, edit.end, span=span)
    if isinstance(words, CutRejected):
        return None
    return held_pause_observation_span(project, edit, span, words, defaults)


def _reach_sec(
    project: EpisodeProject,
    edit: EditDecision,
    span: tuple[float, float],
    defaults: dict[str, Any],
    seen: HeldPauseSpan | None,
) -> float:
    reach = READ_SEC + fade_reach_sec(project, edit, defaults, slack_sec=READ_SEC)
    if not _is_pause(edit):
        return reach
    reach = max(PAUSE_REACH_FLOOR_SEC, reach)
    if seen is None:
        return reach
    return max(reach, float(span[0]) - seen.lo + READ_SEC, seen.hi - float(span[1]) + READ_SEC)


def check_reach_sec(
    project: EpisodeProject,
    edit: EditDecision,
    span: tuple[float, float],
    defaults: dict[str, Any],
) -> float:
    """How far from its cut a check reads."""
    return _reach_sec(
        project, edit, span, defaults, _held_pause_span(project, edit, span, defaults)
    )


def suggested_preview_words(
    project: EpisodeProject,
    edit: EditDecision,
    span: tuple[float, float],
    defaults: dict[str, Any],
) -> list[TranscriptWord] | None:
    """Words to fingerprint in full for a source-backed session remove's Suggested preview.

    The caller has checked that ``span`` is the approval placement.
    The preview still keys globally on timings, mute/audibility flags, and archive
    state. This read window limits the text and recognition scores taken from active
    words. Use the full transcript when a different approval path or clip geometry
    can read words through a different source or beyond this window.
    """
    if (
        edit.type != EditDecisionType.REMOVE
        or edit.timebase != "source"
        or edit.scope != "session"
        or edit.exact_range is not None
        or _is_pause(edit)
    ):
        return None

    reach = _reach_sec(project, edit, span, defaults, None)
    lo, hi = span[0] - reach, span[1] + reach
    ranges: dict[tuple[str, str | None], set[tuple[float, float]]] = defaultdict(set)
    explicit_tracks = set()
    origin = origin_resolver(project)
    for clip in project.clips:
        explicit_tracks.add(clip.track_id)
        if (
            origin(clip) != clip.track_id
            or not clip.auto_reduction
            or clip.bleed_restore is not None
            or clip.join_in_mode != ClipJoinMode.FADE
            or any(ms > LONG_FADE_NO_CACHE_SEC * 1000 for ms in _ramps_in_window(clip, lo, hi))
        ):
            return None
        key = (clip.track_id, clip.source_id)
        in_window = clip.timeline_start < hi and clip.timeline_end > lo
        if in_window:
            source = clip_timeline_overlap_to_source(clip, lo, hi)
            if source is None:
                return None
            ranges[key].add((source[0] - 1.0, source[1] + 1.0))
        if clip.timeline_end < lo:
            continue
        # The written-result check also looks at ramps outside the cut window.
        opens, closes = _outside_ramp_edges(
            clip, not in_window or clip.timeline_start < lo, not in_window or clip.timeline_end > hi
        )
        if opens:
            ranges[key].add(_ramp_word_range(clip.source_start, clip.fade_in_ms))
        if closes:
            ranges[key].add(_ramp_word_range(clip.source_end, clip.fade_out_ms))

    if not ranges or any(
        track.id not in explicit_tracks and track.media is not None and not track.timeline_empty
        for track in project.tracks
    ):
        return None

    words: list[TranscriptWord] = []
    for (track_id, source_id), bounds in sorted(ranges.items(), key=lambda item: repr(item[0])):
        transcript = project.transcript_for_source(track_id, source_id)
        if transcript is not None:
            words.extend(_words_and_neighbours(transcript, bounds))
    return words


def _words_and_neighbours(
    transcript: Transcript, bounds: set[tuple[float, float]]
) -> list[TranscriptWord]:
    """Words overlapping each range and the closest kept words on each side."""
    index = _WordIndex.build(transcript.words)
    kept_by_start = [word for word in index.words if not word.ignored and not word.suppressed]
    kept_by_end = sorted(kept_by_start, key=lambda word: word.end)
    starts = [word.start for word in kept_by_start]
    ends = [word.end for word in kept_by_end]
    found: list[TranscriptWord] = []
    for first, last in sorted(bounds):
        found.extend(index.overlapping(first, last))
        before = bisect_left(ends, first)
        if before:
            # Include every kept word tied for the nearest edge.
            found.extend(kept_by_end[bisect_left(ends, ends[before - 1], hi=before) : before])
        after = bisect_right(starts, last)
        if after < len(starts):
            found.extend(kept_by_start[after : bisect_right(starts, starts[after], lo=after)])
    return found


def batch_cuts_read(
    project: EpisodeProject,
    edit: EditDecision,
    span: tuple[float, float],
    defaults: dict[str, Any],
    batch: Mapping[str, SourceExtent],
) -> frozenset[str] | None:
    """Which cuts of ``batch`` the check of ``edit`` reads as removed: the ones the key hashes.

    The key hashes where each batch cut sits inside the check's window (``"batch"`` in
    ``_payload``), so a check whose window holds no part of a cut neither reads nor keys on
    it. Holding that cut back cannot change this check (#2360). ``None`` when the window
    cannot be found; then every cut of the batch counts as read.
    """
    try:
        reach = check_reach_sec(project, edit, span, defaults)
        lo, hi = float(span[0]) - reach, float(span[1]) + reach
        timeline = SessionTimeline(project)
        return frozenset(
            cut_id
            for cut_id, extent in batch.items()
            if cut_id != edit.id
            and _chosen_on_timeline(project, extent.track_id, (extent,), lo, hi, timeline)
        )
    except (OSError, ValueError, KeyError):
        return None


def verdict_key(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    defaults: dict[str, Any],
    manual: bool,
    batch: Sequence[SourceExtent],
    span: tuple[float, float],
    base_profile: str,
) -> str | None:
    """Hash of everything near ``edit`` that its check reads; ``None`` when ``_payload`` refuses.

    ``base_profile`` is ``BatchBase.stamp`` of the batch the check belongs to. It is required:
    a key without it would be shared by every batch, whatever base each read.
    """
    try:
        payload = _payload(project, edit, defaults, manual, batch, span, base_profile)
    except (OSError, ValueError, KeyError):
        return None
    return None if payload is None else _digest(payload)


def _ramps_in_window(clip: Any, lo: float, hi: float) -> list[int]:
    """The requested fades (ms) of ``clip`` whose ramps run into ``[lo, hi]`` on the timeline."""
    ramps = (
        (clip.fade_in_ms, clip.timeline_start, clip.timeline_start + clip.fade_in_ms / 1000),
        (clip.fade_out_ms, clip.timeline_end - clip.fade_out_ms / 1000, clip.timeline_end),
    )
    return [ms for ms, start, end in ramps if ms > 0 and start < hi and end > lo]


def key_parts(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    defaults: dict[str, Any],
    manual: bool,
    batch: Sequence[SourceExtent],
    span: tuple[float, float],
    base_profile: str,
) -> dict[str, str] | None:
    """A digest per input of the key, to see which input made a check miss (lab); ``None`` as ``verdict_key``."""
    try:
        payload = _payload(project, edit, defaults, manual, batch, span, base_profile)
    except (OSError, ValueError, KeyError):
        return None
    if payload is None:
        return None
    return {name: _digest(value) for name, value in payload.items()}


def _payload(
    project: EpisodeProject,
    edit: EditDecision,
    defaults: dict[str, Any],
    manual: bool,
    batch: Sequence[SourceExtent],
    span: tuple[float, float],
    base_profile: str,
) -> dict[str, Any] | None:
    """What the key hashes; ``None`` for unreadable inputs, a long fade entering the window,
    a timing hole without a source span, or an earlier crossfade that can reach the window.

    A ramp outside the window is not refused. The render shortens a fade that
    its clip has no room for (``engines.audio.edge_fades``), so a ramp in the window can depend on a clip end
    outside it; ``_heard`` hashes the clip's length when that can happen.
    """
    from podcast_mcp.util.tracks import recording_audio_path

    seen = _held_pause_span(project, edit, span, defaults)
    reach = _reach_sec(project, edit, span, defaults, seen)
    lo = float(span[0]) - reach
    hi = float(span[1]) + reach
    s_lo, s_hi = edit.start - reach, edit.end + reach
    heard = []
    elsewhere = []
    downstream = []
    heard_ids_by_track: dict[str, set[str]] = {}
    earlier_crossfade_tracks: set[str] = set()
    mutes = cache(lambda: MuteIndex(project))
    near = _words_near(project)
    for c in project.clips:
        if any(ms > LONG_FADE_NO_CACHE_SEC * 1000 for ms in _ramps_in_window(c, lo, hi)):
            return None
        in_window = c.timeline_start < hi and c.timeline_end > lo
        if in_window:
            played = _heard(c, lo, hi)
            if played is None:
                return None
            heard.append(played)
            heard_ids_by_track.setdefault(c.track_id, set()).add(c.id)
        elif c.timeline_end <= lo and c.join_in_mode == ClipJoinMode.CROSSFADE:
            earlier_crossfade_tracks.add(c.track_id)
        if in_window or c.timeline_end >= lo:
            # The check assesses every ramp, so one outside the window (the far end of a clip
            # straddling its edge, or a whole clip past it) still moves the verdict.
            ramps = _outside_ramps(
                c,
                near,
                c.timeline_start < lo or not in_window,
                c.timeline_end > hi or not in_window,
            )
            if ramps:
                downstream.append(ramps)
        if in_window:
            continue
        if (
            c.source_end > s_lo
            and c.source_start < s_hi
            and (c.track_id == edit.track_id or (edit.source_id and c.source_id == edit.source_id))
        ):
            elsewhere.append(
                [c.track_id, c.source_id, max(c.source_start, s_lo), min(c.source_end, s_hi)]
            )
    heard.sort(key=repr)
    elsewhere.sort(key=repr)
    downstream.sort(key=repr)
    folds: list[_JoinFold] = []
    for track_id in heard_ids_by_track.keys() | earlier_crossfade_tracks:
        track_folds = _join_folds(
            project, track_id, heard_ids_by_track.get(track_id, set()), mutes, defaults, lo
        )
        if track_folds is None:
            return None
        folds.extend(track_folds)
    folds.sort(key=repr)
    track_ids = [t.id for t in project.tracks]
    pairs: set[tuple[str, str | None]] = {(str(h[0]), h[1]) for h in heard}
    pairs |= {(str(e[0]), cast("str | None", e[1])) for e in elsewhere}
    media = {
        f"{t}|{sid}": [
            str(path := recording_audio_path(project, t, sid)),
            repr(file_stamp(path).revision),
        ]
        for t, sid in sorted(pairs, key=repr)
    }
    words = []
    for h in heard:
        first, last = h[3] - 1.0, h[4] + 1.0
        if (found := near(h[0], h[1], first, last)) is not None:
            words.append([h[0], h[1], first, last, found])
    chosen = {
        tid: _chosen_on_timeline(project, tid, batch, lo, hi)
        for tid in track_ids
        if any(e.track_id == tid for e in batch)
    }
    payload = {
        "edit": edit.model_dump(mode="json"),
        "manual": manual,
        "defaults": defaults,
        "span": [float(span[0]), float(span[1])],
        "heard": heard,
        "elsewhere": elsewhere,
        "downstream": downstream,
        "joins": folds,
        "tracks": [t.model_dump(mode="json") for t in project.tracks],
        "sources": [s.model_dump(mode="json") for s in project.sources],
        "chains": [c.model_dump(mode="json") for c in project.processing_chains],
        "envelopes": [
            env.model_dump(mode="json")
            for tid in track_ids
            if (env := project.volume_envelope_for(tid)) is not None
        ],
        "media": media,
        "words": words,
        "pause": _pause_words_seen(project, edit, span, near),
        # A held pause records its observation span (``peer_observation_span``), which fade_reach_sec
        # widens: by the cut crossfade, the pad fade config and the longest fade of a clip on the
        # track whose edge touches the cut, also one ending before the window that nothing else
        # here hashes. The words' places clamp the span. The two ends are hashed (not their
        # inputs), so a fade that moves neither still hits. The gap between the words needs no
        # entry: each word is hashed in ``pause`` and placed by the clips in the window, or else
        # by its end of the span.
        "pause_span": None if seen is None else [seen.lo, seen.hi],
        "pad_records": _pad_records_seen(project, edit, s_lo, s_hi),
        "batch": chosen,
        "disk": _disk_stamps(project),
        "semantics": [SEMANTICS, *(s.id for s in project.editorial.speaker_splits)],
        "base_profile": base_profile,
        "policy": [
            repr(sorted(cut_policy.CUT_ACTION_TABLE.items())),
            repr(cut_policy.CUT_EDGE_CHECKS),
        ],
    }
    return payload


def _pause_words_seen(
    project: EpisodeProject,
    edit: EditDecision,
    span: tuple[float, float],
    near: Callable[..., Any],
) -> list[Any] | None:
    """What a pause reads from the transcript with no source id, which ``words`` may not hold.

    ``pause_words`` reads that transcript (not the clips' own), and settles on the nearest kept
    word on each side of the cut. Everything between and including those two decides it; a side
    with none is open ended, as a word added anywhere on it would end the rejection.
    """
    if not _is_pause(edit) or edit.track_id is None:
        return None
    before, after = pause_neighbours(project, edit.track_id, edit.start, edit.end, span=span)
    lo = before.start if before is not None else -math.inf
    hi = after.end if after is not None else math.inf
    return [
        before.model_dump(mode="json") if before is not None else None,
        after.model_dump(mode="json") if after is not None else None,
        near(edit.track_id, None, lo, hi),
    ]


def _pad_records_seen(
    project: EpisodeProject, edit: EditDecision, lo: float, hi: float
) -> list[Any] | None:
    """What a pause reads from the edit log: its pad records (#2439).

    ``original_pause_support`` rejects a pad-purpose record with no ``pad_samples``, any record
    whose ``pad_samples`` is neither a list nor a tuple, a malformed sample (``pad_sample_well_formed``), a sample
    on a recording it cannot resolve (``pad_sample_recording``), and a sample on the pause's own
    recording whose range is invalid (``pad_sample_range``). A valid sample's range marks tiles
    that are not original quiet. A record is hashed for what the check reads of it. Skipped: a
    non-pad record without samples, and a valid, resolvable sample whose range lies outside
    ``[lo, hi]`` (the window around the pause, which no clip heard near it can reach). A sample
    with an invalid range is hashed whole, whatever recording it names.
    """
    if not _is_pause(edit):
        return None
    seen: list[Any] = []
    for record in project.editorial.edit_log:
        pad = is_pad_record(record)
        if "pad_samples" not in record.params:
            if pad:
                seen.append([record.id, "no_samples"])
            continue
        samples = record.params["pad_samples"]
        if not isinstance(samples, (list, tuple)):
            seen.append([record.id, "malformed"])
            continue
        kept: list[Any] = []
        for sample in samples:
            if not pad_sample_well_formed(sample):
                kept.append("malformed")
                continue
            try:
                pad_sample_recording(project, sample)
            except PAD_SAMPLE_UNRESOLVED_ERRORS:
                kept.append([sample, "unresolved"])
                continue
            pad_range = pad_sample_range(sample)
            if pad_range is None:
                kept.append(sample)
                continue
            if pad_range[1] < lo or pad_range[0] > hi:
                continue
            kept.append(sample)
        if kept:
            seen.append([record.id, kept])
    return seen


def _heard(clip: Clip, lo: float, hi: float) -> list[Any] | None:
    """What a clip plays inside the window: where from, over which span, with which edges.

    A clip's id and the ends that lie outside the window are left out, so a cut applied far
    away (which splits or trims the clip there) does not change what is heard near this one.
    Its length and both fades are kept when a fade in the window is longer than half of it,
    as the render then shortens that fade by them.
    """
    start, end = max(clip.timeline_start, lo), min(clip.timeline_end, hi)
    offset = clip.timeline_start - clip.source_start
    timing = clip.timing
    source = (
        clip_timeline_overlap_to_source(clip, start, end)
        if timing is not None
        else (start - offset, end - offset)
    )
    if source is None:
        return None
    opens, closes = clip.timeline_start >= lo, clip.timeline_end <= hi
    heard: list[Any] = [
        clip.track_id,
        clip.source_id,
        offset,
        *source,
        start,
        end,
        clip.fade_in_ms if opens else None,
        clip.fade_out_ms if closes else None,
        clip.join_in_mode.value if opens else None,
        [r.model_dump(mode="json") for r in clip.mute_regions],
        clip.bleed_restore.model_dump(mode="json") if clip.bleed_restore else None,
    ]
    if not clip.auto_reduction:
        heard.append(["auto_reduction", False])
    if timing is not None:
        heard.append(timing.model_dump(mode="json"))
    if clip.gain_db:
        heard.append(clip.gain_db)
    length = clip.source_end - clip.source_start
    if any(ms / 1000 > length / 2 for ms in _ramps_in_window(clip, lo, hi)):
        heard.append(["length", length, clip.fade_in_ms, clip.fade_out_ms])
    if opens and clip.fade_in_curve is not FadeCurve.LINEAR:
        heard.append(["fade_in_curve", clip.fade_in_curve.value])
    if closes and clip.fade_out_curve is not FadeCurve.LINEAR:
        heard.append(["fade_out_curve", clip.fade_out_curve.value])
    return heard


class _JoinFold(NamedTuple):
    side: str
    ms: int
    borrow: float


def _join_folds(
    project: EpisodeProject,
    track_id: str,
    heard_ids: set[str],
    mutes: Callable[[], MuteIndex],
    defaults: dict[str, Any],
    window_start: float,
) -> list[_JoinFold] | None:
    """Fold adjacent pieces, declining a key when a join before the window can reach it."""
    clips = clips_for_track(project, track_id)
    pieces, _ = expand_timed_clips(clips, micro_fade_ms=shell_micro_fade_ms(clips, defaults))
    folds: list[_JoinFold] = []
    earliest_tail = window_start - _OUTSIDE_JOIN_GRID_SLACK_SEC
    for left, right in pairwise(pieces):
        left_heard = left.id in heard_ids
        right_heard = right.id in heard_ids
        heard = left_heard or right_heard
        earlier = max(left.timeline_end, right.timeline_end) <= window_start
        if not (heard or earlier):
            continue
        ms = crossfade_ms_at_join(left, right)
        if ms <= 0:
            continue
        if not heard and left.timeline_end + crossfade_borrow_limit_sec(ms) < earliest_tail:
            continue
        fields = join_render_fields(left, right, project, mutes())
        borrow = fields.get("join_borrow_sec", 0.0)
        # A full stem can play the left clip's borrowed tail past its authored end even
        # when both clips end before the window. Their audio inputs are absent from `heard`.
        if not heard and borrow and left.timeline_end + borrow >= earliest_tail:
            return None
        if left_heard:
            folds.append(_JoinFold("out", ms, borrow))
        if right_heard:
            folds.append(_JoinFold("in", ms, borrow))
    return folds


class _WordIndex(NamedTuple):
    words: list[TranscriptWord]
    starts: list[float]
    end_reach: list[float]

    @classmethod
    def build(cls, words: Sequence[TranscriptWord]) -> _WordIndex:
        ordered = sorted(words, key=lambda word: word.start)
        return cls(
            ordered,
            [word.start for word in ordered],
            list(accumulate((word.end for word in ordered), max)),
        )

    def overlapping(self, first: float, last: float) -> Iterator[TranscriptWord]:
        start = bisect_left(self.end_reach, first)
        stop = bisect_right(self.starts, last)
        return (word for word in self.words[start:stop] if word.end >= first)


def _words_near(project: EpisodeProject) -> Callable[[str, str | None, float, float], Any]:
    """A lookup of a source's words overlapping [first, last], bisected on the sorted words."""
    index: dict[tuple[str, str | None], _WordIndex | None] = {}

    def near(track_id: str, source_id: str | None, first: float, last: float) -> list[Any] | None:
        if (track_id, source_id) not in index:
            transcript = project.transcript_for_source(track_id, source_id)
            index[track_id, source_id] = _WordIndex.build(transcript.words) if transcript else None
        found = index[track_id, source_id]
        if found is None:
            return None
        return [word.model_dump(mode="json") for word in found.overlapping(first, last)]

    return near


def _outside_ramps(
    clip: Any, near: Callable[..., Any], opens: bool, closes: bool
) -> list[Any] | None:
    """The fade ends of a clip lying outside the window, on the source clock, with their words."""

    def edge(at: float, fade_ms: int) -> list[Any]:
        return [at, fade_ms, near(clip.track_id, clip.source_id, *_ramp_word_range(at, fade_ms))]

    ramp_in, ramp_out = _outside_ramp_edges(clip, opens, closes)
    if not (ramp_in or ramp_out):
        return None
    in_curve = [] if clip.fade_in_curve is FadeCurve.LINEAR else [clip.fade_in_curve.value]
    out_curve = [] if clip.fade_out_curve is FadeCurve.LINEAR else [clip.fade_out_curve.value]
    return [
        clip.track_id,
        clip.source_id,
        [*edge(clip.source_start, clip.fade_in_ms), clip.join_in_mode.value, *in_curve]
        if ramp_in
        else None,
        [*edge(clip.source_end, clip.fade_out_ms), *out_curve] if ramp_out else None,
        *([clip.gain_db] if clip.gain_db else []),
    ]


def _outside_ramp_edges(clip: Clip, opens: bool, closes: bool) -> tuple[bool, bool]:
    # A non-fade join is hashed with the in-edge: it is a ramp the check assesses too.
    return (
        opens and (bool(clip.fade_in_ms) or clip.join_in_mode != ClipJoinMode.FADE),
        closes and bool(clip.fade_out_ms),
    )


def _ramp_word_range(at: float, fade_ms: int) -> tuple[float, float]:
    return at - fade_ms / 1000 - 1, at + fade_ms / 1000 + 1


def _disk_stamps(project: EpisodeProject) -> list[list[str]]:
    """Files the speaker-bleed check reads besides the audio: profiles and transcript context."""
    workspace = project.workspace_path()
    files = sorted((project.artifacts_dir() / "speaker_profiles").glob("*.json"))
    files += [workspace / "show_glossary.yaml", workspace / "transcript_context.yaml"]
    return [[str(f), repr(file_stamp(f).revision) if f.is_file() else ""] for f in files]
