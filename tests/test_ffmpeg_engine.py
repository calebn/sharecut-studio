from __future__ import annotations

import errno
import json
import subprocess
import wave
from pathlib import Path
from struct import unpack
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from ffmpeg_in_process_support import desktop_ffmpeg
from podcast_mcp.engines import effect_filters
from podcast_mcp.engines.ffmpeg import AudioProbe, FFmpegEngine, runtime
from podcast_mcp.engines.ffmpeg.diagnostics import (
    PlotAnnotationUnavailableError,
    _annotate_vf,
)
from podcast_mcp.engines.ffmpeg.render_filters import _effect_filter, track_filter_af
from podcast_mcp.engines.mastering import LoudnormPlan
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    Track,
    TrackRole,
)
from podcast_mcp.util.binaries import FFmpegPair
from podcast_mcp.util.coded_error import CodedValueError


@pytest.mark.parametrize(
    ("effect", "params", "expected"),
    [
        ("highpass", {"frequency": 100}, "highpass=f=100"),
        (
            "acompressor",
            {"makeup_db": 2},
            "acompressor=threshold=-18dB:ratio=3:attack=15:release=150:makeup=1.25893",
        ),
        ("loudnorm", {}, "loudnorm=I=-16:TP=-1.5:LRA=11"),
        (
            "afftdn",
            {},
            "apad=pad_dur=0.025,afftdn=nr=12:nf=-25,atrim=start=0.025,asetpts=PTS-0.025/TB",
        ),
        ("bandreject", {}, "bandreject=f=6500:width_type=h:w=3000"),
        ("deesser", {}, "deesser=i=0.5:f=0.5"),
        ("agate", {}, "agate=threshold=-30dB:range=-20dB:attack=5:release=50"),
        ("equalizer", {}, "equalizer=f=1000:t=q:w=1.0:g=0"),
        ("unknown", {}, None),
    ],
)
def test_extracted_effect_filter_exact_contract(effect, params, expected):
    assert _effect_filter(ProcessingEffect(effect=effect, params=params)) == expected


def test_track_filter_af_is_what_the_engine_renders_without_automation():
    effects = [
        ProcessingEffect(effect="highpass", params={"frequency": 80}),
        ProcessingEffect(effect="unknown"),
        ProcessingEffect(effect="deesser", bypass=True),
        ProcessingEffect(effect="afftdn"),
    ]
    for chain in (
        None,
        ProcessingChain(track_id="t", effects=[]),
        ProcessingChain(track_id="t", effects=effects),
    ):
        assert track_filter_af(chain) == FFmpegEngine().build_track_filter(chain, None)
    assert track_filter_af(None) == "anull"
    rendered = track_filter_af(ProcessingChain(track_id="t", effects=effects))
    assert "highpass" in rendered and "afftdn" in rendered and "deesser" not in rendered


@desktop_ffmpeg("probes real media metadata")
def test_probe_sample_wav(sample_wav: Path):
    eng = FFmpegEngine()
    ok, _ = eng.check_available()
    if not ok:
        pytest.skip("ffmpeg not available")
    probe = eng.probe(sample_wav)
    assert probe.duration_sec > 1.0
    assert probe.sample_rate >= 8000


def test_probe_untrusted_adds_protocol_whitelist(tmp_path: Path):
    eng = FFmpegEngine()
    fake = {
        "streams": [{"codec_type": "audio", "sample_rate": "48000", "channels": 1}],
        "format": {"duration": "1.0"},
    }
    with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
        run.return_value = MagicMock(stdout=json.dumps(fake), returncode=0)
        eng.probe(tmp_path / "x.wav", untrusted=True)
    cmd = run.call_args[0][0]
    assert "-protocol_whitelist" in cmd
    assert "file,crypto,data" in cmd


def test_probe_keeps_estimated_container_duration_when_packet_scan_fails(tmp_path: Path):
    eng = FFmpegEngine()
    fake = {
        "streams": [
            {"codec_type": "audio", "sample_rate": "8000", "channels": 1, "duration": "N/A"}
        ],
        "format": {"duration": "7.0"},
    }
    with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
        run.return_value = MagicMock(stdout=json.dumps(fake), stderr="", returncode=0)
        probe = eng.probe(tmp_path / "offset.mka")
    assert probe.duration_sec == 7.0
    assert probe.audio_duration_sec is None
    assert probe.duration_estimated is True


def test_build_track_filter_highpass_and_compressor():
    eng = FFmpegEngine()
    chain = ProcessingChain(
        track_id="host",
        effects=[
            ProcessingEffect(effect="highpass", params={"frequency": 100}),
            ProcessingEffect(
                effect="acompressor",
                params={
                    "threshold_db": -20,
                    "ratio": 2,
                    "attack_ms": 12,
                    "release_ms": 180,
                    "makeup_db": 2,
                },
            ),
        ],
    )
    filt = eng.build_track_filter(chain, None)
    assert "highpass" in filt
    assert "acompressor=threshold=-20dB:ratio=2:attack=12:release=180:makeup=1.25893" in filt


def test_build_track_filter_compressor_omits_zero_makeup():
    eng = FFmpegEngine()
    chain = ProcessingChain(
        track_id="host",
        effects=[
            ProcessingEffect(
                effect="acompressor",
                params={"threshold_db": -18, "ratio": 3, "makeup_db": 0},
            ),
        ],
    )
    filt = eng.build_track_filter(chain, None)
    assert "acompressor=threshold=-18dB:ratio=3:attack=15:release=150" in filt
    assert "makeup=" not in filt


def test_compressor_makeup_db_validation_bounds_and_linear_conversion():
    from podcast_mcp.engines.effect_filters import format_effect, validate_effect_params

    assert validate_effect_params("acompressor", {"makeup_db": 0})["makeup_db"] == 0
    assert validate_effect_params("acompressor", {"makeup_db": 36})["makeup_db"] == 36
    with pytest.raises(CodedValueError) as caught:
        validate_effect_params("acompressor", {"makeup_db": 37})
    assert caught.value.code == "invalid_effect_params"

    rendered_half = format_effect("acompressor", {"makeup_db": 0.5})
    assert rendered_half is not None
    assert ":makeup=1.05925" in rendered_half
    rendered_six = format_effect("acompressor", {"makeup_db": 6.0})
    assert rendered_six is not None
    assert ":makeup=1.99526" in rendered_six


def test_build_track_filter_skips_bypassed():
    eng = FFmpegEngine()
    chain = ProcessingChain(
        track_id="host",
        effects=[
            ProcessingEffect(effect="highpass", params={"frequency": 100}),
            ProcessingEffect(
                effect="acompressor",
                params={"threshold_db": -20, "ratio": 2},
                bypass=True,
            ),
        ],
    )
    filt = eng.build_track_filter(chain, None)
    assert "highpass" in filt
    assert "acompressor" not in filt


def test_build_track_filter_all_bypassed_is_anull():
    eng = FFmpegEngine()
    chain = ProcessingChain(
        track_id="host",
        effects=[
            ProcessingEffect(effect="highpass", params={"frequency": 80}, bypass=True),
        ],
    )
    assert eng.build_track_filter(chain, None) == "anull"


def test_build_track_filter_envelope():
    eng = FFmpegEngine()
    env = AutomationEnvelope(
        track_id="music",
        points=[
            AutomationPoint(id="test-point-0", time=0.0, value=0.0),
            AutomationPoint(id="test-point-1", time=1.0, value=1.0),
        ],
    )
    filt = eng.build_track_filter(None, env)
    assert "volume" in filt


@desktop_ffmpeg("writes gained PCM")
def test_apply_gain(sample_wav: Path, tmp_path: Path):
    eng = FFmpegEngine()
    ok, _ = eng.check_available()
    if not ok:
        pytest.skip("ffmpeg not available")
    out = tmp_path / "gain.wav"
    eng.apply_gain(sample_wav, out, -3.0)
    assert out.is_file()


@pytest.mark.parametrize(
    "failure",
    [
        FileNotFoundError("missing"),
        PermissionError("denied"),
        subprocess.TimeoutExpired("ffmpeg", 10),
    ],
)
@desktop_ffmpeg("walks subprocess binary availability failures")
def test_check_available_failure_paths(failure):
    engine = FFmpegEngine()
    with patch("podcast_mcp.util.binaries.run", side_effect=failure):
        ok, message = engine.check_available()
    assert ok is False
    assert "Cannot run" in message
    assert "9.0.2" in message


@desktop_ffmpeg("reads the desktop version response")
def test_check_available_handles_empty_version_output():
    engine = FFmpegEngine()
    with patch("podcast_mcp.util.binaries.run", return_value=MagicMock(returncode=0, stdout="")):
        ok, message = engine.check_available()
    assert ok is False
    assert "did not report a numeric" in message


@desktop_ffmpeg("changes the admitted desktop pair")
def test_check_available_refreshes_live_pair_after_cached_probe_failure():
    engine = FFmpegEngine()
    with patch("podcast_mcp.util.binaries.run", side_effect=FileNotFoundError("missing")) as run:
        ok, message = engine.check_available()
    assert ok is False
    assert "Cannot run" in message
    run.assert_called_once()

    def report_version(command, **_kwargs):
        executable = Path(command[0]).name
        return MagicMock(returncode=0, stdout=f"{executable} version 9.0.2\n")

    with patch("podcast_mcp.util.binaries.run", side_effect=report_version) as run:
        ok, message = engine.check_available()
    assert ok is True
    assert message == "FFmpeg/FFprobe 9.0.2"
    assert run.call_count == 2


