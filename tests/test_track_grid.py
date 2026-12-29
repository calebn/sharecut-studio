"""A track's clips sit on one integer sample grid, so a window and the stem agree (#2456)."""

from __future__ import annotations

import math
import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.engines import clip_sources
from podcast_mcp.engines import track_grid as track_grid_module
from podcast_mcp.engines.audio import sources
from podcast_mcp.engines.ffmpeg import FFmpegEngine, LateMpegAudioError
from podcast_mcp.engines.media_seek import MediaSeek
from podcast_mcp.engines.timeline_render import render_track_from_timeline
from podcast_mcp.engines.track_grid import track_grid
from podcast_mcp.engines.track_placement import placed_track_audio
from podcast_mcp.models import (
    Clip,
    ClipMuteRegion,
    EpisodeProject,
    MediaAsset,
    RoomToneFill,
    SourceRecording,
    Track,
    TrackRole,
)

LENGTHS = [2.0123457 + 0.0371 * index for index in range(16)]
SKIP = 0.3000013


def _write_wav(path: Path, seconds: float, rate: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    noise = np.random.default_rng(rate).standard_normal(round(seconds * rate)) * 0.1
    with wave.open(str(path), "wb") as audio_file:
        audio_file.setnchannels(1)
        audio_file.setsampwidth(2)
        audio_file.setframerate(rate)
        audio_file.writeframes((np.clip(noise, -1, 1) * 32767).astype("<i2").tobytes())


def _project(root: Path, rates: dict[str, int]) -> EpisodeProject:
    project = EpisodeProject.create("grid", str(root))
    for name, rate in rates.items():
        _write_wav(root / "raw" / f"{name}.wav", 60.0, rate)
    first = next(iter(rates))
    project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path=f"raw/{first}.wav", duration_sec=60.0),
        )
    ]
    project.sources = [
        SourceRecording(id=name, path=f"raw/{name}.wav", duration_sec=60.0) for name in rates
    ]
    return project


def _joined_clips(source_ids: list[str | None], gap_after: dict[int, float] | None = None):
    clips = []
    timeline = source = 0.0
    for index, length in enumerate(LENGTHS):
        clips.append(
            Clip(
                id=f"c{index}",
                track_id="host",
                source_id=source_ids[index % len(source_ids)],
                source_start=source,
                source_end=source + length,
                timeline_start=timeline,
            )
        )
        timeline += length + (gap_after or {}).get(index, 0.0)
        source += length + SKIP
    return clips


def _frame(seconds: float, rate: int) -> int:
    return math.floor(seconds * rate + 0.5)


@pytest.fixture
def engine() -> FFmpegEngine:
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    return eng


def _piece_lengths(audio, rate: int) -> list[int]:
    lengths = []
    for leaf in sources(audio):
        seek = MediaSeek.at(leaf.src_start, lead_sec=0.0)
        lengths.append(
            seek.first_sample(leaf.src_end, rate) - seek.first_sample(leaf.src_start, rate)
        )
    return lengths


@pytest.mark.parametrize("rate", [44_100, 48_000])
def test_a_joined_run_is_cut_into_pieces_that_sum_to_the_clip_edges(
    tmp_path: Path, engine: FFmpegEngine, rate: int
) -> None:
    project = _project(tmp_path, {"host": rate})
    clips = _joined_clips([None])
    track = project.tracks[0]
    grid = track_grid(project, track, clips, engine)
    assert grid is not None
    assert grid.rate == rate

    stem = placed_track_audio(project, track, clips, grid=grid)
    expected = [
        _frame(clip.timeline_end, rate) - _frame(clip.timeline_start, rate) for clip in clips
    ]
    assert _piece_lengths(stem.audio, rate) == expected
    assert sum(expected) == _frame(clips[-1].timeline_end, rate)
    assert sum(expected) == {44_100: 1_616_244, 48_000: 1_759_177}[rate]

    window = (clips[3].timeline_start + 0.37, clips[12].timeline_start + 0.61)
    windowed = placed_track_audio(project, track, clips, grid=grid, window=window)
    first, last = _frame(window[0], rate), _frame(window[1], rate)
    cut = _piece_lengths(windowed.audio, rate)
    assert sum(cut) == last - first
    assert cut[1:-1] == expected[4:12]
    assert windowed.extent is not None
    assert windowed.extent.seconds == pytest.approx((last - first) / rate, abs=1e-5)


