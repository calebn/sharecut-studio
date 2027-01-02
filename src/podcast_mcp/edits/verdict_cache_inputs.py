"""Pure clip, word, and disk input helpers for :mod:`podcast_mcp.edits.verdict_cache`."""

from __future__ import annotations

import copy
import json
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Hashable, Iterable, Iterator, Mapping, Sequence
from itertools import accumulate
from typing import TYPE_CHECKING, Any, NamedTuple, TypeVar, cast

from podcast_mcp.edits.cut_speech import LaneSourceExtent
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import ClipJoinMode, FadeCurve
from podcast_mcp.models.words_revision import word_attr_revision
from podcast_mcp.util.batch_scope import scoped, scoped_get
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.intervals import merge_intervals

if TYPE_CHECKING:
    from podcast_mcp.edits.cut_speech import SourceExtent
    from podcast_mcp.engines.session_timeline import _TrackIndex
    from podcast_mcp.models import Clip, EpisodeProject, Transcript, TranscriptWord


_KeyT = TypeVar("_KeyT")
_LiveT = TypeVar("_LiveT")
_MadeT = TypeVar("_MadeT")
_ExtentGroupKey = tuple[str, bool, str | None]


def _dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=repr)


class Encoded:
    """A key input with its canonical JSON text, so a batch encodes what does not change once."""

    __slots__ = ("raw",)

    def __init__(self, value: Any) -> None:
        self.raw = _dumps(value)

    @classmethod
    def from_raw(cls, raw: str) -> Encoded:
        """An input whose canonical JSON text ``raw`` is already built."""
        encoded = cls.__new__(cls)
        encoded.raw = raw
        return encoded


def canonical_json(value: Any) -> str:
    """``json.dumps(value, sort_keys=True, separators=(",", ":"), default=repr)``, byte for byte.

    A payload holding :class:`Encoded` inputs splices their text; the rest encodes as ever.
    """
    if isinstance(value, Encoded):
        return value.raw
    if isinstance(value, dict) and any(isinstance(item, Encoded) for item in value.values()):
        return (
            "{"
            + ",".join(f"{json.dumps(k)}:{canonical_json(value[k])}" for k in sorted(value))
            + "}"
        )
    return _dumps(value)


def encoded_models(key: Hashable, models: Sequence[Any]) -> Encoded:
    """The JSON of ``models`` as :class:`Encoded`, made again only when a model changes."""
    return batch_memo(
        key,
        list(models),
        lambda live: Encoded([model.model_dump(mode="json") for model in live]),
    )


def encoded_value(key: Hashable, value: Any) -> Encoded:
    """``value`` as :class:`Encoded`, made again only when it changes (type for type)."""
    return batch_memo(key, value, Encoded, strict=True)


def volume_envelopes(project: EpisodeProject, track_ids: Iterable[str]) -> list[Any]:
    """Each listed track's volume envelope, in track order."""
    found = (project.volume_envelope_for(tid) for tid in track_ids)
    return [envelope for envelope in found if envelope is not None]


