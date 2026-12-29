"""Find where a camera's recording sits against the sound it follows, from both sounds (#6033).

The camera's own microphone hears the same words from across the room. A few stretches of it
are looked for in the whole recording first, then many short windows are matched closely, which
gives the offset to under a millisecond, the drift between the two clocks and any jump, like
the one a paused recorder leaves. Only the windows are read, so a camera file of many
gigabytes is not.

Times are seconds from the start of each file.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import NamedTuple, Protocol

import numpy as np

from podcast_mcp.engines.video_sync import (
    MAX_LINEAR_DRIFT_PPM,
    CameraSyncMeasurement,
    FloatArray,
    SyncStep,
    sound_measurement,
)

_SEARCH_RATE = 4000
_SEARCH_WINDOW_SEC = 20.0
_SEARCH_BLOCK_SEC = 2**19 / _SEARCH_RATE
_SEARCH_WINDOWS = 9
_MIN_WINDOW_SEC = 2.0
# Two stretches of the camera that point at one offset, give or take what two clocks can drift
# apart between them, are no chance: in a four hour show one in some 50,000 would be.
_AGREE_SEC = 0.15
_AGREE_DRIFT = 300e-6
# One stretch alone has to stand out this far above every other place in the recording.
_ALONE_Z_RATIO = 2.0

FINE_RATE = 16_000
_FINE_WINDOW_SEC = 8.0
_FINE_WINDOWS = 48
_FINE_RADIUS_SEC = 0.25
_FINE_MIN_Z = 7.0
_FINE_BAND_HZ = (100.0, 4000.0)
_FINE_AGREE_SEC = 0.010
# One frame. Below it, a jump is not seen, and a room's reflections look the same.
_STEP_SEC = 0.035
# Two recordings of one microphone have no reflections between them, so short windows are exact and
# show what an overloaded computer lost of either.
_SAME_WINDOW_SEC = 2.0
_SAME_WINDOWS = 600
_SAME_STEP_SEC = 0.003
_SAME_MAX_STEPS = 100
# A third of a picture. Each jump that is followed cuts the camera into one more piece.
_FOLLOWED_SEC = 0.010
_MAX_CONFIDENCE = 10.0
# A window counts as one with sound from this share of the usual loudness.
_LOUD_SHARE = 0.2
# With less than this share of the windows that have sound on both sides, the two only share
# something, like the show's music.
_MIN_LOUD_SHARE = 0.25
# A recorder that was paused goes on later in the recording, never earlier.
_BACK_SEC = 1.0
_MAX_JUMP_SEARCHES = 32
_FILL_WINDOWS = 8
# How far apart two clocks drift at most, give or take. More is measured, but takes longer.
_USUAL_DRIFT = 100e-6
# Hardly any two clocks drift apart by more. A few lost milliseconds in a short file look like it.
_MAX_USUAL_DRIFT = 300e-6
_PLACE_WINDOW_SEC = 2.0
_PLACE_CLEAR = 1.5
_LOBE_SEC = 0.010
_MAX_LEAD_READ_SEC = 300.0
_MAX_WINDOWS_ACROSS_JUMP = 2
_FADE_SEC = 0.1
_ANYWHERE = (-math.inf, math.inf)


class Sound(Protocol):
    """A mono recording that can be read a stretch at a time."""

    @property
    def duration_sec(self) -> float: ...

    def read(self, start_sec: float, duration_sec: float, sample_rate: int) -> FloatArray:
        """The stretch at *sample_rate*, with silence where the file has none."""


@dataclass(frozen=True)
class _Found:
    at_sec: float  # the middle of the stretch, on the camera's clock
    offset_sec: float  # lead time minus camera time
    z: float
    runner_up: float


def _faded(sound: FloatArray, rate: int) -> FloatArray:
    """*sound* around zero, with soft ends: two hard ends would match each other."""
    ramp = np.sin(np.linspace(0.0, np.pi / 2.0, round(_FADE_SEC * rate))) ** 2
    out = sound - float(np.mean(sound))
    out[: ramp.size] *= ramp
    out[-ramp.size :] *= ramp[::-1]
    return out


def _whiten(spectrum: np.ndarray) -> np.ndarray:
    mag = np.abs(spectrum)
    return spectrum / np.maximum(mag, float(np.max(mag)) * 1e-4 + 1e-12)


def _spread(count: int, first: float, last: float) -> list[float]:
    """*count* starts between *first* and *last*, the middle one first."""
    if count == 1 or last <= first:
        return [(first + last) / 2.0]
    order: list[float] = []
    level = 1
    while len(order) < count:
        order += [(2 * k + 1) / 2**level for k in range(2 ** (level - 1))]
        level += 1
    return [first + (last - first) * share for share in order[:count]]


def _search(
    lead: Sound,
    camera: Sound,
    check: Callable[[float], None],
    *,
    camera_span: tuple[float, float],
    lead_span: tuple[float, float],
    window_sec: float = _SEARCH_WINDOW_SEC,
    to_ends: bool = False,
    offsets: tuple[float, float] = _ANYWHERE,
) -> Iterator[list[_Found]]:
    """Look for stretches of a part of the camera in a part of *lead*, three at a time.

    They are nearer to its middle than to its ends, unless *to_ends*. Only places with an offset
    between *offsets* count.
    """
    rate = _SEARCH_RATE
    low, high = camera_span
    lead_low, lead_high = lead_span
    window = min(window_sec, high - low)
    if window < _MIN_WINDOW_SEC or lead_high - lead_low < _MIN_WINDOW_SEC:
        return
    fit = max(1, math.floor((high - low) / window))
    count = min(_SEARCH_WINDOWS, fit)
    if to_ends and count > 1:
        starts = [float(at) for at in np.linspace(low, high - window, count)]
    else:
        starts = _spread(count, low, high - window)
    n = 2**19
    half = round(window * rate)
    step = n - 2 * half
    blocks = max(1, math.ceil(((lead_high - lead_low) * rate + half) / step))
    rounds = [starts[i : i + 3] for i in range(0, len(starts), 3)]
    found: list[_Found] = []
    for turn, batch in enumerate(rounds):
        spectra = []
        for start in batch:
            sound = camera.read(start, window, rate)
            if np.ptp(sound) > 0:
                spectra.append((start, np.conj(_whiten(np.fft.rfft(_faded(sound, rate), n)))))
        peaks: dict[float, list[tuple[float, float]]] = {start: [] for start, _ in spectra}
        for block in range(blocks if spectra else 0):
            check((turn + block / blocks) / len(rounds))
            begin = round(lead_low * rate) + block * step - half
            piece = lead.read(begin / rate, (n - half) / rate, rate)
            if np.ptp(piece) == 0:
                continue
            spectrum = _whiten(np.fft.rfft(_faded(piece, rate), n))
            for start, wanted in spectra:
                corr = np.abs(np.fft.irfft(spectrum * wanted, n)[:step])
                scale = float(np.sqrt(np.mean(corr**2))) + 1e-12
                spots = (begin + np.arange(step)) / rate - start
                corr[(spots < offsets[0]) | (spots > offsets[1])] = 0.0
                lobe = round(_LOBE_SEC * rate)
                for _ in range(3):
                    at = int(np.argmax(corr))
                    peaks[start].append((float(corr[at]) / scale, (begin + at) / rate - start))
                    corr[max(0, at - lobe) : at + lobe + 1] = 0.0
        for start, near in peaks.items():
            # A block with no place between *offsets* has none.
            rows = [row for row in near if row[0] > 0.0]
            if not rows:
                continue
            rows.sort(reverse=True)
            z, offset = rows[0]
            # A small jump within the stretch leaves two peaks. Further apart, one may be an echo.
            rest = next((r[0] for r in rows[1:] if abs(r[1] - offset) > _STEP_SEC), 1.0)
            found.append(_Found(start + window / 2.0, offset, z, max(1.0, rest)))
        yield found


def _agreed(found: Sequence[_Found]) -> _Found | None:
    """The stretch that another one confirms, or that stands out by itself."""
    for a, b in itertools.combinations(sorted(found, key=lambda f: -f.z), 2):
        room = _AGREE_SEC + _AGREE_DRIFT * abs(a.at_sec - b.at_sec)
        if abs(a.offset_sec - b.offset_sec) <= room:
            return a
    best = max(found, key=lambda f: f.z / f.runner_up, default=None)
    return best if best and best.z / best.runner_up >= _ALONE_Z_RATIO else None


def fit_at_each_place(near: FloatArray, heard: FloatArray, reach: int) -> FloatArray:
    """How well *heard* fits *near* from each of its first *reach* samples on."""
    n = 1 << (near.size + heard.size - 1).bit_length()
    cross = _whiten(np.fft.rfft(_faded(near, FINE_RATE), n)) * np.conj(
        _whiten(np.fft.rfft(_faded(heard, FINE_RATE), n))
    )
    low, high = (round(hz * n / FINE_RATE) for hz in _FINE_BAND_HZ)
    cross[:low] = 0.0
    cross[high:] = 0.0
    return np.abs(np.fft.irfft(cross, n)[: reach + 1])


def _lag(near: FloatArray, heard: FloatArray, reach: int) -> tuple[float, float]:
    """How far into *near*, up to *reach* samples, *heard* starts, and how clear that is."""
    size = fit_at_each_place(near, heard, reach)
    at = int(np.argmax(size))
    if not 0 < at < reach:
        return at, 0.0  # the peak, if any, is further out
    left, mid, right = (float(size[at + k]) for k in (-1, 0, 1))
    bend = left - 2.0 * mid + right
    shift = 0.5 * (left - right) / bend if bend < 0.0 else 0.0
    return at + shift, mid / (float(np.sqrt(np.mean(size**2))) + 1e-12)


@dataclass(frozen=True)
class _Window:
    at_sec: float  # its middle, on the camera's clock
    offset_sec: float  # where it was found, or was looked for
    found: bool
    lead_rms: float
    camera_rms: float
    length_sec: float

    def start(self, slope: float) -> float:
        """Where the line of *slope* through this window begins."""
        return self.offset_sec - slope * self.at_sec


def _rms(sound: FloatArray) -> float:
    return float(np.std(sound))


def _walk(
    lead: Sound,
    camera: Sound,
    middles: Sequence[float],
    window: float,
    offset_sec: float,
    check: Callable[[], None],
) -> list[_Window]:
    """Match the windows around *middles* closely, each led by where those before it were."""
    pad = round(_FINE_RADIUS_SEC * FINE_RATE)
    heard_at = [offset_sec]
    out: list[_Window] = []
    for middle in middles:
        check()
        # One window that a reflection fooled doesn't lead the next ones astray.
        offset = float(np.median(heard_at[-5:]))
        start = middle - window / 2.0
        heard = camera.read(start, window, FINE_RATE)
        z = 0.0
        for _look in range(3):
            near = lead.read(
                start + offset - _FINE_RADIUS_SEC, window + 2 * _FINE_RADIUS_SEC, FINE_RATE
            )
            lag, clear = _lag(near, heard, 2 * pad)
            if clear < _FINE_MIN_Z or clear <= z:
                break
            z, moved = clear, (lag - pad) / FINE_RATE
            offset += moved
            if abs(moved) < _STEP_SEC:
                break  # further away, a reflection can hide that the sound itself is out of reach
        found = z > 0.0
        if found:
            heard_at.append(offset)
        out.append(_Window(middle, offset, found, _rms(near), _rms(heard), window))
    return out


def _agree(a: _Window, b: _Window, least_step: float = _STEP_SEC) -> bool:
    room = least_step + _USUAL_DRIFT * abs(a.at_sec - b.at_sec)
    return abs(a.offset_sec - b.offset_sec) <= room


def _run(rows: Sequence[_Window], start: _Window) -> int:
    """How many of *rows*, going away from *start*, belong to its part or follow from it."""
    found = [(-1, start), *((k, row) for k, row in enumerate(rows) if row.found)]
    for n in range(len(found) - 1, 0, -1):
        k, row = found[n]
        if any(_agree(row, other) for _k, other in found[max(0, n - 3) : n]):
            return k + 1
    return 0


@dataclass
class _Matcher:
    """Finds the place of every part of the camera; a paused recorder leaves several."""

    lead: Sound
    camera: Sound
    window: float
    check: Callable[[], None]
    searches: int
    gave_up: bool = False

    def walk(self, middles: Sequence[float], offset_sec: float) -> list[_Window]:
        return _walk(self.lead, self.camera, middles, self.window, offset_sec, self.check)

    def around(self, middles: Sequence[float], anchor: _Found) -> list[_Window]:
        later = self.walk([m for m in middles if m >= anchor.at_sec], anchor.offset_sec)
        earlier = self.walk([m for m in reversed(middles) if m < anchor.at_sec], anchor.offset_sec)
        return [*reversed(earlier), *later]

    def place(
        self,
        middles: Sequence[float],
        anchor: _Found,
        before: _Window | None = None,
        after: _Window | None = None,
    ) -> list[_Window]:
        """The windows around *middles*: the part of *anchor*, and what is on either side."""
        rows = self.around(middles, anchor)
        found = [row for row in rows if row.found]
        if len(found) == 1:
            # A part that is shorter than the room between two windows.
            at_sec, half = found[0].at_sec, self.window / 2.0
            sides = self.walk([at_sec - half, at_sec + half], found[0].offset_sec)
            rows = sorted([*rows, *sides], key=lambda row: row.at_sec)
            found = [row for row in rows if row.found]
        mine = [a for a in found if any(_agree(a, b) for b in found if b is not a)]
        if not mine:
            return rows
        out: list[_Window] = []
        # Two that disagree here are a small jump apart, with another part between them perhaps.
        for a, b in itertools.pairwise([before, *mine, after]):
            low = a.at_sec if a and a is not before else -math.inf
            high = b.at_sec if b and b is not after else math.inf
            out += self.fill([row for row in rows if low < row.at_sec < high], a, b)
            if b and b is not after:
                out.append(b)
        return out

    def fill(
        self, rows: list[_Window], before: _Window | None, after: _Window | None
    ) -> list[_Window]:
        """Find the place of *rows*, which lie between two parts or at an end of the camera."""
        low = before.at_sec if before else min((row.at_sec for row in rows), default=0.0)
        high = after.at_sec if after else max((row.at_sec for row in rows), default=0.0)
        if high - low <= self.window or (before and after and _agree(before, after)):
            return rows
        count = max(len(rows), min(_FILL_WINDOWS, math.floor((high - low) / self.window)))
        ends = int(before is not None), int(after is not None)
        spots = np.linspace(low, high, count + sum(ends))[ends[0] : count + ends[0]]
        middles = sorted({*(row.at_sec for row in rows), *map(float, spots)})
        head: list[_Window] = []
        tail: list[_Window] = []
        if before:
            near = self.walk(middles, before.offset_sec)
            head = near[: _run(near, before)]
            before = next((row for row in reversed(head) if row.found), before)
        rest = middles[len(head) :]
        if after:
            near = self.walk(rest[::-1], after.offset_sec)
            tail = near[: _run(near, after)][::-1]
            after = next((row for row in tail if row.found), after)
        rest = rest[: len(rest) - len(tail)]
        beside = before or after
        lost = self.walk(rest, beside.offset_sec) if beside else []
        anchor = self.search(lost, before, after)
        if anchor is not None:
            lost = self.place(rest, anchor, before, after)
        return [*head, *lost, *tail]

    def search(
        self, lost: Sequence[_Window], before: _Window | None, after: _Window | None
    ) -> _Found | None:
        """Look for a stretch that no part next to it explains, in what is left of the lead."""
        usual = [row.camera_rms for row in (before, after) if row]
        if not lost or not any(row.camera_rms > _LOUD_SHARE * min(usual) for row in lost):
            return None
        if self.searches <= 0:
            self.gave_up = True
            return None
        self.searches -= 1
        half = self.window / 2.0
        span = (lost[0].at_sec - half, lost[-1].at_sec + half)
        found = _search(
            self.lead,
            self.camera,
            lambda _share: self.check(),
            camera_span=span,
            lead_span=(
                max(0.0, before.at_sec + before.offset_sec - _BACK_SEC) if before else 0.0,
                min(self.lead.duration_sec, after.at_sec + after.offset_sec + _BACK_SEC)
                if after
                else self.lead.duration_sec,
            ),
            # Shorter ones find something anywhere, and a jump that isn't found is no jump.
            window_sec=max(2 * _MIN_WINDOW_SEC, min(_SEARCH_WINDOW_SEC, (span[1] - span[0]) / 3.0)),
        )
        least = before.offset_sec - _BACK_SEC if before else -math.inf
        most = after.offset_sec + _BACK_SEC if after else math.inf
        for batch in found:
            hit = _agreed([row for row in batch if least <= row.offset_sec <= most])
            if hit is not None:
                return hit
        return None


def _grid(
    lead: Sound, camera: Sound, anchor: _Found, window: float, step: float, most: int
) -> list[float]:
    """The middles of windows spread over all that the two have in common, *most* at the most."""
    first = max(0.0, -anchor.offset_sec) + window / 2.0
    last = min(camera.duration_sec, lead.duration_sec - anchor.offset_sec) - window / 2.0
    if last < first:
        return []
    count = min(most, max(1, math.floor((last - first) / step) + 1))
    return [first + (last - first) * k / max(1, count - 1) for k in range(count)]


@dataclass(frozen=True)
class _Line:
    """Offsets that change by one drift, and by a jump between two parts."""

    slope: float
    parts: list[list[_Window]]
    #: Where each part starts, at the camera's time zero.
    offsets: list[float]


def _slope(parts: Sequence[Sequence[_Window]]) -> float:
    slopes = [
        (b.offset_sec - a.offset_sec) / (b.at_sec - a.at_sec)
        for part in parts
        for gap in range(1, len(part))
        for a, b in zip(part, part[gap:], strict=False)
    ]
    limit = MAX_LINEAR_DRIFT_PPM * 1e-6
    return float(np.clip(np.median(slopes), -limit, limit)) if slopes else 0.0


def _off(rows: Sequence[_Window], slope: float) -> float:
    """How far *rows* are from the best line of *slope* through them, all together."""
    starts = [row.start(slope) for row in rows]
    middle = float(np.median(starts))
    return math.fsum(abs(start - middle) for start in starts)


def _jump_in(part: Sequence[_Window], slope: float) -> int | None:
    """Where *part* splits if one small jump explains it better than a drift of *slope*."""
    apart = {k: _off(part[:k], 0.0) + _off(part[k:], 0.0) for k in range(1, len(part))}
    k = min(apart, key=lambda k: apart[k], default=None)
    return k if k is not None and apart[k] < _off(part, slope) else None


def _fit(
    rows: Sequence[_Window], least_step: float = _STEP_SEC, *, same_microphone: bool = False
) -> _Line:
    """Split *rows* where the offset jumps, and leave out those that agree with no other."""
    runs: list[list[_Window]] = []
    for row in rows:
        if runs and _agree(runs[-1][-1], row, least_step):
            runs[-1].append(row)
        else:
            runs.append([row])
    slope = _slope(runs)

    def differ(a: _Window, b: _Window) -> bool:
        change = b.offset_sec - a.offset_sec - slope * (b.at_sec - a.at_sec)
        return abs(change) > least_step

    parts: list[list[_Window]] = []
    for k, row in enumerate(rows):
        if parts and not differ(parts[-1][-1], row):
            parts[-1].append(row)
        elif any(not differ(row, other) for other in rows[k + 1 : k + 3]):
            parts.append([row])
    if not parts:
        parts = [list(rows)]
    if any(len(part) > 2 for part in parts):
        slope = _slope(parts)
    if abs(slope) > _MAX_USUAL_DRIFT:
        longest = max(range(len(parts)), key=lambda k: len(parts[k]))
        part = parts[longest]
        if (at := _jump_in(part, slope)) is not None:
            parts[longest : longest + 1] = [part[:at], part[at:]]
            slope = 0.0
        elif (
            same_microphone and abs(slope) * (rows[-1].at_sec - rows[0].at_sec) <= 2 * _FOLLOWED_SEC
        ):
            # Sound that a busy computer stamps late for a few seconds, not a clock.
            slope = 0.0
    offsets = [float(np.median([row.start(slope) for row in part])) for part in parts]
    return _Line(slope, parts, offsets)


def _fit_same(rows: Sequence[_Window]) -> _Line:
    """The same for two recordings of one microphone, which show far smaller jumps."""
    least_step = _SAME_STEP_SEC
    while (
        len((line := _fit(rows, least_step, same_microphone=True)).parts) > _SAME_MAX_STEPS
        and least_step < _STEP_SEC
    ):
        least_step *= 2.0
    return line


def _place_step(
    lead: Sound, camera: Sound, between: tuple[float, float], offsets: tuple[float, float]
) -> float:
    """When the camera's offset changes from the first of *offsets* to the second."""
    low, high = between
    size = _PLACE_WINDOW_SEC
    reach = round(2 * _FINE_AGREE_SEC * FINE_RATE)

    def fit(middle: float, heard: FloatArray, offset: float) -> float:
        at = middle - size / 2.0 + offset - _FINE_AGREE_SEC
        near = lead.read(at, size + 2 * _FINE_AGREE_SEC, FINE_RATE)
        return float(np.max(fit_at_each_place(near, heard, reach)))

    while high - low > size:
        for share in (0.5, 0.35, 0.65, 0.2, 0.8):
            middle = low + share * (high - low)
            heard = camera.read(middle - size / 2.0, size, FINE_RATE)
            before, after = (fit(middle, heard, offset) for offset in offsets)
            if before > _PLACE_CLEAR * after:
                low = middle
                break
            if after > _PLACE_CLEAR * before:
                high = middle
                break
        else:
            break  # nobody speaks here
    return (low + high) / 2.0


