from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from podcast_mcp.engines.media_seek import MediaSeek
from podcast_mcp.models import FadeCurve
from podcast_mcp.util.batch_scope import scoped
from podcast_mcp.util.coded_error import CodedValueError


@dataclass(frozen=True)
class MuteSampleEnvelope:
    """A render envelope on its source sample grid."""

    first: int
    last: int
    fade_out: int
    fade_in: int
    gain: float = 0.0
    before: float = 1.0
    after: float = 1.0

    def silent_span(self) -> tuple[int, int]:
        """Half-open sample run whose generated gain is exactly zero (empty when lowered)."""
        if self.gain > 0.0:
            return self.first, self.first
        if self.fade_out + self.fade_in > self.last - self.first:
            return self.first, self.last
        return self.first + self.fade_out, self.last - self.fade_in + 1


@dataclass(frozen=True)
class RequestedExtent:
    seconds: float


@dataclass(frozen=True)
class MuteEnvelope:
    """One muted region's gain, in seconds from a render window's start.

    The gain falls to ``gain`` (zero for a mute, a linear floor for Lower) over the first
    ``fade_out_sec`` of ``[start, end)``, stays there and rises back to one over its
    last ``fade_in_sec``. Beside another envelope it comes from, and goes to, the gain that
    one holds (``before``, ``after``).
    """

    start: float
    end: float
    fade_out_sec: float
    fade_in_sec: float
    gain: float = 0.0
    before: float = 1.0
    after: float = 1.0

    def samples(
        self, sample_rate: int, *, source_start: float = 0.0, origin: int = 0
    ) -> MuteSampleEnvelope:
        return MuteSampleEnvelope(
            delay_frames(self.start + source_start, sample_rate) - origin,
            delay_frames(self.end + source_start, sample_rate) - origin,
            delay_frames(self.fade_out_sec, sample_rate),
            delay_frames(self.fade_in_sec, sample_rate),
            self.gain,
            self.before,
            self.after,
        )


AFADE_CURVE_NAMES: dict[FadeCurve, str] = {
    FadeCurve.LINEAR: "tri",
    FadeCurve.EQUAL_POWER: "qsin",
    FadeCurve.S: "hsin",
}


def edge_fades(segment_duration: float, fade_in: float, fade_out: float) -> tuple[float, float]:
    """The lengths two requested edge ramps play in a segment of ``segment_duration``.

    A ramp plays at its full length, up to the whole segment. Two that would run into each
    other share the segment instead: each may fill what the other leaves, and at least half.
    The browser plays the same (``edgeFadesSec`` in ``gui/web/src/audio/gainCurve.ts``).
    """
    half = max(segment_duration * 0.5, 0.001)
    return (
        min(fade_in, max(half, segment_duration - max(fade_out, 0.0))),
        min(fade_out, max(half, segment_duration - max(fade_in, 0.0))),
    )


@dataclass(frozen=True)
class StoredFades:
    """The ramps of a piece that a playback window cuts, on the whole piece's own clock."""

    whole_duration_sec: float
    elapsed_sec: float
    fade_in_sec: float
    fade_out_sec: float
    fade_in_curve: FadeCurve = FadeCurve.LINEAR
    fade_out_curve: FadeCurve = FadeCurve.LINEAR


@dataclass(frozen=True)
class SourceAudio:
    path: Path
    src_start: float
    src_end: float
    fade_in_sec: float = 0.0
    fade_out_sec: float = 0.0
    mute_spans: tuple[MuteEnvelope, ...] = ()
    fill_path: Path | None = None
    gain_db: float = 0.0
    fade_in_curve: FadeCurve = FadeCurve.LINEAR
    fade_out_curve: FadeCurve = FadeCurve.LINEAR
    clip_id: str | None = field(default=None, compare=False)
    piece: int = field(default=0, compare=False)
    source_id: str | None = field(default=None, compare=False)
    is_fill: bool = False
    reach_in: float = field(default=0.0, compare=False)
    reach_out: float = field(default=0.0, compare=False)
    stored_fades: StoredFades | None = field(default=None, repr=False)

    @property
    def nominal_start(self) -> float:
        """Source start without audio borrowed by a blending join."""
        return self.src_start + self.reach_in

    @property
    def nominal_end(self) -> float:
        """Source end without audio borrowed by a blending join."""
        return self.src_end - self.reach_out


@dataclass(frozen=True)
class SequenceAudio:
    head: Audio
    tail: tuple[Audio, ...]