def _same(left: Any, right: Any) -> bool:
    """Equal with equal types all the way down, so ``1``, ``1.0`` and ``True`` stay apart."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same(v, right[k]) for k, v in left.items())
    if isinstance(left, (list, tuple)):
        return len(left) == len(right) and all(
            _same(a, b) for a, b in zip(left, right, strict=True)
        )
    return bool(left == right)


def batch_memo(
    key: Hashable,
    live: _LiveT,
    make: Callable[[_LiveT], _MadeT],
    *,
    strict: bool = False,
) -> _MadeT:
    """``make(live)``, reused inside a batch scope while ``live`` equals what it was made from.

    The reuse is by a copy taken then, so an in-place change to ``live`` misses. A value that
    cannot be copied is made every time. Outside a batch scope this is ``make(live)``.
    """
    memo_key = ("verdict_memo", key)
    box: dict[str, tuple[Any, Any]] = scoped(memo_key, dict)
    if scoped_get(memo_key) is not box:
        return make(live)
    held = box.get("entry")
    if held is not None and (_same(held[0], live) if strict else held[0] == live):
        return cast(_MadeT, held[1])
    made = make(live)
    try:
        box["entry"] = (copy.deepcopy(live), made)
    except (TypeError, copy.Error):
        box.pop("entry", None)
    return made


class _WordIndex(NamedTuple):
    words: tuple[TranscriptWord, ...]
    starts: tuple[float, ...]
    end_reach: tuple[float, ...]
    # Each word's JSON dump, made the first time a key reads it. The index is memoized on the
    # words, so a change to them drops the dumps with it.
    dumps: list[dict[str, Any] | None]

    @classmethod
    def build(cls, words: Sequence[TranscriptWord]) -> _WordIndex:
        ordered = tuple(sorted(words, key=lambda word: word.start))
        return cls(
            ordered,
            tuple(word.start for word in ordered),
            tuple(accumulate((word.end for word in ordered), max)),
            [None] * len(ordered),
        )

    def dumped_overlapping(self, first: float, last: float) -> list[dict[str, Any]]:
        """:meth:`overlapping` as ``model_dump(mode="json")``, each word dumped once."""
        found: list[dict[str, Any]] = []
        word_dumps: dict[int, tuple[int, TranscriptWord, dict[str, Any]]] = scoped(
            "vc_word_dumps", dict
        )
        rev = word_attr_revision()
        for at in range(bisect_left(self.end_reach, first), bisect_right(self.starts, last)):
            word = self.words[at]
            if word.end >= first:
                dump = self.dumps[at]
                if dump is None:
                    hit = word_dumps.get(id(word))
                    if hit is not None and hit[0] == rev and hit[1] is word:
                        dump = hit[2]
                    else:
                        dump = word.model_dump(mode="json")
                        word_dumps[id(word)] = (rev, word, dump)
                    self.dumps[at] = dump
                found.append(dump)
        return found

    def overlapping(self, first: float, last: float) -> Iterator[TranscriptWord]:
        start = bisect_left(self.end_reach, first)
        stop = bisect_right(self.starts, last)
        return (word for word in self.words[start:stop] if word.end >= first)


class _KeptWordIndex(NamedTuple):
    by_start: tuple[TranscriptWord, ...]
    by_end: tuple[TranscriptWord, ...]
    starts: tuple[float, ...]
    ends: tuple[float, ...]


def _word_index(transcript: Transcript) -> _WordIndex:
    return transcript.memoize_words(
        "_verdict_word_index", lambda: _WordIndex.build(transcript.words)
    )


def _kept_word_index(transcript: Transcript) -> _KeptWordIndex:
    def build() -> _KeptWordIndex:
        index = _word_index(transcript)
        by_start = tuple(word for word in index.words if not word.ignored and not word.suppressed)
        by_end = tuple(sorted(by_start, key=lambda word: word.end))
        return _KeptWordIndex(
            by_start,
            by_end,
            tuple(word.start for word in by_start),
            tuple(word.end for word in by_end),
        )

    return transcript.memoize_words("_verdict_kept_words", build)


class _NearWordsLookup:
    """Cached per-source word-index lookup for verdict keys."""

    __slots__ = ("_index", "_project")

    def __init__(self, project: EpisodeProject) -> None:
        self._project = project
        self._index: dict[tuple[str, str | None], _WordIndex | None] = {}

    def index_for(self, track_id: str, source_id: str | None) -> _WordIndex | None:
        key = (track_id, source_id)
        if key not in self._index:
            transcript = self._project.transcript_for_source(track_id, source_id)
            self._index[key] = _word_index(transcript) if transcript else None
        return self._index[key]

    def __call__(
        self, track_id: str, source_id: str | None, first: float, last: float
    ) -> list[dict[str, Any]] | None:
        found = self.index_for(track_id, source_id)
        if found is None:
            return None
        return found.dumped_overlapping(first, last)


def _words_near(project: EpisodeProject) -> _NearWordsLookup:
    """A lookup of a source's words overlapping [first, last], bisected on the sorted words."""
    return _NearWordsLookup(project)


def _span_source_windows(
    indexes: Sequence[_TrackIndex | None], lo: float, hi: float
) -> list[tuple[float, float]]:
    """Source intervals covered by ``indexes`` inside timeline ``[lo, hi]`` (padded for _EPS)."""
    if hi <= lo:
        return []
    q_lo, q_hi = lo - 2e-6, hi + 2e-6
    windows: list[tuple[float, float]] = []
    for idx in indexes:
        if idx is None:
            continue
        for span in idx.candidates_timeline(q_lo, q_hi):
            tl_a = max(q_lo, span.timeline_start)
            tl_b = min(q_hi, span.timeline_end)
            if tl_b > tl_a:
                a = span.source_at(tl_a)
                b = span.source_at(tl_b)
                windows.append((min(a, b) - 1e-4, max(a, b) + 1e-4))
    return merge_intervals(windows) if len(windows) > 1 else windows