class _Fit(NamedTuple):
    clear: float
    offset_sec: float
    lead_rms: float


def _best_fits(
    lead: Sound,
    middles: Sequence[float],
    heard: Sequence[FloatArray],
    spans: Sequence[tuple[float, float]],
    check: Callable[[], None],
) -> list[_Fit]:
    pad, size = _FINE_RADIUS_SEC, _PLACE_WINDOW_SEC
    best = [_Fit(0.0, 0.0, 0.0)] * len(middles)
    for low, high in spans:
        check()
        near = lead.read(
            middles[0] - size / 2.0 + low - pad,
            middles[-1] - middles[0] + size + high - low + 2 * pad,
            FINE_RATE,
        )
        reach = round((high - low + 2 * pad) * FINE_RATE)
        for k, middle in enumerate(middles):
            begin = round((middle - middles[0]) * FINE_RATE)
            piece = near[begin : begin + reach + heard[k].size]
            lag, clear = _lag(piece, heard[k], reach)
            if clear > best[k].clear:
                best[k] = _Fit(clear, low - pad + lag / FINE_RATE, _rms(piece))
    return best


def _around_step(
    lead: Sound,
    camera: Sound,
    at_sec: float,
    offsets: tuple[float, float],
    loud: float,
    check: Callable[[], None],
) -> tuple[list[_Window], bool]:
    size = _PLACE_WINDOW_SEC
    low, high = sorted(offsets)
    middles = [at_sec + k * size / 4.0 for k in range(-6, 7)]
    heard = [camera.read(middle - size / 2.0, size, FINE_RATE) for middle in middles]
    sides = _best_fits(lead, middles, heard, [(low, low), (high, high)], check)
    sides_explain_all = all(
        _rms(sound) <= loud
        or (
            fit.clear >= _FINE_MIN_Z
            and min(abs(fit.offset_sec - low), abs(fit.offset_sec - high)) <= _STEP_SEC
        )
        for sound, fit in zip(heard, sides, strict=True)
    )
    if sides_explain_all:
        return [], False
    pieces = max(1, math.ceil((high - low) / _MAX_LEAD_READ_SEC))
    edges = map(float, np.linspace(low, high, pieces + 1))
    best = _best_fits(lead, middles, heard, list(itertools.pairwise(edges)), check)
    between: list[_Window] = []
    unexplained = longest = 0
    for middle, sound, (clear, offset, lead_rms) in zip(middles, heard, best, strict=True):
        explained = clear >= _FINE_MIN_Z and low - _STEP_SEC <= offset <= high + _STEP_SEC
        if explained and low + _STEP_SEC < offset < high - _STEP_SEC:
            between.append(_Window(middle, offset, True, lead_rms, _rms(sound), size))
        unexplained = 0 if explained or _rms(sound) <= loud else unexplained + 1
        longest = max(longest, unexplained)
    agreeing = (
        [b for b in between if abs(a.offset_sec - b.offset_sec) <= _FINE_AGREE_SEC] for a in between
    )
    part = max(agreeing, key=len, default=[])
    if len(part) > 1:
        return part, False
    return [], longest > _MAX_WINDOWS_ACROSS_JUMP


