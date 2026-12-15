from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.transcript_search import derive_combined_transcript
from podcast_mcp.engines.session_timeline import SessionTimeline, clip_plays_lane
from podcast_mcp.engines.utterance_runs import transcript_word_runs
from podcast_mcp.export.readable_transcript import ReadableEntry, readable_turns
from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.timebase import SourceSec

# Common caption guidance: at most ~2 lines of ~42 characters, at most ~7s on screen.
DEFAULT_CAPTION_MAX_DURATION_SEC = 7.0
DEFAULT_CAPTION_MAX_CHARS_PER_LINE = 42
DEFAULT_CAPTION_MAX_LINES = 2
# Minimum on-screen time (#790): a cue under this is merged into a same-track neighbour
# (see DEFAULT_CAPTION_MERGE_MAX_GAP_SEC), else held to this duration.
DEFAULT_CAPTION_MIN_DURATION_SEC = 1.0
# Largest gap to a same-track neighbour a sub-minimum cue may still merge across.
DEFAULT_CAPTION_MERGE_MAX_GAP_SEC = 1.5

_SENTENCE_END_PUNCT = (".", "!", "?", "…")
_PHRASE_END_PUNCT = (",", ";", ":")


@dataclass(frozen=True)
class CaptionLimits:
    """Cue-splitting limits for SRT/VTT export (defaults follow common caption guidance)."""

    max_duration_sec: float = DEFAULT_CAPTION_MAX_DURATION_SEC
    max_chars_per_line: int = DEFAULT_CAPTION_MAX_CHARS_PER_LINE
    max_lines: int = DEFAULT_CAPTION_MAX_LINES
    min_duration_sec: float = DEFAULT_CAPTION_MIN_DURATION_SEC
    merge_max_gap_sec: float = DEFAULT_CAPTION_MERGE_MAX_GAP_SEC

    def __post_init__(self) -> None:
        if self.max_lines < 1:
            raise ValueError(f"export.captions.max_lines must be >= 1, got {self.max_lines}")
        if self.max_duration_sec <= 0:
            raise ValueError(
                f"export.captions.max_duration_sec must be > 0, got {self.max_duration_sec}"
            )
        if self.min_duration_sec <= 0:
            raise ValueError(
                f"export.captions.min_duration_sec must be > 0, got {self.min_duration_sec}"
            )
        if self.min_duration_sec > self.max_duration_sec:
            raise ValueError(
                "export.captions.min_duration_sec must be <= max_duration_sec, got "
                f"{self.min_duration_sec} > {self.max_duration_sec}"
            )
        if self.merge_max_gap_sec < 0:
            raise ValueError(
                f"export.captions.merge_max_gap_sec must be >= 0, got {self.merge_max_gap_sec}"
            )


def resolve_caption_limits(export_cfg: Mapping[str, Any]) -> CaptionLimits:
    """Caption limits from pipeline export config's ``captions`` block, else defaults.

    Raises ``ValueError`` (a domain error, not a CLI usage error: this reads config, not
    flags) when a configured limit fails ``CaptionLimits``'s own invariants.
    """
    raw = export_cfg.get("captions") or {}
    return CaptionLimits(
        max_duration_sec=float(raw.get("max_duration_sec", DEFAULT_CAPTION_MAX_DURATION_SEC)),
        max_chars_per_line=int(raw.get("max_chars_per_line", DEFAULT_CAPTION_MAX_CHARS_PER_LINE)),
        max_lines=int(raw.get("max_lines", DEFAULT_CAPTION_MAX_LINES)),
        min_duration_sec=float(raw.get("min_duration_sec", DEFAULT_CAPTION_MIN_DURATION_SEC)),
        merge_max_gap_sec=float(raw.get("merge_max_gap_sec", DEFAULT_CAPTION_MERGE_MAX_GAP_SEC)),
    )


