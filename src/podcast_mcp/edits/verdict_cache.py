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
import math
import threading
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cache
from itertools import pairwise
from operator import itemgetter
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
from podcast_mcp.edits.verdict_cache_inputs import (
    Encoded,
    _kept_word_index,
    _outside_ramp_edges,
    _ramp_word_range,
    _word_index,
    _words_near,
    canonical_json,
    chosen_by_track_in_window,
    cuts_overlapping_window,
    encoded_models,
    encoded_value,
    outside_ramps_encoded,
    setup_context_digest,
    volume_envelopes,
)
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
from podcast_mcp.models.words_revision import words_revision
from podcast_mcp.util.batch_scope import frozen, frozen_state, scoped
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.fingerprint import file_stamp

_DEFAULT_OUTSIDE_RAMPS_ENCODED = outside_ramps_encoded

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
    return hashlib.sha256(canonical_json(payload).encode()).hexdigest()


def _is_pause(edit: EditDecision) -> bool:
    return is_pause_reason(edit.reason)


def _held_pause_span(
    project: EpisodeProject, edit: EditDecision, span: tuple[float, float], defaults: dict[str, Any]
) -> HeldPauseSpan | None:
    """The span a held pause is observed over; ``None`` for any other edit or a rejected pause."""
    if not _is_pause(edit) or edit.track_id is None:
        return None
    track_id = edit.track_id

    def compute() -> HeldPauseSpan | None:
        st = SessionTimeline(project, frozen=True)
        words = pause_words(project, track_id, edit.start, edit.end, timeline=st, span=span)
        if isinstance(words, CutRejected):
            return None
        return held_pause_observation_span(project, edit, span, words, defaults, timeline=st)

    ptag = (id(project), id(project.timeline), id(project.clips), len(project.clips))
    key = (
        "held_pause_span",
        ptag,
        words_revision(),
        track_id,
        edit.start,
        edit.end,
        span,
        edit.crossfade_ms,
        edit.timebase,
        edit.reason,
        id(defaults),
    )
    return frozen(key, compute, keep=(project, defaults))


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
            or (
                (
                    clip.fade_in_ms > LONG_FADE_NO_CACHE_SEC * 1000
                    or clip.fade_out_ms > LONG_FADE_NO_CACHE_SEC * 1000
                )
                and any(ms > LONG_FADE_NO_CACHE_SEC * 1000 for ms in _ramps_in_window(clip, lo, hi))
            )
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
    index = _word_index(transcript)
    kept = _kept_word_index(transcript)
    kept_by_start, kept_by_end, starts, ends = kept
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
        return cuts_overlapping_window(project, batch, edit.id, lo, hi, _chosen_on_timeline)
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
    if clip.fade_in_ms <= 0 and clip.fade_out_ms <= 0:
        return []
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


class _WindowScan(NamedTuple):
    heard: list[Any]
    elsewhere: list[Any]
    downstream: Encoded
    heard_ids_by_track: dict[str, set[str]]
    earlier_crossfade_tracks: set[str]


def _scan_window_clips(
    project: EpisodeProject,
    edit: EditDecision,
    bounds: tuple[float, float, float, float],
    near: Callable[..., Any],
) -> _WindowScan | None:
    lo, hi, s_lo, s_hi = bounds
    heard: list[Any] = []
    elsewhere: list[Any] = []
    downstream: list[tuple[str, str]] = []
    heard_ids_by_track: dict[str, set[str]] = {}
    earlier_crossfade_tracks: set[str] = set()
    ramps_fn = outside_ramps_encoded
    default_ramps = ramps_fn is _DEFAULT_OUTSIDE_RAMPS_ENCODED
    memo: dict[tuple[Any, ...], Any] = scoped("vc_outside_ramps", dict) if default_ramps else {}
    idx_for = f if default_ramps and callable(f := getattr(near, "index_for", None)) else None
    fade_cap_ms = LONG_FADE_NO_CACHE_SEC * 1000
    for c in project.clips:
        fi, fo, join_mode = c.fade_in_ms, c.fade_out_ms, c.join_in_mode
        if (fi > fade_cap_ms or fo > fade_cap_ms) and any(
            ms > fade_cap_ms for ms in _ramps_in_window(c, lo, hi)
        ):
            return None
        c_start = c.timeline_start
        c_end = c_start + (c.source_end - c.source_start) if c.timing is None else c.timeline_end
        in_window = c_start < hi and c_end > lo
        if in_window:
            played = _heard(c, lo, hi)
            if played is None:
                return None
            heard.append(played)
            heard_ids_by_track.setdefault(c.track_id, set()).add(c.id)
        elif c_end <= lo and join_mode == ClipJoinMode.CROSSFADE:
            earlier_crossfade_tracks.add(c.track_id)
        if (in_window or c_end >= lo) and (fi or fo or join_mode != ClipJoinMode.FADE):
            # Assess downstream/straddling ramps while skipping fade-free default-join clips.
            opens, closes = c_start < lo or not in_window, c_end > hi or not in_window
            if ramps := (
                ramps_fn(c, near, opens, closes, memo=memo, idx_for=idx_for)
                if default_ramps
                else ramps_fn(c, near, opens, closes)
            ):
                downstream.append(ramps)
        if (
            not in_window
            and c.source_end > s_lo
            and c.source_start < s_hi
            and (c.track_id == edit.track_id or (edit.source_id and c.source_id == edit.source_id))
        ):
            elsewhere.append(
                [c.track_id, c.source_id, max(c.source_start, s_lo), min(c.source_end, s_hi)]
            )
    heard.sort(key=repr)
    elsewhere.sort(key=repr)
    downstream.sort(key=itemgetter(0))
    ramps_json = Encoded.from_raw("[" + ",".join(raw for _, raw in downstream) + "]")
    return _WindowScan(heard, elsewhere, ramps_json, heard_ids_by_track, earlier_crossfade_tracks)