def _steps(
    lead: Sound, camera: Sound, line: _Line, check: Callable[[], None]
) -> tuple[tuple[SyncStep, ...], bool]:
    parts, offsets = list(line.parts), list(line.offsets)
    steps: list[SyncStep] = []
    placed = True
    while len(steps) + 1 < len(parts):
        check()
        k = len(steps)
        low, high = parts[k][-1], parts[k + 1][0]
        between = (low.at_sec - low.length_sec / 2.0, high.at_sec + high.length_sec / 2.0)
        ends = (low.offset_sec, high.offset_sec)
        change = offsets[k + 1] - offsets[k]
        if abs(change) <= 2 * _FINE_AGREE_SEC:
            # Too small to tell the two sides apart closer than their windows do.
            steps.append(SyncStep((low.at_sec + high.at_sec) / 2.0, change))
            continue
        at_sec = _place_step(lead, camera, between, ends)
        loud = _LOUD_SHARE * min(low.camera_rms, high.camera_rms)
        part, unexplained = _around_step(lead, camera, at_sec, ends, loud, check)
        if part:
            parts.insert(k + 1, part)
            offsets.insert(k + 1, float(np.median([row.start(line.slope) for row in part])))
        else:
            # A change this small leaves the picture in step wherever it is put.
            placed = placed and (not unexplained or abs(change) <= _STEP_SEC)
            steps.append(SyncStep(at_sec, change))
    return tuple(steps), placed


