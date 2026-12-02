"""A rerender verifies, then escalates, and never serves a stale or corrupt cached file (#2361 item 5).

Rule under test (verify-then-escalate): a rerender of window W of track T re-renders W atomically
and keeps T's other windows only when the fresh bytes equal the cached ones and no source changed;
otherwise it flushes T's own files (exact-name matching, never another track's).
"""

from __future__ import annotations

import io
import os
import threading
import wave
from pathlib import Path
from unittest.mock import patch

import pytest
from tests.play_patch import patch_play
from tests.test_services_extended import _dialogue_workspace

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.play_audit import track_render_hash
from podcast_mcp.services.document import PlayRequest, PlayService
from podcast_mcp.util.project_state import render_lock_held
from podcast_mcp.util.wav import rendered_wav_is_complete

pytestmark = pytest.mark.unscoped_ok

_W1 = (0.0, 0.5)
_W2 = (0.5, 1.0)
_W3 = (1.0, 1.5)
_H = "0123456789abcdef"
_H2 = "fedcba9876543210"


def _play(ws, window, *, rerender=False, source="processed:host"):
    return PlayService(ws).play(
        PlayRequest(source=source, start_sec=window[0], end_sec=window[1], rerender=rerender),
        dry_run=True,
        publish_audition=False,
    )


def _cache(ws) -> Path:
    return ws.project.artifacts_dir() / "play_cache"


def _edit_hash(ws, track_id="host") -> str:
    return track_render_hash(ws.project, track_id, defaults=load_defaults())


def _seg(ws, track_id, window, hash_=_H) -> Path:
    """The current segment cache name of a window, whatever the name format is."""
    return PlayService(ws)._segment_cache_path(track_id, window[0], window[1], hash_)


