"""Tracks of different formats, late effects and bounces that belong together (#1449)."""

from __future__ import annotations

import itertools
import subprocess
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.edits.range_target import build_range_target
from podcast_mcp.engines.effect_filters import format_effect
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.pipeline.steps import mix_with_music
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import PlayService
from podcast_mcp.services.media.bounce import BounceRequest, BounceService

RATE = 48_000


def _tone(path: Path, *levels: float, hz: float = 440.0, rate: int = RATE, sec: float = 2) -> Path:
    """A sine with one amplitude per channel."""
    path.parent.mkdir(parents=True, exist_ok=True)
    wave = np.sin(2 * np.pi * hz * np.arange(round(sec * rate)) / rate)
    samples = (np.stack([wave * level for level in levels], axis=1) * 32767).astype("<i2")
    layout = ["-f", "s16le", "-ar", str(rate), "-ac", str(len(levels)), "-i", "-"]
    command = [FFmpegEngine().ffmpeg, "-v", "error", "-y", *layout, str(path)]
    subprocess.run(command, input=samples.tobytes(), check=True)
    return path


def _read(path: Path) -> tuple[int, np.ndarray]:
    """The file's rate and its samples, one column per channel."""
    probe = FFmpegEngine().probe(path)
    command = [FFmpegEngine().ffmpeg, "-v", "error", "-i", str(path), "-f", "f32le", "-"]
    raw = subprocess.run(command, check=True, capture_output=True).stdout
    return probe.sample_rate, np.frombuffer(raw, "<f4").reshape(-1, probe.channels)