@dataclass(frozen=True)
class CrossfadeAudio:
    left: Audio
    right: Audio
    overlap_sec: float


@dataclass(frozen=True)
class At:
    start_sec: float
    audio: Audio


@dataclass(frozen=True)
class MixAudio:
    head: At
    tail: tuple[At, ...]


@dataclass(frozen=True)
class SilenceAudio:
    duration_sec: float


@dataclass(frozen=True)
class MaskAudio:
    """Remove source-clock windows from a prepared body on its primary source grid."""

    body: Audio
    source_start: float
    windows: tuple[tuple[float, float], ...]
    clock: BoundaryClock | None = None
    first_source_frame: int | None = None
    source_rate: int | None = None
    source_transforms: tuple[FrameTransform, ...] = ()


# Base rate of a varispeed resample. FFmpeg's resampler does not initialise when base times
# phases, reduced against the target rate, exceeds INT32_MAX / 2. 128 phases keep every target
# rate under that, and this base states a rate to 0.09 ppm.
VARISPEED_BASE_RATE = 6_000_000
VARISPEED_PHASE_SHIFT = 7


@dataclass(frozen=True)
class VarispeedAudio:
    """``body`` played at ``rate`` timeline seconds per body second, for exactly ``duration_sec``.

    A recorder whose clock drifted plays its source resampled (#5589), so pitch moves by the
    same tiny ratio, as a tape varispeed does. Everything inside ``body`` stays on the source
    clock (its mutes, room tone, removed windows and fades, so a fade lasts ``rate`` times its
    length); only this node's output is timeline time. The resample quantises ``rate`` to
    1/6,000,000 (about 0.17 ppm), and the output is padded or cut to ``duration_sec``: at most
    about 14 samples over an hour, at the clip's end.
    """

    body: Audio
    rate: float
    duration_sec: float

    def rates(self) -> tuple[int, int]:
        """The resample that plays the body at ``rate``: frames scale by ``target / base``."""
        return VARISPEED_BASE_RATE, round(VARISPEED_BASE_RATE * self.rate)


@dataclass(frozen=True)
class SourceMuteEnvelope:
    start: float
    end: float
    fade_out_sec: float
    fade_in_sec: float


@dataclass(frozen=True)
class OffSpeakerAudio:
    body: Audio
    primary: SourceAudio
    envelopes: tuple[SourceMuteEnvelope, ...]
    bypass_windows: tuple[tuple[float, float], ...] = ()


Audio = (
    SourceAudio
    | SequenceAudio
    | CrossfadeAudio
    | MixAudio
    | SilenceAudio
    | MaskAudio
    | OffSpeakerAudio
    | VarispeedAudio
)


@dataclass(frozen=True)
class GainRamp:
    start: float
    end: float
    rising: bool
    curve: str
    # True for the fade a source's own edge carries (a clip fade), False for a join crossfade.
    clip_fade: bool = False


@dataclass(frozen=True)
class PlacedSource:
    source: SourceAudio
    timeline_start: float
    ramps: tuple[GainRamp, ...]
    rate: float = 1.0  # timeline seconds per source second (#5589)

    def timeline_at(self, source_sec: float) -> float:
        """Where source second ``source_sec`` of this leaf plays."""
        offset = source_sec - self.source.src_start
        return self.timeline_start + source_sec - self.source.src_start + offset * (self.rate - 1)

    def offset_at(self, source_sec: float) -> float:
        """Timeline minus source seconds at ``source_sec``; constant for a leaf at rate 1.

        A reader that holds one offset across a window, as cut safety does, slides by
        ``rate - 1`` per source second: under a millisecond for 100 ppm across 10 s.
        """
        offset = source_sec - self.source.src_start
        return self.timeline_start - self.source.src_start + offset * (self.rate - 1)

    def source_at(self, timeline_sec: float) -> float:
        """The source second of this leaf that plays at ``timeline_sec``."""
        offset = timeline_sec - self.timeline_start
        return (
            self.source.src_start
            + timeline_sec
            - self.timeline_start
            + offset * (1 / self.rate - 1)
        )