def test_a_window_piece_starts_on_the_stem_sample_of_its_source(
    tmp_path: Path, engine: FFmpegEngine
) -> None:
    project = _project(tmp_path, {"host": 48_000})
    clips = _joined_clips([None])
    track = project.tracks[0]
    grid = track_grid(project, track, clips, engine)
    assert grid is not None
    stem = placed_track_audio(project, track, clips, grid=grid)
    start = clips[9].timeline_start + 0.37
    windowed = placed_track_audio(project, track, clips, grid=grid, window=(start, start + 1.0))
    leaf = sources(windowed.audio)[0]
    offset = _frame(clips[9].timeline_start, 48_000)
    clip_first = grid.source_frame(leaf.path, clips[9].source_start)
    window_first = grid.source_frame(leaf.path, leaf.src_start)
    assert window_first == clip_first + _frame(start, 48_000) - offset
    assert sources(stem.audio)[9].src_start == pytest.approx(clips[9].source_start)


def test_a_track_of_mixed_sample_rates_keeps_float_placement(
    tmp_path: Path, engine: FFmpegEngine
) -> None:
    project = _project(tmp_path, {"wide": 48_000, "narrow": 22_050})
    clips = _joined_clips(["wide", "narrow"])[:4]
    track = project.tracks[0]
    assert track_grid(project, track, clips, engine) is None

    placed = placed_track_audio(project, track, clips, grid=None)
    assert [leaf.src_end - leaf.src_start for leaf in sources(placed.audio)] == [
        clip.source_end - clip.source_start for clip in clips
    ]
    project.timeline.clips = clips
    output = tmp_path / "mixed.wav"
    render_track_from_timeline(project, track, output, {}, engine=engine)
    with wave.open(str(output)) as rendered:
        assert rendered.getnframes() > 0


def test_a_track_above_the_grid_rate_limit_keeps_float_placement(
    tmp_path: Path, engine: FFmpegEngine
) -> None:
    project = _project(tmp_path, {"host": 384_000})
    clips = _joined_clips([None])[:2]
    assert track_grid(project, project.tracks[0], clips, engine) is None


def test_an_unprobeable_recording_has_no_grid(tmp_path: Path, engine: FFmpegEngine) -> None:
    project = _project(tmp_path, {"host": 48_000})
    (tmp_path / "raw" / "junk.bin").write_bytes(b"this is not audio")
    project.sources.append(SourceRecording(id="junk", path="raw/junk.bin", duration_sec=1.0))
    clips = _joined_clips(["host", "junk"])[:4]
    assert track_grid(project, project.tracks[0], clips, engine) is None
    assert track_grid(project, project.tracks[0], clips[:1], engine) is not None


def test_track_grid_reads_the_container_lead_from_the_engine_or_the_probe_cache(
    tmp_path: Path, engine: FFmpegEngine
) -> None:
    project = _project(tmp_path, {"host": 48_000})
    clips = _joined_clips([None])[:2]
    track = project.tracks[0]

    class _Engine:
        def audio_start_sec(self, path: Path) -> float:
            return 0.25

    with_engine = track_grid(project, track, clips, _Engine())  # type: ignore[arg-type]
    without = track_grid(project, track, clips)
    assert with_engine is not None and without is not None
    assert {seek.lead_us for seek in with_engine.seeks.values()} == {250_000}
    assert {seek.lead_us for seek in without.seeks.values()} == {0}
    assert without == track_grid(project, track, clips, engine)