@dataclass(frozen=True)
class TimelineUtterance:
    """A combined utterance projected onto the session/deliverable clock."""

    speaker: str
    text: str
    start: float
    end: float


TimeWindow = tuple[float, float]
"""A Part's ``[start, end)`` on the timeline clock, in seconds."""


def timeline_utterances(
    project: EpisodeProject, defaults: EffectiveConfig, window: TimeWindow | None = None
) -> list[TimelineUtterance]:
    """Combined utterances mapped from source to timeline, sorted, gaps dropped.

    Exports ship alongside the mastered (timeline-clock) audio, but utterance
    times are stored in source coordinates. Each is projected through
    ``SessionTimeline``; utterances entirely inside removed material are omitted.

    With a ``window`` the utterances are rebuilt from the words inside it and shifted so the
    window starts at 0 (see ``window_words``).
    """
    if window is not None:
        return _windowed_utterances(project, window)
    combined = derive_combined_transcript(project, defaults=defaults)
    st = SessionTimeline(project)
    out: list[TimelineUtterance] = []
    for u in combined.utterances:
        lane_clips = [clip for clip in project.clips if clip_plays_lane(project, clip, u.track_id)]
        source_ids = project.equivalent_source_ids(u.track_id, u.source_id)
        if not lane_clips and None in source_ids:
            spans = st.map_source_span(u.track_id, SourceSec(u.start), SourceSec(u.end))
        else:
            spans = st.map_placements_source_span(
                u.track_id, source_ids, SourceSec(u.start), SourceSec(u.end)
            )
        if not spans:
            continue
        out.append(
            TimelineUtterance(
                speaker=u.speaker,
                text=u.text,
                start=float(spans[0][0]),
                end=float(spans[-1][1]),
            )
        )
    out.sort(key=lambda u: u.start)
    return out


def combined_transcript_markdown(
    project: EpisodeProject, defaults: EffectiveConfig, window: TimeWindow | None = None
) -> str:
    lines = [f"# {project.name}\n"]
    for u in timeline_utterances(project, defaults, window):
        lines.append(f"**{u.speaker}** [{format_clock(u.start)}]: {u.text}\n")
    return "\n".join(lines)


def format_clock(seconds: float) -> str:
    """Whole-second clock: ``m:ss``, or ``h:mm:ss`` from one hour (fractions truncate)."""
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def transcript_language(project: EpisodeProject) -> str:
    """The most common ``Transcript.language`` (first seen wins a tie); ``en`` with none."""
    langs = Counter(t.language for t in project.transcripts if t.language)
    return langs.most_common(1)[0][0] if langs else "en"


def render_reading_text(
    project: EpisodeProject, defaults: EffectiveConfig, window: TimeWindow | None = None
) -> str:
    """Plain reading text of the edited episode: what the preview, Copy and ``.txt`` share.

    A ``Title`` line, ``Language: xx``, then one ``Speaker  m:ss`` block per turn.
    """
    lines = [project.name, f"Language: {transcript_language(project)}", ""]
    for u in timeline_utterances(project, defaults, window):
        lines.extend([f"{u.speaker}  {format_clock(u.start)}", u.text, ""])
    return "\n".join(lines)


READABLE_TRANSCRIPT_FORMAT = "readable.txt"
TRANSCRIPT_FORMATS: tuple[str, ...] = ("txt", "md", "readable.txt", "srt", "vtt")
TRANSCRIPT_MIME = {
    "txt": "text/plain",
    "md": "text/markdown",
    "srt": "application/x-subrip",
    "vtt": "text/vtt",
    READABLE_TRANSCRIPT_FORMAT: "text/plain",
}


class ReadableTranscriptTimingError(CodedError, ValueError):
    """Combined transcript timing cannot safely resolve a partial cut."""

    code = "readable_timing_unavailable"

    def __init__(self) -> None:
        super().__init__(
            "Readable export needs word timings to resolve a partial cut in combined transcript text."
        )


