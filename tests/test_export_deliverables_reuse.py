"""Tests for per-format audio and unchanged-sidecar reuse in export_episode_deliverables (#2890)."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.runtime import ENCODE_CANCELLED
from podcast_mcp.engines.play_audit import mastered_hash_path, mastered_path
from podcast_mcp.export.audio import ExportFormatSpec
from podcast_mcp.export.episode import export_episode_deliverables
from podcast_mcp.export.render_record import (
    _ffmpeg_build_tag,
    audio_export_input_digest,
    export_render_path,
    read_export_render,
    write_export_render,
)
from podcast_mcp.models import (
    ChapterMarker,
    CombinedTranscript,
    CombinedUtterance,
    EpisodeProject,
    Track,
    Transcript,
    TranscriptWord,
    save_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import ExportFilesService
from podcast_mcp.util.progress import CancelledProgress

DEFAULT_EXPORT = {
    "wav": True,
    "formats": [{"ext": "mp3", "codec": "libmp3lame", "bitrate_kbps": 128}],
}


def _make_versioned_mock_engine(build_tag: str = "test-ffmpeg-9.1.0") -> MagicMock:
    eng = MagicMock(spec=FFmpegEngine)
    eng.ffmpeg_build_tag = MagicMock(return_value=build_tag)
    eng.supports_encode.return_value = True

    def fake_encode(wav_path: Path, output_path: Path, **kwargs: object) -> Path:
        payload = json.dumps(
            {
                "src": wav_path.read_bytes().decode("latin1"),
                "codec": kwargs.get("codec"),
                "format": kwargs.get("format"),
                "bitrate_kbps": kwargs.get("bitrate_kbps"),
                "sample_rate": kwargs.get("sample_rate"),
                "channels": kwargs.get("channels"),
                "metadata": kwargs.get("metadata"),
                "extra_args": kwargs.get("extra_args"),
                "build": eng.ffmpeg_build_tag(),
            },
            sort_keys=True,
        ).encode("utf-8")
        output_path.write_bytes(payload)
        return output_path

    eng.export_audio.side_effect = fake_encode
    return eng


def _seed_episode(
    tmp_path: Path, *, with_transcripts: bool = True, with_chapters: bool = True
) -> tuple[ProjectWorkspace, Path]:
    project = EpisodeProject.create("ep", str(tmp_path))
    project.ensure_dirs()
    project.tracks = [Track(id="host", label="Host")]
    if with_transcripts:
        project.transcripts = [
            Transcript(
                track_id="host",
                words=[
                    TranscriptWord(text="Hello", start=0.0, end=0.5),
                    TranscriptWord(text="world.", start=0.6, end=1.1),
                ],
            )
        ]
        project.combined_transcript = CombinedTranscript(
            utterances=[
                CombinedUtterance(
                    track_id="host", speaker="Host", start=0.0, end=1.1, text="Hello world."
                )
            ]
        )
    if with_chapters:
        project.chapters = [ChapterMarker(time=0.0, title="Intro")]
    project_file = save_project(project)
    master = mastered_path(project)
    master.parent.mkdir(parents=True, exist_ok=True)
    master.write_bytes(b"RIFF-MASTER-V1")
    mastered_hash_path(project).write_text("master-hash-v1\n", encoding="utf-8")
    return ProjectWorkspace.open(project_file), master


def _mtimes_ns(paths: list[Path]) -> dict[str, int]:
    return {p.name: p.stat().st_mtime_ns for p in paths}


def test_unchanged_rerun_skips_copy_and_encode_and_preserves_mtimes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, master = _seed_episode(tmp_path)
    eng = _make_versioned_mock_engine()
    defaults = {**load_defaults(), "export": DEFAULT_EXPORT}

    first = export_episode_deliverables(ws.project, eng, master, defaults)
    assert [p.name for p in first] == ["ep.wav", "ep.mp3", "ep.md", "ep.srt", "ep.chapters.json"]
    assert eng.export_audio.call_count == 1
    before_bytes = {p.name: p.read_bytes() for p in first}
    before_mtimes = _mtimes_ns(first)

    eng.export_audio.reset_mock()

    def fail_copy(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("shutil.copy should not run when WAV is reused")

    monkeypatch.setattr(shutil, "copy", fail_copy)

    second = export_episode_deliverables(ws.project, eng, master, defaults)

    assert second == first
    eng.export_audio.assert_not_called()
    assert {p.name: p.read_bytes() for p in second} == before_bytes
    assert _mtimes_ns(second) == before_mtimes


def test_per_format_partial_reuse_on_added_format_and_changed_bitrate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, master = _seed_episode(tmp_path, with_transcripts=False, with_chapters=False)
    eng = _make_versioned_mock_engine()
    base_defaults = {**load_defaults(), "export": DEFAULT_EXPORT}

    export_episode_deliverables(ws.project, eng, master, base_defaults)
    wav_mtime = (ws.project.export_dir() / "ep.wav").stat().st_mtime_ns
    mp3_mtime = (ws.project.export_dir() / "ep.mp3").stat().st_mtime_ns
    assert eng.export_audio.call_count == 1

    # Add flac: wav and mp3 stay untouched, only flac is encoded.
    eng.export_audio.reset_mock()
    monkeypatch.setattr(
        shutil,
        "copy",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("wav should be reused")),
    )
    added_defaults = {
        **load_defaults(),
        "export": {
            "wav": True,
            "formats": [
                {"ext": "mp3", "codec": "libmp3lame", "bitrate_kbps": 128},
                {"ext": "flac", "codec": "flac"},
            ],
        },
    }
    second = export_episode_deliverables(ws.project, eng, master, added_defaults)
    assert [p.name for p in second] == ["ep.wav", "ep.mp3", "ep.flac"]
    assert eng.export_audio.call_count == 1
    assert eng.export_audio.call_args.kwargs["codec"] == "flac"
    assert (ws.project.export_dir() / "ep.wav").stat().st_mtime_ns == wav_mtime
    assert (ws.project.export_dir() / "ep.mp3").stat().st_mtime_ns == mp3_mtime

    # Change mp3 bitrate: wav and flac stay untouched, only mp3 is re-encoded.
    flac_mtime = (ws.project.export_dir() / "ep.flac").stat().st_mtime_ns
    eng.export_audio.reset_mock()
    bitrate_defaults = {
        **load_defaults(),
        "export": {
            "wav": True,
            "formats": [
                {"ext": "mp3", "codec": "libmp3lame", "bitrate_kbps": 192},
                {"ext": "flac", "codec": "flac"},
            ],
        },
    }
    third = export_episode_deliverables(ws.project, eng, master, bitrate_defaults)
    assert [p.name for p in third] == ["ep.wav", "ep.mp3", "ep.flac"]
    assert eng.export_audio.call_count == 1
    assert eng.export_audio.call_args.kwargs["bitrate_kbps"] == 192
    assert (ws.project.export_dir() / "ep.wav").stat().st_mtime_ns == wav_mtime
    assert (ws.project.export_dir() / "ep.flac").stat().st_mtime_ns == flac_mtime


def test_invalidation_triggers_rerender_cleanly(tmp_path: Path) -> None:
    ws, master = _seed_episode(tmp_path, with_transcripts=False, with_chapters=False)
    eng = _make_versioned_mock_engine()
    defaults = {**load_defaults(), "export": DEFAULT_EXPORT}

    def export_and_count() -> int:
        eng.export_audio.reset_mock()
        export_episode_deliverables(ws.project, eng, master, defaults)
        return eng.export_audio.call_count

    assert export_and_count() == 1
    assert export_and_count() == 0

    # 1. mastered.wav changed
    master.write_bytes(b"RIFF-MASTER-V2")
    assert export_and_count() == 1
    assert export_and_count() == 0

    # 2. mastered.hash changed (even with unchanged mastered.wav stat)
    mastered_hash_path(ws.project).write_text("master-hash-v2\n", encoding="utf-8")
    assert export_and_count() == 1
    assert export_and_count() == 0

    # 3. project.name changed (changes metadata even when sanitized stem is identical)
    ws.project.name = "ep:1"
    assert export_and_count() == 1
    assert export_and_count() == 0
    ws.project.name = "ep/1"
    assert export_and_count() == 1
    assert export_and_count() == 0

    # 4. export config changed (channels)
    defaults = {
        **load_defaults(),
        "export": {
            "wav": True,
            "formats": [{"ext": "mp3", "codec": "libmp3lame", "bitrate_kbps": 128, "channels": 1}],
        },
    }
    assert export_and_count() == 1
    assert export_and_count() == 0

    # 5. destination file deleted on disk
    (ws.project.export_dir() / "ep_1.mp3").unlink()
    assert export_and_count() == 1
    assert export_and_count() == 0

    # 6. destination file tampered (size changed)
    (ws.project.export_dir() / "ep_1.mp3").write_bytes(b"tampered")
    assert export_and_count() == 1
    assert export_and_count() == 0

    # 7. destination file mtime changed only
    mp3_path = ws.project.export_dir() / "ep_1.mp3"
    st = mp3_path.stat()
    os.utime(mp3_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    assert export_and_count() == 1
    assert export_and_count() == 0

    # 8. destination file rewritten in place keeping size and mtime (ctime_ns catches it)
    original_bytes = mp3_path.read_bytes()
    st_before = mp3_path.stat()
    mp3_path.write_bytes(b"X" * len(original_bytes))
    os.utime(mp3_path, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))
    if mp3_path.stat().st_ctime_ns != st_before.st_ctime_ns:
        assert export_and_count() == 1
        assert export_and_count() == 0

    # 9. export_render.json missing or corrupted
    export_render_path(ws.project).unlink()
    assert export_and_count() == 1
    assert export_and_count() == 0

    export_render_path(ws.project).write_text("{corrupt", encoding="utf-8")
    assert export_and_count() == 1
    assert export_and_count() == 0

    # 10. FFmpeg build tag changed
    eng.ffmpeg_build_tag.return_value = "test-ffmpeg-9.2.0"
    assert export_and_count() == 1
    assert export_and_count() == 0


def test_malformed_optional_reuse_fields_do_not_break_read_and_force_reencode(
    tmp_path: Path,
) -> None:
    ws, master = _seed_episode(tmp_path, with_transcripts=False, with_chapters=False)
    eng = _make_versioned_mock_engine()
    defaults = {**load_defaults(), "export": DEFAULT_EXPORT}
    export_episode_deliverables(ws.project, eng, master, defaults)

    record_path = export_render_path(ws.project)
    raw = json.loads(record_path.read_text(encoding="utf-8"))
    raw["audio_inputs"] = ["not-a-dict"]
    raw["audio_ctimes"] = {"ep.wav": True}
    record_path.write_text(json.dumps(raw), encoding="utf-8")

    # Core record stays readable for ExportFilesService, while reuse metadata is discarded.
    parsed = read_export_render(ws.project)
    assert parsed is not None
    assert "audio_inputs" not in parsed
    assert "audio_ctimes" not in parsed

    eng.export_audio.reset_mock()
    export_episode_deliverables(ws.project, eng, master, defaults)
    assert eng.export_audio.call_count == 1


def test_non_audio_chapter_edit_reuses_audio_updates_head_and_rewrites_only_chapters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.mcp.tools.document import submit_document_command_tool

    ws, master = _seed_episode(tmp_path)
    eng = _make_versioned_mock_engine()
    defaults = {**load_defaults(), "export": DEFAULT_EXPORT}

    first = export_episode_deliverables(ws.project, eng, master, defaults)
    before_mtimes = _mtimes_ns(first)

    submit_document_command_tool(str(ws.path), "AddChapter", {"time": 1.0, "title": "Topic 1"})
    ws = ProjectWorkspace.open(ws.path)
    new_head = ws.project.history.edit_head_id()

    eng.export_audio.reset_mock()
    monkeypatch.setattr(
        shutil,
        "copy",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("wav should be reused")),
    )

    second = export_episode_deliverables(ws.project, eng, master, defaults)

    assert second == first
    eng.export_audio.assert_not_called()
    after_mtimes = _mtimes_ns(second)
    for name in ("ep.wav", "ep.mp3", "ep.md", "ep.srt"):
        assert after_mtimes[name] == before_mtimes[name]
    assert json.loads((ws.project.export_dir() / "ep.chapters.json").read_text("utf-8"))[
        "chapters"
    ] == [
        {"startTime": 0, "title": "Intro"},
        {"startTime": 1, "title": "Topic 1"},
    ]
    record = read_export_render(ws.project)
    assert record is not None
    assert record["edit_head_id"] == new_head
    listed = {f.id: f.current for f in ExportFilesService(ws).list()}
    assert listed["ep.wav"] is True
    assert listed["ep.mp3"] is True
    assert listed["ep.chapters.json"] is True


def test_duplicate_destination_specs_always_rerender_both(tmp_path: Path) -> None:
    ws, master = _seed_episode(tmp_path, with_transcripts=False, with_chapters=False)
    eng = _make_versioned_mock_engine()
    defaults = {
        **load_defaults(),
        "export": {"wav": False, "formats": [{"ext": "flac"}, {"ext": "flac"}]},
    }

    export_episode_deliverables(ws.project, eng, master, defaults)
    assert eng.export_audio.call_count == 2
    eng.export_audio.reset_mock()
    export_episode_deliverables(ws.project, eng, master, defaults)
    assert eng.export_audio.call_count == 2


def test_cancel_check_raises_even_when_all_deliverables_reused(tmp_path: Path) -> None:
    ws, master = _seed_episode(tmp_path)
    eng = _make_versioned_mock_engine()
    defaults = {**load_defaults(), "export": DEFAULT_EXPORT}

    export_episode_deliverables(ws.project, eng, master, defaults)
    eng.export_audio.reset_mock()

    with pytest.raises(CancelledProgress, match=ENCODE_CANCELLED):
        export_episode_deliverables(ws.project, eng, master, defaults, cancel_check=lambda: True)

    eng.export_audio.assert_not_called()


def test_reaps_orphan_partials_when_all_deliverables_reused(tmp_path: Path) -> None:
    ws, master = _seed_episode(tmp_path, with_transcripts=False, with_chapters=False)
    eng = _make_versioned_mock_engine()
    defaults = {**load_defaults(), "export": DEFAULT_EXPORT}

    export_episode_deliverables(ws.project, eng, master, defaults)
    orphan = ws.project.export_dir() / f"ep.9999.{'b' * 32}.partial.mp3"
    orphan.write_bytes(b"stale-partial")

    eng.export_audio.reset_mock()
    export_episode_deliverables(ws.project, eng, master, defaults)

    eng.export_audio.assert_not_called()
    assert not orphan.exists()


def test_write_export_render_carries_forward_audio_inputs_only_for_unchanged_files(
    tmp_path: Path,
) -> None:
    project = EpisodeProject.create("ep", str(tmp_path))
    export_dir = project.export_dir()
    export_dir.mkdir(parents=True, exist_ok=True)
    wav, mp3, m4a = export_dir / "ep.wav", export_dir / "ep.mp3", export_dir / "ep.m4a"
    wav.write_bytes(b"WAV")
    mp3.write_bytes(b"MP3")
    write_export_render(
        project,
        "head-1",
        [wav, mp3],
        audio_inputs={"ep.wav": "digest-wav", "ep.mp3": "digest-mp3"},
    )

    # Rewrite mp3 before merging m4a at same head: wav keeps its digest, mp3 is dropped.
    mp3.write_bytes(b"MP3-MODIFIED")
    m4a.write_bytes(b"M4A")
    write_export_render(project, "head-1", [m4a], audio_inputs={"ep.m4a": "digest-m4a"})

    record = read_export_render(project)
    assert record is not None
    assert record["audio_inputs"] == {"ep.wav": "digest-wav", "ep.m4a": "digest-m4a"}
    assert set(record["files"]) == {"ep.wav", "ep.m4a"}


def test_unversioned_mock_engine_never_reuses_encoded_formats(tmp_path: Path) -> None:
    ws, master = _seed_episode(tmp_path, with_transcripts=False, with_chapters=False)
    mock_eng = MagicMock()
    mock_eng.export_audio.side_effect = lambda _src, out, **_k: out.write_bytes(b"MP3") or out
    defaults = {**load_defaults(), "export": DEFAULT_EXPORT}

    spec_mp3 = ExportFormatSpec(ext="mp3", codec="libmp3lame", bitrate_kbps=128)
    assert (
        audio_export_input_digest(
            ws.project, mock_eng, master, spec_mp3, metadata={"title": "ep", "album": "ep"}
        )
        is None
    )

    export_episode_deliverables(ws.project, mock_eng, master, defaults)
    assert mock_eng.export_audio.call_count == 1
    export_episode_deliverables(ws.project, mock_eng, master, defaults)
    assert mock_eng.export_audio.call_count == 2

    spec_mock = MagicMock(spec=FFmpegEngine)
    assert _ffmpeg_build_tag(spec_mock) is None


def test_ffmpeg_build_tag_in_process_and_unresolvable(monkeypatch: pytest.MonkeyPatch) -> None:
    import podcast_mcp.export.render_record as render_record
    from podcast_mcp.util.binaries import IN_PROCESS_PAIR, FFmpegPairResolutionError

    in_proc = FFmpegEngine(_admitted_pair=IN_PROCESS_PAIR)
    monkeypatch.setattr(
        render_record, "in_process_identity", lambda: ((9, 1, 0), "9.1.0-test-build")
    )
    assert _ffmpeg_build_tag(in_proc) == "in_process:9.1.0:9.1.0-test-build"

    broken = object.__new__(FFmpegEngine)
    broken.ffmpeg = "/nonexistent/ffmpeg"
    broken.ffprobe = "/nonexistent/ffprobe"
    broken.source = "explicit"
    monkeypatch.setattr(
        render_record,
        "resolve_ffmpeg_pair",
        lambda *_a, **_k: (_ for _ in ()).throw(FFmpegPairResolutionError("missing")),
    )
    assert _ffmpeg_build_tag(broken) is None


def test_real_ffmpeg_reused_deliverables_match_fresh_export_byte_for_byte(tmp_path: Path) -> None:
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")

    fresh_dir = tmp_path / "fresh"
    reuse_dir = tmp_path / "reuse"
    ws_fresh, master_fresh = _seed_episode(fresh_dir)
    ws_reuse, master_reuse = _seed_episode(reuse_dir)
    eng.generate_tone(master_fresh, duration_sec=2.0)
    shutil.copy2(master_fresh, master_reuse)
    defaults = {**load_defaults(), "export": DEFAULT_EXPORT}

    fresh_paths = export_episode_deliverables(ws_fresh.project, eng, master_fresh, defaults)
    reuse_first = export_episode_deliverables(ws_reuse.project, eng, master_reuse, defaults)
    mtimes_before = _mtimes_ns(reuse_first)
    reuse_second = export_episode_deliverables(ws_reuse.project, eng, master_reuse, defaults)

    assert _mtimes_ns(reuse_second) == mtimes_before
    assert [p.name for p in reuse_second] == [p.name for p in fresh_paths]
    for f_path, r_path in zip(fresh_paths, reuse_second, strict=True):
        assert r_path.read_bytes() == f_path.read_bytes()
    assert read_export_render(ws_reuse.project) is not None
