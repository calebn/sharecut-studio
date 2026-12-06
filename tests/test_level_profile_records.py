"""A pipeline run records each track's level profile, so a later process reads it back (#2359).

Planning paths read ``artifacts/level_profiles`` but never write it; the pipeline writes it.
"""

from __future__ import annotations

import os
import subprocess
import wave
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest

from podcast_mcp.edits import audio_cache
from podcast_mcp.edits.audio_cache import (
    JUMP_SAMPLE_RATE,
    WAVEFORM_SAMPLE_RATE,
    build_track_audio_caches,
    record_track_level_profiles,
    track_level_profile,
)
from podcast_mcp.engines import level_profile
from podcast_mcp.models import EpisodeProject, MediaAsset, Track, TrackRole

RATE = 16_000
RATES = (JUMP_SAMPLE_RATE, WAVEFORM_SAMPLE_RATE)


def _project(tmp_path: Path, tracks: tuple[str, ...] = ("host",)) -> EpisodeProject:
    rng = np.random.default_rng(3)
    project = EpisodeProject.create("records", str(tmp_path))
    t = np.arange(RATE) / RATE
    for index, name in enumerate(tracks):
        samples = rng.standard_normal(4 * RATE) * 1e-4
        for start in range(3):
            samples[start * RATE : (start + 1) * RATE] += 0.1 * np.sin(
                2 * np.pi * (150 + index) * t
            )
        path = tmp_path / "raw" / f"{name}.wav"
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(RATE)
            handle.writeframes(np.rint(samples * 32767).astype("<i2").tobytes())
        project.timeline.tracks.append(
            Track(
                id=name,
                label=name,
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path=f"raw/{name}.wav", duration_sec=4.0),
            )
        )
    return project


@pytest.fixture
def measures(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    level_profile._FILE_PROFILES.clear()
    seen: list[int] = []
    real = level_profile.frame_levels_db

    def counting(samples: np.ndarray, rate: int) -> np.ndarray:
        seen.append(rate)
        return real(samples, rate)

    monkeypatch.setattr(level_profile, "frame_levels_db", counting)
    return seen


def _records(project: EpisodeProject) -> list[Path]:
    return sorted((project.artifacts_dir() / "level_profiles").glob("*.json"))


def test_a_profile_measured_earlier_in_the_process_is_recorded_when_asked(
    tmp_path: Path, measures: list[int]
) -> None:
    project = _project(tmp_path)
    measured = track_level_profile(project, "host")
    assert not _records(project)

    assert track_level_profile(project, "host", record=True) == measured
    assert len(_records(project)) == 1
    assert len(measures) == 1

    level_profile._FILE_PROFILES.clear()
    assert track_level_profile(project, "host") == measured
    assert len(measures) == 1


def test_recording_a_projects_profiles_makes_a_fresh_process_decode_nothing(
    tmp_path: Path, measures: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, ("host", "guest"))
    computed = {
        (tid, rate): level_profile.file_level_profile(
            audio_cache.track_audio_path(project, tid), sample_rate=rate
        )
        for tid in ("host", "guest")
        for rate in RATES
    }
    level_profile._FILE_PROFILES.clear()
    measures.clear()

    record_track_level_profiles(project)
    assert len(_records(project)) == 4

    level_profile._FILE_PROFILES.clear()
    measures.clear()
    decodes: list[Path] = []
    monkeypatch.setattr(
        level_profile, "load_mono_full", lambda *args, **kwargs: decodes.append(args) or 1 / 0
    )
    for (tid, rate), expected in computed.items():
        assert track_level_profile(project, tid, sample_rate=rate) == expected
    assert not decodes and not measures


def test_recording_only_dialogue_tracks_with_media(tmp_path: Path) -> None:
    project = _project(tmp_path, ("host",))
    project.timeline.tracks.append(Track(id="empty", label="empty", role=TrackRole.DIALOGUE))
    record_track_level_profiles(project)
    assert len(_records(project)) == len(RATES)


def test_a_profile_that_cannot_be_measured_does_not_fail_the_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, ("host",))

    def undecodable(*args: object, **kwargs: object) -> None:
        raise subprocess.CalledProcessError(1, "ffmpeg")

    monkeypatch.setattr(audio_cache, "track_level_profile", undecodable)
    record_track_level_profiles(project)
    assert not _records(project)