def _level(samples: np.ndarray, rate: int, hz: float) -> list[float]:
    """The amplitude at ``hz`` of each channel over the middle second."""
    middle = samples[len(samples) // 2 - rate // 2 :][:rate]
    turn = np.exp(-2j * np.pi * hz * np.arange(rate) / rate)
    return [round(float(abs(turn @ channel)) * 2 / rate, 2) for channel in middle.T]


def test_the_order_of_the_tracks_does_not_choose_the_format_of_the_mix(tmp_path: Path) -> None:
    call = _tone(tmp_path / "call.wav", 0.2, hz=440, rate=16_000)
    voice = _tone(tmp_path / "voice.wav", 0.2, hz=10_000)
    music = _tone(tmp_path / "music.wav", 0.3, 0.1, hz=880)
    for number, order in enumerate(itertools.permutations([call, voice, music])):
        out = FFmpegEngine().mix_tracks([(path, 0.0) for path in order], tmp_path / f"{number}.wav")
        rate, mix = _read(out)
        assert rate == RATE
        assert _level(mix, rate, 440) == [0.2, 0.2]
        assert _level(mix, rate, 10_000) == [0.2, 0.2]
        assert _level(mix, rate, 880) == [0.3, 0.1]


def test_one_track_at_192_khz_does_not_make_the_mix_so(tmp_path: Path) -> None:
    levelled = _tone(tmp_path / "levelled.wav", 0.2, hz=440, rate=192_000)
    voice = _tone(tmp_path / "voice.wav", 0.2, hz=880, rate=44_100)
    for order in ([levelled, voice], [voice, levelled]):
        out = FFmpegEngine().mix_tracks(
            [(path, 0.0) for path in order], tmp_path / "mix.wav", peak_ceiling_db=-20.0
        )
        assert FFmpegEngine().probe(out).sample_rate == RATE


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize(("rate", "mixed"), [(192_000, RATE), (96_000, 96_000)])
def test_only_a_rate_that_no_one_recorded_at_comes_down(
    tmp_path: Path, count: int, rate: int, mixed: int
) -> None:
    tracks = [(_tone(tmp_path / f"{n}.wav", 0.2, hz=440, rate=rate), 0.0) for n in range(count)]
    for ceiling in (None, -20.0):
        out = FFmpegEngine().mix_tracks(tracks, tmp_path / "mix.wav", peak_ceiling_db=ceiling)
        assert FFmpegEngine().probe(out).sample_rate == mixed


def test_tracks_of_one_format_mix_in_it(tmp_path: Path) -> None:
    tracks = [(_tone(tmp_path / f"{hz}.wav", 0.2, hz=hz, rate=32_000), 0.0) for hz in (440, 880)]
    rate, mix = _read(FFmpegEngine().mix_tracks(tracks, tmp_path / "mix.wav"))
    assert (rate, mix.shape[1]) == (32_000, 1)


def test_parts_of_different_formats_join_at_their_own_speed(tmp_path: Path) -> None:
    parts = [
        _tone(tmp_path / "a.wav", 0.2, hz=440, rate=44_100),
        _tone(tmp_path / "b.wav", 0.2, 0.2, hz=600),
        _tone(tmp_path / "c.wav", 0.2, hz=880),
    ]
    rate, joined = _read(FFmpegEngine().join_audio_parts(parts, tmp_path / "out.wav"))
    assert abs(len(joined) - 6 * rate) <= 2
    for index, hz in enumerate((440, 600, 880)):
        assert _level(joined[index * 2 * rate :][: 2 * rate], rate, hz) == [0.2, 0.2]


def _rnnoise_model(path: Path) -> Path:
    """A model of zeros, which lets half of everything through."""

    def zeros(count: int) -> str:
        return " ".join(["0"] * count)

    lines = ["rnnoise-nu model file version 1"]
    layers = [(42, 24, 0), (24, 24, 2), (90, 48, 2), (114, 96, 2), (96, 22, 1), (24, 1, 1)]
    for index, (inputs, size, activation) in enumerate(layers):
        lines.append(f"{inputs} {size} {activation}")
        gates = 3 if index in (1, 2, 3) else 1
        lines.append(zeros(inputs * size * gates))
        if gates == 3:
            lines.append(zeros(size * size * 3))
        lines.append(zeros(size * gates))
    path.write_text("\n".join(lines) + "\n")
    return path


@pytest.mark.parametrize("effect", ["afftdn", "arnndn"])
@pytest.mark.parametrize("rate", [44_100, RATE])
def test_noise_reduction_keeps_a_track_in_time(tmp_path: Path, effect: str, rate: int) -> None:
    params = {"model": str(_rnnoise_model(tmp_path / "m.rnnn"))} if effect == "arnndn" else {}
    burst = np.zeros(rate * 2, dtype="<f4")
    burst[rate // 2 : rate] = np.random.default_rng(1).normal(0, 0.1, rate - rate // 2)
    pcm = ["-f", "f32le", "-ar", str(rate), "-ac", "1"]
    chain = format_effect(effect, params)
    assert chain is not None
    command = [FFmpegEngine().ffmpeg, "-v", "error", *pcm, "-i", "-", "-af", chain, *pcm, "-"]
    raw = subprocess.run(command, input=burst.tobytes(), check=True, capture_output=True).stdout
    played = np.frombuffer(raw, "<f4")

    size = 1 << 18
    spectrum = np.fft.rfft(played, size) * np.conj(np.fft.rfft(burst, size))
    late = int(np.argmax(np.abs(np.fft.irfft(spectrum, size))))
    assert min(late, size - late) <= 1
    assert abs(len(played) - len(burst)) <= 480


def _show(minimal_project: Path, tracks: dict[str, tuple[float, float, float]]) -> ProjectWorkspace:
    """One tone per track: ``{id: (Hz, level, seconds)}``."""
    ws = ProjectWorkspace.open(minimal_project)
    root = ws.project.workspace_path()
    ws.project.tracks, ws.project.timeline.clips = [], []
    for name, (hz, level, sec) in tracks.items():
        _tone(root / "raw" / f"{name}.wav", level, hz=hz, sec=sec)
        media = MediaAsset(path=f"raw/{name}.wav", duration_sec=sec)
        ws.project.tracks.append(
            Track(id=name, label=name.title(), role=TrackRole.DIALOGUE, media=media)
        )
        span = {"source_start": 0.0, "source_end": sec, "timeline_start": 0.0}
        ws.project.timeline.clips.append(Clip(id=name, track_id=name, **span))
    ws.project.timeline.duration_sec = max(sec for _, _, sec in tracks.values())
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.save()
    return ws


def test_a_selection_with_a_silent_stretch_plays_at_the_right_speed(minimal_project: Path) -> None:
    ws = _show(minimal_project, {"host": (440, 0.2, 6), "guest": (600, 0.2, 12)})
    parts = [RangeInterval(start=2, end=4), RangeInterval(start=9, end=12)]
    target = build_range_target(ws.project, parts, ["host", "guest"])
    rate, played = _read(PlayService(ws).play_selected_range(target))
    assert abs(len(played) - 10 * rate) <= rate // 100
    assert max(_level(played[-2 * rate :], rate, 600)) == 0.2


@pytest.mark.parametrize("mixed", ["mixed", "edited since", "never"])
def test_tracks_bounced_one_at_a_time_add_up_to_the_mix(minimal_project: Path, mixed: str) -> None:
    ws = _show(minimal_project, {"host": (440, 0.1, 4), "guest": (600, 0.95, 4)})
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.project.tracks[1].fader_db = 6.0
        ws.save()
        if mixed != "never":
            mix_with_music(ws.project, ws.effective_config())
        if mixed == "edited since":
            ws.project.timeline.clips[0].source_end = 3.9
            ws.save()
    levels = {}
    for ids in (["host", "guest"], ["host"], ["guest"]):
        [path] = BounceService(ws).bounce(BounceRequest(track_ids=ids))
        rate, samples = _read(path)
        levels["+".join(ids)] = [max(_level(samples, rate, hz)) for hz in (440, 600)]
    assert levels["host"][0] == levels["host+guest"][0] < 0.06
    assert levels["guest"][1] == levels["host+guest"][1]


def test_a_bounced_range_is_as_long_as_it_was_asked(minimal_project: Path) -> None:
    ws = _show(minimal_project, {"host": (440, 0.2, 4), "guest": (600, 0.2, 12)})
    bounce = BounceService(ws).bounce
    names = []
    for start, end, want in ((3, 9, 6), (5, 9, 4), (10, 99, 2), (5, None, 7)):
        [path] = bounce(BounceRequest(track_ids=["host"], start_s=start, end_s=end))
        names.append(path)
        rate, samples = _read(path)
        assert len(samples) / rate == pytest.approx(want, abs=0.01)
    assert len(set(names)) == 4
    target = build_range_target(ws.project, [RangeInterval(start=3, end=9)], ["host"])
    rate, samples = _read(bounce(BounceRequest(exact_range=target))[0])
    assert len(samples) / rate == pytest.approx(6.0, abs=0.01)