class ReadableTranscriptEmptyError(CodedError, ValueError):
    """No readable transcript text remains after suppression and cuts."""

    code = "transcript_empty"


def _readable_placements(
    project: EpisodeProject, track_id: str, source_id: str | None
) -> Iterator[tuple[Clip | None, SessionTimeline]]:
    lane_clips = [clip for clip in project.clips if clip_plays_lane(project, clip, track_id)]
    source_ids = project.equivalent_source_ids(track_id, source_id)
    if not lane_clips and None in source_ids:
        yield None, SessionTimeline(project)
    for clip in lane_clips:
        if clip.source_id in source_ids:
            occurrence = project.model_copy(
                update={"timeline": project.timeline.model_copy(update={"clips": [clip]})}
            )
            yield clip, SessionTimeline(occurrence)


def _inserted_gap_starts(clip: Clip | None) -> list[float]:
    if clip is None:
        return []
    pieces = clip.virtual_pieces()
    return [
        start
        for (a, b, previous_start), (_, _, start) in pairwise(pieces)
        if start > previous_start + b - a + (b - a) * (clip.time_scale - 1.0) + 1e-6
    ]


def readable_transcript_entries(project: EpisodeProject) -> tuple[ReadableEntry, ...]:
    """Keep source-run order within each actual placement, splitting inserted gaps.

    Map each clip independently so partial reuses retain their identity. Multiple
    virtual pieces of one word belong to its first surviving entry, not replays.
    """
    entries: list[ReadableEntry] = []
    if project.transcripts:
        for run in transcript_word_runs(project):
            word_bounds = [(word.start, word.end) for word in run.words]
            for clip, timeline in _readable_placements(project, run.track_id, run.source_id):
                mapped = (
                    timeline.map_word_spans(run.track_id, word_bounds)
                    if clip is None
                    else timeline.map_placements_word_spans(
                        run.track_id, {clip.source_id}, word_bounds
                    )
                )
                breaks = _inserted_gap_starts(clip)
                groups: dict[int, list[tuple[str, float]]] = {}
                for word, spans in zip(run.words, mapped, strict=True):
                    if spans:
                        start = float(spans[0][0])
                        groups.setdefault(bisect_right(breaks, start), []).append(
                            (word.text, start)
                        )
                entries.extend(
                    ReadableEntry(run.speaker, words[0][1], " ".join(text for text, _ in words))
                    for words in groups.values()
                )
    else:
        entries.extend(_combined_readable_entries(project))
    return tuple(entries)


def _combined_readable_entries(project: EpisodeProject) -> list[ReadableEntry]:
    entries: list[ReadableEntry] = []
    if project.combined_transcript:
        for utterance in project.combined_transcript.utterances:
            fragments: list[tuple[float, float, float]] = []
            for clip, timeline in _readable_placements(
                project, utterance.track_id, utterance.source_id
            ):
                bounds = SourceSec(utterance.start), SourceSec(utterance.end)
                spans = (
                    timeline.map_source_span(utterance.track_id, *bounds)
                    if clip is None
                    else timeline.map_placements_source_span(
                        utterance.track_id, {clip.source_id}, *bounds
                    )
                )
                if not spans:
                    continue
                source_start, source_end, scale = utterance.start, utterance.end, 1.0
                if clip is not None:
                    kept = [
                        (max(start, utterance.start), min(end, utterance.end))
                        for start, end, _ in clip.virtual_pieces()
                        if start < utterance.end and end > utterance.start
                    ]
                    source_start, source_end, scale = kept[0][0], kept[-1][1], clip.time_scale
                retained = sum(float(end - start) for start, end in spans)
                if retained + 1e-6 < (source_end - source_start) * scale:
                    raise ReadableTranscriptTimingError()
                fragments.append((source_start, source_end, float(spans[0][0])))
            cursor = utterance.start
            occurrence_start = 0.0
            for source_start, source_end, start in sorted(fragments, key=lambda item: item[2]):
                if abs(source_start - cursor) > 1e-6:
                    raise ReadableTranscriptTimingError()
                if cursor == utterance.start:
                    occurrence_start = start
                cursor = source_end
                if abs(cursor - utterance.end) <= 1e-6:
                    entries.append(
                        ReadableEntry(utterance.speaker, occurrence_start, utterance.text)
                    )
                    cursor = utterance.start
            if cursor != utterance.start:
                raise ReadableTranscriptTimingError()
    return entries


