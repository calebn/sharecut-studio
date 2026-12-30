from __future__ import annotations

import hashlib
import os
import shutil
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from filelock import Timeout as FileLockTimeout

import podcast_mcp.services.media.waveform as svc
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import waveform_media as wm
from podcast_mcp.engines import waveform_pyramid as wm_pyramid
from podcast_mcp.engines.waveform_pyramid import (
    pyramid_path,
    read_bins,
    read_meta,
    read_pcm_minmax,
    ref_slug,
    wait_pyramid_jobs,
    write_synthetic_pyramid,
)
from podcast_mcp.models import MediaAsset, Track, load_project, save_project
from podcast_mcp.services.media import (
    GeneratingWaveformEntry,
    ReadyWaveformEntry,
    UnavailableWaveformEntry,
    WaveformLevel,
    WaveformStatusResult,
)
from podcast_mcp.services.media.waveform import (
    MediaEntry,
    StaleWaveformKeyError,
    current_key,
    ensure_project_waveforms,
    ensure_track_waveforms,
    gc_pyramids,
    media_index,
    parse_ref,
    pcm_block,
    schedule_stem_waveforms,
    schedule_track_waveforms,
    tile_bytes,
    waveform_status,
)
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.file_locks import hold_shared_file_lock
from podcast_mcp.util.rate_limit import ConcurrencyGate, RateLimitDecision
from waveform_helpers import SR, reset_waveform_caches, waveform_project, write_wav


@pytest.fixture(autouse=True)
def _fresh_caches():
    reset_waveform_caches()
    yield
    wait_pyramid_jobs()


# --- Refs -----------------------------------------------------------------------------


def test_parse_ref_grammar():
    assert parse_ref("track:host") == ("track", "host")
    assert parse_ref("source:a:b") == ("source", "a:b")
    assert parse_ref("stem:t1") == ("stem", "t1")
    for bad in ("host", "track:", "clip:x", "", "TRACK:x"):
        with pytest.raises(ValueError):
            parse_ref(bad)


def test_media_index_lists_raw_refs(tmp_path):
    project_path = waveform_project(tmp_path)
    index = media_index(project_path)
    assert index.artifacts_dir == project_path.parent.resolve() / "artifacts"
    assert set(index.refs) == {"track:host", "track:guest", "source:s_host"}
    assert index.unavailable == {"track:gone": "no-media", "source:ghost": "no-media"}
    host, pinned = index.refs["track:host"], index.refs["source:s_host"]
    assert host.rel_path == pinned.rel_path == "raw/host.wav"
    assert current_key(host) == current_key(pinned)  # cross-lane pin shares the pyramid
    artifacts = project_path.parent.resolve() / "artifacts"
    assert wm.pyramid_target(artifacts, "track:host", host).key == current_key(host)


def test_media_watch_paths_follow_the_ref_walk(tmp_path):
    project_path = waveform_project(tmp_path)
    project = load_project(project_path)
    ws = project_path.parent.resolve()
    stems = ws / "artifacts" / "tracks"
    watched = {p.resolve() for p in wm.media_watch_paths(project)}
    assert {ws / "raw" / "host.wav", ws / "raw" / "missing.wav"} <= watched
    assert {stems / "host.wav", stems / "host.hash"} <= watched
    assert stems / "empty.wav" not in watched  # no media, no stem ref
    assert (ws.parent / "outside.wav").resolve() not in watched  # escaping media is skipped
    refs = wm.collect_media_refs(project, defaults=load_defaults()).refs
    assert {e.abs_path.resolve() for e in refs.values()} <= watched


def test_media_index_stems_fresh_only_and_unsafe_ids(tmp_path):
    project_path = waveform_project(tmp_path)
    project = load_project(project_path)
    project.timeline.tracks.append(
        Track(id="bad id", label="Bad", media=MediaAsset(path="raw/guest.wav"))
    )
    save_project(project)
    stems = project_path.parent / "artifacts" / "tracks"
    write_wav(stems / "host.wav", 640)
    write_wav(stems / "guest.wav", 640)
    with patch.object(wm, "stem_is_fresh", lambda _p, tid, **_kw: tid in {"host", "gone"}):
        index = media_index(project_path)
    assert index.refs["stem:host"].kind == "stem"
    assert index.refs["stem:host"].rel_path == "artifacts/tracks/host.wav"
    assert "stem:guest" not in index.refs  # stale stem excluded
    assert "stem:gone" not in index.refs  # fresh but no file
    assert index.unavailable["stem:bad id"] == "unsafe-id"
    assert "track:bad id" in index.refs
    assert ref_slug("track", "bad id").startswith("track-h")


def test_media_index_cache_hits_and_revision_race(tmp_path, monkeypatch):
    project_path = waveform_project(tmp_path)
    real_open = svc.open_project
    calls: list[int] = []

    def counting(path):
        calls.append(1)
        return real_open(path)

    monkeypatch.setattr(svc, "open_project", counting)
    first = media_index(project_path)
    assert media_index(project_path) is first
    assert len(calls) == 1

    def racing(path):
        calls.append(1)
        result = real_open(path)
        os.utime(path, ns=(time.time_ns(), time.time_ns() + 5_000_000))
        return result

    monkeypatch.setattr(svc, "open_project", racing)
    save_project(load_project(project_path))  # new revision -> miss
    media_index(project_path)
    monkeypatch.setattr(svc, "open_project", counting)
    media_index(project_path)
    assert len(calls) == 3  # the racing parse was not cached


def test_media_index_reparses_after_stem_render_and_evicts(tmp_path, monkeypatch):
    project_path = waveform_project(tmp_path)
    first = media_index(project_path)
    write_wav(project_path.parent / "artifacts" / "tracks" / "host.wav", 640)
    assert media_index(project_path) is not first  # stems folder changed
    monkeypatch.setattr(svc, "_INDEX", BoundedCache(1))
    other = waveform_project(tmp_path / "other")
    media_index(other)
    assert len(svc._INDEX) == 1


