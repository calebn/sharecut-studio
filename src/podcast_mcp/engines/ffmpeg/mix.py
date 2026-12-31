from __future__ import annotations

import logging
import re
import wave
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING

from podcast_mcp.engines import mix_spans, render_clock
from podcast_mcp.engines.ffmpeg import runtime
from podcast_mcp.engines.mastering import safety_limiter_af
from podcast_mcp.engines.media_seek import MediaSeek
from podcast_mcp.util.atomic_json import copy_file_atomic, write_text_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.parallel import FLOOR_CORES, run_parallel, spare_core_workers
from podcast_mcp.util.process import CalledProcessError, SpawnUnavailableError
from podcast_mcp.util.wav import long_wav_args, open_wav

if TYPE_CHECKING:
    from podcast_mcp.engines.ffmpeg.host import FFmpegSelf

log = logging.getLogger("podcast_mcp.engines.ffmpeg")

# Inputs of different rates never play together above this one.
MAX_SHARED_RATE = 48_000
# Above it, a track's rate adds nothing that anyone hears, only a bigger file.
MAX_RECORDED_RATE = 96_000
_EDGE_TAPER_SEC = 0.01


def logged_headroom_trim_db(true_peak_db: float | None, ceiling_db: float) -> float:
    """``headroom_trim_db``, logging when the mix is trimmed or peak inspection failed."""
    trim = headroom_trim_db(true_peak_db, ceiling_db)
    if true_peak_db is None:
        log.warning(
            "mix true peak not measured; peak inspection failed, applying safety limiter at %s dBTP to guard against clipping",
            ceiling_db,
        )
    elif trim < 0:
        log.info("mix peaks at %s dBTP; trimmed %s dB to %s dBTP", true_peak_db, trim, ceiling_db)
    return trim


def _anullsrc(rate: int, layout: str) -> str:
    return f"anullsrc=r={rate}:cl={layout}"


_SUMMARY_TRUE_PEAK_RE = re.compile(r"Peak:\s*(-inf|-?\d+(?:\.\d+)?)\s*dBFS")


def headroom_trim_db(true_peak_db: float | None, ceiling_db: float) -> float:
    """Gain (<= 0 dB) that brings a mix's true peak down to ``ceiling_db``; never boosts."""
    if true_peak_db is None:
        return 0.0
    return min(0.0, round(ceiling_db - true_peak_db, 2))


def shared_rate(rates: list[int]) -> int:
    """The rate inputs at ``rates`` play at together."""
    if len(set(rates)) == 1 and rates[0] <= MAX_RECORDED_RATE:
        return rates[0]
    return min(max(rates, default=MAX_SHARED_RATE), MAX_SHARED_RATE)


def _concat_list_entry(path: Path) -> str:
    """Format one ``file '...'`` line for the concat demuxer (quote-safe)."""
    resolved = str(path.resolve())
    if "\n" in resolved or "\r" in resolved:
        raise CodedValueError(
            f"media path must not contain newlines: {Path(resolved).name!r}. Rename the file so its path has no line break.",
            code="media_path_invalid",
        )
    # FFmpeg concat: escape embedded single quotes as '\''
    escaped = resolved.replace("'", r"'\''")
    return f"file '{escaped}'"


def _probe_duration_sec(eng: FFmpegSelf, path: Path) -> float | None:
    try:
        return eng.probe(path).duration_sec
    except (CalledProcessError, SpawnUnavailableError, OSError, ValueError):
        return None


def _build_sum_graph(
    eng: FFmpegSelf,
    track_wavs: list[tuple[Path, float]],
    tail: str | None,
    scratch: ExitStack,
    span: tuple[float, float | None] = (0.0, None),
    heads: list[str] | None = None,
) -> list[str]:
    """ffmpeg input + filtergraph args: each input at its gain, summed at unity (amix
    normalize=0, not 1/N), then ``tail`` (e.g. a trim or ebur128), ending at ``[out]``.

    ``span`` is the ``(start, end)`` seconds of every input to read; ``end`` None is EOF.
    A graph too long for the command line goes to a file that ``scratch`` owns.
    """
    start, end = span
    seek = MediaSeek.at(start, lead_sec=0.0)
    trim = f"atrim=start={seek.offset(start)},asetpts=PTS-STARTPTS," if start else ""
    inputs: list[str] = []
    filters: list[str] = []
    n = len(track_wavs)
    resolved_heads = (
        heads if heads is not None else eng._shared_format([wav for wav, _ in track_wavs])
    )
    suffix = f",{tail}" if tail else ""
    for i, (wav, gain_db) in enumerate(track_wavs):
        inputs.extend([*seek.input_args(end), "-i", str(wav)])
        label = f"{suffix}[out]" if n == 1 else f"[a{i}]"
        filters.append(f"[{i}:a]{trim}{resolved_heads[i]}volume={gain_db}dB{label}")
    if n > 1:
        mix_inputs = "".join(f"[a{i}]" for i in range(n))
        filters.append(f"{mix_inputs}amix=inputs={n}:duration=longest:normalize=0{suffix}[out]")
    return [
        *inputs,
        *render_clock.filter_complex_args(";".join(filters), scratch),
        "-map",
        "[out]",
    ]


