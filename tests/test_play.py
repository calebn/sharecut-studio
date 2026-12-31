from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from play_patch import patch_play
from podcast_mcp.cli.main import app
from podcast_mcp.engines.timemap import (
    TimelineMapError,
    timeline_range_to_source,
    timeline_to_source,
)
from podcast_mcp.models import (
    Clip,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.document import PlayRequest, PlayService
from podcast_mcp.services.document.play_cache import _PlayCache
from podcast_mcp.util.coded_error import GENERIC_GUEST_MESSAGE, CodedFileNotFoundError
from podcast_mcp.util.time_parse import parse_time_sec

runner = CliRunner()


def _pin_cache_last_used(monkeypatch, ages_sec: dict[Path, float]) -> None:
    """Pin play-cache last-use ages so eviction order is deterministic (#735).

    Real ``st_atime`` is unreliable here: an external reader (Spotlight,
    backup/sync agents) can reset a fresh WAV's atime between ``os.utime`` and
    the eviction scan. Unpinned paths keep the real lookup, including its
    ``FileNotFoundError`` for deleted files.
    """
    import time

    import podcast_mcp.services.document.play_cache as play_module

    real = play_module._cache_last_used
    now = time.time()
    pinned = {path.resolve(): now - age for path, age in ages_sec.items()}

    def pinned_last_used(path: Path) -> float:
        accessed = real(path)
        return pinned.get(path.resolve(), accessed)

    monkeypatch.setattr(play_module, "_cache_last_used", pinned_last_used)


def test_parse_time_sec_formats() -> None:
    assert parse_time_sec("12.5") == 12.5
    assert parse_time_sec("1:30") == 90.0
    assert parse_time_sec("0:01:05") == 65.0
    assert parse_time_sec("-3") == -3.0
    assert parse_time_sec("75:00") == 4500.0


@pytest.mark.parametrize(
    "typed", ["not-a-time", "1:-30", "0:60", "1:nan", "0:01,5", "1:75:00", "1::2", ""]
)
def test_parse_time_sec_invalid(typed: str) -> None:
    with pytest.raises(ValueError, match="invalid time"):
        parse_time_sec(typed)


def test_follow_transcript_cli_help_describes_conservative_audio_behavior() -> None:
    result = runner.invoke(app, ["play", "--help"], env={"COLUMNS": "160"})
    help_text = " ".join(result.output.split())
    assert result.exit_code == 0
    assert "retain uncertain and untranscribed audio" in help_text
    assert "only when that speaker has attributed" not in help_text


def test_play_cache_eviction_keeps_recent_and_skips_other_files(
    minimal_project, tmp_workspace, monkeypatch
) -> None:
    import podcast_mcp.services.document.play_cache as play_module

    ws = ProjectWorkspace.open(minimal_project)
    service = PlayService(ws)
    cache = ws.project.artifacts_dir() / "play_cache"
    cache.mkdir(parents=True)
    old = cache / "compose_old.wav"
    stale = cache / "pending_suggested_old.wav"
    recent = cache / "ab_concat_recent.wav"
    foreign = cache / "notes.txt"
    for path in (old, stale, recent, foreign):
        path.write_bytes(b"x")
    _pin_cache_last_used(monkeypatch, {old: 7200, stale: 8 * 86400})
    monkeypatch.setattr(play_module, "_PLAY_CACHE_MAX_FILES", 1)
    service._play_cache_dir()
    assert not old.exists()
    assert not stale.exists()
    assert recent.exists()
    assert foreign.exists()


def test_play_cache_burst_has_hard_file_cap(minimal_project, monkeypatch) -> None:
    import podcast_mcp.services.document.play_cache as play_module

    service = PlayService(ProjectWorkspace.open(minimal_project))
    cache = service.project.artifacts_dir() / "play_cache"
    cache.mkdir(parents=True)
    paths = [cache / f"compose_{index}.wav" for index in range(5)]
    for path in paths:
        path.write_bytes(b"x")
    _pin_cache_last_used(monkeypatch, dict.fromkeys(paths, 7200))
    monkeypatch.setattr(play_module, "_PLAY_CACHE_MAX_FILES", 3)
    monkeypatch.setattr(play_module, "_PLAY_CACHE_HARD_MAX_FILES", 3)
    service._play_cache_dir()
    assert len(list(cache.glob("*.wav"))) == 3


def test_play_cache_retains_current_ab_inputs(minimal_project, monkeypatch) -> None:
    import podcast_mcp.services.document.play_cache as play_module

    service = PlayService(ProjectWorkspace.open(minimal_project))
    cache = service.project.artifacts_dir() / "play_cache"
    cache.mkdir(parents=True)
    first = cache / "ab_first.wav"
    second = cache / "ab_second.wav"
    extra = cache / "compose_extra.wav"
    another = cache / "compose_another.wav"
    for path in (first, second, extra, another):
        path.write_bytes(b"x")
    _pin_cache_last_used(monkeypatch, {extra: 7200, another: 7200})
    monkeypatch.setattr(play_module, "_PLAY_CACHE_HARD_MAX_FILES", 1)
    service._ab_concat_path(first, second, 0.4)
    assert first.exists() and second.exists()
    assert sum(path.exists() for path in (extra, another)) == 1


def test_play_cache_recent_outputs_survive_hard_file_pressure(minimal_project, monkeypatch) -> None:
    import podcast_mcp.services.document.play_cache as play_module

    service = PlayService(ProjectWorkspace.open(minimal_project))
    cache = service.project.artifacts_dir() / "play_cache"
    cache.mkdir(parents=True)
    paths = [cache / f"compose_{index}.wav" for index in range(5)]
    for path in paths:
        path.write_bytes(b"x")
    monkeypatch.setattr(play_module, "_PLAY_CACHE_HARD_MAX_FILES", 1)
    service._play_cache_dir()
    assert all(path.exists() for path in paths)


def test_play_serves_cached_wav_and_refreshes_its_retention(
    minimal_project, sample_wav, monkeypatch
) -> None:
    import time

    import podcast_mcp.services.document.play_cache as play_module

    service = PlayService(ProjectWorkspace.open(minimal_project))
    premix = service.project.artifacts_dir() / "premix.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(sample_wav.read_bytes())
    cached = service._cache_path("premix", 0, 0.5, premix)
    cached.write_bytes(sample_wav.read_bytes())
    old_time = time.time() - 7200
    os.utime(cached, (old_time, old_time))
    monkeypatch.setattr(play_module, "_PLAY_CACHE_HARD_MAX_FILES", 0)

    result = service.play(
        PlayRequest(source="premix", start_sec=0, end_sec=0.5),
        dry_run=True,
        publish_audition=False,
    )
    assert result.wav_path == cached
    assert cached.stat().st_atime > old_time
    assert cached.stat().st_mtime == pytest.approx(old_time, abs=1)
    service._play_cache_dir()
    assert cached.is_file()


def test_play_cache_eviction_waits_for_concurrent_serve(minimal_project, monkeypatch) -> None:
    import threading
    import time

    import podcast_mcp.services.document.play_cache as play_module

    service = PlayService(ProjectWorkspace.open(minimal_project))
    cache = service.project.artifacts_dir() / "play_cache"
    cache.mkdir(parents=True)
    selected = cache / "selected.wav"
    selected.write_bytes(b"x")
    old_time = time.time() - 7200
    os.utime(selected, (old_time, old_time))
    monkeypatch.setattr(play_module, "_PLAY_CACHE_HARD_MAX_FILES", 0)
    touched = threading.Event()
    release = threading.Event()
    original_utime = os.utime

    def slow_touch(path, *args, **kwargs):
        if path == selected and "ns" in kwargs:
            touched.set()
            assert release.wait(timeout=5)
        original_utime(path, *args, **kwargs)

    monkeypatch.setattr(play_module.os, "utime", slow_touch)
    serve = threading.Thread(target=service._mark_play_cache_used, args=(selected,))
    evict = threading.Thread(target=service._play_cache_dir)
    try:
        serve.start()
        assert touched.wait(timeout=5)
        evict.start()
        release.set()
    finally:
        release.set()
        if serve.ident is not None:
            serve.join(timeout=5)
        if evict.ident is not None:
            evict.join(timeout=5)
    assert not serve.is_alive() and not evict.is_alive()
    assert selected.is_file()


def test_timeline_to_source_with_clip(minimal_project, sample_wav, tmp_workspace) -> None:
    proj = load_project(minimal_project)
    raw = tmp_workspace / "raw"
    raw.mkdir(exist_ok=True)
    dest = raw / "host.wav"
    dest.write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        )
    ]
    proj.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=10.0,
            source_end=50.0,
            timeline_start=0.0,
        )
    ]
    save_project(proj, minimal_project)
    proj = load_project(minimal_project)
    path, src_t = timeline_to_source(proj, "host", 5.0)
    assert path.name == "host.wav"
    assert src_t == 15.0