def _placed_source_leaf(
    node: SourceAudio, at: float, ramps: tuple[GainRamp, ...], rate: float
) -> PlacedSource:
    if not ramps and node.fade_in_sec <= 0 and node.fade_out_sec <= 0:
        return PlacedSource(node, at, (), rate)
    body_length = node.src_end - node.src_start
    length = body_length * rate
    fade_in, fade_out = edge_fades(body_length, node.fade_in_sec, node.fade_out_sec)
    curve_names = AFADE_CURVE_NAMES
    own: list[GainRamp] = []
    if node.fade_in_sec > 0:
        own.append(
            GainRamp(at, at + fade_in * rate, True, curve_names[node.fade_in_curve], clip_fade=True)
        )
    if node.fade_out_sec > 0:
        own.append(
            GainRamp(
                at + length - fade_out * rate,
                at + length,
                False,
                curve_names[node.fade_out_curve],
                clip_fade=True,
            )
        )
    if not ramps and not own:
        return PlacedSource(node, at, (), rate)
    end_at = at + length
    combined = (*ramps, *own) if own else ramps
    kept_ramps = tuple(r for r in combined if r.start < end_at and r.end > at)
    return PlacedSource(node, at, kept_ramps, rate)


def placed_sources(audio: Audio, *, crossfade_curve: str) -> list[PlacedSource]:
    """Every source leaf with its timeline start and gain ramps.

    Inside a ``VarispeedAudio`` body, body seconds play ``rate`` timeline seconds each.

    Durations come from one bottom-up pass over the tree rather than a fresh walk per
    visited node. A node object shared under several parents is walked once per
    occurrence in that pass, so the pass is linear in the number of occurrences.
    """
    result: list[PlacedSource] = []
    lengths = _durations(audio)
    ps_cache: dict[tuple[int, str, float], tuple[Audio, tuple[PlacedSource, ...]]] = scoped(
        "audio_placed_subtree", dict
    )

    # A lane joins its clips one inside the next, so a cut-up episode nests them thousands deep.
    pending: list[tuple[Audio | None, float, Any, float]] = [(audio, 0.0, (), 1.0)]
    append_pend = pending.append
    pop_pend = pending.pop
    append_res = result.append
    while pending:
        node, at, ramps, rate = pop_pend()
        if node is None:
            saved_node, start_idx = ramps
            if len(ps_cache) < 8192:
                ps_cache[(id(saved_node), crossfade_curve, at)] = (
                    saved_node,
                    tuple(result[start_idx:]),
                )
            continue
        if isinstance(node, SourceAudio):
            append_res(_placed_source_leaf(node, at, ramps, rate))
        elif isinstance(node, SequenceAudio):
            if not ramps and rate == 1.0:
                cached_sub = ps_cache.get((id(node), crossfade_curve, at))
                if cached_sub is not None and cached_sub[0] is node:
                    result.extend(cached_sub[1])
                    continue
                append_pend((None, at, (node, len(result)), 1.0))
            seq_tail = node.tail
            if not seq_tail:
                append_pend((node.head, at, ramps, rate))
            elif len(seq_tail) == 1:
                head = node.head
                head_len = (
                    head.src_end - head.src_start
                    if isinstance(head, SourceAudio)
                    else lengths[id(head)]
                )
                append_pend((seq_tail[0], at + head_len * rate, ramps, rate))
                append_pend((head, at, ramps, rate))
            else:
                items: list[tuple[Audio, float, tuple[GainRamp, ...], float]] = [
                    (node.head, at, ramps, rate)
                ]
                child_at = (
                    at
                    + (
                        node.head.src_end - node.head.src_start
                        if isinstance(node.head, SourceAudio)
                        else lengths[id(node.head)]
                    )
                    * rate
                )
                for child in seq_tail:
                    items.append((child, child_at, ramps, rate))
                    child_at += (
                        child.src_end - child.src_start
                        if isinstance(child, SourceAudio)
                        else lengths[id(child)]
                    ) * rate
                for i in range(len(items) - 1, -1, -1):
                    append_pend(items[i])
        elif isinstance(node, CrossfadeAudio):
            seam = at + lengths[id(node.left)] * rate
            overlap = node.overlap_sec * rate
            fades_out = GainRamp(seam - overlap, seam, False, crossfade_curve)
            fades_in = GainRamp(seam - overlap, seam, True, crossfade_curve)
            append_pend((node.right, seam - overlap, (*ramps, fades_in), rate))
            append_pend((node.left, at, (*ramps, fades_out), rate))
        elif isinstance(node, MixAudio):
            mix_tail = node.tail
            for i in range(len(mix_tail) - 1, -1, -1):
                placed = mix_tail[i]
                append_pend((placed.audio, at + placed.start_sec * rate, ramps, rate))
            append_pend((node.head.audio, at + node.head.start_sec * rate, ramps, rate))
        elif isinstance(node, SilenceAudio):
            pass
        elif isinstance(node, VarispeedAudio):
            base, target = node.rates()  # the rate the render plays, not the asked one
            append_pend((node.body, at, ramps, rate * target / base))
        else:
            append_pend((node.body, at, ramps, rate))
    return result


