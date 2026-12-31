from __future__ import annotations

import wave
from itertools import pairwise
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from podcast_mcp.engines import mix_spans
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.mix import _measure_span_true_peak_db
from podcast_mcp.engines.mix_spans import PeakSpan, peak_spans, quiet_spans

RATE = 48_000


def _write(path: Path, mono: np.ndarray, *, rate: int = RATE) -> Path:
    pcm = np.rint(np.clip(mono, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(2)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes(np.repeat(pcm, 2).tobytes())
    return path


def _talk(tmp_path: Path) -> list[tuple[Path, float]]:
    """20 s of words with a 0.2 s pause every second, plus a click whose true peak sits
    between the two samples either side of a nominal split at 8 s. Measured in two parts
    cut there, it peaks 2 dB lower than in one pass."""
    t = np.arange(20 * RATE) / RATE
    words = 0.3 * np.sin(2 * np.pi * 330 * t) * ((t % 1.0) < 0.8)
    click = np.zeros(t.size)
    click[8 * RATE - 3 : 8 * RATE + 3] = [-0.6, -0.6, 0.85, 0.85, -0.6, -0.6]
    return [
        (_write(tmp_path / "host.wav", words), 0.0),
        (_write(tmp_path / "guest.wav", click), 0.0),
    ]


def test_a_split_mix_peaks_where_the_single_pass_does(tmp_path, monkeypatch):
    tracks = _talk(tmp_path)
    eng = FFmpegEngine()
    whole = eng.peak_trim_db(tracks, -1.0)
    monkeypatch.setattr(mix_spans, "MIN_SPAN_SEC", 4.0)

    spans = quiet_spans(tracks, -1.0)

    assert len(spans) == 5
    assert spans[0][0] == 0.0 and spans[-1][1] is None
    for (_, end), (start, _) in pairwise(spans):
        assert end is not None and end - start == pytest.approx(0.1)
        assert (end % 1.0) > 0.8 or (end % 1.0) == pytest.approx(0.0)
    assert whole < -2.0
    assert eng.peak_trim_db(tracks, -1.0) == whole


def test_a_mix_with_no_pause_is_one_span(tmp_path, monkeypatch):
    monkeypatch.setattr(mix_spans, "MIN_SPAN_SEC", 4.0)
    t = np.arange(20 * RATE) / RATE
    tone = _write(tmp_path / "tone.wav", 0.3 * np.sin(2 * np.pi * 330 * t))

    assert quiet_spans([(tone, 0.0)], -1.0) == [(0.0, None)]


def test_peak_spans_subdivides_long_dense_mix_with_tapered_overlaps(tmp_path, monkeypatch):
    monkeypatch.setattr(mix_spans, "MIN_SPAN_SEC", 4.0)
    t = np.arange(20 * RATE) / RATE
    tone = _write(tmp_path / "dense.wav", 0.3 * np.sin(2 * np.pi * 330 * t))

    spans = peak_spans([(tone, 0.0)], -1.0, count=4)

    assert len(spans) == 4
    assert spans[0].start == 0.0 and not spans[0].taper_in and spans[0].taper_out
    assert spans[-1].end is None and spans[-1].taper_in and not spans[-1].taper_out
    for prev, nxt in pairwise(spans):
        assert prev.end is not None
        assert prev.taper_out and nxt.taper_in
        assert prev.end - nxt.start == pytest.approx(0.1)


def test_peak_spans_mix_peak_db_matches_whole_pass_across_boundary_click_and_hf(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(mix_spans, "MIN_SPAN_SEC", 4.0)
    monkeypatch.setattr(mix_spans, "MAX_SPANS", 4)
    t = np.arange(20 * RATE) / RATE
    # Continuous high-frequency content plus a Nyquist sub-sample click right at 5s and 10s cuts.
    sig = 0.25 * np.sin(2 * np.pi * 12_345 * t)
    for sec in (5, 10):
        sig[sec * RATE - 3 : sec * RATE + 3] = [-0.6, -0.6, 0.85, 0.85, -0.6, -0.6]
    wav = _write(tmp_path / "hf_click.wav", sig)
    eng = FFmpegEngine()

    whole = eng._sum_true_peak_db([(wav, 0.0)], (0.0, None))
    parallel = eng.mix_peak_db([(wav, 0.0)], -1.0)

    assert whole is not None
    assert parallel == whole


def test_peak_spans_handles_mixed_rates_compressed_duration_fn_and_missing_files(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(mix_spans, "MIN_SPAN_SEC", 4.0)
    missing = tmp_path / "missing.wav"
    probed: list[Path] = []

    def _probe(path: Path) -> float | None:
        probed.append(path)
        return 20.0

    assert peak_spans([(missing, 0.0)], -1.0, count=4, duration_fn=_probe) == [PeakSpan(0.0, None)]
    assert probed == []

    # Mixed-rate WAVs fall back from quiet_spans to [(0.0, None)], yet peak_spans splits them.
    t48 = np.arange(20 * 48_000) / 48_000
    t44 = np.arange(20 * 44_100) / 44_100
    w48 = _write(tmp_path / "w48.wav", 0.3 * np.sin(2 * np.pi * 220 * t48), rate=48_000)
    w44 = _write(tmp_path / "w44.wav", 0.3 * np.sin(2 * np.pi * 220 * t44), rate=44_100)
    assert quiet_spans([(w48, 0.0), (w44, 0.0)], -1.0, count=4) == [(0.0, None)]
    mixed = peak_spans([(w48, 0.0), (w44, 0.0)], -1.0, count=4)
    assert len(mixed) == 4

    # Compressed file uses duration_fn when present on disk, and falls back safely when None.
    music = tmp_path / "music.mp3"
    music.write_bytes(b"mp3")
    compressed = peak_spans([(w48, 0.0), (music, -6.0)], -1.0, count=4, duration_fn=_probe)
    assert probed == [music]
    assert len(compressed) == 4
    assert peak_spans([(w48, 0.0), (music, -6.0)], -1.0, count=4, duration_fn=lambda _: None) == [
        PeakSpan(0.0, None)
    ]


def test_peak_spans_keeps_quiet_edges_untapered_while_splitting_dense_tail(tmp_path, monkeypatch):
    monkeypatch.setattr(mix_spans, "MIN_SPAN_SEC", 4.0)
    t = np.arange(24 * RATE) / RATE
    sig = 0.3 * np.sin(2 * np.pi * 330 * t)
    # Single quiet gap near 6.0s; remaining 18s tail is completely dense.
    sig[round(5.8 * RATE) : round(6.2 * RATE)] = 0.0
    wav = _write(tmp_path / "mixed_tail.wav", sig)

    spans = peak_spans([(wav, 0.0)], -1.0, count=4)

    assert len(spans) >= 3
    assert spans[0].start == 0.0 and not spans[0].taper_in and not spans[0].taper_out
    assert not spans[1].taper_in
    assert spans[1].taper_out
    assert spans[-1].end is None and spans[-1].taper_in and not spans[-1].taper_out


def test_quiet_spans_opens_each_track_once_for_scan_and_handles_short_tracks(tmp_path, monkeypatch):
    monkeypatch.setattr(mix_spans, "MIN_SPAN_SEC", 4.0)
    t20 = np.arange(20 * RATE) / RATE
    t10 = np.arange(10 * RATE) / RATE
    long_sig = 0.3 * np.sin(2 * np.pi * 330 * t20) * ((t20 % 1.0) < 0.7)
    short_sig = 0.3 * np.sin(2 * np.pi * 440 * t10) * ((t10 % 1.0) < 0.7)
    long_wav = _write(tmp_path / "long.wav", long_sig)
    short_wav = _write(tmp_path / "short.wav", short_sig)

    opened: list[Path] = []
    real_open = mix_spans.open_wav

    def counting_open(path: Path):
        opened.append(path)
        return real_open(path)

    monkeypatch.setattr(mix_spans, "open_wav", counting_open)
    spans = quiet_spans([(long_wav, 0.0), (short_wav, 0.0)], -1.0, count=4)

    assert len(spans) == 4
    # 1 pass in _wav_layout + 1 persistent open pass across all 3 boundary searches = 4 opens total.
    assert len(opened) == 4


def test_sum_true_peak_db_applies_taper_filters_only_when_requested(tmp_path):
    eng = FFmpegEngine()
    a = tmp_path / "a.wav"
    with patch(
        "podcast_mcp.engines.ffmpeg.runtime.run",
        return_value=MagicMock(stderr="  True peak:\n    Peak: -2.5 dBFS\n", returncode=0),
    ) as run:
        assert _measure_span_true_peak_db(eng, [(a, 0.0)], (0.0, None)) == -2.5
        assert (
            _measure_span_true_peak_db(eng, [(a, 0.0)], (10.0, 70.0), taper_in=True, taper_out=True)
            == -2.5
        )

    raw_cmd, tapered_cmd = (c[0][0] for c in run.call_args_list)
    raw_fc = raw_cmd[raw_cmd.index("-filter_complex") + 1]
    tapered_fc = tapered_cmd[tapered_cmd.index("-filter_complex") + 1]
    assert raw_fc.endswith("volume=0.0dB,ebur128=peak=true[out]")
    assert tapered_fc.endswith(
        "afade=t=in:st=0:d=0.01,afade=t=out:st=59.990000:d=0.01,ebur128=peak=true[out]"
    )