@pytest.mark.parametrize("untrusted", [False, True])
def test_probe_parsed_from_json(tmp_path: Path, untrusted: bool):
    eng = FFmpegEngine()
    wav = tmp_path / "x.wav"
    wav.write_bytes(b"x")
    payload = {
        "format": {"duration": "3.5"},
        "streams": [
            {"codec_type": "video"},
            {"codec_type": "audio", "sample_rate": "44100", "channels": 2},
        ],
    }
    with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
        run.return_value = MagicMock(stdout=json.dumps(payload), returncode=0)
        probe = eng.probe(wav, untrusted=untrusted)
    assert run.call_args.kwargs == {
        "capture_output": True,
        "text": True,
        "check": True,
        "timeout": 120.0,
    }
    assert probe.duration_sec == 3.5
    assert probe.sample_rate == 44100
    assert probe.channels == 2


@pytest.mark.parametrize("untrusted", [False, True])
def test_probe_metadata_timeout_propagates(tmp_path: Path, untrusted: bool):
    failure = subprocess.TimeoutExpired("ffprobe", 120.0)
    with patch("podcast_mcp.engines.ffmpeg.runtime.run", side_effect=failure):
        with pytest.raises(subprocess.TimeoutExpired) as caught:
            FFmpegEngine().probe(tmp_path / "x.wav", untrusted=untrusted)
    assert caught.value is failure


def test_build_track_filter_all_effects_and_anull():
    eng = FFmpegEngine()
    chain = ProcessingChain(
        track_id="host",
        effects=[
            ProcessingEffect(effect="loudnorm", params={"integrated_lufs": -14}),
            ProcessingEffect(effect="afftdn", params={"nr": 10, "nf": -20}),
            ProcessingEffect(effect="bandreject", params={"f": 7000, "w": 2000}),
            ProcessingEffect(
                effect="agate",
                params={
                    "threshold_db": -28,
                    "range_db": -18,
                    "attack_ms": 4,
                    "release_ms": 40,
                },
            ),
            ProcessingEffect(
                effect="equalizer",
                params={"f": 2000, "t": "h", "w": 2.0, "g": 3},
            ),
        ],
    )
    filt = eng.build_track_filter(chain, None)
    assert "loudnorm" in filt
    assert "afftdn" in filt
    assert "bandreject" in filt
    assert "agate" in filt
    assert "equalizer" in filt
    assert eng.build_track_filter(None, None) == "anull"


def test_volume_expression_variants():
    eng = FFmpegEngine()
    assert eng._volume_expression(AutomationEnvelope(track_id="m", points=[])) == "1"
    flat = AutomationEnvelope(
        track_id="m",
        points=[AutomationPoint(id="test-point-2", time=1.0, value=0.5)],
    )
    assert eng._volume_expression(flat) == "0.5"
    overlap = AutomationEnvelope(
        track_id="m",
        points=[
            AutomationPoint(id="test-point-3", time=0.0, value=0.0),
            AutomationPoint(id="test-point-4", time=0.0, value=1.0),
            AutomationPoint(id="test-point-5", time=2.0, value=1.0),
        ],
    )
    expr = eng._volume_expression(overlap)
    assert "if(lt(t,2.0)" in expr


def _paren_depth(expr: str) -> int:
    depth = peak = 0
    for ch in expr:
        depth += ch == "("
        peak = max(peak, depth)
        depth -= ch == ")"
    return peak


def _eval_gain(expr: str, t: float) -> float:
    import re

    def lt(a: float, b: float) -> float:
        return 1.0 if a < b else 0.0

    def iff(c: float, a: float, b: float) -> float:
        return a if c else b

    code = re.sub(r"\bif\(", "iff(", expr)
    return eval(code, {"lt": lt, "iff": iff, "t": t})


def test_volume_expression_many_points_is_shallow_and_exact():
    eng = FFmpegEngine()
    points = [
        AutomationPoint(id=f"p{i}", time=float(i), value=1.0 if i % 2 == 0 else 0.125)
        for i in range(2000)
    ]
    envelope = AutomationEnvelope(track_id="m", points=points)
    expr = eng._volume_expression(envelope)
    assert _paren_depth(expr) < 60
    for t in (-1.0, 0.0, 0.25, 1.0, 1.5, 777.3, 1998.9, 1999.0, 5000.0):
        expected = (
            points[0].value
            if t < 0
            else points[-1].value
            if t >= 1999.0
            else (
                points[int(t)].value
                + (t - int(t)) * (points[int(t) + 1].value - points[int(t)].value)
            )
        )
        assert _eval_gain(expr, t) == pytest.approx(expected)


def test_track_filter_with_envelope_uses_small_frames():
    eng = FFmpegEngine()
    envelope = AutomationEnvelope(
        track_id="m",
        points=[
            AutomationPoint(id="a", time=0.0, value=1.0),
            AutomationPoint(id="b", time=1.0, value=0.5),
        ],
    )
    filt = eng.build_track_filter(None, envelope)
    assert filt.startswith("asetnsamples=n=256:p=0,volume=")


@desktop_ffmpeg("renders PCM and verifies the applied filter")
def test_render_timeline_single_segment_applies_fx_once(sample_wav: Path, tmp_path: Path):
    from podcast_mcp.engines.audio import SourceAudio

    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    out = tmp_path / "one.wav"
    commands: list[str] = []
    import podcast_mcp.engines.ffmpeg as ff

    real_run = ff.runtime.run

    def capture_run(cmd, *args, **kwargs):
        commands.append(" ".join(str(x) for x in cmd))
        return real_run(cmd, *args, **kwargs)

    with (
        patch.object(FFmpegEngine, "audio_start_sec", return_value=0.0),
        patch.object(ff.runtime, "run", side_effect=capture_run),
    ):
        eng.render_timeline(
            out,
            SourceAudio(sample_wav, 0.0, 0.5, fade_in_sec=0.05, fade_out_sec=0.05),
            "highpass=f=80",
        )
    assert len(commands) == 1
    assert "atrim=start=0.000000:end=0.500000" in commands[0]
    assert "highpass=f=80[out]" in commands[0]
    assert out.is_file()


def test_mix_tracks_empty_and_single(tmp_path: Path):
    source = tmp_path / "sample.wav"
    eng = FFmpegEngine()
    with pytest.raises(ValueError, match="no tracks"):
        eng.mix_tracks([], tmp_path / "mix.wav")

    source.write_bytes(b"solo wav")
    out = tmp_path / "solo.wav"
    result = eng.mix_tracks([(source, 0.0)], out)
    assert result == out
    assert out.read_bytes() == b"solo wav"


def test_mix_tracks_single_applies_gain(tmp_path: Path):
    source = tmp_path / "sample.wav"
    eng = FFmpegEngine()
    out = tmp_path / "solo_gain.wav"
    with patch.object(eng, "apply_gain", return_value=out) as apply_gain:
        result = eng.mix_tracks([(source, -6.0)], out)
    assert result == out
    apply_gain.assert_called_once_with(source, out, -6.0)


def test_export_audio_options(tmp_path: Path):
    source = tmp_path / "sample.wav"
    eng = FFmpegEngine()
    out = tmp_path / "out.ogg"
    with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
        run.return_value = MagicMock(returncode=0)
        eng.export_audio(
            source,
            out,
            codec="libvorbis",
            format="ogg",
            bitrate_kbps=96,
            sample_rate=22050,
            channels=2,
            metadata={"title": "test"},
            extra_args=["-vn"],
        )
    cmd = run.call_args[0][0]
    assert "-f" in cmd and "ogg" in cmd
    assert "-codec:a" in cmd
    assert "-b:a" in cmd and "96k" in cmd
    assert "-ar" in cmd and "22050" in cmd
    assert "-ac" in cmd and "2" in cmd
    assert any("title=test" in arg for arg in cmd)
    assert "-vn" in cmd


