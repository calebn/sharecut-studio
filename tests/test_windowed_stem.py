"""A one-cut approve reads a window of each fresh stem and decides as on whole stems (#6503)."""

from __future__ import annotations

import json
import re
import shutil
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import (
    cut_proof,
    cut_safety,
    cut_source_remove,
    verdict_cache,
)
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.engines import level_profile, windowed_rms
from podcast_mcp.engines.audio_audit import build_track_rms_caches
from podcast_mcp.engines.level_profile import file_level_profile, held_file_profile
from podcast_mcp.engines.pcm_cache import RMS_SAMPLE_RATE, TrackRmsCache
from podcast_mcp.engines.play_audit import clear_stem_hash, stem_path, write_stem_hash
from podcast_mcp.engines.timeline_render import render_track_from_timeline
from podcast_mcp.engines.windowed_rms import WindowedTrackRmsCache
from podcast_mcp.models import (
    CutIntent,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    GateFill,
    ProcessingChain,
    ProcessingEffect,
    TranscriptWord,
)
from podcast_mcp.models.edit_inverses import GateFillSource
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.wav_pcm import decode_integer_pcm_mono
from test_windowed_approve import CUTS, SECONDS, _project

TRACKS = ("host", "guest")
RATES = (16_000, 22_050, 24_000, 32_000, 44_100, 48_000, 88_200, 96_000)
WINDOWS = ((0.0, 6.0), (18.0, 27.0), (54.0, 60.0), (57.0, 70.0))


