from __future__ import annotations

import math
import shutil
import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.engines.audio import delay_frames
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.timeline_render import render_track_from_timeline, render_track_segment
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    FadeCurve,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    SourceRecording,
    Track,
    TrackRole,
)

RATE = 48_000
WINDOW_SEC = 1.0


@pytest.fixture(scope="module")
def joined_clip_project(tmp_path_factory: pytest.TempPathFactory) -> tuple[EpisodeProject, Path]:
    """Gap-free clips of fractional length over seeded noise, each skipping a little source.

    The lengths are off the sample grid, so the stem's concatenated pieces drift from
    ``timeline_start * RATE`` by up to a sample or two (#2456).
    """
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    root = tmp_path_factory.mktemp("window_equals_stem")
    rng = np.random.default_rng(3)
    source_sec = 40.0
    samples = np.clip(rng.standard_normal(round(source_sec * RATE)) * 0.1, -1, 1)
    (root / "raw").mkdir()
    with wave.open(str(root / "raw" / "host.wav"), "wb") as audio_file:
        audio_file.setnchannels(1)
        audio_file.setsampwidth(2)
        audio_file.setframerate(RATE)
        audio_file.writeframes((samples * 32767).astype("<i2").tobytes())

    project = EpisodeProject.create("window_equals_stem", str(root))
    project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=source_sec),
        )
    ]
    clips: list[Clip] = []
    timeline = source = 0.0
    for index in range(10):
        length = float(rng.uniform(2.0, 3.5))
        clips.append(
            Clip(
                id=f"c{index}",
                track_id="host",
                source_start=source,
                source_end=source + length,
                timeline_start=timeline,
            )
        )
        timeline += length
        source += length + float(rng.uniform(0.2, 0.8))
    project.timeline.clips = clips
    project.timeline.duration_sec = timeline
    stem = root / "stem.wav"
    render_track_from_timeline(project, project.tracks[0], stem, {}, engine=eng)
    return project, stem


def _read_pcm(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as audio_file:
        return np.frombuffer(audio_file.readframes(audio_file.getnframes()), dtype="<i2").astype(
            np.float64
        )


def _best_lag(window: np.ndarray, stem: np.ndarray, start_sample: int, span: int = 4) -> int:
    n = len(window)
    errors = {
        lag: float(np.sum((window - stem[start_sample + lag : start_sample + lag + n]) ** 2))
        for lag in range(-span, span + 1)
    }
    return min(errors, key=lambda lag: errors[lag])


@pytest.mark.parametrize("clip_index", range(1, 10))
def test_window_starting_inside_a_joined_clip_equals_the_stem(
    joined_clip_project: tuple[EpisodeProject, Path], tmp_path: Path, clip_index: int
) -> None:
    project, stem_path = joined_clip_project
    clip = project.timeline.clips[clip_index]
    start = clip.timeline_start + 0.37
    segment_path = tmp_path / "segment.wav"
    render_track_segment(
        project, "host", start, start + WINDOW_SEC, segment_path, {}, engine=FFmpegEngine()
    )
    window = _read_pcm(segment_path)
    stem = _read_pcm(stem_path)
    first = round(start * RATE)
    expected = stem[first : first + len(window)]
    assert len(window) == round(WINDOW_SEC * RATE)
    assert _best_lag(window, stem, first) == 0
    residual = float(np.sum((window - expected) ** 2))
    energy = float(np.sum(expected**2))
    assert 10 * math.log10((residual + 1e-12) / energy) < -100


def _layout_project(
    root: Path,
    *,
    rate: int,
    first_start: float,
    gap_before: dict[int, float],
    highpass: bool,
) -> EpisodeProject:
    rng = np.random.default_rng(5)
    samples = np.clip(rng.standard_normal(round(40.0 * rate)) * 0.1, -1, 1)
    (root / "raw").mkdir()
    with wave.open(str(root / "raw" / "host.wav"), "wb") as audio_file:
        audio_file.setnchannels(1)
        audio_file.setsampwidth(2)
        audio_file.setframerate(rate)
        audio_file.writeframes((samples * 32767).astype("<i2").tobytes())
    project = EpisodeProject.create("layout", str(root))
    project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=40.0),
        )
    ]
    if highpass:
        project.processing_chains = [
            ProcessingChain(
                track_id="host",
                effects=[ProcessingEffect(effect="highpass", params={"frequency": 80})],
            )
        ]
    clips: list[Clip] = []
    timeline, source = first_start, 0.0
    for index in range(10):
        timeline += gap_before.get(index, 0.0)
        length = float(rng.uniform(2.0, 3.5))
        clips.append(
            Clip(
                id=f"c{index}",
                track_id="host",
                source_start=source,
                source_end=source + length,
                timeline_start=timeline,
            )
        )
        timeline += length
        source += length + float(rng.uniform(0.2, 0.8))
    project.timeline.clips = clips
    project.timeline.duration_sec = timeline
    return project