def test_a_record_is_a_few_dozen_bytes(tmp_path: Path) -> None:
    project = _project(tmp_path)
    record_track_level_profiles(project)
    records = _records(project)
    assert len(records) == len(RATES)
    assert all(record.stat().st_size < 150 for record in records)


@pytest.mark.parametrize("change", ["size", "mtime", "inode"])
def test_a_changed_recording_is_measured_again(
    tmp_path: Path, measures: list[int], change: str
) -> None:
    project = _project(tmp_path)
    raw = tmp_path / "raw" / "host.wav"
    record_track_level_profiles(project)
    measures.clear()

    if change == "size":
        raw.write_bytes(raw.read_bytes() + b"\0\0")
    elif change == "mtime":
        stat = raw.stat()
        os.utime(raw, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    else:
        data, stat = raw.read_bytes(), raw.stat()
        copy = raw.with_name("copy.wav")
        copy.write_bytes(data)
        os.utime(copy, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        copy.replace(raw)
    level_profile._FILE_PROFILES.clear()

    track_level_profile(project, "host", sample_rate=WAVEFORM_SAMPLE_RATE)
    assert measures == [WAVEFORM_SAMPLE_RATE]


@pytest.mark.parametrize(
    "damage", ["garbage", "partial", "not_finite", "null", "list", "text", "huge", "deep"]
)
def test_a_damaged_record_is_measured_again(
    tmp_path: Path, measures: list[int], damage: str
) -> None:
    project = _project(tmp_path)
    record_track_level_profiles(project)
    level_profile._FILE_PROFILES.clear()
    expected = track_level_profile(project, "host")
    for record in _records(project):
        record.write_text(
            {
                "garbage": "{not json",
                "partial": '{"room_db": -60.0}',
                "not_finite": '{"room_db": -Infinity, "speech_db": 1, "loud_db": 2}',
                "null": "null",
                "list": "[1, 2, 3]",
                "text": '"x"',
                "huge": '{"room_db": 1e999999, "speech_db": 1, "loud_db": 2}',
                "deep": "[" * 100_000,
            }[damage],
            encoding="utf-8",
        )
    level_profile._FILE_PROFILES.clear()
    measures.clear()

    assert track_level_profile(project, "host") == expected
    assert measures == [WAVEFORM_SAMPLE_RATE]


@pytest.mark.parametrize("step_name", ["analyze_fillers_pauses", "apply_sound_actions"])
def test_a_pipeline_step_that_decodes_the_tracks_records_their_profiles(
    tmp_path: Path, measures: list[int], monkeypatch: pytest.MonkeyPatch, step_name: str
) -> None:
    from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
    from podcast_mcp.pipeline import meta, steps

    project = _project(tmp_path, ("host", "guest"))
    monkeypatch.setattr(REFINE_GATE, "assert_clear", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(meta, "step_noop_reason", lambda *_args, **_kwargs: None)

    def propose(proj: EpisodeProject, *_args: object, **_kwargs: object) -> SimpleNamespace:
        build_track_audio_caches(proj, ["host", "guest"])
        return SimpleNamespace(summary=lambda: "proposed", decisions=[])

    monkeypatch.setattr(steps, "propose_tighten_edits", propose)
    assert not _records(project)

    getattr(steps, step_name)(project, {})

    assert len(_records(project)) == 4
    measured = len(measures)
    level_profile._FILE_PROFILES.clear()
    for tid in ("host", "guest"):
        for rate in RATES:
            track_level_profile(project, tid, sample_rate=rate)
    assert len(measures) == measured


def test_a_new_record_revision_measures_again(
    tmp_path: Path, measures: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path)
    record_track_level_profiles(project)
    before = set(_records(project))
    level_profile._FILE_PROFILES.clear()
    measures.clear()

    monkeypatch.setattr(level_profile, "_RECORD_REV", level_profile._RECORD_REV + 1)
    track_level_profile(project, "host", sample_rate=WAVEFORM_SAMPLE_RATE, record=True)

    assert measures == [WAVEFORM_SAMPLE_RATE]
    assert set(_records(project)) - before


def test_host_prepares_exact_profiles_before_pending_edits(
    tmp_path: Path, measures: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.models import save_project

    project = _project(tmp_path)
    path = save_project(project)
    saved = path.read_bytes()
    raw = tmp_path / "raw" / "host.wav"
    baseline = {rate: track_level_profile(project, "host", sample_rate=rate) for rate in RATES}
    assert not _records(project)
    level_profile._FILE_PROFILES.clear()
    client = TestClient(create_app())
    for index, rate in enumerate(RATES, 1):
        response = client.post(
            "/api/document/level-profile/warm",
            params={"path": str(path)},
            json={"track_id": "host", "sample_rate": rate, "operation_id": str(uuid4())},
        )
        assert response.json() == {"status": "ready"}, response.text
        assert len(_records(project)) == index
        assert path.read_bytes() == saved
    level_profile._FILE_PROFILES.clear()
    measures.clear()

    def unexpected_decode(*args, **kwargs):
        raise AssertionError("exact recorded profile should not decode")

    with monkeypatch.context() as mp:
        mp.setattr(audio_cache.TrackRmsCache, "from_recording", unexpected_decode)
        for rate in RATES:
            assert track_level_profile(project, "host", sample_rate=rate) == baseline[rate]
        assert not measures

    with wave.open(str(raw), "rb") as handle:
        params = handle.getparams()
        quieter = np.frombuffer(handle.readframes(handle.getnframes()), dtype="<i2") // 2
    with wave.open(str(raw), "wb") as handle:
        handle.setparams(params)
        handle.writeframes(quieter.astype("<i2").tobytes())
    level_profile._FILE_PROFILES.clear()
    response = client.post(
        "/api/document/level-profile/warm",
        params={"path": str(path)},
        json={"track_id": "host", "sample_rate": RATES[0], "operation_id": str(uuid4())},
    )
    assert response.json() == {"status": "ready"}, response.text
    assert len(_records(project)) == 3
    assert track_level_profile(project, "host", sample_rate=RATES[0]) != baseline[RATES[0]]
    assert path.read_bytes() == saved


def test_profile_warm_slot_drops_other_work_and_leaves_foreground_readable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.models import save_project
    from podcast_mcp.util.process import current_niceness
    from podcast_mcp.util.project_state import render_lock_held

    project = _project(tmp_path)
    path = save_project(project)
    started = Event()
    release = Event()
    real = audio_cache.track_level_profile

    def hold(proj, track_id, *, sample_rate, record=False, cancel_check=None):
        if record:
            assert current_niceness() == 10
            assert not render_lock_held(proj)
            started.set()
            assert release.wait(10)
        return real(proj, track_id, sample_rate=sample_rate, record=record)

    monkeypatch.setattr(audio_cache, "track_level_profile", hold)
    client = TestClient(create_app())

    def prepare(rate):
        return client.post(
            "/api/document/level-profile/warm",
            params={"path": str(path)},
            json={"track_id": "host", "sample_rate": rate, "operation_id": str(uuid4())},
        )

    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(prepare, RATES[0])
        try:
            assert started.wait(5)
            assert prepare(RATES[1]).json() == {"status": "deferred"}
            assert audio_cache.track_level_profile(project, "host", sample_rate=RATES[1]).live
            assert not first.done()
        finally:
            release.set()
        assert first.result(timeout=5).json() == {"status": "ready"}
    assert prepare(RATES[1]).json() == {"status": "ready"}


def test_profile_warm_defers_suspended_workspace_and_skips_non_dialogue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.models import save_project
    from podcast_mcp.services.document import profile_warm

    project = _project(tmp_path)
    project.timeline.tracks.append(
        Track(
            id="music",
            label="music",
            role=TrackRole.MUSIC,
            media=MediaAsset(path="raw/host.wav", duration_sec=4),
        )
    )
    path = save_project(project)
    client = TestClient(create_app())

    def prepare(track_id):
        return client.post(
            "/api/document/level-profile/warm",
            params={"path": str(path)},
            json={"track_id": track_id, "sample_rate": 16000, "operation_id": str(uuid4())},
        ).json()

    monkeypatch.setattr(profile_warm, "is_workspace_warmup_suspended", lambda _: True)
    assert prepare("host") == {"status": "deferred"}
    monkeypatch.setattr(profile_warm, "is_workspace_warmup_suspended", lambda _: False)
    assert prepare("music") == {"status": "unavailable"}
    assert prepare("missing") == {"status": "unavailable"}
    assert not _records(project)


@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("rate", RATES)
def test_active_profile_cancel_preserves_foreground_and_exact_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shared: bool, rate: int
) -> None:
    import time
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from fastapi.testclient import TestClient

    from podcast_mcp.engines import decode_memo
    from podcast_mcp.engines.ffmpeg import runtime
    from podcast_mcp.gui.server import create_app
    from podcast_mcp.models import save_project
    from podcast_mcp.util.process import PIPE

    project = _project(tmp_path)
    raw = tmp_path / "raw" / "host.wav"
    # A real decode with enough output to fill its pipe before the test releases it.
    with wave.open(str(raw), "rb") as handle:
        params = handle.getparams()
        samples = handle.readframes(handle.getnframes())
    with wave.open(str(raw), "wb") as handle:
        handle.setparams(params)
        for _ in range(15):
            handle.writeframes(samples)
    path = save_project(project)
    saved = path.read_bytes()
    source = raw.read_bytes()
    monkeypatch.setattr(decode_memo, "_now_ns", lambda: time.time_ns() + 3600 * 10**9)

    started, release = Event(), Event()
    children = []
    popen = runtime.popen

    def observe(argv, **kwargs):
        child = popen(argv, **kwargs)
        if kwargs.get("stdout") == PIPE and argv[-2:] == ["f32le", "pipe:1"]:
            children.append(child)
            if len(children) == 1:
                started.set()
                assert release.wait(10)
        return child

    monkeypatch.setattr(runtime, "popen", observe)
    client = TestClient(create_app())
    operation_id = str(uuid4())

    def prepare(id):
        return client.post(
            "/api/document/level-profile/warm",
            params={"path": str(path)},
            json={"track_id": "host", "sample_rate": rate, "operation_id": id},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        warm = pool.submit(prepare, operation_id)
        try:
            assert started.wait(10)
            assert children[0].poll() is None
            foreground = None
            if shared:
                foreground = pool.submit(
                    audio_cache.TrackRmsCache.from_recording, raw, sample_rate=rate
                )
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    with decode_memo._MEMO._lock:
                        if any(
                            flight.users == 2 for flight in decode_memo._MEMO._building.values()
                        ):
                            break
                    time.sleep(0.01)
                else:
                    pytest.fail("foreground never joined the same decode")
            # A late cancellation for an earlier operation cannot stop this check.
            stale = client.post(
                "/api/document/level-profile/cancel",
                params={"path": str(path)},
                json={"operation_id": str(uuid4())},
            )
            assert stale.json() == {"status": "inactive"}
            cancel = client.post(
                "/api/document/level-profile/cancel",
                params={"path": str(path)},
                json={"operation_id": operation_id},
            )
            assert cancel.json() == {"status": "requested"}
            # A different rate uses its own exact decode, even while a warm owns this slot.
            assert track_level_profile(
                project, "host", sample_rate=16000 if rate == 8000 else 8000
            ).live
        finally:
            release.set()
        assert warm.result(timeout=10).json() == {"status": "ready" if shared else "cancelled"}
        if foreground is not None:
            assert foreground.result(timeout=10).profile.live
    exit_code = children[0].poll()
    assert exit_code is not None
    assert (exit_code == 0) is shared
    assert len(_records(project)) == int(shared)
    # A cancelled op has not written a profile; a new operation retries the exact decoder.
    assert prepare(str(uuid4())).json() == {"status": "ready"}
    assert len(children) == (1 if shared else 2)
    assert len(_records(project)) == 1
    expected = audio_cache.TrackRmsCache.from_timeline_stem(raw, sample_rate=rate)
    got = audio_cache.TrackRmsCache.from_recording(raw, sample_rate=rate)
    assert got.samples.tobytes() == expected.samples.tobytes()
    assert got.profile == expected.profile
    assert path.read_bytes() == saved and raw.read_bytes() == source