def _followed(steps: Sequence[SyncStep]) -> tuple[SyncStep, ...]:
    """The jumps after which the picture would be off by more than nobody sees.

    A busy computer moves the sound by a few milliseconds and back all the time.
    """
    followed: list[SyncStep] = []
    due = 0.0
    for step in steps:
        due += step.delta_sec
        if abs(due) > _FOLLOWED_SEC:
            followed.append(SyncStep(step.at_sec, due))
            due = 0.0
    return tuple(followed)


def _quiet(kept: Sequence[_Window]) -> tuple[float, float]:
    """What counts as silence in the recording and in the camera, next to those that matched."""
    lead = _LOUD_SHARE * float(np.median([row.lead_rms for row in kept]))
    camera = _LOUD_SHARE * float(np.median([row.camera_rms for row in kept]))
    return lead, camera


def _loud(windows: Sequence[_Window], kept: Sequence[_Window]) -> int:
    """How many windows have sound on both sides, as those that matched do."""
    if not kept:
        return len(windows)
    lead, camera = _quiet(kept)
    return sum(row.lead_rms > lead and row.camera_rms > camera for row in windows)


def _speaking(windows: Sequence[_Window], kept: Sequence[_Window]) -> list[_Window]:
    """Those that matched, and those with sound on either side."""
    lead, camera = _quiet(kept)
    return [row for row in windows if row in kept or row.lead_rms > lead or row.camera_rms > camera]