LAYOUTS = {
    "late_first_clip_48k": (48_000, 12.3456789, {}, False),
    "late_first_clip_44k": (44_100, 0.123457, {}, False),
    "gap_before_run_48k": (48_000, 0.0, {5: 0.2}, False),
    "gap_before_run_44k": (44_100, 0.0, {5: 0.2}, False),
    "late_first_clip_and_gaps_48k": (48_000, 12.3456789, {3: 0.2, 6: 0.31}, False),
    "late_first_clip_and_gap_highpass_48k": (48_000, 12.3456789, {5: 0.2}, True),
}


@pytest.mark.parametrize("layout", list(LAYOUTS))
def test_window_equals_the_stem_for_runs_that_start_off_the_sample_grid(
    tmp_path: Path, layout: str
) -> None:
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    rate, first_start, gaps, highpass = LAYOUTS[layout]
    project = _layout_project(
        tmp_path, rate=rate, first_start=first_start, gap_before=gaps, highpass=highpass
    )
    stem_path = tmp_path / "stem.wav"
    render_track_from_timeline(project, project.tracks[0], stem_path, {}, engine=eng)
    stem = _read_pcm(stem_path)
    if first_start:
        assert int(np.flatnonzero(stem)[0]) == round(first_start * rate)
    # The filter's state differs at a window start, so its ringing is skipped, and int16
    # rounding of the two float paths leaves a few one-step differences that the
    # filter's output does not hide; a one-sample shift would sit near -3 dB.
    settle = round(0.25 * rate) if highpass else 0
    limit_db = -70 if highpass else -100
    clips = project.timeline.clips
    windows = [(index, 0.37) for index in range(1, 10)] + [(index, 0.0) for index in gaps]
    for index, offset in windows:
        start = clips[index].timeline_start + offset
        if start + 5.0 > project.timeline.duration_sec:
            continue
        segment_path = tmp_path / f"segment_{index}_{offset}.wav"
        render_track_segment(project, "host", start, start + 5.0, segment_path, {}, engine=eng)
        window = _read_pcm(segment_path)
        first = round(start * rate)
        expected = stem[first : first + len(window)]
        assert len(window) == 5 * rate
        assert _best_lag(window[settle:], stem, first + settle) == 0
        residual = float(np.sum((window[settle:] - expected[settle:]) ** 2))
        energy = float(np.sum(expected[settle:] ** 2))
        assert 10 * math.log10((residual + 1e-12) / energy) < limit_db


@pytest.mark.parametrize("rate", [48_000, 44_100])
@pytest.mark.parametrize("lead_ms", [120.0, 60.0, 40.0, 10.0, 1.1, 0.9, 0.4, 0.0])
def test_window_opening_just_before_a_clip_after_a_gap_equals_the_stem(
    tmp_path: Path, rate: int, lead_ms: float
) -> None:
    """A window that starts a few ms before a clip that follows a pause keeps the pause (#2498).

    Neither the stem nor the window closes a gap (#2496), so the window keeps the pause
    and returns its full length.
    """
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    project = _layout_project(
        tmp_path, rate=rate, first_start=0.0, gap_before={5: 0.15}, highpass=False
    )
    stem_path = tmp_path / "stem.wav"
    render_track_from_timeline(project, project.tracks[0], stem_path, {}, engine=eng)
    stem = _read_pcm(stem_path)
    start = project.timeline.clips[5].timeline_start - lead_ms / 1000
    segment_path = tmp_path / "segment.wav"
    render_track_segment(project, "host", start, start + 2.0, segment_path, {}, engine=eng)
    window = _read_pcm(segment_path)
    first = round(start * rate)
    expected = stem[first : first + len(window)]
    assert len(window) == round(2.0 * rate)
    assert _best_lag(window, stem, first) == 0
    residual = float(np.sum((window - expected) ** 2))
    assert 10 * math.log10((residual + 1e-12) / float(np.sum(expected**2))) < -100


