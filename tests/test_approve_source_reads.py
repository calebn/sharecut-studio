"""An approve decodes the source audio a check reads, and nothing else (#6503)."""

from __future__ import annotations

import dataclasses
import threading
import time
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import audio_cache, cut_application, cut_proof, cut_safety, verdict_cache
from podcast_mcp.edits.audio_cache import build_track_audio_caches, source_jump_caches
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.engines import decode_memo, room_tone
from podcast_mcp.engines.audio_audit import build_track_rms_caches
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.models import (
    Clip,
    CutIntent,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)

SECONDS = 20
TRACKS = ("host", "guest")
# Cut ids to (start, end, reason). Each host word starts on a whole second and lasts 0.35 s.
CUTS = {
    "filler": (8.0, 8.35, "filler:um"),
    "pause": (12.55, 12.85, "pause:0.65s"),
    "overlap": (15.0, 15.35, "filler:um"),  # the guest speaks over it, so an agent is held
    "second": (5.0, 5.35, "filler:um"),
}


def _wav(path: Path, *, rate: int, channels: int, seed: int, words: list[float]) -> Path:
    rng = np.random.default_rng(seed)
    audio = rng.normal(0.0, 0.0003, (SECONDS * rate, channels))
    for start in words:
        t = np.arange(round(0.35 * rate)) / rate
        voice = 0.2 * np.sin(2 * np.pi * 180 * t) * rng.uniform(0.5, 1.0, t.size)
        first = round(start * rate)
        audio[first : first + t.size] += voice[:, None] * np.linspace(1.0, 0.6, channels)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(np.round(np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
    return path


def _project(tmp_path: Path, *, rate: int = 48_000, channels: int = 1) -> EpisodeProject:
    spoken = {
        "host": [float(s) for s in range(1, SECONDS - 1)],
        "guest": [3.5, 10.5, 15.0, 17.5],
    }
    for seed, tid in enumerate(TRACKS):
        _wav(
            tmp_path / "raw" / f"{tid}.wav",
            rate=rate,
            channels=channels,
            seed=seed,
            words=spoken[tid],
        )
    project = EpisodeProject.create("source reads", str(tmp_path))
    project.tracks = [
        Track(
            id=tid,
            label=tid,
            role=TrackRole.DIALOGUE,
            media=MediaAsset(
                path=f"raw/{tid}.wav", duration_sec=SECONDS, sample_rate=rate, channels=channels
            ),
        )
        for tid in TRACKS
    ]
    project.clips = [
        Clip(id=f"c-{tid}", track_id=tid, source_start=0.0, source_end=SECONDS, timeline_start=0.0)
        for tid in TRACKS
    ]
    project.transcripts = [
        Transcript(
            track_id=tid,
            words=[TranscriptWord(text=f"{tid}{i}", start=s, end=s + 0.35) for i, s in words],
        )
        for tid, words in ((tid, list(enumerate(spoken[tid]))) for tid in TRACKS)
    ]
    project.timeline.duration_sec = SECONDS
    return project


def _propose(project: EpisodeProject, cut: str, *, padded: bool = False) -> None:
    start, end, reason = CUTS[cut]
    project.edit_decisions.append(
        EditDecision(
            id=cut,
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=start,
            end=end,
            reason=reason,
            replace_gap_sec=0.2 if padded else None,
            boundary_mode="vocal_transcript_guided",
        )
    )


def _approve(project: EpisodeProject, cut: str, intent: CutIntent) -> dict[str, Any]:
    held: list = []
    asked: list = []
    count = approve_edits(
        project,
        [cut],
        defaults=load_defaults(),
        application_intent=intent,
        held_out=held,
        asked_out=asked,
    )
    return {
        "count": count,
        "held": [dataclasses.asdict(h) for h in held],
        "asked": [dataclasses.asdict(a) for a in asked],
        "clips": sorted(
            (
                c.track_id,
                c.source_id or "",
                c.source_start,
                c.source_end,
                c.timeline_start,
                c.fade_in_ms,
                c.fade_out_ms,
                c.join_in_mode,
                [
                    dataclasses.astuple(r) if dataclasses.is_dataclass(r) else r
                    for r in c.mute_regions
                ],
            )
            for c in project.clips
        ),
        "log": [
            (r.operation, r.params)
            for r in (project.editorial.edit_log if project.editorial else [])
        ],
    }


@pytest.fixture(autouse=True)
def _every_check_observes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "0")


@pytest.fixture
def settled_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """Files read as older than the decode memo's racy window, as a real episode's are.

    The verify flags make the memo decode again on every hit, so they are unset.
    """
    for env in decode_memo.VERIFY_ENVS:
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setattr(decode_memo, "_now_ns", lambda: time.time_ns() + 60_000_000_000)


@pytest.fixture
def decodes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
    seen: list[tuple[str, int]] = []
    real = FFmpegEngine.decode_full_f32

    def spy(self: FFmpegEngine, path: Path, *, sample_rate: int, **kwargs: Any) -> np.ndarray:
        seen.append((path.name, sample_rate))
        return real(self, path, sample_rate=sample_rate, **kwargs)

    monkeypatch.setattr(FFmpegEngine, "decode_full_f32", spy)
    return seen


@pytest.mark.parametrize(("cut", "padded"), [("filler", False), ("filler", True), ("pause", False)])
def test_a_studio_accept_decodes_no_recording_at_16_khz(
    tmp_path: Path, decodes: list[tuple[str, int]], cut: str, padded: bool
) -> None:
    project = _project(tmp_path)
    _propose(project, cut, padded=padded)
    if padded:
        for tid in TRACKS:
            assert room_tone.record_room_tone_pool(project, tid)
    decodes.clear()

    outcome = _approve(project, cut, CutIntent.HUMAN_BOUNDARIES)

    assert outcome["count"] == 1
    assert [d for d in decodes if d[1] == 16_000] == []
    assert decodes  # the spy sees the 8 kHz reads the check does make


@pytest.mark.parametrize("padded", [False, True])
def test_a_second_studio_accept_decodes_no_recording(
    tmp_path: Path, decodes: list[tuple[str, int]], settled_files: None, padded: bool
) -> None:
    project = _project(tmp_path)
    _propose(project, "filler", padded=padded)
    _propose(project, "second", padded=padded)
    if padded:
        for tid in TRACKS:
            assert room_tone.record_room_tone_pool(project, tid)
    assert _approve(project, "filler", CutIntent.HUMAN_BOUNDARIES)["count"] == 1
    decodes.clear()

    assert _approve(project, "second", CutIntent.HUMAN_BOUNDARIES)["count"] == 1
    assert decodes == []


def _decode_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    """The oracle: whole source caches at both rates for every check and pad, nothing shared."""
    real_pause = cut_safety.assess_held_pause
    real_build = cut_proof.build_track_rms_caches

    def pause(project, edit, span, **kwargs):  # type: ignore[no-untyped-def]
        kwargs["audio_caches"] = cut_proof.shared_source_audio_caches(project)
        return real_pause(project, edit, span, **kwargs)

    def jumps(project, track_ids):  # type: ignore[no-untyped-def]
        return {tid: c.jump for tid, c in build_track_audio_caches(project, track_ids).items()}

    def unshared(project, **kwargs):  # type: ignore[no-untyped-def]
        kwargs.pop("share_recording_reads", None)
        return real_build(project, **kwargs)

    monkeypatch.setattr(cut_safety, "assess_held_pause", pause)
    monkeypatch.setattr(cut_application, "source_jump_caches", jumps)
    monkeypatch.setattr(cut_proof, "build_track_rms_caches", unshared)
    monkeypatch.setattr(room_tone, "_warm_floors", lambda _project: None)


def _observed(monkeypatch: pytest.MonkeyPatch, run: Callable[[], dict]) -> tuple[dict, list]:
    seen: list = []
    real = cut_safety.observe_source_cut

    def spy(*args, **kwargs):  # type: ignore[no-untyped-def]
        found = real(*args, **kwargs)
        seen.append(found)
        return found

    with monkeypatch.context() as patch:
        patch.setattr(cut_safety, "observe_source_cut", spy)
        return run(), seen


@pytest.mark.parametrize("audio", ["mono", "stereo", "gate_fill"])
@pytest.mark.parametrize("rate", [44_100, 48_000])
@pytest.mark.parametrize("intent", [CutIntent.HUMAN_BOUNDARIES, CutIntent.PROGRAMMATIC])
@pytest.mark.parametrize(
    ("cut", "padded"),
    [("filler", False), ("filler", True), ("pause", False), ("overlap", True)],
)
def test_an_approve_proves_and_writes_what_whole_source_caches_would(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cut: str,
    padded: bool,
    intent: CutIntent,
    rate: int,
    audio: str,
) -> None:
    channels = 2 if audio == "stereo" else 1
    if audio == "gate_fill":
        fill = _wav(tmp_path / "fill.wav", rate=rate, channels=1, seed=9, words=[8.4, 8.5])
        monkeypatch.setattr(
            audio_cache,
            "current_gate_fill_path",
            lambda _project, track: fill if track.id == "host" else None,
        )

    def run() -> dict:
        room_tone._track_floor.cache_clear()
        project = _project(tmp_path, rate=rate, channels=channels)
        _propose(project, cut, padded=padded)
        return _approve(project, cut, intent)

    found = _observed(monkeypatch, run)
    with monkeypatch.context() as before:
        _decode_as_before(before)
        expected = _observed(monkeypatch, run)

    assert found == expected
    if intent is CutIntent.PROGRAMMATIC and cut == "overlap":
        assert found[0]["count"] == 0  # the matrix covers a held cut
    if cut == "filler" and (padded or intent is CutIntent.HUMAN_BOUNDARIES):
        assert found[0]["count"] == 1  # and ones that apply


@pytest.mark.parametrize("filled", [False, True])
def test_jump_caches_are_the_jump_half_of_the_source_caches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, filled: bool
) -> None:
    project = _project(tmp_path, channels=2)
    project.tracks += [
        Track(
            id=tid,
            label=tid,
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=SECONDS),
        )
        for tid in ("missing", "corrupt")
    ]
    (tmp_path / "raw" / "corrupt.wav").write_bytes(b"not audio")
    if filled:
        fill = _wav(tmp_path / "fill.wav", rate=48_000, channels=1, seed=9, words=[8.4])
        monkeypatch.setattr(
            audio_cache,
            "current_gate_fill_path",
            lambda _project, track: fill if track.id == "host" else None,
        )
    ids = ["host", "guest", "missing", "corrupt"]

    jumps = source_jump_caches(project, ids)
    whole = build_track_audio_caches(project, ids)

    assert set(jumps) == set(whole) == set(TRACKS)
    for tid in TRACKS:
        assert jumps[tid].sample_rate == whole[tid].jump.sample_rate
        assert jumps[tid].samples.tobytes() == whole[tid].jump.samples.tobytes()
        assert jumps[tid].profile == whole[tid].jump.profile


