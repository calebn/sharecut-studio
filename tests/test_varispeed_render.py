"""A clip whose recorder's clock drifted plays at its rate in the render (#5589, part 2)."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import play_audit, render_clock, varispeed
from podcast_mcp.engines.audio import (
    VARISPEED_BASE_RATE,
    At,
    MixAudio,
    SourceAudio,
    VarispeedAudio,
    placed_sources,
    postorder,
    rendered_sources,
)
from podcast_mcp.engines.audio_basis import audio_basis
from podcast_mcp.engines.audio_eval import plan_audio
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.timeline_render import render_track_from_timeline, render_track_segment
from podcast_mcp.engines.track_grid import track_grid
from podcast_mcp.engines.track_placement import placed_track_audio
from podcast_mcp.models import Clip, EpisodeProject, MediaAsset, Track, TrackRole
from podcast_mcp.models.timeline import ClipMuteRegion

DEFAULTS = load_defaults()
RATE = 48000
TONE_HZ = 1000.0
PPM = 1000.0
SCALE = 1 + PPM * 1e-6


@pytest.fixture(autouse=True)
def _needs_ffmpeg() -> None:
    if not FFmpegEngine().check_available()[0]:
        pytest.skip("ffmpeg not available")


def _write(path: Path, samples: np.ndarray, rate: int = RATE) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(np.round(np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
    return path


def _read(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as audio:
        raw = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")
    return raw.astype(np.float64) / 32767


def _tone(seconds: float) -> np.ndarray:
    return 0.5 * np.sin(2 * np.pi * TONE_HZ * np.arange(round(seconds * RATE)) / RATE)


def _project(tmp_path: Path, clips: list[Clip], seconds: float = 10.0) -> EpisodeProject:
    ws = tmp_path / "ws"
    _write(ws / "raw" / "host.wav", _tone(seconds))
    project = EpisodeProject.create("drift_render", str(ws))
    project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=seconds),
        )
    ]
    project.timeline.clips = clips
    return project


def _clip(steps: list[dict] | None = None, ppm: float = PPM, **kw: float) -> Clip:
    base = {"id": "a", "track_id": "host", "source_start": 1.0, "source_end": 9.0}
    timing = {"steps": steps or [], "drift_ppm": ppm} if ppm or steps else None
    return Clip.model_validate({**base, "timeline_start": 0.5, **kw, "timing": timing})


def _render(project: EpisodeProject) -> np.ndarray:
    out = Path(project.workspace_path()) / "stem.wav"
    render_track_from_timeline(project, project.tracks[0], out, DEFAULTS, engine=FFmpegEngine())
    return _read(out)


def _expected(clip: Clip, length: int) -> np.ndarray:
    """The tone each timeline sample of ``clip`` should play, read through its timing."""
    wanted = np.zeros(length)
    for frame in range(round(clip.timeline_start * RATE), round(clip.timeline_end * RATE)):
        source = clip.timeline_to_source(frame / RATE)
        if source is not None:
            wanted[frame] = 0.5 * np.sin(2 * np.pi * TONE_HZ * source)
    return wanted


def _varispeeds(project: EpisodeProject) -> list[VarispeedAudio]:
    track = project.tracks[0]
    grid = track_grid(project, track, project.clips, FFmpegEngine())
    audio = placed_track_audio(project, track, project.clips, grid=grid).audio
    return [node for node in postorder(audio) if isinstance(node, VarispeedAudio)]


def test_a_drifting_clip_plays_its_timeline_length_at_the_lower_pitch(tmp_path: Path) -> None:
    clip = _clip()
    project = _project(tmp_path, [clip])
    stem = _render(project)
    assert stem.size == round(clip.timeline_end * RATE)
    assert clip.timeline_end == pytest.approx(0.5 + 8 * SCALE)
    wanted = _expected(clip, stem.size)
    # Away from the clip's edge fades, every sample is the source read at the drifted time.
    body = slice(round(0.6 * RATE), stem.size - round(0.1 * RATE))
    assert np.abs(stem[body] - wanted[body]).max() < 2e-3
    assert np.abs(stem[: round(0.5 * RATE) - 1]).max() == 0


def test_only_a_drifting_clip_gets_a_varispeed(tmp_path: Path) -> None:
    assert _varispeeds(_project(tmp_path / "plain", [_clip(ppm=0)])) == []
    (node,) = _varispeeds(_project(tmp_path / "drift", [_clip()]))
    assert node.rate == pytest.approx(SCALE, abs=1e-6)
    assert round(node.duration_sec * RATE) == round(8 * SCALE * RATE)


def test_each_piece_of_a_drifting_mapped_clip_fills_its_cell(tmp_path: Path) -> None:
    skip = {"at": 4.0, "delta_sec": -0.25, "quiet": {"start_s": 3.9, "end_s": 4.3}}
    clip = _clip([skip, {"at": 6.0, "delta_sec": 0.2}])
    project = _project(tmp_path, [clip])
    assert len(_varispeeds(project)) == 3
    stem = _render(project)
    assert stem.size == round(clip.timeline_end * RATE)
    wanted = _expected(clip, stem.size)
    for _src_a, _src_b, tl_a in clip.virtual_pieces():
        inside = slice(round((tl_a + 0.1) * RATE), round((tl_a + 1.0) * RATE))
        assert np.abs(stem[inside] - wanted[inside]).max() < 2e-3


def test_a_window_plays_what_the_stem_plays(tmp_path: Path) -> None:
    project = _project(tmp_path, [_clip()])
    stem = _render(project)
    out = Path(project.workspace_path()) / "window.wav"
    render_track_segment(project, "host", 3.0, 5.0, out, DEFAULTS, engine=FFmpegEngine())
    window = _read(out)
    assert window.size == 2 * RATE
    # The window starts its varispeed on a whole source frame, so it can lead or trail the
    # stem by under half a sample (0.033 at this tone's steepest slope), never more.
    inner = slice(64, window.size - 64)
    here, there = window[inner], stem[3 * RATE : 5 * RATE][inner]
    assert np.abs(here - there).max() < 0.033
    slope = np.gradient(there)
    lag = float(np.dot(here - there, slope) / np.dot(slope, slope))
    assert abs(lag) <= 0.5


def test_the_clock_follows_a_source_frame_through_the_varispeed(tmp_path: Path) -> None:
    impulse = np.zeros(RATE)
    impulse[RATE // 2] = 0.9
    path = _write(tmp_path / "impulse.wav", impulse)
    body = SourceAudio(path, 0.0, 1.0)
    audio = MixAudio(
        At(0.0, SourceAudio(_write(tmp_path / "quiet.wav", np.zeros(RATE)), 0.0, 1.0)),
        (At(0.25, VarispeedAudio(body, 1.01, 1.01)),),
    )
    out = tmp_path / "out.wav"
    clock_path = tmp_path / "clock.json"
    FFmpegEngine().render_timeline(out, audio, "anull", clock_path=clock_path)
    samples = _read(out)
    placed = rendered_sources(audio, render_clock.read_render_clock(clock_path))
    leaf = next(source for source in placed if source.source.path == path)
    peak = int(np.argmax(np.abs(samples)))
    assert abs(leaf.frame(leaf.source_first_frame + RATE // 2) - peak) <= 1
    assert abs(peak - round((0.25 + 0.5 * 1.01) * RATE)) <= 1


def test_placed_sources_put_a_drifting_leaf_on_the_timeline() -> None:
    leaf = SourceAudio(Path("a.wav"), 2.0, 12.0, fade_in_sec=0.1, fade_out_sec=0.2)
    audio = MixAudio(
        At(0.0, SourceAudio(Path("b.wav"), 0, 1)), (At(3.0, VarispeedAudio(leaf, 1.001, 10.01)),)
    )
    placed = next(p for p in placed_sources(audio, crossfade_curve="tri") if p.source is leaf)
    assert placed.timeline_start == 3.0
    assert placed.rate == pytest.approx(1.001, abs=1e-12)
    assert placed.timeline_at(12.0) == pytest.approx(13.01)
    assert placed.source_at(13.01) == pytest.approx(12.0)
    fade_in, fade_out = placed.ramps
    assert fade_in.end == pytest.approx(3.0 + 0.1 * 1.001)
    assert (fade_out.start, fade_out.end) == pytest.approx((13.01 - 0.2 * 1.001, 13.01))


def test_the_evaluator_leaves_a_varispeed_to_the_render() -> None:
    audio = VarispeedAudio(SourceAudio(Path("a.wav"), 0.0, 1.0), 1.001, 1.001)

    def reader(path: Path) -> object:
        raise AssertionError(f"the plan read {path} before declining")

    assert plan_audio(audio, crossfade_curve="tri", reader=reader, sample_rate=RATE) is None


def test_the_drift_rate_is_part_of_the_stem_hash(tmp_path: Path) -> None:
    def stem_hash(clip: Clip) -> str:
        project = _project(tmp_path / clip.model_dump_json()[-40:].replace("/", "_"), [clip])
        return play_audit._track_render_hash(project, "host", defaults=DEFAULTS)

    plain = stem_hash(_clip(ppm=0))
    assert stem_hash(_clip()) not in {plain, stem_hash(_clip(ppm=PPM / 2))}
    # The rate counts for a clip with steps too.
    step = {"at": 6.0, "delta_sec": 0.2}
    assert stem_hash(_clip([step], ppm=0)) != stem_hash(_clip([step]))


def test_the_resampler_setting_redoes_the_stem_and_keeps_approvals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, [_clip()])

    def digests() -> tuple[str, str]:
        stem = play_audit._track_render_hash(project, "host", defaults=DEFAULTS)
        return stem, audio_basis(project, defaults=DEFAULTS)

    stem, approval = digests()
    monkeypatch.setattr(varispeed, "VARISPEED_PHASE_SHIFT", varispeed.VARISPEED_PHASE_SHIFT + 1)
    new_stem, new_approval = digests()
    assert new_stem != stem
    assert new_approval == approval


def test_a_drifting_clip_crossfades_into_a_plain_one(tmp_path: Path) -> None:
    left = _clip(id="a", source_start=1.0, source_end=4.0)
    right = Clip.model_validate(
        {
            "id": "b",
            "track_id": "host",
            "source_start": 5.0,
            "source_end": 8.0,
            "timeline_start": left.timeline_end,
            "join_in_mode": "crossfade",
        }
    )
    project = _project(tmp_path, [left, right])
    stem = _render(project)
    assert stem.size == round(right.timeline_end * RATE)
    join = round(left.timeline_end * RATE)
    wanted = _expected(left, stem.size) + _expected(right, stem.size)
    for part in (slice(round(0.6 * RATE), join - RATE // 5), slice(join + RATE // 5, -RATE // 5)):
        assert np.abs(stem[part] - wanted[part]).max() < 2e-3


def test_a_drifting_leaf_offset_follows_source_time() -> None:
    leaf = SourceAudio(Path("a.wav"), 2.0, 12.0)
    audio = MixAudio(
        At(0.0, SourceAudio(Path("b.wav"), 0, 1)), (At(3.0, VarispeedAudio(leaf, 1.001, 10.01)),)
    )
    drifting = next(p for p in placed_sources(audio, crossfade_curve="tri") if p.source is leaf)
    assert drifting.offset_at(2.0) == pytest.approx(1.0)
    assert drifting.offset_at(12.0) == pytest.approx(drifting.timeline_at(12.0) - 12.0)
    plain = SourceAudio(Path("c.wav"), 0.3, 7.7)
    (_, steady) = placed_sources(
        MixAudio(At(0.0, SourceAudio(Path("b.wav"), 0, 1)), (At(1.1, plain),)),
        crossfade_curve="tri",
    )
    # At rate 1 the offset is the old constant, bit for bit.
    assert steady.offset_at(5.0) == steady.timeline_start - steady.source.src_start


def test_a_mute_region_inside_a_drifting_clip_silences_its_drifted_span(tmp_path: Path) -> None:
    clip = _clip()
    clip.mute_regions = [ClipMuteRegion(start_s=7.0, end_s=8.0)]
    project = _project(tmp_path, [clip])
    stem = _render(project)
    fade = clip.mute_regions[0].fade_out_ms / 1000 * SCALE + 0.002
    silent_from, silent_to = clip.source_to_timeline(7.0), clip.source_to_timeline(8.0)
    # Source seconds 7 to 8 play 6 to 7 ms later than at rate 1, more than the margins
    # below, so a mute placed at rate-1 positions fails both the silence and the tone.
    assert silent_from == pytest.approx(0.5 + 6.0 * SCALE)
    silent = slice(round((silent_from + fade) * RATE), round((silent_to - fade) * RATE))
    assert np.abs(stem[silent]).max() == 0
    wanted = _expected(clip, stem.size)
    for heard in (
        slice(round(1.0 * RATE), round((silent_from - 0.001) * RATE)),
        slice(round((silent_to + fade) * RATE), round(8.4 * RATE)),
    ):
        assert np.abs(stem[heard] - wanted[heard]).max() < 2e-3


def test_clips_at_different_rates_on_one_track_each_play_at_their_own(tmp_path: Path) -> None:
    fast = _clip(id="a", source_start=1.0, source_end=4.0)
    slow = _clip(id="b", ppm=-PPM, source_start=5.0, source_end=8.0, timeline_start=5.0)
    project = _project(tmp_path, [fast, slow])
    assert sorted(node.rate for node in _varispeeds(project)) == pytest.approx(
        [1 - PPM * 1e-6, SCALE], abs=1e-6
    )
    stem = _render(project)
    assert stem.size == round(slow.timeline_end * RATE)
    wanted = _expected(fast, stem.size) + _expected(slow, stem.size)
    for clip in (fast, slow):
        inside = slice(
            round((clip.timeline_start + 0.1) * RATE), round((clip.timeline_end - 0.1) * RATE)
        )
        assert np.abs(stem[inside] - wanted[inside]).max() < 2e-3
    gap = slice(
        round((fast.timeline_end + 0.01) * RATE), round((slow.timeline_start - 0.01) * RATE)
    )
    assert np.abs(stem[gap]).max() == 0


def test_an_untimed_clip_still_plays_its_source_samples_bit_for_bit(tmp_path: Path) -> None:
    project = _project(tmp_path, [_clip(ppm=0)])
    assert _varispeeds(project) == []
    stem = _render(project)
    source = _read(Path(project.workspace_path()) / "raw" / "host.wav")
    # Timeline 0.5 plays source 1.0: away from the edges the stem is the source, unresampled.
    body = slice(round(0.6 * RATE), round(8.4 * RATE))
    shift = round(0.5 * RATE)
    assert np.array_equal(stem[body], source[body.start + shift : body.stop + shift])


@pytest.mark.parametrize("ppm", [0.2, -80.2, 299.8, -999.8])
def test_a_drift_rate_coprime_to_the_base_rate_renders_at_its_rate_and_length(
    tmp_path: Path, ppm: float
) -> None:
    tone_hz, rate = 10_000.0, 1 + ppm * 1e-6
    path = _write(
        tmp_path / "tone.wav", 0.5 * np.sin(2 * np.pi * tone_hz * np.arange(2 * RATE) / RATE)
    )
    out = tmp_path / "out.wav"
    FFmpegEngine().render_timeline(
        out, VarispeedAudio(SourceAudio(path, 0.0, 2.0), rate, 2 * rate), "anull"
    )
    samples = _read(out)
    assert samples.size == round(2 * rate * RATE)
    body = np.arange(RATE // 10, samples.size - RATE // 10)
    turns = np.exp(-2j * np.pi * tone_hz * body / RATE)
    blocks = (samples[body] * turns)[: body.size // 480 * 480].reshape(-1, 480).sum(axis=1)
    slope = np.polyfit(np.arange(blocks.size) * 480 / RATE, np.unwrap(np.angle(blocks)), 1)[0]
    played = tone_hz + slope / (2 * np.pi)
    assert abs(tone_hz / played - rate) <= 0.5 / VARISPEED_BASE_RATE + 5e-9


def test_a_delayed_clip_at_a_measured_drift_rate_renders(tmp_path: Path) -> None:
    clip = _clip(ppm=79.9, source_end=7.0)
    stem = _render(_project(tmp_path, [clip]))
    assert stem.size == round(clip.timeline_end * RATE)
    wanted = _expected(clip, stem.size)
    body = slice(round(0.6 * RATE), stem.size - round(0.1 * RATE))
    assert np.abs(stem[body] - wanted[body]).max() < 2e-3