def _group_windows(
    project: EpisodeProject,
    timeline: SessionTimeline,
    key: _ExtentGroupKey,
    lo: float,
    hi: float,
    selected_sids: dict[str, set[str | None]],
    equiv_sids: dict[tuple[str, str | None], frozenset[str | None]],
) -> list[tuple[float, float]]:
    tid, is_lane, sid = key
    if is_lane:
        if tid not in selected_sids:
            selected_sids[tid] = {c.source_id for c in clips_for_track(project, tid)}
        sids = selected_sids[tid]
        if not sids:
            return []
        return _span_source_windows([timeline._selected_index(tid, s) for s in sids], lo, hi)
    if (tid, sid) not in equiv_sids:
        equiv_sids[tid, sid] = timeline.equivalent_source_ids(tid, sid)
    idx = timeline._placements_index(tid, equiv_sids[tid, sid])
    if idx is None:
        return [(lo - 2e-6, hi + 2e-6)] if hi > lo else []
    return _span_source_windows([idx], lo, hi)


def _window_extent_candidates(
    project: EpisodeProject,
    timeline: SessionTimeline,
    items: Iterable[tuple[_KeyT, SourceExtent]],
    lo: float,
    hi: float,
) -> Iterator[tuple[_KeyT, str, SourceExtent]]:
    grouped: dict[_ExtentGroupKey, list[tuple[_KeyT, SourceExtent]]] = {}
    for item_key, ext in items:
        gkey: _ExtentGroupKey = (
            (ext.track_id, True, None)
            if isinstance(ext, LaneSourceExtent)
            else (ext.track_id, False, ext.source_id)
        )
        grouped.setdefault(gkey, []).append((item_key, ext))
    selected_sids: dict[str, set[str | None]] = {}
    equiv_sids: dict[tuple[str, str | None], frozenset[str | None]] = {}
    for gkey, group_items in grouped.items():
        windows = _group_windows(project, timeline, gkey, lo, hi, selected_sids, equiv_sids)
        if not windows:
            continue
        tid = gkey[0]
        if len(windows) == 1:
            r_lo, r_hi = windows[0]
            for item_key, ext in group_items:
                if ext.end > r_lo and ext.start < r_hi:
                    yield item_key, tid, ext
        else:
            for item_key, ext in group_items:
                if any(ext.end > r_lo and ext.start < r_hi for r_lo, r_hi in windows):
                    yield item_key, tid, ext


def cuts_overlapping_window(
    project: EpisodeProject,
    batch: Mapping[str, SourceExtent],
    edit_id: str,
    lo: float,
    hi: float,
    chosen_fn: Callable[..., list[tuple[float, float]]],
) -> frozenset[str]:
    """Ids of ``batch`` extents (other than ``edit_id``) mapped into ``[lo, hi)``."""
    timeline = SessionTimeline(project, frozen=True)
    items = ((cid, ext) for cid, ext in batch.items() if cid != edit_id)
    return frozenset(
        cid
        for cid, tid, ext in _window_extent_candidates(project, timeline, items, lo, hi)
        if chosen_fn(project, tid, (ext,), lo, hi, timeline)
    )


def chosen_by_track_in_window(
    project: EpisodeProject,
    track_ids: Sequence[str],
    batch: Sequence[SourceExtent],
    lo: float,
    hi: float,
    chosen_fn: Callable[..., list[tuple[float, float]]],
    timeline: SessionTimeline | None = None,
) -> dict[str, list[tuple[float, float]]]:
    """Per-track timeline intervals of ``batch`` extents overlapping ``[lo, hi)``."""
    tl = SessionTimeline(project, frozen=True) if timeline is None else timeline
    present_tracks = {ext.track_id for ext in batch}
    by_track: dict[str, list[SourceExtent]] = {
        tid: [] for tid in track_ids if tid in present_tracks
    }
    if not by_track:
        return {}
    items = ((idx, ext) for idx, ext in enumerate(batch) if ext.track_id in by_track)
    for _, tid, ext in _window_extent_candidates(project, tl, items, lo, hi):
        by_track[tid].append(ext)
    return {
        tid: chosen_fn(project, tid, exts, lo, hi, tl) if exts else []
        for tid, exts in by_track.items()
    }


