"""A one-cut approve reads a window of each fresh mono stem and decides as on whole stems (#6503)."""

from __future__ import annotations

import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import cut_application, cut_proof, cut_safety, verdict_cache
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.engines import level_profile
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
from test_windowed_approve import CUTS, SECONDS, _project

TRACKS = ("host", "guest")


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


def _held(path: Path) -> Path:
    file_level_profile(path, sample_rate=RMS_SAMPLE_RATE)
    return path


@pytest.mark.parametrize("rate", [44_100, 48_000])
@pytest.mark.parametrize("window", [(0.0, 6.0), (18.0, 27.0), (54.0, 60.0), (57.0, 70.0)])
def test_a_stem_window_is_bit_identical_to_the_whole_read(
    tmp_path: Path, rate: int, window: tuple[float, float]
) -> None:
    path = _noise_stem(tmp_path / "stem.wav", rate)
    whole = TrackRmsCache.from_timeline_stem(path)

    found = cut_proof._stem_window(path, *window)

    assert found is not None
    first, last = found.coverage
    assert first <= round(window[0] * RMS_SAMPLE_RATE)
    assert last >= min(round(window[1] * RMS_SAMPLE_RATE), whole.samples.size)
    assert found.total_size == whole.samples.size
    np.testing.assert_array_equal(
        found.held.view(np.uint32), whole.samples[first:last].view(np.uint32)
    )
    assert found.profile is whole.profile


def _truncate(path: Path) -> None:
    path.write_bytes(path.read_bytes()[: path.stat().st_size * 5 // 6])


@pytest.mark.parametrize(
    ("rate", "channels", "truncated"),
    [
        (48_000, 2, False),
        (8_000, 1, False),
        (8_000, 1, True),
        (16_000, 1, False),
        (48_000, 1, True),
    ],
    ids=["stereo", "8k", "8k-truncated", "16k", "48k-truncated"],
)
def test_a_stem_whose_window_could_differ_is_refused(
    tmp_path: Path, rate: int, channels: int, truncated: bool
) -> None:
    path = _noise_stem(tmp_path / "stem.wav", rate, channels=channels)
    if truncated:
        _truncate(path)
    _held(path)

    assert cut_proof._stem_window(path, 10.0, 20.0) is None


def test_a_stem_without_a_held_profile_is_refused_and_not_measured(tmp_path: Path) -> None:
    path = _noise_stem(tmp_path / "stem.wav", 48_000)

    assert cut_proof._stem_window(path, 10.0, 20.0) is None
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

    assert cut_proof._stem_window(path, 10.0, 20.0) is None


def test_a_stem_the_resampler_cannot_window_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _held(_noise_stem(tmp_path / "stem.wav", 48_000))
    monkeypatch.setattr("podcast_mcp.engines.windowed_rms.resampler_locality", lambda *args: None)

    assert cut_proof._stem_window(path, 10.0, 20.0) is None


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


def _at_44100(tmp_path: Path) -> EpisodeProject:
    project = _one_cut(tmp_path)
    for tid in TRACKS:
        audio, rate = _read(_raw(project, tid))
        at = np.arange(SECONDS * 44_100) / 44_100
        _wav(_raw(project, tid), np.interp(at, np.arange(audio.size) / rate, audio), 44_100)
        project.track_by_id(tid).media.sample_rate = 44_100
    return project


def _stereo_stems(project: EpisodeProject, tracks: tuple[str, ...] = TRACKS) -> None:
    for tid in tracks:
        audio, rate = _read(stem_path(project, tid))
        _wav(stem_path(project, tid), audio, rate, channels=2)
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
        real_check = cut_application._check_source_remove

        def first(*args: Any) -> Any:
            found = real_first(*args)
            self.windowed.append(found is not None)
            return found

        def check(*args: Any, **kwargs: Any) -> Any:
            self.verified += kwargs.get("verify") is not None
            return real_check(*args, **kwargs)

        monkeypatch.setattr(cut_proof.CarriedTimelineRms, "_first_window", first)
        monkeypatch.setattr(cut_application, "_check_source_remove", check)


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
    "44100": (_at_44100, ("applied", "applied")),
    "stereo": (_one_cut, ("applied", "applied")),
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
    if case == "stereo":
        _stereo_stems(project)
    routes = _Routes(monkeypatch)

    assert _approve(project, intent).startswith(outcomes[_INTENTS.index(intent)])

    assert routes.verified > 0
    assert routes.windowed and all(w is (case != "stereo") for w in routes.windowed)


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


def test_a_stereo_stem_beside_a_mono_one_reads_each_stem_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _rendered(tmp_path)
    _stereo_stems(project, ("host",))
    _held(stem_path(project, "host"))
    reads = _whole_reads(monkeypatch, project)

    assert _approve(project, CutIntent.PROGRAMMATIC) == "applied"

    assert sorted(reads) == ["guest", "host"]