def _filled_mute_project(root: Path, rate: int, end: float = 5.0) -> EpisodeProject:
    from podcast_mcp.models import ClipMuteRegion, RoomToneFill

    project = _layout_project(root, rate=rate, first_start=0.0, gap_before={}, highpass=False)
    clip = Clip(id="m", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0)
    clip.mute_regions = [
        ClipMuteRegion(start_s=3.0, end_s=end, fill=RoomToneFill(start_s=20.0, end_s=20.45))
    ]
    project.timeline.clips = [clip]
    project.timeline.duration_sec = 10.0
    return project


@pytest.mark.parametrize("rate", [48_000, 44_100])
@pytest.mark.parametrize(
    "window", [(3.0, 4.0), (3.5, 4.5), (3.6, 4.6), (8.0, 9.0), (2.5, 3.5), (2.6, 3.6)]
)
def test_window_through_a_filled_mute_plays_the_stems_room_tone_tiles(
    tmp_path: Path, rate: int, window: tuple[float, float]
) -> None:
    """The fill's tiles are laid out over the whole mute, so a window cuts them, not re-tiles (#2498)."""
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    project = _filled_mute_project(tmp_path, rate)
    stem_path = tmp_path / "stem.wav"
    render_track_from_timeline(project, project.tracks[0], stem_path, {}, engine=eng)
    stem = _read_pcm(stem_path)
    segment_path = tmp_path / "segment.wav"
    render_track_segment(project, "host", window[0], window[1], segment_path, {}, engine=eng)
    got = _read_pcm(segment_path)
    first = round(window[0] * rate)
    expected = stem[first : first + len(got)]
    assert len(got) == round((window[1] - window[0]) * rate)
    assert _best_lag(got, stem, first) == 0
    residual = float(np.sum((got - expected) ** 2))
    assert 10 * math.log10((residual + 1e-12) / float(np.sum(expected**2))) < -100


@pytest.mark.parametrize(
    ("rate", "mute_end", "window"),
    [
        (48_000, 5.0, (3.0025, 4.0025)),
        (48_000, 5.0, (2.0025, 3.0025)),
        (48_000, 5.0, (4.9975, 5.9975)),
        (48_000, 5.0, (3.9975, 4.9975)),
        (44_100, 5.0, (4.9975, 5.9975)),
        (48_000, 3.006, (3.0015, 3.0045)),
    ],
)
def test_window_edge_inside_a_stored_fill_ramp_plays_the_stems_samples(
    tmp_path: Path, rate: int, mute_end: float, window: tuple[float, float]
) -> None:
    engine = FFmpegEngine()
    if not engine.check_available()[0]:
        pytest.skip("ffmpeg not available")
    project = _filled_mute_project(tmp_path, rate, mute_end)
    stem_path = tmp_path / "stem.wav"
    render_track_from_timeline(project, project.tracks[0], stem_path, {}, engine=engine)
    stem = _read_pcm(stem_path)
    segment = _read_pcm(
        render_track_segment(project, "host", *window, tmp_path / "segment.wav", {}, engine=engine)
    )
    first, last = (round(edge * rate) for edge in window)
    np.testing.assert_array_equal(segment, stem[first:last])


