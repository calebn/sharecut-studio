from __future__ import annotations

from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING

from podcast_mcp.engines.audio import (
    Audio,
    CrossfadeAudio,
    FrameTransform,
    MaskAudio,
    MixAudio,
    ObservedAudio,
    OffSpeakerAudio,
    RequestedExtent,
    SequenceAudio,
    SilenceAudio,
    SourceAudio,
    SourceFrameMapping,
    VarispeedAudio,
    postorder,
    sources,
)
from podcast_mcp.engines.effect_filters import fit_to_rate, graph_rate
from podcast_mcp.engines.ffmpeg.mix import _anullsrc
from podcast_mcp.engines.ffmpeg.render_filters import (
    _mask_endpoint,
    automatic_gain_expression,
    varispeed_filter,
)
from podcast_mcp.engines.media_seek import MediaSeek
from podcast_mcp.engines.mono_downmix import lane_channels
from podcast_mcp.engines.render_clock import ClockBinding, clock_error, format_filter

if TYPE_CHECKING:
    from podcast_mcp.engines.ffmpeg.host import FFmpegSelf


@dataclass(frozen=True)
class InputPlan:
    leaves: list[SourceAudio]
    source_paths: list[Path]
    source_ranges: dict[Path, tuple[float, float]]
    seeks: dict[Path, MediaSeek]
    source_node_indices: list[int]

    def input_args(self, fill_args: list[str]) -> list[str]:
        args: list[str] = []
        for path, (_start, end) in self.source_ranges.items():
            args.extend([*self.seeks[path].input_args(end), "-i", str(path)])
        args.extend(fill_args)
        return args


@dataclass(frozen=True)
class DelayPin:
    filter_index: int
    inputs: str
    start_sec: float
    observed: str
    label: str


@dataclass
class RenderGraph:
    observing: bool
    filters: list[str] = field(default_factory=list)
    clock_names: list[str] = field(default_factory=list)
    bindings: dict[str, ClockBinding] = field(default_factory=dict)
    root_indices: dict[str, int] = field(default_factory=dict)
    automatic_filters: list[tuple[int, OffSpeakerAudio, int]] = field(default_factory=list)
    delays: list[DelayPin] = field(default_factory=list)
    next_label: int = 0

    def observer(self, name: str) -> str:
        if not self.observing:
            return ""
        self.clock_names.append(name)
        return f",ashowinfo@restore_{name}"

    def bind(self, name: str, output_label: str) -> None:
        if self.observing:
            index = len(self.filters) - 1
            self.bindings[name] = ClockBinding(name, index, output_label, name, index, output_label)

    def emit(self, inputs: str, operation: str) -> str:
        label = f"[node{self.next_label}]"
        self.next_label += 1
        self.filters.append(f"{inputs}{operation}{label}")
        return label


def plan_inputs(engine: FFmpegSelf, audio: Audio) -> InputPlan:
    leaves = sources(audio)
    source_paths = [leaf.path.resolve() for leaf in leaves]
    source_ranges: dict[Path, tuple[float, float]] = {}
    for path, seg in zip(source_paths, leaves, strict=True):
        start, end = source_ranges.get(path, (seg.src_start, seg.src_end))
        source_ranges[path] = (min(start, seg.src_start), max(end, seg.src_end))
    seeks = {
        path: MediaSeek.at(start, lead_sec=engine.audio_start_sec(path))
        for path, (start, _end) in source_ranges.items()
    }
    node_order = [node for node in postorder(audio) if not isinstance(node, MaskAudio)]
    source_node_indices = [i for i, node in enumerate(node_order) if isinstance(node, SourceAudio)]
    return InputPlan(leaves, source_paths, source_ranges, seeks, source_node_indices)