def _wav_bytes(frames: int, *, rate=48000, value=0, channels=1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(int(value).to_bytes(2, "little", signed=True) * frames * channels)
    return buf.getvalue()


def _same_shape_wrong_samples(good: Path) -> bytes:
    with wave.open(str(good), "rb") as w:
        return _wav_bytes(
            w.getnframes(), rate=w.getframerate(), value=1234, channels=w.getnchannels()
        )


def _seed(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")


def _damaged(files) -> list[str]:
    """Names of seeded files that are missing or changed."""
    return [f.name for f in files if not f.is_file() or f.read_bytes() != b"x"]


def _other_track_files(ws, tid: str) -> list[Path]:
    """One file per cache family of ``tid`` as the real name builders would write it."""
    svc = PlayService(ws)
    src = ws.project.workspace_path() / "raw" / "host.wav"
    files = [
        _seg(ws, tid, _W1),
        _seg(ws, tid, (5.0, 6.0), _H2),
        svc._cache_path(f"stem_{tid}_{_H}", 0.0, 0.5, src),
        svc._cache_path(f"raw_{tid}", 0.0, 0.5, src),
        svc._cache_path(f"follow_{tid}_{_H}", 0.0, 0.5, src),
    ]
    for f in files:
        _seed(f)
    return files


# --- behavior: a rerender keeps what it can prove fresh -----------------------------------


def test_rerender_bytes_equal_a_cold_render(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    cold = _play(ws, _W1)
    cold_bytes = cold.wav_path.read_bytes()
    warm = _play(ws, _W1, rerender=True)
    assert warm.tier == "segment_render"
    assert warm.wav_path == cold.wav_path
    assert warm.wav_path.read_bytes() == cold_bytes


def test_rerender_of_a_unchanged_window_keeps_the_tracks_other_windows(
    minimal_project, sample_wav
) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    _play(ws, _W1)
    other = _play(ws, _W2).wav_path
    other_bytes, other_ino = other.read_bytes(), other.stat().st_ino
    again = _play(ws, _W1, rerender=True)
    assert again.tier == "segment_render"
    assert other.is_file()
    assert other.read_bytes() == other_bytes
    assert other.stat().st_ino == other_ino
    assert _play(ws, _W2).tier == "segment_cache"


def test_rerender_of_a_window_keeps_its_own_other_hash_neighbour_window(
    minimal_project, sample_wav
) -> None:
    """Exact window names: 0.00-0.50 never matches 0.00-0.51 or 0.00-5.00 of the same track."""
    ws = _dialogue_workspace(minimal_project, sample_wav)
    _play(ws, _W1)
    neighbours = [_seg(ws, "host", (0.0, 0.51)), _seg(ws, "host", (0.0, 5.0))]
    for f in neighbours:
        _seed(f)
    _play(ws, _W1, rerender=True)
    assert all(f.exists() for f in neighbours)


@pytest.mark.parametrize("first_window_cached", [True, False])
def test_rerender_never_touches_another_tracks_files(
    minimal_project, sample_wav, first_window_cached
) -> None:
    """`a` must not touch `ab`, `a_b`, `xa`, `A` in any family, cached-equal or escalating."""
    ws = _dialogue_workspace(minimal_project, sample_wav, track_id="a")
    others = {tid: _other_track_files(ws, tid) for tid in ("ab", "a_b", "xa", "A")}
    others["ab"].append(_cache(ws) / f"compose_raw_a-ab_{_H}.wav")
    _seed(others["ab"][-1])
    (_cache(ws) / f"premix_{_H}.wav").write_bytes(b"x")
    if first_window_cached:
        _play(ws, _W1, source="processed:a")
    _play(ws, _W1, rerender=True, source="processed:a")
    survivors = [f for files in others.values() for f in files]
    assert _damaged(survivors) == []
    assert (_cache(ws) / f"premix_{_H}.wav").exists()


def test_changed_render_output_escalates_to_flush_all_of_the_tracks_own_files(
    minimal_project, sample_wav
) -> None:
    """Fresh bytes that differ from the cached ones: no proof the key is sound, so flush T."""
    ws = _dialogue_workspace(minimal_project, sample_wav, track_id="a")
    from podcast_mcp.services.document import play_stems

    real = play_stems.render_track_segment
    _play(ws, _W1, source="processed:a")
    w2 = _play(ws, _W2, source="processed:a").wav_path
    own = _other_track_files(ws, "a")
    neighbour = _other_track_files(ws, "ab")

    def render_differently(project, tid, start, end, out, defaults):
        real(project, tid, start, end, out, defaults)
        out.write_bytes(_same_shape_wrong_samples(out))

    with patch_play("render_track_segment", side_effect=render_differently):
        _play(ws, _W1, rerender=True, source="processed:a")
    assert not w2.exists()
    # every file of `a` other than the freshly written window is gone ...
    fresh = _seg(ws, "a", _W1, _edit_hash(ws, "a"))
    assert [f for f in own if f.exists() and f != fresh and f.read_bytes() == b"x"] == []
    # ... and `ab` is untouched.
    assert _damaged(neighbour) == []


def test_rerender_of_an_uncached_window_escalates(minimal_project, sample_wav) -> None:
    """No cached copy to compare against means no proof: flush the track's own files."""
    ws = _dialogue_workspace(minimal_project, sample_wav, track_id="a")
    w2 = _play(ws, _W2, source="processed:a").wav_path
    own_raw = [f for f in _other_track_files(ws, "a") if f.name.startswith(("raw_", "stem_"))]
    _play(ws, _W1, rerender=True, source="processed:a")
    assert not w2.exists()
    assert not any(f.exists() for f in own_raw)


def test_window_over_sixty_seconds_flushes_the_whole_track(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    long_window = (0.0, 61.0)
    _play(ws, long_window)
    w2 = _play(ws, _W2).wav_path
    decoy = _other_track_files(ws, "hostx")
    _play(ws, long_window, rerender=True)
    assert not w2.exists()
    assert _damaged(decoy) == []


def test_track_source_honours_rerender(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    first = _play(ws, _W1, source="track:host")
    good = first.wav_path.read_bytes()
    first.wav_path.write_bytes(_same_shape_wrong_samples(first.wav_path))
    warm = _play(ws, _W1, source="track:host")  # no rerender: the cache is served as is
    assert warm.wav_path.read_bytes() != good
    again = _play(ws, _W1, source="track:host", rerender=True)
    assert again.wav_path.read_bytes() == good


def test_a_failed_rerender_deletes_the_windows_file(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    cached = _play(ws, _W1)
    good = cached.wav_path.read_bytes()
    with patch_play("render_track_segment", side_effect=RuntimeError("ffmpeg died")):
        with pytest.raises(RuntimeError):
            _play(ws, _W1, rerender=True)
    assert not cached.wav_path.exists()
    healed = _play(ws, _W1)
    assert healed.tier == "segment_render"
    assert healed.wav_path.read_bytes() == good


def test_the_invalidation_runs_under_the_render_lock_and_names_the_window(
    minimal_project, sample_wav
) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    seen: list[tuple] = []

    def record(self, *args, **kwargs):
        seen.append((render_lock_held(self.project), args, kwargs))

    with (
        patch.object(PlayService, "_invalidate_processed_cache", record),
        patch_play("render_track_segment") as seg,
    ):
        seg.side_effect = lambda _p, _t, _s, _e, out, _d: out.write_bytes(
            Path(sample_wav).read_bytes()
        )
        _play(ws, _W1, rerender=True)
    assert seen
    locked, args, kwargs = seen[0]
    assert locked
    assert args[0] == "host"
    assert "keep" in kwargs


# --- behavior: never serve a bad or old-format file ---------------------------------------


@pytest.mark.parametrize("cut", [1, 2, 10, 34])
def test_truncated_same_hash_file_is_never_served(minimal_project, sample_wav, cut) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    good = _play(ws, _W2)
    good_bytes = good.wav_path.read_bytes()
    good.wav_path.write_bytes(good_bytes[:-cut])
    healed = _play(ws, _W2)
    assert healed.tier == "segment_render"
    assert healed.wav_path.read_bytes() == good_bytes


@pytest.mark.parametrize("keep", [0, 20, 44, 78, 1000])
def test_zero_header_only_or_cut_same_hash_file_is_never_served(
    minimal_project, sample_wav, keep
) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    good = _play(ws, _W2)
    good_bytes = good.wav_path.read_bytes()
    good.wav_path.write_bytes(good_bytes[:keep])
    healed = _play(ws, _W2)
    assert healed.tier == "segment_render"
    assert healed.wav_path.read_bytes() == good_bytes


@pytest.mark.parametrize("seconds", [0.2, 0.499, 0.8, 2.0])
def test_consistent_wrong_length_same_hash_file_is_never_served(
    minimal_project, sample_wav, seconds
) -> None:
    """A whole WAV of the wrong length (what a killed non-atomic writer leaves) is a miss."""
    ws = _dialogue_workspace(minimal_project, sample_wav)
    good = _play(ws, _W2)
    good_bytes = good.wav_path.read_bytes()
    good.wav_path.write_bytes(_wav_bytes(round(seconds * 48000)))
    healed = _play(ws, _W2)
    assert healed.tier == "segment_render"
    assert healed.wav_path.read_bytes() == good_bytes


def test_a_bad_file_of_another_window_is_not_served_after_a_rerender(
    minimal_project, sample_wav
) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    _play(ws, _W1)
    good = _play(ws, _W2)
    good_bytes = good.wav_path.read_bytes()
    good.wav_path.write_bytes(good_bytes[:100])
    _play(ws, _W1, rerender=True)
    healed = _play(ws, _W2)
    assert healed.tier == "segment_render"
    assert healed.wav_path.read_bytes() == good_bytes


def test_a_valid_wrong_file_at_the_old_format_name_is_never_looked_up(
    minimal_project, sample_wav
) -> None:
    """Names written by the pre-change non-atomic writer are retired, not trusted."""
    ws = _dialogue_workspace(minimal_project, sample_wav)
    cold = _play(ws, _W1)
    cold_bytes = cold.wav_path.read_bytes()
    for f in _cache(ws).glob("processed_*"):
        f.unlink()
    if cold.wav_path.exists():
        cold.wav_path.unlink()
    old = _cache(ws) / f"processed_host_0.00_0.50_{_edit_hash(ws)}.wav"
    old.write_bytes(
        _same_shape_wrong_samples(cold.wav_path)
        if cold.wav_path.exists()
        else _wav_bytes(24000, value=1234)
    )
    served = _play(ws, _W1)
    assert served.wav_path.read_bytes() == cold_bytes
    assert served.tier == "segment_render"


def test_windows_ten_milliseconds_apart_do_not_share_a_file(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    a = _play(ws, (0.0, 0.5))
    b = _play(ws, (0.004, 0.504))
    assert b.tier == "segment_render"
    assert a.wav_path != b.wav_path
    b_bytes = b.wav_path.read_bytes()
    for f in _cache(ws).glob("*.wav"):
        f.unlink()
    assert _play(ws, (0.004, 0.504)).wav_path.read_bytes() == b_bytes


# --- behavior: an in-place media rewrite is swept -----------------------------------------


def _rewrite_media_in_place(ws, *, from_sec: float) -> None:
    """Same size, same mtime, different samples from ``from_sec`` on (cp -p over the file)."""
    media = ws.project.workspace_path() / "raw" / "host.wav"
    st = media.stat()
    with wave.open(str(media), "rb") as w:
        rate, nframes = w.getframerate(), w.getnframes()
    head = int(from_sec * rate)
    data = media.read_bytes()
    payload_at = len(data) - nframes * 2
    patched = bytearray(data)
    patched[payload_at + head * 2 :] = (1000).to_bytes(2, "little", signed=True) * (nframes - head)
    assert len(patched) == len(data)
    with media.open("r+b") as fh:
        fh.write(bytes(patched))
    os.utime(media, ns=(st.st_atime_ns, st.st_mtime_ns))


def test_media_overwritten_in_place_sweeps_files_older_than_the_source_ctime(
    minimal_project, sample_wav
) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    _play(ws, _W1)
    stale = _play(ws, _W3)
    stale_bytes = stale.wav_path.read_bytes()
    _rewrite_media_in_place(ws, from_sec=0.9)  # window 1 is unaffected, window 3 is not
    _play(ws, _W1, rerender=True)
    fresh = _play(ws, _W3)
    assert fresh.tier == "segment_render"
    assert fresh.wav_path.read_bytes() != stale_bytes
    for f in _cache(ws).glob("*.wav"):
        f.unlink()
    assert _play(ws, _W3).wav_path.read_bytes() == fresh.wav_path.read_bytes()


def test_media_overwritten_in_place_refreshes_the_raw_extract_on_rerender(
    minimal_project, sample_wav
) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    stale = _play(ws, _W3, source="track:host")
    stale_bytes = stale.wav_path.read_bytes()
    _rewrite_media_in_place(ws, from_sec=0.9)
    _play(ws, _W1, rerender=True)
    again = _play(ws, _W3, source="track:host", rerender=True)
    assert again.wav_path.read_bytes() != stale_bytes


# --- behavior: id matching ----------------------------------------------------------------


def test_long_track_id_stem_extracts_are_swept_on_escalation(minimal_project, sample_wav) -> None:
    tid = "t" * 34
    ws = _dialogue_workspace(minimal_project, sample_wav, track_id=tid)
    own = _other_track_files(ws, tid)
    near = _other_track_files(ws, "u" + tid[1:])
    _play(ws, _W1, rerender=True, source=f"processed:{tid}")
    assert not any(f.exists() for f in own)
    assert _damaged(near) == []


def test_upper_case_track_id_extracts_are_swept_on_escalation(minimal_project, sample_wav) -> None:
    tid = "Host2"
    ws = _dialogue_workspace(minimal_project, sample_wav, track_id=tid)
    own = _other_track_files(ws, tid)
    near = _other_track_files(ws, "host2x")
    _play(ws, _W1, rerender=True, source=f"processed:{tid}")
    assert not any(f.exists() for f in own)
    assert _damaged(near) == []


def test_a_underscore_b_and_a_are_matched_exactly(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav, track_id="a_b")
    a_files = _other_track_files(ws, "a")
    a_b_files = _other_track_files(ws, "a_b")
    _play(ws, _W1, rerender=True, source="processed:a_b")
    assert _damaged(a_files) == []
    assert not any(f.exists() for f in a_b_files)


# --- behavior: atomic writes and concurrent readers ---------------------------------------


def test_a_crashed_segment_render_leaves_nothing_to_serve(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)

    def half_then_die(_p, _t, _s, _e, out, _d):
        out.write_bytes(sample_wav.read_bytes()[:1000])
        raise RuntimeError("killed mid-write")

    with patch_play("render_track_segment", side_effect=half_then_die):
        with pytest.raises(RuntimeError):
            _play(ws, _W1)
    assert not list(_cache(ws).glob("processed_*"))
    assert not list(_cache(ws).glob("seg_*"))
    assert not list(_cache(ws).glob("*.partial.wav"))
    ok = _play(ws, _W1)
    assert ok.tier == "segment_render"
    assert rendered_wav_is_complete(ok.wav_path)


def test_a_live_writers_temp_is_never_a_hit(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    good = _play(ws, _W1)
    good_path, good_bytes = good.wav_path, good.wav_path.read_bytes()
    temp = good_path.with_name(good_path.stem + ".4242." + "a" * 32 + ".partial.wav")
    temp.write_bytes(good_bytes[:100])
    good_path.unlink()
    again = _play(ws, _W1)
    assert again.tier == "segment_render"
    assert again.wav_path.read_bytes() == good_bytes
    assert temp.exists()


def test_readers_during_a_rerender_never_see_bad_bytes_or_a_missing_file(
    minimal_project, sample_wav
) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    good_bytes = _play(ws, _W1).wav_path.read_bytes()
    done = threading.Event()
    problems: list[str] = []
    served = [0]

    def reader() -> None:
        while not done.is_set():
            try:
                path = _play(ws, _W1).wav_path
                data = path.read_bytes()
            except Exception as exc:
                problems.append(f"{type(exc).__name__}: {exc}")
                continue
            served[0] += 1
            if data != good_bytes:
                problems.append(f"{len(data)} bytes")

    threads = [threading.Thread(target=reader) for _ in range(3)]
    for t in threads:
        t.start()
    try:
        for _ in range(12):
            _play(ws, _W1, rerender=True)
    finally:
        done.set()
        for t in threads:
            t.join(timeout=60)
    assert served[0] > 0
    assert problems == []


# --- guards: pass on develop, pin that valid files are never rejected ---------------------


@pytest.mark.parametrize(
    "window",
    [(0.0, 0.5), (0.001, 0.504), (0.123, 1.877), (1.5, 2.5), (3.0, 4.0), (1.99, 2.0), (0.0, 7.3)],
)
def test_a_real_render_is_served_from_the_cache_on_the_next_play(
    minimal_project, sample_wav, window
) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    first = _play(ws, window)
    assert first.tier == "segment_render"
    second = _play(ws, window)
    assert second.tier == "segment_cache"
    assert second.wav_path == first.wav_path


@pytest.mark.parametrize(
    "window", [(0.0, 0.5), (0.001, 0.504), (0.123, 1.877), (1.5, 2.5), (3.0, 4.0)]
)
def test_window_file_ok_accepts_every_real_render(minimal_project, sample_wav, window) -> None:
    from podcast_mcp.services.document.play_stems import _window_file_ok

    ws = _dialogue_workspace(minimal_project, sample_wav)
    path = _play(ws, window).wav_path
    assert _window_file_ok(path, window[0], window[1])


def test_window_file_ok_rejects_bad_files(minimal_project, sample_wav, tmp_path) -> None:
    from podcast_mcp.services.document.play_stems import _window_file_ok

    ws = _dialogue_workspace(minimal_project, sample_wav)
    good = _play(ws, _W1).wav_path
    data = good.read_bytes()
    bad = tmp_path / "bad.wav"
    for blob in (
        b"",
        data[:44],
        data[:78],
        data[:-1],
        data[:-34],
        _wav_bytes(9600),
        _wav_bytes(48000),
    ):
        bad.write_bytes(blob)
        assert not _window_file_ok(bad, 0.0, 0.5)
    assert not _window_file_ok(tmp_path / "missing.wav", 0.0, 0.5)
    link = tmp_path / "link.wav"
    link.symlink_to(good)
    assert not _window_file_ok(link, 0.0, 0.5)
    assert _window_file_ok(good, 0.0, 0.5)


def test_rerender_of_a_window_of_an_unrelated_track_id_substring_keeps_it(
    minimal_project, sample_wav
) -> None:
    """Develop's `*host*` glob took hostile's files too; the exact parse must not."""
    ws = _dialogue_workspace(minimal_project, sample_wav)
    hostile = _other_track_files(ws, "hostile")
    _play(ws, _W1, rerender=True)
    assert _damaged(hostile) == []


# --- behavior: the frame bound is pinned at its edge --------------------------------------


@pytest.mark.parametrize(("rate", "slack"), [(48000, 1), (44100, 1), (192000, 25)])
def test_window_file_ok_bound_is_exact_at_the_slack_edge(rate, slack, tmp_path) -> None:
    from podcast_mcp.engines.audio import delay_frames
    from podcast_mcp.services.document.play_stems import _slack_frames, _window_file_ok

    assert _slack_frames(rate) == slack
    expected = delay_frames(0.5, rate) - delay_frames(0.0, rate)
    path = tmp_path / "w.wav"
    for off, ok in (
        (0, True),
        (slack, True),
        (-slack, True),
        (slack + 1, False),
        (-slack - 1, False),
    ):
        path.write_bytes(_wav_bytes(expected + off, rate=rate))
        assert _window_file_ok(path, 0.0, 0.5) is ok, (rate, off)