def test_play_service_dry_run(minimal_project, sample_wav, tmp_workspace) -> None:
    proj = load_project(minimal_project)
    raw = tmp_workspace / "raw"
    raw.mkdir(exist_ok=True)
    dest = raw / "host.wav"
    dest.write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        )
    ]
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    mock_extract = MagicMock(side_effect=lambda _src, out, *_a: out.touch() or out)
    with patch_play("FFmpegEngine") as eng_cls:
        eng_cls.return_value.extract_segment = mock_extract
        result = PlayService(ws).play(
            PlayRequest(source="track:host", start_sec=0.0, end_sec=1.0),
            dry_run=True,
        )
    assert result.wav_path.suffix == ".wav"
    mock_extract.assert_called_once()
    from podcast_mcp.services.session_sync.service import read_session_state

    state = read_session_state(ws.project)
    assert state is not None
    # dry_run play → browser transport; real play would leave is_playing False
    assert state["is_playing"] is True
    assert state["region"] == {"start_sec": 0.0, "end_sec": 1.0}
    assert state["source"] == "track:host"
    assert state["track_id"] == "host"
    assert state["last_command_id"]
    assert state["origin"] == "agent"


def test_the_answer_says_when_a_saved_mute_keeps_studio_silent(
    minimal_project, sample_wav, tmp_workspace
) -> None:
    from podcast_mcp.mcp.tools.play import play_audio_tool

    proj = load_project(minimal_project)
    (tmp_workspace / "raw").mkdir(exist_ok=True)
    (tmp_workspace / "raw" / "host.wav").write_bytes(sample_wav.read_bytes())
    media = MediaAsset(path="raw/host.wav")
    host = Track(id="host", label="Ann", role=TrackRole.DIALOGUE, media=media)

    def answer(*, muted: bool, dry_run: bool = True) -> dict:
        proj.tracks = [host.model_copy(update={"muted": muted})]
        save_project(proj, minimal_project)
        with patch_play("FFmpegEngine") as eng_cls, patch_play("run"):
            eng_cls.return_value.extract_segment = lambda _src, out, *_a: out.touch() or out
            return json.loads(
                play_audio_tool(str(minimal_project), "track:host", 0.0, 1.0, dry_run=dry_run)
            )

    assert "note" not in answer(muted=False)
    assert "Ann is muted in the mix, so Studio plays no sound" in answer(muted=True)["note"]
    assert "note" not in answer(muted=True, dry_run=False)