@desktop_ffmpeg("encodes and decodes real media")
def test_real_wav_and_mp3_exports_decode(tmp_path: Path) -> None:
    engine = FFmpegEngine()
    source = tmp_path / "source.wav"
    samples = np.sin(2 * np.pi * 440 * np.arange(24_000) / 48_000) * 0.25
    pcm = np.rint(samples * 32767).astype("<i2")
    with wave.open(str(source), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(48_000)
        stream.writeframes(pcm.tobytes())

    wav_export = tmp_path / "export.wav"
    mp3_export = tmp_path / "export.mp3"
    engine.export_audio(source, wav_export, codec="pcm_s16le")
    engine.export_mp3(source, mp3_export, bitrate_kbps=128)

    for exported in (wav_export, mp3_export):
        sample_rate, channels, chunks = engine.stream_pcm_f32(exported)
        decoded = np.concatenate(list(chunks))
        assert sample_rate == 48_000
        assert channels == 1
        assert 23_000 <= decoded.shape[0] <= 25_000
        assert np.isfinite(decoded).all()
        assert 0.15 <= np.sqrt(np.mean(decoded**2)) <= 0.19


_SUMMARY_LINE = "[Parsed_ebur128_0 @ 0x1] Summary:"


def test_measure_loudness_patterns(tmp_path: Path):
    eng = FFmpegEngine()
    wav = tmp_path / "x.wav"
    wav.write_bytes(b"x")

    with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
        run.return_value = MagicMock(
            stderr=f"{_SUMMARY_LINE}\n  I:         -18.2 LUFS\n", returncode=0
        )
        assert eng.measure_loudness(wav) == pytest.approx(-18.2)

    with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
        run.return_value = MagicMock(
            stderr=f"{_SUMMARY_LINE}\nIntegrated loudness: -20.5 LUFS", returncode=0
        )
        assert eng.measure_loudness(wav) == pytest.approx(-20.5)

    with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
        run.return_value = MagicMock(stderr="no loudness", returncode=0)
        assert eng.measure_loudness(wav) is None


_LOUDNORM_JSON_STDERR = """
[Parsed_loudnorm_0 @ 0x0]
{
    "input_i" : "-23.71",
    "input_tp" : "-6.54",
    "input_lra" : "18.86",
    "input_thresh" : "-34.24",
    "output_i" : "-16.02",
    "output_tp" : "-1.50",
    "output_lra" : "8.00",
    "output_thresh" : "-26.42",
    "normalization_type" : "dynamic",
    "target_offset" : "-0.02"
}
"""


_EBUR128_SUMMARY = (
    f"{_SUMMARY_LINE}\n\n  Integrated loudness:\n    I:         -23.7 LUFS\n"
    "    Threshold: -34.2 LUFS\n\n"
    "  Loudness range:\n    LRA:        18.9 LU\n\n  True peak:\n    Peak:       -6.5 dBFS\n"
)


def test_loudnorm_input_stats_from_ebur128(tmp_path: Path, caplog):
    eng = FFmpegEngine()
    wav = tmp_path / "x.wav"
    wav.write_bytes(b"x")
    with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
        run.return_value = MagicMock(stderr=_EBUR128_SUMMARY, returncode=0)
        stats = eng.loudnorm_input_stats(wav)
    assert stats == {
        "input_i": -23.7,
        "input_tp": -6.5,
        "input_lra": 18.9,
        "input_thresh": -34.2,
        "target_offset": 0.0,
    }
    with (
        patch("podcast_mcp.engines.ffmpeg.runtime.run") as run,
        caplog.at_level("WARNING", logger="podcast_mcp.engines.ffmpeg"),
    ):
        run.return_value = MagicMock(
            stderr=_EBUR128_SUMMARY.replace("    Threshold: -34.2 LUFS\n", ""),
            stdout="",
            returncode=0,
        )
        assert eng.loudnorm_input_stats(wav) is None
    assert "integrated_threshold_lufs" in caplog.text
    assert "single-pass" in caplog.text


def test_measure_loudness_blocks_warns_on_a_failed_run(tmp_path: Path, caplog):
    eng = FFmpegEngine()
    wav = tmp_path / "x.wav"
    wav.write_bytes(b"x")
    with (
        patch("podcast_mcp.engines.ffmpeg.runtime.run") as run,
        caplog.at_level("WARNING", logger="podcast_mcp.engines.ffmpeg"),
    ):
        run.return_value = MagicMock(stderr="Invalid argument", stdout="", returncode=1)
        assert eng.measure_loudness_blocks(wav, af="bogus") == []
    assert "exit 1" in caplog.text


def test_measure_loudness_blocks_warns_when_no_blocks_parse(tmp_path: Path, caplog):
    eng = FFmpegEngine()
    wav = tmp_path / "x.wav"
    wav.write_bytes(b"x")
    with (
        patch("podcast_mcp.engines.ffmpeg.runtime.run") as run,
        caplog.at_level("WARNING", logger="podcast_mcp.engines.ffmpeg"),
    ):
        run.return_value = MagicMock(stderr="garbage", returncode=0)
        assert eng.measure_loudness_blocks(wav) == []
    assert "no momentary blocks" in caplog.text


def test_progress_seconds():
    from podcast_mcp.engines.ffmpeg.runtime import _progress_seconds

    assert _progress_seconds("out_time_us=1500000") == 1.5
    assert _progress_seconds("out_time_ms=2000000") == 2.0
    assert _progress_seconds("out_time_us=N/A") is None
    assert _progress_seconds("progress=end") is None


def test_measure_loudness_full_parses_summary(tmp_path: Path):
    eng = FFmpegEngine()
    wav = tmp_path / "x.wav"
    wav.write_bytes(b"x")
    summary = (
        f"{_SUMMARY_LINE}\n\n  Integrated loudness:\n    I:         -16.0 LUFS\n\n"
        "  Loudness range:\n    LRA:         7.0 LU\n\n  True peak:\n    Peak:       -1.4 dBFS\n"
    )
    with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
        run.return_value = MagicMock(stderr=summary, returncode=0)
        result = eng.measure_loudness_full(wav)
    assert result == {
        "integrated_lufs": -16.0,
        "true_peak_db": -1.4,
        "lra": 7.0,
        "integrated_threshold_lufs": None,
    }
    cmd = run.call_args[0][0]
    af = cmd[cmd.index("-af") + 1]
    assert "peak=true" in af, "ebur128 must request peak=true or no True peak section is printed"
    assert "astats" not in af


@pytest.mark.parametrize("progress", [False, True])
def test_measure_loudness_full_discards_summary_from_failed_run(tmp_path: Path, progress: bool):
    eng = FFmpegEngine()
    wav = tmp_path / "x.wav"
    if progress:

        def failed_run(*_args, check=True, **_kwargs):
            if check:
                raise subprocess.CalledProcessError(1, [eng.ffmpeg], stderr=_EBUR128_SUMMARY)
            return _EBUR128_SUMMARY

        with patch.object(eng, "_run_with_progress", side_effect=failed_run):
            assert eng.measure_loudness_full(wav, on_progress=lambda *_: None, total_sec=2) is None
    else:
        with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
            run.return_value = subprocess.CompletedProcess([], 1, stderr=_EBUR128_SUMMARY)
            assert eng.measure_loudness_full(wav) is None


def test_measure_loudness_full_returns_none_without_integrated(tmp_path: Path):
    eng = FFmpegEngine()
    wav = tmp_path / "x.wav"
    wav.write_bytes(b"x")
    with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
        run.return_value = MagicMock(stderr="nothing useful", returncode=0)
        assert eng.measure_loudness_full(wav) is None


def test_measure_loudness_full_reports_progress(tmp_path: Path):
    eng = FFmpegEngine()
    wav = tmp_path / "x.wav"
    wav.write_bytes(b"x")
    summary = (
        f"{_SUMMARY_LINE}\n\n  Integrated loudness:\n    I:         -16.0 LUFS\n\n"
        "  Loudness range:\n    LRA:         7.0 LU\n\n  True peak:\n    Peak:       -1.4 dBFS\n"
    )
    cb = MagicMock()
    with (
        patch.object(
            eng,
            "probe",
            return_value=AudioProbe(
                duration_sec=3.0,
                sample_rate=44100,
                channels=1,
                audio_start_sec=0.0,
                rebases_audio_reads=False,
            ),
        ),
        patch.object(eng, "_run_with_progress", return_value=summary) as run_with_progress,
    ):
        result = eng.measure_loudness_full(wav, on_progress=cb)
    assert result == {
        "integrated_lufs": -16.0,
        "true_peak_db": -1.4,
        "lra": 7.0,
        "integrated_threshold_lufs": None,
    }
    assert run_with_progress.call_args.kwargs["total_sec"] == 3.0
    assert run_with_progress.call_args.kwargs["check"] is True
    run_with_progress.call_args.kwargs["on_progress"](1.0, 3.0)
    cb.assert_called_once_with(1.0, 3.0)


@pytest.mark.parametrize(
    "error", [subprocess.CalledProcessError(7, ["callback"]), RuntimeError("cancel")]
)
def test_measure_loudness_full_preserves_callback_errors(tmp_path: Path, error: Exception):
    eng = FFmpegEngine()

    def callback(*_args):
        raise error

    def progress_run(*_args, on_progress, **_kwargs):
        on_progress(1.0, 2.0)

    with patch.object(eng, "_run_with_progress", side_effect=progress_run):
        with pytest.raises(type(error)) as caught:
            eng.measure_loudness_full(tmp_path / "x.wav", on_progress=callback, total_sec=2)
    assert caught.value is error


def test_measure_loudness_full_uses_given_total_without_probing(tmp_path: Path):
    eng = FFmpegEngine()
    wav = tmp_path / "x.wav"
    wav.write_bytes(b"x")
    with (
        patch.object(eng, "probe") as probe,
        patch.object(eng, "_run_with_progress", return_value="") as run_with_progress,
    ):
        assert eng.measure_loudness_full(wav, on_progress=MagicMock(), total_sec=7.5) is None
    probe.assert_not_called()
    assert run_with_progress.call_args.kwargs["total_sec"] == 7.5


def test_master_loudness_probes_input_once_for_both_passes(tmp_path: Path):
    eng = FFmpegEngine()
    src = tmp_path / "premix.wav"
    src.write_bytes(b"x")
    out = tmp_path / "mastered.wav"
    with (
        patch.object(
            eng,
            "probe",
            return_value=AudioProbe(
                duration_sec=2.0,
                sample_rate=48000,
                channels=2,
                audio_start_sec=0.0,
                rebases_audio_reads=False,
            ),
        ) as probe,
        patch.object(
            eng, "_run_with_progress", side_effect=[_EBUR128_SUMMARY, _LOUDNORM_JSON_STDERR]
        ) as rwp,
    ):
        eng.master_loudness(
            src,
            out,
            integrated_lufs=-20.0,
            true_peak_db=-1.5,
            on_progress=MagicMock(),
            on_measure_progress=MagicMock(),
        )
    assert probe.call_count == 1
    assert [c.kwargs["total_sec"] for c in rwp.call_args_list] == [2.0, 2.0]


def test_master_loudness_forwards_measure_progress(tmp_path: Path):
    eng = FFmpegEngine()
    src = tmp_path / "premix.wav"
    src.write_bytes(b"x")
    out = tmp_path / "mastered.wav"
    cb = MagicMock()
    with (
        patch.object(
            eng,
            "probe",
            return_value=AudioProbe(
                duration_sec=1.0,
                sample_rate=48000,
                channels=2,
                audio_start_sec=0.0,
                rebases_audio_reads=False,
            ),
        ),
        patch.object(eng, "loudnorm_input_stats", return_value=None) as stats,
        patch("podcast_mcp.engines.ffmpeg.runtime.run") as run,
    ):
        run.return_value = MagicMock(stderr="", returncode=0)
        eng.master_loudness(
            src, out, integrated_lufs=-16.0, true_peak_db=-1.5, on_measure_progress=cb
        )
    assert stats.call_args.kwargs["on_progress"] is cb
    assert stats.call_args.kwargs["total_sec"] == 1.0


def test_master_loudness_two_pass_uses_measured_values(tmp_path: Path):
    eng = FFmpegEngine()
    src = tmp_path / "premix.wav"
    src.write_bytes(b"x")
    out = tmp_path / "mastered.wav"
    with (
        patch.object(
            eng,
            "probe",
            return_value=AudioProbe(
                duration_sec=1.0,
                sample_rate=44100,
                channels=1,
                audio_start_sec=0.0,
                rebases_audio_reads=False,
            ),
        ),
        patch("podcast_mcp.engines.ffmpeg.runtime.run") as run,
    ):
        run.side_effect = [
            MagicMock(stderr=_EBUR128_SUMMARY, returncode=0),
            MagicMock(stderr=_LOUDNORM_JSON_STDERR, returncode=0),
        ]
        result = eng.master_loudness(src, out, integrated_lufs=-20.0, true_peak_db=-1.5)
    assert run.call_count == 2
    second_cmd = run.call_args_list[1][0][0]
    af = second_cmd[second_cmd.index("-af") + 1]
    assert "measured_I=-23.7" in af
    assert "measured_thresh=-34.2" in af
    assert "linear=true" in af
    assert "print_format=json" in af
    assert second_cmd[second_cmd.index("-ar") + 1] == "44100"
    assert second_cmd[second_cmd.index("-ac") + 1] == "1"
    assert result.plan == LoudnormPlan(two_pass=True)
    assert result.normalization_type == "dynamic"
    assert result.input_stats is not None
    assert result.input_stats["input_i"] == -23.7


def test_master_loudness_falls_back_when_measure_fails(tmp_path: Path):
    eng = FFmpegEngine()
    src = tmp_path / "premix.wav"
    src.write_bytes(b"x")
    out = tmp_path / "mastered.wav"
    with (
        patch.object(
            eng,
            "probe",
            return_value=AudioProbe(
                duration_sec=1.0,
                sample_rate=48000,
                channels=2,
                audio_start_sec=0.0,
                rebases_audio_reads=False,
            ),
        ),
        patch.object(eng, "loudnorm_input_stats", return_value=None),
    ):
        with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
            run.return_value = MagicMock(stderr="", returncode=0)
            result = eng.master_loudness(src, out, integrated_lufs=-16.0, true_peak_db=-1.5)
    cmd = run.call_args[0][0]
    af = cmd[cmd.index("-af") + 1]
    assert af == "loudnorm=I=-16.0:TP=-1.5:LRA=11.0:print_format=json"
    assert cmd[cmd.index("-ar") + 1] == "48000"
    assert cmd[cmd.index("-ac") + 1] == "2"
    assert result.plan == LoudnormPlan(two_pass=False)
    assert result.normalization_type is None


def test_build_track_filter_deesser():
    eng = FFmpegEngine()
    chain = ProcessingChain(
        track_id="host",
        effects=[ProcessingEffect(effect="deesser", params={"intensity": 0.7, "frequency": 0.4})],
    )
    filt = eng.build_track_filter(chain, None)
    assert filt == "deesser=i=0.7:f=0.4"


ARNNDN_HEAD = (
    "aformat=sample_fmts=fltp:sample_rates=48000,apad=pad_dur=0.01,asetnsamples=n=480:p=1,arnndn=m="
)
ARNNDN_TAIL = ",atrim=start=0.01,asetpts=PTS-0.01/TB"


def test_build_track_filter_arnndn_uses_bootstrapped_model(tmp_path: Path):
    model = tmp_path / "model.rnnn"
    model.write_bytes(b"rnnoise-nu model file version 1\n")
    eng = FFmpegEngine()
    chain = ProcessingChain(
        track_id="host",
        effects=[ProcessingEffect(effect="arnndn", params={"model": str(model)})],
    )
    filt = eng.build_track_filter(chain, None)
    assert filt == f"{ARNNDN_HEAD}{model}{ARNNDN_TAIL}"


def test_build_track_filter_arnndn_resolves_model_when_unset(tmp_path: Path, monkeypatch):
    model = tmp_path / "resolved.rnnn"
    model.write_bytes(b"fake")
    monkeypatch.setenv("PODCAST_MCP_RNNOISE_MODEL", str(model))
    eng = FFmpegEngine()
    chain = ProcessingChain(track_id="host", effects=[ProcessingEffect(effect="arnndn", params={})])
    filt = eng.build_track_filter(chain, None)
    assert filt == f"{ARNNDN_HEAD}{model}{ARNNDN_TAIL}"


@pytest.fixture
def any_noise_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests read the graph only, so the model they name isn't on disk."""
    monkeypatch.setattr(effect_filters, "check_noise_model", lambda *_: None)


@pytest.mark.usefixtures("any_noise_model")
def test_build_track_filter_arnndn_escapes_colons_in_path():
    eng = FFmpegEngine()
    chain = ProcessingChain(
        track_id="host",
        effects=[ProcessingEffect(effect="arnndn", params={"model": "C:/models/rn.rnnn"})],
    )
    filt = eng.build_track_filter(chain, None)
    # FFmpeg takes the escapes out twice.
    assert filt == f"{ARNNDN_HEAD}C\\\\:/models/rn.rnnn{ARNNDN_TAIL}"


@pytest.mark.usefixtures("any_noise_model")
def test_graph_rate_still_forces_48k_with_arnndn_pad_prefix():
    from podcast_mcp.engines.effect_filters import graph_rate

    eng = FFmpegEngine()
    chain = ProcessingChain(
        track_id="host",
        effects=[ProcessingEffect(effect="arnndn", params={"model": "m.rnnn"})],
    )
    filt = eng.build_track_filter(chain, None)
    assert filt.startswith(ARNNDN_HEAD)
    assert graph_rate(filt) == 48_000
    assert graph_rate(f"highpass=f=80,{ARNNDN_HEAD}m.rnnn{ARNNDN_TAIL}") == 48_000


@pytest.mark.usefixtures("any_noise_model")
def test_arnndn_pad_stays_immediately_before_arnndn_in_chain():
    eng = FFmpegEngine()
    chain = ProcessingChain(
        track_id="host",
        effects=[
            ProcessingEffect(effect="highpass", params={"frequency": 80}),
            ProcessingEffect(effect="arnndn", params={"model": "m.rnnn"}),
        ],
    )
    filt = eng.build_track_filter(chain, None)
    assert filt == f"highpass=f=80,{ARNNDN_HEAD}m.rnnn{ARNNDN_TAIL}"


def test_ffmpeg_engine_defaults_resolve_binaries():
    with patch(
        "podcast_mcp.engines.ffmpeg.runtime.resolve_ffmpeg_pair",
        return_value=FFmpegPair("/resolved/ffmpeg", "/resolved/ffprobe", (9, 0, 2), "explicit"),
    ):
        eng = FFmpegEngine()
    assert eng.ffmpeg == "/resolved/ffmpeg"
    assert eng.ffprobe == "/resolved/ffprobe"


@desktop_ffmpeg("overrides the desktop binary pair")
def test_ffmpeg_engine_rejects_invalid_explicit_pair():
    from podcast_mcp.util.binaries import FFmpegPairResolutionError

    with pytest.raises(FFmpegPairResolutionError, match="Cannot run"):
        FFmpegEngine(ffmpeg="/custom/ffmpeg", ffprobe="/custom/ffprobe")


@desktop_ffmpeg("overrides the desktop binary pair")
def test_ffmpeg_engine_constructor_override_wins_per_slot(monkeypatch):
    from podcast_mcp.util.binaries import FFmpegPairResolutionError

    monkeypatch.setenv("PODCAST_MCP_FFMPEG", "/env/ffmpeg")
    monkeypatch.setenv("PODCAST_MCP_FFPROBE", "/env/ffprobe")
    with pytest.raises(FFmpegPairResolutionError, match="invalid explicit command"):
        FFmpegEngine(ffmpeg="invalid explicit command")


@desktop_ffmpeg("renders an image with FFmpeg")
def test_render_spectrogram(sample_wav: Path, tmp_path: Path):
    eng = FFmpegEngine()
    ok, _ = eng.check_available()
    if not ok:
        pytest.skip("ffmpeg not available")
    out_png = tmp_path / "spec.png"
    eng.render_spectrogram(sample_wav, out_png)
    assert out_png.is_file()


def test_visual_diagnostics_bound_ffmpeg_threads(tmp_path: Path):
    source = tmp_path / "sample.wav"
    eng = FFmpegEngine()
    with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
        run.return_value = MagicMock(returncode=0)
        eng.render_spectrogram(source, tmp_path / "spec.png")
        spectrogram_cmd = run.call_args[0][0]
        eng.render_showwavespic(source, tmp_path / "wave.png")
        waveform_cmd = run.call_args[0][0]
        eng.render_stacked_showwavespic([source, source], tmp_path / "stack.png")
        stacked_cmd = run.call_args[0][0]

    for cmd in (spectrogram_cmd, waveform_cmd, stacked_cmd):
        assert cmd[cmd.index("-threads") + 1] == "1"
        assert cmd[cmd.index("-filter_threads") + 1] == "1"
        assert cmd[cmd.index("-filter_complex_threads") + 1] == "1"


def test_extract_segment(tmp_path: Path):
    source = tmp_path / "sample.wav"
    source.touch()
    eng = FFmpegEngine()
    out = tmp_path / "clip.wav"
    with (
        patch.object(FFmpegEngine, "audio_start_sec", return_value=0.0),
        patch("podcast_mcp.engines.ffmpeg.runtime.run") as run,
    ):
        run.return_value = MagicMock(returncode=0)
        result = eng.extract_segment(source, out, 0.5, 1.0)
    assert result == out
    cmd = run.call_args[0][0]
    # Within the pre-roll of the file start: decode from 0, trim by timestamp.
    assert cmd.index("-ss") > cmd.index("-i")
    assert cmd[cmd.index("-ss") : cmd.index("-ss") + 4] == ["-ss", "0.500000", "-t", "0.500000"]


def test_render_showwavespic_with_segment(tmp_path: Path):
    source = tmp_path / "sample.wav"
    eng = FFmpegEngine()
    png = tmp_path / "wave.png"
    with (
        patch.object(eng, "extract_segment") as extract,
        patch("podcast_mcp.engines.ffmpeg.runtime.run") as run,
    ):
        extract.return_value = tmp_path / "seg.wav"
        run.return_value = MagicMock(returncode=0)
        result = eng.render_showwavespic(source, png, start_sec=0.0, duration_sec=0.5)
    extract.assert_called_once()
    assert result == png


def test_render_showwavespic_full_file(tmp_path: Path):
    source = tmp_path / "sample.wav"
    eng = FFmpegEngine()
    png = tmp_path / "wave.png"
    with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
        run.return_value = MagicMock(returncode=0)
        result = eng.render_showwavespic(source, png)
    assert result == png


def test_render_stacked_showwavespic(tmp_path: Path):
    source = tmp_path / "sample.wav"
    eng = FFmpegEngine()
    png = tmp_path / "stack.png"
    with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
        run.return_value = MagicMock(returncode=0)
        result = eng.render_stacked_showwavespic([source, source], png)
    assert result == png
    fc = run.call_args[0][0]
    assert "vstack" in fc[fc.index("-filter_complex") + 1]

    with pytest.raises(ValueError, match="no inputs"):
        eng.render_stacked_showwavespic([], png)


def test_render_dialogue_track_delegates(tmp_path: Path):
    from podcast_mcp.models import Clip, EpisodeProject

    proj = EpisodeProject.create("Episode", str(tmp_path))
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        )
    ]
    proj.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        )
    ]
    out = tmp_path / "rendered.wav"
    eng = FFmpegEngine()
    with patch(
        "podcast_mcp.engines.timeline_render.render_track_from_timeline",
        return_value=out,
    ) as render:
        result = eng.render_dialogue_track(proj, proj.tracks[0], out, {})
    render.assert_called_once()
    assert result == out