def _same_found(left: list[Any] | None, right: list[Any] | None) -> bool:
    """Whether two word lookups hold the very same dumped words (a word is dumped once per index)."""
    if left is None or right is None:
        return left is right
    return len(left) == len(right) and all(a is b for a, b in zip(left, right, strict=True))


_IndexForFn = Callable[[str, str | None], _WordIndex | None]
_WordIndexRef = tuple[str, str | None, _WordIndex | None]
_RampCacheEntry = tuple[
    tuple[_WordIndexRef, ...] | None,
    list[tuple[tuple[Any, ...], Any]],
    str,
    str,
]


def _word_indexes_for(
    idx_for: _IndexForFn,
    lookups: Sequence[tuple[tuple[Any, ...], Any]],
) -> tuple[_WordIndexRef, ...]:
    pairs = sorted(
        {(args[0], args[1]) for args, _ in lookups},
        key=lambda pair: (pair[0], pair[1] is not None, pair[1] or ""),
    )
    return tuple((tid, sid, idx_for(tid, sid)) for tid, sid in pairs)


def outside_ramps_encoded(
    clip: Clip,
    near: Callable[..., Any],
    opens: bool,
    closes: bool,
    *,
    memo: dict[tuple[Any, ...], _RampCacheEntry] | None = None,
    idx_for: _IndexForFn | None = None,
) -> tuple[str, str] | None:
    """``_outside_ramps`` of ``clip`` as ``(repr, canonical JSON)``, reused inside a batch scope.

    The ramps hold only the clip's source-clock fields and the words near each fade end, so a
    ripple that moves a downstream clip on the timeline leaves them as they were. A reuse needs
    the same clip fields and every word lookup to return the same dumped words as when it was
    made: an index rebuilt after a word change dumps new objects and so misses. ``None`` when the
    clip has no ramp outside the window.
    """
    ramp_in, ramp_out = _outside_ramp_edges(clip, opens, closes)
    if not (ramp_in or ramp_out):
        return None
    # Tuple key with (type(v), v) for numeric/bool fields keeps 1, 1.0 and True apart, as JSON does.
    gain_db = clip.gain_db
    in_key = (
        (
            (type(ss := clip.source_start), ss),
            (type(fi := clip.fade_in_ms), fi),
            clip.join_in_mode,
            clip.fade_in_curve,
        )
        if ramp_in
        else None
    )
    out_key = (
        (
            (type(se := clip.source_end), se),
            (type(fo := clip.fade_out_ms), fo),
            clip.fade_out_curve,
        )
        if ramp_out
        else None
    )
    key: tuple[Any, ...] = (
        clip.track_id,
        clip.source_id,
        in_key,
        out_key,
        (type(gain_db), gain_db),
    )
    if memo is None:
        memo = scoped("vc_outside_ramps", dict)
    held = memo.get(key)
    if idx_for is None:
        raw_idx_for = getattr(near, "index_for", None)
        if callable(raw_idx_for):
            idx_for = cast(_IndexForFn, raw_idx_for)
    if held is not None:
        held_indexes, held_lookups, out_repr, out_json = held
        if (
            idx_for is not None
            and held_indexes is not None
            and all(idx_for(tid, sid) is cached_idx for tid, sid, cached_idx in held_indexes)
        ):
            return out_repr, out_json
        if all(_same_found(near(*args), found) for args, found in held_lookups):
            if idx_for is not None:
                memo[key] = (
                    _word_indexes_for(idx_for, held_lookups),
                    held_lookups,
                    out_repr,
                    out_json,
                )
            return out_repr, out_json
    lookups: list[tuple[tuple[Any, ...], Any]] = []

    def recording(*args: Any) -> Any:
        found = near(*args)
        lookups.append((args, found))
        return found

    ramps = _outside_ramps(clip, recording, opens, closes)
    out_repr, out_json = repr(ramps), _dumps(ramps)
    word_indexes = _word_indexes_for(idx_for, lookups) if idx_for is not None else None
    memo[key] = (word_indexes, lookups, out_repr, out_json)
    return out_repr, out_json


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


def setup_context_digest(context: Mapping[str, Any]) -> str:
    """Canonical digest of ``project.setup.context``, cached while unchanged in a batch."""

    def context_digest(ctx: Mapping[str, Any]) -> str:
        settings = {key: leaf.model_dump(mode="json") for key, leaf in ctx.items()}
        return short_digest(json.dumps(settings, sort_keys=True))

    return batch_memo("setup.context", context, context_digest)
