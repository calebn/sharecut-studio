from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import ANY, MagicMock, patch

import pytest
from filelock import Timeout

import join_quality_fixtures
from play_patch import patch_play
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.inaudible_cuts import OptimizedCutRange
from podcast_mcp.edits.strip_silence import (
    DEFAULT_STRIP_MIN_DURATION_SEC,
    DEFAULT_STRIP_OVER_VOICE_FLOOR_DB,
)
from podcast_mcp.edits.transcript_search import TranscriptMatch
from podcast_mcp.engines.mastering import MasterTarget
from podcast_mcp.engines.play_audit import (
    master_fingerprint,
    mastered_hash_path,
    mastered_path,
    mix_gains,
    premix_path,
    write_mastered_hash,
    write_premix_hash,
)
from podcast_mcp.models import (
    Clip,
    CombinedTranscript,
    CombinedUtterance,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.document import (
    AnalysisService,
    EditService,
    PlayRequest,
    PlayService,
    StripSilenceResult,
    TimelineService,
    TranscriptService,
)
from podcast_mcp.util.host_platform import LINUX, MACOS, using
from podcast_mcp.util.project_state import RenderBusyError, render_lock, render_lock_held


def _dialogue_workspace(
    project_path: Path,
    sample_wav: Path,
    *,
    track_id: str = "host",
    utterance_text: str = "hello podcast world",
) -> ProjectWorkspace:
    proj = load_project(project_path)
    raw = proj.workspace_path() / "raw"
    raw.mkdir(exist_ok=True)
    dest = raw / f"{track_id}.wav"
    dest.write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id=track_id,
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path=f"raw/{track_id}.wav", duration_sec=2.0),
        )
    ]
    proj.clips = [
        Clip(
            id="full",
            track_id=track_id,
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        )
    ]
    proj.transcripts = [
        Transcript(
            track_id=track_id,
            words=[
                TranscriptWord(text="hello", start=0.0, end=0.4, confidence=0.9),
                TranscriptWord(text="podcast", start=0.5, end=1.0, confidence=0.9),
                TranscriptWord(text="world", start=1.1, end=1.6, confidence=0.9),
            ],
        )
    ]
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id=track_id,
                speaker="Host",
                start=0.0,
                end=1.6,
                text=utterance_text,
            )
        ]
    )
    save_project(proj, project_path)
    return ProjectWorkspace.open(project_path)


# --- PlayService ---