def test_play_publish_audition_can_skip(minimal_project, sample_wav, tmp_workspace) -> None:
    proj = load_project(minimal_project)
    raw = tmp_workspace / "raw"
    raw.mkdir(exist_ok=True)
    dest = raw / "host.wav"
    dest.write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        )
    ]
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    with patch_play("FFmpegEngine") as eng_cls:
        eng_cls.return_value.extract_segment = MagicMock(
            side_effect=lambda _src, out, *_a: out.touch() or out
        )
        PlayService(ws).play(
            PlayRequest(source="track:host", start_sec=0.0, end_sec=1.0),
            dry_run=True,
            publish_audition=False,
        )
    from podcast_mcp.services.session_sync.service import read_session_state

    assert read_session_state(ws.project) is None


def test_play_cli_dry_run(minimal_project, sample_wav, tmp_workspace) -> None:
    proj = load_project(minimal_project)
    raw = tmp_workspace / "raw"
    raw.mkdir(exist_ok=True)
    dest = raw / "host.wav"
    dest.write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        )
    ]
    save_project(proj, minimal_project)
    with patch_play("FFmpegEngine") as eng_cls:
        eng_cls.return_value.extract_segment = MagicMock(
            side_effect=lambda _src, out, *_a: out.touch() or out
        )
        result = runner.invoke(
            app,
            [
                "play",
                "--project",
                str(minimal_project),
                "--source",
                "track:host",
                "--start",
                "0",
                "--end",
                "1",
                "--dry-run",
            ],
        )
    assert result.exit_code == 0
    assert "wav" in result.stdout


def test_resolve_transport_path_premix_stem_raw(minimal_project, sample_wav, tmp_workspace) -> None:
    proj = load_project(minimal_project)
    raw = tmp_workspace / "raw"
    raw.mkdir(exist_ok=True)
    dest = raw / "host.wav"
    dest.write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        )
    ]
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    premix = ws.project.artifacts_dir() / "premix.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(b"RIFF")
    stem = ws.project.artifacts_dir() / "tracks" / "host.wav"
    stem.parent.mkdir(parents=True, exist_ok=True)
    stem.write_bytes(b"RIFF")

    svc = PlayService(ws)
    tp = svc.resolve_transport_path("premix")
    assert tp.tier == "premix"
    assert tp.path == premix.resolve()
    assert tp.source == "premix"

    ts = svc.resolve_transport_path("stem", track_id="host")
    assert ts.tier == "stem"
    assert ts.source == "processed:host"
    assert ts.path == stem.resolve()

    tr = svc.resolve_transport_path("raw", track_id="host")
    assert tr.tier == "raw"
    assert tr.source == "track:host"
    assert tr.path == dest.resolve()

    premix.unlink()
    with pytest.raises(FileNotFoundError, match=r"premix\.wav not found") as missing_premix:
        svc.resolve_transport_path("premix")
    assert isinstance(missing_premix.value, CodedFileNotFoundError)
    assert str(missing_premix.value) == "premix.wav not found; run render-preview or pipeline first"
    assert missing_premix.value.code == "no_mix"
    assert missing_premix.value.guest_message() == (
        "No mix is available yet. Ask the host to refresh it."
    )

    stem.unlink()
    with pytest.raises(
        FileNotFoundError, match="processed stem missing for 'host'"
    ) as missing_stem:
        svc.resolve_transport_path("stem", track_id="host")
    assert isinstance(missing_stem.value, CodedFileNotFoundError)
    assert str(missing_stem.value) == (
        "processed stem missing for 'host'; run assemble_timeline or pass build_stem=True"
    )
    assert missing_stem.value.code == "file_not_found"
    assert missing_stem.value.guest_message() == GENERIC_GUEST_MESSAGE

    with pytest.raises(ValueError, match="unknown transport"):
        svc.resolve_transport_path("nope")


def test_play_processed_segment_render(minimal_project, sample_wav, tmp_workspace) -> None:
    proj = load_project(minimal_project)
    raw = tmp_workspace / "raw"
    raw.mkdir(exist_ok=True)
    dest = raw / "host.wav"
    dest.write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        )
    ]
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    with patch_play(
        "render_track_segment",
        side_effect=lambda _p, _t, _s, _e, out, _d: out.write_bytes(sample_wav.read_bytes()),
    ) as seg:
        result = PlayService(ws).play(
            PlayRequest(source="processed:host", start_sec=0.0, end_sec=1.0),
            dry_run=True,
        )
    seg.assert_called_once()
    assert result.tier in ("segment_render", "segment_cache")


