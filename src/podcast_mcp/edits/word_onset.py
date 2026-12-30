"""Where a voice begins and ends around a cut, and where the next word starts after a
filler, read from the audio (#978, #1061, #1064).

A cut's left edge has the mirror problem. The aligner starts a filler late: both lab
"um"s voice 320-350 ms before their word start (616.26, 713.00), so a cut from the
word start leaves the head of the "um" audible. :func:`voice_onset` walks back
from the word start to the last quiet frame before the filler's voice.

The kept words either side of a cut have the same problem in reverse. Word times
end a word before its voice does: the lab "So" at 230.78 voices for 200 ms more and
decays under the audibility floor only at 230.98, so a mute from 230.805 cut the
second half of the word. :func:`voice_end` walks forward from a kept word's end to
its first quiet frame, and :func:`voice_onset` walks back from the next kept word's
start, so a cut never starts or ends inside either word's voice.

Both walks read quiet against the track's own levels (:attr:`LevelProfile.voice_floor_db`), not
a fixed dBFS floor. Tighten reads raw, unnormalized tracks: with the lab host track
scaled by -12 dB, a fixed -42 dBFS floor ended 487 of its 739 kept words' voices
more than 20 ms early, back inside the words. A dip that misses the floor still ends
a voice when it is a deep valley near the floor (:func:`_voice_breaks`): the ``ss``
of "digress." clears the floor by only 1 dB before the owner-approved "uh" at 706.02.

A padded filler cut fades back in on whatever follows its right edge, so that edge
must keep the next word's first phoneme and a plosive's burst whole. Word times
cannot place it: Whisper and the forced aligner drift by up to ~1.2 s on the lab
tape, and "know, she" runs together with no quiet between. The scan starts at the
loudest frame of the filler's last ``_FILLER_TAIL_SEC`` by word time (so a filler end
the aligner placed inside the next word still starts inside the filler) and stops at
the first sign of new sound:

* After the filler decays below the audibility floor, the onset is the first frame
  that is audible again, or the first high-band jump out of the quiet. A plosive's
  closure is quiet; its burst is a short broadband transient that can stay under the
  audibility floor yet jumps clear of the room in the band above 2 kHz.
* With no quiet between (continuous voice), the onset is the foot of the rise: once a
  rise (in level or in the high band) shows a new sound began, walk back to where
  the level started to climb. The dip's trough is too early. The owner still heard
  "uh" when the cut ended at the trough, because the level falls into a low, dark
  stretch and the next word starts at the foot of the rise after it (lab "uh, we":
  trough 706.37, foot 706.42-706.44, 2026-10-05).

The onset's kind says how it can be faded over. A ``BURST`` rises at least
``_BURST_KIND_DB`` in the high band within one frame: a plosive out of closure jumps
from room noise at once (lab 22 and 40 dB), and a fade over it would soften the
burst. A ``GRADUAL`` onset (fricative, glide, nasal, vowel) ramps over several
frames, so a fade-in has room to cover it (lab "know, she" at 1441.71: +4 dB per
frame, the owner approved 112 ms; "uh, we" at 706.45: +10 to +14 dB per frame).
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import NamedTuple, cast

import numpy as np

from podcast_mcp.edits.acoustic_laugh import BURST_DIP_DB, burst_count
from podcast_mcp.edits.audio_cache import TrackAudioCache
from podcast_mcp.edits.voiced_runs import FRAME_SEC, HEARD_APART_DEPTH_DB, HOP_SEC, LEVEL_HOP_SEC
from podcast_mcp.engines.pcm_cache import FrameLevels
from podcast_mcp.engines.session_timeline import word_source_span
from podcast_mcp.models import Transcript, TranscriptWord
from podcast_mcp.util.dsp import frame_band_db, is_valley, valley_basins
from podcast_mcp.util.intervals import HalfOpenIntervalIndex, merge_intervals
from podcast_mcp.util.timebase import SourceSec

# The bottom of a dip this deep on both sides ends a voice even when it misses the
# floor: the ``ss`` of "digress." dips 19 dB under itself and 28 dB under the "uh"
# after it (lab 706.00). A vowel's level ripples by a few dB from frame to frame.
_VALLEY_DEPTH_DB = 15.0
# A walk stops at a valley only this close over the floor. A passage spoken louder
# than the track's speech level lifts its dips with it; any deeper allowance stops
# walks at dips inside words (stop closures, syllable breaks). On the lab host track,
# walks started 150 ms inside 362 kept words stop inside the word 61 times on the
# floor alone, 73 times with 3 dB, 88 with 6 dB and 105 at any level.
_VALLEY_SLACK_DB = 3.0
# How far into the kept word's own voice a valley's flank is read past the walk's
# start, so a word time placed on the dip still sees the word's level beside it.
_VALLEY_FLANK_SEC = 0.1

_HIGH_BAND_HZ = 2000.0
# A dip this far under the loudest filler frame since the scan began ends the filler.
_FALL_DB = 3.0
# A level rise this large out of a voiced dip, or a high-band jump this large out of
# a dip or the quiet, is a new sound.
_RISE_DB = 6.0
_BURST_DB = 12.0
# A single-frame high-band jump this large is a plosive's burst. A vowel or glide
# climbing out of a dark stretch gains 10-14 dB per frame, which _BURST_DB still
# calls a new sound, but a fade-in can cover it.
_BURST_KIND_DB = 18.0
# A high-band jump out of the quiet must also reach this far under the track's voice
# floor, so the flicker of room noise in that band (about 10 dB) is not read as a burst.
# Why 28 dB: docs/filler-cut-quality.md § Policy, Voice floor.
_BURST_FLOOR_UNDER_VOICE_FLOOR_DB = 28.0
# A frame counts as the climb's lower step only when it is this far under the next:
# the dark stretch before a rise is flat to a fraction of a dB, not a ramp.
_FOOT_DB = 0.5
_FILLER_TAIL_SEC = 0.15
# Frames read past ``end`` so a rise there can still confirm a dip before it.
_CONFIRM_SEC = 0.06
_SAME_INSTANT_SAMPLES = 2.0


class OnsetKind(Enum):
    BURST = "burst"
    GRADUAL = "gradual"


@dataclass(frozen=True)
class Onset:
    """Where new sound begins (source seconds) and whether a fade-in may cover it."""

    sec: float
    kind: OnsetKind


def _voice_breaks(
    levels: np.ndarray, quiet_db: float, *, valley_max_db: float, depth_db: float
) -> np.ndarray:
    """Frames where a voice breaks: under ``quiet_db``, or the bottom of a ``depth_db``
    dip no louder than ``valley_max_db``."""
    breaks = levels < quiet_db
    bottoms = np.zeros(levels.size, dtype=bool)
    bottoms[1:-1] = (levels[1:-1] <= levels[:-2]) & (levels[1:-1] <= levels[2:])
    for k in np.flatnonzero(bottoms & ~breaks & (levels <= valley_max_db)):
        breaks[k] = is_valley(levels, int(k), depth_db)
    return breaks


def _frames(cache: TrackAudioCache, anchor: float, t0: float, t1: float) -> FrameLevels:
    """The level frames from ``t0`` to ``t1``, started every :data:`LEVEL_HOP_SEC` from ``anchor``."""
    return cache.waveform.frame_levels(anchor, t0, t1, frame_sec=FRAME_SEC, hop_sec=LEVEL_HOP_SEC)


def _walk_breaks(
    cache: TrackAudioCache, levels: np.ndarray, *, heard_apart: bool = False
) -> np.ndarray:
    quiet_db = cache.profile.voice_floor_db
    if heard_apart:
        return _voice_breaks(
            levels, quiet_db, valley_max_db=math.inf, depth_db=HEARD_APART_DEPTH_DB
        )
    return _voice_breaks(
        levels, quiet_db, valley_max_db=quiet_db + _VALLEY_SLACK_DB, depth_db=_VALLEY_DEPTH_DB
    )


def voice_onset(
    cache: TrackAudioCache, word_start: float, floor: float, *, heard_apart: bool = False
) -> float | None:
    """Where a word's voice begins (source seconds), walking back from its word start.

    The word is a filler a cut starts at, or the kept word a cut must end before.
    The walk stops at the first frame where the voice breaks (under
    :attr:`LevelProfile.voice_floor_db`, or a valley near it); the onset is the start of the frame
    after it. It does not bridge short dips the way voiced runs do: the "ss" of
    "digress." falls under the floor for only 20 ms before the owner-approved "uh" at
    706.02 on the lab tape. ``word_start`` comes back when the voice begins at or
    after the word start, or inside the frame holding it. ``None`` means the voice
    never breaks back to ``floor``, so it runs on from whatever lies there with no
    quiet frame to cut in.

    ``heard_apart`` also stops the walk at a valley :data:`HEARD_APART_DEPTH_DB` deep
    on both sides at any level, the break :func:`voice_separates` reads. It is for a
    sound the transcript missed that ends in such a valley before the word (#1358): the
    walk back from the word runs through the valley into that sound, which is not the
    word's voice. A word can dip that deep inside itself too (a stop closure, the break
    between two syllables, "uh-huh"), so the walk alone cannot tell the two apart: the
    caller asks only for a span that is one sustained sound (:func:`is_one_hum`).
    """
    frames = _frames(cache, word_start, floor, word_start + _VALLEY_FLANK_SEC + FRAME_SEC)
    breaks = _walk_breaks(cache, frames.levels, heard_apart=heard_apart)
    k = min(frames.levels.size - 1, frames.index(word_start))
    if k < 0 or breaks[k]:
        return word_start
    earlier = np.flatnonzero(breaks[:k])
    if earlier.size == 0:
        return None
    onset = frames.time(int(earlier[-1]) + 1)
    # The onset frame holds the voice somewhere in its 20 ms; only a frame wholly
    # before the word start shows the voice began earlier.
    return onset if onset + FRAME_SEC <= word_start + 1e-9 else word_start


def edge_in_valley(cache: TrackAudioCache, start: float, edge: float, word_start: float) -> bool:
    """Whether ``edge`` lies in the lower half of the valley a ``heard_apart`` walk stops at.

    The frames are the ones the walk reads, from ``start`` to a little past
    ``word_start``; the valley's lower half is :func:`~podcast_mcp.util.dsp.valley_basins`,
    the stretch the voiced-edge check leaves out of both runs.
    """
    frames = _frames(cache, word_start, start, word_start + _VALLEY_FLANK_SEC + FRAME_SEC)
    basin = valley_basins(frames.levels, HEARD_APART_DEPTH_DB)
    k = frames.index(edge)
    return 0 <= k < basin.size and bool(basin[k])


def decay_valley_onset(cache: TrackAudioCache, word_start: float, start: float) -> float | None:
    """Where a hum from ``start`` ends in a valley before a kept word, or ``None``.

    The kept word's voice walks back from ``word_start`` through a valley that stays over
    the voice floor into the sound before it (#1358). When that sound, from ``start`` to
    the valley, is one hum that decays (:func:`is_one_hum`), this is the frame after the
    valley's bottom, where the word's own voice begins; any other sound keeps the plain
    :func:`voice_onset` walk. The one rule for propose time and for approval time.
    """
    apart = voice_onset(cache, word_start, start, heard_apart=True)
    if apart is None or apart == voice_onset(cache, word_start, start):
        return None
    return apart if is_one_hum(cache, start, apart) else None


def edge_decays_into_valley(
    cache: TrackAudioCache, start: float, edge: float, word_start: float
) -> bool:
    """Whether a cut from ``start`` ends at ``edge`` in the valley a hum decays into before the word."""
    return decay_valley_onset(cache, word_start, start) is not None and edge_in_valley(
        cache, start, edge, word_start
    )


@dataclass(frozen=True)
class _KeptWordIndex:
    """Immutable bisect index over kept (unsuppressed, non-empty) words of one transcript."""

    by_start: tuple[TranscriptWord, ...]
    starts: tuple[float, ...]
    start_ordinals: tuple[int, ...]
    prefix_max_end: tuple[float, ...]
    by_end: tuple[TranscriptWord, ...]
    ends: tuple[float, ...]

    @classmethod
    def from_transcript(cls, transcript: Transcript) -> _KeptWordIndex:
        return transcript.memoize_words(
            "word_onset.kept_word_index", lambda: cls._build(transcript.words)
        )

    @classmethod
    def _build(cls, words: Sequence[TranscriptWord]) -> _KeptWordIndex:
        kept = [(i, w) for i, w in enumerate(words) if not w.suppressed and w.end > w.start]
        if not kept:
            return cls((), (), (), (), (), ())
        ordered_start = sorted(kept, key=lambda pair: pair[1].start)
        by_start = tuple(w for _, w in ordered_start)
        starts = tuple(w.start for _, w in ordered_start)
        start_ordinals = tuple(i for i, _ in ordered_start)
        max_end = float("-inf")
        prefix_max: list[float] = []
        for _, w in ordered_start:
            if w.end > max_end:
                max_end = w.end
            prefix_max.append(max_end)
        by_end_list: list[TranscriptWord] = []
        for _, w in sorted(kept, key=lambda pair: pair[1].end):
            if not by_end_list or w.end != by_end_list[-1].end:
                by_end_list.append(w)
        by_end = tuple(by_end_list)
        ends = tuple(w.end for w in by_end)
        return cls(by_start, starts, start_ordinals, tuple(prefix_max), by_end, ends)

    def next_word(self, end: float) -> TranscriptWord | None:
        idx = bisect_left(self.starts, end)
        return self.by_start[idx] if idx < len(self.by_start) else None

    def prev_word(self, start: float) -> TranscriptWord | None:
        idx = bisect_right(self.ends, start) - 1
        return self.by_end[idx] if idx >= 0 else None

    def max_end_starting_before(self, start: float) -> float | None:
        idx = bisect_left(self.starts, start) - 1
        return self.prefix_max_end[idx] if idx >= 0 else None

    def first_covered_outside(
        self,
        start: float,
        end: float,
        exclude_start: float,
        exclude_end: float,
    ) -> TranscriptWord | None:
        lo = bisect_left(self.starts, start)
        hi = bisect_left(self.starts, end)
        best_ord: int | None = None
        best_word: TranscriptWord | None = None
        for pos in range(lo, hi):
            w = self.by_start[pos]
            if w.end <= end and not (exclude_start <= w.start and w.end <= exclude_end):
                ordinal = self.start_ordinals[pos]
                if best_ord is None or ordinal < best_ord:
                    best_ord = ordinal
                    best_word = w
        return best_word


@dataclass(frozen=True)
class _SpeechWordIndex:
    """Immutable interval index over active, unignored, non-hallucination words."""

    entries: tuple[tuple[TranscriptWord, SourceSec, SourceSec], ...]
    intervals: HalfOpenIntervalIndex

    @classmethod
    def from_transcript(cls, transcript: Transcript) -> _SpeechWordIndex:
        return transcript.memoize_words(
            "word_onset.speech_word_index", lambda: cls._build(transcript.words)
        )

    @classmethod
    def _build(cls, words: Sequence[TranscriptWord]) -> _SpeechWordIndex:
        entries = tuple(
            (w, *word_source_span(w.start, w.end))
            for w in words
            if not (w.suppressed or w.ignored or w.suspect_hallucination)
        )
        return cls(entries, HalfOpenIntervalIndex.build((s, e) for _, s, e in entries))


_BATCH_OVERLAP_QUERY_THRESHOLD = 8


def _overlapping_from_index(
    index: _SpeechWordIndex,
    sources_by_part: Sequence[Sequence[tuple[float, float]]],
) -> list[tuple[TranscriptWord, SourceSec, SourceSec]]:
    if not index.entries:
        return []
    ordinals: set[int] = set()
    for sources in sources_by_part:
        for lo, hi in sources:
            ordinals.update(index.intervals.overlapping_ordinals(lo, hi))
    if not ordinals:
        return []
    return [index.entries[i] for i in sorted(ordinals)]


def _overlapping_direct_scan(
    words: Sequence[TranscriptWord],
    queries: list[tuple[float, float]],
) -> list[tuple[TranscriptWord, SourceSec, SourceSec]]:
    merged = merge_intervals(queries, gap=0.0)
    min_lo = merged[0][0]
    max_hi = merged[-1][1]
    single = len(merged) == 1
    out: list[tuple[TranscriptWord, SourceSec, SourceSec]] = []
    for w in words:
        if w.suppressed or w.ignored or w.suspect_hallucination:
            continue
        ws = w.start
        if ws >= max_hi:
            continue
        we = w.end
        if we > ws and we <= min_lo:
            continue
        s, e = word_source_span(ws, we)
        if e <= s:
            continue
        if single:
            if s < max_hi and e > min_lo:
                out.append((w, s, e))
        elif any(s < hi and e > lo for lo, hi in merged):
            out.append((w, s, e))
    return out


def overlapping_speech_words(
    transcript: Transcript,
    sources_by_part: Sequence[Sequence[tuple[float, float]]],
) -> list[tuple[TranscriptWord, SourceSec, SourceSec]]:
    """Active speech words overlapping any span in ``sources_by_part``, in transcript order."""
    hit, cached = transcript.peek_memoized_words("word_onset.speech_word_index")
    if hit:
        return _overlapping_from_index(cast(_SpeechWordIndex, cached), sources_by_part)
    queries = [
        (float(lo), float(hi)) for sources in sources_by_part for lo, hi in sources if hi > lo
    ]
    if not queries:
        return []
    if len(sources_by_part) > _BATCH_OVERLAP_QUERY_THRESHOLD:
        return _overlapping_from_index(
            _SpeechWordIndex.from_transcript(transcript), sources_by_part
        )
    return _overlapping_direct_scan(transcript.words, queries)


def next_kept_word(transcript: Transcript | None, end: float) -> TranscriptWord | None:
    """The kept word that starts first at or after ``end``."""
    if transcript is None:
        return None
    return _KeptWordIndex.from_transcript(transcript).next_word(end)


def prev_kept_word(transcript: Transcript | None, start: float) -> TranscriptWord | None:
    """The kept word that ends last at or before ``start`` (first in transcript order on ties)."""
    if transcript is None:
        return None
    return _KeptWordIndex.from_transcript(transcript).prev_word(start)


def kept_word_max_end_before(transcript: Transcript | None, start: float) -> float | None:
    """Maximum ``end`` among kept words with ``word.start < start``, or ``None``."""
    if transcript is None:
        return None
    return _KeptWordIndex.from_transcript(transcript).max_end_starting_before(start)


def first_covered_kept_word(
    transcript: Transcript | None,
    start: float,
    end: float,
    *,
    exclude_start: float,
    exclude_end: float,
) -> TranscriptWord | None:
    """First kept word in transcript order covered by ``[start, end]`` outside the excluded span."""
    if transcript is None:
        return None
    return _KeptWordIndex.from_transcript(transcript).first_covered_outside(
        start, end, exclude_start, exclude_end
    )


def is_one_hum(cache: TrackAudioCache, start: float, end: float) -> bool:
    """Whether ``[start, end)`` holds one sustained sound that decays: one burst, no step up.

    The level rises, holds and falls once, as an "uh" does. Syllables, words and
    phrases switch the voice on and off, so their level has several bursts, each
    :data:`~podcast_mcp.edits.acoustic_laugh.BURST_DIP_DB` apart (the burst measure
    behind ``likely_laugh``). A quiet plateau followed by a louder syllable is one burst
    too, since the level only rises, but a decaying hum never steps up: the frames before
    its peak region (within ``BURST_DIP_DB`` of the loudest frame) are its onset, fewer
    than the frames it holds there. Both measures are dB differences inside the span, so
    they are the same at every recording level and for every speaker.
    """
    levels = _frames(cache, start, start, end).levels
    if burst_count(levels) != 1:
        return False
    peak_region = np.flatnonzero(levels >= levels.max() - BURST_DIP_DB)
    return int(peak_region[0]) <= peak_region.size


def _frames_from_word_end(
    cache: TrackAudioCache, word_end: float, ceiling: float
) -> tuple[FrameLevels, int, int]:
    """Frames from ``_VALLEY_FLANK_SEC`` before a word end to ``ceiling``, one starting on the word end.

    Returns them, the index of the frame that starts on the word end, and the index past
    the last frame that starts before ``ceiling``.
    """
    frames = _frames(
        cache, word_end, word_end - _VALLEY_FLANK_SEC, max(word_end, ceiling) + FRAME_SEC
    )
    first = frames.index(word_end)
    reach = max(0, math.ceil((ceiling - word_end) / frames.hop_sec - 1e-9))
    return frames, first, min(frames.levels.size, first + reach)


def voice_end(cache: TrackAudioCache, word_end: float, ceiling: float) -> float | None:
    """Where a kept word's voice ends (source seconds), walking forward from its word end.

    The mirror of :func:`voice_onset`. The walk stops at the first frame where the
    voice breaks; the voice ends with the frame before it, where a voiced run's edge
    would sit. ``word_end`` comes back when the voice ends at or before the word end:
    the frame that starts on it is already quiet. ``None`` means the voice never breaks
    before ``ceiling``: it runs on through everything up to there.
    """
    frames, first, last = _frames_from_word_end(cache, word_end, ceiling)
    breaks = _walk_breaks(cache, frames.levels)
    if last <= first or first < 0 or first >= breaks.size or breaks[first]:
        return word_end
    broken = np.flatnonzero(breaks[first + 1 : last])
    if broken.size == 0:
        return None
    return frames.time(first + int(broken[0])) + FRAME_SEC


def voice_separates(cache: TrackAudioCache, word_end: float, end: float) -> bool:
    """Whether anything between a kept word's end and ``end`` separates its voice from what follows.

    A quiet frame does, and so does a dip ``HEARD_APART_DEPTH_DB`` deep at any level:
    on the lab tape the edge of the repeated "that" at 753.17 sits in a dip 20 dB
    under "well," either side of it at -30 dBFS, far over the floor, and the words
    are heard apart. With Whisper times the repeat at 752.72-752.90 holds -6 to
    -12 dBFS with no such dip: that span is the kept "well," itself, and a cut there
    clips it.
    """
    frames, first, last = _frames_from_word_end(cache, word_end, end)
    breaks = _voice_breaks(
        frames.levels,
        cache.profile.voice_floor_db,
        valley_max_db=math.inf,
        depth_db=HEARD_APART_DEPTH_DB,
    )
    return bool(breaks[first:last].any())


def _covering(frames: FrameLevels, at: float) -> range:
    """The frames whose 20 ms hold the instant ``at``."""
    last = frames.index(at)
    return range(max(0, last - round(FRAME_SEC / frames.hop_sec) + 1), last + 1)


def _end_walk(
    cache: TrackAudioCache, word_end: float, ceiling: float, grid: float
) -> tuple[float, float] | None:
    frames = _frames(cache, grid, word_end - FRAME_SEC, max(word_end, ceiling) + FRAME_SEC)
    breaks = _walk_breaks(cache, frames.levels)
    held = [k for k in _covering(frames, word_end) if k < breaks.size and not breaks[k]]
    if not held:
        return word_end, word_end
    last = min(breaks.size, frames.index(max(word_end, ceiling)) + 1)
    broken = np.flatnonzero(breaks[held[-1] + 1 : last])
    if broken.size == 0:
        return None
    release = frames.time(held[-1] + 1 + int(broken[0]))
    plain = max(word_end, release + FRAME_SEC - frames.hop_sec)
    same = abs(release - word_end) <= _SAME_INSTANT_SAMPLES / cache.waveform.sample_rate
    return (word_end if same else plain), plain


def settled_voice_onset(
    cache: TrackAudioCache, word_start: float, floor: float, grid: float
) -> float | None:
    """Where a word's voice begins, read so a few milliseconds of transcript time cannot move it.

    :func:`voice_onset` starts its walk at the one frame that begins on the word start, so
    a word start a few milliseconds later can read a voiced frame where the earlier one read
    a quiet one, and the onset jumps by a frame. This walks back from the earliest voiced
    frame holding the word start, on the grid laid from ``grid``, a point of the audio, and
    reports where that frame's voiced run begins, as :func:`voice_onset` does for a word
    starting a frame or more after it. The frame before it is wholly quiet, so the voice
    begins in the last hop of that frame: when the word start is within a couple of samples
    of that, the word start is reported. The word start is also reported when no voiced frame
    holds it, that is while the voice begins more than a frame after it. ``None`` means the
    voice runs back unbroken to ``floor``.
    """
    frames = _frames(cache, grid, floor, word_start + FRAME_SEC)
    breaks = _walk_breaks(cache, frames.levels)
    held = [k for k in _covering(frames, word_start) if k < breaks.size and not breaks[k]]
    if not held:
        return word_start
    earlier = np.flatnonzero(breaks[: held[0]])
    if earlier.size == 0:
        return None
    first = frames.time(int(earlier[-1]) + 1)
    if (
        abs(first + FRAME_SEC - frames.hop_sec - word_start)
        <= _SAME_INSTANT_SAMPLES / cache.waveform.sample_rate
    ):
        return word_start
    return first


def settled_voice_end(
    cache: TrackAudioCache, word_end: float, ceiling: float, grid: float
) -> float | None:
    """Where a kept word's voice ends, read so a few milliseconds of transcript time cannot move it.

    The mirror of :func:`settled_voice_onset`: the walk forward starts from the latest voiced
    frame holding the word end. The release is where the last voiced frame ends, as
    :func:`voice_end` reports it, and never earlier than the word end; the word end itself
    when the voice ends within a couple of samples of it. ``None`` means the voice runs on
    unbroken to ``ceiling``.
    """
    walk = _end_walk(cache, word_end, ceiling, grid)
    return None if walk is None else walk[0]


class VoiceEdges(NamedTuple):
    """A word's settled onset and release, and the release guard the quiet after the word is
    read from: the release, or the end of the voiced frame the voice stops in when the word
    end is within a couple of samples of where that frame's successor starts, because the
    smoothed levels have not settled below the word end itself."""

    onset: float | None
    release: float | None
    release_guard: float | None


def settled_voice_edges(
    cache: TrackAudioCache,
    grid: float,
    floor: float,
    ceiling: float | None,
    start: float,
    end: float,
) -> VoiceEdges:
    """:func:`settled_voice_onset` at ``start`` and :func:`settled_voice_end` at ``end``, walking
    no further than ``floor``, the end of the word before, and ``ceiling``, the start of the
    word after (the end of the recording when ``None``)."""
    if ceiling is None:
        ceiling = cache.waveform.samples.size / int(cache.waveform.sample_rate)
    release = _end_walk(cache, end, ceiling, grid) or (None, None)
    return VoiceEdges(settled_voice_onset(cache, start, floor, grid), *release)


def next_onset(cache: TrackAudioCache, filler_end: float, end: float) -> Onset | None:
    """Where new sound begins after a filler, if it begins before ``end``.

    ``filler_end`` is the filler's word-time end. Quiet is the track's voice floor.
    Times are frame starts on a :data:`HOP_SEC` lattice anchored at ``filler_end``, so
    the returned onset is never later than the sound it marks and does not depend on
    where the recording starts. A rise is confirmed when the sound is still audible a
    frame (two lattice steps, 20 ms) after it; a high-band jump out of a level that has not
    dipped also needs the level not to have fallen by :data:`_FALL_DB` by then, since one
    that has is the filler's own tail stopping with a click, not a new sound.
    """
    quiet_db = cache.profile.voice_floor_db
    burst_floor_db = quiet_db - _BURST_FLOOR_UNDER_VOICE_FLOOR_DB
    frames = _frames(
        cache, filler_end, filler_end - _FILLER_TAIL_SEC, end + _CONFIRM_SEC + FRAME_SEC
    )
    if frames.levels.size == 0:
        return None
    step = max(1, round(HOP_SEC / frames.hop_sec))
    phase = frames.index(filler_end) % step
    levels = frames.levels[phase::step]
    bands = frame_band_db(
        frames.samples,
        int(cache.waveform.sample_rate),
        frames.frame,
        frames.hop,
        lo_hz=_HIGH_BAND_HZ,
    )[phase::step]
    if levels.size == 0:
        return None

    confirm = max(1, round(FRAME_SEC / HOP_SEC))

    def at(k: int) -> float:
        return frames.time(phase + k * step)

    def onset_at(k: int, foot: int) -> Onset | None:
        if at(foot) >= end:
            return None
        jumps = (bands[j] - bands[j - 1] >= _BURST_KIND_DB for j in (k, k - 1) if j >= 1)
        return Onset(at(foot), OnsetKind.BURST if any(jumps) else OnsetKind.GRADUAL)

    tail = min(levels.size, max(1, (frames.index(filler_end) - phase) // step + 1))
    first = peak_k = int(np.argmax(levels[:tail]))
    dip_level = dip_band = math.inf
    quiet_band: float | None = None
    for k in range(first, levels.size):
        level, band = float(levels[k]), float(bands[k])
        if quiet_band is not None:
            if level >= quiet_db or (band >= burst_floor_db and band >= quiet_band + _BURST_DB):
                return onset_at(k, k)
            quiet_band = min(quiet_band, band)
            continue
        if level < quiet_db:
            quiet_band = band
            continue
        climbing = dip_level <= levels[peak_k] - _FALL_DB and level >= dip_level + _RISE_DB
        if level >= levels[peak_k] and not climbing:
            peak_k = k
            dip_level, dip_band = level, band
            continue
        dip_level, dip_band = min(dip_level, level), min(dip_band, band)
        dipped = dip_level <= levels[peak_k] - _FALL_DB
        rose = (dipped and level >= dip_level + _RISE_DB) or band >= dip_band + _BURST_DB
        # A new sound goes on; the click of voice stopping dead falls quiet next frame.
        goes_on = k + confirm < levels.size and levels[k + confirm] >= quiet_db
        if rose and goes_on and (dipped or levels[k + confirm] > level - _FALL_DB):
            foot = k
            while foot - 1 > peak_k and levels[foot - 1] <= levels[foot] - _FOOT_DB:
                foot -= 1
            return onset_at(k, foot)
    return None
