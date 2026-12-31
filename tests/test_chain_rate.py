"""A chain's sound stays at its recording's rate, whatever its filters run at."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.effects.presets import list_track_effects
from podcast_mcp.engines.effect_filters import fit_to_rate
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.timeline_render import render_source_with_chain, render_track_from_timeline
from podcast_mcp.engines.window_render import render_window_segment
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    SourceRecording,
    Track,
    TrackRole,
)
from podcast_mcp.util.wav import open_wav

LOUDNORM = "loudnorm=I=-16:TP=-1.5:LRA=11"
SECONDS = 24


def _voice(rate: int) -> np.ndarray:
    t = np.arange(rate * SECONDS) / rate
    tone = sum(np.sin(2 * np.pi * 140 * k * t + k * k) / k for k in range(1, 12))
    return 0.1 * tone * (np.sin(2 * np.pi * 0.6 * t) > -0.3)


def _project(root: Path, rates: list[int], *effects: tuple[str, dict]) -> EpisodeProject:
    project = EpisodeProject.create("rate", str(root))
    (root / "raw").mkdir(exist_ok=True)
    clips = []
    for index, rate in enumerate(rates):
        sound = np.repeat(_voice(rate)[:, None], 2, axis=1)
        with wave.open(str(root / "raw" / f"{index}.wav"), "wb") as out:
            out.setparams((2, 2, rate, 0, "NONE", ""))
            out.writeframes((sound * 32767).astype("<i2").tobytes())
        clips.append(
            Clip(
                id=f"c{index}",
                track_id="a",
                source_id=f"s{index}" if index else None,
                source_start=0,
                source_end=SECONDS,
                timeline_start=index * SECONDS,
            )
        )
    media = MediaAsset(path="raw/0.wav", duration_sec=SECONDS)
    project.tracks = [Track(id="a", label="a", role=TrackRole.DIALOGUE, media=media)]
    project.sources = [
        SourceRecording(id=f"s{i}", path=f"raw/{i}.wav", duration_sec=SECONDS)
        for i in range(1, len(rates))
    ]
    project.clips = clips
    project.timeline.duration_sec = SECONDS * len(rates)
    chain = [ProcessingEffect(effect=name, params=params) for name, params in effects]
    project.processing_chains = [ProcessingChain(track_id="a", effects=chain)]
    return project


def _read(path: Path) -> tuple[int, np.ndarray]:
    with open_wav(path) as wav:
        sound = np.frombuffer(wav.readframes(wav.getnframes()), "<i2")
        return wav.getframerate(), sound.reshape(-1, wav.getnchannels())[:, 0] / 32768


def _db(sound: np.ndarray) -> float:
    return float(20 * np.log10(np.sqrt(np.mean(sound**2))))


@pytest.mark.parametrize("rate", [44_100, 48_000, 96_000])
def test_loudnorm_comes_back_to_the_recordings_rate_in_time(tmp_path: Path, rate: int) -> None:
    project = _project(tmp_path, [rate], ("highpass", {"frequency": 80}), ("loudnorm", {}))
    [track] = project.tracks
    defaults = load_defaults()
    stem = render_track_from_timeline(project, track, tmp_path / "stem.wav", defaults)
    proxy = render_source_with_chain(project, track, tmp_path / "proxy.wav", defaults=defaults)
    window = render_window_segment(project, "a", 16.0, 20.0, tmp_path / "w.wav", defaults)

    # The filter's own 192 kHz output, brought down afterwards, is what it should sound like.
    ffmpeg = FFmpegEngine()
    wide = tmp_path / "wide.wav"
    ffmpeg.export_audio(
        tmp_path / "raw/0.wav", wide, extra_args=["-af", f"highpass=f=80,{LOUDNORM}"]
    )
    assert _read(wide)[0] == 192_000
    ffmpeg.export_audio(wide, tmp_path / "want.wav", sample_rate=rate)
    want = _read(tmp_path / "want.wav")[1]

    for path in (stem, proxy):
        got_rate, got = _read(path)
        assert got_rate == rate
        assert abs(len(got) - rate * SECONDS) <= 1
        both = min(len(got), len(want))
        assert abs(_db(got) - _db(want)) < 0.1
        # One sample of shift leaves far more than this.
        assert _db(got[:both] - want[:both] + 1e-9) < _db(want) - 45
    got_rate, got = _read(window)
    assert (got_rate, len(got)) == (rate, 4 * rate)


@pytest.mark.parametrize(
    ("af", "rates", "fitted"),
    [
        (
            f"highpass=f=80,{LOUDNORM},volume=2",
            [44_100],
            f"highpass=f=80,{LOUDNORM},aresample=44100,volume=2",
        ),
        (LOUDNORM, [16_000, 48_000], f"{LOUDNORM},aresample=48000"),
        ("arnndn=m=x," + LOUDNORM, [96_000], f"arnndn=m=x,{LOUDNORM},aresample=48000"),
        ("equalizer=f=9000:t=q:w=1.0:g=3,highpass=f=80", [16_000], "anull,highpass=f=80"),
        ("highpass=f=30000,arnndn=m=x", [96_000], "anull,arnndn=m=x"),
        ("highpass=f=9000", [16_000, 48_000], "aresample=48000,highpass=f=9000"),
        ("highpass=f=9000", [48_000], "highpass=f=9000"),
        # At exactly half the rate a highpass would leave silence.
        ("highpass=f=8000", [16_000], "anull"),
        ("highpass=f=7999", [16_000], "highpass=f=7999"),
        ("highpass=f=4000", [8_000], "anull"),
        ("highpass=f=8000", [16_000, 48_000], "aresample=48000,highpass=f=8000"),
        ("highpass=f=24000", [16_000, 48_000], "anull"),
    ],
)
def test_a_chain_is_fitted_to_its_recordings(af: str, rates: list[int], fitted: str) -> None:
    assert fit_to_rate(af, lambda: rates) == fitted


@pytest.mark.parametrize("af", ["anull", "highpass=f=80,acompressor=threshold=-18dB,arnndn=m=x"])
def test_a_chain_that_fits_any_rate_reads_none(af: str) -> None:
    assert fit_to_rate(af, lambda: pytest.fail("read a recording")) == af


def test_a_saved_highpass_at_half_the_rate_leaves_the_track_as_loud(tmp_path: Path) -> None:
    project = _project(tmp_path, [16_000], ("highpass", {"frequency": 8_000}))
    [track] = project.tracks
    stem = render_track_from_timeline(project, track, tmp_path / "stem.wav", load_defaults())
    assert _db(_read(stem)[1]) == pytest.approx(_db(_voice(16_000)), abs=0.5)
    [row] = list_track_effects(project, "a")
    assert row["warning"].startswith("This effect does nothing")


@pytest.mark.parametrize("rates", [[16_000], [16_000, 48_000]])
def test_a_saved_frequency_above_the_recording_still_renders(
    tmp_path: Path, rates: list[int]
) -> None:
    low = ("equalizer", {"f": 9_000, "g": 3})
    project = _project(tmp_path, rates, low, ("bandreject", {"f": 30_000}))
    [track] = project.tracks
    defaults = load_defaults()
    render_track_from_timeline(project, track, tmp_path / "stem.wav", defaults)
    render_source_with_chain(project, track, tmp_path / "proxy.wav", defaults=defaults)
    af = FFmpegEngine().build_track_filter(project.processing_chains[0], None)
    assert FFmpegEngine().measure_loudness_blocks(tmp_path / "raw/0.wav", af)
    for path in (tmp_path / "stem.wav", tmp_path / "proxy.wav"):
        _, got = _read(path)
        assert _db(got) == pytest.approx(_db(_voice(16_000)), abs=0.5)