def test_processed_segment_cache_hit_renews_lease_without_eviction_scan(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
) -> None:
    import podcast_mcp.services.document.play_cache as play_module

    project = load_project(minimal_project)
    raw = tmp_workspace / "raw"
    raw.mkdir(exist_ok=True)
    (raw / "host.wav").write_bytes(sample_wav.read_bytes())
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        )
    ]
    save_project(project, minimal_project)
    service = PlayService(ProjectWorkspace.open(minimal_project))
    request = PlayRequest(source="processed:host", start_sec=0.0, end_sec=1.0)
    first = service.play(request, dry_run=True, publish_audition=False)
    assert first.tier == "segment_render"
    wav = first.wav_path
    expected_audio = wav.read_bytes()
    assert _wav_duration_sec(wav) == pytest.approx(1.0)
    saved_mtime = wav.stat().st_mtime_ns
    os.utime(wav, ns=(1_000_000_000, saved_mtime))
    expired = wav.parent / "processed_expired.wav"
    expired.write_bytes(b"expired")
    _pin_cache_last_used(monkeypatch, {expired: 8 * 86400})

    with patch.object(
        play_module, "_cache_last_used", wraps=play_module._cache_last_used
    ) as last_used:
        reused = service.play(request, dry_run=True, publish_audition=False)
        assert reused.tier == "segment_cache"
        assert reused.wav_path == wav
        last_used.assert_not_called()

    assert wav.stat().st_atime_ns > 1_000_000_000
    assert wav.stat().st_mtime_ns == saved_mtime
    assert wav.read_bytes() == expected_audio
    assert expired.exists()
    miss = PlayRequest(source="processed:host", start_sec=0.0, end_sec=0.5)
    assert service.play(miss, dry_run=True, publish_audition=False).tier == "segment_render"
    assert not expired.exists()
    assert wav.exists()

    expired.write_bytes(b"expired")
    forced = PlayRequest(source="processed:host", start_sec=0.0, end_sec=1.0, rerender=True)
    assert service.play(forced, dry_run=True, publish_audition=False).tier == "segment_render"
    assert not expired.exists()
    assert wav.read_bytes() == expected_audio


def _wav_duration_sec(path: Path) -> float:
    import wave

    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def test_play_ab_wavs_concat_includes_gap(minimal_project, sample_wav, tmp_workspace) -> None:
    proj = load_project(minimal_project)
    raw = tmp_workspace / "raw"
    raw.mkdir(exist_ok=True)
    dest = raw / "host.wav"
    dest.write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        )
    ]
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    svc = PlayService(ws)
    a = svc.play(
        PlayRequest(source="track:host", start_sec=0.0, end_sec=0.4),
        dry_run=True,
        publish_audition=False,
    ).wav_path
    b = svc.play(
        PlayRequest(source="track:host", start_sec=0.4, end_sec=0.8),
        dry_run=True,
        publish_audition=False,
    ).wav_path
    gap = 0.25
    result = svc.play_ab_wavs(a, b, gap_sec=gap, dry_run=True)
    assert result.tier == "ab_concat"
    assert result.wav_path.is_file()
    dur = _wav_duration_sec(result.wav_path)
    expected = _wav_duration_sec(a) + gap + _wav_duration_sec(b)
    assert abs(dur - expected) < 0.05


def test_play_ab_wavs_zero_gap(minimal_project, sample_wav, tmp_workspace) -> None:
    proj = load_project(minimal_project)
    raw = tmp_workspace / "raw"
    raw.mkdir(exist_ok=True)
    dest = raw / "host.wav"
    dest.write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        )
    ]
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    svc = PlayService(ws)
    a = svc.play(
        PlayRequest(source="track:host", start_sec=0.0, end_sec=0.3),
        dry_run=True,
        publish_audition=False,
    ).wav_path
    b = svc.play(
        PlayRequest(source="track:host", start_sec=0.3, end_sec=0.6),
        dry_run=True,
        publish_audition=False,
    ).wav_path
    result = svc.play_ab_wavs(a, b, gap_sec=0.0, dry_run=True)
    assert result.wav_path.is_file()
    dur = _wav_duration_sec(result.wav_path)
    expected = _wav_duration_sec(a) + _wav_duration_sec(b)
    assert abs(dur - expected) < 0.05


def test_play_history_ab_copies_then_concats(minimal_project, sample_wav, tmp_workspace) -> None:
    from podcast_mcp.services.document import HistoryService

    proj = load_project(minimal_project)
    raw = tmp_workspace / "raw"
    raw.mkdir(exist_ok=True)
    dest = raw / "host.wav"
    dest.write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        )
    ]
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    hist = HistoryService(ws)
    # Ensure at least two snapshots to A/B between.
    ws.record_snapshot("probe/ab-a", force=True)
    before = hist.status().cursor
    # Nudge project label so a second snapshot is distinct.
    ws.project.name = "episode-b"
    ws.save()
    ws.record_snapshot("probe/ab-b", force=True)
    after = hist.status().cursor
    assert after != before

    play_calls: list[int] = []
    real_play = PlayService.play

    def tracking_play(self, req, **kwargs):  # type: ignore[no-untyped-def]
        play_calls.append(hist.status().cursor)
        return real_play(self, req, **kwargs)

    with patch.object(PlayService, "play", tracking_play):
        result = PlayService(ws).play_history_ab(
            before,
            after,
            PlayRequest(source="track:host", start_sec=0.0, end_sec=0.5),
            gap_sec=0.2,
            dry_run=True,
        )
    assert result.tier == "ab_concat"
    assert result.wav_path.is_file()
    assert play_calls[:2] == [before, after]
    assert hist.status().cursor == after


def test_play_ab_wavs_missing_files(minimal_project, sample_wav, tmp_workspace) -> None:
    proj = load_project(minimal_project)
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    svc = PlayService(ws)
    with pytest.raises(FileNotFoundError) as missing_a:
        svc.play_ab_wavs(tmp_workspace / "missing_a.wav", sample_wav, dry_run=True)
    assert str(missing_a.value) == "A wav not found: missing_a.wav"
    with pytest.raises(FileNotFoundError) as missing_b:
        svc.play_ab_wavs(sample_wav, tmp_workspace / "missing_b.wav", dry_run=True)
    assert str(missing_b.value) == "B wav not found: missing_b.wav"


