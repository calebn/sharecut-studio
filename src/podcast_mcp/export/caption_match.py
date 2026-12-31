"""Whether the cues of an SRT or VTT file are still the words of an episode, at any cue limits."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from podcast_mcp.util.word_spacing import spaced

_CAPTION_TIMING = re.compile(
    r"^(?:\d+:)?\d{2}:\d{2}[,.]\d{3} --> (?:\d+:)?\d{2}:\d{2}[,.]\d{3}(?=\s|$)"
)


class CueWord(Protocol):
    """What a caption word must show for its text and end to be matched."""

    @property
    def text(self) -> str: ...

    @property
    def start(self) -> float: ...

    @property
    def end(self) -> float: ...


@dataclass(frozen=True)
class FileCue:
    """One cue read back from an SRT or VTT body, times in whole milliseconds."""

    start_ms: int
    end_ms: int
    text: str


def stamp_ms(stamp: str) -> int:
    """``hh:mm:ss,mmm`` or ``[hh:]mm:ss.mmm`` to whole milliseconds."""
    clock, _, ms = stamp.replace(",", ".").partition(".")
    seconds = 0
    for part in clock.split(":"):
        seconds = seconds * 60 + int(part)
    return seconds * 1000 + int(ms)


def time_ms(sec: float) -> int:
    """A word time as the whole milliseconds its cue stamp (``hh:mm:ss,mmm``) would carry."""
    minutes = int(sec // 3600) * 60 + int((sec % 3600) // 60)
    return (minutes * 60 + int(sec % 60)) * 1000 + int((sec % 1) * 1000)


def parse_captions(text: str) -> list[FileCue]:
    """The cues of an SRT or VTT body, in file order."""
    cues: list[FileCue] = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n")):
        lines = block.strip("\n").split("\n")
        for i, line in enumerate(lines):
            if _CAPTION_TIMING.match(line):
                start, rest = line.split(" --> ", 1)
                cues.append(
                    FileCue(
                        start_ms=stamp_ms(start),
                        end_ms=stamp_ms(rest.split()[0]),
                        text=spaced([" ".join(ln.split()) for ln in lines[i + 1 :] if ln.strip()]),
                    )
                )
                break
    return cues


def cue_slice_end(
    words: Sequence[CueWord], used: Sequence[bool], first: int, cue: FileCue
) -> int | None:
    """Where ``cue`` ends if it is ``words[first:end]``: the same words in order, whole
    words only, none already claimed by another cue, and the last word ending inside it.

    The words read so far are always a prefix of the cue, so a cursor into the cue stands
    for them. Words of a language without spaces are joined as ``spaced`` joins them.
    """
    target, i, pos, plain = cue.text, first, 0, True
    while pos < len(target):
        if i >= len(words) or used[i]:
            return None
        word = words[i].text
        if plain and word.isascii():
            joint = " " if pos else ""
            if not (target.startswith(joint, pos) and target.startswith(word, pos + len(joint))):
                return None
            pos += len(joint) + len(word)
        else:
            plain = False
            joined = spaced([target[:pos], word]) if pos else word
            if not target.startswith(joined):
                return None
            pos = len(joined)
        i += 1
    return i if time_ms(words[i - 1].end) <= cue.end_ms else None


def _claim_slices(
    cues: list[FileCue],
    starts: dict[int, list[tuple[str, int]]],
    streams: Mapping[str, Sequence[CueWord]],
    used: dict[str, list[bool]],
) -> bool:
    """Give every cue its own word slice, in file order.

    Two tracks (or one, with retimed words) can start the same word in one millisecond
    (crosstalk, bleed), so the first slice that fits a cue may be the one a later cue
    needs. When a cue finds none, earlier picks are undone and their next candidates
    tried, within a bounded number of attempts; past it the file reads as stale.
    """
    candidates = [starts.get(cue.start_ms, []) for cue in cues]
    if any(not options for options in candidates):
        return False
    tries = 1000 + 4 * len(cues)
    picks: list[tuple[int, str, int, int]] = []  # (candidate index, track, first, end)
    i, next_option = 0, 0
    while i < len(cues):
        for option in range(next_option, len(candidates[i])):
            tries -= 1
            if tries < 0:
                return False
            track_id, first = candidates[i][option]
            end = cue_slice_end(streams[track_id], used[track_id], first, cues[i])
            if end is not None:
                used[track_id][first:end] = [True] * (end - first)
                picks.append((option, track_id, first, end))
                i, next_option = i + 1, 0
                break
        else:
            if not picks:
                return False
            option, track_id, first, end = picks.pop()
            used[track_id][first:end] = [False] * (end - first)
            i, next_option = i - 1, option + 1
    return True


def cues_hold_every_word(cues: list[FileCue], streams: Mapping[str, Sequence[CueWord]]) -> bool:
    """Whether the ``cues`` together hold each word of ``streams`` once, each cue on one track."""
    if any(not cue.text for cue in cues):
        return False
    used = {track_id: [False] * len(words) for track_id, words in streams.items()}
    starts: dict[int, list[tuple[str, int]]] = {}
    for track_id, words in streams.items():
        for i, word in enumerate(words):
            starts.setdefault(time_ms(word.start), []).append((track_id, i))
    return _claim_slices(cues, starts, streams, used) and all(all(flags) for flags in used.values())