def _collect_join_folds(
    project: EpisodeProject,
    scan: _WindowScan,
    mutes: Callable[[], MuteIndex],
    defaults: dict[str, Any],
    lo: float,
) -> list[_JoinFold] | None:
    folds: list[_JoinFold] = []
    for track_id in scan.heard_ids_by_track.keys() | scan.earlier_crossfade_tracks:
        track_folds = _join_folds(
            project, track_id, scan.heard_ids_by_track.get(track_id, set()), mutes, defaults, lo
        )
        if track_folds is None:
            return None
        folds.extend(track_folds)
    folds.sort(key=repr)
    return folds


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

    with frozen_state():
        seen = _held_pause_span(project, edit, span, defaults)
        reach = _reach_sec(project, edit, span, defaults, seen)
        lo, hi = float(span[0]) - reach, float(span[1]) + reach
        s_lo, s_hi = edit.start - reach, edit.end + reach
        mutes = cache(lambda: MuteIndex(project))
        near = _words_near(project)
        scan = _scan_window_clips(project, edit, (lo, hi, s_lo, s_hi), near)
        if scan is None:
            return None
        folds = _collect_join_folds(project, scan, mutes, defaults, lo)
        if folds is None:
            return None
        track_ids = [t.id for t in project.tracks]
        pairs: set[tuple[str, str | None]] = {(str(h[0]), h[1]) for h in scan.heard}
        pairs |= {(str(e[0]), cast("str | None", e[1])) for e in scan.elsewhere}
        media = {
            f"{t}|{sid}": [
                str(path := recording_audio_path(project, t, sid)),
                repr(file_stamp(path).revision),
            ]
            for t, sid in sorted(pairs, key=repr)
        }
        words = []
        for h in scan.heard:
            first, last = h[3] - 1.0, h[4] + 1.0
            if (found := near(h[0], h[1], first, last)) is not None:
                words.append([h[0], h[1], first, last, found])
        ptag = (id(project), id(project.timeline), id(project.clips), len(project.clips))
        timeline = frozen(
            ("verdict_timeline", ptag), lambda: SessionTimeline(project, frozen=True), keep=project
        )
        chosen = chosen_by_track_in_window(
            project, track_ids, batch, lo, hi, _chosen_on_timeline, timeline
        )
        return {
            "edit": edit.model_dump(mode="json"),
            "manual": manual,
            "defaults": encoded_value("defaults", defaults),
            "span": [float(span[0]), float(span[1])],
            "heard": scan.heard,
            "elsewhere": scan.elsewhere,
            "downstream": scan.downstream,
            "joins": folds,
            "tracks": encoded_models("tracks", project.tracks),
            "sources": encoded_models("sources", project.sources),
            "chains": encoded_models("chains", project.processing_chains),
            "envelopes": encoded_models("envelopes", volume_envelopes(project, track_ids)),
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
            "policy": encoded_value(
                "verdict_policy",
                [
                    repr(sorted(cut_policy.CUT_ACTION_TABLE.items())),
                    repr(cut_policy.CUT_EDGE_CHECKS),
                ],
            ),
        }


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
    if not any(clip.join_in_mode == ClipJoinMode.CROSSFADE for clip in clips):
        # A piece keeps its clip's join mode or is a fade, so no join here is a crossfade.
        return []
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


def _disk_stamps(project: EpisodeProject) -> list[list[str]]:
    """Files the speaker-bleed check reads besides the audio: profiles and transcript context."""
    workspace = project.workspace_path()
    files = sorted((project.artifacts_dir() / "speaker_profiles").glob("*.json"))
    files += [workspace / "show_glossary.yaml", workspace / "transcript_context.yaml"]
    stamps = [[str(f), repr(file_stamp(f).revision) if f.is_file() else ""] for f in files]
    return [*stamps, ["setup.context", setup_context_digest(project.setup.context)]]