def _wav(path: Path, audio: np.ndarray, rate: int, *, channels: int = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
        handle.writeframes(np.repeat(pcm[:, None], channels, axis=1).tobytes())


def _read(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as handle:
        raw = handle.readframes(handle.getnframes())
        pcm = np.frombuffer(raw, dtype="<i2")[:: handle.getnchannels()]
        return pcm.astype(np.float64) / 32767, handle.getframerate()


def _noise_stem(path: Path, rate: int, *, channels: int = 1, seconds: int = 60) -> Path:
    audio = np.random.default_rng(3).normal(0.0, 0.05, seconds * rate)
    audio[20 * rate : 25 * rate] = 0.0
    _wav(path, audio, rate, channels=channels)
    return path


def _independent_stem(
    path: Path, rate: int, *, channels: int, width: int = 2, seconds: int = 60
) -> Path:
    """Noise that differs between channels, with every pairing of full-scale and unit samples.

    A repeated channel would not show how two channels are mixed: any mean of it is exact.
    """
    full = 2 ** (8 * width - 1) - 1
    rng = np.random.default_rng(3)
    frames = np.rint(rng.normal(0.0, 0.05, (seconds * rate, channels)) * full).astype(np.int64)
    frames[20 * rate : 25 * rate] = 0
    edges = (full, -full - 1, full - 1, -full, 1, -1, 0)
    pairs = np.array([[left, right] for left in edges for right in edges])
    for at in (rate, 19 * rate, 55 * rate, seconds * rate - len(pairs)):
        frames[at : at + len(pairs)] = pairs[:, :channels]
    little = frames.astype("<i4").reshape(-1, 1).view(np.uint8)[:, :width]
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(width)
        handle.setframerate(rate)
        handle.writeframes(little.tobytes())
    return path


def _held(path: Path) -> Path:
    file_level_profile(path, sample_rate=RMS_SAMPLE_RATE)
    return path


def _window(path: Path, lo: float, hi: float) -> WindowedTrackRmsCache | None:
    return cut_proof._stem_window(path, lo, hi, path.parent / "records")


def _differing_bits(path: Path, window: tuple[float, float]) -> int:
    """Samples of the stem's window whose bits differ from the whole read's."""
    whole = TrackRmsCache.from_timeline_stem(path)

    found = _window(path, *window)

    assert found is not None
    first, last = found.coverage
    assert first <= round(window[0] * RMS_SAMPLE_RATE)
    assert last >= min(round(window[1] * RMS_SAMPLE_RATE), whole.samples.size)
    assert found.total_size == whole.samples.size
    assert found.profile is whole.profile
    want = whole.samples[first:last]
    assert found.held.shape == want.shape
    return int(np.count_nonzero(found.held.view(np.uint32) != want.view(np.uint32)))


@pytest.mark.parametrize("rate", RATES)
@pytest.mark.parametrize(
    ("channels", "width"), [(1, 2), (2, 2), (2, 3), (2, 4)], ids=["mono", "s16", "s24", "s32"]
)
def test_a_stem_window_is_bit_identical_to_the_whole_read(
    tmp_path: Path, rate: int, channels: int, width: int
) -> None:
    path = _independent_stem(tmp_path / "stem.wav", rate, channels=channels, width=width)

    assert [_differing_bits(path, window) for window in WINDOWS] == [0] * len(WINDOWS)


def test_a_float_mean_of_a_stereo_stem_differs_from_the_whole_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control for the comparison above: it sees the rounding a float mean leaves out."""

    def float_mean(raw: bytes, *, width: int, rate: int) -> np.ndarray:
        return decode_integer_pcm_mono(raw, width=width, channels=2).astype(np.float32)

    path = _independent_stem(tmp_path / "stem.wav", 48_000, channels=2)
    monkeypatch.setattr(windowed_rms, "_stereo_mean", float_mean)

    assert _differing_bits(path, WINDOWS[0]) > 0


def _truncate(path: Path) -> None:
    path.write_bytes(path.read_bytes()[: path.stat().st_size * 5 // 6])


@pytest.mark.parametrize(
    ("rate", "channels", "truncated"),
    [
        (8_000, 1, False),
        (8_000, 1, True),
        (11_025, 1, False),
        (48_000, 1, True),
        (48_000, 3, False),
    ],
    ids=["8k", "8k-truncated", "11025", "48k-truncated", "3-channels"],
)
def test_a_stem_whose_window_could_differ_is_refused(
    tmp_path: Path, rate: int, channels: int, truncated: bool
) -> None:
    path = _noise_stem(tmp_path / "stem.wav", rate, channels=channels)
    if truncated:
        _truncate(path)
    _held(path)

    assert _window(path, 10.0, 20.0) is None


def test_a_truncated_stereo_stem_is_refused_before_ffmpeg_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _noise_stem(tmp_path / "stem.wav", 48_000, channels=2)
    _truncate(path)
    _held(path)
    spawned: list[int] = []
    monkeypatch.setattr(windowed_rms, "_stereo_mean", lambda *a, **k: spawned.append(1))

    assert _window(path, 55.0, 58.0) is None
    assert spawned == []


def test_a_stereo_stem_ffmpeg_cannot_mix_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _held(_noise_stem(tmp_path / "stem.wav", 48_000, channels=2))

    def failed(*args: Any, **kwargs: Any) -> np.ndarray:
        raise CalledProcessError(1, "ffmpeg")

    monkeypatch.setattr(windowed_rms, "_stereo_mean", failed)

    assert _window(path, 10.0, 20.0) is None


def test_a_stem_without_a_held_profile_is_refused_and_not_measured(tmp_path: Path) -> None:
    path = _noise_stem(tmp_path / "stem.wav", 48_000)

    assert _window(path, 10.0, 20.0) is None
    assert held_file_profile(path, RMS_SAMPLE_RATE) is None


def test_a_stem_replaced_during_the_read_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _held(_noise_stem(tmp_path / "stem.wav", 48_000))
    real = cut_proof.windowed_recording_rms_cache

    def replaced(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        _noise_stem(path, 48_000, seconds=61)
        return found

    monkeypatch.setattr(cut_proof, "windowed_recording_rms_cache", replaced)

    assert _window(path, 10.0, 20.0) is None


def test_a_stem_the_resampler_cannot_window_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _held(_noise_stem(tmp_path / "stem.wav", 48_000))
    monkeypatch.setattr("podcast_mcp.engines.windowed_rms.resampler_locality", lambda *args: None)

    assert _window(path, 10.0, 20.0) is None


def _render_stems(project: EpisodeProject) -> None:
    defaults = load_defaults()
    for track in project.tracks:
        render_track_from_timeline(project, track, stem_path(project, track.id), defaults)
        write_stem_hash(project, track.id, defaults=defaults)


def _raw(project: EpisodeProject, track_id: str) -> Path:
    return Path(project.workspace_dir) / "raw" / f"{track_id}.wav"


def _cut(project: EpisodeProject, start: float, end: float, **fields: Any) -> None:
    fields.setdefault("reason", "filler:um")
    project.edit_decisions = [
        EditDecision(
            id="cut",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=start,
            end=end,
            applied=False,
            boundary_mode="vocal_transcript_guided",
            **fields,
        )
    ]


def _one_cut(tmp_path: Path, *, chained: tuple[str, ...] = ()) -> EpisodeProject:
    project = _project(tmp_path, chained=chained)
    _cut(project, CUTS[1], CUTS[1] + 0.35)
    return project


def _bleed(tmp_path: Path) -> EpisodeProject:
    project = _one_cut(tmp_path)
    host, rate = _read(_raw(project, "host"))
    guest, _ = _read(_raw(project, "guest"))
    delay = round(0.004 * rate)
    guest[delay:] += 0.2 * host[:-delay]
    _wav(_raw(project, "guest"), guest, rate)
    return project


def _chained_track(tmp_path: Path) -> EpisodeProject:
    return _one_cut(tmp_path, chained=("host",))


def _gate_with_fill(tmp_path: Path) -> EpisodeProject:
    project = _one_cut(tmp_path)
    project.mix.processing_chains = [
        ProcessingChain(track_id="host", effects=[ProcessingEffect(effect="agate", params={})])
    ]
    guest, rate = _read(_raw(project, "guest"))
    hole = np.abs(guest) < 0.002
    guest[hole] = 0.0
    _wav(_raw(project, "guest"), guest, rate)
    fill = np.where(hole, np.random.default_rng(5).normal(0.0, 0.0003, guest.size), 0.0)
    fill_path = Path(project.workspace_dir) / "artifacts" / "fill.wav"
    _wav(fill_path, fill, rate)
    stat = _raw(project, "guest").stat()
    project.track_by_id("guest").gate_fill = GateFill(
        source=GateFillSource.COMFORT_NOISE,
        path="artifacts/fill.wav",
        media_size=stat.st_size,
        media_mtime_ns=stat.st_mtime_ns,
        holes=1,
        filled_sec=float(hole.sum()) / rate,
        level_db=-70.0,
        fade_ms=5,
    )
    return project


def _held_pause(tmp_path: Path) -> EpisodeProject:
    project = _one_cut(tmp_path)
    words = project.transcripts[0].words
    words[:] = [w for w in words if w.start != CUTS[4]]
    _cut(project, 69.9, 70.4, reason="pause:1.65s")
    return project


def _peer_speech(tmp_path: Path) -> EpisodeProject:
    project = _one_cut(tmp_path)
    _cut(project, 38.2, 38.55, scope="session")
    return project


def _unsafe_edge(tmp_path: Path) -> EpisodeProject:
    project = _one_cut(tmp_path)
    _cut(project, 42.15, 42.25, reason="nl:range")
    return project


def _long_fade(tmp_path: Path) -> EpisodeProject:
    project = _one_cut(tmp_path)
    clips = {c.id: c for c in project.clips}
    clips["host1"].source_end = 51.5
    clips["host2"].source_start = clips["host2"].timeline_start = 51.5
    clips["host1"].fade_out_ms = 3000
    _cut(project, CUTS[2], CUTS[2] + 0.35)
    return project


def _at_start(tmp_path: Path) -> EpisodeProject:
    project = _one_cut(tmp_path)
    _cut(project, 0.0, 0.35)
    return project


def _at_end(tmp_path: Path) -> EpisodeProject:
    project = _one_cut(tmp_path)
    _cut(project, SECONDS - 0.35, float(SECONDS))
    return project


def _at_rate(to_rate: int) -> Callable[[Path], EpisodeProject]:
    def build(tmp_path: Path) -> EpisodeProject:
        project = _one_cut(tmp_path)
        for tid in TRACKS:
            audio, rate = _read(_raw(project, tid))
            at = np.arange(SECONDS * to_rate) / to_rate
            _wav(_raw(project, tid), np.interp(at, np.arange(audio.size) / rate, audio), to_rate)
            project.track_by_id(tid).media.sample_rate = to_rate
        return project

    return build


def _stereo_stems(project: EpisodeProject, tracks: tuple[str, ...] = TRACKS) -> None:
    """Each stem again as stereo, its right channel quieter than its left and with its own noise."""
    for tid in tracks:
        audio, rate = _read(stem_path(project, tid))
        right = 0.6 * audio + np.random.default_rng(11).normal(0.0, 0.0002, audio.size)
        pcm = (np.clip(np.stack([audio, right], axis=1), -1, 1) * 32767).astype("<i2")
        with wave.open(str(stem_path(project, tid)), "wb") as handle:
            handle.setnchannels(2)
            handle.setsampwidth(2)
            handle.setframerate(rate)
            handle.writeframes(pcm.tobytes())
        write_stem_hash(project, tid, defaults=load_defaults())


def _approve(project: EpisodeProject, intent: CutIntent) -> str:
    held: list = []
    asked: list = []
    count = approve_edits(
        project,
        ["cut"],
        defaults=load_defaults(),
        held_out=held,
        asked_out=asked,
        application_intent=intent,
    )
    if held:
        return f"held:{held[0].reason}"
    if asked:
        return "asked"
    assert count == 1
    return "applied"


class _Routes:
    """What the approval's own first check was served, and whether it was compared."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.windowed: list[bool] = []
        self.verified = 0
        real_first = cut_proof.CarriedTimelineRms._first_window
        real_check = cut_source_remove._check_source_remove

        def first(*args: Any) -> Any:
            found = real_first(*args)
            self.windowed.append(found is not None)
            return found

        def check(*args: Any, **kwargs: Any) -> Any:
            self.verified += kwargs.get("verify") is not None
            return real_check(*args, **kwargs)

        monkeypatch.setattr(cut_proof.CarriedTimelineRms, "_first_window", first)
        monkeypatch.setattr(cut_source_remove, "_check_source_remove", check)


_HELD_PEER = "held:guest is speaking"
_HELD_EDGE = "held:the held edges need audio review"
_CASES: dict[str, tuple[Callable[[Path], EpisodeProject], tuple[str, str]]] = {
    "bleed-copy": (_bleed, ("applied", "applied")),
    "one-chained-track": (_chained_track, ("applied", "applied")),
    "gate-with-fill": (_gate_with_fill, ("applied", "applied")),
    "held-pause": (_held_pause, ("applied", "applied")),
    "peer-speech": (_peer_speech, (_HELD_PEER, "applied")),
    "unsafe-edge": (_unsafe_edge, (_HELD_EDGE, "applied")),
    "cut-at-start": (_at_start, ("applied", "applied")),
    "cut-at-end": (_at_end, ("applied", "applied")),
    "44100": (_at_rate(44_100), ("applied", "applied")),
    "32000": (_at_rate(32_000), ("applied", "applied")),
    "stereo": (_one_cut, ("applied", "applied")),
    "96000-stereo": (_at_rate(96_000), ("applied", "applied")),
}
_INTENTS = (CutIntent.PROGRAMMATIC, CutIntent.HUMAN_BOUNDARIES)


@pytest.mark.parametrize("intent", _INTENTS, ids=["programmatic", "human"])
@pytest.mark.parametrize("case", list(_CASES))
def test_a_windowed_one_cut_approve_passes_the_full_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, intent: CutIntent
) -> None:
    monkeypatch.setenv(verdict_cache.VERIFY_ENV, "1")
    verdict_cache._STORE.clear()
    build, outcomes = _CASES[case]
    project = build(tmp_path)
    _render_stems(project)
    if case.endswith("stereo"):
        _stereo_stems(project)
    routes = _Routes(monkeypatch)

    assert _approve(project, intent).startswith(outcomes[_INTENTS.index(intent)])

    assert routes.verified > 0
    assert routes.windowed and all(routes.windowed)


def _observations(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    observed: list[str] = []
    real = cut_safety.observe_source_cut

    def spy(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        observed.append(verdict_cache.written_digest(found))
        return found

    monkeypatch.setattr(cut_safety, "observe_source_cut", spy)
    return observed


@pytest.mark.parametrize("intent", _INTENTS, ids=["programmatic", "human"])
def test_a_long_fade_into_the_cut_is_observed_as_on_whole_stems(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, intent: CutIntent
) -> None:
    """A long fade near the cut has no verdict key, so the verify flag cannot compare it."""
    observed = _observations(monkeypatch)
    project = _long_fade(tmp_path)
    _render_stems(project)
    for tid in TRACKS:
        _held(stem_path(project, tid))
    whole = project.model_copy(deep=True)
    routes = _Routes(monkeypatch)

    assert _approve(project, intent) == "applied"
    assert routes.windowed == [True]
    monkeypatch.setattr(cut_proof.CarriedTimelineRms, "_first_window", lambda *args: None)
    assert _approve(whole, intent) == "applied"

    assert len(observed) == 2 and observed[0] == observed[1]


def test_the_full_check_catches_a_window_that_holds_other_samples(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(verdict_cache.VERIFY_ENV, "1")
    verdict_cache._STORE.clear()
    project = _one_cut(tmp_path)
    _render_stems(project)
    real = cut_proof.windowed_recording_rms_cache

    def zeroed(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        return WindowedTrackRmsCache(
            np.zeros_like(found.held),
            first_index=found.first_index,
            total_size=found.total_size,
            sample_rate=found.sample_rate,
            profile=found.profile,
        )

    monkeypatch.setattr(cut_proof, "windowed_recording_rms_cache", zeroed)

    with pytest.raises(AssertionError, match="differs from a full check"):
        _approve(project, CutIntent.PROGRAMMATIC)


def _whole_reads(monkeypatch: pytest.MonkeyPatch, project: EpisodeProject) -> list[str]:
    stems = {stem_path(project, tid): tid for tid in TRACKS}
    seen: list[str] = []
    real = TrackRmsCache.from_timeline_stem.__func__

    def spy(cls: type, path: Path, **kwargs: Any) -> TrackRmsCache:
        if path in stems:
            seen.append(stems[path])
        return real(cls, path, **kwargs)

    monkeypatch.setattr(TrackRmsCache, "from_timeline_stem", classmethod(spy))
    return seen


def _rendered(tmp_path: Path, *, held: bool = True) -> EpisodeProject:
    project = _one_cut(tmp_path)
    _render_stems(project)
    level_profile._FILE_PROFILES.clear()
    if held:
        for tid in TRACKS:
            _held(stem_path(project, tid))
    return project


def test_a_one_cut_approve_reads_no_stem_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _rendered(tmp_path)
    reads = _whole_reads(monkeypatch, project)

    assert _approve(project, CutIntent.PROGRAMMATIC) == "applied"

    assert reads == []


def test_without_held_profiles_each_stem_is_read_whole_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _rendered(tmp_path, held=False)
    reads = _whole_reads(monkeypatch, project)

    assert _approve(project, CutIntent.PROGRAMMATIC) == "applied"

    assert sorted(reads) == ["guest", "host"]


def test_a_window_miss_reads_each_stem_once_and_decides_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _one_cut(tmp_path)
    guest = next(t for t in project.transcripts if t.track_id == "guest")
    kept = [w for w in guest.words if w.end <= 33 or w.start >= 60]
    long_word = TranscriptWord(text="long", start=33.0, end=60.0)
    guest.words = sorted([*kept, long_word], key=lambda w: w.start)
    _render_stems(project)
    for tid in TRACKS:
        _held(stem_path(project, tid))
    whole = project.model_copy(deep=True)
    observed = _observations(monkeypatch)
    routes = _Routes(monkeypatch)
    reads = _whole_reads(monkeypatch, project)

    assert _approve(project, CutIntent.PROGRAMMATIC) == "applied"
    assert routes.windowed == [True]
    assert sorted(reads) == ["guest", "host"]
    monkeypatch.setattr(cut_proof.CarriedTimelineRms, "_first_window", lambda *args: None)
    assert _approve(whole, CutIntent.PROGRAMMATIC) == "applied"

    assert len(observed) == 2 and observed[0] == observed[1]
    assert [c.model_dump(exclude={"id"}) for c in project.clips] == [
        c.model_dump(exclude={"id"}) for c in whole.clips
    ]


def test_a_stale_stem_is_not_windowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _rendered(tmp_path)
    clear_stem_hash(project, "guest")
    routes = _Routes(monkeypatch)

    assert _approve(project, CutIntent.PROGRAMMATIC) == "applied"

    assert routes.windowed == [False]


def test_two_cuts_read_each_stem_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _rendered(tmp_path)
    first = project.edit_decisions[0]
    project.edit_decisions.append(
        first.model_copy(update={"id": "far", "start": CUTS[4], "end": CUTS[4] + 0.35})
    )
    reads = _whole_reads(monkeypatch, project)

    assert approve_edits(project, ["cut", "far"], defaults=load_defaults()) == 2

    assert sorted(reads) == ["guest", "host"]


def test_a_stereo_stem_beside_a_mono_one_reads_no_stem_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _rendered(tmp_path)
    _stereo_stems(project, ("host",))
    _held(stem_path(project, "host"))
    reads = _whole_reads(monkeypatch, project)

    assert _approve(project, CutIntent.PROGRAMMATIC) == "applied"

    assert reads == []


def _restart() -> None:
    level_profile._FILE_PROFILES.clear()
    verdict_cache._STORE.clear()


def _stem_records(project: EpisodeProject) -> Path:
    return project.artifacts_dir() / "level_profiles" / "stems"


def _read_every_stem_whole(project: EpisodeProject) -> None:
    build_track_rms_caches(project, unprocessed=True, defaults=load_defaults())


def _written(project: EpisodeProject) -> str:
    """The cut as written (clips, decisions, log with its pads), less its random ids and times."""
    found = json.dumps(
        {
            "clips": [c.model_dump(mode="json") for c in project.clips],
            "decisions": [d.model_dump(mode="json") for d in project.edit_decisions],
            "log": [r.model_dump(mode="json") for r in project.editorial.edit_log],
        }
    )
    found = re.sub(r"clip_[0-9a-f]{8}", "clip", found)
    return re.sub(r'"(id|applied_at)": "[^"]*"', r'"\1": ""', found)


def _silent_guest(tmp_path: Path) -> EpisodeProject:
    project = _one_cut(tmp_path)
    audio, rate = _read(_raw(project, "guest"))
    _wav(_raw(project, "guest"), np.zeros_like(audio), rate)
    return project


_RECORDED_CASES: dict[str, Callable[[Path], EpisodeProject]] = {
    "one-cut": _one_cut,
    "44100": _at_rate(44_100),
    "peer-speech": _peer_speech,
    "silent-lane": _silent_guest,
    "one-chained-track": _chained_track,
}


@pytest.mark.parametrize("intent", _INTENTS, ids=["programmatic", "human"])
@pytest.mark.parametrize("stereo", [False, True], ids=["mono", "stereo"])
@pytest.mark.parametrize("case", list(_RECORDED_CASES))
def test_after_a_restart_recorded_profiles_decide_and_write_as_whole_reads_do(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    stereo: bool,
    intent: CutIntent,
) -> None:
    project = _RECORDED_CASES[case](tmp_path)
    _render_stems(project)
    if stereo:
        _stereo_stems(project)
    _read_every_stem_whole(project)
    again = project.model_copy(deep=True)
    observed = _observations(monkeypatch)
    reads = _whole_reads(monkeypatch, project)

    _restart()
    recorded = _approve(project, intent)

    assert reads == []
    split = len(observed)

    shutil.rmtree(_stem_records(project))
    _restart()
    whole = _approve(again, intent)

    assert reads
    assert recorded == whole
    assert observed[:split] == observed[split:] and split > 0
    assert _written(project) == _written(again)


def _forge(project: EpisodeProject, *, signed: bool) -> None:
    """Every level of every stem record 60 dB up, with a matching checksum when ``signed``."""
    records = sorted(_stem_records(project).glob("*.json"))
    assert len(records) == len(TRACKS)
    for record in records:
        found = json.loads(record.read_text(encoding="utf-8"))
        for name in ("room_db", "speech_db", "loud_db"):
            found["profile"][name] += 60.0
        if signed:
            found["sum"] = level_profile._stem_record_sum(found["key"], found["profile"])
        record.write_text(json.dumps(found), encoding="utf-8")


@pytest.mark.parametrize(
    ("signed", "outcome"), [(True, "asked"), (False, _HELD_PEER)], ids=["signed", "edited"]
)
def test_a_record_with_an_intact_checksum_decides_and_an_edited_one_is_not_read(
    tmp_path: Path, signed: bool, outcome: str
) -> None:
    project = _peer_speech(tmp_path)
    _render_stems(project)
    _read_every_stem_whole(project)
    _forge(project, signed=signed)
    _restart()

    assert _approve(project, CutIntent.PROGRAMMATIC).startswith(outcome)


def test_only_a_cut_check_or_reconcile_read_records(tmp_path: Path) -> None:
    project = _one_cut(tmp_path)
    _render_stems(project)

    build_track_rms_caches(project, defaults=load_defaults())
    assert not _stem_records(project).exists()

    _read_every_stem_whole(project)
    assert sorted(p.name for p in _stem_records(project).iterdir()) == ["guest.json", "host.json"]


def test_an_unwritable_records_folder_does_not_fail_the_approval(tmp_path: Path) -> None:
    project = _one_cut(tmp_path)
    _render_stems(project)
    _stem_records(project).parent.mkdir(parents=True, exist_ok=True)
    _stem_records(project).write_text("not a folder", encoding="utf-8")
    _restart()

    assert _approve(project, CutIntent.PROGRAMMATIC) == "applied"


def test_a_re_render_leaves_one_record_per_stem(tmp_path: Path) -> None:
    project = _one_cut(tmp_path)
    _render_stems(project)
    _read_every_stem_whole(project)
    first = {p.name: p.read_bytes() for p in _stem_records(project).iterdir()}

    _render_stems(project)
    _restart()
    _read_every_stem_whole(project)
    second = {p.name: p.read_bytes() for p in _stem_records(project).iterdir()}

    assert sorted(first) == sorted(second) == ["guest.json", "host.json"]
    assert all(first[name] != second[name] for name in first)


@pytest.mark.parametrize("chained_tracks", [("host",), ("host", "guest")], ids=["mixed", "all"])
def test_first_window_windows_chained_tracks_when_recorded_profiles_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chained_tracks: tuple[str, ...]
) -> None:
    from podcast_mcp.edits.audio_cache import record_track_level_profiles
    from podcast_mcp.engines import track_evidence

    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "0")
    project = _one_cut(tmp_path / "win", chained=chained_tracks)
    # Remove clip fades so the unprocessed timeline matches the raw recordings.
    for clip in project.clips:
        clip.fade_in_ms = 0
        clip.fade_out_ms = 0
    record_track_level_profiles(project)
    whole_project = project.model_copy(deep=True)
    _restart()
    track_evidence._store().clear() if hasattr(track_evidence._store(), "clear") else None

    windowed_tids: list[str] = []
    real_build = track_evidence.build_window

    def spy_build(plan: Any, *args: Any, **kwargs: Any) -> Any:
        windowed_tids.append(plan.track_id)
        return real_build(plan, *args, **kwargs)

    monkeypatch.setattr(track_evidence, "build_window", spy_build)
    monkeypatch.setattr(
        track_evidence,
        "_produce",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("unexpected whole evidence build")),
    )
    routes = _Routes(monkeypatch)

    outcome_win = _approve(project, CutIntent.PROGRAMMATIC)
    assert outcome_win == "applied"
    assert routes.windowed == [True]
    assert sorted(windowed_tids) == sorted(chained_tracks)

    # Verify parity against whole build.
    monkeypatch.undo()
    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "0")
    monkeypatch.setattr(cut_proof.CarriedTimelineRms, "_first_window", lambda *_a: None)
    _restart()
    outcome_whole = _approve(whole_project, CutIntent.PROGRAMMATIC)
    assert outcome_whole == outcome_win
    assert _written(project) == _written(whole_project)

    # Chained tracks with fades or ignored words are excluded from _known_chained_profiles.
    record_dir = project.artifacts_dir() / "level_profiles"
    faded = _one_cut(tmp_path / "faded", chained=("host",))
    record_track_level_profiles(faded)
    assert "host" not in cut_proof._known_chained_profiles(faded, ("host",), record_dir)
    for clip in faded.clips:
        clip.fade_in_ms = 0
        clip.fade_out_ms = 0
    faded.transcripts[0].words[0].ignored = True
    assert "host" not in cut_proof._known_chained_profiles(
        faded, ("host",), faded.artifacts_dir() / "level_profiles"
    )


@pytest.mark.parametrize("chained_tracks", [("guest",), ("host", "guest")], ids=["mixed", "all"])
def test_cut_tail_loud_recording_does_not_drop_peer_speech_hold_chained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chained_tracks: tuple[str, ...]
) -> None:
    from podcast_mcp.edits.audio_cache import record_track_level_profiles
    from podcast_mcp.edits.cut_source_remove import precompute_verdicts
    from podcast_mcp.edits.source_removals import ScopeChangedAtApproval
    from podcast_mcp.engines import track_evidence
    from test_windowed_raw_approve import _adversarial_tail_cut_project

    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "1")
    monkeypatch.setenv(verdict_cache.VERIFY_ENV, "1")
    verdict_cache._STORE.clear()
    defaults = load_defaults()

    proj = _adversarial_tail_cut_project(tmp_path)
    proj.mix.processing_chains = [
        ProcessingChain(
            track_id=tid,
            effects=[ProcessingEffect(effect="acompressor", params={"threshold": -18.0})],
        )
        for tid in chained_tracks
    ]
    record_track_level_profiles(proj)
    assert "guest" not in cut_proof._known_chained_profiles(
        proj, chained_tracks, proj.artifacts_dir() / "level_profiles"
    )
    whole_proj = proj.model_copy(deep=True)
    strict_proj = proj.model_copy(deep=True)
    _restart()
    track_evidence._store().clear() if hasattr(track_evidence._store(), "clear") else None

    assert precompute_verdicts(proj, ["c0"], defaults=defaults) == 1
    held_win: list = []
    assert approve_edits(proj, ["c0"], defaults=defaults, held_out=held_win) == 0
    assert len(held_win) == 1
    assert held_win[0].code == "peer_speech"
    assert "guest is speaking" in held_win[0].reason.lower()

    with pytest.raises(ScopeChangedAtApproval):
        approve_edits(strict_proj, ["c0"], defaults=defaults)

    verdict_cache._STORE.clear()
    monkeypatch.setattr(cut_proof.CarriedTimelineRms, "_first_window", lambda *_a: None)
    _restart()
    held_whole: list = []
    assert approve_edits(whole_proj, ["c0"], defaults=defaults, held_out=held_whole) == 0
    assert [(h.code, h.reason) for h in held_whole] == [(h.code, h.reason) for h in held_win]


