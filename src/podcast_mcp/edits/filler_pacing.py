"""Inter-word pacing after filler / hesitation cuts.

Dialogue editors remove the filler vocalization but leave a beat of air (or
replace the hesitation with a paced pad - room tone by default, optional
silence). These helpers enforce that policy for tighten proposals and NL removes.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptWord
from podcast_mcp.util.coded_error import CodedValueError

if TYPE_CHECKING:
    from podcast_mcp.edits.audio_cache import TrackAudioCache

FillerPadMode = Literal["silence", "room_tone"]
FILLER_PAD_MODES: tuple[FillerPadMode, ...] = ("silence", "room_tone")
MIN_PACED_CUT_SEC = 0.02
# A silent interval is heard as shorter only once it has lost a share of itself. In the
# lab the Weber fraction for an empty auditory interval runs from a few percent to about
# 10% and varies with the interval and its markers (Grondin's studies, reviewed in
# Grondin, 2010, Attention, Perception & Psychophysics 72(3), 561-582), measured between
# brief tones in forced-choice tasks, not on speech pauses. Friberg and Sundberg (1995,
# JASA 98(5), 2524-2531) found a displaced tone in a steady tone sequence detectable at
# about 6 ms for short tones and 2.5% above 250 ms: a best case for a different task. A
# tenth is a conservative choice for conversation, so a trim is proposed only when a
# listener would plausibly notice the pacing; it is a design threshold, not a measured one.
PAUSE_JND_FRACTION = 0.10


def pause_trim_is_imperceptible(removed_sec: float, pause_sec: float) -> bool:
    """Whether taking ``removed_sec`` out of a ``pause_sec`` pause is too little to hear.

    ``removed_sec`` is the time the timeline actually loses (the span less the pad a
    ripple inserts back); ``MIN_PACED_CUT_SEC`` stays the floor for a very short pause.
    """
    return removed_sec < max(MIN_PACED_CUT_SEC, PAUSE_JND_FRACTION * pause_sec)


@dataclass(frozen=True)
class PacedPad:
    """The pad a ripple inserts where a hesitation was, sized from the span it removes.

    ``clamp(min_sec, max(gap_sec, span) * retain, max_sec)``. ``gap_sec`` is the
    flanking words' air when the cut takes the whole gap between them, else 0. Edge
    checks move a cut's span after pacing, so callers read the pad from the final
    span instead of carrying a length computed before the checks (#1074).
    """

    gap_sec: float
    min_sec: float
    retain: float
    max_sec: float

    @classmethod
    def from_defaults(cls, gap_sec: float, defaults: EffectiveConfig) -> PacedPad:
        cfg = _tighten(defaults)
        return cls(
            gap_sec=gap_sec,
            min_sec=float(cfg.get("min_gap_after_filler_sec", 0.35)),
            retain=float(cfg.get("filler_gap_retain_fraction", 0.85)),
            max_sec=float(cfg.get("filler_replace_gap_max_sec", 1.0)),
        )

    def seconds(self, start: float, end: float) -> float:
        """Short um/uh cuts get the floor; a long hesitation keeps most of its air."""
        if self.min_sec <= 0:
            return 0.0
        if self.retain <= 0 or self.max_sec <= 0:
            return self.min_sec
        basis = max(self.gap_sec, end - start)
        return max(self.min_sec, min(basis * self.retain, self.max_sec))


@dataclass(frozen=True)
class FillerPacingResult:
    """Adjusted cut range plus the paced pad to insert after ripple, if any."""

    start: float
    end: float
    pad: PacedPad | None = None
    # When False, optimized trailing-energy must not extend past ``end`` (protect
    # the next word's onset after a silence/room-tone pad). When True, filler
    # voice may overlap the next ASR token (um→you) and trailing energy may
    # chew slightly past ``end``.
    allow_trailing_past_end: bool = False


def _tighten(defaults: EffectiveConfig) -> dict[str, Any]:
    return dict(defaults.get("tighten", {}) or {})


def _takes_whole_gap(window_sec: float, span_sec: float, cfg: dict[str, Any]) -> bool:
    """Whether a cut of ``span_sec`` may take ``window_sec`` of air between its flanking words.

    A window wider than both the span and ``filler_room_tone_max_expand_sec`` is a long
    silence the cut only touches, so its air does not count toward the pad.
    """
    max_expand_sec = float(cfg.get("filler_room_tone_max_expand_sec", 2.0))
    return window_sec <= max(span_sec + 1e-9, max_expand_sec)


def paced_pad_for_span(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    defaults: EffectiveConfig,
    *,
    transcript: Transcript | None = None,
) -> PacedPad:
    """The pad a ripple of ``[start, end]`` gets, read from the words around that span.

    Coalescing merges cuts into one wider cut; its pad is paced from the merged span by
    the same rule a single cut of that span would get (#1129).
    """
    prev, nxt = flanking_retained_words(project, track_id, start, end, transcript=transcript)
    inter_word = 0.0 if prev is None or nxt is None else max(0.0, nxt.start - prev.end)
    gap_sec = inter_word if _takes_whole_gap(inter_word, end - start, _tighten(defaults)) else 0.0
    return PacedPad.from_defaults(gap_sec, defaults)


def filler_pad_mode(defaults: EffectiveConfig) -> FillerPadMode:
    """How to fill ``replace_gap_sec`` after ripple: room tone (default) or silence.

    An unknown ``tighten.filler_pad_mode`` raises ``ValueError`` naming the valid values,
    so a typo never silently picks the opposite fill. ``merge_pipeline_config`` rejects it
    when a config is loaded; this keeps a hand-built config from getting past it.
    """
    raw = _tighten(defaults).get("filler_pad_mode", "room_tone")
    mode = str(raw).strip().lower()
    for valid in FILLER_PAD_MODES:
        if mode == valid:
            return valid
    raise CodedValueError(
        f"unknown tighten.filler_pad_mode: {raw!r}; valid values: {', '.join(FILLER_PAD_MODES)}",
        code="pipeline_config_value_invalid",
    )


@dataclass(frozen=True, slots=True)
class _FlankingWordIndex:
    """Valid words (``end > start``) and monotonicity flags for ``bisect`` flanking queries."""

    words: tuple[TranscriptWord, ...]
    starts: tuple[float, ...]
    ends: tuple[float, ...]
    starts_monotonic: bool
    ends_monotonic: bool


def _build_flanking_word_index(words: Sequence[TranscriptWord]) -> _FlankingWordIndex:
    valid: list[TranscriptWord] = []
    starts: list[float] = []
    ends: list[float] = []
    starts_monotonic = True
    ends_monotonic = True
    prev_start = -math.inf
    prev_end = -math.inf
    for w in words:
        ws = w.start
        we = w.end
        if we <= ws:
            continue
        if ws < prev_start:
            starts_monotonic = False
        if we < prev_end:
            ends_monotonic = False
        prev_start = ws
        prev_end = we
        valid.append(w)
        starts.append(ws)
        ends.append(we)
    return _FlankingWordIndex(
        words=tuple(valid),
        starts=tuple(starts),
        ends=tuple(ends),
        starts_monotonic=starts_monotonic,
        ends_monotonic=ends_monotonic,
    )


def flanking_retained_words(
    project: EpisodeProject,
    track_id: str,
    cut_start: float,
    cut_end: float,
    *,
    transcript: Transcript | None = None,
) -> tuple[TranscriptWord | None, TranscriptWord | None]:
    """Nearest words fully outside ``[cut_start, cut_end]`` (timing anchors).

    Includes suppressed words: bleed/suppressed tokens still mark local speech
    timing. Skipping them made room-tone expand jump to distant non-suppressed
    words and wipe huge ranges.
    """
    tr = transcript if transcript is not None else project.transcript_for_track(track_id)
    if not tr:
        return None, None
    idx = tr.memoize_words(
        "filler_pacing.flanking_word_index",
        lambda: _build_flanking_word_index(tr.words),
    )
    words = idx.words
    if not words:
        return None, None
    lo_cut = cut_start + 1e-9
    hi_cut = cut_end - 1e-9
    if idx.starts_monotonic and hi_cut > lo_cut:
        j_nxt = bisect_left(idx.starts, hi_cut)
        nxt = words[j_nxt] if j_nxt < len(words) else None
        if idx.ends_monotonic:
            p_end = bisect_right(idx.ends, lo_cut)
            return (words[p_end - 1] if p_end > 0 else None), nxt
        limit = min(j_nxt, bisect_right(idx.starts, lo_cut))
        for p in reversed(range(limit)):
            if words[p].end <= lo_cut:
                return words[p], nxt
        return None, nxt
    prev: TranscriptWord | None = None
    for w in words:
        if w.end <= lo_cut:
            prev = w
        elif w.start >= hi_cut:
            return prev, w
    return prev, None


def shrink_cut_for_min_gap(
    cut_start: float,
    cut_end: float,
    prev_end: float,
    next_start: float,
    min_gap_sec: float,
    *,
    min_cut_sec: float = MIN_PACED_CUT_SEC,
) -> tuple[float, float] | None:
    """Shrink ``[cut_start, cut_end]`` so flanking words keep ``min_gap_sec``.

    Returns ``None`` when the cut would vanish (leave the filler in).
    """
    if cut_end <= cut_start:
        return None
    original_gap = next_start - prev_end
    if original_gap <= 0:
        return None
    max_remove = original_gap - min_gap_sec
    if max_remove < min_cut_sec:
        return None
    duration = cut_end - cut_start
    if duration <= max_remove + 1e-9:
        return cut_start, cut_end
    excess = duration - max_remove
    new_start = cut_start + excess / 2.0
    new_end = cut_end - excess / 2.0
    # Keep the shrunk window inside the original inter-word gap.
    new_start = max(new_start, prev_end)
    new_end = min(new_end, next_start)
    if new_end - new_start < min_cut_sec:
        return None
    return new_start, new_end


def expand_cut_for_room_tone_replace(
    prev_end: float,
    next_start: float,
    *,
    start_margin_sec: float = 0.005,
    end_margin_sec: float = 0.005,
    min_cut_sec: float = MIN_PACED_CUT_SEC,
) -> tuple[float, float] | None:
    """Cut the inter-word hesitation, leaving margins on retained neighbors.

    ``end_margin_sec`` should be large enough to keep the next word's onset
    (e.g. the L of “like”) attached to the following clip after a silence pad.
    """
    start = prev_end + start_margin_sec
    end = next_start - end_margin_sec
    if end - start < min_cut_sec:
        return None
    return start, end


def apply_filler_pacing(
    project: EpisodeProject,
    track_id: str,
    cut_start: float,
    cut_end: float,
    *,
    defaults: EffectiveConfig,
    cut_kind: str = "filler",
    allow_gap_expand: bool = True,
    keeps_time: bool = False,
    transcript: Transcript | None = None,
    audio_cache: TrackAudioCache | None = None,
) -> FillerPacingResult | None:
    """Enforce post-filler pacing; return adjusted cut or ``None`` to skip.

    * ``filler`` / ``nl`` - apply ``min_gap_after_filler_sec``. When
      ``filler_room_tone_replace`` is on, expand to the inter-word gap and set
      ``pad`` so apply inserts a paced pad after ripple
      (``filler_pad_mode``: room_tone by default, or silence). Pad keeps a
      fraction of the original gap (floor/cap) so long hesitations stay airy.
    * ``pause`` - no-op (pause candidates already use ``min_retained_pause_sec``).

    ``allow_gap_expand=False`` skips the room-tone expansion even when
    ``filler_room_tone_replace`` is on: the cut only shrinks to keep
    ``min_gap_after_filler_sec`` and no pad is added. Strictly bounded
    candidates (``filler:acoustic``) use this so the edit can never widen onto
    the rest of the gap or leave a longer pause than the original.

    ``keeps_time=True`` (a mute) never shrinks or drops the cut to keep
    ``min_gap_after_filler_sec``: nothing closes up, so the flanking words keep
    the gap they had. The room-tone expansion still sets the span, so a mute
    silences what a padded ripple would remove (#1064).
    """
    if cut_kind in {"pause", "repeat", "restart"}:
        return FillerPacingResult(start=cut_start, end=cut_end)

    if cut_end <= cut_start:
        return None

    cfg = _tighten(defaults)
    min_gap = float(cfg.get("min_gap_after_filler_sec", 0.35))
    if min_gap <= 0:
        return FillerPacingResult(start=cut_start, end=cut_end)

    prev, nxt = flanking_retained_words(
        project, track_id, cut_start, cut_end, transcript=transcript
    )
    if prev is None or nxt is None:
        return FillerPacingResult(start=cut_start, end=cut_end)

    replace = allow_gap_expand and bool(cfg.get("filler_room_tone_replace", True))
    margin_ms = float(defaults.get("inaudible_cuts", {}).get("min_word_margin_ms", 5))
    word_margin = max(0.0, margin_ms / 1000.0)
    lead_in = float(cfg.get("filler_next_word_lead_in_ms", 80)) / 1000.0
    inter_word = max(0.0, nxt.start - prev.end)
    cut_dur = cut_end - cut_start
    # Air between the requested filler end and the next retained word. When the
    # next token overlaps the filler (um→you), this is ~0 and we must allow
    # trailing-energy past the expand end; when there is real air (know→like),
    # keep lead-in on the next onset so it doesn't start cold after the pad.
    air_before_next = max(0.0, nxt.start - cut_end)
    air_after_prev = max(0.0, cut_start - prev.end)
    overlap_next = air_before_next < 0.04
    overlap_prev = air_after_prev < 0.04
    end_margin = word_margin if overlap_next else max(word_margin, lead_in)
    # Keep previous-word release (e.g. N in "mean") - ASR ends often early on
    # nasals. Adaptive based on audio energy.
    if overlap_prev:
        start_margin = word_margin
    else:
        from podcast_mcp.edits.cut_quality import recommend_prev_word_lead_out_ms

        lead_out = (
            recommend_prev_word_lead_out_ms(
                project,
                track_id,
                prev.end,
                defaults=defaults,
                audio_cache=audio_cache,
                # Don't chew past the next retained word's lead-in budget.
                max_available_sec=max(0.0, inter_word - end_margin - 0.02),
            )
            / 1000.0
        )
        start_margin = max(word_margin, lead_out)

    if replace:
        expanded = expand_cut_for_room_tone_replace(
            prev.end,
            nxt.start,
            start_margin_sec=start_margin,
            end_margin_sec=end_margin,
        )
        if expanded is None:
            return FillerPacingResult(start=cut_start, end=cut_end) if keeps_time else None
        # Safety: never expand a short filler cut across a huge hesitation by mistake.
        if _takes_whole_gap(expanded[1] - expanded[0], cut_dur, cfg):
            return FillerPacingResult(
                start=expanded[0],
                end=expanded[1],
                pad=PacedPad.from_defaults(inter_word, defaults),
                allow_trailing_past_end=overlap_next,
            )
        # Gap between anchors is huge vs the requested cut - keep local cut and
        # still leave a paced beat after ripple.
        return FillerPacingResult(
            start=cut_start,
            end=cut_end,
            pad=PacedPad.from_defaults(0.0, defaults),
            allow_trailing_past_end=overlap_next,
        )

    if keeps_time:
        return FillerPacingResult(start=cut_start, end=cut_end)
    shrunk = shrink_cut_for_min_gap(cut_start, cut_end, prev.end, nxt.start, min_gap)
    if shrunk is None:
        return None
    return FillerPacingResult(start=shrunk[0], end=shrunk[1])
