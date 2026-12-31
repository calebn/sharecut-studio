from __future__ import annotations

import math
import tempfile
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING

from podcast_mcp.engines.audio import (
    Audio,
    MuteEnvelope,
    OffSpeakerAudio,
    RequestedExtent,
    SourceAudio,
    edge_fades,
    postorder,
)
from podcast_mcp.engines.ffmpeg import runtime
from podcast_mcp.engines.ffmpeg.render_filters import (
    ENVELOPE_FRAME_SAMPLES,
    _afade_curve_option,
    _delay_filter,
    mute_gain_expression,
    track_filter_af,
)
from podcast_mcp.engines.ffmpeg.render_graph import (
    InputPlan,
    RenderGraph,
    apply_automatic_gain,
    build_graph,
    plan_inputs,
)
from podcast_mcp.engines.media_seek import MediaSeek
from podcast_mcp.engines.mono_downmix import fill_channels
from podcast_mcp.engines.render_clock import (
    configure_observers,
    filter_complex_args,
    negotiated_rates,
    observed_clock,
    spawn_or_too_long,
)
from podcast_mcp.models import (
    AutomationEnvelope,
    FadeCurve,
    ProcessingChain,
)
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.process import DEVNULL, CalledProcessError
from podcast_mcp.util.wav import long_wav_args

if TYPE_CHECKING:
    from podcast_mcp.engines.ffmpeg.host import FFmpegSelf


@dataclass(frozen=True)
class _RenderCommand:
    ffmpeg: str
    input_args: list[str]
    output_path: Path

    @property
    def input_paths(self) -> tuple[Path, ...]:
        return tuple(
            Path(self.input_args[i + 1])
            for i, option in enumerate(self.input_args)
            if option == "-i"
        )

    def argv(self, graph: RenderGraph, scratch: ExitStack | Path) -> list[str]:
        graph_args = filter_complex_args(";".join(graph.filters), scratch)
        return [
            self.ffmpeg,
            "-y",
            *self.input_args,
            *graph_args,
            "-map",
            "[out]",
            *long_wav_args(self.output_path),
            str(self.output_path),
        ]


def _pin_delays(engine: FFmpegSelf, graph: RenderGraph, input_paths: tuple[Path, ...]) -> None:
    if not graph.delays:
        return
    pinned = negotiated_rates(
        engine.ffmpeg,
        engine.ffprobe,
        graph.filters,
        input_paths,
        [f"adelay@pin_{k}" for k in range(len(graph.delays))],
    )
    for k, delay in enumerate(graph.delays):
        graph.filters[delay.filter_index] = (
            f"{delay.inputs}{_delay_filter(delay.start_sec, pinned[f'adelay@pin_{k}'])}"
            f"{delay.observed}{delay.label}"
        )


def _render_observed(
    engine: FFmpegSelf,
    command: _RenderCommand,
    graph: RenderGraph,
    plan: InputPlan,
    audio: Audio,
    clock_path: Path,
    *,
    partial: bool,
) -> None:
    clock_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".restore-clock-", dir=clock_path.parent) as directory:
        raw_graph = Path(directory) / "graph.json"
        stderr_path = Path(directory) / "stderr.log"
        formats, consumers = configure_observers(
            engine.ffmpeg,
            engine.ffprobe,
            graph.filters,
            command.input_paths,
            graph.bindings,
            graph.clock_names,
        )
        apply_automatic_gain(graph, plan, formats, consumers)
        cmd = command.argv(graph, Path(directory))
        observed_cmd = [
            cmd[0],
            "-print_graphs_file",
            str(raw_graph),
            "-print_graphs_format",
            "json",
            *cmd[1:],
        ]
        with stderr_path.open("wb") as stderr:
            result = spawn_or_too_long(runtime.run, observed_cmd, stdout=DEVNULL, stderr=stderr)
        if result.returncode:
            with stderr_path.open("rb") as error_stream:
                error_stream.seek(0, 2)
                error_stream.seek(max(0, error_stream.tell() - runtime.PCM_STDERR_TAIL_BYTES))
                raise CalledProcessError(
                    result.returncode, observed_cmd, stderr=error_stream.read()
                )
        clock = observed_clock(
            raw_graph,
            stderr_path,
            formats,
            consumers,
            tuple(plan.seeks[path].source_seek_us for path in plan.source_paths),
            tuple(plan.source_node_indices),
            command.output_path,
            audio,
            partial=partial,
        )
        write_json_atomic(clock_path, asdict(clock), compact=True)