def test_dragged_debleed_clip_on_chained_track_uses_whole_profile_and_preserves_peer_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dragged clips with carried de-bleed must not take the raw origin's un-debled profile."""
    from podcast_mcp.edits.audio_cache import record_track_level_profiles
    from podcast_mcp.edits.cut_source_remove import precompute_verdicts
    from podcast_mcp.edits.source_removals import ScopeChangedAtApproval
    from podcast_mcp.engines import track_evidence
    from podcast_mcp.models import Clip, MediaAsset, SourceRecording, Track, TrackDebleed, TrackRole
    from podcast_mcp.util.fingerprint import stamped_sha256

    verdict_cache._STORE.clear()
    defaults = load_defaults()
    rate = 48_000
    seconds = 60
    t = np.arange(seconds * rate) / rate
    rng = np.random.default_rng(17)

    # Host has quiet -46 dBFS speech outside the cut and low filler at [10.1..10.9].
    host_audio = rng.normal(0.0, 0.0001, seconds * rate)
    host_audio[20 * rate : 32 * rate] += 0.005 * np.sin(2 * np.pi * 210 * t[20 * rate : 32 * rate])
    host_wav = tmp_path / "raw" / "host.wav"
    _wav(host_wav, host_audio, rate)

    guest_wav = tmp_path / "raw" / "guest.wav"
    _wav(guest_wav, rng.normal(0.0, 0.0001, seconds * rate), rate)

    # Donor raw WAV has a loud -6 dBFS burst at [52..60]; donor de-bleed removes it and retains -44 dBFS peer speech at [10.1..10.9].
    donor_debled = rng.normal(0.0, 0.0001, seconds * rate)
    donor_debled[20 * rate : 32 * rate] += 0.005 * np.sin(
        2 * np.pi * 240 * t[20 * rate : 32 * rate]
    )
    donor_debled[int(10.1 * rate) : int(10.9 * rate)] += 0.0063 * np.sin(
        2 * np.pi * 260 * t[int(10.1 * rate) : int(10.9 * rate)]
    )
    donor_raw = donor_debled.copy()
    donor_raw[52 * rate : 60 * rate] += 0.5 * np.sin(2 * np.pi * 280 * t[52 * rate : 60 * rate])
    donor_wav = tmp_path / "raw" / "donor.wav"
    _wav(donor_wav, donor_raw, rate)

    proj = EpisodeProject.create("dragged-debleed", str(tmp_path))
    debleed_wav = proj.artifacts_dir() / "debleed" / "donor.wav"
    _wav(debleed_wav, donor_debled, rate)
    proj.sources = [SourceRecording(id="src-donor", path="raw/donor.wav", duration_sec=seconds)]
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=seconds, sample_rate=rate),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=seconds, sample_rate=rate),
            debleed=None,
        ),
        Track(
            id="donor",
            label="Donor",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/donor.wav", duration_sec=seconds, sample_rate=rate),
            debleed=TrackDebleed(
                path="artifacts/debleed/donor.wav",
                source_sha256=stamped_sha256(donor_wav),
                config_hash="cfg",
                regime="bleed",
            ),
        ),
    ]
    proj.clips = [
        Clip(
            id="host-0",
            track_id="host",
            source_start=0.0,
            source_end=float(seconds),
            timeline_start=0.0,
        ),
        Clip(
            id="guest-drag",
            track_id="guest",
            source_id="src-donor",
            source_start=0.0,
            source_end=float(seconds),
            timeline_start=0.0,
        ),
        Clip(
            id="donor-0",
            track_id="donor",
            source_start=0.0,
            source_end=float(seconds),
            timeline_start=0.0,
        ),
    ]
    proj.mix.processing_chains = [
        ProcessingChain(
            track_id="guest",
            effects=[ProcessingEffect(effect="acompressor", params={"threshold": -18.0})],
        )
    ]
    proj.timeline.duration_sec = float(seconds)
    proj.edit_decisions = [
        EditDecision(
            id="c0",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=10.1,
            end=10.9,
            reason="filler:um",
            applied=False,
        )
    ]
    record_track_level_profiles(proj)
    assert "guest" not in cut_proof._known_chained_profiles(
        proj, ("guest",), proj.artifacts_dir() / "level_profiles"
    )

    whole_proj = proj.model_copy(deep=True)
    strict_proj = proj.model_copy(deep=True)

    def clear_stores() -> None:
        _restart()
        store = track_evidence._store()
        with store._lock:
            store._entries.clear()

    clear_stores()
    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "1")
    monkeypatch.setenv(verdict_cache.VERIFY_ENV, "0")
    held_win: list = []
    assert approve_edits(proj, ["c0"], defaults=defaults, held_out=held_win) == 0
    assert len(held_win) == 1
    assert held_win[0].code == "peer_speech"

    clear_stores()
    monkeypatch.setenv(verdict_cache.VERIFY_ENV, "1")
    assert precompute_verdicts(strict_proj, ["c0"], defaults=defaults) == 1
    with pytest.raises(ScopeChangedAtApproval):
        approve_edits(strict_proj, ["c0"], defaults=defaults)

    verdict_cache._STORE.clear()
    monkeypatch.setattr(cut_proof.CarriedTimelineRms, "_first_window", lambda *_a: None)
    clear_stores()
    held_whole: list = []
    assert approve_edits(whole_proj, ["c0"], defaults=defaults, held_out=held_whole) == 0
    assert [(h.code, h.reason) for h in held_whole] == [(h.code, h.reason) for h in held_win]