def render_readable_format(project: EpisodeProject) -> str:
    turns = readable_turns(readable_transcript_entries(project))
    if not turns:
        return ""
    lines = [project.name, ""]
    for turn in turns:
        lines.append(f"{turn.speaker}  {format_clock(turn.start)}")
        lines.append("\n\n".join(turn.paragraphs))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_transcript_formats(
    project: EpisodeProject,
    defaults: EffectiveConfig,
    formats: Sequence[str],
    limits: CaptionLimits | None = None,
    window: TimeWindow | None = None,
) -> dict[str, str]:
    """Render each selected transcript format from the edited timeline.

    The one place a transcript file's text is produced: audio Export and
    ``TranscriptService.export`` both call it. With a ``window`` (a Part's ``[start, end)``)
    every format covers only the words inside it, on a clock that starts at 0; the reading
    copy has no windowed form and is refused.
    """
    if window is not None and READABLE_TRANSCRIPT_FORMAT in formats:
        raise ValueError("The reading copy cannot be cut to a time range.")
    renderers = {
        "txt": lambda: render_reading_text(project, defaults, window),
        "md": lambda: combined_transcript_markdown(project, defaults, window),
        "srt": lambda: utterances_to_srt(project, limits=limits, window=window),
        "vtt": lambda: utterances_to_vtt(project, limits=limits, window=window),
        READABLE_TRANSCRIPT_FORMAT: lambda: render_readable_format(project),
    }
    return {fmt: renderers[fmt]() for fmt in formats}


def first_cue_sample(project: EpisodeProject, limits: CaptionLimits | None = None) -> str | None:
    """The first SRT cue on one line (``1 00:00:03,000 --> 00:00:06,200 text``), or ``None``."""
    cues = _timeline_cues(project, limits or CaptionLimits())
    if not cues:
        return None
    c = cues[0]
    text = " ".join(c.text.split())
    return f"1 {_format_srt_time(c.start)} --> {_format_srt_time(c.end)} {text}"