@pytest.mark.parametrize(
    ("rate", "window"),
    [(48_000, (3.0025, 4.0025)), (44_100, (3.9975, 4.9975))],
    ids=["48k-opens-in-fill-ramp", "44k-ends-in-fill-ramp"],
)
def test_filled_mute_window_plays_with_a_distinct_recording_outside_it(
    tmp_path: Path, rate: int, window: tuple[float, float]
) -> None:
    engine = FFmpegEngine()
    if not engine.check_available()[0]:
        pytest.skip("ffmpeg not available")
    project = _filled_mute_project(tmp_path, rate)
    other = tmp_path / "raw" / "other.wav"
    shutil.copyfile(tmp_path / "raw" / "host.wav", other)
    project.sources = [
        SourceRecording(id="other", path="raw/other.wav", speaker="Host", duration_sec=40.0)
    ]
    project.timeline.clips.append(
        Clip(
            id="later",
            track_id="host",
            source_id="other",
            source_start=2.0,
            source_end=3.0,
            timeline_start=10.0,
        )
    )
    project.timeline.duration_sec = 11.0
    stem_path = tmp_path / "stem.wav"
    render_track_from_timeline(project, project.tracks[0], stem_path, {}, engine=engine)
    first, last = (delay_frames(edge, rate) for edge in window)
    expected = _read_pcm(stem_path)[first:last]
    assert len(expected) == last - first

    segment = render_track_segment(
        project, "host", *window, tmp_path / "segment.wav", {}, engine=engine
    )
    np.testing.assert_array_equal(_read_pcm(segment), expected)

    other.unlink()
    without_other = render_track_segment(
        project, "host", *window, tmp_path / "missing-other.wav", {}, engine=engine
    )
    np.testing.assert_array_equal(_read_pcm(without_other), expected)


def _blended_pair_project(
    root: Path, *, rate: int, overlap: float, fade_ms: int = 200, faded_lead: bool = False
) -> EpisodeProject:
    """Two clips cut from one recording with a blended crossfade at the seam (#4900).

    ``overlap`` > 0 makes the right clip start that much before the left one ends, so the
    shared span is part of the blend (#4885). ``faded_lead`` makes the left clip short and
    fading in over its whole length after a pause, so a widened edge would cut its fade.
    """
    from podcast_mcp.models import ClipJoinMode

    rng = np.random.default_rng(11)
    samples = np.clip(rng.standard_normal(round(20.0 * rate)) * 0.1, -1, 1)
    (root / "raw").mkdir()
    with wave.open(str(root / "raw" / "host.wav"), "wb") as audio_file:
        audio_file.setnchannels(1)
        audio_file.setsampwidth(2)
        audio_file.setframerate(rate)
        audio_file.writeframes((samples * 32767).astype("<i2").tobytes())
    project = EpisodeProject.create("blend", str(root))
    project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=20.0),
        )
    ]
    left = Clip(
        id="left",
        track_id="host",
        source_start=6.2 if faded_lead else 1.0,
        source_end=6.5,
        timeline_start=10.2 if faded_lead else 5.0,
        fade_in_ms=300 if faded_lead else 0,
        fade_out_ms=fade_ms,
    )
    right = Clip(
        id="right",
        track_id="host",
        source_start=9.0,
        source_end=14.0,
        timeline_start=10.5 - overlap,
        fade_in_ms=fade_ms,
        join_in_mode=ClipJoinMode.CROSSFADE,
    )
    project.timeline.clips = [left, right]
    project.timeline.duration_sec = right.timeline_end
    return project


BLEND_LAYOUTS = {
    "touching": {"overlap": 0.0},
    "overlapping": {"overlap": 0.05},
    # A 95 ms borrow is 4189.5 frames at 44.1 kHz, so an edge on the blend's start in
    # seconds rounds onto the frame after it.
    "odd_borrow": {"overlap": 0.0, "fade_ms": 190},
    "faded_lead": {"overlap": 0.0, "faded_lead": True},
}


@pytest.mark.parametrize("rate", [48_000, 44_100])
@pytest.mark.parametrize("layout", list(BLEND_LAYOUTS))
@pytest.mark.parametrize(
    "window",
    [
        (10.45, 10.55),
        (10.45, 11.5),
        (10.52, 11.5),
        (10.405, 11.5),
        (10.28, 11.5),
        (9.5, 10.47),
        (9.5, 10.55),
        (9.0, 12.0),
    ],
)
def test_window_edge_inside_a_blend_plays_the_stems_blend(
    tmp_path: Path, rate: int, layout: str, window: tuple[float, float]
) -> None:
    """A window that starts or ends inside a blended crossfade plays the stem's blend (#4900)."""
    from podcast_mcp.engines.clips_ops import crossfade_borrow_sec

    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    project = _blended_pair_project(tmp_path, rate=rate, **BLEND_LAYOUTS[layout])
    left, right = project.timeline.clips
    if window[0] < left.timeline_start:
        pytest.skip("the window starts before the left clip in this layout")
    assert crossfade_borrow_sec(project, left, right) > 0.04
    stem_path = tmp_path / "stem.wav"
    render_track_from_timeline(project, project.tracks[0], stem_path, {}, engine=eng)
    stem = _read_pcm(stem_path)
    segment_path = tmp_path / "segment.wav"
    render_track_segment(project, "host", window[0], window[1], segment_path, {}, engine=eng)
    got = _read_pcm(segment_path)
    # The window keeps the stem's own grid frames, so a time half a frame off the lattice
    # rounds the same way at both edges.
    first = delay_frames(window[0], rate)
    expected = stem[first : first + len(got)]
    assert len(got) == delay_frames(window[1], rate) - first
    assert _best_lag(got, stem, first) == 0
    residual = float(np.sum((got - expected) ** 2))
    assert 10 * math.log10((residual + 1e-12) / float(np.sum(expected**2))) < -100