def test_missing_raw_media_is_named_by_its_track_not_its_path(
    minimal_project, tmp_workspace
) -> None:
    proj = load_project(minimal_project)
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/absent.wav"),
        )
    ]
    save_project(proj, minimal_project)
    svc = PlayService(ProjectWorkspace.open(minimal_project))

    with pytest.raises(FileNotFoundError) as missing:
        svc.resolve_transport_path("raw", track_id="host")

    assert str(missing.value) == "raw media for track host not found"


def test_play_history_ab_rejects_same_index(minimal_project, sample_wav, tmp_workspace) -> None:
    proj = load_project(minimal_project)
    raw = tmp_workspace / "raw"
    raw.mkdir(exist_ok=True)
    dest = raw / "host.wav"
    dest.write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        )
    ]
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    with pytest.raises(ValueError, match="must differ"):
        PlayService(ws).play_history_ab(
            0,
            0,
            PlayRequest(source="track:host", start_sec=0.0, end_sec=0.5),
            dry_run=True,
        )


def test_play_ab_wavs_reuses_cache_and_plays(minimal_project, sample_wav, tmp_workspace) -> None:
    proj = load_project(minimal_project)
    raw = tmp_workspace / "raw"
    raw.mkdir(exist_ok=True)
    dest = raw / "host.wav"
    dest.write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        )
    ]
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    svc = PlayService(ws)
    a = svc.play(
        PlayRequest(source="track:host", start_sec=0.0, end_sec=0.2),
        dry_run=True,
        publish_audition=False,
    ).wav_path
    b = svc.play(
        PlayRequest(source="track:host", start_sec=0.2, end_sec=0.4),
        dry_run=True,
        publish_audition=False,
    ).wav_path
    first = svc.play_ab_wavs(a, b, gap_sec=0.1, dry_run=True)
    with patch.object(PlayService, "_write_ab_concat") as write_concat:
        second = svc.play_ab_wavs(a, b, gap_sec=0.1, dry_run=True)
        write_concat.assert_not_called()
    assert first.wav_path == second.wav_path
    with patch_play("run") as run_mock:
        run_mock.return_value = MagicMock(returncode=0)
        played = svc.play_ab_wavs(
            a,
            b,
            gap_sec=0.1,
            dry_run=False,
            player="true",
            publish_audition=True,
            start_sec=1.0,
            end_sec=2.0,
        )
    assert played.player_cmd == ["true", str(first.wav_path)]
    run_mock.assert_called()


def test_zero_gap_ab_concat_joins_without_reading_wav_header(tmp_path: Path) -> None:
    wav_a = tmp_path / "a.wav"
    wav_b = tmp_path / "b.wav"
    out = tmp_path / "out.wav"
    wav_a.write_bytes(b"not a riff file")
    wav_b.write_bytes(b"not a riff file")
    cache = object.__new__(_PlayCache)
    with (
        patch("podcast_mcp.services.document.play_cache.FFmpegEngine") as engine_cls,
        patch("podcast_mcp.services.document.play_cache.open_wav") as open_wav_mock,
    ):
        result = cache._write_ab_concat(wav_a, wav_b, out, gap_sec=0.0)
    open_wav_mock.assert_not_called()
    engine_cls.return_value.join_audio_parts.assert_called_once_with([wav_a, wav_b], out)
    engine_cls.return_value.concat_with_gap.assert_not_called()
    assert result is engine_cls.return_value.join_audio_parts.return_value