def sync_from_sound(
    lead: Sound,
    camera: Sound,
    *,
    media_id: str,
    lead_source_id: str,
    lip_offset_ms: float = 0.0,
    same_microphone: bool = False,
    offsets: tuple[float, float] = _ANYWHERE,
    on_progress: Callable[[float], None] = lambda _share: None,
) -> CameraSyncMeasurement:
    """Measure *camera* against *lead*. ``on_progress`` gets 0 to 1 and may raise to stop.

    With *same_microphone* both are quiet at the same moments, so a window that is silent on
    both sides says nothing, and jumps of a few milliseconds are found too. A camera's own
    microphone always hears something of the room. *offsets* is the least and the most that the
    place can be, where something else tells about where it is. Sounds that come back, like a
    ring tone, would else be found at another place.
    """

    def result(
        offset: float,
        confidence: float,
        detail: str,
        drift: float = 0.0,
        steps: tuple[SyncStep, ...] = (),
    ) -> CameraSyncMeasurement:
        on_progress(1.0)
        return sound_measurement(
            media_id, lead_source_id, lip_offset_ms, offset, confidence, detail, drift, steps
        )

    done = 0.0

    def check(share: float = 0.0) -> None:
        nonlocal done
        done = max(done, share)
        on_progress(done)

    sizes = [_SEARCH_WINDOW_SEC]
    if same_microphone and camera.duration_sec < 3 * _SEARCH_WINDOW_SEC:
        # Its place is about known, so short stretches tell more than one long one.
        sizes.insert(0, max(2 * _MIN_WINDOW_SEC, camera.duration_sec / 3.0))
    search = itertools.chain.from_iterable(
        _search(
            lead,
            camera,
            lambda share: check(share * 0.6),
            camera_span=(0.0, camera.duration_sec),
            lead_span=(0.0, lead.duration_sec),
            window_sec=size,
            to_ends=same_microphone,
            offsets=offsets,
        )
        for size in sizes
    )
    anchor = next((hit for found in search if (hit := _agreed(found)) is not None), None)
    if anchor is None:
        return result(0.0, 0.0, "The camera's sound was not found in the recording.")
    matched = 0

    def one_more() -> None:
        nonlocal matched
        matched += 1
        check(0.6 + 0.35 * min(1.0, matched / max(_FINE_WINDOWS, len(grid))))

    if same_microphone:
        window = min(_SAME_WINDOW_SEC, camera.duration_sec)
        grid = _grid(lead, camera, anchor, window, window / 2.0, _SAME_WINDOWS)
    else:
        window = min(_FINE_WINDOW_SEC, camera.duration_sec)
        grid = _grid(lead, camera, anchor, window, window * 0.8, _FINE_WINDOWS)
    matcher = _Matcher(lead, camera, window, one_more, _MAX_JUMP_SEARCHES)
    placed = matcher.place(grid, anchor)
    rows = [row for row in placed if row.found]
    if not rows:
        return result(anchor.offset_sec, 0.0, "The two sounds match in too few places.")
    line = _fit_same(rows) if same_microphone else _fit(rows)
    kept = [
        row
        for part, start in zip(line.parts, line.offsets, strict=True)
        for row in part
        if abs(row.start(line.slope) - start) <= _FINE_AGREE_SEC
    ]
    steps, placed_all = _steps(lead, camera, line, check)
    offset = line.offsets[0]
    # Those that were added to find a jump don't count.
    windows = [row for row in placed if row.at_sec in set(grid)]
    kept = [row for row in kept if row.at_sec in set(grid)]
    if same_microphone and kept:
        windows = _speaking(windows, kept)
    # How many times more windows agree than would by chance.
    chance = _FINE_AGREE_SEC / _FINE_RADIUS_SEC
    confidence = min(_MAX_CONFIDENCE, len(kept) / (chance * len(windows)))
    if (
        matcher.gave_up
        or not placed_all
        or len(kept) < max(min(3, len(windows)), _MIN_LOUD_SHARE * _loud(windows, kept))
    ):
        confidence = 0.0
    detail = f"{len(kept)} of {len(windows)} windows agree ({offset:+.4f} s)."
    return result(offset, confidence, detail, line.slope * 1e6, _followed(steps))