def build_graph(
    engine: FFmpegSelf,
    audio: Audio,
    plan: InputPlan,
    af_chain: str,
    *,
    crossfade_curve: str,
    requested_extent: RequestedExtent | None,
    observing: bool,
) -> tuple[RenderGraph, list[str]]:
    graph = RenderGraph(observing)
    forced = graph_rate(af_chain)
    channels, channel_filters = lane_channels(plan.source_ranges)
    _trim_leaves(graph, plan, _split_inputs(graph, plan, forced, channel_filters))
    src_labels = [f"[src{i}]" for i in range(len(plan.leaves))]
    fill_args = engine._mix_fills(
        plan.leaves,
        graph.filters,
        src_labels,
        source_paths=plan.source_paths,
        source_ranges=plan.source_ranges,
        channel_filters=channel_filters,
    )
    seg_labels = _shape_leaves(engine, graph, plan, src_labels)
    combined = _compile_nodes(
        engine,
        graph,
        audio,
        seg_labels,
        first_source=plan.source_paths[0] if plan.source_paths else None,
        crossfade_curve=crossfade_curve,
        forced_rate=forced,
        channels=channels,
    )
    final_chain = fit_to_rate(
        af_chain or "anull", lambda: [engine.probe(path).sample_rate for path in plan.source_ranges]
    )
    if requested_extent is not None:
        seconds = requested_extent.seconds
        final_chain += f",apad=whole_dur={seconds},atrim=duration={seconds}"
    graph.filters.append(f"{combined}{final_chain}{graph.observer('output')}[out]")
    return graph, fill_args


def _split_inputs(
    graph: RenderGraph, plan: InputPlan, forced_rate: int | None, channel_filters: dict[Path, str]
) -> list[str]:
    split_labels = [""] * len(plan.leaves)
    # A delay can stop FFmpeg from negotiating the forced rate back through atrim.
    # An explicit resample before trimming keeps each recording on the forced grid.
    resample = f"aresample={forced_rate}" if forced_rate else ""
    for input_index, path in enumerate(plan.source_ranges):
        shape = ",".join(filter(None, (channel_filters[path], resample)))
        segment_indices = [i for i, p in enumerate(plan.source_paths) if p == path]
        labels = [f"[src_in{input_index}_{i}]" for i in range(len(segment_indices))]
        if len(labels) > 1:
            head = f"{shape}," if shape else ""
            graph.filters.append(f"[{input_index}:a]{head}asplit={len(labels)}{''.join(labels)}")
        else:
            graph.filters.append(f"[{input_index}:a]{shape or 'anull'}{labels[0]}")
        for segment_index, label in zip(segment_indices, labels, strict=True):
            split_labels[segment_index] = label
    return split_labels


def _trim_leaves(graph: RenderGraph, plan: InputPlan, split_labels: list[str]) -> None:
    for i, seg in enumerate(plan.leaves):
        seek = plan.seeks[plan.source_paths[i]]
        graph.filters.append(
            f"{split_labels[i]}atrim=start={seek.offset(seg.src_start)}:"
            f"end={seek.offset(seg.src_end)},asetpts=PTS-STARTPTS{graph.observer(f'trim_{i}')}[src{i}]"
        )
        graph.bind(f"trim_{i}", f"[src{i}]")


def _leaf_fades(engine: FFmpegSelf, seg: SourceAudio) -> list[str]:
    dur = seg.src_end - seg.src_start
    stored_fades = seg.stored_fades
    if stored_fades is None:
        return engine._fade_chain(
            dur, seg.fade_in_sec, seg.fade_out_sec, seg.fade_in_curve, seg.fade_out_curve
        )
    chain = engine._fade_chain(dur, seg.fade_in_sec, 0.0, seg.fade_in_curve)
    chain.extend(["asettb=1/sr", f"asetpts=N+round({stored_fades.elapsed_sec}*SR)"])
    chain.extend(
        engine._fade_chain(
            stored_fades.whole_duration_sec,
            stored_fades.fade_in_sec,
            stored_fades.fade_out_sec,
            stored_fades.fade_in_curve,
            stored_fades.fade_out_curve,
        )
    )
    chain.append("asetpts=N")
    chain.extend(engine._fade_chain(dur, 0.0, seg.fade_out_sec, fade_out_curve=seg.fade_out_curve))
    return chain