def test_keys_change_with_size_and_mtime(tmp_path):
    project_path = waveform_project(tmp_path)
    entry = media_index(project_path).refs["track:host"]
    key = current_key(entry)
    st = entry.abs_path.stat()
    os.utime(entry.abs_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    touched = current_key(entry)
    assert touched != key
    with entry.abs_path.open("ab") as fh:
        fh.write(b"\0\0")
    os.utime(entry.abs_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    assert current_key(entry) not in {key, touched}


# --- Status ---------------------------------------------------------------------------


def test_status_generating_then_ready_and_links_shared_media(tmp_path):
    project_path = waveform_project(tmp_path)
    status = waveform_status(project_path, "raw")
    assert isinstance(status, WaveformStatusResult)
    assert status.format_version == 1
    assert list(status.media) == sorted(status.media)
    media = status.media
    assert media["track:host"] == GeneratingWaveformEntry()
    assert media["source:s_host"] == GeneratingWaveformEntry()
    assert media["track:gone"] == UnavailableWaveformEntry(reason="no-media")
    assert media["source:ghost"] == UnavailableWaveformEntry(reason="no-media")
    wait_pyramid_jobs()
    ready = waveform_status(project_path, "raw").media
    host = ready["track:host"]
    assert isinstance(host, ReadyWaveformEntry)
    assert host.status == "ready"
    assert host.sample_rate == SR
    assert host.channels == 1
    assert host.total_frames == 64 * 300
    assert host.base_spp == 64
    assert host.level_factor == 4
    assert host.bins_per_tile == 4096
    assert host.levels == [WaveformLevel(spp=64, bins=300)]
    source = ready["source:s_host"]
    assert isinstance(source, ReadyWaveformEntry)
    assert source.key == host.key
    peaks = project_path.parent / "artifacts" / "peaks"
    a = pyramid_path(peaks, "track-host", host.key)
    b = pyramid_path(peaks, "source-s_host", host.key)
    assert a.stat().st_size == b.stat().st_size
    assert a.read_bytes() == b.read_bytes()


def test_status_pending_then_failed(tmp_path):
    project_path = waveform_project(tmp_path, frames=64 * 301)
    release = threading.Event()
    real_decode = wm_pyramid.decode_media

    def blocked(path, **kw):
        if path.name != "guest.wav":
            return real_decode(path, **kw)
        release.wait(timeout=5)
        raise RuntimeError("decode boom")

    with patch.object(wm_pyramid, "decode_media", side_effect=blocked):
        first = waveform_status(project_path, "raw").media["track:guest"]
        assert first == GeneratingWaveformEntry()
        again = waveform_status(project_path, "raw").media["track:guest"]
        assert again == GeneratingWaveformEntry()
        release.set()
        wait_pyramid_jobs()
    failed = waveform_status(project_path, "raw").media["track:guest"]
    assert failed == UnavailableWaveformEntry(reason="decode-failed")


def _two_projects_with_the_same_media(tmp_path):
    first = waveform_project(tmp_path / "first", frames=64 * 303)
    second = waveform_project(tmp_path / "second", frames=64 * 303)
    shutil.copystat(first.parent / "raw" / "host.wav", second.parent / "raw" / "host.wav")
    entry = media_index(second).refs["track:host"]
    key = current_key(entry)
    assert key == current_key(media_index(first).refs["track:host"])
    return first, second, pyramid_path(second.parent / "artifacts" / "peaks", "track-host", key)


def _schedule_host(project_path):
    project = load_project(project_path)
    track = project.track_by_id("host")
    assert track is not None
    return schedule_track_waveforms(project, track, defaults=load_defaults())


def test_failed_build_in_one_project_does_not_block_another(tmp_path):
    first, second, out = _two_projects_with_the_same_media(tmp_path)
    with patch.object(wm_pyramid, "decode_media", side_effect=RuntimeError("disk full")):
        _schedule_host(first)
        wait_pyramid_jobs()
    failed = waveform_status(first, "raw").media["track:host"]
    assert failed == UnavailableWaveformEntry(reason="decode-failed")

    assert _schedule_host(second) == 1
    wait_pyramid_jobs()
    assert out.is_file()
    assert waveform_status(second, "raw").media["track:host"].status == "ready"


def test_pending_build_in_one_project_does_not_swallow_another(tmp_path):
    first, second, out = _two_projects_with_the_same_media(tmp_path)
    release = threading.Event()
    real_decode = wm_pyramid.decode_media

    def blocked(path, **kw):
        if path.is_relative_to(first.parent):
            release.wait(timeout=5)
        return real_decode(path, **kw)

    with patch.object(wm_pyramid, "decode_media", side_effect=blocked):
        _schedule_host(first)
        _schedule_host(second)
        release.set()
        wait_pyramid_jobs()
    assert out.is_file()


def test_status_drops_and_rebuilds_corrupt_pyramid(tmp_path):
    project_path = waveform_project(tmp_path, frames=64 * 302)
    entry = media_index(project_path).refs["track:host"]
    peaks = project_path.parent / "artifacts" / "peaks"
    out = pyramid_path(peaks, "track-host", current_key(entry))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(b"garbage")
    assert waveform_status(project_path, "raw").media["track:host"] == GeneratingWaveformEntry()
    wait_pyramid_jobs()
    assert read_meta(out).total_frames == 64 * 302


def test_status_rebuilds_instead_of_reusing_a_legacy_short_pyramid(tmp_path):
    project_path = waveform_project(tmp_path)
    entry = media_index(project_path).refs["track:host"]
    st = entry.abs_path.stat()
    old_key = hashlib.sha256(
        f"1|{entry.rel_path}|{st.st_size}|{st.st_mtime_ns}".encode()
    ).hexdigest()[:20]
    old = pyramid_path(project_path.parent / "artifacts" / "peaks", "track-host", old_key)
    write_synthetic_pyramid(old, sample_rate=SR, total_frames=1, seed=1)

    assert waveform_status(project_path, "raw").media["track:host"] == GeneratingWaveformEntry()
    wait_pyramid_jobs()
    ready = waveform_status(project_path, "raw").media["track:host"]
    assert ready.status == "ready"
    assert ready.key != old_key
    assert ready.total_frames == 64 * 300


def test_old_job_does_not_prune_new_media_path_for_the_same_ref(tmp_path):
    project_path = waveform_project(tmp_path)
    artifacts = project_path.parent / "artifacts"
    old_entry = media_index(project_path).refs["track:host"]
    old_key = current_key(old_entry)
    entered = threading.Event()
    release = threading.Event()
    real_decode = wm_pyramid.decode_media

    def blocked(path, **kwargs):
        if path == old_entry.abs_path:
            entered.set()
            assert release.wait(5)
        return real_decode(path, **kwargs)

    with patch.object(wm_pyramid, "decode_media", side_effect=blocked):
        try:
            assert wm.schedule_media_ref(
                artifacts, "track:host", old_entry, defaults=load_defaults()
            )
            assert entered.wait(5)
            project = load_project(project_path)
            host = project.track_by_id("host")
            assert host is not None and host.media is not None
            host.media.path = "raw/guest.wav"
            save_project(project, project_path)
            new_entry = wm.collect_media_refs(
                load_project(project_path), defaults=load_defaults()
            ).refs["track:host"]
            live_key = current_key(new_entry)
            peaks = artifacts / "peaks"
            live = pyramid_path(peaks, "track-host", live_key)
            wm_pyramid.build_pyramid("track:host", live_key, new_entry.abs_path, live)
            other = pyramid_path(peaks, "track-host", "a" * 20)
            write_synthetic_pyramid(other, sample_rate=SR, total_frames=1, seed=1)
            os.utime(other, (time.time() + 10, time.time() + 10))
        finally:
            release.set()
            wait_pyramid_jobs()

    assert read_meta(live).total_frames == 64 * 301
    assert pyramid_path(peaks, "track-host", old_key).exists()


def test_tile_and_pcm_treat_a_corrupt_pyramid_as_missing(tmp_path):
    project_path = waveform_project(tmp_path)
    waveform_status(project_path, "raw")
    wait_pyramid_jobs()
    key = waveform_status(project_path, "raw").media["track:host"].key
    out = pyramid_path(project_path.parent / "artifacts" / "peaks", "track-host", key)
    for read in (
        lambda: tile_bytes(project_path, "track:host", key, 0, 0, 1),
        lambda: pcm_block(project_path, "track:host", key, 0),
    ):
        out.write_bytes(b"garbage")
        svc._META.clear()
        with pytest.raises(svc.WaveformDecodeError):
            read()
        assert not out.exists()


@pytest.mark.parametrize("read_kind", ["status", "tile", "pcm", "cached-tile"])
def test_corrupt_reader_preserves_a_concurrently_rebuilt_pyramid(tmp_path, monkeypatch, read_kind):
    project_path = waveform_project(tmp_path)
    waveform_status(project_path, "raw")
    wait_pyramid_jobs()
    key = waveform_status(project_path, "raw").media["track:host"].key
    out = pyramid_path(project_path.parent.resolve() / "artifacts" / "peaks", "track-host", key)
    out.write_bytes(b"garbage")
    if read_kind != "cached-tile":
        svc._META.clear()
    observed = threading.Event()
    replaced = threading.Event()
    cleanup_started = threading.Event()
    finished = threading.Event()
    errors = []
    real_drop = svc._drop_pyramid

    def delayed_drop(path, observed_key):
        observed.set()
        assert replaced.wait(5)
        cleanup_started.set()
        real_drop(path, observed_key)

    def read():
        try:
            if read_kind == "status":
                waveform_status(project_path, "raw")
            elif read_kind == "pcm":
                pcm_block(project_path, "track:host", key, 0)
            else:
                tile_bytes(project_path, "track:host", key, 0, 0, 1)
        except svc.WaveformDecodeError:
            pass
        except BaseException as exc:
            errors.append(exc)
        finally:
            finished.set()

    monkeypatch.setattr(svc, "_drop_pyramid", delayed_drop)
    monkeypatch.setattr(svc, "schedule_pyramid_build", lambda *args, **kwargs: False)
    reader = threading.Thread(target=read)
    reader.start()
    try:
        assert observed.wait(5)
        with hold_shared_file_lock(out.parent / ".waveform.lock", timeout=5):
            write_synthetic_pyramid(out, sample_rate=SR, total_frames=64 * 300, seed=7)
            replaced.set()
            assert cleanup_started.wait(5)
            assert not finished.wait(0.1)
    finally:
        replaced.set()
        reader.join(5)
    assert not reader.is_alive()
    assert errors == []
    assert read_meta(out).total_frames == 64 * 300
    assert waveform_status(project_path, "raw").media["track:host"].status == "ready"


def test_drop_pyramid_unlinks_and_evicts_the_cached_header(tmp_path):
    project_path = waveform_project(tmp_path)
    waveform_status(project_path, "raw")
    wait_pyramid_jobs()
    key = waveform_status(project_path, "raw").media["track:host"].key
    out = pyramid_path(project_path.parent.resolve() / "artifacts" / "peaks", "track-host", key)
    assert (str(out), key) in svc._META
    out.write_bytes(b"garbage")
    svc._drop_pyramid(out, key)
    assert not out.exists()
    assert (str(out), key) not in svc._META
    svc._drop_pyramid(out, key)  # already gone: no error


@pytest.mark.parametrize("error", [OSError("unreadable"), FileLockTimeout("waveform.lock")])
def test_corruption_cleanup_failure_keeps_the_file_and_evicts_the_header(tmp_path, error):
    project_path = waveform_project(tmp_path)
    waveform_status(project_path, "raw")
    wait_pyramid_jobs()
    key = waveform_status(project_path, "raw").media["track:host"].key
    out = pyramid_path(project_path.parent.resolve() / "artifacts" / "peaks", "track-host", key)
    assert (str(out), key) in svc._META
    out.write_bytes(b"garbage")
    with patch.object(svc, "hold_shared_file_lock", side_effect=error):
        svc._drop_pyramid(out, key)
    assert out.read_bytes() == b"garbage"
    assert (str(out), key) not in svc._META


def test_tile_bytes_short_read_under_a_cached_header_is_corrupt(tmp_path):
    project_path = waveform_project(tmp_path)
    waveform_status(project_path, "raw")
    wait_pyramid_jobs()
    key = waveform_status(project_path, "raw").media["track:host"].key
    out = pyramid_path(project_path.parent.resolve() / "artifacts" / "peaks", "track-host", key)
    assert (str(out), key) in svc._META  # status cached the header
    out.write_bytes(b"garbage")
    with pytest.raises(svc.WaveformDecodeError):
        tile_bytes(project_path, "track:host", key, 0, 0, 1)
    assert not out.exists()
    assert (str(out), key) not in svc._META
    assert waveform_status(project_path, "raw").media["track:host"] == GeneratingWaveformEntry()
    wait_pyramid_jobs()
    assert out.exists()


def test_status_schedule_refused_and_vanished_media(tmp_path):
    project_path = waveform_project(tmp_path)
    with patch.object(svc, "schedule_pyramid_build", return_value=False):
        media = waveform_status(project_path, "raw").media
    assert media["track:host"] == UnavailableWaveformEntry(reason="decode-failed")
    (project_path.parent / "raw" / "guest.wav").unlink()  # after the index was cached
    media = waveform_status(project_path, "raw").media
    assert media["track:guest"] == UnavailableWaveformEntry(reason="no-media")


def test_status_stem_kind(tmp_path):
    project_path = waveform_project(tmp_path)
    write_wav(project_path.parent / "artifacts" / "tracks" / "host.wav", 640)
    with patch.object(wm, "stem_is_fresh", lambda _p, tid, **_kw: tid == "host"):
        media = waveform_status(project_path, "stem").media
    assert media == {"stem:host": GeneratingWaveformEntry()}


# --- Tiles and PCM --------------------------------------------------------------------


def _ready(project_path: Path, ref: str = "track:host") -> tuple[str, Path]:
    waveform_status(project_path, "raw")
    wait_pyramid_jobs()
    key = waveform_status(project_path, "raw").media[ref].key
    kind, ref_id = parse_ref(ref)
    return key, pyramid_path(
        project_path.parent / "artifacts" / "peaks", ref_slug(kind, ref_id), key
    )


def test_tile_bytes_match_read_bins_without_parsing(tmp_path, monkeypatch):
    project_path = waveform_project(tmp_path)
    key, path = _ready(project_path)
    monkeypatch.setattr(svc, "open_project", lambda _p: pytest.fail("tiles must not parse"))
    meta = read_meta(path)
    body = tile_bytes(project_path, "track:host", key, 0, 0, 16)
    assert body == read_bins(path, meta, 0, 0, 16 * 4096)
    assert len(body) == 300 * 6
    assert all(isinstance(k, tuple) and k[0].endswith(".wfpk") for k in svc._META)


@pytest.mark.parametrize(
    ("ref", "key", "level", "start", "count", "exc"),
    [
        ("track:host", "NOTAKEY", 0, 0, 1, ValueError),
        ("bogus", None, 0, 0, 1, ValueError),
        ("track:host", None, 1, 0, 1, ValueError),
        ("track:host", None, 0, 0, 0, ValueError),
        ("track:host", None, 0, 0, 17, ValueError),
        ("track:host", None, 0, -1, 1, ValueError),
        ("track:host", None, 0, 1, 1, ValueError),
        ("track:guest", None, 0, 0, 1, LookupError),
        ("track:host", "0" * 20, 0, 0, 1, LookupError),
    ],
)
def test_tile_bytes_rejects_bad_input(tmp_path, ref, key, level, start, count, exc):
    project_path = waveform_project(tmp_path)
    live, _ = _ready(project_path)
    if ref == "track:guest":
        for p in (project_path.parent / "artifacts" / "peaks").glob("track-guest.*"):
            p.unlink()
    with pytest.raises(exc):
        tile_bytes(project_path, ref, key or live, level, start, count)


def test_pcm_block_bounds_and_stale_key(tmp_path, monkeypatch):
    monkeypatch.setattr(svc, "pcm_block_frames", lambda: 256)
    project_path = waveform_project(tmp_path)
    key, _ = _ready(project_path)
    audio = project_path.parent / "raw" / "host.wav"
    first = pcm_block(project_path, "track:host", key, 0)
    np.testing.assert_array_equal(
        np.frombuffer(first, "<i2").reshape(-1, 2), read_pcm_minmax(audio, 0, 256)
    )
    last = pcm_block(project_path, "track:host", key, 74)  # 19200 frames = 75 blocks
    assert len(last) == 256 * 4
    for block in (-1, 75):
        with pytest.raises(ValueError):
            pcm_block(project_path, "track:host", key, block)
    with pytest.raises(StaleWaveformKeyError):
        pcm_block(project_path, "track:host", "0" * 20, 0)
    with pytest.raises(LookupError):
        pcm_block(project_path, "track:nope", key, 0)
    with pytest.raises(ValueError):
        pcm_block(project_path, "nope", key, 0)


# --- Hooks ----------------------------------------------------------------------------


def test_schedule_track_waveforms_covers_lane_sources(tmp_path):
    project_path = waveform_project(tmp_path)
    project = load_project(project_path)
    guest = project.track_by_id("guest")
    assert guest is not None
    assert (
        schedule_track_waveforms(project, guest, defaults=load_defaults()) == 2
    )  # track:guest + source:s_host
    wait_pyramid_jobs()
    peaks = project.artifacts_dir() / "peaks"
    assert sorted(p.name.split(".")[0] for p in peaks.glob("*.wfpk")) == [
        "source-s_host",
        "track-guest",
    ]
    assert (
        schedule_track_waveforms(project, guest, defaults=load_defaults()) == 2
    )  # already on disk
    gone = project.track_by_id("gone")
    assert gone is not None
    assert schedule_track_waveforms(project, gone, defaults=load_defaults()) == 0


def test_schedule_media_ref_missing_file_is_false(tmp_path):
    entry = wm.MediaEntry(kind="raw", abs_path=tmp_path / "missing.wav", rel_path="missing.wav")
    assert wm.schedule_media_ref(tmp_path, "track:x", entry, defaults=load_defaults()) is False


def test_schedule_stem_waveforms(tmp_path):
    project_path = waveform_project(tmp_path)
    project = load_project(project_path)
    write_wav(project.artifacts_dir() / "tracks" / "host.wav", 640)
    assert (
        schedule_stem_waveforms(project, ["host", "guest", "../evil"], defaults=load_defaults())
        == 1
    )
    wait_pyramid_jobs()
    assert [p.name.split(".")[0] for p in (project.artifacts_dir() / "peaks").glob("*.wfpk")] == [
        "stem-host"
    ]


def test_ensure_track_waveforms_builds_inline(tmp_path):
    project_path = waveform_project(tmp_path)
    project = load_project(project_path)
    host = project.track_by_id("host")
    assert host is not None
    assert ensure_track_waveforms(project, host, defaults=load_defaults()) == 1
    assert list((project.artifacts_dir() / "peaks").glob("track-host.*.wfpk"))
    with patch.object(wm, "build_pyramid") as build:
        assert ensure_track_waveforms(project, host, defaults=load_defaults()) == 1  # already there
    build.assert_not_called()
    guest = project.track_by_id("guest")
    assert guest is not None
    with patch.object(wm, "build_pyramid", side_effect=RuntimeError("boom")):
        assert (
            ensure_track_waveforms(project, guest, defaults=load_defaults()) == 0
        )  # both guest-lane builds fail
    assert not list((project.artifacts_dir() / "peaks").glob("track-guest.*.wfpk"))


def test_ensure_project_waveforms_track_refs_only_then_all(tmp_path):
    project = load_project(waveform_project(tmp_path))
    peaks = project.artifacts_dir() / "peaks"
    # host + guest track refs; gone/escape have no drawable media
    assert ensure_project_waveforms(project, sources=False, defaults=load_defaults()) == 2
    assert list(peaks.glob("track-host.*.wfpk"))
    assert list(peaks.glob("track-guest.*.wfpk"))
    assert not list(peaks.glob("source-*.wfpk"))
    # default also builds the guest lane's clip source (s_host)
    assert ensure_project_waveforms(project, defaults=load_defaults()) == 3
    assert list(peaks.glob("source-s_host.*.wfpk"))


def test_ensure_project_waveforms_includes_segment_lane_without_track_media(tmp_path):
    from podcast_mcp.models import Clip, EpisodeProject, SourceRecording, TrackRole
    from podcast_mcp.models.timeline import SegmentRef

    ws = tmp_path / "seg_ws"
    write_wav(ws / "raw" / "seg.wav", 64 * 300)
    project = EpisodeProject.create("seg", str(ws))
    project.timeline.tracks = [
        Track(id="seg_lane", label="Segment", role=TrackRole.MUSIC),
        Track(id="empty", label="Empty", role=TrackRole.MUSIC),
    ]
    project.sources = [SourceRecording(id="s_seg", path="raw/seg.wav")]
    project.timeline.clips = [
        Clip(
            id="c_seg",
            track_id="seg_lane",
            source_id="s_seg",
            source_start=0.0,
            source_end=1.0,
            timeline_start=0.0,
            segment_ref=SegmentRef(segment_id="bed", version=1, content_sha256="b" * 64),
        )
    ]
    save_project(project)

    assert ensure_project_waveforms(project, defaults=load_defaults()) == 1
    assert list((project.artifacts_dir() / "peaks").glob("source-s_seg.*.wfpk"))


# --- GC -------------------------------------------------------------------------------


def test_track_media_refs_sources_flag(tmp_path):
    project = load_project(waveform_project(tmp_path))
    guest = project.track_by_id("guest")
    assert guest is not None
    assert set(
        wm.track_media_refs(project, guest, sources=False, defaults=load_defaults()).refs
    ) == {"track:guest"}
    assert set(wm.track_media_refs(project, guest, defaults=load_defaults()).refs) == {
        "track:guest",
        "source:s_host",
    }


def test_gc_pyramids_drops_week_old_orphans_once(tmp_path):
    project_path = waveform_project(tmp_path)
    peaks = project_path.parent / "artifacts" / "peaks"
    peaks.mkdir(parents=True)
    old = time.time() - 8 * 86_400
    names = {
        "orphan_old": "track-deleted.0123456789abcdef0123.wfpk",
        "orphan_new": "track-deleted2.0123456789abcdef0123.wfpk",
        "live_old": "track-host.0123456789abcdef0123.wfpk",
        "odd": "not-a-pyramid.wfpk",
    }
    for label, name in names.items():
        path = peaks / name
        path.write_bytes(b"x")
        if label != "orphan_new":
            os.utime(path, (old, old))
    assert gc_pyramids(project_path) == 1
    assert not (peaks / names["orphan_old"]).exists()
    assert all((peaks / names[k]).exists() for k in ("orphan_new", "live_old", "odd"))
    (peaks / names["orphan_new"]).touch()
    os.utime(peaks / names["orphan_new"], (old, old))
    assert gc_pyramids(project_path) == 0  # once per process per project


def test_gc_refreshes_live_refs_after_waiting_for_publication(tmp_path, monkeypatch):
    project_path = waveform_project(tmp_path)
    project = load_project(project_path)
    ensure_project_waveforms(project, defaults=load_defaults())
    stale_index = media_index(project_path)
    audio = project_path.parent / "raw" / "new.wav"
    write_wav(audio, 8000)
    entry = MediaEntry("raw", audio, "raw/new.wav")
    key = current_key(entry)
    peaks = project_path.parent / "artifacts" / "peaks"
    donor = pyramid_path(peaks, "track-retired", key)
    wm_pyramid.build_pyramid("track:retired", key, audio, donor)
    expected = donor.read_bytes()
    old = time.time() - 9 * 86_400
    os.utime(donor, (old, old))
    out = pyramid_path(peaks, "track-new", key)
    waiting = threading.Event()
    errors = []
    removed = []

    @contextmanager
    def observed_lock(path, *, timeout):
        waiting.set()
        with hold_shared_file_lock(path, timeout=timeout) as lock:
            yield lock

    def collect():
        try:
            removed.append(gc_pyramids(project_path, stale_index))
        except BaseException as exc:
            errors.append(exc)

    monkeypatch.setattr(svc, "hold_shared_file_lock", observed_lock)
    with hold_shared_file_lock(peaks / ".waveform.lock", timeout=5):
        collector = threading.Thread(target=collect)
        collector.start()
        assert waiting.wait(5)
        project.timeline.tracks.append(
            Track(id="new", label="New", media=MediaAsset(path="raw/new.wav"))
        )
        save_project(project, project_path)
        wm_pyramid.build_pyramid("track:new", key, audio, out)
        assert out.stat().st_ino == donor.stat().st_ino
    collector.join(5)
    assert not collector.is_alive()
    assert errors == []
    assert removed == [1]
    assert out.read_bytes() == expected
    with patch.object(wm_pyramid, "decode_media") as decode:
        assert waveform_status(project_path, "raw").media["track:new"].status == "ready"
        wait_pyramid_jobs()
    decode.assert_not_called()


def test_episode_service_hooks_schedule_waveforms(minimal_project, sample_wav, tmp_path):
    from podcast_mcp.services.app.workspace import ProjectWorkspace
    from podcast_mcp.services.document import EpisodeService

    ws = ProjectWorkspace.open(minimal_project)
    EpisodeService(ws).add_track("host2", str(sample_wav), speaker="Host")
    wait_pyramid_jobs()
    peaks = ws.project.artifacts_dir() / "peaks"
    assert len(list(peaks.glob("track-host2.*.wfpk"))) == 1
    other = write_wav(tmp_path / "other.wav", 64 * 50, seed=7)
    EpisodeService(ws).set_track_media("host2", str(other))
    wait_pyramid_jobs()
    assert len(list(peaks.glob("track-host2.*.wfpk"))) == 2  # live + previous key


def test_stem_symlinked_outside_workspace_is_skipped(tmp_path):
    project_path = waveform_project(tmp_path)
    project = load_project(project_path)
    outside = write_wav(tmp_path / "outside.wav", 640)
    stems = project.artifacts_dir() / "tracks"
    stems.mkdir(parents=True)
    (stems / "host.wav").symlink_to(outside)
    assert schedule_stem_waveforms(project, ["host"], defaults=load_defaults()) == 0


def test_meta_cache_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(svc, "_META", BoundedCache(1))
    project_path = waveform_project(tmp_path)
    waveform_status(project_path, "raw")
    wait_pyramid_jobs()
    media = waveform_status(project_path, "raw").media
    assert media["track:host"].status == media["track:guest"].status == "ready"
    assert len(svc._META) == 1


def test_live_key_maps_missing_media_to_lookup_error(tmp_path):
    entry = MediaEntry(kind="raw", abs_path=tmp_path / "nope.wav", rel_path="nope.wav")
    with pytest.raises(LookupError):
        svc.live_key(entry)


def test_pcm_block_decode_failure_is_lookup_error(tmp_path, monkeypatch):
    monkeypatch.setattr(svc, "pcm_block_frames", lambda: 256)
    project_path = waveform_project(tmp_path)
    key, _ = _ready(project_path)

    def boom(*_a, **_k):
        raise RuntimeError("ffmpeg failed")

    monkeypatch.setattr(svc, "read_pcm_minmax", boom)
    with pytest.raises(svc.WaveformDecodeError):
        pcm_block(project_path, "track:host", key, 0)


def test_pcm_block_stale_when_media_changes_mid_read(tmp_path, monkeypatch):
    monkeypatch.setattr(svc, "pcm_block_frames", lambda: 256)
    project_path = waveform_project(tmp_path)
    key, _ = _ready(project_path)
    audio = project_path.parent / "raw" / "host.wav"
    real = svc.read_pcm_minmax

    def swapping(*a, **k):
        out = real(*a, **k)
        st = audio.stat()
        os.utime(audio, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        return out

    monkeypatch.setattr(svc, "read_pcm_minmax", swapping)
    with pytest.raises(StaleWaveformKeyError):
        pcm_block(project_path, "track:host", key, 0)


def _compressed(monkeypatch, *, slots: int = 1) -> ConcurrencyGate:
    """Treat the fixture WAVs as ffmpeg media (they still read through the fast path) and
    give pcm_block *slots* decode slots."""
    monkeypatch.setattr(svc, "pcm_block_frames", lambda: 256)
    monkeypatch.setattr(svc, "probe_pcm_source", lambda p: wm_pyramid.PcmSource(p, None))

    def fast_path_read(*a, **k):
        k.pop("source", None)  # the fake source has no WAV info; let the engine re-probe
        return wm_pyramid.read_pcm_minmax(*a, **k)

    monkeypatch.setattr(svc, "read_pcm_minmax", fast_path_read)
    gate = ConcurrencyGate(limit=slots, bucket_name="pcm_decode")
    monkeypatch.setattr(svc, "_PCM_DECODES", gate)
    return gate


def test_waveform_busy_error_carries_the_gate_retry_after():
    err = svc.WaveformBusyError(
        RateLimitDecision(allowed=False, bucket="pcm_decode", retry_after_sec=2.5)
    )
    assert err.retry_after == "3"
    assert str(err) == "waveform decoder busy"


def test_pcm_block_busy_when_every_decode_slot_is_taken(tmp_path, monkeypatch):
    gate = _compressed(monkeypatch)
    project_path = waveform_project(tmp_path)
    key, _ = _ready(project_path)
    calls: list[int] = []
    real = svc.read_pcm_minmax

    def counting(*a, **k):
        calls.append(1)
        return real(*a, **k)

    monkeypatch.setattr(svc, "read_pcm_minmax", counting)
    assert gate.try_enter(svc._PCM_GATE_KEY).allowed
    with pytest.raises(svc.WaveformBusyError):
        pcm_block(project_path, "track:host", key, 0)
    assert calls == []
    gate.exit(svc._PCM_GATE_KEY)
    body = pcm_block(project_path, "track:host", key, 0)
    assert len(body) == 256 * 4
    assert gate.try_enter(svc._PCM_GATE_KEY).allowed
    gate.exit(svc._PCM_GATE_KEY)


def test_pcm_block_releases_the_slot_on_failure(tmp_path, monkeypatch):
    gate = _compressed(monkeypatch)
    project_path = waveform_project(tmp_path)
    key, _ = _ready(project_path)
    real = svc.read_pcm_minmax

    def boom(*_a, **_k):
        raise RuntimeError("ffmpeg failed")

    monkeypatch.setattr(svc, "read_pcm_minmax", boom)
    with pytest.raises(svc.WaveformDecodeError):
        pcm_block(project_path, "track:host", key, 0)
    assert not _pcm_block_locked(project_path, key, 0)
    assert gate.try_enter(svc._PCM_GATE_KEY).allowed
    gate.exit(svc._PCM_GATE_KEY)

    audio = project_path.parent / "raw" / "host.wav"

    def swapping(*a, **k):
        out = real(*a, **k)
        st = audio.stat()
        os.utime(audio, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        return out

    monkeypatch.setattr(svc, "read_pcm_minmax", swapping)
    with pytest.raises(StaleWaveformKeyError):
        pcm_block(project_path, "track:host", key, 1)
    assert not _pcm_block_locked(project_path, key, 1)
    assert gate.try_enter(svc._PCM_GATE_KEY).allowed
    gate.exit(svc._PCM_GATE_KEY)


def test_pcm_block_wav_fast_path_takes_no_slot(tmp_path, monkeypatch):
    monkeypatch.setattr(svc, "pcm_block_frames", lambda: 256)
    project_path = waveform_project(tmp_path)
    key, _ = _ready(project_path)
    gate = ConcurrencyGate(limit=1, bucket_name="pcm_decode")
    assert gate.try_enter(svc._PCM_GATE_KEY).allowed
    monkeypatch.setattr(svc, "_PCM_DECODES", gate)
    seen: list[object] = []
    real = svc.read_pcm_minmax

    def spy(*a, **k):
        seen.append(k.get("source"))
        return real(*a, **k)

    monkeypatch.setattr(svc, "read_pcm_minmax", spy)
    body = pcm_block(project_path, "track:host", key, 0)
    assert len(body) == 256 * 4
    assert len(seen) == 1
    assert isinstance(seen[0], wm_pyramid.PcmSource)
    assert seen[0].needs_decode is False  # the pcm_block probe is reused, not repeated


def _run_pcm(results: dict[str, object], name: str, project_path: Path, key: str) -> None:
    try:
        results[name] = pcm_block(project_path, "track:host", key, 0)
    except BaseException as exc:
        results[name] = exc


def _pcm_block_locked(project_path: Path, key: str, block: int) -> bool:
    """Whether the per-block lock registry still holds ``track:host`` *block*."""
    entry = svc.media_index(project_path).refs["track:host"]
    return (str(entry.abs_path), key, block) in svc._PCM_LOCKS


def test_pcm_block_coalesces_concurrent_decodes_of_one_block(tmp_path, monkeypatch):
    _compressed(monkeypatch)  # one slot: the follower would be busy without coalescing
    project_path = waveform_project(tmp_path)
    key, _ = _ready(project_path)
    probes: list[Path] = []
    fake_probe = svc.probe_pcm_source

    def counting_probe(p):
        probes.append(p)
        return fake_probe(p)

    monkeypatch.setattr(svc, "probe_pcm_source", counting_probe)
    real = svc.read_pcm_minmax
    started, release = threading.Event(), threading.Event()
    calls: list[int] = []

    def gated(*a, **k):
        calls.append(1)
        started.set()
        assert release.wait(5)
        return real(*a, **k)

    monkeypatch.setattr(svc, "read_pcm_minmax", gated)
    results: dict[str, object] = {}
    leader = threading.Thread(target=_run_pcm, args=(results, "leader", project_path, key))
    leader.start()
    assert started.wait(5)
    follower = threading.Thread(target=_run_pcm, args=(results, "follower", project_path, key))
    follower.start()
    follower.join(0.2)
    assert follower.is_alive()  # waiting on the leader's decode, not a busy error
    release.set()
    leader.join(5)
    follower.join(5)
    assert isinstance(results["leader"], bytes)
    assert results["follower"] == results["leader"]
    assert len(calls) == 1
    assert not _pcm_block_locked(project_path, key, 0)
    assert len(probes) == 1  # the follower waits before probing, then reads the leader's block


def test_pcm_block_follower_decodes_after_a_failed_leader(tmp_path, monkeypatch):
    _compressed(monkeypatch)
    project_path = waveform_project(tmp_path)
    key, _ = _ready(project_path)
    probes: list[Path] = []
    fake_probe = svc.probe_pcm_source

    def counting_probe(p):
        probes.append(p)
        return fake_probe(p)

    monkeypatch.setattr(svc, "probe_pcm_source", counting_probe)
    real = svc.read_pcm_minmax
    started, release = threading.Event(), threading.Event()
    calls: list[int] = []

    def fail_first(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            started.set()
            assert release.wait(5)
            raise RuntimeError("ffmpeg failed")
        return real(*a, **k)

    monkeypatch.setattr(svc, "read_pcm_minmax", fail_first)
    results: dict[str, object] = {}
    leader = threading.Thread(target=_run_pcm, args=(results, "leader", project_path, key))
    leader.start()
    assert started.wait(5)
    follower = threading.Thread(target=_run_pcm, args=(results, "follower", project_path, key))
    follower.start()
    follower.join(0.2)
    assert follower.is_alive()
    release.set()
    leader.join(5)
    follower.join(5)
    assert isinstance(results["leader"], svc.WaveformDecodeError)
    assert isinstance(results["follower"], bytes)
    assert len(calls) == 2
    assert not _pcm_block_locked(project_path, key, 0)
    assert len(probes) == 2  # the follower probes only once it becomes the reader


def test_pcm_block_waiter_gives_up_busy_after_the_wait_bound(tmp_path, monkeypatch):
    _compressed(monkeypatch, slots=2)
    monkeypatch.setattr(svc, "_PCM_WAIT_SEC", 0.05)
    project_path = waveform_project(tmp_path)
    key, _ = _ready(project_path)
    real = svc.read_pcm_minmax
    started, release = threading.Event(), threading.Event()
    calls: list[int] = []

    def gated(*a, **k):
        calls.append(1)
        started.set()
        assert release.wait(5)
        return real(*a, **k)

    monkeypatch.setattr(svc, "read_pcm_minmax", gated)
    results: dict[str, object] = {}
    leader = threading.Thread(target=_run_pcm, args=(results, "leader", project_path, key))
    leader.start()
    assert started.wait(5)
    with pytest.raises(svc.WaveformBusyError) as busy:
        pcm_block(project_path, "track:host", key, 0)
    assert busy.value.retry_after == "1"
    release.set()
    leader.join(5)
    assert isinstance(results["leader"], bytes)
    assert len(calls) == 1  # the waiter that gave up never decoded
    assert not _pcm_block_locked(project_path, key, 0)


def test_pcm_block_unopenable_media_is_decode_error(tmp_path, monkeypatch):
    monkeypatch.setattr(svc, "pcm_block_frames", lambda: 256)
    project_path = waveform_project(tmp_path)
    key, _ = _ready(project_path)

    def boom(_path):
        raise OSError("gone")

    monkeypatch.setattr(svc, "probe_pcm_source", boom)
    with pytest.raises(svc.WaveformDecodeError):
        pcm_block(project_path, "track:host", key, 0)


def test_pcm_block_caches_compressed_blocks(tmp_path, monkeypatch):
    gate = _compressed(monkeypatch)
    project_path = waveform_project(tmp_path)
    key, _ = _ready(project_path, "track:host")
    key_s, _ = _ready(project_path, "source:s_host")  # same underlying file
    calls: list[int] = []
    real = svc.read_pcm_minmax

    def counting(*a, **k):
        calls.append(a[1] if a else k.get("start_frame"))
        return real(*a, **k)

    monkeypatch.setattr(svc, "read_pcm_minmax", counting)
    probes: list[Path] = []
    fake_probe = svc.probe_pcm_source

    def counting_probe(p):
        probes.append(p)
        return fake_probe(p)

    monkeypatch.setattr(svc, "probe_pcm_source", counting_probe)
    a = pcm_block(project_path, "track:host", key, 0)
    b = pcm_block(project_path, "track:host", key, 0)
    c = pcm_block(project_path, "source:s_host", key_s, 0)
    assert a == b == c
    assert len(calls) == 1
    assert len(probes) == 1  # hits never open the media
    pcm_block(project_path, "track:host", key, 1)
    assert len(calls) == 2
    assert len(probes) == 2

    # a cached block never needs a slot
    assert gate.try_enter(svc._PCM_GATE_KEY).allowed
    cached = pcm_block(project_path, "track:host", key, 0)
    assert cached == a
    gate.exit(svc._PCM_GATE_KEY)


def test_pcm_block_cache_is_bounded(tmp_path, monkeypatch):
    _compressed(monkeypatch)
    monkeypatch.setattr(svc, "_PCM", BoundedCache(2))
    project_path = waveform_project(tmp_path)
    key, _ = _ready(project_path)
    calls: list[int] = []
    real = svc.read_pcm_minmax

    def counting(*a, **k):
        calls.append(1)
        return real(*a, **k)

    monkeypatch.setattr(svc, "read_pcm_minmax", counting)
    for block in (0, 1, 2):
        pcm_block(project_path, "track:host", key, block)
    assert len(svc._PCM) == 2
    pcm_block(project_path, "track:host", key, 2)
    assert len(calls) == 3  # no new read: block 2 still cached
    pcm_block(project_path, "track:host", key, 0)
    assert len(calls) == 4  # block 0 was evicted


def test_pcm_block_does_not_cache_wav_or_failed_reads(tmp_path, monkeypatch):
    monkeypatch.setattr(svc, "pcm_block_frames", lambda: 256)
    project_path = waveform_project(tmp_path)
    key, _ = _ready(project_path)
    calls: list[int] = []
    real = svc.read_pcm_minmax

    def counting(*a, **k):
        calls.append(1)
        return real(*a, **k)

    monkeypatch.setattr(svc, "read_pcm_minmax", counting)
    pcm_block(project_path, "track:host", key, 0)
    pcm_block(project_path, "track:host", key, 0)
    assert len(calls) == 2
    assert len(svc._PCM) == 0

    _compressed(monkeypatch)
    real2 = svc.read_pcm_minmax

    def boom(*_a, **_k):
        raise RuntimeError("ffmpeg failed")

    monkeypatch.setattr(svc, "read_pcm_minmax", boom)
    with pytest.raises(svc.WaveformDecodeError):
        pcm_block(project_path, "track:host", key, 2)
    assert len(svc._PCM) == 0
    assert not _pcm_block_locked(project_path, key, 2)

    audio = project_path.parent / "raw" / "host.wav"

    def swapping(*a, **k):
        out = real2(*a, **k)
        st = audio.stat()
        os.utime(audio, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        return out

    monkeypatch.setattr(svc, "read_pcm_minmax", swapping)
    with pytest.raises(StaleWaveformKeyError):
        pcm_block(project_path, "track:host", key, 3)
    assert len(svc._PCM) == 0
    assert not _pcm_block_locked(project_path, key, 3)


def test_media_index_sees_media_that_appears_later(tmp_path):
    project_path = waveform_project(tmp_path)
    assert media_index(project_path).unavailable["track:gone"] == "no-media"
    write_wav(project_path.parent / "raw" / "missing.wav", 640)
    assert "track:gone" in media_index(project_path).refs


def test_media_index_sees_stem_hash_rewritten_in_place(tmp_path):
    project_path = waveform_project(tmp_path)
    stems = project_path.parent / "artifacts" / "tracks"
    write_wav(stems / "host.wav", 640)
    (stems / "host.hash").write_text("old")

    def fresh(_p, tid, **_kw):
        h = stems / f"{tid}.hash"
        return h.read_text() == "new" if h.is_file() else False

    with patch.object(wm, "stem_is_fresh", fresh):
        assert "stem:host" not in media_index(project_path).refs
        st = (stems / "host.hash").stat()
        (stems / "host.hash").write_text("new")
        os.utime(stems / "host.hash", ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        assert "stem:host" in media_index(project_path).refs


def test_media_index_stem_written_during_parse_is_not_kept(tmp_path, monkeypatch):
    project_path = waveform_project(tmp_path)
    stems = project_path.parent / "artifacts" / "tracks"
    real = svc.collect_media_refs

    def racing(project, **_kw):
        write_wav(stems / "host.wav", 640)
        return real(project, **_kw)

    monkeypatch.setattr(svc, "collect_media_refs", racing)
    first = media_index(project_path)
    monkeypatch.setattr(svc, "collect_media_refs", real)
    assert media_index(project_path) is not first


@pytest.mark.parametrize("supplied_index", [False, True])
def test_gc_failure_is_retried_and_does_not_break_status(tmp_path, monkeypatch, supplied_index):
    project_path = waveform_project(tmp_path)
    index = media_index(project_path) if supplied_index else None

    def gone(_p):
        raise FileNotFoundError("x")

    monkeypatch.setattr(svc, "media_index", gone)
    with pytest.raises(FileNotFoundError):
        gc_pyramids(project_path, index)
    assert str(project_path.resolve()) not in svc._GC_DONE
    monkeypatch.undo()
    assert gc_pyramids(project_path) == 0
    assert str(project_path.resolve()) in svc._GC_DONE


def test_status_survives_gc_error(tmp_path, monkeypatch):
    project_path = waveform_project(tmp_path)

    def boom(*_a, **_k):
        raise RuntimeError("x")

    monkeypatch.setattr(svc, "gc_pyramids", boom)
    assert "track:host" in waveform_status(project_path, "raw").media


def test_source_ref_resolves_like_clip_render(tmp_path):
    from podcast_mcp.engines.clip_sources import resolve_clip_audio_path

    project = load_project(waveform_project(tmp_path))
    clip = next(c for c in project.clips if c.source_id == "s_host")
    track = project.track_by_id(clip.track_id)
    entry = wm.collect_media_refs(project, defaults=load_defaults()).refs["source:s_host"]
    assert entry.abs_path == resolve_clip_audio_path(project, track, clip)


def test_track_media_symlinked_outside_workspace_is_skipped(tmp_path):
    project_path = waveform_project(tmp_path)
    outside = write_wav(tmp_path / "outside.wav", 640)
    (project_path.parent / "raw" / "host.wav").unlink()
    (project_path.parent / "raw" / "host.wav").symlink_to(outside)
    index = media_index(project_path)
    assert "track:host" not in index.refs
    assert "track:host" not in index.unavailable


def test_waveform_status_skips_run_defaults_for_when_all_pyramids_ready_pending_or_failed(
    tmp_path, monkeypatch
):
    from podcast_mcp.services import pipeline as pipeline_svc

    project_path = waveform_project(tmp_path)
    # Build pyramids normally first so every ref reaches ready.
    waveform_status(project_path, "raw")
    wait_pyramid_jobs()

    calls: list[Path] = []
    real_defaults = pipeline_svc.run_defaults_for

    def spy_defaults(path):
        calls.append(Path(path))
        return real_defaults(path)

    monkeypatch.setattr(pipeline_svc, "run_defaults_for", spy_defaults)
    ready_status = waveform_status(project_path, "raw")
    assert ready_status.media["track:host"].status == "ready"
    assert calls == []

    # Verify pending and failed states also skip run_defaults_for, while cold scheduling calls it once.
    project2 = waveform_project(tmp_path / "pending_and_failed", frames=64 * 301)
    with patch.object(wm_pyramid, "decode_media", side_effect=RuntimeError("decode boom")):
        _schedule_host(project2)
        wait_pyramid_jobs()

    index2 = media_index(project2)
    release = threading.Event()
    started = threading.Event()

    def block_guest(_path, **_kw):
        started.set()
        release.wait(timeout=5)
        raise RuntimeError("decode boom")

    with patch.object(wm_pyramid, "decode_media", side_effect=block_guest):
        assert wm.schedule_media_ref(
            index2.artifacts_dir,
            "track:guest",
            index2.refs["track:guest"],
            defaults=load_defaults(),
        )
        assert started.wait(timeout=5)
        calls.clear()
        status2 = waveform_status(project2, "raw")
        assert status2.media["track:guest"] == GeneratingWaveformEntry()
        assert status2.media["track:host"] == UnavailableWaveformEntry(reason="decode-failed")
        assert status2.media["source:s_host"] == UnavailableWaveformEntry(reason="decode-failed")
        assert calls == []
        release.set()
        wait_pyramid_jobs()

    # Cold scheduling with multiple missing pyramids calls run_defaults_for once.
    project3 = waveform_project(tmp_path / "cold_schedule", frames=64 * 302)
    media_index(project3)
    with patch.object(wm_pyramid, "decode_media", side_effect=RuntimeError("decode boom")):
        calls.clear()
        waveform_status(project3, "raw")
        assert len(calls) == 1
        wait_pyramid_jobs()


def test_media_index_walks_project_candidates_once_and_matches_refs(tmp_path, monkeypatch):
    project_path = waveform_project(tmp_path)
    project = load_project(project_path)
    expected_watch = wm.media_watch_paths(project)
    expected_refs = wm.collect_media_refs(project, defaults=load_defaults())

    walk_calls = 0
    real_candidates = wm._project_candidates

    def counting_candidates(proj):
        nonlocal walk_calls
        walk_calls += 1
        return real_candidates(proj)

    monkeypatch.setattr(wm, "_project_candidates", counting_candidates)
    index = media_index(project_path)
    assert walk_calls == 1
    assert index.watch_paths == expected_watch
    assert index.refs == expected_refs.refs
    assert index.unavailable == expected_refs.unavailable