def audio_children(audio: Audio) -> tuple[Audio, ...]:
    match audio:
        case SourceAudio() | SilenceAudio():
            return ()
        case SequenceAudio():
            return (audio.head, *audio.tail)
        case CrossfadeAudio():
            return audio.left, audio.right
        case MixAudio():
            return (audio.head.audio, *(at.audio for at in audio.tail))
        case MaskAudio() | OffSpeakerAudio() | VarispeedAudio():
            return (audio.body,)


def postorder(audio: Audio) -> Iterator[Audio]:
    pending: list[tuple[Audio, bool]] = [(audio, False)]
    while pending:
        node, expanded = pending.pop()
        if expanded:
            yield node
            continue
        pending.append((node, True))
        pending.extend((child, False) for child in reversed(audio_children(node)))


def tree_nodes(audio: Audio) -> tuple[object, ...]:
    """``audio`` as a flat tuple: two trees are equal exactly when their tuples are.

    A lane of a thousand joined clips nests as deep, and Python refuses to hash, compare or
    print a tree of that depth.
    """
    nodes: list[object] = []
    for node in postorder(audio):
        match node:
            case SourceAudio() | SilenceAudio():
                nodes.append(node)
            case SequenceAudio():
                nodes.append(("sequence", len(node.tail)))
            case CrossfadeAudio():
                nodes.append(("crossfade", node.overlap_sec))
            case MixAudio():
                nodes.append(("mix", node.head.start_sec, *(at.start_sec for at in node.tail)))
            case MaskAudio() | OffSpeakerAudio() | VarispeedAudio():
                own = (getattr(node, f.name) for f in fields(node) if f.name != "body")
                nodes.append((type(node).__name__, *own))
    return tuple(nodes)


def duration(audio: Audio) -> float:
    if isinstance(audio, SourceAudio):
        return audio.src_end - audio.src_start
    if isinstance(audio, SilenceAudio):
        return audio.duration_sec
    return _durations(audio)[id(audio)]


def _durations(audio: Audio) -> dict[int, float]:
    """Duration of every node under ``audio``, keyed by node identity, in one bottom-up pass.

    Shared node objects are re-walked per occurrence and rewritten with the same value.
    """
    lengths: dict[int, float] = {}
    durations: list[float] = []
    pending: list[tuple[Audio, bool]] = [(audio, False)]
    append_dur = durations.append
    pop_dur = durations.pop
    append_pend = pending.append
    pop_pend = pending.pop
    while pending:
        node, expanded = pop_pend()
        if not expanded:
            if isinstance(node, SourceAudio):
                val = node.src_end - node.src_start
                append_dur(val)
                lengths[id(node)] = val
            elif isinstance(node, SilenceAudio):
                val = node.duration_sec
                append_dur(val)
                lengths[id(node)] = val
            elif isinstance(node, SequenceAudio):
                append_pend((node, True))
                seq_tail = node.tail
                if len(seq_tail) == 1 and isinstance(seq_tail[0], SourceAudio):
                    append_pend((node.head, False))
                    continue
                for i in range(len(seq_tail) - 1, -1, -1):
                    append_pend((seq_tail[i], False))
                append_pend((node.head, False))
            elif isinstance(node, CrossfadeAudio):
                append_pend((node, True))
                append_pend((node.right, False))
                append_pend((node.left, False))
            elif isinstance(node, MixAudio):
                append_pend((node, True))
                mix_tail = node.tail
                for i in range(len(mix_tail) - 1, -1, -1):
                    append_pend((mix_tail[i].audio, False))
                append_pend((node.head.audio, False))
            else:
                append_pend((node, True))
                append_pend((node.body, False))
            continue

        if isinstance(node, SequenceAudio):
            seq_tail = node.tail
            if len(seq_tail) == 1 and isinstance(tail0 := seq_tail[0], SourceAudio):
                tail_dur = tail0.src_end - tail0.src_start
                lengths[id(tail0)] = tail_dur
                val = durations[-1] + tail_dur
                durations[-1] = val
                lengths[id(node)] = val
                continue
            child_count = len(seq_tail) + 1
            base = len(durations) - child_count
            val = sum(durations[base:])
            del durations[base:]
            append_dur(val)
            lengths[id(node)] = val
        elif isinstance(node, CrossfadeAudio):
            right = pop_dur()
            left = pop_dur()
            val = left + right - node.overlap_sec
            append_dur(val)
            lengths[id(node)] = val
        elif isinstance(node, MixAudio):
            mix_tail = node.tail
            child_count = len(mix_tail) + 1
            base = len(durations) - child_count
            best = node.head.start_sec + durations[base]
            for idx, at in enumerate(mix_tail, 1):
                cand = at.start_sec + durations[base + idx]
                if cand > best:
                    best = cand
            del durations[base:]
            append_dur(best)
            lengths[id(node)] = best
        elif isinstance(node, VarispeedAudio):
            val = node.duration_sec
            durations[-1] = val
            lengths[id(node)] = val
        else:
            lengths[id(node)] = durations[-1]
    return lengths