def test_join_audio_parts_defaults_to_concat(tmp_path: Path):
    eng = FFmpegEngine()
    p1 = tmp_path / "a.wav"
    p2 = tmp_path / "b.wav"
    out = tmp_path / "joined_default.wav"
    with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
        eng.join_audio_parts([p1, p2], out)
        cmd = " ".join(str(x) for x in run.call_args[0][0])
        assert "concat" in cmd
    assert not (tmp_path / ".concat_joined_default.txt").exists()


def test_join_audio_parts_single_file(tmp_path: Path):
    eng = FFmpegEngine()
    part = tmp_path / "part.wav"
    part.write_bytes(b"one part")
    out = tmp_path / "single.wav"
    eng.join_audio_parts([part], out)
    assert out.read_bytes() == part.read_bytes()
    with pytest.raises(ValueError, match="no parts"):
        eng.join_audio_parts([], tmp_path / "none.wav")


@desktop_ffmpeg("verifies encoded silence duration")
def test_pad_end_silence_extends_duration(sample_wav: Path, tmp_path: Path):
    eng = FFmpegEngine()
    ok, _ = eng.check_available()
    if not ok:
        pytest.skip("ffmpeg not available")
    out = tmp_path / "padded.wav"
    eng.pad_end_silence(sample_wav, out, 3.0)
    assert eng.probe(out).duration_sec == pytest.approx(3.0, abs=0.05)
    with pytest.raises(ValueError, match="positive"):
        eng.pad_end_silence(sample_wav, tmp_path / "bad.wav", 0)