def test_play_resolve_search_processed(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    svc = PlayService(ws)
    seg_out = ws.project.artifacts_dir() / "seg.wav"
    with patch_play(
        "render_track_segment",
        return_value=seg_out,
    ):
        seg_out.touch()
        result = svc.play(
            PlayRequest(
                source="processed:host",
                start_sec=0.0,
                end_sec=1.0,
                query="podcast",
            ),
            dry_run=True,
        )
    assert result.source_label == "processed:host"
    assert result.start_sec == pytest.approx(0.0)
    assert result.end_sec == pytest.approx(2.6)


def test_play_search_raw_uses_track_source(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    svc = PlayService(ws)
    mock_extract = MagicMock(side_effect=lambda _src, out, *_a: out.touch() or out)
    with patch_play("FFmpegEngine") as eng_cls:
        eng_cls.return_value.extract_segment = mock_extract
        result = svc.play(
            PlayRequest(
                source="processed:host",
                start_sec=0.0,
                end_sec=1.0,
                query="podcast",
                raw=True,
            ),
            dry_run=True,
        )
    assert result.source_label == "track:host"
    assert result.tier == "raw"


def test_play_search_premix_source(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    premix = ws.project.artifacts_dir() / "premix.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(sample_wav.read_bytes())
    mock_extract = MagicMock(side_effect=lambda _src, out, *_a: out.touch() or out)
    with patch_play("FFmpegEngine") as eng_cls:
        eng_cls.return_value.extract_segment = mock_extract
        result = PlayService(ws).play(
            PlayRequest(
                source="premix",
                start_sec=0.0,
                end_sec=1.0,
                query="world",
                padding_sec=0.2,
            ),
            dry_run=True,
        )
    assert result.source_label == "premix"
    assert result.tier == "premix"


def test_play_search_no_match_raises(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    with pytest.raises(ValueError, match="no transcript match"):
        PlayService(ws).play(
            PlayRequest(source="processed:host", start_sec=0.0, end_sec=1.0, query="zzz"),
            dry_run=True,
        )


def test_play_search_bad_index_raises(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    with pytest.raises(ValueError, match="match index"):
        PlayService(ws).play(
            PlayRequest(
                source="processed:host",
                start_sec=0.0,
                end_sec=1.0,
                query="hello",
                match_index=5,
            ),
            dry_run=True,
        )


def test_play_invalid_time_range_raises(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    with pytest.raises(ValueError, match="end must be after start"):
        PlayService(ws).play(
            PlayRequest(source="track:host", start_sec=2.0, end_sec=1.0),
            dry_run=True,
        )


def test_play_premix_rerender(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    premix = ws.project.artifacts_dir() / "premix.wav"
    mock_extract = MagicMock(side_effect=lambda _src, out, *_a, **_kw: out.touch() or out)
    with (
        patch_play("rerender_preview") as rerender,
        patch_play("FFmpegEngine") as eng_cls,
    ):
        rerender.side_effect = lambda _p, **_k: premix.write_bytes(sample_wav.read_bytes())
        eng_cls.return_value.extract_segment = mock_extract
        result = PlayService(ws).play(
            PlayRequest(source="premix", start_sec=0.0, end_sec=0.5, rerender=True),
            dry_run=True,
        )
    rerender.assert_called_once()
    assert result.tier == "premix"


def test_play_export_source(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    export_dir = ws.project.export_dir()
    export_dir.mkdir(parents=True, exist_ok=True)
    (export_dir / "master.wav").write_bytes(sample_wav.read_bytes())
    mock_extract = MagicMock(side_effect=lambda _src, out, *_a: out.touch() or out)
    with patch_play("FFmpegEngine") as eng_cls:
        eng_cls.return_value.extract_segment = mock_extract
        result = PlayService(ws).play(
            PlayRequest(source="export", start_sec=0.0, end_sec=0.5),
            dry_run=True,
        )
    assert result.tier == "export"


def test_play_compare_dry_run(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    premix = ws.project.artifacts_dir() / "premix.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(sample_wav.read_bytes())
    seg_out = ws.project.artifacts_dir() / "seg.wav"
    mock_extract = MagicMock(side_effect=lambda _src, out, *_a: out.touch() or out)
    with (
        patch_play(
            "render_track_segment",
            return_value=seg_out,
        ),
        patch_play("FFmpegEngine") as eng_cls,
    ):
        seg_out.touch()
        eng_cls.return_value.extract_segment = mock_extract
        result = PlayService(ws).play(
            PlayRequest(
                source="premix",
                start_sec=0.0,
                end_sec=0.5,
                compare=True,
            ),
            dry_run=True,
        )
    assert result.tier == "compare"
    assert result.compare_segments
    sources = {s["source"] for s in result.compare_segments}
    assert "track:host" in sources
    assert "premix" in sources


def test_play_compare_requires_dialogue(minimal_project) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    with pytest.raises(ValueError, match="compare requires dialogue"):
        PlayService(ws).play(
            PlayRequest(source="premix", start_sec=0.0, end_sec=1.0, compare=True),
            dry_run=True,
        )


def test_play_follow_transcript_track(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    seg_out = ws.project.artifacts_dir() / "seg.wav"
    ws.project.artifacts_dir() / "gated.wav"
    with (
        patch.object(
            PlayService, "_follow_transcript_audio", return_value=(seg_out, "stem", 0.0, 1.0)
        ),
        patch(
            "podcast_mcp.engines.ffmpeg.FFmpegEngine.mix_tracks",
            side_effect=lambda _segments, out, **_kwargs: out.touch() or None,
        ),
        patch_play(
            "word_intervals",
            return_value=[(0.0, 0.4), (0.5, 1.0)],
        ),
    ):
        seg_out.touch()
        result = PlayService(ws).play(
            PlayRequest(
                source="processed:host",
                start_sec=0.0,
                end_sec=1.0,
                follow_transcript=True,
            ),
            dry_run=True,
        )
    assert result.tier == "transcript_gated"
    assert "follow-transcript:processed:host" in result.source_label


def test_follow_transcript_single_track_caps_positive_output_gain(
    minimal_project, sample_wav, tmp_path: Path
) -> None:
    import wave

    import numpy as np

    ws = _dialogue_workspace(minimal_project, sample_wav)
    ws.project.track_by_id("host").fader_db = 12.0
    segment = tmp_path / "loud_segment.wav"
    sample_rate = 48_000
    times = np.arange(sample_rate, dtype=np.float32) / sample_rate
    signal = np.round(0.8 * np.sin(2 * np.pi * 440 * times) * 32767).astype("<i2")
    with wave.open(str(segment), "wb") as audio_file:
        audio_file.setnchannels(1)
        audio_file.setsampwidth(2)
        audio_file.setframerate(sample_rate)
        audio_file.writeframes(signal.tobytes())

    with patch.object(
        PlayService,
        "_follow_transcript_audio",
        return_value=(segment, "segment_render", 0.0, 1.0),
    ):
        result = PlayService(ws).play(
            PlayRequest(
                source="processed:host",
                start_sec=0.0,
                end_sec=1.0,
                follow_transcript=True,
            ),
            dry_run=True,
            publish_audition=False,
        )

    with wave.open(str(result.wav_path), "rb") as rendered:
        output = np.frombuffer(rendered.readframes(rendered.getnframes()), dtype="<i2")
    peak = float(np.max(np.abs(output))) / 32768
    assert 0.85 <= peak <= 0.90


def test_follow_transcript_playback_uses_selected_clip_recordings(
    minimal_project, sample_wav
) -> None:
    import wave

    import numpy as np

    from podcast_mcp.models import SourceRecording

    ws = _dialogue_workspace(minimal_project, sample_wav)
    raw = ws.project.workspace_path() / "raw"

    def write_constant(path: Path, amplitude: float) -> None:
        samples = np.full(4 * 48_000, amplitude, dtype=np.float32)
        pcm16 = np.round(samples * 32767).astype("<i2")
        with wave.open(str(path), "wb") as audio_file:
            audio_file.setnchannels(1)
            audio_file.setsampwidth(2)
            audio_file.setframerate(48_000)
            audio_file.writeframes(pcm16.tobytes())

    write_constant(raw / "primary.wav", 0.05)
    write_constant(raw / "source-a.wav", 0.25)
    write_constant(raw / "source-b.wav", 0.5)
    ws.project.track_by_id("host").media = MediaAsset(path="raw/primary.wav", duration_sec=4.0)
    ws.project.sources.extend(
        [
            SourceRecording(id="a", path="raw/source-a.wav", speaker="Host"),
            SourceRecording(id="b", path="raw/source-b.wav", speaker="Host"),
        ]
    )
    ws.project.clips = [
        Clip(
            id="a",
            track_id="host",
            source_start=0.0,
            source_end=0.5,
            timeline_start=1.0,
            source_id="a",
        ),
        Clip(
            id="b",
            track_id="host",
            source_start=0.0,
            source_end=0.5,
            timeline_start=2.25,
            source_id="b",
        ),
    ]
    service = PlayService(ws)

    with patch(
        "podcast_mcp.engines.transcript_gated_play.apply_track_transcript_gate",
        side_effect=lambda _project, _track_id, path, **_kwargs: path,
    ):
        result = service.play(
            PlayRequest(
                source="processed:host",
                start_sec=1.0,
                end_sec=3.0,
                follow_transcript=True,
            ),
            dry_run=True,
            publish_audition=False,
        )

    with wave.open(str(result.wav_path), "rb") as rendered:
        audio = np.frombuffer(rendered.readframes(rendered.getnframes()), dtype="<i2")
    assert float(np.abs(audio[:12_000]).mean()) / 32768 == pytest.approx(0.25, abs=0.01)
    assert float(np.abs(audio[36_000:48_000]).mean()) / 32768 == pytest.approx(0.0, abs=0.002)
    assert float(np.abs(audio[60_000:72_000]).mean()) / 32768 == pytest.approx(0.5, abs=0.01)


def test_follow_transcript_mix_cache_tracks_peak_ceiling(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    service = PlayService(ws)
    service._defaults = {"mix": {"premix_peak_ceiling_db": -1.0}}
    segment = ws.project.artifacts_dir() / "segment.wav"
    segment.parent.mkdir(parents=True, exist_ok=True)
    segment.write_bytes(sample_wav.read_bytes())
    ceilings: list[float] = []

    def render_mix(_segments, output: Path, *, peak_ceiling_db: float | None = None) -> Path:
        ceilings.append(float(peak_ceiling_db))
        output.write_bytes(sample_wav.read_bytes())
        return output

    with (
        patch.object(
            PlayService,
            "_follow_transcript_audio",
            return_value=(segment, "segment_render", 0.0, 1.0),
        ),
        patch(
            "podcast_mcp.engines.ffmpeg.FFmpegEngine.mix_tracks",
            side_effect=render_mix,
        ),
        patch_play("dialogue_tracks_for_play", return_value=["host"]),
        patch_play("word_intervals", return_value=[]),
    ):
        first = service._play_follow_transcript_mix(0.0, 1.0, False, dry_run=True, player=None)
        service._defaults["mix"]["premix_peak_ceiling_db"] = -6.0
        second = service._play_follow_transcript_mix(0.0, 1.0, False, dry_run=True, player=None)

    assert first.wav_path != second.wav_path
    assert ceilings == [-1.0, -6.0]


def test_play_follow_transcript_mix(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    seg_out = ws.project.artifacts_dir() / "seg.wav"
    with (
        patch.object(
            PlayService, "_follow_transcript_audio", return_value=(seg_out, "stem", 0.0, 1.0)
        ),
        patch(
            "podcast_mcp.engines.ffmpeg.FFmpegEngine.mix_tracks",
            side_effect=lambda _segs, out, **_kw: out.touch() or None,
        ),
        patch_play(
            "word_intervals",
            return_value=[(0.0, 0.4)],
        ),
        patch_play(
            "dialogue_tracks_for_play",
            return_value=["host"],
        ),
    ):
        seg_out.touch()
        result = PlayService(ws).play(
            PlayRequest(
                source="premix",
                start_sec=0.0,
                end_sec=1.0,
                follow_transcript=True,
            ),
            dry_run=True,
        )
    assert result.tier == "transcript_gated_mix"
    assert result.source_label == "follow-transcript:mix"


def test_play_ensure_stem(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    with (
        patch("podcast_mcp.engines.ffmpeg.FFmpegEngine") as eng_cls,
        patch_play("schedule_stem_waveforms") as waveforms,
    ):
        eng_cls.return_value.render_dialogue_track = MagicMock(
            side_effect=lambda _p, _t, out, _d: out.write_bytes(b"RIFF") or out
        )
        stem = PlayService(ws).ensure_stem("host")
    assert stem.suffix == ".wav"
    eng_cls.return_value.render_dialogue_track.assert_called_once()
    assert waveforms.call_args.args[1] == ["host"]


def test_play_player_command_override(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    svc = PlayService(ws)
    cmd = svc._player_command("mplayer", Path("/tmp/x.wav"))
    assert cmd == ["mplayer", "/tmp/x.wav"]


def test_play_runs_player_when_not_dry_run(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    mock_extract = MagicMock(side_effect=lambda _src, out, *_a: out.touch() or out)
    with (
        patch_play("FFmpegEngine") as eng_cls,
        patch_play("run") as run_player,
    ):
        eng_cls.return_value.extract_segment = mock_extract
        PlayService(ws).play(
            PlayRequest(source="track:host", start_sec=0.0, end_sec=0.5),
            dry_run=False,
            player="afplay",
        )
    run_player.assert_called_once()


def test_play_raw_rewrites_processed_source(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    mock_extract = MagicMock(side_effect=lambda _src, out, *_a: out.touch() or out)
    with patch_play("FFmpegEngine") as eng_cls:
        eng_cls.return_value.extract_segment = mock_extract
        result = PlayService(ws).play(
            PlayRequest(
                source="processed:host",
                start_sec=0.0,
                end_sec=0.5,
                raw=True,
            ),
            dry_run=True,
        )
    assert result.source_label == "track:host"
    assert result.tier == "raw"


def test_play_unknown_source_raises(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    with pytest.raises(ValueError, match="unknown source"):
        PlayService(ws).play(
            PlayRequest(source="bogus", start_sec=0.0, end_sec=0.5),
            dry_run=True,
        )


def test_play_timeline_map_error(minimal_project, sample_wav) -> None:
    from podcast_mcp.engines.timemap import TimelineMapError

    ws = _dialogue_workspace(minimal_project, sample_wav)
    with (
        patch_play(
            "timeline_range_to_source",
            side_effect=TimelineMapError("bad range"),
        ),
        pytest.raises(ValueError, match="bad range"),
    ):
        PlayService(ws).play(
            PlayRequest(source="track:host", start_sec=0.0, end_sec=0.5),
            dry_run=True,
        )


def test_play_premix_missing_raises(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    with patch_play("rerender_preview"):
        with pytest.raises(FileNotFoundError, match=r"premix\.wav not found"):
            PlayService(ws).play(
                PlayRequest(source="premix", start_sec=0.0, end_sec=0.5, rerender=True),
                dry_run=True,
            )


def test_play_export_missing_raises(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    with pytest.raises(FileNotFoundError, match="no WAV files"):
        PlayService(ws).play(
            PlayRequest(source="export", start_sec=0.0, end_sec=0.5),
            dry_run=True,
        )


def test_play_processed_stem_fresh_path(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    stem = ws.project.artifacts_dir() / "tracks" / "host.wav"
    stem.parent.mkdir(parents=True, exist_ok=True)
    stem.write_bytes(sample_wav.read_bytes())
    from podcast_mcp.engines.play_audit import write_stem_hash

    write_stem_hash(ws.project, "host", defaults=load_defaults())

    def _extract(_src, out, *_a):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(sample_wav.read_bytes())
        return out

    mock_extract = MagicMock(side_effect=_extract)
    with (
        patch_play("FFmpegEngine") as eng_cls,
        patch_play(
            "snapshot_project",
            side_effect=AssertionError("warm path copied the project"),
        ),
    ):
        eng_cls.return_value.extract_segment = mock_extract
        result = PlayService(ws).play(
            PlayRequest(source="processed:host", start_sec=0.0, end_sec=0.5),
            dry_run=True,
        )
    assert result.tier == "stem"
    mock_extract.assert_called_once()


def test_play_silent_stem_extract_falls_back_to_segment(minimal_project, sample_wav) -> None:
    """All-zero stem slices must not be played; fall back to segment render."""
    ws = _dialogue_workspace(minimal_project, sample_wav)
    stem = ws.project.artifacts_dir() / "tracks" / "host.wav"
    stem.parent.mkdir(parents=True, exist_ok=True)
    stem.write_bytes(sample_wav.read_bytes())
    from podcast_mcp.engines.play_audit import write_stem_hash

    write_stem_hash(ws.project, "host", defaults=load_defaults())

    def _silent_extract(_src, out, *_a):
        import wave

        out.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(out), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(48000)
            w.writeframes(b"\x00\x00" * 24000)  # 0.5s silence
        return out

    with (
        patch_play("FFmpegEngine") as eng_cls,
        patch_play("render_track_segment") as seg,
    ):
        eng_cls.return_value.extract_segment = MagicMock(side_effect=_silent_extract)

        def _seg(_project, _tid, _start, _end, cache, _defaults):
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(sample_wav.read_bytes())
            return cache

        seg.side_effect = _seg
        result = PlayService(ws).play(
            PlayRequest(source="processed:host", start_sec=0.0, end_sec=0.5),
            dry_run=True,
        )
    assert result.tier == "segment_render"
    seg.assert_called_once()


def test_play_stem_cache_invalidates_on_stem_mtime(minimal_project, sample_wav) -> None:
    import os

    ws = _dialogue_workspace(minimal_project, sample_wav)
    stem = ws.project.artifacts_dir() / "tracks" / "host.wav"
    stem.parent.mkdir(parents=True, exist_ok=True)
    stem.write_bytes(sample_wav.read_bytes())
    from podcast_mcp.engines.play_audit import write_stem_hash

    write_stem_hash(ws.project, "host", defaults=load_defaults())
    svc = PlayService(ws)
    first = svc._cache_path("stem_host_hash", 0.0, 0.5, stem)
    first.parent.mkdir(parents=True, exist_ok=True)
    first.write_bytes(b"old")
    unchanged = svc._cache_path("stem_host_hash", 0.0, 0.5, stem)
    assert unchanged == first
    assert unchanged.read_bytes() == b"old"

    before = stem.stat()
    expected_mtime_ns = before.st_mtime_ns + 1_000_000_000
    os.utime(stem, ns=(before.st_atime_ns, expected_mtime_ns))
    assert stem.stat().st_mtime_ns == expected_mtime_ns

    second = svc._cache_path("stem_host_hash", 0.0, 0.5, stem)
    assert second != first


def test_play_processed_segment_cache_hit(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    from podcast_mcp.engines.play_audit import track_render_hash

    edit_hash = track_render_hash(ws.project, "host", defaults=load_defaults())
    cache = ws.project.artifacts_dir() / "play_cache" / f"processed_host_0.00_0.50_{edit_hash}.wav"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(sample_wav.read_bytes())
    with patch_play(
        "snapshot_project",
        side_effect=AssertionError("warm path copied the project"),
    ):
        result = PlayService(ws).play(
            PlayRequest(source="processed:host", start_sec=0.0, end_sec=0.5),
            dry_run=True,
        )
    assert result.tier == "segment_cache"
    assert result.wav_path == cache


def test_play_segment_cache_key_matches_the_rendered_snapshot_after_a_mid_decision_edit(
    minimal_project, sample_wav
) -> None:
    from podcast_mcp.engines.play_audit import track_render_hash

    ws = _dialogue_workspace(minimal_project, sample_wav)
    before_hash = track_render_hash(ws.project, "host", defaults=load_defaults())
    rendered = []

    def change_live_project(_project, _track_id, _fingerprint):
        ws.mutate(
            "before cut",
            "after cut",
            lambda live: setattr(live.clips[0], "source_end", 1.0),
        )
        return False

    def render(snapshot, _track_id, _start, _end, cache, _defaults):
        rendered.append(
            (
                snapshot.clips[0].source_end,
                track_render_hash(snapshot, "host", defaults=load_defaults()),
            )
        )
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(sample_wav.read_bytes())
        return cache

    with (
        patch_play("stem_matches", side_effect=change_live_project),
        patch_play("render_track_segment", side_effect=render),
    ):
        result = PlayService(ws)._processed_audio("host", 0.0, 0.5, rerender=False)

    # The mid-decision edit lands during the freshness check; the miss path re-snapshots
    # and keys the cache from that (rendered) snapshot, not the pre-edit fingerprint (#220).
    after_hash = track_render_hash(ws.project, "host", defaults=load_defaults())
    assert rendered == [(1.0, after_hash)]
    assert after_hash in result[0].name
    assert before_hash not in result[0].name


def test_play_segment_render_reuses_the_cache_of_the_snapshot_hash(
    minimal_project, sample_wav
) -> None:
    from podcast_mcp.engines.play_audit import track_render_hash
    from podcast_mcp.models import load_project

    ws = _dialogue_workspace(minimal_project, sample_wav)
    svc = PlayService(ws)

    # The hash the mid-decision edit below will move the project to (computed against an
    # independent reload, so the setup does not touch ``ws.project`` itself).
    scratch = load_project(minimal_project)
    scratch.clips[0].source_end = 1.0
    edited_hash = track_render_hash(scratch, "host", defaults=load_defaults())

    cache = svc._segment_cache_path("host", 0.0, 0.5, edited_hash)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(sample_wav.read_bytes())

    def change_live_project(_project, _track_id, _fingerprint):
        ws.mutate(
            "before cut",
            "after cut",
            lambda live: setattr(live.clips[0], "source_end", 1.0),
        )
        return False

    with (
        patch_play("stem_matches", side_effect=change_live_project),
        patch_play("render_track_segment") as render_seg,
    ):
        result = svc._processed_audio("host", 0.0, 0.5, rerender=False)

    render_seg.assert_not_called()
    assert result[1] == "segment_cache"
    assert result[0] == cache


def test_ensure_stem_clears_live_invalidation_after_snapshot_render(
    minimal_project, sample_wav
) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    ws.mutate(
        "before cut",
        "after cut",
        lambda live: setattr(live.clips[0], "source_end", 1.0),
    )
    assert ws.project.render.invalidations

    def render(_snapshot, _track, out, _defaults):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(sample_wav.read_bytes())
        return out

    with patch("podcast_mcp.engines.ffmpeg.FFmpegEngine.render_dialogue_track", side_effect=render):
        PlayService(ws).ensure_stem("host")

    assert ws.project.render.invalidations == []
    assert ProjectWorkspace.open(minimal_project).project.render.invalidations == []


def test_ensure_stem_persists_partial_shared_invalidation(minimal_project, sample_wav) -> None:
    from podcast_mcp.engines.render_invalidations import record_invalidation

    ws = _dialogue_workspace(minimal_project, sample_wav)
    record_invalidation(ws.project, track_ids=["host", "guest"], reason="cut")
    ws.save()

    def render(_snapshot, _track, out, _defaults):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(sample_wav.read_bytes())
        return out

    with patch("podcast_mcp.engines.ffmpeg.FFmpegEngine.render_dialogue_track", side_effect=render):
        PlayService(ws).ensure_stem("host")

    assert [inv.track_ids for inv in ws.project.render.invalidations] == [["guest"]]
    reloaded = ProjectWorkspace.open(minimal_project).project
    assert [inv.track_ids for inv in reloaded.render.invalidations] == [["guest"]]


def test_play_processed_rerender_invalidates_cache(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    stem = ws.project.artifacts_dir() / "tracks" / "host.wav"
    stem.parent.mkdir(parents=True, exist_ok=True)
    stem.write_bytes(sample_wav.read_bytes())
    from podcast_mcp.engines.play_audit import write_stem_hash

    write_stem_hash(ws.project, "host", defaults=load_defaults())
    cache_dir = ws.project.artifacts_dir() / "play_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    stale = cache_dir / "stem_host_abc.wav"
    stale.write_bytes(b"x")
    mock_render = MagicMock(return_value=stem)
    with (
        patch.object(PlayService, "ensure_stem", mock_render),
        patch_play("render_track_segment") as seg,
    ):

        def _seg(_project, _track_id, _start, _end, cache, _defaults):
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(sample_wav.read_bytes())
            return cache

        seg.side_effect = _seg
        PlayService(ws).play(
            PlayRequest(
                source="processed:host",
                start_sec=0.0,
                end_sec=0.5,
                rerender=True,
            ),
            dry_run=True,
        )
    # Short audition: invalidate + segment render, no full-stem rebuild.
    mock_render.assert_not_called()
    seg.assert_called_once()
    assert not stale.is_file()


def _seed_stem(ws, sample_wav) -> Path:
    from podcast_mcp.engines.play_audit import write_stem_hash

    stem = ws.project.artifacts_dir() / "tracks" / "host.wav"
    stem.parent.mkdir(parents=True, exist_ok=True)
    stem.write_bytes(sample_wav.read_bytes())
    write_stem_hash(ws.project, "host", defaults=load_defaults())
    return stem


def test_rerender_output_matches_cold_render(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    service = PlayService(ws)
    cold = service.play(
        PlayRequest(source="processed:host", start_sec=0.0, end_sec=0.5),
        dry_run=True,
        publish_audition=False,
    )
    assert cold.tier == "segment_render"
    cold_bytes = cold.wav_path.read_bytes()
    cold.wav_path.unlink()
    stem = _seed_stem(ws, sample_wav)
    warm = service.play(
        PlayRequest(source="processed:host", start_sec=0.0, end_sec=0.5, rerender=True),
        dry_run=True,
        publish_audition=False,
    )
    assert warm.tier == "segment_render"
    assert not stem.is_file()
    assert warm.wav_path.read_bytes() == cold_bytes


def test_rerender_replaces_corrupt_segment_at_current_hash(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    service = PlayService(ws)
    request = PlayRequest(source="processed:host", start_sec=0.0, end_sec=0.5)
    cold = service.play(request, dry_run=True, publish_audition=False)
    good = cold.wav_path.read_bytes()
    bad_path = cold.wav_path  # the real current-hash segment cache name
    bad_path.write_bytes(b"")
    served = service.play(request, dry_run=True, publish_audition=False)
    assert served.tier == "segment_cache"  # precondition: the bad file would be served
    fixed = service.play(
        PlayRequest(source="processed:host", start_sec=0.0, end_sec=0.5, rerender=True),
        dry_run=True,
        publish_audition=False,
    )
    assert fixed.tier == "segment_render"
    assert fixed.wav_path == bad_path
    assert fixed.wav_path.read_bytes() == good != b""


def test_rerender_short_window_renders_and_long_window_ensures_stem_once(
    minimal_project, sample_wav
) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    stem = _seed_stem(ws, sample_wav)

    def _seg(_project, _track_id, _start, _end, cache, _defaults):
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(sample_wav.read_bytes())
        return cache

    rebuild = MagicMock(return_value=stem)
    with (
        patch.object(PlayService, "ensure_stem", rebuild),
        patch_play("render_track_segment", side_effect=_seg) as seg,
    ):
        short = PlayService(ws).play(
            PlayRequest(source="processed:host", start_sec=0.0, end_sec=0.5, rerender=True),
            dry_run=True,
            publish_audition=False,
        )
        assert short.tier == "segment_render"
        seg.assert_called_once()
        rebuild.assert_not_called()
        PlayService(ws).play(
            PlayRequest(source="processed:host", start_sec=0.0, end_sec=90.0, rerender=True),
            dry_run=True,
            publish_audition=False,
        )
    rebuild.assert_called_once()


def test_rerender_does_not_touch_files_of_a_longer_track_id(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav, track_id="a")
    cache_dir = ws.project.artifacts_dir() / "play_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    other = [
        cache_dir / "processed_ab_0.00_0.50_deadbeef.wav",
        cache_dir / "stem_ab_deadbeef_0123456789abcdef.wav",
        cache_dir / "raw_ab_0123456789abcdef.wav",
    ]
    own = cache_dir / "raw_a_0123456789abcdef.wav"
    for f in other:
        f.write_bytes(b"ab")
    own.write_bytes(b"a")
    tracks = ws.project.artifacts_dir() / "tracks"
    tracks.mkdir(parents=True, exist_ok=True)
    (tracks / "ab.wav").write_bytes(b"ab")
    PlayService(ws).play(
        PlayRequest(source="processed:a", start_sec=0.0, end_sec=0.5, rerender=True),
        dry_run=True,
        publish_audition=False,
    )
    assert all(f.read_bytes() == b"ab" for f in other)
    assert (tracks / "ab.wav").read_bytes() == b"ab"
    assert not own.exists()


def test_play_long_rerender_rebuilds_stem(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    stem = ws.project.artifacts_dir() / "tracks" / "host.wav"
    stem.parent.mkdir(parents=True, exist_ok=True)
    stem.write_bytes(sample_wav.read_bytes())
    from podcast_mcp.engines.play_audit import write_stem_hash

    write_stem_hash(ws.project, "host", defaults=load_defaults())

    def _rebuild(_track_id):
        # The real ensure_stem republishes the stem the rerender just invalidated.
        stem.write_bytes(sample_wav.read_bytes())
        return stem

    mock_render = MagicMock(side_effect=_rebuild)

    def _extract(_src, out, *_a):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(sample_wav.read_bytes())
        return out

    with (
        patch.object(PlayService, "ensure_stem", mock_render),
        patch_play("FFmpegEngine") as eng_cls,
        patch_play("stem_matches", return_value=True),
    ):
        eng_cls.return_value.extract_segment = MagicMock(side_effect=_extract)
        result = PlayService(ws).play(
            PlayRequest(
                source="processed:host",
                start_sec=0.0,
                end_sec=90.0,
                rerender=True,
            ),
            dry_run=True,
        )
    mock_render.assert_called_once()
    assert result.tier == "stem"


def test_play_rerender_segment_renders_without_render_busy_while_another_render_holds_the_lock(
    minimal_project, sample_wav, monkeypatch
) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    monkeypatch.setattr(
        "podcast_mcp.services.document.play_stems._PLAY_RENDER_LOCK_TIMEOUT_SEC", 0.2
    )
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with render_lock(ws.project):
            held.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(5)
    mock_render = MagicMock()

    def _seg(_project, _track_id, _start, _end, cache, _defaults):
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(sample_wav.read_bytes())
        return cache

    started = time.monotonic()
    try:
        with (
            patch.object(PlayService, "ensure_stem", mock_render),
            patch_play("render_track_segment", side_effect=_seg) as seg,
        ):
            result = PlayService(ws).play(
                PlayRequest(source="processed:host", start_sec=0.0, end_sec=90.0, rerender=True),
                dry_run=True,
            )
    finally:
        release.set()
        holder.join(5)
    assert time.monotonic() - started < 5
    assert result.tier == "segment_render"
    assert result.render_busy is False
    mock_render.assert_not_called()
    seg.assert_called_once()


@contextmanager
def _render_lock_held_elsewhere(ws, monkeypatch):
    monkeypatch.setattr(
        "podcast_mcp.services.document.play_stems._PLAY_RENDER_LOCK_TIMEOUT_SEC", 0.2
    )
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with render_lock(ws.project):
            held.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(5)
    started = time.monotonic()
    try:
        yield
    finally:
        release.set()
        holder.join(5)
    assert time.monotonic() - started < 5


def test_premix_rerender_plays_the_existing_premix_while_another_render_holds_the_lock(
    minimal_project, sample_wav, monkeypatch
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    premix = ws.project.artifacts_dir() / "premix.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(sample_wav.read_bytes())
    with (
        _render_lock_held_elsewhere(ws, monkeypatch),
        patch_play("rerender_preview", MagicMock()) as rerender,
    ):
        svc = PlayService(ws)
        assert svc._ensure_premix(rerender=True) == (premix, True)
    rerender.assert_not_called()


def test_premix_rerender_failure_drops_its_partial_state(minimal_project, sample_wav) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    premix = ws.project.artifacts_dir() / "premix.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(sample_wav.read_bytes())

    def boom(project, **_kw):
        project.name = "partial"
        raise Timeout("lock")

    svc = PlayService(ws)
    with patch_play("rerender_preview", side_effect=boom):
        assert svc._ensure_premix(rerender=True) == (premix, False)
    assert ws.project.name == load_project(minimal_project).name
    assert svc.project.name != "partial"


def test_premix_rerender_with_no_premix_raises_busy_while_another_render_holds_the_lock(
    minimal_project, monkeypatch
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    with (
        _render_lock_held_elsewhere(ws, monkeypatch),
        pytest.raises(RenderBusyError),
    ):
        PlayService(ws)._ensure_premix(rerender=True)


def test_transport_stem_build_streams_the_existing_stem_while_another_render_holds_the_lock(
    minimal_project, sample_wav, monkeypatch
) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    stem = ws.project.artifacts_dir() / "tracks" / "host.wav"
    stem.parent.mkdir(parents=True, exist_ok=True)
    stem.write_bytes(sample_wav.read_bytes())
    with (
        _render_lock_held_elsewhere(ws, monkeypatch),
        patch_play("publish_stem", MagicMock()) as publish,
    ):
        tp = PlayService(ws).resolve_transport_path("stem", track_id="host", build_stem=True)
    assert tp.path == stem.resolve()
    assert tp.tier == "stem"
    assert tp.render_busy is True
    publish.assert_not_called()


def test_transport_stem_build_with_no_stem_raises_busy_while_another_render_holds_the_lock(
    minimal_project, sample_wav, monkeypatch
) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    with (
        _render_lock_held_elsewhere(ws, monkeypatch),
        pytest.raises(RenderBusyError),
    ):
        PlayService(ws).resolve_transport_path("stem", track_id="host", build_stem=True)


def test_transport_stem_build_commit_lock_timeout_serves_the_fresh_stem_without_render_busy(
    minimal_project, sample_wav
) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    stem = ws.project.artifacts_dir() / "tracks" / "host.wav"
    stem.parent.mkdir(parents=True, exist_ok=True)
    stem.write_bytes(sample_wav.read_bytes())
    with patch.object(
        PlayService, "ensure_stem", MagicMock(side_effect=Timeout("episode.sharecut.lock"))
    ):
        tp = PlayService(ws).resolve_transport_path("stem", track_id="host", build_stem=True)
    assert tp.path == stem.resolve()
    assert tp.render_busy is False


def test_a_reused_play_service_reports_render_busy_per_call(
    minimal_project, sample_wav, monkeypatch
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    premix = ws.project.artifacts_dir() / "premix.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(sample_wav.read_bytes())
    svc = PlayService(ws)
    with patch_play("rerender_preview", MagicMock()):
        with _render_lock_held_elsewhere(ws, monkeypatch):
            busy = svc.resolve_transport_path("premix", rerender=True)
        again = svc.resolve_transport_path("premix", rerender=True)
    assert busy.render_busy is True
    assert again.render_busy is False


def test_play_compare_reports_render_busy_from_its_premix_leg(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    cache = ws.project.artifacts_dir() / "play_cache"
    cache.mkdir(parents=True, exist_ok=True)
    wav = cache / "leg.wav"
    wav.write_bytes(sample_wav.read_bytes())

    def resolve(_self, source, start, end, *, rerender):
        return wav, "premix" if source == "premix" else "raw", start, end, source == "premix"

    with patch.object(PlayService, "_resolve_audio", resolve):
        result = PlayService(ws).play(
            PlayRequest(source="premix", start_sec=0.0, end_sec=0.5, compare=True, rerender=True),
            dry_run=True,
        )
    assert result.tier == "compare"
    assert result.render_busy is True


def test_play_rerender_segment_renders_when_the_project_lock_is_busy(
    minimal_project, sample_wav
) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)

    def _seg(_project, _track_id, _start, _end, cache, _defaults):
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(sample_wav.read_bytes())
        return cache

    with (
        patch.object(
            PlayService, "ensure_stem", MagicMock(side_effect=Timeout("episode.sharecut.lock"))
        ) as ensure,
        patch_play("render_track_segment", side_effect=_seg) as seg,
    ):
        result = PlayService(ws).play(
            PlayRequest(source="processed:host", start_sec=0.0, end_sec=90.0, rerender=True),
            dry_run=True,
        )
    assert result.tier == "segment_render"
    ensure.assert_called_once()
    seg.assert_called_once()


def test_play_rerender_invalidates_the_stem_under_the_render_lock(
    minimal_project, sample_wav
) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    seen: list[bool] = []
    with (
        patch.object(
            PlayService,
            "_invalidate_processed_cache",
            lambda self, _tid: seen.append(render_lock_held(self.project)),
        ),
        patch_play("render_track_segment") as seg,
    ):
        seg.side_effect = lambda _p, _t, _s, _e, cache, _d: cache.write_bytes(
            sample_wav.read_bytes()
        )
        PlayService(ws).play(
            PlayRequest(source="processed:host", start_sec=0.0, end_sec=0.5, rerender=True),
            dry_run=True,
        )
    assert seen == [True]


def test_play_ensure_stem_unknown_track(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    with pytest.raises(ValueError, match="unknown track"):
        PlayService(ws).ensure_stem("missing")


def _follow_patches(seg_out, *, mix=None, track=None):
    return (
        patch.object(
            PlayService, "_follow_transcript_audio", return_value=(seg_out, "stem", 0.0, 1.0)
        ),
        patch(
            "podcast_mcp.engines.ffmpeg.FFmpegEngine.mix_tracks",
            side_effect=track or mix,
        ),
        patch_play("word_intervals", return_value=[(0.0, 0.4)]),
        patch_play("dialogue_tracks_for_play", return_value=["host"]),
    )


def _play_follow(ws, source, patches):
    with patches[0], patches[1], patches[2], patches[3]:
        return PlayService(ws).play(
            PlayRequest(source=source, start_sec=0.0, end_sec=1.0, follow_transcript=True),
            dry_run=True,
            publish_audition=False,
        )


def test_follow_transcript_mix_publishes_atomically(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    seg_out = ws.project.artifacts_dir() / "seg.wav"
    seg_out.touch()
    targets: list[Path] = []

    def _render(_segs, out, **_kw):
        targets.append(out)
        out.write_bytes(b"RIFF")
        return out

    result = _play_follow(ws, "premix", _follow_patches(seg_out, mix=_render))
    assert ".partial" in targets[0].name
    assert result.wav_path.is_file()
    assert not targets[0].exists()
    assert result.wav_path != targets[0]


def test_follow_transcript_mix_failed_render_leaves_no_cache_file(
    minimal_project, sample_wav
) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    seg_out = ws.project.artifacts_dir() / "seg.wav"
    seg_out.touch()

    def _render(_segs, out, **_kw):
        out.write_bytes(b"RI")
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        _play_follow(ws, "premix", _follow_patches(seg_out, mix=_render))
    cache = ws.project.artifacts_dir() / "play_cache"
    assert not list(cache.glob("follow_mix_*"))


def test_follow_transcript_track_publishes_atomically(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    seg_out = ws.project.artifacts_dir() / "seg.wav"
    seg_out.touch()
    targets: list[Path] = []

    def _render(_segments, out, **_kwargs):
        targets.append(out)
        out.write_bytes(b"RIFF")
        return out

    result = _play_follow(ws, "processed:host", _follow_patches(seg_out, track=_render))
    assert ".partial" in targets[0].name
    assert result.wav_path.is_file()
    assert not targets[0].exists()


def test_play_follow_transcript_compare(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    seg_out = ws.project.artifacts_dir() / "seg.wav"
    with (
        patch.object(
            PlayService, "_follow_transcript_audio", return_value=(seg_out, "stem", 0.0, 1.0)
        ),
        patch(
            "podcast_mcp.engines.ffmpeg.FFmpegEngine.mix_tracks",
            side_effect=lambda _segs, out, **_kw: out.touch() or None,
        ),
        patch_play(
            "word_intervals",
            return_value=[(0.0, 0.4)],
        ),
        patch_play(
            "dialogue_tracks_for_play",
            return_value=["host"],
        ),
    ):
        seg_out.touch()
        result = PlayService(ws).play(
            PlayRequest(
                source="premix",
                start_sec=0.0,
                end_sec=1.0,
                follow_transcript=True,
                compare=True,
            ),
            dry_run=True,
        )
    assert result.tier == "transcript_gated_compare"
    assert len(result.compare_segments) == 2


def test_play_follow_transcript_track_source(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    seg_out = ws.project.artifacts_dir() / "seg.wav"
    with (
        patch.object(
            PlayService, "_follow_transcript_audio", return_value=(seg_out, "stem", 0.0, 1.0)
        ),
        patch(
            "podcast_mcp.engines.ffmpeg.FFmpegEngine.mix_tracks",
            side_effect=lambda _segments, out, **_kwargs: out.touch() or None,
        ),
        patch_play(
            "word_intervals",
            return_value=[(0.0, 0.4)],
        ),
    ):
        seg_out.touch()
        result = PlayService(ws).play(
            PlayRequest(
                source="track:host",
                start_sec=0.0,
                end_sec=1.0,
                follow_transcript=True,
            ),
            dry_run=True,
        )
    assert result.tier == "transcript_gated"


def test_play_follow_transcript_mix_requires_tracks(minimal_project) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    with (
        patch_play(
            "dialogue_tracks_for_play",
            return_value=[],
        ),
        pytest.raises(ValueError, match="requires dialogue tracks"),
    ):
        PlayService(ws).play(
            PlayRequest(
                source="premix",
                start_sec=0.0,
                end_sec=1.0,
                follow_transcript=True,
            ),
            dry_run=True,
        )


def test_play_compare_invalid_range(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    with pytest.raises(ValueError, match="end must be after start"):
        PlayService(ws).play(
            PlayRequest(
                source="premix",
                start_sec=2.0,
                end_sec=1.0,
                compare=True,
            ),
            dry_run=True,
        )


def test_play_player_command_linux(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    with using(LINUX):
        cmd = PlayService(ws)._player_command(None, Path("/tmp/x.wav"))
    assert cmd == ["ffplay", "-nodisp", "-autoexit", "/tmp/x.wav"]


def test_play_player_command_macos(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    with using(MACOS):
        cmd = PlayService(ws)._player_command(None, Path("/tmp/x.wav"))
    assert cmd == ["afplay", "/tmp/x.wav"]


# --- EditService ---


def test_edit_build_context(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    ctx = EditService(ws).build_context(max_utterances=10)
    assert "hello podcast world" in ctx


def test_edit_search_with_speaker_filter(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    matches = EditService(ws).search("podcast", speaker="Host")
    assert matches
    assert all(m.track_id == "host" for m in matches)
    assert any(m.utterance_index is not None for m in matches)


def test_edit_cut_text_match(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    fake = [MagicMock()]
    with patch("podcast_mcp.services.document.edit.cut_text_match", return_value=fake) as cut:
        out = EditService(ws).cut_text_match("podcast", speaker="Host")
    cut.assert_called_once()
    assert out is fake


def test_edit_strip_silence(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    report = {
        "track_id": "host",
        "silence_intervals": 1,
        "clips_created": 2,
        "removed_sec": 0.3,
        "timeline_duration_sec": 3.0,
    }
    with patch(
        "podcast_mcp.services.document.analysis.strip_silence", return_value=report
    ) as strip:
        out = AnalysisService(ws).strip_silence(speaker="Host", over_voice_floor_db=3.0)
    strip.assert_called_once()
    assert out == StripSilenceResult(**report)


def test_strip_silence_defaults_are_the_named_constants(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    report = {
        "track_id": "host",
        "silence_intervals": 0,
        "clips_created": 1,
        "removed_sec": 0.0,
        "timeline_duration_sec": 1.0,
    }
    with patch(
        "podcast_mcp.services.document.analysis.strip_silence", return_value=report
    ) as strip:
        AnalysisService(ws).strip_silence(speaker="Host")
    assert strip.call_args.kwargs["over_voice_floor_db"] == DEFAULT_STRIP_OVER_VOICE_FLOOR_DB
    assert strip.call_args.kwargs["min_duration_sec"] == DEFAULT_STRIP_MIN_DURATION_SEC


def test_edit_verify_transcript(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    corrections = [{"word_index": 1, "text": "Podcast"}]
    with patch("podcast_mcp.services.document.transcript.verify_words", return_value=1) as verify:
        n = TranscriptService(ws).verify_transcript("host", corrections)
    verify.assert_called_once()
    assert n == 1


def test_edit_apply_transcript_cleanup(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    with patch(
        "podcast_mcp.services.document.transcript.apply_transcript_corrections",
        return_value=2,
    ) as apply:
        n = TranscriptService(ws).apply_transcript_cleanup(
            "host",
            words=[{"word_index": 0, "text": "Hi"}],
        )
    apply.assert_called_once()
    assert n == 2


def test_edit_transcript_timestamps(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    text = EditService(ws).transcript_timestamps()
    assert "hello" in text.lower() or "0.0" in text


def test_edit_remove_effect(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    AnalysisService(ws).add_effect(speaker="Host", preset="gate")
    out = AnalysisService(ws).remove_effect(speaker="Host", effect="agate")
    assert out.track_id == "host"
    assert out.removed >= 0


def test_edit_list_effects_presets_only(minimal_project) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    out = AnalysisService(ws).list_effects()
    assert "presets" in out.model_dump()


def test_edit_add_effect_requires_arg(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    with pytest.raises(ValueError, match="preset or effect is required"):
        AnalysisService(ws).add_effect(speaker="Host")


def test_edit_add_unsupported_effect_refuses_before_mutation(minimal_project, sample_wav) -> None:
    from podcast_mcp.util.coded_error import CodedValueError

    ws = _dialogue_workspace(minimal_project, sample_wav)
    with patch.object(ws, "mutate", wraps=ws.mutate) as mutate:
        with pytest.raises(CodedValueError) as caught:
            AnalysisService(ws).add_effect(track_id="host", effect="volume")
    assert caught.value.code == "unsupported_effect"
    assert "highpass" in str(caught.value)
    assert "volume" in str(caught.value)
    mutate.assert_not_called()


def test_edit_add_unsupported_custom_preset_refuses_before_mutation(
    minimal_project, sample_wav
) -> None:
    from podcast_mcp.util.coded_error import CodedValueError

    ws = _dialogue_workspace(minimal_project, sample_wav)
    with (
        patch(
            "podcast_mcp.services.pipeline.config.load_defaults",
            return_value={"effects": {"legacy_custom": [{"effect": "alimiter", "params": {}}]}},
        ),
        patch.object(ws, "mutate", wraps=ws.mutate) as mutate,
    ):
        with pytest.raises(CodedValueError) as caught:
            AnalysisService(ws).add_effect(track_id="host", preset="legacy_custom")
    assert caught.value.code == "unsupported_effect"
    assert "alimiter" in str(caught.value)
    mutate.assert_not_called()


def test_edit_analyze_cleanup(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    report = {"tracks": ["host"], "issues": []}
    with patch(
        "podcast_mcp.services.document.analysis_reports.cleanup_analysis_report",
        return_value=report,
    ) as analyze:
        out = AnalysisService(ws).analyze_cleanup(speaker="Host")
    analyze.assert_called_once()
    assert out == report


def test_edit_audio_diagnostics(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    report = {"track_id": "host", "spectrogram_png": "spec.png", "waveform_png": "wave.png"}
    with patch(
        "podcast_mcp.services.document.analysis_reports.audio_diagnostics_report",
        return_value=report,
    ) as diag:
        out = AnalysisService(ws).audio_diagnostics(speaker="Host", start_sec=1.0, end_sec=2.0)
    diag.assert_called_once()
    assert out == report


def test_edit_recommend_fades(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    recs = [{"clip_id": "full", "recommended_fade_in_ms": 15}]
    with patch(
        "podcast_mcp.services.document.analysis_reports.fade_recommendations",
        return_value=recs,
    ) as fades:
        out = AnalysisService(ws).recommend_fades(track_id="host")
    fades.assert_called_once()
    assert out == recs


def test_edit_apply_fade_recommendations(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    recs = [{"clip_id": "full", "recommended_fade_in_ms": 20}]
    with patch(
        "podcast_mcp.services.document.analysis.apply_fade_recommendations",
        return_value={"applied_fade_updates": 1},
    ) as apply:
        out = AnalysisService(ws).apply_fade_recommendations(recs)
    apply.assert_called_once()
    assert out.applied_fade_updates == 1


def test_edit_preview_inaudible_cut(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    opt = OptimizedCutRange(
        start=0.1,
        end=0.9,
        mode="waveform_only",
        shifted_start_ms=2.0,
        shifted_end_ms=-3.0,
        confidence=0.8,
        details={"energy": 0.5},
    )
    with patch(
        "podcast_mcp.services.document.analysis.optimize_source_cut_range",
        return_value=opt,
    ):
        out = AnalysisService(ws).preview_inaudible_cut(
            speaker="Host",
            start=0.0,
            end=1.0,
        )
    assert out["track_id"] == "host"
    assert out["mode"] == "waveform_only"
    assert out["confidence"] == pytest.approx(0.8)


def test_edit_join_quality_proposed_cut(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    with patch("podcast_mcp.edits.cut_safety.assess_proposed_cut") as assess:
        assess.return_value.to_dict.return_value = join_quality_fixtures.report_dict(
            mode="proposed_cut", verdict="fail", risk=0.7
        )
        out = TimelineService(ws).join_quality(
            track_id="host", cut_start=0.1, cut_end=0.3, timebase="source"
        )
    assert out.verdict == "fail"
    with pytest.raises(ValueError, match="join_sec"):
        TimelineService(ws).join_quality(track_id="host")


def test_edit_join_label_play(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    with (
        patch("podcast_mcp.services.document.join_analysis.assess_existing_join") as assess,
        patch("podcast_mcp.services.document.play.PlayService.play", return_value=None) as play,
    ):
        assess.return_value.to_dict.return_value = join_quality_fixtures.report_dict(risk=0.4)
        out = TimelineService(ws).join_label(
            track_id="host", join_sec=1.0, verdict="pass", play=True
        )
    assert out.played is True
    play.assert_called_once()


def _full_loudness(**over):
    return {
        "path": "/a.wav",
        "measured_lufs": -16.0,
        "target_lufs": -16.0,
        "true_peak_limit_db": -1.5,
        "lufs_pass": True,
        "pass": True,
        **over,
    }


def test_edit_check_loudness(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    premix = ws.project.artifacts_dir() / "premix.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(sample_wav.read_bytes())
    loud = _full_loudness(measured_lufs=-16.0)
    with patch("podcast_mcp.services.document.analysis.check_loudness", return_value=loud) as chk:
        out = AnalysisService(ws).check_loudness()
    chk.assert_called_once()
    assert out.measured_lufs == pytest.approx(-16.0)


def test_loudness_reports_artifact_freshness_without_rendering(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    project = ws.project
    premix = premix_path(project)
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(sample_wav.read_bytes())
    export = project.export_dir() / f"{project.name}.wav"
    export.parent.mkdir(parents=True, exist_ok=True)
    export.write_bytes(sample_wav.read_bytes())
    measured = _full_loudness()
    paths = (premix, export)

    with patch(
        "podcast_mcp.services.document.analysis.check_loudness", return_value=measured.copy()
    ):
        service = AnalysisService(ws)
        assert service.check_loudness().stale_reason == "premix_unverified"
        write_premix_hash(project, mix_gains(project), trim_db=0.0, defaults=load_defaults())
        assert service.check_loudness(str(premix)).stale is False
        assert service.check_loudness().stale_reason == "master_missing"

        master = mastered_path(project)
        master.write_bytes(sample_wav.read_bytes())
        write_mastered_hash(project, MasterTarget(), master_fingerprint(project, MasterTarget()))
        assert service.check_loudness().stale_reason == "export_older_than_master"
        os.utime(export, ns=(master.stat().st_atime_ns, master.stat().st_mtime_ns + 1))
        fresh = service.check_loudness()
        assert fresh.stale is False
        assert fresh.stale_reason is None
        assert fresh.passed is True

        mastered_hash_path(project).unlink()
        assert service.check_loudness().stale_reason == "master_stale"
        write_mastered_hash(project, MasterTarget(), master_fingerprint(project, MasterTarget()))
        os.utime(export, ns=(master.stat().st_atime_ns, master.stat().st_mtime_ns + 1))

        project.track_by_id("host").fader_db = -3.0
        assert service.check_loudness().stale_reason == "premix_stale"
        project.track_by_id("host").fader_db = 0.0
        write_premix_hash(project, mix_gains(project), trim_db=0.0, defaults=load_defaults())
        premix.unlink()
        assert service.check_loudness().stale_reason == "premix_missing"

        unrelated = project.workspace_path() / "other.wav"
        unrelated.write_bytes(sample_wav.read_bytes())
        assert service.check_loudness(str(unrelated)).stale is None
        assert service.check_loudness(str(unrelated)).stale_reason == "untracked_audio"

    assert all(path.read_bytes() == sample_wav.read_bytes() for path in paths if path.exists())


def test_loudness_report_includes_dialogue_balance_freshness(minimal_project, sample_wav) -> None:
    from podcast_mcp.engines.balance import balance_basis_digest
    from podcast_mcp.models import ProcessingChain, ProcessingEffect
    from podcast_mcp.models.episode import BalanceBasis

    ws = _dialogue_workspace(minimal_project, sample_wav)
    project = ws.project
    host = project.track_by_id("host")
    premix = premix_path(project)
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(sample_wav.read_bytes())
    service = AnalysisService(ws)

    with patch(
        "podcast_mcp.services.document.analysis.check_loudness", return_value=_full_loudness()
    ):
        assert service.check_loudness(str(premix)).balance["host"].stale is None

        digest = balance_basis_digest(project, "host")
        assert digest is not None
        host.balance_basis = BalanceBasis(
            digest=digest,
            measured_lufs=-23.0,
            speech_gated=True,
        )
        current = service.check_loudness(str(premix)).balance["host"]
        assert current.model_dump() == {
            "stale": False,
            "speech_gated": True,
            "measured_lufs": -23.0,
        }

        project.processing_chains.append(
            ProcessingChain(track_id="host", effects=[ProcessingEffect(effect="highpass")])
        )
        assert service.check_loudness(str(premix)).balance["host"].stale is True


def test_edit_check_loudness_missing_file_raises(minimal_project) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    with pytest.raises(FileNotFoundError, match="no audio to measure"):
        AnalysisService(ws).check_loudness()


def test_edit_reconcile_transcript(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    report = {"changed": 0, "dry_run": True}
    with patch(
        "podcast_mcp.services.document.analysis.run_reconciliation",
        return_value=report,
    ) as reconcile:
        out = AnalysisService(ws).reconcile_transcript(speaker="Host", dry_run=True)
    reconcile.assert_called_once()
    assert out == report


def test_edit_reconciliation_status(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    status = {"stale": False}
    with patch(
        "podcast_mcp.services.document.analysis_reports.reconciliation_status_report",
        return_value=status,
    ):
        out = AnalysisService(ws).reconciliation_status()
    assert out == status


def test_edit_suppress_bleed_dry_run(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    preview = {"would_suppress": 2}
    with patch(
        "podcast_mcp.services.document.analysis.suppress_bleed_words",
        return_value=preview,
    ) as suppress:
        out = AnalysisService(ws).suppress_bleed(speaker="Host", apply=False)
    suppress.assert_called_once()
    assert out == preview


def test_edit_overlap_duplicates(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    pair = {
        "track_a": "host",
        "source_a": None,
        "word_index_a": 0,
        "text_a": "hello",
        "start_a": 0.0,
        "end_a": 1.0,
        "status_a": "audible",
        "track_b": "guest",
        "source_b": None,
        "word_index_b": 0,
        "text_b": "hello",
        "start_b": 0.5,
        "end_b": 1.5,
        "session_start_a": 0.0,
        "session_start_b": 0.5,
        "status_b": "bleed",
        "overlap_sec": 0.5,
        "text_match": True,
        "rms_a_db": -20.5,
        "rms_b_db": None,
    }
    report = {"pair_count": 1, "text_match_count": 1, "pairs": [pair]}
    with patch(
        "podcast_mcp.services.document.analysis_reports.overlap_duplicate_report",
        return_value=report,
    ):
        out = AnalysisService(ws).overlap_duplicates(start_sec=0.0, end_sec=2.0)
    assert out.model_dump() == report


def test_edit_apply_bleed_mute_dry_run(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    stem = ws.project.artifacts_dir() / "tracks" / "host.wav"
    stem.parent.mkdir(parents=True, exist_ok=True)
    stem.write_bytes(sample_wav.read_bytes())
    preview = {"dry_run": True, "candidate_count": 1, "candidates": []}
    with patch(
        "podcast_mcp.services.document.analysis.apply_transcript_bleed_mute",
        return_value=preview,
    ) as mute:
        out = AnalysisService(ws).apply_bleed_mute(speaker="Host", apply=False)
    mute.assert_called_once()
    assert out == preview


def test_edit_apply_bleed_mute_apply(minimal_project, sample_wav) -> None:
    from podcast_mcp.engines.play_audit import write_stem_hash

    ws = _dialogue_workspace(minimal_project, sample_wav)
    stem = ws.project.artifacts_dir() / "tracks" / "host.wav"
    stem.parent.mkdir(parents=True, exist_ok=True)
    stem.write_bytes(sample_wav.read_bytes())
    write_stem_hash(ws.project, "host", defaults=load_defaults())

    def _copy_gate(src, intervals, dest, **kwargs) -> None:
        Path(dest).write_bytes(Path(src).read_bytes())

    with (
        patch(
            "podcast_mcp.edits.transcript_bleed_mute.gate_stem_window",
            side_effect=_copy_gate,
        ),
        patch("podcast_mcp.edits.transcript_bleed_mute.probe_wav_duration_sec", return_value=2.0),
    ):
        out = AnalysisService(ws).apply_bleed_mute(speaker="Host", apply=True)
    assert out["applied_count"] == 1
    assert ws.project.track_by_id("host").transcript_gate is True


def _apply_bleed_mute_while_locked(ws, **kwargs) -> None:
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with render_lock(ws.project):
            held.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(5)
    started = time.monotonic()
    try:
        AnalysisService(ws).apply_bleed_mute(speaker="Host", apply=True, **kwargs)
    finally:
        release.set()
        holder.join(5)
        assert time.monotonic() - started < 5


def test_edit_apply_bleed_mute_stops_waiting_at_its_lock_timeout(
    minimal_project, sample_wav
) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    with pytest.raises(RenderBusyError):
        _apply_bleed_mute_while_locked(ws, lock_timeout=0.2)


def test_edit_apply_bleed_mute_stops_waiting_when_cancelled(minimal_project, sample_wav) -> None:
    from podcast_mcp.util.progress import CancelledProgress

    ws = _dialogue_workspace(minimal_project, sample_wav)
    with pytest.raises(CancelledProgress):
        _apply_bleed_mute_while_locked(ws, cancel_check=lambda: True)


def test_edit_gate_overreach(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    report = {"overreach_ms": 0}
    with patch(
        "podcast_mcp.services.document.analysis_reports.gate_overreach_report",
        return_value=report,
    ):
        out = AnalysisService(ws).gate_overreach(speaker="Host")
    assert out == report


def test_edit_audibility_map(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    rows = [{"word": "hello", "audible": True}]
    with patch(
        "podcast_mcp.services.document.analysis_reports.build_audibility_map",
        return_value=rows,
    ):
        out = AnalysisService(ws).audibility_map(track_id="host")
    assert out == rows


def test_edit_flagged_words(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    flagged = [{"word_index": 0, "reason": "low_confidence"}]
    with patch(
        "podcast_mcp.services.document.analysis_reports.list_flagged_transcript_words",
        return_value=flagged,
    ):
        out = AnalysisService(ws).flagged_words(speaker="Host")
    assert out == flagged


def test_edit_low_audibility_words(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    words = [{"text": "hello"}]
    with patch(
        "podcast_mcp.services.document.analysis_reports.audit_low_audibility_words",
        return_value=words,
    ) as low:
        svc = AnalysisService(ws)
        assert svc.low_audibility_words(speaker="Host") == words
    low.assert_called_once()


def test_edit_list_bleed_words(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    bleed = [{"text": "world", "track_id": "host"}]
    with patch(
        "podcast_mcp.services.document.analysis_reports.bleed_words", return_value=bleed
    ) as bleed_fn:
        out = AnalysisService(ws).list_bleed_words(speaker="Host", start_sec=0.0, end_sec=2.0)
    bleed_fn.assert_called_once()
    assert out == bleed


def test_edit_preview_inaudible_cut_timeline_mode(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    opt = OptimizedCutRange(
        start=2.0,
        end=4.0,
        mode="vocal_transcript_guided",
        shifted_start_ms=1.0,
        shifted_end_ms=-1.0,
        confidence=0.7,
        details={"strategy": "word+waveform"},
    )
    with patch(
        "podcast_mcp.services.document.analysis.optimize_timeline_cut_range",
        return_value=opt,
    ) as timeline_opt:
        out = AnalysisService(ws).preview_inaudible_cut(
            track_id="host",
            start=2.0,
            end=4.0,
            timeline=True,
        )
    timeline_opt.assert_called_once()
    assert out["timeline_mode"] is True
    assert out["mode"] == "vocal_transcript_guided"


def test_edit_split_clip_and_fill_room_tone(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    split_report = {
        "operation": "split_clips_at",
        "affected_tracks": ["host"],
        "clip_count": 2,
        "timeline_duration_sec": 1.0,
        "at_time": 1.0,
        "skipped_track_ids": [],
        "split_source_by_track": {"host": 1.0},
        "split_pieces": [
            {
                "track_id": "host",
                "original_clip_id": "full",
                "left_clip_id": "a",
                "right_clip_id": "b",
            }
        ],
    }
    fill_report = {
        "operation": "fill_with_room_tone",
        "affected_tracks": ["host"],
        "clip_count": 2,
        "timeline_duration_sec": 3.5,
        "pad_samples": [
            {"track_id": "host", "source_id": None, "source_start": 0.35, "source_end": 0.6}
        ],
    }
    with patch("podcast_mcp.services.document.timeline.split_clips_at", return_value=split_report):
        out = TimelineService(ws).split_clip(at_time=1.0, speaker="Host")
    assert out.model_dump() == split_report
    with patch(
        "podcast_mcp.services.document.timeline.fill_with_room_tone", return_value=fill_report
    ):
        out = TimelineService(ws).fill_room_tone(track_id="host", within=(0.0, 1.0))
    assert out.model_dump() == fill_report
    with patch("podcast_mcp.services.document.timeline.fill_with_room_tone") as skipped:
        out = TimelineService(ws).fill_room_tone(track_id="host")
    skipped.assert_not_called()
    assert out.unchanged is True
    assert out.operation == "fill_with_room_tone"


def test_edit_check_loudness_prefers_mastered_export(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    mastered = ws.project.export_dir() / f"{ws.project.name}.wav"
    mastered.parent.mkdir(parents=True, exist_ok=True)
    mastered.write_bytes(sample_wav.read_bytes())
    loud = _full_loudness(measured_lufs=-14.0)
    with patch("podcast_mcp.services.document.analysis.check_loudness", return_value=loud) as chk:
        out = AnalysisService(ws).check_loudness()
    chk.assert_called_once_with(mastered, defaults=ANY)
    assert out.measured_lufs == pytest.approx(-14.0)


def test_edit_add_effect_custom(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    from podcast_mcp.models import ProcessingChain, ProcessingEffect

    chain = ProcessingChain(
        track_id="host",
        effects=[ProcessingEffect(effect="eq", params={"gain_db": 2})],
    )
    with patch("podcast_mcp.services.document.effects.add_effect", return_value=chain):
        out = AnalysisService(ws).add_effect(
            speaker="Host",
            effect="highpass",
            params={"frequency": 300},
        )
    assert out.effects[0]["effect"] == "eq"


def test_edit_optional_track_filters_without_speaker(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    with patch(
        "podcast_mcp.services.document.analysis_reports.fade_recommendations",
        return_value=[],
    ) as fades:
        assert AnalysisService(ws).recommend_fades() == []
    fades.assert_called_once_with(ws.project, track_id=None, defaults=ANY)
    with patch(
        "podcast_mcp.services.document.analysis_reports.audit_low_audibility_words",
        return_value=[],
    ) as low:
        assert AnalysisService(ws).low_audibility_words() == []
    low.assert_called_once_with(ws.project, track_id=None, progress=None, defaults=ANY)
    with patch(
        "podcast_mcp.services.document.analysis_reports.bleed_words",
        return_value=[],
    ) as bleed:
        assert AnalysisService(ws).list_bleed_words() == []
    bleed.assert_called_once()
    with patch(
        "podcast_mcp.services.document.analysis_reports.build_audibility_map",
        return_value=[],
    ) as aud:
        assert AnalysisService(ws).audibility_map() == []
    aud.assert_called_once_with(ws.project, track_id=None, progress=None, defaults=ANY)
    with patch(
        "podcast_mcp.services.document.analysis_reports.list_flagged_transcript_words",
        return_value=[],
    ) as flagged:
        assert AnalysisService(ws).flagged_words() == []
    flagged.assert_called_once_with(ws.project, track_id=None, progress=None, defaults=ANY)


def test_edit_suppress_low_audibility_mutates(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    report = {"suppressed": 1}
    with patch(
        "podcast_mcp.services.document.analysis.suppress_low_audibility_words",
        return_value=report,
    ) as suppress:
        out = AnalysisService(ws).suppress_low_audibility(track_id="host")
    suppress.assert_called_once()
    assert out == report


def test_edit_suppress_bleed_apply_true(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    report = {"suppressed": 2}
    with patch(
        "podcast_mcp.services.document.analysis.suppress_bleed_words",
        return_value=report,
    ) as suppress:
        out = AnalysisService(ws).suppress_bleed(speaker="Host", apply=True)
    suppress.assert_called_once()
    assert out == report


def test_edit_reconcile_transcript_all_tracks(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    report = {"changed": 0}
    with patch(
        "podcast_mcp.services.document.analysis.run_reconciliation",
        return_value=report,
    ) as reconcile:
        out = AnalysisService(ws).reconcile_transcript(dry_run=True)
    reconcile.assert_called_once()
    assert reconcile.call_args.kwargs["track_id"] is None
    assert out == report


def test_edit_check_loudness_explicit_path(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    audio = ws.project.workspace_path() / "custom.wav"
    audio.write_bytes(sample_wav.read_bytes())
    loud = _full_loudness(measured_lufs=-18.0)
    with patch("podcast_mcp.services.document.analysis.check_loudness", return_value=loud) as chk:
        out = AnalysisService(ws).check_loudness(str(audio))
    chk.assert_called_once_with(audio, defaults=ANY)
    assert out.measured_lufs == pytest.approx(-18.0)


def test_edit_suppress_bleed_dry_run_all_tracks(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    preview = {"would_suppress": 3}
    with patch(
        "podcast_mcp.services.document.analysis.suppress_bleed_words",
        return_value=preview,
    ) as suppress:
        out = AnalysisService(ws).suppress_bleed(apply=False)
    suppress.assert_called_once()
    assert suppress.call_args.kwargs["track_id"] is None
    assert out == preview


def test_play_resolve_source_with_mocked_search(minimal_project, sample_wav) -> None:
    ws = _dialogue_workspace(minimal_project, sample_wav)
    match = TranscriptMatch(
        track_id="host",
        source_id=None,
        start=1.0,
        end=2.0,
        text="podcast",
        speaker="Host",
        timeline_start=1.0,
        timeline_end=2.0,
    )
    with patch_play("search_transcript", return_value=[match]):
        source, start, end = PlayService(ws)._resolve_source_and_times(
            PlayRequest(source="export", start_sec=0.0, end_sec=1.0, query="podcast")
        )
    assert source == "export"
    assert start == pytest.approx(0.0)
    assert end == pytest.approx(3.0)


def test_publish_stem_keeps_the_old_pair_until_the_new_bytes_land(
    minimal_project, sample_wav
) -> None:
    from podcast_mcp.engines.play_audit import (
        publish_stem,
        read_stem_hash,
        track_render_hash,
        write_stem_hash,
    )
    from podcast_mcp.util.tracks import stem_path

    ws = _dialogue_workspace(minimal_project, sample_wav)
    stem = stem_path(ws.project, "host")
    stem.parent.mkdir(parents=True, exist_ok=True)
    stem.write_bytes(b"old")
    write_stem_hash(ws.project, "host", defaults=load_defaults())
    old_hash = track_render_hash(ws.project, "host", defaults=load_defaults())
    other = ws.project.model_copy(deep=True)
    other.clips[0].source_end = 1.0
    assert track_render_hash(other, "host", defaults=load_defaults()) != old_hash

    def render(tmp: Path) -> None:
        assert read_stem_hash(ws.project, "host") == old_hash
        assert stem.read_bytes() == b"old"
        tmp.write_bytes(b"new")

    publish_stem(other, "host", render, defaults=load_defaults())
    assert stem.read_bytes() == b"new"
    assert read_stem_hash(ws.project, "host") == track_render_hash(
        other, "host", defaults=load_defaults()
    )

    def boom(tmp: Path) -> None:
        tmp.write_bytes(b"half")
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        publish_stem(ws.project, "host", boom, defaults=load_defaults())
    assert stem.read_bytes() == b"new"
    assert read_stem_hash(ws.project, "host") == track_render_hash(
        other, "host", defaults=load_defaults()
    )
    assert list(stem.parent.glob("*.partial*")) == []


def test_overlapping_stem_renders_publish_one_at_a_time(minimal_project, sample_wav) -> None:
    from podcast_mcp.engines.play_audit import read_stem_hash, track_render_hash
    from podcast_mcp.pipeline import steps
    from render_lock_signal import render_contention_signal

    ws_a = _dialogue_workspace(minimal_project, sample_wav)
    ws_b = ProjectWorkspace.open(minimal_project)
    ws_b.mutate(
        "before cut",
        "after cut",
        lambda live: setattr(live.clips[0], "source_end", 1.0),
    )
    in_a, release = threading.Event(), threading.Event()
    errors: list[BaseException] = []

    def render(snapshot, _track, out, _defaults):
        marker = str(snapshot.clips[0].source_end)
        if marker == "2.0":
            in_a.set()
            assert release.wait(5)
        out.write_bytes(marker.encode())
        return out

    def run(fn) -> None:
        try:
            fn()
        except BaseException as exc:
            errors.append(exc)

    with (
        patch(
            "podcast_mcp.engines.ffmpeg.FFmpegEngine.render_dialogue_track", side_effect=render
        ) as rendered,
        patch_play("schedule_stem_waveforms"),
        patch("podcast_mcp.pipeline.steps.schedule_stem_waveforms"),
        render_contention_signal(ws_a.project.workspace_path()) as contended,
    ):
        ta = threading.Thread(target=run, args=(lambda: PlayService(ws_a).ensure_stem("host"),))
        ta.start()
        tb = None
        try:
            assert in_a.wait(5)
            tb = threading.Thread(
                target=run,
                args=(
                    lambda: steps.assemble_timeline(
                        ws_b.project, {"performance": {"max_workers": 1}}
                    ),
                ),
            )
            tb.start()
            assert contended.wait(5)
            assert rendered.call_count == 1
        finally:
            release.set()
            ta.join(10)
            if tb is not None:
                tb.join(10)
            if errors:
                raise errors[0]
    assert not ta.is_alive()
    assert tb is None or not tb.is_alive()
    assert errors == []
    stem = ws_b.project.artifacts_dir() / "tracks" / "host.wav"
    assert stem.read_bytes() == b"1.0"
    assert read_stem_hash(ws_b.project, "host") == track_render_hash(
        ws_b.project, "host", defaults=load_defaults()
    )


def test_processed_play_skips_a_stem_published_during_the_extract(
    minimal_project, sample_wav
) -> None:
    from podcast_mcp.engines.play_audit import publish_stem, write_stem_hash
    from podcast_mcp.util.tracks import stem_path

    ws = _dialogue_workspace(minimal_project, sample_wav)
    stem = stem_path(ws.project, "host")
    stem.parent.mkdir(parents=True, exist_ok=True)
    stem.write_bytes(sample_wav.read_bytes())
    write_stem_hash(ws.project, "host", defaults=load_defaults())
    other = ws.project.model_copy(deep=True)

    def extract(_src, out, *_a):
        out.write_bytes(sample_wav.read_bytes())
        publish_stem(
            other,
            "host",
            lambda tmp: tmp.write_bytes(sample_wav.read_bytes()),
            defaults=load_defaults(),
        )
        return out

    def render_segment(_snapshot, _track_id, _start, _end, cache, _defaults):
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(sample_wav.read_bytes())
        return cache

    with (
        patch_play("FFmpegEngine") as eng_cls,
        patch_play("render_track_segment", side_effect=render_segment),
    ):
        eng_cls.return_value.extract_segment = MagicMock(side_effect=extract)
        result = PlayService(ws).play(
            PlayRequest(source="processed:host", start_sec=0.0, end_sec=0.5),
            dry_run=True,
        )
    assert result.tier == "segment_render"
