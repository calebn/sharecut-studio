"""Short clips that let a person hear every voice on one recording before deciding (#5693).

Two voices get one 10 s window around a hand-over, with about half of it each, so the
listener hears both back to back. A recording where no window holds enough of both (long
monologues), or one with three or more voices, gets a 5 s clip of each voice instead: a
single window rarely catches three people clearly.

Clips are placed by what they hold, not at a fixed time: each starts at, ends at or is
centred on a turn boundary, and counts only speech heard alone and attributed with
confidence, so a clip is not a stretch of silence, crosstalk or a guess. Pure: turns in, source seconds out.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from podcast_mcp.engines.speaker_split import SpeakerTurn

HAND_OVER_SEC = 10.0
SNIPPET_SEC = 5.0
# A hand-over window needs at least this much of each voice heard alone ("about 4 to 5 s
# each" in a 10 s window, less the pause between them).
MIN_EACH_SEC = 3.0
# A per-voice clip needs at least this much of its voice heard alone.
MIN_SNIPPET_SEC = 2.0
# Turns attributed below this confidence are not counted as clear (``LOW_CONFIDENCE``
# in ``edits/speaker_split.py`` reports them).
MIN_CONFIDENCE = 0.5


@dataclass(frozen=True)
class PreviewClip:
    """``[start, end)`` source seconds; ``voices`` heard alone in it, first heard first."""

    start: float
    end: float
    voices: tuple[int, ...]


Span = tuple[float, float]


# Overlaps and window starts are compared to the millisecond, so float noise from the
# boundary arithmetic never decides a tie.
_MS = 3


def _overlap(spans: Iterable[Span], start: float, end: float) -> float:
    return round(sum(max(0.0, min(e, end) - max(s, start)) for s, e in spans), _MS)


def _first_heard(spans: Sequence[Span], start: float, end: float) -> float:
    return min((max(s, start) for s, e in spans if e > start and s < end), default=end)


@dataclass(frozen=True)
class _Voices:
    solo: dict[int, list[Span]]
    noisy: list[Span]  # crosstalk and unsure turns: heard, but not cleanly anyone's
    boundaries: list[float]

    @classmethod
    def of(cls, turns: Sequence[SpeakerTurn]) -> _Voices:
        solo: dict[int, list[Span]] = {}
        noisy: list[Span] = []
        bounds: set[float] = set()
        for t in turns:
            if t.end <= t.start:
                continue
            bounds.update((t.start, t.end))
            if t.crosstalk or t.confidence < MIN_CONFIDENCE:
                noisy.append((t.start, t.end))
            else:
                solo.setdefault(t.speakers[0], []).append((t.start, t.end))
        return cls(solo, noisy, sorted(bounds))

    def order(self) -> list[int]:
        return sorted(self.solo, key=lambda v: (min(s for s, _ in self.solo[v]), v))

    def candidates(self, length: float, duration: float) -> list[float]:
        """Window starts placed by turn boundaries: starting at one, centred on one (a
        hand-over between two long turns), or ending at one."""
        last = max(0.0, duration - length)
        starts = {
            round(min(max(0.0, b - shift), last), _MS)
            for b in self.boundaries
            for shift in (0.0, length / 2, length)
        }
        return sorted(starts)


def _hand_over(voices: _Voices, a: int, b: int, duration: float) -> PreviewClip | None:
    length = min(HAND_OVER_SEC, duration)
    best: tuple[float, float, float] | None = None
    best_start = 0.0
    for start in voices.candidates(length, duration):
        end = start + length
        each = min(_overlap(voices.solo[a], start, end), _overlap(voices.solo[b], start, end))
        if each < MIN_EACH_SEC:
            continue
        # most of the quieter voice, then least crosstalk, then earliest
        key = (-each, _overlap(voices.noisy, start, end), start)
        if best is None or key < best:
            best, best_start = key, start
    if best is None:
        return None
    end = best_start + length
    heard = sorted((a, b), key=lambda v: (_first_heard(voices.solo[v], best_start, end), v))
    return PreviewClip(best_start, end, tuple(heard))


def _snippet(voices: _Voices, voice: int, duration: float) -> PreviewClip | None:
    length = min(SNIPPET_SEC, duration)
    others = [span for v, spans in voices.solo.items() if v != voice for span in spans]
    others += voices.noisy
    best: tuple[float, float] | None = None
    best_start = 0.0
    for start in voices.candidates(length, duration):
        end = start + length
        own = _overlap(voices.solo[voice], start, end)
        if own < min(MIN_SNIPPET_SEC, length):
            continue
        key = (_overlap(others, start, end) - own, start)
        if best is None or key < best:
            best, best_start = key, start
    if best is None:
        return None
    return PreviewClip(best_start, best_start + length, (voice,))


def voice_preview(turns: Sequence[SpeakerTurn], duration: float) -> tuple[PreviewClip, ...]:
    """Clips to hear each voice in ``turns`` before choosing what to do with the recording.

    Two voices: one hand-over window when a 10 s window holds 3 s or more of each alone,
    else a 5 s clip of each. One, or three or more: a 5 s clip of each. A voice with too
    little clear speech gets no clip. Clips come in the order the voices are first heard.
    """
    if duration <= 0:
        return ()
    voices = _Voices.of(turns)
    order = voices.order()
    if len(order) == 2:
        window = _hand_over(voices, order[0], order[1], duration)
        if window is not None:
            return (window,)
    clips = (_snippet(voices, v, duration) for v in order)
    return tuple(c for c in clips if c is not None)