def _shape_leaves(
    engine: FFmpegSelf, graph: RenderGraph, plan: InputPlan, src_labels: list[str]
) -> list[str]:
    seg_labels: list[str] = []
    source_rates: dict[Path, int] = {}
    for i, seg in enumerate(plan.leaves):
        path = plan.source_paths[i]
        chain = _leaf_fades(engine, seg)
        if seg.mute_spans:
            if path not in source_rates:
                source_rates[path] = engine.probe(path).sample_rate
            chain.extend(
                engine._mute_chain(
                    seg.src_end - seg.src_start,
                    seg.mute_spans,
                    sample_rate=source_rates[path],
                    source_start=seg.src_start,
                    origin=plan.seeks[path].first_sample(seg.src_start, source_rates[path]),
                )
            )
        if seg.gain_db:
            chain.append(f"volume={seg.gain_db}dB")
        body = ",".join(chain) if chain else "anull"
        node_index = plan.source_node_indices[i]
        graph.filters.append(f"{src_labels[i]}{body}{graph.observer(f'node_{node_index}')}[a{i}]")
        graph.bind(f"node_{node_index}", f"[a{i}]")
        graph.root_indices[f"[a{i}]"] = node_index
        seg_labels.append(f"[a{i}]")
    return seg_labels


def _compile_nodes(
    engine: FFmpegSelf,
    graph: RenderGraph,
    audio: Audio,
    seg_labels: list[str],
    *,
    first_source: Path | None,
    crossfade_curve: str,
    forced_rate: int | None,
    channels: int,
) -> str:
    leaf_labels = iter(seg_labels)
    node_labels: list[str] = []
    silence_rate: int | None = None
    node_index = 0
    for node in postorder(audio):
        match node:
            case SourceAudio():
                node_labels.append(next(leaf_labels))
            case OffSpeakerAudio():
                graph.automatic_filters.append((len(graph.filters), node, node_index))
                node_labels.append(
                    graph.emit(node_labels.pop(), "aeval=exprs='val(ch)*(1)':c=same")
                )
            case MaskAudio():
                node_labels.append(_mask_node(graph, node, node_labels))
            case SequenceAudio():
                labels = _take(node_labels, len(node.tail) + 1)
                node_labels.append(graph.emit("".join(labels), f"concat=n={len(labels)}:v=0:a=1"))
            case CrossfadeAudio():
                left, right = _take(node_labels, 2)
                node_labels.append(
                    graph.emit(
                        left + right,
                        f"acrossfade=d={node.overlap_sec}:c1={crossfade_curve}:c2={crossfade_curve}",
                    )
                )
            case MixAudio():
                child_labels = _take(node_labels, len(node.tail) + 1)
                node_labels.append(_mix_node(graph, node, child_labels, node_index))
            case SilenceAudio():
                if silence_rate is None:
                    silence_rate = (
                        engine.probe(first_source).sample_rate if first_source else 48_000
                    )
                node_labels.append(_silence_node(graph, node, silence_rate, channels))
            case VarispeedAudio():
                rate = forced_rate or engine.probe(sources(node.body)[0].path).sample_rate
                node_labels.append(graph.emit(node_labels.pop(), varispeed_filter(node, rate)))
        if not isinstance(node, MaskAudio):
            if not isinstance(node, SourceAudio) and graph.observing:
                node_labels.append(_observe_node(graph, node_labels.pop(), node_index))
            node_index += 1
    return node_labels[0]


def _take(labels: list[str], count: int) -> list[str]:
    taken = labels[-count:]
    del labels[-count:]
    return taken


def _observe_node(graph: RenderGraph, body_label: str, node_index: int) -> str:
    label = f"[clock_{node_index}]"
    graph.filters.append(f"{body_label}anull{graph.observer(f'node_{node_index}')}{label}")
    graph.bind(f"node_{node_index}", label)
    graph.root_indices[label] = node_index
    return label