def test_play_ab_cli_dry_run(minimal_project, sample_wav, tmp_workspace) -> None:
    proj = load_project(minimal_project)
    raw = tmp_workspace / "raw"
    raw.mkdir(exist_ok=True)
    dest = raw / "host.wav"
    dest.write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        )
    ]
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    ws.record_snapshot("ab-cli-a", force=True)
    from podcast_mcp.services.document import HistoryService

    before = HistoryService(ws).status().cursor
    ws.project.name = "renamed"
    ws.save()
    ws.record_snapshot("ab-cli-b", force=True)
    after = HistoryService(ws).status().cursor

    result = runner.invoke(
        app,
        [
            "play",
            "ab",
            "--project",
            str(minimal_project),
            "--before-index",
            str(before),
            "--after-index",
            str(after),
            "--source",
            "track:host",
            "--start",
            "0",
            "--end",
            "0.5",
            "--gap",
            "0.1",
            "--dry-run",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "ab_concat" in result.output or '"tier"' in result.output


def test_play_pending_preview_suggested_shorter_than_current(
    minimal_project, sample_wav, tmp_workspace
) -> None:
    from podcast_mcp.models import Clip, EditDecision, EditDecisionType, Track, TrackRole

    proj = load_project(minimal_project)
    raw = tmp_workspace / "raw"
    raw.mkdir(exist_ok=True)
    dest = raw / "host.wav"
    dest.write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        )
    ]
    proj.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        )
    ]
    proj.edit_decisions.append(
        EditDecision(
            id="cut1",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=0.8,
            end=1.2,
            applied=False,
            review_required=True,
            scope="session",
        )
    )
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    premix = ws.project.artifacts_dir() / "premix.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(sample_wav.read_bytes())

    svc = PlayService(ws)
    with pytest.raises(ValueError, match="mode must be"):
        svc.play_pending_preview("cut1", mode="nope", dry_run=True)
    suggested = svc.play_pending_preview("cut1", mode="suggested", pad_sec=0.3, dry_run=True)
    assert svc.pending_preview_cached_wav("cut1", mode="current") is None
    current = svc.play_pending_preview("cut1", mode="current", pad_sec=0.3, dry_run=True)
    assert _wav_duration_sec(suggested.wav_path) < _wav_duration_sec(current.wav_path)
    assert suggested.tier == "pending_suggested"

    assert svc.pending_preview_cached_wav("cut1", pad_sec=0.3) == suggested.wav_path
    ws.project.edit_decisions[0].crossfade_ms = 40
    assert svc.pending_preview_cached_wav("cut1", pad_sec=0.3) is None

    cli = runner.invoke(
        app,
        [
            "play",
            "pending-preview",
            "--project",
            str(minimal_project),
            "--edit-id",
            "cut1",
            "--mode",
            "current",
            "--padding",
            "0.3",
            "--dry-run",
        ],
    )
    assert cli.exit_code == 0, cli.output
    assert "pending_current" in cli.output

    split = EditDecision(
        id="split1",
        track_id="host",
        type=EditDecisionType.SPLIT,
        start=1.0,
        end=1.0,
        applied=False,
        timebase="timeline",
    )
    ws.project.edit_decisions.append(split)
    save_project(ws.project, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    with pytest.raises(ValueError, match="split"):
        PlayService(ws).play_pending_preview("split1", mode="suggested", dry_run=True)


def test_play_compose_mixes_two_raw_tracks(minimal_project, sample_wav, tmp_workspace) -> None:
    from podcast_mcp.engines.ffmpeg import FFmpegEngine

    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")

    proj = load_project(minimal_project)
    raw = tmp_workspace / "raw"
    raw.mkdir(exist_ok=True)
    for tid in ("host", "guest"):
        dest = raw / f"{tid}.wav"
        dest.write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=2.0),
        ),
    ]
    proj.clips = [
        Clip(
            id="c_host",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        ),
        Clip(
            id="c_guest",
            track_id="guest",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        ),
    ]
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    result = PlayService(ws).play_compose(
        ["host", "guest"],
        0.0,
        1.0,
        tier="raw",
        dry_run=True,
        publish_audition=False,
    )
    assert result.tier == "compose"
    assert result.wav_path.is_file()
    assert "host,guest" in result.source_label

    with pytest.raises(ValueError, match="unknown track_ids"):
        PlayService(ws).play_compose(["nope"], 0.0, 1.0, dry_run=True)
    with pytest.raises(ValueError, match="track_ids"):
        PlayService(ws).play_compose([], 0.0, 1.0, dry_run=True)
    with pytest.raises(ValueError, match="tier"):
        PlayService(ws).play_compose(["host"], 0.0, 1.0, tier="fx", dry_run=True)


def test_play_compose_cli_dry_run(minimal_project, sample_wav, tmp_workspace) -> None:
    from podcast_mcp.engines.ffmpeg import FFmpegEngine

    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")

    proj = load_project(minimal_project)
    raw = tmp_workspace / "raw"
    raw.mkdir(exist_ok=True)
    dest = raw / "host.wav"
    dest.write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        )
    ]
    proj.clips = [
        Clip(
            id="c_host",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        )
    ]
    save_project(proj, minimal_project)
    cli = runner.invoke(
        app,
        [
            "play",
            "compose",
            "--project",
            str(minimal_project),
            "--track-ids",
            "host",
            "--start",
            "0",
            "--end",
            "1",
            "--tier",
            "raw",
            "--dry-run",
        ],
    )
    assert cli.exit_code == 0, cli.output
    assert "compose" in cli.output


def test_play_compose_adds_unbaked_gain_and_writes_atomic(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
) -> None:
    from podcast_mcp.engines.ffmpeg import FFmpegEngine

    proj = load_project(minimal_project)
    raw = tmp_workspace / "raw"
    raw.mkdir(exist_ok=True)
    dest = raw / "host.wav"
    dest.write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
            gain_db=6.0,
        )
    ]
    proj.clips = [
        Clip(
            id="c_host",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        )
    ]
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    wav = tmp_workspace / "seg.wav"
    wav.write_bytes(sample_wav.read_bytes())

    # Stems don't bake the staging gain; segment renders do (#386).
    tier = {"value": "stem"}

    def fake_resolve(self, source, start, end, *, rerender=False):
        return wav, tier["value"], start, end, False

    mix_dests: list[str] = []
    gains: list[float] = []
    ceilings: list[float | None] = []

    def fake_mix(self, segments, dest, *, peak_ceiling_db=None):
        ceilings.append(peak_ceiling_db)
        mix_dests.append(dest.name)
        gains.extend(g for _, g in segments)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(sample_wav.read_bytes())
        return dest

    monkeypatch.setattr(PlayService, "_resolve_audio", fake_resolve)
    monkeypatch.setattr(FFmpegEngine, "mix_tracks", fake_mix)
    result = PlayService(ws).play_compose(
        ["host"], 0.0, 1.0, tier="processed", dry_run=True, publish_audition=False
    )
    assert gains == [6.0]
    assert ceilings[0] == -1.0
    assert mix_dests and "partial" in mix_dests[0]
    assert "partial" not in result.wav_path.name
    assert result.wav_path.is_file()
    assert result.wav_path.name.startswith("compose_")

    gains.clear()
    tier["value"] = "segment_render"
    PlayService(ws).play_compose(
        ["host"], 0.0, 1.0, tier="processed", dry_run=True, publish_audition=False, rerender=True
    )
    assert gains == [0.0]

    gains.clear()
    mix_dests.clear()
    tier["value"] = "raw"
    PlayService(ws).play_compose(
        ["host"], 0.0, 1.0, tier="raw", dry_run=True, publish_audition=False, rerender=True
    )
    assert gains == [6.0]


