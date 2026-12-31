"""A pipeline run records each track's level profile, so a later process reads it back (#2359).

Planning paths read a recording's profile from ``artifacts/level_profiles`` but never write it; the
pipeline writes it. A stem's profile (``stems/``) is written by the cut checks and reconcile that
read it whole.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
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
from podcast_mcp.engines import level_profile, pcm_cache
from podcast_mcp.engines.pcm_cache import TrackRmsCache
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
    for name in ("load_mono_full", "mono_chunks"):
        monkeypatch.setattr(
            level_profile, name, lambda *args, **kwargs: decodes.append(args) or 1 / 0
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
    from tests.polling import wait_for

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

                def joined() -> bool:
                    with decode_memo._MEMO._lock:
                        return any(
                            flight.users == 2 for flight in decode_memo._MEMO._building.values()
                        )

                assert wait_for(joined, timeout=5), "foreground never joined the same decode"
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


def _stem(path: Path, *, seed: int = 3) -> Path:
    samples = np.random.default_rng(seed).normal(0.0, 0.05, 4 * RATE)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(np.rint(samples * 32767).astype("<i2").tobytes())
    return path


def _read_stem(records: Path, stem: Path, rate: int = JUMP_SAMPLE_RATE):
    return level_profile.read_stem_profile(
        records, stem, level_profile.stem_profile_key(stem, rate)
    )


def _recorded_stem(tmp_path: Path, name: str = "host") -> tuple[Path, Path, TrackRmsCache]:
    records = tmp_path / "records"
    stem = _stem(tmp_path / "stems" / f"{name}.wav", seed=len(name))
    cache = TrackRmsCache.from_timeline_stem(stem, record_dir=records)
    return records, stem, cache


def test_a_whole_read_of_a_stem_records_the_profile_of_its_samples(tmp_path: Path) -> None:
    records, stem, cache = _recorded_stem(tmp_path)
    level_profile._FILE_PROFILES.clear()

    assert _read_stem(records, stem) == level_profile.track_profile(cache.samples, JUMP_SAMPLE_RATE)
    assert level_profile.held_file_profile(stem, JUMP_SAMPLE_RATE) is None


@pytest.mark.parametrize("damage", ["truncated", "list", "edited", "another-stems"])
def test_a_stem_record_that_is_not_the_one_written_is_refused(tmp_path: Path, damage: str) -> None:
    records, stem, _ = _recorded_stem(tmp_path)
    record = records / "stems" / "host.json"
    assert _read_stem(records, stem) is not None
    text = record.read_text(encoding="utf-8")

    if damage == "truncated":
        record.write_text(text[: len(text) // 2], encoding="utf-8")
    elif damage == "list":
        record.write_text("[1, 2, 3]", encoding="utf-8")
    elif damage == "edited":
        found = json.loads(text)
        found["profile"]["room_db"] += 1.0
        record.write_text(json.dumps(found), encoding="utf-8")
    else:
        _recorded_stem(tmp_path, "guest")
        shutil.copyfile(records / "stems" / "guest.json", record)

    assert _read_stem(records, stem) is None


@pytest.mark.parametrize("change", ["copied", "ffmpeg", "rate"])
def test_a_stem_record_is_bound_to_the_file_the_decoder_and_the_rate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    records, stem, _ = _recorded_stem(tmp_path)
    rate = JUMP_SAMPLE_RATE

    if change == "copied":
        copy = tmp_path / "copy"
        shutil.copytree(records, copy / "records")
        (copy / "stems").mkdir()
        shutil.copy2(stem, copy / "stems" / stem.name)
        records, stem = copy / "records", copy / "stems" / stem.name
    elif change == "ffmpeg":
        monkeypatch.setattr(level_profile, "ffmpeg_build_id", lambda: ("ffmpeg", "other", 1))
    else:
        rate = WAVEFORM_SAMPLE_RATE

    assert _read_stem(records, stem, rate) is None


@pytest.mark.skipif(sys.platform == "win32", reason="st_ctime is the creation time on Windows")
def test_a_stem_rewritten_in_place_with_its_size_and_mtime_is_measured_again(
    tmp_path: Path,
) -> None:
    records, stem, _ = _recorded_stem(tmp_path)
    before = stem.stat()
    data = bytearray(stem.read_bytes())
    data[-1] ^= 1
    with stem.open("r+b") as handle:
        handle.write(data)
    os.utime(stem, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert (stem.stat().st_size, stem.stat().st_mtime_ns) == (before.st_size, before.st_mtime_ns)

    assert _read_stem(records, stem) is None


def test_a_stem_replaced_during_its_decode_records_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stem = _stem(tmp_path / "host.wav")
    real = pcm_cache.load_mono_full

    def replaced(path: Path, **kwargs: object) -> np.ndarray:
        samples = real(path, **kwargs)
        _stem(tmp_path / "new.wav", seed=4).replace(path)
        return samples

    monkeypatch.setattr(pcm_cache, "load_mono_full", replaced)

    TrackRmsCache.from_timeline_stem(stem, record_dir=tmp_path / "records")

    assert not (tmp_path / "records").exists()


def test_a_stem_record_is_measured_from_the_decode_not_from_a_held_profile(
    tmp_path: Path,
) -> None:
    stem = _stem(tmp_path / "host.wav")
    held = level_profile.LevelProfile(room_db=-1.0, speech_db=-1.0, loud_db=-1.0)
    level_profile._FILE_PROFILES.put(level_profile._profile_key(stem, JUMP_SAMPLE_RATE), held)

    cache = TrackRmsCache.from_timeline_stem(stem, record_dir=tmp_path / "records")

    assert cache.recording_profile == held
    assert _read_stem(tmp_path / "records", stem) == level_profile.track_profile(
        cache.samples, JUMP_SAMPLE_RATE
    )


def test_a_silent_stem_is_recorded(tmp_path: Path) -> None:
    stem = tmp_path / "host.wav"
    with wave.open(str(stem), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(bytes(2 * RATE))

    TrackRmsCache.from_timeline_stem(stem, record_dir=tmp_path / "records")

    assert _read_stem(tmp_path / "records", stem) == level_profile.SILENT


def test_a_change_to_the_recorded_profile_needs_a_new_stem_record_rev() -> None:
    t = np.arange(64_000) / 8_000
    gain = np.where(t % 2 < 1, 0.2, 0.002) * (1 + 0.5 * np.sin(2 * np.pi * 0.3 * t))
    samples = (gain * np.sin(2 * np.pi * 220 * t)).astype(np.float32)

    profile = level_profile.track_profile(samples, 8_000)

    changed = "a stem's recorded profile changed: bump STEM_RECORD_REV and update these values"
    assert vars(profile) == pytest.approx(
        {
            "room_db": -59.610690,
            "speech_db": -13.828810,
            "loud_db": -13.259445,
            "dynamic_range_db": 8.780536,
        },
        abs=1e-3,
    ), changed
    assert level_profile.STEM_RECORD_REV == 1, changed


def _write_pcm16_wav(path: Path, samples: np.ndarray, *, rate: int) -> None:
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm.tobytes())


def test_continuous_long_wav_bails_before_chunk_resamples_with_exact_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collections.abc import Iterable, Iterator

    from podcast_mcp.engines.ffmpeg import FFmpegEngine

    rate = 48_000
    seconds = 200
    t = np.arange(seconds * rate) / rate
    wav = tmp_path / "continuous.wav"
    _write_pcm16_wav(wav, 0.08 * np.sin(2.0 * np.pi * 180.0 * t), rate=rate)

    # Calibrate resampler_locality before spying so we count only chunked-loop spawns.
    assert level_profile.resampler_locality(rate, WAVEFORM_SAMPLE_RATE) is not None
    expected = level_profile.file_frame_levels_db(wav, WAVEFORM_SAMPLE_RATE)
    resample_calls = 0
    real_resample = FFmpegEngine.resample_streams

    def spy_resample(
        chunks: Iterator[np.ndarray], from_rate: int, to_rates: Iterable[int]
    ) -> dict[int, np.ndarray]:
        nonlocal resample_calls
        resample_calls += 1
        return real_resample(chunks, from_rate, to_rates)

    monkeypatch.setattr(FFmpegEngine, "resample_streams", staticmethod(spy_resample))
    with level_profile.open_wav(wav) as wf:
        fast = level_profile._wav_resampled_frame_levels_db(
            wf,
            in_rate=rate,
            out_rate=WAVEFORM_SAMPLE_RATE,
            channels=1,
            width=2,
            nframes=wf.getnframes(),
        )
    assert fast is None
    assert resample_calls == 0

    level_profile._FILE_PROFILES.clear()
    got_prof = level_profile.file_level_profile(wav, sample_rate=WAVEFORM_SAMPLE_RATE)
    expected_prof = level_profile.profile_from_levels(expected, whole_track=True)
    assert got_prof == expected_prof


def test_gated_long_wav_still_uses_zero_skip_resampling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collections.abc import Iterable, Iterator

    from podcast_mcp.engines.ffmpeg import FFmpegEngine

    rate = 48_000
    seconds = 200
    samples = np.zeros(seconds * rate, dtype=np.float64)
    # 5 seconds of speech in chunk 1 surrounded by digital silence in chunk 0 and tail.
    t_burst = np.arange(5 * rate) / rate
    samples[35 * rate : 40 * rate] = 0.1 * np.sin(2.0 * np.pi * 200.0 * t_burst)
    wav = tmp_path / "gated.wav"
    _write_pcm16_wav(wav, samples, rate=rate)

    assert level_profile.resampler_locality(rate, WAVEFORM_SAMPLE_RATE) is not None
    resample_calls = 0
    real_resample = FFmpegEngine.resample_streams

    def spy_resample(
        chunks: Iterator[np.ndarray], from_rate: int, to_rates: Iterable[int]
    ) -> dict[int, np.ndarray]:
        nonlocal resample_calls
        resample_calls += 1
        return real_resample(chunks, from_rate, to_rates)

    monkeypatch.setattr(FFmpegEngine, "resample_streams", staticmethod(spy_resample))
    with level_profile.open_wav(wav) as wf:
        got = level_profile._wav_resampled_frame_levels_db(
            wf,
            in_rate=rate,
            out_rate=WAVEFORM_SAMPLE_RATE,
            channels=1,
            width=2,
            nframes=wf.getnframes(),
        )
    assert got is not None
    assert resample_calls == 1