def test_annotate_vf_omits_drawtext_unless_requested() -> None:
    marks = [{"x": 0.28, "label": "cut1", "kind": "pending_edit"}]
    boxes = _annotate_vf(
        marks,
        plot_width=1200,
        window_start=2.0,
        window_end=6.0,
        font=Path("/tmp/Arial.ttf"),
        use_drawtext=False,
    )
    assert "drawbox" in boxes
    assert "drawtext" not in boxes
    labeled = _annotate_vf(
        marks,
        plot_width=1200,
        window_start=2.0,
        window_end=6.0,
        font=Path("/tmp/Arial.ttf"),
        use_drawtext=True,
    )
    assert "drawtext" in labeled
    assert "cut1" in labeled
    empty = _annotate_vf(
        [],
        plot_width=1200,
        window_start=None,
        window_end=None,
        font=None,
        use_drawtext=False,
    )
    assert empty == ""


@desktop_ffmpeg("generates an encoded tone")
def test_generate_tone_writes_wav(tmp_path: Path) -> None:
    eng = FFmpegEngine()
    ok, _ = eng.check_available()
    if not ok:
        pytest.skip("ffmpeg not available")
    dest = tmp_path / "tone.wav"
    out = eng.generate_tone(dest, duration_sec=0.2, freq_hz=440.0, gain_db=-12.0)
    assert out.is_file()
    assert out.stat().st_size > 0


@desktop_ffmpeg("renders and annotates a real image")
def test_annotate_time_marks_writes_png(sample_wav: Path, tmp_path: Path):
    eng = FFmpegEngine()
    ok, _ = eng.check_available()
    if not ok:
        pytest.skip("ffmpeg not available")
    png = tmp_path / "wave.png"
    eng.render_showwavespic(sample_wav, png, start_sec=0.0, duration_sec=1.0)
    out = tmp_path / "wave_marked.png"
    result = eng.annotate_time_marks(
        png,
        [{"x": 0.28, "label": "cut1", "kind": "pending_edit"}],
        out,
        window_start=2.0,
        window_end=6.0,
    )
    assert result.is_file()
    base_width, base_height = unpack(">II", png.read_bytes()[16:24])
    marked_width, marked_height = unpack(">II", result.read_bytes()[16:24])
    assert marked_width == base_width
    assert marked_height > base_height


def _rgba_pixels(eng: FFmpegEngine, path: Path, width: int) -> np.ndarray:
    rgba = subprocess.run(
        [
            eng.ffmpeg,
            "-v",
            "error",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgba",
            "pipe:1",
        ],
        capture_output=True,
        check=True,
    ).stdout
    return np.frombuffer(rgba, np.uint8).reshape(-1, width, 4)