def test_shared_recording_reads_build_the_same_timeline_caches(tmp_path: Path) -> None:
    project = _project(tmp_path, channels=2)
    _wav(tmp_path / "raw" / "extra.wav", rate=48_000, channels=1, seed=5, words=[2.0])
    project.sources = [SourceRecording(id="extra", path="raw/extra.wav", duration_sec=SECONDS)]
    project.clips = [
        Clip(id="h1", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0),
        Clip(
            id="h2",
            track_id="host",
            source_id="extra",
            source_start=0.0,
            source_end=10.0,
            timeline_start=10.0,
        ),
        *(c for c in project.clips if c.track_id == "guest"),
    ]
    project.tracks.append(
        Track(
            id="corrupt",
            label="corrupt",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/corrupt.wav", duration_sec=SECONDS),
        )
    )
    (tmp_path / "raw" / "corrupt.wav").write_bytes(b"not audio")
    project.mix.processing_chains = [
        ProcessingChain(track_id="guest", effects=[ProcessingEffect(effect="highpass", params={})])
    ]

    def build(*, shared: bool) -> dict[str, tuple[bytes, object]]:
        built = build_track_rms_caches(
            project, unprocessed=True, share_recording_reads=shared, defaults=load_defaults()
        )
        return {t: (c.samples.tobytes(), c.profile) for t, c in built.caches.items()}

    shared = build(shared=True)

    assert shared == build(shared=False)
    assert set(shared) == set(TRACKS)


@pytest.mark.parametrize("channels", [1, 2])
def test_a_pick_without_a_pool_measures_each_floor_once_and_side_by_side(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, channels: int
) -> None:
    project = _project(tmp_path, channels=channels)
    meeting = threading.Barrier(len(TRACKS), timeout=20)
    streamed: list[str] = []
    alone: list[str] = []
    real = FFmpegEngine.stream_mono_f32

    def stream(self: FFmpegEngine, path: Path, **kwargs: Any):  # type: ignore[no-untyped-def]
        streamed.append(path.name)
        try:
            meeting.wait()
        except threading.BrokenBarrierError:
            alone.append(path.name)
        return real(self, path, **kwargs)

    monkeypatch.setattr(FFmpegEngine, "stream_mono_f32", stream)

    room_tone.room_tone_span(
        project,
        "host",
        near_sec=8.0,
        near_source_id=None,
        duration_sec=0.2,
    )

    assert sorted(streamed) == ["guest.wav", "host.wav"]
    assert alone == []