def _measure_span_true_peak_db(
    eng: FFmpegSelf,
    track_wavs: list[tuple[Path, float]],
    span: tuple[float, float | None],
    *,
    taper_in: bool = False,
    taper_out: bool = False,
    heads: list[str] | None = None,
) -> float | None:
    """True peak (dBTP) of the unity sum over ``span``, measured on the float graph."""
    start, end = span
    dur = None if end is None else end - start
    fades: list[str] = []
    if taper_in and (dur is None or dur > 2 * _EDGE_TAPER_SEC):
        fades.append(f"afade=t=in:st=0:d={_EDGE_TAPER_SEC}")
    if taper_out and dur is not None and dur > 2 * _EDGE_TAPER_SEC:
        fades.append(f"afade=t=out:st={dur - _EDGE_TAPER_SEC:.6f}:d={_EDGE_TAPER_SEC}")
    tail = ",".join([*fades, "ebur128=peak=true"])
    with ExitStack() as stack:
        cmd = [
            eng.ffmpeg,
            "-hide_banner",
            "-nostats",
            *_build_sum_graph(eng, track_wavs, tail, stack, span, heads=heads),
            "-f",
            "null",
            "-",
        ]
        r = render_clock.spawn_or_too_long(
            runtime.run, cmd, check=True, capture_output=True, text=True
        )
    # FFmpeg may emit an empty summary while initializing the graph.
    peaks = _SUMMARY_TRUE_PEAK_RE.findall(r.stderr or "")
    return float(peaks[-1]) if peaks else None