def sources(audio: Audio) -> list[SourceAudio]:
    leaves: list[SourceAudio] = []
    for node in postorder(audio):
        if isinstance(node, SourceAudio):
            leaves.append(node)
    return leaves


def delay_frames(seconds: float, rate: int) -> int:
    """Whole samples a delay of ``seconds`` lands on at ``rate``, half up."""
    return math.floor(seconds * rate + 0.5)


def rescale_frames(frames: int, source_rate: int, target_rate: int) -> int:
    magnitude = (abs(frames) * target_rate + source_rate // 2) // source_rate
    return magnitude if frames >= 0 else -magnitude


@dataclass(frozen=True)
class ObservedAudio:
    sample_rate: int
    frames: int
    sample_fmt: str
    channel_layout: str


@dataclass(frozen=True)
class BoundaryClock:
    producer: ObservedAudio
    consumer: ObservedAudio


@dataclass(frozen=True)
class RenderClock:
    trims: tuple[BoundaryClock, ...]
    nodes: tuple[BoundaryClock, ...]
    seek_us: tuple[int, ...]
    output: ObservedAudio
    delays: tuple[tuple[int, int, BoundaryClock], ...] = ()


@dataclass(frozen=True)
class FrameTransform:
    source_rate: int
    target_rate: int
    offset: int = 0

    def apply(self, frame: int) -> int:
        return rescale_frames(frame, self.source_rate, self.target_rate) + self.offset


@dataclass(frozen=True)
class SourceFrameMapping:
    sample_rate: int
    origin: int
    transforms: tuple[FrameTransform, ...]

    def endpoint(self, seconds: float, *, ceil: bool = False) -> int:
        frame = (
            math.ceil(seconds * self.sample_rate)
            if ceil
            else delay_frames(seconds, self.sample_rate)
        ) - self.origin
        for transform in self.transforms:
            frame = transform.apply(frame)
        return frame


@dataclass(frozen=True)
class RenderedSource:
    source: SourceAudio
    source_first_frame: int
    source_last_frame: int
    source_sample_rate: int
    transforms: tuple[FrameTransform, ...]

    def frame(self, source_frame: int) -> int:
        for transform in self.transforms:
            source_frame = transform.apply(source_frame)
        return source_frame


@dataclass(frozen=True)
class _FrameLayout:
    clock: ObservedAudio
    sources: tuple[RenderedSource, ...]


def _translated_sources(
    placed: tuple[RenderedSource, ...], source_rate: int, rate: int, offset: int = 0
) -> tuple[RenderedSource, ...]:
    return tuple(
        RenderedSource(
            source.source,
            source.source_first_frame,
            source.source_last_frame,
            source.source_sample_rate,
            (*source.transforms, FrameTransform(source_rate, rate, offset)),
        )
        for source in placed
    )


def _require_clock_rate(actual: int, expected: int) -> None:
    if actual != expected:
        raise CodedValueError(
            "Bleed Restore consumer clock differs", code="bleed_restore_clock_invalid"
        )


def _place_source_leaf(
    node: SourceAudio, clock: RenderClock, leaf_index: int, rate: int
) -> tuple[RenderedSource, ...]:
    trim = clock.trims[leaf_index].producer
    trim_rate = trim.sample_rate
    seek = MediaSeek(0, clock.seek_us[leaf_index], 0)
    first = seek.first_sample(node.src_start, trim_rate)
    last = min(seek.first_sample(node.src_end, trim_rate), first + trim.frames)
    consumer = clock.trims[leaf_index].consumer.sample_rate
    steps = (trim_rate, trim_rate, -first), (trim_rate, consumer), (consumer, rate)
    transforms = tuple(FrameTransform(*step) for step in steps)
    return (RenderedSource(node, first, last, trim_rate, transforms),)


def _place_mix_audio(
    node: MixAudio,
    layouts: list[_FrameLayout],
    delays: dict[tuple[int, int], BoundaryClock],
    current_index: int,
    rate: int,
) -> tuple[RenderedSource, ...]:
    ats = (node.head, *node.tail)
    children = layouts[-len(ats) :]
    del layouts[-len(ats) :]
    entries: list[RenderedSource] = []
    for child_index, (at, child) in enumerate(zip(ats, children, strict=True)):
        if at.start_sec > 0:
            delay = delays[current_index, child_index]
            _require_clock_rate(child.clock.sample_rate, delay.producer.sample_rate)
            offset = delay_frames(at.start_sec, delay.producer.sample_rate)
            delayed = _translated_sources(
                child.sources,
                child.clock.sample_rate,
                delay.producer.sample_rate,
                offset,
            )
            delayed = _translated_sources(
                delayed, delay.producer.sample_rate, delay.consumer.sample_rate
            )
            _require_clock_rate(delay.consumer.sample_rate, rate)
            entries.extend(_translated_sources(delayed, delay.consumer.sample_rate, rate))
        else:
            _require_clock_rate(child.clock.sample_rate, rate)
            entries.extend(_translated_sources(child.sources, child.clock.sample_rate, rate))
    return tuple(entries)


def rendered_sources(audio: Audio, clock: RenderClock) -> tuple[RenderedSource, ...]:
    """Carry source coordinates through observed prepared counts and ordered placements."""
    expected = tuple(node for node in postorder(audio) if not isinstance(node, MaskAudio))
    if (
        len(clock.nodes) != len(expected)
        or len(clock.trims) != len(sources(audio))
        or len(clock.seek_us) != len(clock.trims)
    ):
        raise CodedValueError(
            "Bleed Restore clock entries are missing", code="bleed_restore_clock_invalid"
        )
    layouts: list[_FrameLayout] = []
    leaf_index = 0
    node_index = 0
    delays = {(node, child): boundary for node, child, boundary in clock.delays}

    for node in postorder(audio):
        if isinstance(node, MaskAudio):
            continue
        boundary = clock.nodes[node_index]
        current_index = node_index
        node_index += 1
        rate = boundary.producer.sample_rate
        placed: tuple[RenderedSource, ...]
        match node:
            case SourceAudio():
                placed = _place_source_leaf(node, clock, leaf_index, rate)
                leaf_index += 1
            case SilenceAudio():
                placed = ()
            case VarispeedAudio():
                # The chain resamples the body to this rate, then plays it at ``node.rate``.
                child, (base, target) = layouts.pop(), node.rates()
                placed = _translated_sources(
                    _translated_sources(child.sources, child.clock.sample_rate, rate), base, target
                )
            case OffSpeakerAudio():
                child = layouts.pop()
                _require_clock_rate(child.clock.sample_rate, rate)
                placed = _translated_sources(child.sources, child.clock.sample_rate, rate)
            case SequenceAudio():
                count = len(node.tail) + 1
                children = layouts[-count:]
                del layouts[-count:]
                offset = 0
                entries: list[RenderedSource] = []
                for child in children:
                    _require_clock_rate(child.clock.sample_rate, rate)
                    entries.extend(
                        _translated_sources(child.sources, child.clock.sample_rate, rate, offset)
                    )
                    offset += child.clock.frames
                placed = tuple(entries)
            case CrossfadeAudio():
                right, left = layouts.pop(), layouts.pop()
                _require_clock_rate(left.clock.sample_rate, rate)
                _require_clock_rate(right.clock.sample_rate, rate)
                overlap = MediaSeek.at(0, lead_sec=0.0).first_sample(node.overlap_sec, rate)
                placed = (
                    *_translated_sources(left.sources, left.clock.sample_rate, rate),
                    *_translated_sources(
                        right.sources, right.clock.sample_rate, rate, left.clock.frames - overlap
                    ),
                )
            case MixAudio():
                placed = _place_mix_audio(node, layouts, delays, current_index, rate)
        layouts.append(
            _FrameLayout(
                boundary.consumer,
                _translated_sources(placed, rate, boundary.consumer.sample_rate),
            )
        )
    return layouts[0].sources