@pytest.mark.parametrize(
    ("start_fraction", "length_fraction", "frames"),
    [(0.25, 0.4, 4800), (0.6, 0.75, 4801), (0.25, 0.504, 4800)],
)
def test_mixed_rate_widened_window_keeps_float_sample_count(
    tmp_path: Path, start_fraction: float, length_fraction: float, frames: int
) -> None:
    engine = FFmpegEngine()
    if not engine.check_available()[0]:
        pytest.skip("ffmpeg not available")
    project = _blended_pair_project(tmp_path, rate=RATE, overlap=0.0)
    other_rate = 44_100
    with wave.open(str(tmp_path / "raw" / "second.wav"), "wb") as other:
        other.setnchannels(1)
        other.setsampwidth(2)
        other.setframerate(other_rate)
        other.writeframes(bytes(2 * other_rate * 2))
    project.sources = [SourceRecording(id="second", path="raw/second.wav")]
    project.timeline.clips.append(
        Clip(
            id="later",
            track_id="host",
            source_id="second",
            timeline_start=30.0,
            source_start=0.0,
            source_end=2.0,
        )
    )
    project.timeline.duration_sec = 32.0
    length = (4800 + length_fraction) / RATE
    for name, at in (("clear", 9.5), ("inside-blend", 10.45)):
        start = at + start_fraction / RATE
        out = tmp_path / f"{name}.wav"
        render_track_segment(project, "host", start, start + length, out, {}, engine=engine)
        with wave.open(str(out), "rb") as rendered:
            assert rendered.getframerate() == RATE
            assert rendered.getnframes() == frames, name


@pytest.mark.parametrize(
    ("layout", "window", "wide"),
    [
        ("touching", (10.45, 10.55), (10.35, 10.65)),
        ("touching", (9.5, 10.47), (9.5, 10.65)),
        ("touching", (10.52, 11.5), (10.35, 11.5)),
        ("touching", (9.0, 12.0), (9.0, 12.0)),
        # On the blend's own edges, or within the margin of them, still widens.
        ("touching", (10.4, 10.6), (10.35, 10.65)),
        ("touching", (10.37, 10.63), (10.35, 10.65)),
        ("odd_borrow", (10.405, 11.5), (10.355, 11.5)),
        ("overlapping", (10.45, 11.5), (10.3, 11.5)),
        # The left clip's fade-in needs no more room: it plays on the clip's own clock.
        ("faded_lead", (10.45, 11.5), (10.375, 11.5)),
        # The left clip's blended edge has no fade of its own, so 50 ms short of the blend
        # needs nothing.
        ("touching", (9.0, 10.3), (9.0, 10.3)),
    ],
)
def test_a_window_edge_inside_a_blend_widens_past_it(
    tmp_path: Path, layout: str, window: tuple[float, float], wide: tuple[float, float]
) -> None:
    """The blend spans the right clip's start less the borrow to the left clip's end plus it."""
    from podcast_mcp.engines.timeline_render import _window_clear_of_blends

    project = _blended_pair_project(tmp_path, rate=48_000, **BLEND_LAYOUTS[layout])
    got = _window_clear_of_blends(project, project.tracks[0], project.timeline.clips, window, {})
    assert got == pytest.approx(wide)