def _format_srt_time(sec: float) -> str:
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    ms = int((sec % 1) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


@dataclass(frozen=True)
class _CueWord:
    """One caption word, mapped onto the session/deliverable clock."""

    text: str
    start: float
    end: float


@dataclass(frozen=True)
class _Cue:
    text: str
    start: float
    end: float
    track_id: str
    words: tuple[_CueWord, ...]


def window_words(words: Sequence[_CueWord], window: TimeWindow) -> list[_CueWord]:
    """The words whose midpoint is in ``[start, end)``, shifted by ``-start`` and clamped to ``[0, end - start]``.

    A word that straddles an edge belongs to the side holding most of it, so no word is in two
    adjacent Parts and none is lost between them.
    """
    start, end = window
    length = end - start
    return [
        _CueWord(
            text=w.text,
            start=min(max(w.start - start, 0.0), length),
            end=min(max(w.end - start, 0.0), length),
        )
        for w in words
        if start <= (w.start + w.end) / 2 < end
    ]


def _windowed_utterances(project: EpisodeProject, window: TimeWindow) -> list[TimelineUtterance]:
    out = [
        TimelineUtterance(
            speaker=speaker,
            text=" ".join(w.text for w in words),
            start=words[0].start,
            end=words[-1].end,
        )
        for speaker, _, run in _timeline_runs(project)
        if (words := window_words(run, window))
    ]
    out.sort(key=lambda u: u.start)
    return out


def _timeline_word_runs(
    project: EpisodeProject, window: TimeWindow | None = None
) -> list[tuple[str, list[_CueWord]]]:
    """Per-utterance-run ``(track_id, words)`` pairs, sorted, fully-cut words dropped.

    With a ``window`` each run keeps only the words inside it (``window_words``).
    """
    runs = [(track_id, words) for _, track_id, words in _timeline_runs(project)]
    if window is None:
        return runs
    windowed = [(track_id, window_words(words, window)) for track_id, words in runs]
    return [(track_id, words) for track_id, words in windowed if words]


def _timeline_runs(project: EpisodeProject) -> list[tuple[str, str, list[_CueWord]]]:
    """Per-utterance-run ``(speaker, track_id, words)`` triples, sorted, fully-cut words dropped.

    Same clock mapping and drop-if-cut policy as ``timeline_utterances``, but keeps
    per-word timing (from ``transcript_word_runs``, the shared kept-word grouping
    behind ``merge_transcripts``) so a cue can be split inside a run instead of only
    inside a whole utterance.
    """
    st = SessionTimeline(project)
    out: list[tuple[float, str, str, list[_CueWord]]] = []
    for run in transcript_word_runs(project):
        lane_clips = [
            clip for clip in project.clips if clip_plays_lane(project, clip, run.track_id)
        ]
        source_ids = project.equivalent_source_ids(run.track_id, run.source_id)
        word_bounds = [(w.start, w.end) for w in run.words]
        if not lane_clips and None in source_ids:
            mapped = st.map_word_spans(run.track_id, word_bounds)
        else:
            mapped = st.map_placements_word_spans(run.track_id, source_ids, word_bounds)
        # Whitespace inside a word (a blank line would end the cue early) collapses to one
        # space, and a word with no text gets no cue of its own (#2736).
        words = [
            _CueWord(
                text=" ".join(w.text.split()), start=float(spans[0][0]), end=float(spans[-1][1])
            )
            for w, spans in zip(run.words, mapped, strict=True)
            if spans and w.text.split()
        ]
        if words:
            out.append((words[0].start, run.speaker, run.track_id, words))
    out.sort(key=lambda item: item[0])
    return [(speaker, track_id, words) for _, speaker, track_id, words in out]


def _wrap_cue_lines(texts: list[str], limits: CaptionLimits) -> list[str] | None:
    """Greedy word-wrap; ``None`` if it needs more than ``max_lines`` or overflows a line.

    Never splits inside a word: a single word longer than ``max_chars_per_line``
    still gets its own (overlong) line, which is what makes the result invalid here.
    """
    lines: list[str] = []
    current = ""
    for text in texts:
        candidate = f"{current} {text}".strip()
        if current and len(candidate) > limits.max_chars_per_line:
            lines.append(current)
            current = text
        else:
            current = candidate
    if current:
        lines.append(current)
    if len(lines) > limits.max_lines or any(
        len(line) > limits.max_chars_per_line for line in lines
    ):
        return None
    return lines


def _cue_fits(candidate: list[_CueWord], limits: CaptionLimits) -> bool:
    """Whether ``candidate`` can be one cue. A lone word always fits (never split inside it)."""
    if len(candidate) == 1:
        return True
    if candidate[-1].end - candidate[0].start > limits.max_duration_sec:
        return False
    return _wrap_cue_lines([w.text for w in candidate], limits) is not None


def _render_cue(words: list[_CueWord], limits: CaptionLimits, track_id: str) -> _Cue:
    """Build a ``_Cue`` from a word chunk already known to fit (or the hard fallback)."""
    lines = _wrap_cue_lines([w.text for w in words], limits) or [" ".join(w.text for w in words)]
    return _Cue(
        text="\n".join(lines),
        start=words[0].start,
        end=words[-1].end,
        track_id=track_id,
        words=tuple(words),
    )


def _split_run_into_cues(
    words: list[_CueWord], limits: CaptionLimits, track_id: str = ""
) -> list[_Cue]:
    """Greedily fill each cue to the limits.

    A break at sentence/phrase punctuation (the latest one found before the limits
    force a stop) is used only when the rest of the run does not fit in one cue, and
    only when it leaves at least two words before the break: a break candidate of a
    single word (e.g. "Anyway," alone) is skipped so a phrase break never strands a
    one-word lead cue (#790). When everything remaining fits, it stays one cue even if
    it contains internal punctuation: `` "Yeah, totally." `` is one cue, not two.
    """
    cues: list[_Cue] = []
    i, total = 0, len(words)
    while i < total:
        last_good = i + 1
        sentence_break: int | None = None
        phrase_break: int | None = None
        j = i + 1
        truncated = False
        while j <= total:
            candidate = words[i:j]
            if not _cue_fits(candidate, limits):
                truncated = True
                break
            last_good = j
            if j < total and j - i >= 2:
                last_text = candidate[-1].text
                if last_text.endswith(_SENTENCE_END_PUNCT):
                    sentence_break = j
                elif last_text.endswith(_PHRASE_END_PUNCT):
                    phrase_break = j
            j += 1
        end = (sentence_break or phrase_break or last_good) if truncated else last_good
        cues.append(_render_cue(words[i:end], limits, track_id))
        i = end
    return cues


def _by_track(cues: list[_Cue]) -> list[list[_Cue]]:
    """Group cues by track, keeping each group's relative (start-sorted) order."""
    groups: dict[str, list[_Cue]] = {}
    for cue in cues:
        groups.setdefault(cue.track_id, []).append(cue)
    return list(groups.values())


def _gap_has_other_track_word(
    other_words: list[tuple[str, float, float]], track_id: str, gap_start: float, gap_end: float
) -> bool:
    """Whether a word on a different track overlaps ``[gap_start, gap_end)``.

    Checked at word granularity, not cue granularity: another track's cue can start
    before ``gap_start`` and still have a word land inside the gap (an interjection
    mid-utterance), which a cue-start-only check would miss (#816).
    """
    return any(
        tid != track_id and start < gap_end and end > gap_start for tid, start, end in other_words
    )


def _merge_short_cues(
    track_cues: list[_Cue], limits: CaptionLimits, other_words: list[tuple[str, float, float]]
) -> list[_Cue]:
    """Merge a cue under ``min_duration_sec`` into its nearest same-track neighbour
    (smaller gap first) when the gap is at most ``merge_max_gap_sec``, no other track
    has a word inside the gap being bridged (#816), and the merged cue still fits the
    limits. Repeats until no more merges apply."""
    cues = list(track_cues)
    changed = True
    while changed:
        changed = False
        for i, cue in enumerate(cues):
            if cue.end - cue.start >= limits.min_duration_sec:
                continue
            neighbours: list[tuple[float, int, int]] = []
            if i > 0:
                neighbours.append((cue.start - cues[i - 1].end, i - 1, i))
            if i + 1 < len(cues):
                neighbours.append((cues[i + 1].start - cue.end, i, i + 1))
            for gap, lo, hi in sorted(neighbours, key=lambda n: n[0]):
                if gap > limits.merge_max_gap_sec:
                    continue
                if _gap_has_other_track_word(
                    other_words, cue.track_id, cues[lo].end, cues[hi].start
                ):
                    continue
                merged_words = list(cues[lo].words) + list(cues[hi].words)
                if not _cue_fits(merged_words, limits):
                    continue
                cues[lo : hi + 1] = [_render_cue(merged_words, limits, cue.track_id)]
                changed = True
                break
            if changed:
                break
    return cues


def _extend_short_cues(
    track_cues: list[_Cue], limits: CaptionLimits, other_starts: list[tuple[str, float]]
) -> list[_Cue]:
    """Hold any cue still under ``min_duration_sec`` to that duration, never past the
    start of the next cue on the same track, nor past the start of the next cue on any
    other track that begins at or after this cue's own (pre-hold) end (#816): a track
    already mid-utterance when this cue starts isn't a "next" cue to cap against, but
    one that starts once this cue is naturally done is."""
    cues = list(track_cues)
    for i, cue in enumerate(cues):
        if cue.end - cue.start >= limits.min_duration_sec:
            continue
        cap = cues[i + 1].start if i + 1 < len(cues) else float("inf")
        other_next = [s for tid, s in other_starts if tid != cue.track_id and s >= cue.end]
        if other_next:
            cap = min(cap, min(other_next))
        new_end = min(cue.start + limits.min_duration_sec, cap)
        if new_end > cue.end:
            cues[i] = replace(cue, end=new_end)
    return cues


def _apply_min_duration(cues: list[_Cue], limits: CaptionLimits) -> list[_Cue]:
    """Minimum on-screen time (#790): merge sub-minimum cues into a same-track
    neighbour where that still fits without covering another track's word (#816),
    then hold any cue still under the minimum, capped by any track's next cue."""
    other_words = [(cue.track_id, w.start, w.end) for cue in cues for w in cue.words]
    merged = [
        cue for group in _by_track(cues) for cue in _merge_short_cues(group, limits, other_words)
    ]
    other_starts = [(cue.track_id, cue.start) for cue in merged]
    return [
        cue
        for group in _by_track(merged)
        for cue in _extend_short_cues(group, limits, other_starts)
    ]


def _timeline_cues(
    project: EpisodeProject, limits: CaptionLimits, window: TimeWindow | None = None
) -> list[_Cue]:
    """All cues, ordered by start (stable): a run's cues can interleave with another
    track's run that starts partway through it."""
    cues: list[_Cue] = []
    for track_id, words in _timeline_word_runs(project, window):
        cues.extend(_split_run_into_cues(words, limits, track_id))
    cues = _apply_min_duration(cues, limits)
    if window is not None:
        length = window[1] - window[0]
        cues = [replace(cue, end=length) if cue.end > length else cue for cue in cues]
    cues.sort(key=lambda cue: cue.start)
    return cues


_CAPTION_TIMING = re.compile(
    r"^(?:\d+:)?\d{2}:\d{2}[,.]\d{3} --> (?:\d+:)?\d{2}:\d{2}[,.]\d{3}(?=\s|$)"
)


@dataclass(frozen=True)
class _FileCue:
    """One cue read back from an SRT or VTT body, times in whole milliseconds."""

    start_ms: int
    end_ms: int
    tokens: tuple[str, ...]


def _stamp_ms(stamp: str) -> int:
    """``hh:mm:ss,mmm`` or ``[hh:]mm:ss.mmm`` to whole milliseconds."""
    clock, ms = re.split(r"[,.]", stamp)
    seconds = 0
    for part in clock.split(":"):
        seconds = seconds * 60 + int(part)
    return seconds * 1000 + int(ms)


def _time_ms(sec: float) -> int:
    """A word time as the whole milliseconds its cue stamp would carry."""
    return _stamp_ms(_format_srt_time(sec))


def _parse_captions(text: str) -> list[_FileCue]:
    """The cues of an SRT or VTT body, in file order."""
    cues: list[_FileCue] = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n")):
        lines = block.strip("\n").split("\n")
        for i, line in enumerate(lines):
            if _CAPTION_TIMING.match(line):
                start, rest = line.split(" --> ", 1)
                cues.append(
                    _FileCue(
                        start_ms=_stamp_ms(start),
                        end_ms=_stamp_ms(rest.split()[0]),
                        tokens=tuple(" ".join(lines[i + 1 :]).split()),
                    )
                )
                break
    return cues


def _cue_slice_end(
    words: list[_CueWord], used: list[bool], first: int, cue: _FileCue
) -> int | None:
    """Where ``cue`` ends if it is ``words[first:end]``: the same tokens in order, whole
    words only, none already claimed by another cue, and the last word ending inside it."""
    at, i = 0, first
    while at < len(cue.tokens):
        if i >= len(words) or used[i]:
            return None
        tokens = words[i].text.split()
        if tuple(tokens) != cue.tokens[at : at + len(tokens)]:
            return None
        at += len(tokens)
        i += 1
    return i if _time_ms(words[i - 1].end) <= cue.end_ms else None


def _claim_slices(
    cues: list[_FileCue],
    starts: dict[tuple[int, str], list[tuple[str, int]]],
    streams: dict[str, list[_CueWord]],
    used: dict[str, list[bool]],
) -> bool:
    """Give every cue its own word slice, in file order.

    Two tracks (or one, with retimed words) can start the same word in one millisecond
    (crosstalk, bleed), so the first slice that fits a cue may be the one a later cue
    needs. When a cue finds none, earlier picks are undone and their next candidates
    tried, within a bounded number of attempts; past it the file reads as stale.
    """
    candidates = [starts.get((cue.start_ms, cue.tokens[0]), []) for cue in cues]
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
            end = _cue_slice_end(streams[track_id], used[track_id], first, cues[i])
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


def captions_match(text: str, project: EpisodeProject) -> bool:
    """Whether an SRT or VTT body still says what ``project`` says, at any cue limits.

    The file does not record the limits it was cut with, so it is not rebuilt and
    compared. Instead every cue must be a run of consecutive words from one track (the
    words a fresh export would give one cue, whatever the limits): the same words in
    order, starting where its first word starts and not ending before its last word
    ends. Together the cues must hold every word once. Cues interleave overlapping
    tracks, so the order of cues is not compared. A word that no longer starts its
    cue, ends after its cue, or would move to another cue fails (#2736). A cue end is
    only a lower bound (the minimum on-screen hold can extend it), so a last word
    that now ends earlier inside its cue still reads as current.
    """
    streams: dict[str, list[_CueWord]] = {}
    for track_id, words in _timeline_word_runs(project):
        streams.setdefault(track_id, []).extend(words)
    used = {track_id: [False] * len(words) for track_id, words in streams.items()}
    starts: dict[tuple[int, str], list[tuple[str, int]]] = {}
    for track_id, words in streams.items():
        for i, word in enumerate(words):
            starts.setdefault((_time_ms(word.start), word.text.split()[0]), []).append(
                (track_id, i)
            )
    cues = _parse_captions(text)
    if any(not cue.tokens for cue in cues):
        return False
    return _claim_slices(cues, starts, streams, used) and all(all(flags) for flags in used.values())


def utterances_to_srt(
    project: EpisodeProject, limits: CaptionLimits | None = None, window: TimeWindow | None = None
) -> str:
    limits = limits or CaptionLimits()
    blocks: list[str] = []
    for i, cue in enumerate(_timeline_cues(project, limits, window), 1):
        blocks.append(
            f"{i}\n{_format_srt_time(cue.start)} --> {_format_srt_time(cue.end)}\n{cue.text}\n"
        )
    return "\n".join(blocks)


def utterances_to_vtt(
    project: EpisodeProject, limits: CaptionLimits | None = None, window: TimeWindow | None = None
) -> str:
    limits = limits or CaptionLimits()
    lines = ["WEBVTT", ""]
    for cue in _timeline_cues(project, limits, window):
        lines.append(
            f"{_format_srt_time(cue.start).replace(',', '.')} --> "
            f"{_format_srt_time(cue.end).replace(',', '.')}\n{cue.text}\n"
        )
    return "\n".join(lines)