def _mask_node(graph: RenderGraph, node: MaskAudio, node_labels: list[str]) -> str:
    if node.clock is None or node.first_source_frame is None or node.source_rate is None:
        raise clock_error()

    selected = "+".join(
        f"gte(n,{_mask_endpoint(start, node.source_rate, node.first_source_frame, node.source_transforms)})*lt(n,{_mask_endpoint(end, node.source_rate, node.first_source_frame, node.source_transforms)})"
        for start, end in node.windows
    )
    context = format_filter(node.clock.producer)
    consumer = format_filter(node.clock.consumer)
    body_label = node_labels.pop()
    body_index = graph.root_indices[body_label]
    mask_name = f"mask_{body_index}"
    masked = graph.emit(
        body_label,
        f"{context},aeval=exprs='val(ch)*(1-min(1,{selected}))':c=same,{context},{consumer}{graph.observer(mask_name)}",
    )
    binding = graph.bindings[f"node_{body_index}"]
    graph.bindings[binding.name] = ClockBinding(
        binding.name,
        binding.filter_index,
        binding.output_label,
        mask_name,
        len(graph.filters) - 1,
        masked,
    )
    graph.root_indices[masked] = body_index
    return masked


def _mix_node(graph: RenderGraph, node: MixAudio, child_labels: list[str], node_index: int) -> str:
    labels = []
    ats = (node.head, *node.tail)
    for child_index, (at, label) in enumerate(zip(ats, child_labels, strict=True)):
        if at.start_sec > 0:
            delay_name = f"delay_{node_index}_{child_index}"
            inputs, observed = label, graph.observer(delay_name)
            # Probe the negotiated rate with a placeholder, then pin the actual delay.
            label = graph.emit(
                inputs,
                f"adelay@pin_{len(graph.delays)}=1S:all=1,asetpts=N/SR/TB{observed}",
            )
            graph.delays.append(
                DelayPin(len(graph.filters) - 1, inputs, at.start_sec, observed, label)
            )
            graph.bind(delay_name, label)
        labels.append(label)
    if len(labels) == 1:
        return labels[0]
    return graph.emit(
        "".join(labels),
        f"amix=inputs={len(labels)}:duration=longest:normalize=0,asetpts=N/SR/TB,"
        "asetnsamples=n=1024:p=0",
    )


def _silence_node(graph: RenderGraph, node: SilenceAudio, rate: int, channels: int) -> str:
    layout = f"{channels}c"
    frames = int(node.duration_sec * rate)
    return graph.emit("", f"{_anullsrc(rate, layout)},atrim=end_sample={frames}")


def apply_automatic_gain(
    graph: RenderGraph,
    plan: InputPlan,
    formats: dict[str, ObservedAudio],
    consumers: dict[str, str],
) -> None:
    for filter_index, node, node_index in graph.automatic_filters:
        body_nodes = [child for child in postorder(node.body) if not isinstance(child, MaskAudio)]
        body_first = node_index - len(body_nodes)
        primary_index = next(
            body_first + i for i, child in enumerate(body_nodes) if child is node.primary
        )
        leaf_index = plan.source_node_indices.index(primary_index)
        if not (
            node.body is node.primary
            or (
                isinstance(node.body, MixAudio)
                and node.body.head.audio is node.primary
                and node.body.head.start_sec == 0
            )
        ):
            raise clock_error()
        trim_rate = formats[f"trim_{leaf_index}"].sample_rate
        origin = plan.seeks[plan.source_paths[leaf_index]].first_sample(
            node.primary.src_start, trim_rate
        )
        path_names = [f"trim_{leaf_index}", f"node_{primary_index}"]
        if node.body is not node.primary:
            path_names.append(f"node_{node_index - 1}")
        rates = [trim_rate]
        for name in path_names:
            rates.extend((formats[name].sample_rate, formats[consumers[name]].sample_rate))

        mapping = SourceFrameMapping(
            trim_rate,
            origin,
            tuple(FrameTransform(before, after) for before, after in pairwise(rates)),
        )
        gain = automatic_gain_expression(node.envelopes, mapping, node.bypass_windows)
        graph.filters[filter_index] = graph.filters[filter_index].replace(
            "val(ch)*(1)", f"val(ch)*({gain})"
        )