class MixMixin:
    def join_audio_parts(self: FFmpegSelf, part_paths: list[Path], output_path: Path) -> Path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if not part_paths:
            raise CodedValueError(
                "no parts to join. Pass at least one part.", code="missing_argument"
            )
        if len(part_paths) == 1:
            copy_file_atomic(part_paths[0], output_path)
            return output_path
        heads = self._shared_format(part_paths)
        if any(heads):
            # The concat demuxer would play a part of another format at the wrong speed.
            graph = [f"[{i}:a]{head or 'anull,'}".rstrip(",") for i, head in enumerate(heads)]
            labels = [f"[p{i}]" for i in range(len(graph))]
            filters = [f"{part}{label}" for part, label in zip(graph, labels, strict=True)]
            filters.append(f"{''.join(labels)}concat=n={len(labels)}:v=0:a=1[out]")
            inputs = [arg for path in part_paths for arg in ("-i", str(path))]
            graph_args = ["-filter_complex", ";".join(filters), "-map", "[out]"]
            cmd = [self.ffmpeg, "-y", *inputs, *graph_args, "-acodec", "pcm_s16le"]
            runtime.run([*cmd, str(output_path)], check=True, capture_output=True)
            return output_path

        list_file = output_path.parent / f".concat_{output_path.stem}.txt"
        try:
            write_text_atomic(list_file, "\n".join(_concat_list_entry(p) for p in part_paths))
            cmd = [
                self.ffmpeg,
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(list_file),
                "-c",
                "copy",
                str(output_path),
            ]
            runtime.run(cmd, check=True, capture_output=True)
            return output_path
        finally:
            list_file.unlink(missing_ok=True)

    def concat_with_gap(
        self: FFmpegSelf,
        wav_a: Path,
        wav_b: Path,
        out: Path,
        *,
        gap_sec: float,
        rate: int,
        channels: int,
    ) -> Path:
        silence = out.with_name(f".{out.stem}_gap.wav")
        try:
            runtime.run(
                [
                    self.ffmpeg,
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    _anullsrc(rate, "mono" if channels <= 1 else "stereo"),
                    "-t",
                    f"{gap_sec:.6f}",
                    "-acodec",
                    "pcm_s16le",
                    str(silence),
                ],
                check=True,
                capture_output=True,
            )
            # Filter concat so mismatched layouts still join cleanly.
            cmd = [
                self.ffmpeg,
                "-y",
                "-i",
                str(wav_a),
                "-i",
                str(silence),
                "-i",
                str(wav_b),
                "-filter_complex",
                "[0:a][1:a][2:a]concat=n=3:v=0:a=1[out]",
                "-map",
                "[out]",
                "-acodec",
                "pcm_s16le",
                str(out),
            ]
            runtime.run(cmd, check=True, capture_output=True)
        finally:
            silence.unlink(missing_ok=True)
        return out

    def pad_end_silence(
        self: FFmpegSelf, input_path: Path, output_path: Path, duration_sec: float
    ) -> Path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        target = float(duration_sec)
        if target <= 0:
            raise CodedValueError(
                "duration_sec must be positive. Pass more than 0 seconds.", code="out_of_range"
            )
        cmd = [
            self.ffmpeg,
            "-y",
            "-i",
            str(input_path),
            "-af",
            f"apad=whole_dur={target}",
            "-t",
            f"{target}",
            str(output_path),
        ]
        runtime.run(cmd, check=True, capture_output=True)
        return output_path

    def apply_gain(self: FFmpegSelf, input_path: Path, output_path: Path, gain_db: float) -> Path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            self.ffmpeg,
            "-y",
            "-i",
            str(input_path),
            "-af",
            f"volume={gain_db}dB",
            str(output_path),
        ]
        runtime.run(cmd, check=True, capture_output=True)
        return output_path

    def _audio_format(self: FFmpegSelf, path: Path) -> tuple[int, int] | None:
        """``(sample rate, channel count)`` of a stem, or None when it can't be read."""
        try:
            with open_wav(path) as audio:
                return audio.getframerate(), audio.getnchannels()
        except (wave.Error, EOFError):
            if not path.is_file():
                return None
            try:
                probe = self.probe(path)
            except (CalledProcessError, SpawnUnavailableError, OSError, ValueError):
                return None
            return probe.sample_rate, probe.channels
        except OSError:
            return None

    def _shared_format(self: FFmpegSelf, paths: list[Path]) -> list[str]:
        """Per input, the filters that bring it to the format all of ``paths`` share.

        That is the highest sample rate, up to 48 kHz, and the most channels, mono or stereo,
        among them. A recording at 192 kHz would only make the episode's file four times as big.
        ``amix`` and ``concat`` would take the first input's instead, so one mono or 16 kHz
        voice first in the list would make a stereo 48 kHz episode the same. A mono input
        plays at its own level on both sides, as the preview plays it.
        """
        formats = [self._audio_format(path) for path in paths]
        known = [found for found in formats if found is not None]
        rate = shared_rate([rate for rate, _ in known])
        if len(set(known)) <= 1 and (not known or known[0][0] == rate):
            return [""] * len(paths)
        stereo = max(channels for _, channels in known) > 1
        heads = []
        for found in formats:
            own_rate, channels = found or (0, 0)
            head = "" if own_rate == rate else f"aresample={rate},"
            if stereo and channels == 1:
                head += "pan=stereo|c0=c0|c1=c0,"
            elif channels != (2 if stereo else 1):
                head += f"aformat=channel_layouts={'stereo' if stereo else 'mono'},"
            heads.append(head)
        return heads

    def _sum_graph(
        self: FFmpegSelf,
        track_wavs: list[tuple[Path, float]],
        tail: str | None,
        scratch: ExitStack,
        span: tuple[float, float | None] = (0.0, None),
    ) -> list[str]:
        """ffmpeg input + filtergraph args: each input at its gain, summed at unity (amix
        normalize=0, not 1/N), then ``tail`` (e.g. a trim or ebur128), ending at ``[out]``.

        ``span`` is the ``(start, end)`` seconds of every input to read; ``end`` None is EOF.
        A graph too long for the command line goes to a file that ``scratch`` owns.
        """
        return _build_sum_graph(self, track_wavs, tail, scratch, span)

    def _mix_sample_rate(self: FFmpegSelf, track_wavs: list[tuple[Path, float]]) -> int:
        """Sample rate of the mix graph (the one its inputs share, else 48 kHz)."""
        formats = [self._audio_format(path) for path, _ in track_wavs]
        return shared_rate([found[0] for found in formats if found is not None])

    def _sum_tracks(
        self: FFmpegSelf,
        track_wavs: list[tuple[Path, float]],
        output_path: Path,
        *,
        trim_db: float = 0.0,
        safety_ceiling_db: float | None = None,
    ) -> None:
        tail_parts: list[str] = []
        if trim_db:
            tail_parts.append(f"volume={trim_db}dB")
        if safety_ceiling_db is not None:
            rate = self._mix_sample_rate(track_wavs)
            tail_parts.append(safety_limiter_af(float(safety_ceiling_db), rate))
        tail = ",".join(tail_parts) if tail_parts else None
        with ExitStack() as stack:
            graph = self._sum_graph(track_wavs, tail, stack)
            cmd = [self.ffmpeg, "-y", *graph, *long_wav_args(output_path), str(output_path)]
            render_clock.spawn_or_too_long(runtime.run, cmd, check=True, capture_output=True)

    def _sum_true_peak_db(
        self: FFmpegSelf, track_wavs: list[tuple[Path, float]], span: tuple[float, float | None]
    ) -> float | None:
        """True peak (dBTP) of the unity sum over ``span``, measured on the float graph."""
        return _measure_span_true_peak_db(self, track_wavs, span)

    def silence(
        self: FFmpegSelf,
        output_path: Path,
        duration_sec: float,
        *,
        sample_rate: int = 48000,
        channels: int = 2,
    ) -> Path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        runtime.run(
            [
                self.ffmpeg,
                "-y",
                "-f",
                "lavfi",
                "-i",
                _anullsrc(sample_rate, f"{channels}c"),
                "-t",
                str(duration_sec),
                "-c:a",
                "pcm_s16le",
                str(output_path),
            ],
            check=True,
            capture_output=True,
        )
        return output_path

    def mix_tracks(
        self: FFmpegSelf,
        track_wavs: list[tuple[Path, float]],
        output_path: Path,
        *,
        peak_ceiling_db: float | None = None,
        trim_db: float | None = None,
        safety_ceiling_db: float | None = None,
    ) -> Path:
        """Sum tracks at unity after each one's gain (never 1/N).

        With ``peak_ceiling_db``, trim the whole mix by ``peak_trim_db`` so it peaks at or
        below the ceiling (never up); no intermediate file. When the true peak cannot be
        measured, a 4x-oversampled safety limiter at ``peak_ceiling_db`` guards against
        clipping. With ``trim_db``, sum at that trim instead: a window of a longer mix plays
        at the trim measured over all of it. ``safety_ceiling_db`` applies the same safety
        limiter on the ``trim_db`` path when peak inspection returned None.
        """
        if peak_ceiling_db is not None and trim_db is not None:
            raise CodedValueError(
                "pass peak_ceiling_db or trim_db, not both", code="invalid_arguments"
            )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if not track_wavs:
            raise CodedValueError(
                "no tracks to mix. Pass at least one track.", code="missing_argument"
            )
        if peak_ceiling_db is not None:
            ceiling = float(peak_ceiling_db)
            peak = self.mix_peak_db(track_wavs, ceiling)
            trim_db = logged_headroom_trim_db(peak, ceiling)
            if peak is None and safety_ceiling_db is None:
                safety_ceiling_db = ceiling
        if trim_db is None and safety_ceiling_db is None:
            wav, gain_db = track_wavs[0]
            if len(track_wavs) == 1 and self._shared_format([wav]) == [""]:
                if float(gain_db) == 0.0:
                    copy_file_atomic(wav, output_path)
                    return output_path
                return self.apply_gain(wav, output_path, float(gain_db))
            self._sum_tracks(track_wavs, output_path)
            return output_path
        self._sum_tracks(
            track_wavs,
            output_path,
            trim_db=trim_db or 0.0,
            safety_ceiling_db=safety_ceiling_db,
        )
        return output_path

    def mix_peak_db(
        self: FFmpegSelf, track_wavs: list[tuple[Path, float]], ceiling_db: float
    ) -> float | None:
        """True peak (dBTP) of the unity sum, or None when ffmpeg did not report one.

        Measures on the float graph (ebur128 to a null output), one span per worker in
        parallel. Prefers quiet-block splits (``mix_spans.quiet_spans``) and falls back
        on long dense spans to overlapping sub-spans with tapered internal cut edges.
        """
        workers = min(mix_spans.MAX_SPANS, spare_core_workers(FLOOR_CORES))
        spans = mix_spans.peak_spans(
            track_wavs,
            ceiling_db,
            count=workers,
            duration_fn=lambda path: _probe_duration_sec(self, path),
        )
        heads = self._shared_format([wav for wav, _ in track_wavs]) if len(spans) > 1 else None
        peaks = run_parallel(
            spans,
            lambda span: _measure_span_true_peak_db(
                self,
                track_wavs,
                (span.start, span.end),
                taper_in=span.taper_in,
                taper_out=span.taper_out,
                heads=heads,
            ),
            max_workers=workers,
        )
        return None if None in peaks else max(p for p in peaks if p is not None)

    def peak_trim_db(
        self: FFmpegSelf, track_wavs: list[tuple[Path, float]], ceiling_db: float
    ) -> float:
        """Gain (<= 0 dB) that brings the unity sum's true peak down to ``ceiling_db``."""
        return logged_headroom_trim_db(self.mix_peak_db(track_wavs, ceiling_db), ceiling_db)