def _plain_clips_project(root: Path, clips: list[Clip]) -> EpisodeProject:
    project = EpisodeProject.create("plain", str(root))
    project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=20.0),
        )
    ]
    project.timeline.clips = clips
    project.timeline.duration_sec = max(clip.timeline_end for clip in clips)
    return project


FADES = {
    "linear": {"fade_in_ms": 900, "fade_out_ms": 700},
    "curved": {
        "fade_in_ms": 900,
        "fade_out_ms": 700,
        "fade_in_curve": FadeCurve.S,
        "fade_out_curve": FadeCurve.EQUAL_POWER,
    },
    "sharing_the_clip": {"fade_in_ms": 3000, "fade_out_ms": 3000},
    "drifting": {
        "fade_in_ms": 900,
        "fade_out_ms": 700,
        "timing": {"steps": [], "drift_ppm": 400.0},
    },
}


@pytest.mark.parametrize("mixed_rates", [False, True], ids=["grid", "mixed_rates"])
@pytest.mark.parametrize("fades", list(FADES))
@pytest.mark.parametrize(
    "window",
    [(10.3, 11.8), (10.2, 10.6), (9.0, 10.4), (10.3, 13.7), (13.5, 14.0), (12.0, 13.6)],
)
def test_window_edge_inside_a_clip_fade_plays_the_stems_fade(
    tmp_path: Path, mixed_rates: bool, fades: str, window: tuple[float, float]
) -> None:
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    project = _layout_project(tmp_path, rate=RATE, first_start=0.0, gap_before={}, highpass=False)
    clips = [
        Clip(
            id="c",
            track_id="host",
            source_start=1.0,
            source_end=5.0,
            timeline_start=10.0,
            **FADES[fades],
        )
    ]
    if fades == "drifting":  # a window starts the clip's resampler afresh, which noise would show
        hum = np.sin(2 * np.pi * 60 * np.arange(40 * RATE) / RATE) * 8000
        with wave.open(str(tmp_path / "raw" / "host.wav"), "wb") as smooth:
            smooth.setnchannels(1)
            smooth.setsampwidth(2)
            smooth.setframerate(RATE)
            smooth.writeframes(hum.astype("<i2").tobytes())
    if mixed_rates:
        with wave.open(str(tmp_path / "raw" / "second.wav"), "wb") as other:
            other.setnchannels(1)
            other.setsampwidth(2)
            other.setframerate(44_100)
            other.writeframes(bytes(2 * 44_100))
        project.sources = [SourceRecording(id="second", path="raw/second.wav")]
        clips.append(
            Clip(
                id="later",
                track_id="host",
                source_id="second",
                source_start=0.0,
                source_end=1.0,
                timeline_start=30.0,
            )
        )
    project.timeline.clips = clips
    project.timeline.duration_sec = clips[-1].timeline_end
    stem_path = tmp_path / "stem.wav"
    render_track_from_timeline(project, project.tracks[0], stem_path, {}, engine=eng)
    segment = render_track_segment(
        project, "host", *window, tmp_path / "segment.wav", {}, engine=eng
    )
    got, first = _read_pcm(segment), round(window[0] * RATE)
    expected = _read_pcm(stem_path)[first : first + len(got)]
    if fades == "drifting":
        residual = float(np.sum((got - expected) ** 2))
        assert 10 * math.log10((residual + 1e-12) / float(np.sum(expected**2))) < -40
    else:
        assert float(np.max(np.abs(got - expected))) <= 1.0


def test_a_blend_near_the_timeline_start_widens_to_zero_and_stops(tmp_path: Path) -> None:
    """The widened start is clamped at 0, and a clamped edge does not move again."""
    from podcast_mcp.engines.timeline_render import _window_clear_of_blends
    from podcast_mcp.models import ClipJoinMode

    left = Clip(
        id="l",
        track_id="host",
        source_start=1.0,
        source_end=1.06,
        timeline_start=0.0,
        fade_out_ms=40,
    )
    right = Clip(
        id="r",
        track_id="host",
        source_start=5.0,
        source_end=8.0,
        timeline_start=0.06,
        fade_in_ms=40,
        join_in_mode=ClipJoinMode.CROSSFADE,
    )
    project = _plain_clips_project(tmp_path, [left, right])
    got = _window_clear_of_blends(project, project.tracks[0], [left, right], (0.05, 1.0), {})
    assert got == (0.0, 1.0)