class RenderMixin:
    def build_track_filter(
        self: FFmpegSelf,
        chain: ProcessingChain | None,
        envelope: AutomationEnvelope | None,
        *,
        timeline_origin_sec: float = 0.0,
    ) -> str:
        if not math.isfinite(timeline_origin_sec) or timeline_origin_sec < 0:
            raise CodedValueError(
                "timeline_origin_sec must be finite and nonnegative", code="invalid_arguments"
            )
        base = track_filter_af(chain)
        filters = [] if base == "anull" else [base]
        if envelope and envelope.points:
            expr = self._volume_expression(envelope, timeline_origin_sec=timeline_origin_sec)
            filters.append(f"asetnsamples=n={ENVELOPE_FRAME_SAMPLES}:p=0")
            filters.append(f"volume=volume='{expr}':eval=frame")
        if not filters:
            return "anull"
        return ",".join(filters)

    def _volume_expression(
        self: FFmpegSelf, envelope: AutomationEnvelope, *, timeline_origin_sec: float = 0.0
    ) -> str:
        pts = sorted(envelope.points, key=lambda p: p.time)
        if not pts:
            return "1"
        if len(pts) == 1:
            return str(pts[0].value)
        clock = "t" if timeline_origin_sec == 0 else f"(t+{timeline_origin_sec})"
        segments = []
        for left, right in pairwise(pts):
            if right.time == left.time:
                continue
            slope = (right.value - left.value) / (right.time - left.time)
            segments.append((right.time, f"{left.value}+({clock}-{left.time})*{slope}"))

        def tree(lo: int, hi: int) -> str:
            if hi - lo == 1:
                return segments[lo][1]
            mid = (lo + hi) // 2
            return f"if(lt({clock},{segments[mid - 1][0]}),{tree(lo, mid)},{tree(mid, hi)})"

        if not segments:
            return f"if(lt({clock},{pts[0].time}),{pts[0].value},{pts[-1].value})"
        return (
            f"if(lt({clock},{pts[0].time}),{pts[0].value},"
            f"if(lt({clock},{pts[-1].time}),{tree(0, len(segments))},{pts[-1].value}))"
        )

    def _fade_chain(
        self: FFmpegSelf,
        seg_duration: float,
        fade_in_sec: float,
        fade_out_sec: float,
        fade_in_curve: FadeCurve = FadeCurve.LINEAR,
        fade_out_curve: FadeCurve = FadeCurve.LINEAR,
    ) -> list[str]:
        parts: list[str] = []
        fade_in, fade_out = edge_fades(seg_duration, fade_in_sec, fade_out_sec)
        if fade_in > 0:
            parts.append(f"afade=t=in:st=0:d={fade_in}{_afade_curve_option(fade_in_curve)}")
        if fade_out > 0:
            st = max(0.0, seg_duration - fade_out)
            parts.append(f"afade=t=out:st={st}:d={fade_out}{_afade_curve_option(fade_out_curve)}")
        return parts

    def _mute_chain(
        self: FFmpegSelf,
        seg_duration: float,
        mute_spans: tuple[MuteEnvelope, ...],
        *,
        sample_rate: int,
        source_start: float = 0.0,
        origin: int = 0,
    ) -> list[str]:
        """Gain that ramps to zero over each region's fade-out and back over its fade-in.

        ``mute_spans`` are seconds after ``source_start``; ``origin`` is the source
        sample the segment's first output sample holds (``MediaSeek.first_sample``).
        They never overlap (``mute_regions.mute_spans_for_source_window``). A region
        too short for both fades is muted outright.
        """
        from podcast_mcp.engines.mute_regions import sample_mute_envelopes

        envelopes = sample_mute_envelopes(
            mute_spans, seg_duration, sample_rate, source_start=source_start, origin=origin
        )
        if not envelopes:
            return []
        expr = mute_gain_expression(envelopes)
        return [f"aeval=exprs='val(ch)*({expr})':c=same"]

    def render_timeline(
        self: FFmpegSelf,
        output_path: Path,
        audio: Audio,
        af_chain: str,
        *,
        crossfade_curve: str = "tri",
        requested_extent: RequestedExtent | None = None,
        clock_path: Path | None = None,
    ) -> Path:
        """Compile prepared audio with grouped bounded inputs and continuous track FX.

        Track FX run once over the assembled audio, so stateful filters (compressor, gate,
        de-esser, denoiser, loudnorm) do not reset at clip joins, which would audibly pump.
        """
        if clock_path is None and any(
            isinstance(node, OffSpeakerAudio) for node in postorder(audio)
        ):
            output_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(
                prefix=".off-speaker-clock-", dir=output_path.parent
            ) as directory:
                return self.render_timeline(
                    output_path,
                    audio,
                    af_chain,
                    crossfade_curve=crossfade_curve,
                    requested_extent=requested_extent,
                    clock_path=Path(directory) / "clock.json",
                )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        plan = plan_inputs(self, audio)
        graph, fill_args = build_graph(
            self,
            audio,
            plan,
            af_chain,
            crossfade_curve=crossfade_curve,
            requested_extent=requested_extent,
            observing=clock_path is not None,
        )
        command = _RenderCommand(self.ffmpeg, plan.input_args(fill_args), output_path)
        _pin_delays(self, graph, command.input_paths)
        if clock_path is None:
            with ExitStack() as stack:
                spawn_or_too_long(
                    runtime.run, command.argv(graph, stack), check=True, capture_output=True
                )
        else:
            _render_observed(
                self,
                command,
                graph,
                plan,
                audio,
                clock_path,
                partial=requested_extent is not None,
            )
        return output_path

    def _mix_fills(
        self: FFmpegSelf,
        leaves: list[SourceAudio],
        filters: list[str],
        src_labels: list[str],
        *,
        source_paths: list[Path],
        source_ranges: dict[Path, tuple[float, float]],
        channel_filters: dict[Path, str],
    ) -> list[str]:
        """Sum each segment's ``fill_path`` under it; returns the fill inputs' ffmpeg args.

        A fill input is a WAV on the audio-relative clock, so it is read through a lead-free
        ``MediaSeek`` over the same bounds and trimmed to the same range, and both land on
        the same samples. The sum is converted back to the media decoder's sample format, so
        where the fill is digital silence every later filter sees exactly the samples it would
        without the fill.
        """
        groups: dict[tuple[Path, Path], list[int]] = {}
        for i, seg in enumerate(leaves):
            if seg.fill_path is not None:
                groups.setdefault((seg.fill_path, source_paths[i]), []).append(i)
        first_input = len(source_ranges)
        args: list[str] = []
        formats: dict[Path, str | None] = {}
        for k, ((fill, media), indices) in enumerate(groups.items()):
            seek = MediaSeek.at(source_ranges[media][0], lead_sec=0.0)
            args.extend([*seek.input_args(source_ranges[media][1]), "-i", str(fill)])
            labels = [f"[fill_in{k}_{j}]" for j in range(len(indices))]
            split = f"asplit={len(labels)}" if len(labels) > 1 else ""
            shape = fill_channels(fill, media, channel_filters[media])
            splitter = ",".join(filter(None, (shape, split))) or "anull"
            filters.append(f"[{first_input + k}:a]{splitter}{''.join(labels)}")
            if media not in formats:
                formats[media] = self.probe(media).sample_fmt
            restore = f",aformat=sample_fmts={formats[media]}" if formats[media] else ""
            for i, label in zip(indices, labels, strict=True):
                seg = leaves[i]
                filters.append(
                    f"{label}atrim=start={seek.offset(seg.src_start)}:"
                    f"end={seek.offset(seg.src_end)},asetpts=PTS-STARTPTS[fill{i}]"
                )
                filters.append(
                    f"{src_labels[i]}[fill{i}]amix=inputs=2:normalize=0:duration=first"
                    f"{restore}[srcfill{i}]"
                )
                src_labels[i] = f"[srcfill{i}]"
        return args

    def filter_audio(
        self: FFmpegSelf,
        input_path: Path,
        output_path: Path,
        af: str,
        *,
        sample_rate: int | None = None,
        channels: int | None = None,
    ) -> Path:
        """Apply an FFmpeg audio filter graph, preserving rate/channels by default."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        probe = self.probe(input_path)
        out_rate = sample_rate if sample_rate is not None else probe.sample_rate
        out_ch = channels if channels is not None else probe.channels
        cmd = [
            self.ffmpeg,
            "-y",
            "-i",
            str(input_path),
            "-af",
            af,
            "-ar",
            str(out_rate),
            "-ac",
            str(out_ch),
            str(output_path),
        ]
        runtime.run(cmd, check=True, capture_output=True)
        return output_path

    def generate_tone(
        self: FFmpegSelf,
        dest: Path,
        *,
        duration_sec: float,
        freq_hz: float = 220.0,
        sample_rate: int = 48000,
        gain_db: float = 0.0,
    ) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            self.ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={freq_hz}:duration={duration_sec}",
            "-ar",
            str(sample_rate),
            "-ac",
            "1",
        ]
        if gain_db != 0.0:
            cmd.extend(["-af", f"volume={gain_db}dB"])
        cmd.append(str(dest))
        runtime.run(cmd, check=True, capture_output=True)
        return dest