@desktop_ffmpeg("renders time-grid and endpoint pixels")
def test_window_png_draws_visible_grid_and_last_column_mark(sample_wav: Path, tmp_path: Path):
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    original = eng.render_showwavespic(sample_wav, tmp_path / "wave.png")
    width, height = unpack(">II", original.read_bytes()[16:24])
    axis = eng.annotate_time_marks(
        original, [], tmp_path / "axis.png", window_start=2.0, window_end=6.0
    )
    marked = eng.annotate_time_marks(
        original,
        [{"x": 1.0, "label": "note-47", "kind": "comment"}],
        tmp_path / "endpoint.png",
        window_start=2.0,
        window_end=6.0,
    )

    original_pixels, axis_pixels, marked_pixels = (
        _rgba_pixels(eng, path, width) for path in (original, axis, marked)
    )
    assert axis_pixels.shape[0] > height
    assert axis_pixels[5, width // 4, 3] > original_pixels[5, width // 4, 3]
    assert marked_pixels[5, -1, :2].min() > marked_pixels[5, -1, 2]
    assert marked_pixels[5, -1, 3] > 0
    np.testing.assert_array_equal(axis_pixels[:height, 170], original_pixels[:, 170])
    np.testing.assert_array_equal(marked_pixels[:height, 170], original_pixels[:, 170])


@desktop_ffmpeg("keeps endpoint labels visible on odd-width plots")
def test_odd_width_window_png_fits_labels_in_the_last_full_cell(sample_wav: Path, tmp_path: Path):
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    width, height = 121, 200
    png = eng.render_showwavespic(sample_wav, tmp_path / "wave.png", size=f"{width}x{height}")
    eng.annotate_time_marks(
        png,
        [{"x": 1.0, "label": "n47", "kind": "comment"}],
        png,
        window_start=2.0,
        window_end=6.0,
    )

    assert unpack(">I", png.read_bytes()[16:20]) == (width,)
    pixels = _rgba_pixels(eng, png, width)
    right_label = pixels[height : height + 16, 112:120, :3]
    right_reference = pixels[height + 32 : height + 48, 112:120, :3]
    assert (right_label[..., 2] > right_label[..., 0]).any()
    assert (right_reference[..., :2].min(axis=-1) > right_reference[..., 2]).any()
    assert not pixels[height:, 120:, :3].any()


@desktop_ffmpeg("keeps colored event marks when FFmpeg lacks its text decoder")
@pytest.mark.parametrize(
    "stderr",
    [b"Unknown input format: 'xbin'", b"Decoding requested, but no decoder found for: bintext"],
)
def test_window_png_keeps_visible_marks_without_xbin(sample_wav: Path, tmp_path: Path, stderr):
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    png = eng.render_showwavespic(sample_wav, tmp_path / "wave.png")
    width, height = unpack(">II", png.read_bytes()[16:24])
    original = _rgba_pixels(eng, png, width)

    def ffmpeg_without_xbin(cmd, **kwargs):
        if "xbin" in cmd:
            raise subprocess.CalledProcessError(1, cmd, stderr=stderr)
        return subprocess.run(cmd, **kwargs)

    with (
        patch("podcast_mcp.engines.ffmpeg.runtime.run", side_effect=ffmpeg_without_xbin),
        pytest.raises(PlotAnnotationUnavailableError, match="XBIN"),
    ):
        eng.annotate_time_marks(
            png,
            [{"x": 1.0, "label": "note-47", "kind": "comment"}],
            png,
            window_start=2.0,
            window_end=6.0,
        )

    assert unpack(">II", png.read_bytes()[16:24]) == (width, height)
    pixels = _rgba_pixels(eng, png, width)
    assert pixels[5, -1, :2].min() > pixels[5, -1, 2]
    assert pixels[5, -1, 3] > 0
    np.testing.assert_array_equal(pixels[:, 170], original[:, 170])
    assert set(tmp_path.iterdir()) == {png}


@desktop_ffmpeg("checks atomic audition plot publication")
def test_window_png_keeps_the_source_when_annotation_is_incomplete(
    sample_wav: Path, tmp_path: Path
):
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    png = eng.render_showwavespic(sample_wav, tmp_path / "wave.png")
    original = png.read_bytes()

    def truncated_output(cmd, **_kwargs):
        Path(cmd[-1]).write_bytes(original[:24])
        return subprocess.CompletedProcess(cmd, 0)

    with (
        patch("podcast_mcp.engines.ffmpeg.runtime.run", side_effect=truncated_output),
        pytest.raises(ValueError),
    ):
        eng.annotate_time_marks(png, [], png, window_start=2.0, window_end=6.0)

    assert png.read_bytes() == original
    assert set(tmp_path.iterdir()) == {png}


def test_annotate_time_marks_missing_png(tmp_path: Path):
    eng = FFmpegEngine()
    with pytest.raises(FileNotFoundError, match="png not found"):
        eng.annotate_time_marks(tmp_path / "missing.png", [], tmp_path / "out.png")


@desktop_ffmpeg("exercises a real rejected FFmpeg filter")
def test_overlay_png_returns_false_on_bad_filter(sample_wav: Path, tmp_path: Path):
    eng = FFmpegEngine()
    ok, _ = eng.check_available()
    if not ok:
        pytest.skip("ffmpeg not available")
    png = tmp_path / "wave.png"
    eng.render_showwavespic(sample_wav, png, start_sec=0.0, duration_sec=1.0)
    assert eng._overlay_png(png, tmp_path / "out.png", "not_a_real_filter") is False


def test_listed_names_are_cached_and_a_failed_listing_is_not():
    eng = FFmpegEngine()
    listing = MagicMock(stdout=" T.. drawbox   V->V  Draw a colored box\n", returncode=0)
    with patch("podcast_mcp.engines.ffmpeg.runtime.run", return_value=listing) as spawned:
        first = eng._listed_names("-filters")
        assert first is not None and "drawbox" in first
        assert eng._listed_names("-filters") is first
        assert spawned.call_count == 1
    broken = FFmpegEngine()
    with patch("podcast_mcp.engines.ffmpeg.runtime.run", side_effect=FileNotFoundError):
        assert broken._listed_names("-filters") is None
        assert broken._has_filter("drawbox") is False
        assert broken._has_filter("drawbox") is False
        assert broken._has_filter("drawtext") is False
        assert broken._listed_names("-filters") is None
    listing = MagicMock(stdout=" T.. drawbox   V->V  Draw a colored box\n", returncode=0)
    with patch("podcast_mcp.engines.ffmpeg.runtime.run", return_value=listing) as spawned:
        assert broken._has_filter("drawbox") is True
        assert broken._has_filter("drawbox") is True
        assert spawned.call_count == 1


def test_supports_encode_needs_the_encoder_and_the_muxer_and_a_readable_listing():
    listings = {
        "-encoders": " A....D aac                  AAC (Advanced Audio Coding)\n",
        "-muxers": " E  ipod            iPod H.264 MP4\n",
    }

    def fake_run(cmd, **_kwargs):
        return MagicMock(stdout=listings[cmd[-1]], returncode=0)

    eng = FFmpegEngine()
    with patch("podcast_mcp.engines.ffmpeg.runtime.run", side_effect=fake_run) as spawned:
        assert eng.supports_encode("aac", "ipod") is True
        assert eng.supports_encode("aac", "ogg") is False
        assert eng.supports_encode("libopus", "ipod") is False
        assert spawned.call_count == 2
    half = FFmpegEngine()
    with patch(
        "podcast_mcp.engines.ffmpeg.runtime.run",
        side_effect=lambda cmd, **_k: MagicMock(
            stdout=listings[cmd[-1]], returncode=1 if cmd[-1] == "-muxers" else 0
        ),
    ):
        assert half.supports_encode("aac", "ipod") is None
    denied = FFmpegEngine()
    with patch("podcast_mcp.engines.ffmpeg.runtime.run", side_effect=PermissionError):
        assert denied.supports_encode("aac", "ipod") is None
    broken = FFmpegEngine()
    with patch(
        "podcast_mcp.engines.ffmpeg.runtime.run",
        side_effect=subprocess.TimeoutExpired("ffmpeg", 10),
    ):
        assert broken.supports_encode("aac", "ipod") is None


def test_annotate_retries_boxes_when_drawtext_overlay_fails(tmp_path: Path):
    eng = FFmpegEngine()
    png = tmp_path / "wave.png"
    png.write_bytes(b"waveform")
    out = tmp_path / "marked.png"
    vfs: list[str] = []

    def overlay(_png: Path, _out: Path, vf: str) -> bool:
        vfs.append(vf)
        return "drawtext" not in vf

    with (
        patch.object(FFmpegEngine, "_has_filter", return_value=True),
        patch.object(FFmpegEngine, "_overlay_png", side_effect=overlay),
        patch(
            "podcast_mcp.engines.ffmpeg.diagnostics._drawtext_font",
            return_value=Path("/tmp/Arial.ttf"),
        ),
    ):
        result = eng.annotate_time_marks(
            png,
            [{"x": 0.2, "label": "cut1", "kind": "pending_edit"}],
            out,
        )
    assert result == out
    assert any("drawtext" in vf for vf in vfs)
    assert any("drawtext" not in vf and "drawbox" in vf for vf in vfs)


def test_annotate_time_marks_empty_copies_png(tmp_path: Path):
    eng = FFmpegEngine()
    png = tmp_path / "wave.png"
    png.write_bytes(b"waveform")
    out = tmp_path / "copy.png"
    with patch.object(FFmpegEngine, "_has_filter", return_value=False):
        result = eng.annotate_time_marks(png, [], out)
    assert result.is_file()
    assert result.read_bytes() == png.read_bytes()
    same = eng.annotate_time_marks(png, [], png)
    assert same == png


def _filter_complex(cmd: list[str]) -> str:
    return cmd[cmd.index("-filter_complex") + 1]


def test_mix_tracks_sums_at_unity(tmp_path: Path):
    eng = FFmpegEngine()
    with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
        eng.mix_tracks([(tmp_path / "a.wav", 0.0), (tmp_path / "b.wav", -3.0)], tmp_path / "m.wav")
    fc = _filter_complex(run.call_args[0][0])
    assert "amix=inputs=2:duration=longest:normalize=0" in fc


@pytest.mark.parametrize(
    ("peak_line", "trim_filter"),
    [
        ("    Peak:        2.0 dBFS", "volume=-3.0dB[out]"),
        ("    Peak:       -6.0 dBFS", None),
        ("    Peak:       -inf dBFS", None),
    ],
)
def test_mix_tracks_trims_to_the_peak_ceiling(tmp_path: Path, peak_line, trim_filter):
    eng = FFmpegEngine()
    out = tmp_path / "mix.wav"
    with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
        run.side_effect = [
            MagicMock(stderr=f"  True peak:\n{peak_line}\n", returncode=0),
            MagicMock(returncode=0),
        ]
        eng.mix_tracks(
            [(tmp_path / "a.wav", 0.0), (tmp_path / "b.wav", 0.0)], out, peak_ceiling_db=-1.0
        )
    measure, render = (c[0][0] for c in run.call_args_list)
    assert _filter_complex(measure).endswith("normalize=0,ebur128=peak=true[out]")
    assert measure[-3:] == ["-f", "null", "-"]
    assert render[-1] == str(out)
    fc = _filter_complex(render)
    if trim_filter:
        assert fc.endswith(trim_filter)
    else:
        assert "volume=" not in fc.split("amix")[1]
    assert not list(tmp_path.glob(".*sum*"))


def test_mix_tracks_sums_at_a_given_trim_without_measuring(tmp_path: Path):
    eng = FFmpegEngine()
    out = tmp_path / "mix.wav"
    with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
        eng.mix_tracks([(tmp_path / "a.wav", 0.0)], out, trim_db=-3.1)
    (render,) = (c[0][0] for c in run.call_args_list)
    assert _filter_complex(render) == "[0:a]volume=0.0dB,volume=-3.1dB[out]"
    with pytest.raises(ValueError, match="not both"):
        eng.mix_tracks([(tmp_path / "a.wav", 0.0)], out, trim_db=-3.1, peak_ceiling_db=-1.0)


@desktop_ffmpeg("renders the same mix from an inline graph and from a graph file")
def test_a_mix_graph_read_from_a_file_renders_the_same_mix(tmp_path: Path):
    time = np.arange(4_800, dtype=np.float64) / 48_000
    tracks: list[tuple[Path, float]] = []
    for index, hz in enumerate((440, 997)):
        path = tmp_path / f"track-{index}.wav"
        with wave.open(str(path), "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(48_000)
            stream.writeframes(np.rint(np.sin(2 * np.pi * hz * time) * 30_000).astype("<i2"))
        tracks.append((path, -1.0))
    eng = FFmpegEngine()
    inline = eng.mix_tracks(tracks, tmp_path / "inline.wav", peak_ceiling_db=-1.0)
    with (
        patch("podcast_mcp.engines.render_clock._INLINE_GRAPH_MAX_CHARS", 0),
        patch("podcast_mcp.engines.ffmpeg.runtime.run", wraps=runtime.run) as run,
    ):
        from_file = eng.mix_tracks(tracks, tmp_path / "file.wav", peak_ceiling_db=-1.0)
    assert all("-/filter_complex" in c[0][0] for c in run.call_args_list)
    assert from_file.read_bytes() == inline.read_bytes()


@pytest.mark.parametrize(
    "build",
    [
        lambda eng, tmp: eng.mix_tracks(
            [(tmp / "a.wav", 0.0), (tmp / "b.wav", 0.0)], tmp / "m.wav"
        ),
        lambda eng, tmp: eng.mix_peak_db([(tmp / "a.wav", 0.0), (tmp / "b.wav", 0.0)], -1.0),
        lambda eng, tmp: eng.render_stacked_showwavespic([tmp / "a.wav"], tmp / "s.png"),
    ],
    ids=["mix", "peak", "stacked-waveform"],
)
def test_a_command_line_too_long_for_the_os_is_a_coded_error(tmp_path: Path, build):
    refusal = OSError(errno.E2BIG, "Argument list too long")
    with (
        patch("podcast_mcp.engines.ffmpeg.runtime.run", side_effect=refusal),
        pytest.raises(CodedValueError) as raised,
    ):
        build(FFmpegEngine(), tmp_path)
    assert raised.value.code == "render_command_too_long"


def test_mix_tracks_warns_when_the_peak_is_unmeasured(tmp_path: Path, caplog):
    eng = FFmpegEngine()
    out = tmp_path / "mix.wav"
    with (
        patch("podcast_mcp.engines.ffmpeg.runtime.run") as run,
        caplog.at_level("WARNING", logger="podcast_mcp.engines.ffmpeg"),
    ):
        run.side_effect = [MagicMock(stderr="no summary", returncode=0), MagicMock(returncode=0)]
        eng.mix_tracks(
            [(tmp_path / "a.wav", 0.0), (tmp_path / "b.wav", 0.0)], out, peak_ceiling_db=-1.0
        )
    assert "true peak not measured" in caplog.text
    assert "volume=" not in _filter_complex(run.call_args_list[1][0][0]).split("amix")[1]


@pytest.mark.parametrize("track_count", [1, 2])
@pytest.mark.parametrize(
    ("initial_peak", "final_peak", "trim_filter"),
    [("-inf", "3.4", ",volume=-4.4dB"), ("3.4", "-inf", "")],
)
def test_mix_tracks_uses_the_completed_peak_summary(
    tmp_path: Path, track_count: int, initial_peak: str, final_peak: str, trim_filter: str
) -> None:
    eng = FFmpegEngine()
    out = tmp_path / "mix.wav"
    stderr = (
        f"[Parsed_ebur128_3 @ 0x1] Summary:\n\n  True peak:\n"
        f"    Peak: {initial_peak} dBFS\n"
        f"[Parsed_ebur128_3 @ 0x2] Summary:\n\n  True peak:\n"
        f"    Peak: {final_peak} dBFS\n"
    )
    tracks = [(tmp_path / f"{i}.wav", 0.0) for i in range(track_count)]
    with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
        run.side_effect = [MagicMock(stderr=stderr, returncode=0), MagicMock(returncode=0)]
        assert eng.mix_tracks(tracks, out, peak_ceiling_db=-1.0) == out
    render = run.call_args_list[1][0][0]
    unity_graph = {
        1: "[0:a]volume=0.0dB",
        2: "[0:a]volume=0.0dB[a0];[1:a]volume=0.0dB[a1];"
        "[a0][a1]amix=inputs=2:duration=longest:normalize=0",
    }
    assert _filter_complex(render) == f"{unity_graph[track_count]}{trim_filter}[out]"
    assert render[-1] == str(out)


@pytest.mark.parametrize("track_count", [1, 2])
@desktop_ffmpeg("measures the rendered audio peak")
def test_real_mix_true_peak_ceiling_after_independent_4x_resample(
    tmp_path: Path, track_count: int
) -> None:
    engine = FFmpegEngine()
    paths: list[Path] = []
    time = np.arange(96_000, dtype=np.float64) / 48_000
    samples = np.rint(np.sin(2 * np.pi * 997 * time + 0.37) * 0.8 * 32767).astype("<i2")
    for index in range(track_count):
        path = tmp_path / f"track-{index}.wav"
        with wave.open(str(path), "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(48_000)
            stream.writeframes(samples.tobytes())
        paths.append(path)

    output = tmp_path / f"mix-{track_count}.wav"
    engine.mix_tracks([(path, 0.0) for path in paths], output, peak_ceiling_db=-6.0)
    decoded = subprocess.run(
        [
            engine.ffmpeg,
            "-hide_banner",
            "-v",
            "error",
            "-i",
            str(output),
            "-af",
            "aresample=192000",
            "-f",
            "f32le",
            "-acodec",
            "pcm_f32le",
            "-ac",
            "1",
            "pipe:",
        ],
        check=True,
        capture_output=True,
    )
    oversampled = np.frombuffer(decoded.stdout, dtype="<f4")
    assert oversampled.size >= 4 * samples.size - 64
    output_peak_db = 20 * np.log10(np.max(np.abs(oversampled)))
    assert output_peak_db <= -5.9


def test_headroom_trim_db():
    from podcast_mcp.engines.ffmpeg import headroom_trim_db

    assert headroom_trim_db(2.0, -1.0) == -3.0
    assert headroom_trim_db(-6.0, -1.0) == 0.0
    assert headroom_trim_db(None, -1.0) == 0.0
    assert headroom_trim_db(float("-inf"), -1.0) == 0.0


def test_measure_loudness_blocks_parses_framelog(tmp_path: Path):
    eng = FFmpegEngine()
    wav = tmp_path / "x.wav"
    wav.write_bytes(b"x")
    stderr = (
        "[Parsed_ebur128_1 @ 0x1] t: 0.199977   TARGET:-23 LUFS    M:-120.7 S:-120.7     I: -70.0 LUFS       LRA:   0.0 LU\n"
        "[Parsed_ebur128_1 @ 0x1] t: 0.399977   TARGET:-23 LUFS    M: -41.8 S:-120.7     I: -41.8 LUFS       LRA:   0.0 LU\n"
        "[Parsed_ebur128_1 @ 0x1] Summary:\n\n  Integrated loudness:\n    I:         -41.8 LUFS\n"
    )
    with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
        run.return_value = MagicMock(stderr=stderr, returncode=0)
        got = eng.measure_loudness_blocks(wav, af="highpass=f=80")
        af1 = run.call_args[0][0]
        eng.measure_loudness_blocks(wav, af="anull")
        af2 = run.call_args[0][0]
    assert got == [(0.199977, -120.7), (0.399977, -41.8)]
    assert af1[af1.index("-af") + 1] == "highpass=f=80,ebur128=framelog=info"
    assert af2[af2.index("-af") + 1] == "ebur128=framelog=info"


def test_render_timeline_reuses_inputs_for_repeated_resolved_sources(tmp_path: Path) -> None:
    source = tmp_path / "sample.wav"
    from podcast_mcp.engines.audio import SequenceAudio, SourceAudio

    engine = FFmpegEngine()
    other = tmp_path / "other.wav"
    placed = [
        SourceAudio(source, 0.0, 0.1),
        SourceAudio(other, 0.1, 0.2),
        SourceAudio(source, 0.2, 0.3),
        SourceAudio(other, 0.3, 0.4),
        SourceAudio(source, 0.4, 0.5),
    ]
    with (
        patch.object(FFmpegEngine, "audio_start_sec", return_value=0.0),
        patch("podcast_mcp.engines.ffmpeg.runtime.run") as run,
    ):
        engine.render_timeline(
            tmp_path / "out.wav", SequenceAudio(placed[0], tuple(placed[1:])), "anull"
        )
    command = run.call_args.args[0]
    input_paths = [
        Path(command[index + 1]).resolve()
        for index, token in enumerate(command[:-1])
        if token == "-i"
    ]
    filter_complex = command[command.index("-filter_complex") + 1]
    assert input_paths.count(source.resolve()) == 1
    assert input_paths.count(other.resolve()) == 1
    assert len(input_paths) == 2
    assert "[0:a]asplit=3" in filter_complex
    assert "[1:a]asplit=2" in filter_complex
    assert filter_complex.count("atrim=") == len(placed)
    for path, expected_end in ((source.resolve(), "0.500000"), (other.resolve(), "0.400000")):
        input_index = input_paths.index(path)
        input_position = [i for i, token in enumerate(command) if token == "-i"][input_index]
        assert command[input_position - 2 : input_position] == ["-t", expected_end]
    # Both ranges start inside the seek pre-roll, so each input decodes from 0.
    assert "-ss" not in command


@desktop_ffmpeg("verifies samples after bounded seek")
def test_render_timeline_bounded_seek_keeps_nonzero_source_ranges(tmp_path: Path) -> None:
    import numpy as np

    engine = FFmpegEngine()
    if not engine.check_available()[0]:
        pytest.skip("ffmpeg not available")
    source = tmp_path / "bounded-source.wav"
    rate = 48_000
    samples = np.concatenate(
        [
            np.full(rate, round(amplitude * 32767), dtype="<i2")
            for amplitude in (0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35)
        ]
    )
    with wave.open(str(source), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(samples.tobytes())

    from podcast_mcp.engines.audio import At, MixAudio, SourceAudio

    output = tmp_path / "bounded-output.wav"
    engine.render_timeline(
        output,
        MixAudio(
            At(0.0, SourceAudio(source, 1.0, 1.25)), (At(1.5, SourceAudio(source, 2.5, 2.75)),)
        ),
        "anull",
    )
    with wave.open(str(output), "rb") as handle:
        rendered = np.frombuffer(handle.readframes(handle.getnframes()), dtype="<i2")
        assert handle.getframerate() == rate
    assert rendered.shape == (round(1.75 * rate),)
    assert np.mean(np.abs(rendered[: round(0.2 * rate)])) == pytest.approx(0.1 * 32767, abs=2)
    second = rendered[round(1.5 * rate) : round(1.7 * rate)]
    assert np.mean(np.abs(second)) == pytest.approx(0.15 * 32767, abs=2)


def test_silence_uses_the_engine_selected_pair(tmp_path: Path, monkeypatch):
    from unittest.mock import Mock

    monkeypatch.setenv("PODCAST_MCP_FFMPEG", "environment-ffmpeg")
    with patch(
        "podcast_mcp.engines.ffmpeg.runtime.resolve_ffmpeg_pair",
        return_value=FFmpegPair("selected-ffmpeg", "selected-ffprobe", (9, 0, 2), "explicit"),
    ):
        engine = FFmpegEngine(ffmpeg="selected-ffmpeg", ffprobe="selected-ffprobe")
    invocation = Mock()
    monkeypatch.setattr("podcast_mcp.engines.ffmpeg.runtime.run", invocation)
    output = tmp_path / "silence.wav"

    assert engine.silence(output, 1.25) == output
    assert invocation.call_count == 1
    assert invocation.call_args.args[0][0] == "selected-ffmpeg"
    assert engine.ffprobe == "selected-ffprobe"


def test_loudnorm_json_ignores_braces_in_forged_tag_text():
    from podcast_mcp.engines.ffmpeg.loudness import _loudnorm_json

    forged = '    title : {"input_i" : "-1.00"} {\n'
    report = _loudnorm_json(forged + _LOUDNORM_JSON_STDERR)
    assert report is not None
    assert report["input_i"] == "-23.71"


def test_loudnorm_json_survives_a_loudnorm_log_line_after_the_report():
    from podcast_mcp.engines.ffmpeg.loudness import _loudnorm_json

    trailing = "[Parsed_loudnorm_0 @ 0x1] Warning: something\n"
    report = _loudnorm_json(_LOUDNORM_JSON_STDERR + trailing)
    assert report is not None
    assert report["input_i"] == "-23.71"


def test_loudnorm_json_reads_the_report_when_the_input_path_has_braces():
    from podcast_mcp.engines.ffmpeg.loudness import _loudnorm_json

    banner = "Input #0, wav, from 'ep{1}[x].wav':\n"
    report = _loudnorm_json(banner + _LOUDNORM_JSON_STDERR)
    assert report is not None
    assert report["input_i"] == "-23.71"


def test_concat_with_gap_pins_both_argv_lists_and_removes_the_silence_file(tmp_path: Path):
    eng = FFmpegEngine()
    a, b, out = tmp_path / "a.wav", tmp_path / "b.wav", tmp_path / "ab.wav"
    silence = tmp_path / ".ab_gap.wav"

    def make_silence(cmd, **kwargs):
        if cmd[-1] == str(silence):
            silence.write_bytes(b"x")
        return MagicMock(returncode=0)

    with patch("podcast_mcp.engines.ffmpeg.runtime.run", side_effect=make_silence) as run:
        assert eng.concat_with_gap(a, b, out, gap_sec=0.25, rate=44100, channels=2) == out

    assert [c.args[0] for c in run.call_args_list] == [
        [
            eng.ffmpeg, "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
            "-t", "0.250000", "-acodec", "pcm_s16le", str(silence),
        ],
        [
            eng.ffmpeg, "-y", "-i", str(a), "-i", str(silence), "-i", str(b),
            "-filter_complex", "[0:a][1:a][2:a]concat=n=3:v=0:a=1[out]",
            "-map", "[out]", "-acodec", "pcm_s16le", str(out),
        ],
    ]  # fmt: skip
    assert all(c.kwargs == {"check": True, "capture_output": True} for c in run.call_args_list)
    assert not silence.exists()


def test_concat_with_gap_uses_a_mono_layout_for_one_channel(tmp_path: Path):
    eng = FFmpegEngine()
    with patch("podcast_mcp.engines.ffmpeg.runtime.run") as run:
        eng.concat_with_gap(
            tmp_path / "a.wav", tmp_path / "b.wav", tmp_path / "o.wav",
            gap_sec=1.0, rate=48000, channels=1,
        )  # fmt: skip
    assert run.call_args_list[0].args[0][5] == "anullsrc=r=48000:cl=mono"


def test_concat_with_gap_removes_the_silence_file_when_the_join_fails(tmp_path: Path):
    eng = FFmpegEngine()
    out = tmp_path / "ab.wav"
    silence = tmp_path / ".ab_gap.wav"
    calls = []

    def fake(cmd, **kwargs):
        calls.append(cmd)
        if len(calls) == 1:
            silence.write_bytes(b"x")
            return MagicMock(returncode=0)
        raise subprocess.CalledProcessError(1, cmd)

    with (
        patch("podcast_mcp.engines.ffmpeg.runtime.run", side_effect=fake),
        pytest.raises(subprocess.CalledProcessError),
    ):
        eng.concat_with_gap(
            tmp_path / "a.wav", tmp_path / "b.wav", out, gap_sec=0.5, rate=8000, channels=1
        )
    assert not silence.exists()


def test_concat_with_gap_leaves_no_silence_file_when_the_silence_render_fails(tmp_path: Path):
    eng = FFmpegEngine()
    silence = tmp_path / ".ab_gap.wav"

    def fake(cmd, **kwargs):
        silence.write_bytes(b"partial")
        raise subprocess.CalledProcessError(1, cmd)

    with (
        patch("podcast_mcp.engines.ffmpeg.runtime.run", side_effect=fake) as run,
        pytest.raises(subprocess.CalledProcessError),
    ):
        eng.concat_with_gap(
            tmp_path / "a.wav", tmp_path / "b.wav", tmp_path / "ab.wav",
            gap_sec=0.5, rate=8000, channels=1,
        )  # fmt: skip
    assert run.call_count == 1
    assert list(tmp_path.glob(".*_gap.wav")) == []


@desktop_ffmpeg("verifies the encoded join duration")
def test_concat_with_gap_real_round_trip_length_is_the_sum(tmp_path: Path):
    def tone(path: Path, seconds: float) -> None:
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\x10\x00" * int(16000 * seconds))

    a, b, out = tmp_path / "a.wav", tmp_path / "b.wav", tmp_path / "ab.wav"
    tone(a, 1.0)
    tone(b, 0.5)
    FFmpegEngine().concat_with_gap(a, b, out, gap_sec=0.25, rate=16000, channels=1)
    with wave.open(str(out), "rb") as w:
        assert w.getframerate() == 16000
        assert w.getnframes() / 16000 == pytest.approx(1.75, abs=0.02)


def test_engine_atomic_writes_preserve_existing_on_replace_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.util import atomic_file

    def fail_replace(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(atomic_file.os, "replace", fail_replace)
    eng = FFmpegEngine()

    src = tmp_path / "src.wav"
    src.write_bytes(b"new-wav")
    joined_out = tmp_path / "joined.wav"
    joined_out.write_bytes(b"previous-joined")
    with pytest.raises(OSError, match="disk full"):
        eng.join_audio_parts([src], joined_out)
    assert joined_out.read_bytes() == b"previous-joined"

    src2 = tmp_path / "src2.wav"
    src2.write_bytes(b"new-wav-2")
    with pytest.raises(OSError, match="disk full"):
        eng.join_audio_parts([src, src2], joined_out)
    assert joined_out.read_bytes() == b"previous-joined"
    assert not (tmp_path / ".concat_joined.txt").exists()

    mixed_out = tmp_path / "mixed.wav"
    mixed_out.write_bytes(b"previous-mixed")
    with pytest.raises(OSError, match="disk full"):
        eng.mix_tracks([(src, 0.0)], mixed_out)
    assert mixed_out.read_bytes() == b"previous-mixed"

    png = tmp_path / "wave.png"
    png.write_bytes(b"new-png")
    png_out = tmp_path / "out.png"
    png_out.write_bytes(b"previous-png")
    with (
        patch.object(FFmpegEngine, "_has_filter", return_value=False),
        pytest.raises(OSError, match="disk full"),
    ):
        eng.annotate_time_marks(png, [], png_out)
    assert png_out.read_bytes() == b"previous-png"
    assert list(tmp_path.glob(".*.tmp")) == []


@desktop_ffmpeg("runs real render_timeline to observe clock sidecar write")
def test_render_timeline_clock_write_preserves_existing_on_replace_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.engines.audio import SilenceAudio
    from podcast_mcp.util import atomic_file

    def fail_replace(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(atomic_file.os, "replace", fail_replace)
    eng = FFmpegEngine()

    clock_path = tmp_path / "clock.json"
    clock_path.write_bytes(b'{"existing":true}\n')
    with pytest.raises(OSError, match="disk full"):
        eng.render_timeline(
            tmp_path / "render.wav", SilenceAudio(0.1), "anull", clock_path=clock_path
        )
    assert clock_path.read_bytes() == b'{"existing":true}\n'
    assert list(tmp_path.glob(".*.tmp")) == []