def test_an_unreadable_audio_start_propagates_instead_of_returning_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, {"host": 48_000})
    clips = _joined_clips([None])[:2]

    def late(_path: Path) -> float:
        raise LateMpegAudioError

    monkeypatch.setattr(track_grid_module, "audio_start_sec", late)
    with pytest.raises(LateMpegAudioError):
        track_grid(project, project.tracks[0], clips)


def test_a_window_decides_grid_or_float_from_the_whole_track(
    tmp_path: Path, engine: FFmpegEngine
) -> None:
    project = _project(tmp_path, {"wide": 48_000, "narrow": 22_050})
    clips = _joined_clips(["wide", "narrow"])[:6]
    track = project.tracks[0]
    assert track_grid(project, track, clips, engine) is None
    # Clip 0 alone is one rate, but the stem has no grid, so the window must not either.
    window = (clips[0].timeline_start + 0.1, clips[0].timeline_end - 0.1)
    assert track_grid(project, track, clips, engine, window=window) is None
    # A uniform track still gets a grid for a window, with seeks for the window's clips only.
    uniform = _project(tmp_path / "uniform", {"wide": 48_000})
    clips = _joined_clips(["wide"])[:6]
    grid = track_grid(uniform, uniform.tracks[0], clips, engine, window=window)
    assert grid is not None
    assert len(grid.seeks) == 1


def test_grid_resolves_each_recording_once_per_render(
    tmp_path: Path, engine: FFmpegEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, {"host": 48_000, "alternate": 48_000})
    clips = _joined_clips([None, "alternate"])
    resolved = []
    resolve = clip_sources.resolve_clip_audio_path

    def observe(project: EpisodeProject, track: Track, clip: Clip) -> Path:
        resolved.append(clip.source_id)
        return resolve(project, track, clip)

    monkeypatch.setattr(clip_sources, "resolve_clip_audio_path", observe)
    grid = track_grid(project, project.tracks[0], clips, engine, window=(0.25, 0.5))
    assert grid is not None
    assert set(grid.seeks) == {tmp_path / "raw" / "host.wav"}
    assert resolved == [None, "alternate"]


def test_grid_resolves_each_mute_fill_once_per_render(
    tmp_path: Path, engine: FFmpegEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, {"host": 48_000, "bed": 48_000})
    clips = _joined_clips([None])[:4]
    for clip, source_id in zip(clips, [None, "bed", "bed", "bed"], strict=True):
        clip.mute_regions = [
            ClipMuteRegion(
                start_s=clip.source_start + 0.1,
                end_s=clip.source_start + 0.2,
                fill=RoomToneFill(start_s=0.3, end_s=0.45, source_id=source_id),
            )
        ]
    calls = []
    resolve = clip_sources._source_audio_path

    def observe(project, track, source_id, *, owner):
        if owner.endswith(" fill"):
            calls.append(source_id)
        return resolve(project, track, source_id, owner=owner)

    monkeypatch.setattr(clip_sources, "_source_audio_path", observe)
    track = project.tracks[0]
    window = (clips[0].timeline_start + 0.1, clips[0].timeline_end - 0.1)
    grid = track_grid(project, track, clips, engine, window=window)
    assert grid is not None and grid.rate == 48_000
    assert set(grid.seeks) == {tmp_path / "raw" / "host.wav"}
    assert calls == [None, "bed"]

    # The separate grid pass must not keep a previous rate or missing source result.
    _write_wav(tmp_path / "raw" / "bed.wav", 1.0, 22_050)
    calls.clear()
    assert track_grid(project, track, clips, engine, window=window) is None
    assert calls == [None, "bed"]

    (tmp_path / "raw" / "bed.wav").unlink()
    calls.clear()
    grid = track_grid(project, track, clips, engine, window=window)
    assert grid is not None and grid.rate == 48_000
    assert calls == [None, "bed", "bed", "bed"]
    with pytest.raises(FileNotFoundError, match="clip c2 fill"):
        track_grid(
            project,
            track,
            clips,
            engine,
            window=(clips[2].timeline_start, clips[2].timeline_end),
        )
