"""How much later a copy of a recording has the same sound than the recording (#6041).

A cleaned, louder or converted copy says the same at the same distance from its start to its end.
A few stretches spread over it are looked for in the recording. Another sound, a copy with a part
taken out, or music that comes back anywhere says nothing, and no distance is given.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from podcast_mcp.engines.video_sound_sync import FINE_RATE, Sound, fit_at_each_place
from podcast_mcp.engines.video_sync import FloatArray

#: A copy that was cut at its start and is as long as before was filled up elsewhere. Further apart
#: isn't found. It also has to reach past the bars of music that comes back. With the window it
#: just fits a transform of 2**20 samples.
_REACH_SEC = 22.0
_WINDOW_SEC = 10.0
_MIN_WINDOW_SEC = 2.0
#: One stretch is looked for in each of this many parts, three of them at the start, in the middle
#: and at the end, with more tries in one where nobody speaks.
_PARTS = 9
_TRIES = 4
#: How far the distances may be from their middle one. A picture is seen to be off much later.
_AGREE_SEC = 0.005
#: A distance below this is what the measurement leaves.
_NONE_SEC = 0.001
_MIN_Z = 10.0
#: How much clearer the best place has to be than any other.
_CLEAR = 2.0
#: A stretch that isn't found clearly has to fit at least this well where the others put it.
_SEEN_Z = 7.0
_NEAR_SEC = 0.25
#: What counts as quiet, as a share of the usual loudness.
_QUIET = 0.2
#: Below this share of the loudest stretch there is nothing, as where a copy was gated.
_NOTHING = 1e-3


@dataclass(frozen=True)
class _Stretch:
    start_sec: float
    later_sec: float
    heard_rms: float
    lead_rms: float


def _rms(sound: FloatArray) -> float:
    return float(np.std(sound))


def _found(old: Sound, start: float, heard: FloatArray) -> _Stretch | None:
    """Where the recording has *heard*, which the copy has from *start*. None where that isn't
    clear, as in music that comes back."""
    size = heard.size / FINE_RATE
    near = old.read(start - _REACH_SEC, size + 2 * _REACH_SEC, FINE_RATE)
    if np.ptp(near) == 0:
        return None
    fits = fit_at_each_place(near, heard, round(2 * _REACH_SEC * FINE_RATE))
    at = int(np.argmax(fits))
    best = float(fits[at])
    usual = float(np.sqrt(np.mean(fits**2)))
    lobe = round(2 * _AGREE_SEC * FINE_RATE)
    fits[max(0, at - lobe) : at + lobe + 1] = 0.0
    if best < _MIN_Z * usual or best < _CLEAR * float(np.max(fits)):
        return None
    lead_rms = _rms(near[at : at + heard.size])
    return _Stretch(start, _REACH_SEC - at / FINE_RATE, _rms(heard), lead_rms)


def _contradicts(old: Sound, start: float, heard: FloatArray, later: float, quiet: float) -> bool:
    """Whether the recording has another sound than *heard* where *later* puts it. Below *quiet*
    it has none, as where a copy was gated."""
    size = heard.size / FINE_RATE
    near = old.read(start - later - _NEAR_SEC, size + 2 * _NEAR_SEC, FINE_RATE)
    if _rms(near) <= quiet:
        return False
    fits = fit_at_each_place(near, heard, round(2 * _NEAR_SEC * FINE_RATE))
    middle, room = round(_NEAR_SEC * FINE_RATE), round(_AGREE_SEC * FINE_RATE)
    here = float(np.max(fits[middle - room : middle + room + 1]))
    return here < _SEEN_Z * float(np.sqrt(np.mean(fits**2)))


def copy_distance(old: Sound, new: Sound, check: Callable[[], None] = lambda: None) -> float | None:
    """How many seconds later *new* has the sound of *old*, below 0 for a start that was cut off.

    None where that isn't sure. *check* may raise to stop.
    """
    length = min(old.duration_sec, new.duration_sec)
    if length < 3 * _MIN_WINDOW_SEC:
        return None
    window = min(_WINDOW_SEC, max(_MIN_WINDOW_SEC, length / _PARTS))
    room = (length - window) / (_PARTS - 1)
    found: dict[int, _Stretch] = {}
    unclear: list[tuple[float, FloatArray]] = []
    for part in range(_PARTS):
        for tried in range(_TRIES):
            check()
            # The two ends come first, then what is further in.
            aside = room * tried / _TRIES
            start = part * room + (aside if part < _PARTS // 2 else -aside)
            heard = new.read(start, window, FINE_RATE)
            if np.ptp(heard) == 0:
                continue
            stretch = _found(old, start, heard)
            if stretch is not None:
                found[part] = stretch
                break
            unclear.append((start, heard))
    if {part * 3 // _PARTS for part in found} != {0, 1, 2}:
        return None
    clear = found.values()
    later = float(np.median([s.later_sec for s in clear]))
    if any(abs(s.later_sec - later) > _AGREE_SEC for s in clear):
        return None
    quiet = _QUIET * float(np.median([s.heard_rms for s in clear]))
    lead_quiet = _QUIET * float(np.median([s.lead_rms for s in clear]))
    if len(unclear) > len(found):
        # Where only loud jingles are the same, the talk between them isn't quiet.
        usual = float(np.median([_rms(heard) for _, heard in unclear])) / 2.0
        if _NOTHING * max(s.heard_rms for s in clear) < usual < quiet:
            quiet, lead_quiet = usual, lead_quiet * usual / quiet
    for start, heard in unclear:
        check()
        if _rms(heard) > quiet and _contradicts(old, start, heard, later, lead_quiet):
            return None
    return 0.0 if abs(later) < _NONE_SEC else later


__all__ = ["copy_distance"]