def test_raw_audition_follows_a_moved_clip_source(minimal_project, tmp_workspace) -> None:
    """A clip whose source moves plays its new audio for the same timeline window (#4878)."""
    import random
    import wave

    raw = tmp_workspace / "raw" / "host.wav"
    rng = random.Random(4878)
    with wave.open(str(raw), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16_000)
        handle.writeframes(bytes(rng.randrange(256) for _ in range(2 * 16_000 * 4)))
    proj = load_project(minimal_project)
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=4, sample_rate=16_000, channels=1),
        )
    ]
    proj.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=2.0, timeline_start=0.0)
    ]
    save_project(proj, minimal_project)

    def played() -> bytes:
        ws = ProjectWorkspace.open(minimal_project)
        result = PlayService(ws).play(
            PlayRequest(source="track:host", start_sec=0.0, end_sec=1.0), dry_run=True
        )
        return result.wav_path.read_bytes()

    before = played()
    proj = load_project(minimal_project)
    proj.clips[0].source_start, proj.clips[0].source_end = 2.0, 4.0
    save_project(proj, minimal_project)

    assert played() != before


def _noise_wav(path: Path, seed: int, seconds: float) -> None:
    import random
    import wave

    rng = random.Random(seed)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16_000)
        handle.writeframes(bytes(rng.randrange(256) for _ in range(int(2 * 16_000 * seconds))))


def _host_with_a_take(minimal_project, tmp_workspace) -> Path:
    """Host plays raw/host.wav 0-2 s, then a clip of raw/take.wav (its 1-3 s) at 2-4 s."""
    _noise_wav(tmp_workspace / "raw" / "host.wav", 1, 4)
    _noise_wav(tmp_workspace / "raw" / "take.wav", 2, 4)
    proj = load_project(minimal_project)
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=4, sample_rate=16_000, channels=1),
        )
    ]
    proj.sources = [
        SourceRecording(id="take", path="raw/take.wav", duration_sec=4, sample_rate=16_000)
    ]
    proj.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=2.0, timeline_start=0.0),
        Clip(
            id="c2",
            track_id="host",
            source_id="take",
            source_start=1.0,
            source_end=3.0,
            timeline_start=2.0,
        ),
    ]
    save_project(proj, minimal_project)
    return tmp_workspace / "raw"


def test_a_clip_from_another_recording_maps_into_that_recording(
    minimal_project, tmp_workspace
) -> None:
    """Raw audition reads the recording a clip plays, as the render does (#4886)."""
    raw = _host_with_a_take(minimal_project, tmp_workspace)
    proj = load_project(minimal_project)
    path, offset = timeline_to_source(proj, "host", 2.5)
    assert path.resolve() == (raw / "take.wav").resolve()
    assert offset == pytest.approx(1.5)
    path, start, end = timeline_range_to_source(proj, "host", 2.0, 3.0)
    assert path.resolve() == (raw / "take.wav").resolve()
    assert (start, end) == pytest.approx((1.0, 2.0))
    # A window ending on the host clip's last second stays in the host recording.
    path, start, end = timeline_range_to_source(proj, "host", 0.0, 2.0)
    assert path.resolve() == (raw / "host.wav").resolve()
    assert (start, end) == pytest.approx((0.0, 2.0))


def test_a_window_reads_only_the_recording_it_starts_in(minimal_project, tmp_workspace) -> None:
    """A window never plays one recording's audio where another recording renders."""
    raw = _host_with_a_take(minimal_project, tmp_workspace)
    proj = load_project(minimal_project)
    host, take = (raw / "host.wav").resolve(), (raw / "take.wav").resolve()
    # Starting in the host clip, it stops where the take starts.
    path, start, end = timeline_range_to_source(proj, "host", 1.5, 2.5)
    assert (path.resolve(), start, end) == (host, pytest.approx(1.5), pytest.approx(2.0))
    # Starting in the take, it stops at the take's end, also past the end of the timeline
    # (a padded play near the end of the episode).
    path, start, end = timeline_range_to_source(proj, "host", 3.0, 5.0)
    assert (path.resolve(), start, end) == (take, pytest.approx(2.0), pytest.approx(3.0))
    # A host clip after the take does not let the window run through the take.
    proj.clips.append(
        Clip(id="c3", track_id="host", source_start=2.0, source_end=4.0, timeline_start=4.0)
    )
    path, start, end = timeline_range_to_source(proj, "host", 1.0, 5.0)
    assert (path.resolve(), start, end) == (host, pytest.approx(1.0), pytest.approx(2.0))


def test_a_window_across_a_gap_stops_at_the_last_host_audio(minimal_project, tmp_workspace) -> None:
    """With silence between the host clip and a take, the window stops where host audio ends."""
    raw = _host_with_a_take(minimal_project, tmp_workspace)
    proj = load_project(minimal_project)
    proj.clips[0].source_end = 1.5  # host 0-1.5 s, then nothing until the take at 2 s
    path, start, end = timeline_range_to_source(proj, "host", 0.5, 3.0)
    assert path.resolve() == (raw / "host.wav").resolve()
    assert (start, end) == pytest.approx((0.5, 1.5))
    with pytest.raises(TimelineMapError):
        timeline_range_to_source(proj, "host", 1.7, 3.0)


def test_a_bad_clip_elsewhere_does_not_stop_mapping(minimal_project, tmp_workspace) -> None:
    """A clip whose recording is missing breaks only a mapping that reaches it."""
    raw = _host_with_a_take(minimal_project, tmp_workspace)
    proj = load_project(minimal_project)
    proj.clips.append(
        Clip(
            id="c9",
            track_id="host",
            source_id="gone",
            source_start=0.0,
            source_end=1.0,
            timeline_start=8.0,
        )
    )
    path, start, end = timeline_range_to_source(proj, "host", 0.5, 1.5)
    assert path.resolve() == (raw / "host.wav").resolve()
    assert (start, end) == pytest.approx((0.5, 1.5))
    path, offset = timeline_to_source(proj, "host", 2.5)
    assert path.resolve() == (raw / "take.wav").resolve()
    assert offset == pytest.approx(1.5)
    # A bad clip right after a window that ends inside the take never gets read.
    proj.clips[-1].timeline_start = 4.0
    path, start, end = timeline_range_to_source(proj, "host", 2.5, 3.0)
    assert path.resolve() == (raw / "take.wav").resolve()
    assert (start, end) == pytest.approx((1.5, 2.0))


def test_a_window_in_host_audio_placed_on_another_lane_stops_before_the_take(
    minimal_project, tmp_workspace
) -> None:
    """Host audio a guest-lane clip places still stops where the take begins, in host time."""
    raw = _host_with_a_take(minimal_project, tmp_workspace)
    _noise_wav(raw / "guest.wav", 3, 4)
    proj = load_project(minimal_project)
    proj.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=4, sample_rate=16_000, channels=1),
        )
    )
    proj.sources.append(
        SourceRecording(id="hostsrc", path="raw/host.wav", duration_sec=4, sample_rate=16_000)
    )
    proj.clips = [
        Clip(
            id="d",
            track_id="guest",
            source_id="hostsrc",
            source_start=1.0,
            source_end=3.0,
            timeline_start=0.0,
        ),
        proj.clips[1],
    ]
    path, start, end = timeline_range_to_source(proj, "host", 1.0, 3.0)
    assert path.resolve() == (raw / "host.wav").resolve()
    assert (start, end) == pytest.approx((2.0, 3.0), abs=1e-6)


def test_an_empty_window_is_refused(minimal_project, tmp_workspace) -> None:
    _host_with_a_take(minimal_project, tmp_workspace)
    with pytest.raises(TimelineMapError):
        timeline_range_to_source(load_project(minimal_project), "host", 2.0, 2.0)


def test_a_window_to_a_clip_end_that_is_not_exact_stays_in_the_clip(
    minimal_project, tmp_workspace
) -> None:
    raw = _host_with_a_take(minimal_project, tmp_workspace)
    proj = load_project(minimal_project)
    take_clip = proj.clips[1]
    take_clip.source_start, take_clip.source_end = 1.1, 3.3  # its end is 4.199999...
    path, start, end = timeline_range_to_source(proj, "host", 2.0, 4.2)
    assert path.resolve() == (raw / "take.wav").resolve()
    assert (start, end) == pytest.approx((1.1, 3.3))


def test_raw_audition_extracts_from_the_clip_recording(minimal_project, tmp_workspace) -> None:
    raw = _host_with_a_take(minimal_project, tmp_workspace)
    ws = ProjectWorkspace.open(minimal_project)
    extract = MagicMock(side_effect=lambda _src, out, *_a: out.touch() or out)
    with patch_play("FFmpegEngine") as eng_cls:
        eng_cls.return_value.extract_segment = extract
        PlayService(ws).play(
            PlayRequest(source="track:host", start_sec=2.0, end_sec=3.0),
            dry_run=True,
            publish_audition=False,
        )
    src, _out, start, end = extract.call_args.args
    assert Path(src).resolve() == (raw / "take.wav").resolve()
    assert (start, end) == pytest.approx((1.0, 2.0))


def test_a_failed_raw_extract_leaves_no_cache_hit(minimal_project, tmp_workspace) -> None:
    """A partial extract is never served as a finished file on the next play (#4886)."""
    _host_with_a_take(minimal_project, tmp_workspace)
    ws = ProjectWorkspace.open(minimal_project)
    request = PlayRequest(source="track:host", start_sec=0.0, end_sec=1.0)

    def dies_midway(_src, out, *_a):
        out.write_bytes(b"RIFF")
        raise RuntimeError("ffmpeg killed")

    with patch_play("FFmpegEngine") as eng_cls:
        eng_cls.return_value.extract_segment = MagicMock(side_effect=dies_midway)
        with pytest.raises(RuntimeError, match="ffmpeg killed"):
            PlayService(ws).play(request, dry_run=True, publish_audition=False)
    extract = MagicMock(side_effect=lambda _src, out, *_a: out.write_bytes(b"whole") or out)
    with patch_play("FFmpegEngine") as eng_cls:
        eng_cls.return_value.extract_segment = extract
        result = PlayService(ws).play(request, dry_run=True, publish_audition=False)
    extract.assert_called_once()
    assert result.wav_path.read_bytes() == b"whole"
    assert not list(result.wav_path.parent.glob("*.partial*"))
