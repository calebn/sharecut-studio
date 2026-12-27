from __future__ import annotations

import json
import math
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from tests.test_video_sound import beep, beep_at, cut_in_half, samples, video_with
from typer.testing import CliRunner

from podcast_mcp.cli.ingest import _parse_speaker_overrides
from podcast_mcp.cli.main import app
from podcast_mcp.engines.ffmpeg import AudioProbe, FFmpegEngine, runtime
from podcast_mcp.engines.ffmpeg.probe import ProbeIncomplete
from podcast_mcp.ingest import consolidate
from podcast_mcp.ingest.consolidate import report_reach_sec
from podcast_mcp.ingest.import_folder import derive_speaker_label, scan_recorder_folder
from podcast_mcp.ingest.manifest import IngestManifest
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import ingest, ingest_listen, video_sound_file
from podcast_mcp.services.media.ingest import (
    IngestService,
    suggest_alignment_for_manifest,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.write_failure import ProjectWriteFailedError


def _write_wav(
    path: Path,
    *,
    duration_sec: float = 0.2,
    sample_rate: int = 48000,
    channels: int = 1,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = max(1, int(duration_sec * sample_rate))
    with wave.open(str(path), "w") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(b"\x00\x00" * frames * channels)
    return path


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("audioJohnSmith11234567890.m4a", "John Smith"),
        ("Jane_Doe-track-2026-01-02.wav", "Jane Doe"),
        ("host-caleb.wav", "Host Caleb"),
        ("guest_recording_raw.flac", "Guest"),
        ("track-2026-01-02.wav", "speaker_1"),
    ],
)
def test_derive_speaker_label_table(filename: str, expected: str) -> None:
    assert derive_speaker_label(filename, fallback_index=1) == expected


def test_scan_skips_mix_file_when_others_exist(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "host.wav")
    _write_wav(audio / "session_mix.wav")
    _write_wav(audio / "combined-output.mp3")
    _write_wav(audio / "host-remix.wav")
    scan = scan_recorder_folder(audio)
    names = {row.filename for row in scan.files}
    assert names == {"host.wav", "host-remix.wav"}
    skipped = {row.filename for row in scan.skipped}
    assert "session_mix.wav" in skipped
    assert "combined-output.mp3" in skipped


def test_scan_keeps_mix_file_when_only_audio(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "stereo-mix.wav")
    scan = scan_recorder_folder(audio)
    assert [row.filename for row in scan.files] == ["stereo-mix.wav"]
    assert scan.skipped == []


def test_scan_skips_hidden_and_detects_vendor_hint(tmp_path: Path) -> None:
    audio = tmp_path / "zoom-export"
    _write_wav(audio / "host.wav")
    _write_wav(audio / ".secret.wav")
    scan = scan_recorder_folder(audio)
    assert [row.filename for row in scan.files] == ["host.wav"]
    assert scan.vendor_hint == "zoom"


def test_scan_duplicate_short_channel_rate_warnings(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "host.wav", duration_sec=1.0, sample_rate=48000, channels=1)
    _write_wav(audio / "host-track.wav", duration_sec=1.0, sample_rate=44100, channels=2)
    _write_wav(audio / "late.wav", duration_sec=0.2, sample_rate=48000, channels=1)
    scan = scan_recorder_folder(audio)
    text = " ".join(scan.warnings)
    assert "duplicate speaker labels" in text
    assert "sample-rate mismatch" in text
    assert "mono and stereo" in text
    assert "late.wav" in text


def test_scan_many_files_warning(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    for i in range(9):
        _write_wav(audio / f"speaker-{i}.wav")
    scan = scan_recorder_folder(audio)
    assert any("9 files" in warning for warning in scan.warnings)


def test_scan_file_count_bound(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "a.wav")
    _write_wav(audio / "b.wav")
    with pytest.raises(ValueError, match="bound is 1"):
        scan_recorder_folder(audio, max_files=1)


def test_scan_duration_bound(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "a.wav")

    class _HugeProbe:
        def probe(self, path: Path, *, untrusted: bool = False) -> AudioProbe:
            assert untrusted is True
            return AudioProbe(
                duration_sec=10_000,
                sample_rate=48000,
                channels=1,
                audio_start_sec=0.0,
                rebases_audio_reads=False,
            )

    with pytest.raises(ValueError, match="exceeds bound"):
        scan_recorder_folder(
            audio,
            engine=_HugeProbe(),  # type: ignore[arg-type]
            max_total_duration_sec=60,
        )


def test_unverified_folder_extent_writes_no_manifest(tmp_path, monkeypatch):
    audio = tmp_path / "rec"
    _write_wav(audio / "host.wav")
    manifest = tmp_path / "ingest.yaml"
    monkeypatch.setattr(
        FFmpegEngine,
        "probe",
        lambda *_args, **_kwargs: AudioProbe(
            700002,
            48000,
            1,
            duration_estimated=True,
            audio_start_sec=0.0,
            rebases_audio_reads=False,
        ),
    )
    with pytest.raises(ValueError, match="could be read as audio"):
        scan_recorder_folder(audio)
    with pytest.raises(ValueError, match="could be read as audio"):
        IngestService.import_recorder_folder(audio, out_manifest=manifest)
    assert not manifest.exists()


def test_scan_refuses_symlink_escape(tmp_path: Path) -> None:
    outside = _write_wav(tmp_path / "secret.wav")
    audio = tmp_path / "rec"
    audio.mkdir()
    (audio / "escape.wav").symlink_to(outside)
    with pytest.raises(ValueError, match="symlink escapes"):
        scan_recorder_folder(audio)


def test_scan_accepts_relative_recorder_folder(tmp_path: Path, monkeypatch) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "host.wav")
    monkeypatch.chdir(tmp_path)
    result = scan_recorder_folder(Path("rec"))
    assert result.files[0].filename == "host.wav"


def test_scan_accepts_literal_tilde_recorder_folder(tmp_path: Path, monkeypatch) -> None:
    audio = tmp_path / "~nobody-local"
    _write_wav(audio / "host.wav")
    monkeypatch.chdir(tmp_path)
    result = scan_recorder_folder(Path("~nobody-local"))
    assert result.files[0].filename == "host.wav"


def test_scan_missing_dir(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not a readable directory"):
        scan_recorder_folder(tmp_path / "missing")


def test_scan_empty_folder(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    audio.mkdir()
    with pytest.raises(ValueError, match="no audio or video files"):
        scan_recorder_folder(audio)


def test_scan_skips_directory_with_audio_suffix(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    (audio / "nested.wav").mkdir(parents=True)
    _write_wav(audio / "host.wav")
    scan = scan_recorder_folder(audio)
    assert [row.filename for row in scan.files] == ["host.wav"]


def test_scan_list_dir_oserror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    audio = tmp_path / "rec"
    audio.mkdir()
    real_iterdir = Path.iterdir
    calls = {"n": 0}

    def _flaky(self: Path) -> object:
        if self == audio:
            calls["n"] += 1
            if calls["n"] > 1:
                raise OSError("denied")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky)
    with pytest.raises(ValueError, match="cannot read directory"):
        scan_recorder_folder(audio)


def test_scan_resolve_oserror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "host.wav")
    real_resolve = Path.resolve

    def _boom(self: Path, strict: bool = False) -> Path:
        if self.name == "host.wav":
            raise OSError("bad link")
        return real_resolve(self)

    monkeypatch.setattr(Path, "resolve", _boom)
    with pytest.raises(ValueError, match="cannot resolve"):
        scan_recorder_folder(audio)


def test_scan_unreadable_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    audio = tmp_path / "rec"
    audio.mkdir()

    def _denied(self: Path) -> list[Path]:
        raise OSError("denied")

    monkeypatch.setattr(Path, "iterdir", _denied)
    with pytest.raises(ValueError, match="not a readable directory"):
        scan_recorder_folder(audio)


def test_scan_even_count_short_file_median(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "long.wav", duration_sec=1.0)
    _write_wav(audio / "late.wav", duration_sec=0.2)
    scan = scan_recorder_folder(audio)
    assert any("late.wav" in warning for warning in scan.warnings)


def test_import_writes_loadable_manifest(tmp_path: Path) -> None:
    audio = tmp_path / "riverside-room"
    _write_wav(audio / "audioJohnSmith11234567890.wav")
    _write_wav(audio / "Jane_Doe-track-2026-01-02.wav")
    dest = tmp_path / "episode" / "ingest.yaml"
    report = IngestService.import_recorder_folder(audio, out_manifest=dest)
    assert report.written is True
    assert dest.is_file()
    assert report.vendor_hint == "riverside"
    labels = {row["speaker_label"] for row in report.files}
    assert labels == {"John Smith", "Jane Doe"}
    manifest = IngestManifest.load(dest)
    assert manifest.reference_speaker_name() in labels
    assert all(sp.session_start_in_file_sec is None for sp in manifest.speakers)
    assert manifest.align_anchors == []
    assert {src for sp in manifest.speakers for src in sp.sources} == {
        "audioJohnSmith11234567890.wav",
        "Jane_Doe-track-2026-01-02.wav",
    }


def test_import_dry_run_writes_nothing(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "host.wav")
    dest = tmp_path / "ingest.yaml"
    report = IngestService.import_recorder_folder(audio, out_manifest=dest, dry_run=True)
    assert report.written is False
    assert report.dry_run is True
    assert not dest.exists()


def test_import_uniquifies_duplicate_labels(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "host.wav")
    _write_wav(audio / "host-track.wav")
    dest = tmp_path / "ingest.yaml"
    report = IngestService.import_recorder_folder(audio, out_manifest=dest)
    labels = [row["speaker_label"] for row in report.files]
    assert "Host" in labels
    assert "Host 2" in labels
    assert not any("duplicate speaker labels" in w for w in report.warnings)
    manifest = IngestManifest.load(dest)
    assert {sp.name for sp in manifest.speakers} == {"Host", "Host 2"}


def test_import_same_explicit_label_merges_takes_in_file_order(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "A.wav")
    _write_wav(audio / "B.wav")
    _write_wav(audio / "guest.wav")
    dest = tmp_path / "ingest.yaml"
    report = IngestService.import_recorder_folder(
        audio,
        out_manifest=dest,
        speakers_override={"A.wav": "Vicky", "B.wav": "Vicky"},
    )
    by_file = {row["filename"]: row["speaker_label"] for row in report.files}
    assert by_file["A.wav"] == "Vicky"
    assert by_file["B.wav"] == "Vicky"
    manifest = IngestManifest.load(dest)
    vicky = [sp for sp in manifest.speakers if sp.name == "Vicky"]
    assert len(vicky) == 1
    assert vicky[0].sources == ["A.wav", "B.wav"]
    assert not any(sp.name == "Vicky 2" for sp in manifest.speakers)


def test_import_scan_label_colliding_with_explicit_label_is_suffixed(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "host.wav")
    _write_wav(audio / "take2.wav")
    dest = tmp_path / "ingest.yaml"
    IngestService.import_recorder_folder(
        audio, out_manifest=dest, speakers_override={"take2.wav": "Host"}
    )
    manifest = IngestManifest.load(dest)
    assert {sp.name: sp.sources for sp in manifest.speakers} == {
        "Host": ["take2.wav"],
        "Host 2": ["host.wav"],
    }


def test_import_speaker_override_by_stem(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "host-caleb.wav")
    dest = tmp_path / "ingest.yaml"
    report = IngestService.import_recorder_folder(
        audio,
        out_manifest=dest,
        speakers_override={"host-caleb": "Caleb"},
    )
    assert report.files[0]["speaker_label"] == "Caleb"


def test_import_speaker_override(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "host-caleb.wav")
    dest = tmp_path / "ingest.yaml"
    report = IngestService.import_recorder_folder(
        audio,
        out_manifest=dest,
        speakers_override={"host-caleb.wav": "Caleb"},
    )
    assert report.files[0]["speaker_label"] == "Caleb"
    manifest = IngestManifest.load(dest)
    assert manifest.speakers[0].name == "Caleb"


def test_import_refuses_tests_fixtures_write(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "host.wav")
    dest = tmp_path / "tests" / "fixtures" / "ingest.yaml"
    dest.parent.mkdir(parents=True)
    with pytest.raises(ValueError, match="tests/fixtures"):
        IngestService.import_recorder_folder(audio, out_manifest=dest)


def test_import_refuses_tests_fixtures_parent_write(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "host.wav")
    dest = tmp_path / "tests" / "fixtures" / "nested" / "ingest.yaml"
    dest.parent.mkdir(parents=True)
    with pytest.raises(ValueError, match="tests/fixtures"):
        IngestService.import_recorder_folder(audio, out_manifest=dest)


def test_import_warns_on_overwrite(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "host.wav")
    dest = tmp_path / "ingest.yaml"
    dest.write_text("old", encoding="utf-8")
    report = IngestService.import_recorder_folder(audio, out_manifest=dest)
    assert any("overwriting existing manifest" in w for w in report.warnings)


def test_import_refuses_manifest_symlink(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "host.wav")
    real = tmp_path / "real.yaml"
    dest = audio / "ingest.yaml"
    dest.symlink_to(real)
    with pytest.raises(ValueError, match="symlink"):
        IngestService.import_recorder_folder(audio, out_manifest=dest)


def test_import_prefers_host_reference_speaker(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "guest.wav")
    _write_wav(audio / "host.wav")
    dest = tmp_path / "ingest.yaml"
    report = IngestService.import_recorder_folder(audio, out_manifest=dest)
    manifest = IngestManifest.load(dest)
    assert manifest.reference_speaker_name() == "Host"
    assert report.files[0]["speaker_label"] in {"Guest", "Host"}


def test_import_host_token_not_substring_of_ghost(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "ghost.wav")
    _write_wav(audio / "host.wav")
    dest = tmp_path / "ingest.yaml"
    IngestService.import_recorder_folder(audio, out_manifest=dest)
    manifest = IngestManifest.load(dest)
    assert manifest.reference_speaker_name() == "Host"


def test_import_host_token_splits_spaces_and_camel_case(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "ghost.wav")
    _write_wav(audio / "Host Track.wav")
    dest = tmp_path / "ingest.yaml"
    IngestService.import_recorder_folder(audio, out_manifest=dest)
    assert IngestManifest.load(dest).reference_speaker_name() == "Host"

    dest2 = tmp_path / "ingest2.yaml"
    audio2 = tmp_path / "rec2"
    _write_wav(audio2 / "aaa-guest.wav")
    _write_wav(audio2 / "HostCaleb.wav")
    IngestService.import_recorder_folder(audio2, out_manifest=dest2)
    assert IngestManifest.load(dest2).reference_speaker_name() == "Host Caleb"


def test_import_rejects_empty_speaker_override(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "host.wav")
    with pytest.raises(ValueError, match="non-empty"):
        IngestService.import_recorder_folder(
            audio,
            speakers_override={"host.wav": "  "},
        )


def test_import_cli_human_vendor_and_skip(tmp_path: Path) -> None:
    audio = tmp_path / "zoom-room"
    _write_wav(audio / "host.wav")
    _write_wav(audio / "session_mix.wav")
    result = CliRunner().invoke(app, ["ingest", "import", str(audio)])
    assert result.exit_code == 0, result.output
    assert "Vendor hint: zoom" in result.output
    assert "skipped: session_mix.wav" in result.output
    assert "Wrote" in result.output
    assert (audio / "ingest.yaml").is_file()


def test_names_that_differ_only_in_how_they_are_written_get_numbers(tmp_path: Path) -> None:
    folder = tmp_path / "rec"
    # On a Mac the accent of a file name can be a sign of its own.
    for name in ("AVA.wav", "Ava_audio.wav", "Jos\u00e9.wav", "Jose\u0301_audio.wav"):
        _write_wav(folder / name)
    report = IngestService.import_recorder_folder(folder, dry_run=True)
    labels = [row["speaker_label"] for row in report.files]
    assert labels[:2] == ["AVA", "Ava 2"]
    assert sorted(labels[2:]) == ["Jos\u00e9", "Jos\u00e9 2"]
    assert scan_recorder_folder(folder).warnings == ["duplicate speaker labels: Ava, Jos\u00e9"]


def test_parse_speaker_overrides_rejects_empty_parts() -> None:
    with pytest.raises(Exception, match="filename=Name"):
        _parse_speaker_overrides(["=Name"])
    with pytest.raises(Exception, match="filename=Name"):
        _parse_speaker_overrides(["file="])
    assert _parse_speaker_overrides(None) == {}


def test_import_cli_bad_speaker(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "host.wav")
    result = CliRunner().invoke(
        app,
        ["ingest", "import", str(audio), "--speaker", "not-a-pair"],
    )
    assert result.exit_code != 0


def test_import_cli_json(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "host.wav")
    dest = tmp_path / "out.yaml"
    result = CliRunner().invoke(
        app,
        ["ingest", "import", str(audio), "--out", str(dest), "--json"],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["written"] is True
    assert Path(payload["out_manifest"]).is_file()


def test_import_cli_speaker_and_dry_run(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "host.wav")
    dest = tmp_path / "ingest.yaml"
    result = CliRunner().invoke(
        app,
        [
            "ingest",
            "import",
            str(audio),
            "--out",
            str(dest),
            "--speaker",
            "host.wav=Alex",
            "--dry-run",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Alex" in result.output
    assert "Dry run" in result.output
    assert not dest.exists()


def test_ingest_import_folder_mcp(tmp_path: Path) -> None:
    audio = tmp_path / "zencastr-drop"
    _write_wav(audio / "host-caleb.wav")
    dest = tmp_path / "ingest.yaml"
    out = mcp_server.ingest_import_folder_tool(
        str(audio),
        out_manifest=str(dest),
        speakers_override={"host-caleb.wav": "Caleb"},
    )
    data = json.loads(out)
    assert data["written"] is True
    assert data["vendor_hint"] == "zencastr"
    assert data["files"][0]["speaker_label"] == "Caleb"
    manifest = IngestManifest.load(dest)
    assert manifest.speakers[0].name == "Caleb"


def test_a_file_that_is_no_audio_is_left_out_and_named(tmp_path: Path) -> None:
    audio = tmp_path / "rec"
    _write_wav(audio / "host.wav")
    (audio / "notes.wav").write_text("hello, not audio")
    scan = scan_recorder_folder(audio)
    assert [row.filename for row in scan.files] == ["host.wav"]
    assert [row.filename for row in scan.skipped] == ["notes.wav"]
    assert "could not be opened or read as audio: notes.wav" in scan.warnings
    (audio / "host.wav").unlink()
    with pytest.raises(ValueError, match="could be read as audio"):
        scan_recorder_folder(audio)


def test_a_folder_with_only_videos_gives_a_track_for_each(tmp_path: Path) -> None:
    folder = tmp_path / "rec"
    video_with(folder / "riverside_ava_raw-video.mp4", beep(2.0, at=0.5))
    video_with(folder / "Ben.mov", beep(2.0), beep(2.0), codec="pcm_s16le")
    video_with(folder / "wide.mp4")
    report = IngestService.import_recorder_folder(folder)
    assert [(row["filename"], row["speaker_label"]) for row in report.files] == [
        ("Ben.mov", "Ben"),
        ("riverside_ava_raw-video.mp4", "Ava"),
    ]
    assert "no sound in: wide.mp4" in report.warnings
    assert "Ben.mov has 2 sound tracks, and ShareCut uses number 1." in report.warnings

    root = tmp_path / "ep"
    ws = ProjectWorkspace.open(save_project(EpisodeProject.create("Ep", str(root))))
    service = IngestService(ws)
    manifest = IngestManifest.load(folder / "ingest.yaml")
    service.apply_consolidated_tracks(service.consolidate_to_dialogue_tracks(manifest, folder))
    tracks = ProjectWorkspace.open(ws.path).project.tracks
    assert [track.media.path for track in tracks if track.media] == ["raw/ben.wav", "raw/ava.wav"]


def test_a_video_beside_audio_files_is_a_camera(tmp_path: Path) -> None:
    folder = tmp_path / "rec"
    _write_wav(folder / "ava_audio.wav")
    for name in ("ava_video.mp4", "Ben.mp4"):
        video_with(folder / name, beep(2.0))
    report = IngestService.import_recorder_folder(folder, dry_run=True)
    assert [row["filename"] for row in report.files] == ["ava_audio.wav"]
    assert [row["filename"] for row in report.skipped] == ["ava_video.mp4", "Ben.mp4"]
    assert report.warnings == [
        "left out as cameras, because the folder has audio files: ava_video.mp4, Ben.mp4. For "
        "someone who has no audio file here, name the person of the video: "
        '--speaker "ava_video.mp4=Name"'
    ]
    named = IngestService.import_recorder_folder(
        folder, dry_run=True, speakers_override={"Ben": "Benedict"}
    )
    assert [row["speaker_label"] for row in named.files] == ["Ava", "Benedict"]
    assert [row["filename"] for row in named.skipped] == ["ava_video.mp4"]


def test_a_folder_whose_videos_are_all_silent_has_nothing_to_import(tmp_path: Path) -> None:
    video_with(tmp_path / "rec" / "wide.mp4")
    with pytest.raises(CodedValueError, match="no file with sound found") as caught:
        scan_recorder_folder(tmp_path / "rec")
    assert caught.value.code == "ingest_no_audio_files"


def test_a_stem_names_the_audio_file_and_not_the_camera_beside_it(tmp_path: Path) -> None:
    folder = tmp_path / "rec"
    _write_wav(folder / "caleb.wav")
    video_with(folder / "caleb.mp4", beep(2.0))
    report = IngestService.import_recorder_folder(
        folder, dry_run=True, speakers_override={"caleb": "Caleb"}
    )
    assert [(row["filename"], row["speaker_label"]) for row in report.files] == [
        ("caleb.wav", "Caleb")
    ]
    both = IngestService.import_recorder_folder(
        folder, dry_run=True, speakers_override={"caleb.mp4": "Second"}
    )
    assert [row["filename"] for row in both.files] == ["caleb.mp4", "caleb.wav"]


def test_a_link_out_of_the_folder_is_refused_only_where_it_would_be_used(tmp_path: Path) -> None:
    folder = tmp_path / "rec"
    _write_wav(folder / "caleb.wav")
    outside = video_with(tmp_path / "elsewhere" / "big.mp4", beep(2.0))
    (folder / "big.mp4").symlink_to(outside)
    scan = scan_recorder_folder(folder)
    assert [row.filename for row in scan.files] == ["caleb.wav"]
    assert [row.filename for row in scan.skipped] == ["big.mp4"]
    for named in (["big.mp4"], []):
        if not named:  # alone in the folder its sound would be used
            (folder / "caleb.wav").unlink()
        with pytest.raises(CodedValueError, match=r"symlink escapes recorder folder: big\.mp4"):
            scan_recorder_folder(folder, named=named)


def test_a_video_that_cannot_be_read_is_left_out(tmp_path: Path) -> None:
    folder = tmp_path / "rec"
    video_with(folder / "Ava.mp4", beep(2.0))
    (folder / "Ben.mp4").write_bytes((folder / "Ava.mp4").read_bytes()[:4000])
    report = IngestService.import_recorder_folder(folder, dry_run=True)
    assert [row["filename"] for row in report.files] == ["Ava.mp4"]
    assert [row["filename"] for row in report.skipped] == ["Ben.mp4"]
    assert report.warnings == ["could not be opened or read as audio: Ben.mp4"]
    (folder / "Ava.mp4").unlink()
    with pytest.raises(CodedValueError, match=r"could be read as audio: Ben\.mp4$"):
        scan_recorder_folder(folder)


def _speakers(**sources: str) -> IngestManifest:
    return IngestManifest.model_validate(
        {"speakers": [{"name": name, "sources": [path]} for name, path in sources.items()]}
    )


def test_a_folder_import_takes_the_sound_of_a_video_like_every_other_way(tmp_path: Path) -> None:
    folder = tmp_path / "rec"
    hole = ("-af", "asetpts=PTS+gt(T\\,0.5)*0.5/TB")
    main = ("-disposition:a:0", "0", "-disposition:a:1", "default")
    video_with(folder / "late.mp4", beep(3.0), late=0.7)
    video_with(folder / "hole.mkv", beep(3.0), codec="flac", extra=hole)
    video_with(folder / "two.mkv", beep(3.0), beep(3.0, at=2.0), codec="flac", extra=main)
    whole = video_with(tmp_path / "whole.mkv", beep(3.0, 48_000, 2), codec="flac")
    (folder / "cut.mkv").write_bytes(cut_in_half(whole))
    ws = ProjectWorkspace.open(save_project(EpisodeProject.create("Ep", str(tmp_path / "ep"))))
    service = IngestService(ws)
    manifest = _speakers(Late="late.mp4", Hole="hole.mkv", Two="two.mkv", Cut="cut.mkv")

    result = service.consolidate_to_dialogue_tracks(manifest, folder)
    beeps = {name: beep_at(samples(wav), 48_000) for name, wav in result.speaker_tracks.items()}
    assert beeps == {
        "Late": pytest.approx(1.7, abs=0.002),
        "Hole": pytest.approx(1.5, abs=0.002),
        "Two": pytest.approx(2.0, abs=0.002),
        "Cut": pytest.approx(1.0, abs=0.002),
    }
    assert FFmpegEngine().probe(result.speaker_tracks["Late"]).sample_fmt == "s32"
    applied = service.apply_consolidated_tracks(result)
    assert applied.warnings[0] == "two.mkv has 2 sound tracks, and ShareCut uses number 2."
    assert applied.warnings[1].startswith("The sound of cut.mkv stops at 0:0")

    trimmed = service.consolidate_to_dialogue_tracks(
        _speakers(Late="late.mp4"), folder, extract_start_sec=0.5, extract_duration_sec=2.0
    ).speaker_tracks["Late"]
    assert beep_at(samples(trimmed), 48_000) == pytest.approx(1.2, abs=0.002)
    assert FFmpegEngine().probe(trimmed).sample_fmt == "s32"
    assert not list((ws.path.parent / "raw").glob(".*"))


def test_the_offsets_of_an_ingest_are_measured_in_the_sound_that_it_takes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "rec"
    _write_wav(folder / "ann.wav", duration_sec=2.0)
    video_with(folder / "late.mp4", beep(2.0), late=0.7)
    manifest = _speakers(Ann="ann.wav", Late="late.mp4")
    heard: dict[str, list[float]] = {}

    def listen(way: str, path: Path) -> None:
        heard.setdefault(way, []).append(beep_at(samples(path), 8000))

    def offsets(groups: list[tuple[str, list[Path]]], **_given: object) -> dict[str, object]:
        listen("report", next(paths[0] for name, paths in groups if name == "Late"))
        return {}

    def suggested(_manifest: object, _dir: object, **given: object) -> str:
        ((_name, path),) = given["guests"]  # type: ignore[misc]
        listen("suggest", path)
        return "done"

    monkeypatch.setattr("podcast_mcp.ingest.consolidate.cross_speaker_offsets", offsets)
    monkeypatch.setattr(
        "podcast_mcp.services.media.ingest._suggest_alignment_for_manifest", suggested
    )
    assert suggest_alignment_for_manifest(manifest, folder) == "done"
    written = folder / "ingest.yaml"
    written.write_text(json.dumps(manifest.model_dump(exclude_none=True)))
    argv = ["ingest", "report", "--audio-dir", str(folder), "--manifest", str(written)]
    result = CliRunner().invoke(app, argv)
    assert result.exit_code == 0, result.output
    assert str(folder / "late.mp4") in result.output
    assert heard == {
        "suggest": [pytest.approx(1.7, abs=0.002)],
        "report": [pytest.approx(1.7, abs=0.002)],
    }


def test_a_video_whose_header_has_no_length_is_not_called_damaged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # As a browser writes one, or a recorder that crashed.
    folder = tmp_path / "rec"
    video_with(folder / "Ava.mkv", beep(3.0), codec="flac", late=0.5, extra=("-live", "1"))
    header = FFmpegEngine().probe_video_json(folder / "Ava.mkv")["format"]
    assert "duration" not in header
    report = IngestService.import_recorder_folder(folder, dry_run=True)
    assert [(row["filename"], row["duration_sec"]) for row in report.files] == [
        ("Ava.mkv", pytest.approx(3.5, abs=0.01))
    ]
    assert report.warnings == []

    def fails(_self: object, path: Path) -> dict[str, object]:
        raise ProbeIncomplete(f"ffprobe failed to execute for {path.name}")

    video_with(folder / "Ben.mp4", beep(2.0))
    whole = FFmpegEngine.probe_video_json
    monkeypatch.setattr(
        FFmpegEngine,
        "probe_video_json",
        lambda self, path: fails(self, path) if path.stem == "Ben" else whole(self, path),
    )
    report = IngestService.import_recorder_folder(folder, dry_run=True)
    assert report.warnings == ["left out: couldn't be checked: Ben.mp4. Try again"]
    assert [row["filename"] for row in report.skipped] == ["Ben.mp4"]
    (folder / "Ava.mkv").unlink()
    with pytest.raises(CodedValueError, match=r"couldn't be checked: Ben\.mp4\. Try again$"):
        scan_recorder_folder(folder)


def _new_ingest(tmp_path: Path) -> IngestService:
    project = EpisodeProject.create("Ep", str(tmp_path / "ep"))
    return IngestService(ProjectWorkspace.open(save_project(project)))


def test_whole_videos_need_their_sound_once_on_the_disk_and_a_part_of_it_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "rec"
    video_with(folder / "Ava.mov", beep(4.0), codec="pcm_s16le")
    service, manifest = _new_ingest(tmp_path), _speakers(Ava="Ava.mov")
    sound = 4 * 48_000 * 2
    cut: list[Path] = []
    whole = FFmpegEngine.extract_segment

    def extract(self: FFmpegEngine, src: Path, *args: Any, **given: Any) -> Path:
        cut.append(src)
        return whole(self, src, *args, **given)

    monkeypatch.setattr(FFmpegEngine, "extract_segment", extract)
    monkeypatch.setattr(video_sound_file, "free_bytes", lambda _folder: round(1.4 * sound))
    done = service.consolidate_to_dialogue_tracks(manifest, folder)
    assert cut == [] and beep_at(samples(done.speaker_tracks["Ava"]), 48_000) == 1.0
    part = {"extract_start_sec": 0.5}
    service.consolidate_to_dialogue_tracks(manifest, folder, **part, extract_duration_sec=1.0)
    assert len(cut) == 1
    with pytest.raises(ProjectWriteFailedError, match="There isn't enough disk space"):
        service.consolidate_to_dialogue_tracks(manifest, folder, **part)
    # The one file of two people is moved for the last of them only.
    monkeypatch.setattr(video_sound_file, "free_bytes", lambda _folder: round(2.1 * sound))
    both = service.consolidate_to_dialogue_tracks(_speakers(Ava="Ava.mov", Ben="Ava.mov"), folder)
    assert len(cut) == 2
    ava, ben = (samples(both.speaker_tracks[name]) for name in ("Ava", "Ben"))
    assert np.array_equal(ava, ben)
    assert not list((tmp_path / "ep" / "raw").glob(".*"))


@pytest.mark.parametrize("fails_in", ["probe", "publish"])
def test_a_consolidate_that_fails_takes_back_every_file_that_it_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails_in: str
) -> None:
    folder = tmp_path / "rec"
    for name in ("Ava", "Ben", "Cleo"):
        video_with(folder / f"{name}.mov", beep(1.0, at=0.5), codec="pcm_s16le")
    service = _new_ingest(tmp_path)
    raw = tmp_path / "ep" / "raw"
    mine = _write_wav(raw / "ben.wav")
    before = mine.read_bytes()
    published: list[Path] = []
    publish = consolidate.publish_completed_file

    def publish_two(staged: Path, dest: Path) -> Path:
        if fails_in == "publish" and len(published) == 2:
            raise KeyboardInterrupt
        published.append(publish(staged, dest))
        return dest

    def window(name: str, *_args: object) -> tuple[float, float]:
        if fails_in == "probe" and name == "Cleo":
            raise CodedValueError("past its end", code="ingest_extract_start_past_end")
        return 0.0, 1.0

    monkeypatch.setattr(consolidate, "publish_completed_file", publish_two)
    monkeypatch.setattr(consolidate, "_extract_window", window)
    manifest = _speakers(Ava="Ava.mov", Ben="Ben.mov", Cleo="Cleo.mov")
    with pytest.raises((CodedValueError, KeyboardInterrupt)):
        service.consolidate_to_dialogue_tracks(manifest, folder)
    assert [path.name for path in published] == ["ava.wav", "ben_2.wav"]
    assert list(raw.iterdir()) == [mine] and mine.read_bytes() == before


def test_very_quiet_pauses_count_as_sound_in_a_report_as_they_do_in_the_tracks(
    tmp_path: Path,
) -> None:
    folder, rate = tmp_path / "rec", 48_000
    said = np.random.default_rng(1).normal(0.0, 0.05, (62 * rate, 1))
    said[(np.arange(62 * rate) // rate) % 3 > 0] = 0.0  # one second of three
    for seed, name in enumerate(("Ann", "Ben")):
        # Noise suppression leaves about -90 dBFS.
        noise = np.random.default_rng(seed + 2).normal(0.0, 10 ** (-90 / 20), said.shape)
        video_with(folder / f"{name}.mov", said + noise, codec="pcm_s16le")
    manifest = _speakers(Ann="Ann.mov", Ben="Ben.mov")
    window = {"analysis_start_sec": 0.0, "analysis_duration_sec": 61.0}
    rows = ingest_listen.alignment_report_for_manifest(manifest, folder, **window)
    done = _new_ingest(tmp_path).consolidate_to_dialogue_tracks(manifest, folder, **window)
    assert done.cross_speaker_align_method == {"Ann": "reference", "Ben": "audio"}
    assert {row["speaker"]: row["align_method"] for row in rows} == done.cross_speaker_align_method


def test_a_search_for_offsets_writes_only_what_it_listens_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, temp = tmp_path / "rec", tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(temp))
    video_with(folder / "Ann.mov", beep(4.0, channels=2), codec="pcm_s16le")
    video_with(folder / "Ben.mov", beep(4.0, channels=6, at=2.0), codec="pcm_s16le")
    seen: dict[str, tuple[int, int, str | None, float, float]] = {}

    def look(_manifest: object, _dir: object, **given: Any) -> str:
        for name, path in [("Ann", given["ref_path"]), *given["guests"]]:
            assert path.parent.parent == temp and path.parent.name.startswith(".import-")
            info, sound = FFmpegEngine().probe(path), samples(path)
            seen[name] = (
                info.sample_rate, info.channels, info.sample_fmt, info.duration_sec,
                beep_at(sound, 8000),
            )  # fmt: skip
        return "done"

    monkeypatch.setattr(ingest, "_suggest_alignment_for_manifest", look)
    monkeypatch.setattr(ingest_listen, "_DRIFT_START_SEC", 0.0)
    manifest = _speakers(Ann="Ann.mov", Ben="Ben.mov")
    windows = {"analysis_duration_sec": 0.5, "sweep_start_max": 1.0, "sweep_step": 0.5}
    assert suggest_alignment_for_manifest(manifest, folder, **windows) == "done"
    # The last start, two windows after each other, and a second more.
    assert seen == {
        "Ann": (8000, 1, "s32", pytest.approx(3.0, abs=0.01), pytest.approx(1.0, abs=0.001)),
        "Ben": (8000, 1, "s32", pytest.approx(3.0, abs=0.01), pytest.approx(2.0, abs=0.001)),
    }
    assert list(temp.iterdir()) == []

    monkeypatch.setattr(video_sound_file, "free_bytes", lambda _folder: 100_000)
    with pytest.raises(ProjectWriteFailedError) as caught:
        suggest_alignment_for_manifest(manifest, folder, **windows)
    assert str(caught.value) == (
        "There isn't enough disk space for the sound. It needs 144 KB, and 100 KB is free in the "
        f"folder for temporary files, {temp}."
    )


def test_how_far_a_report_can_listen() -> None:
    manifest = _speakers(Ann="a.mov", Ben="b.mov")
    manifest.speakers[1].session_start_in_file_sec = 30.0
    window = {"analysis_start_sec": 60.0, "analysis_duration_sec": 90.0}
    # Nine windows, and the furthest that two recordings can be apart.
    assert report_reach_sec(manifest, **window, transcript_path=None) == 30 + 60 + 9 * 90 + 180
    manifest.speakers[1].session_offset_sec = -500.0
    assert report_reach_sec(manifest, **window, transcript_path=None) == 30 + 60 + 9 * 90 + 500
    assert report_reach_sec(manifest, **window, transcript_path=Path("w.json")) == math.inf


@pytest.mark.parametrize("command", ["suggest", "report", "consolidate", "copy", "add-track"])
def test_a_full_disk_is_one_plain_sentence_on_the_command_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    folder = tmp_path / "rec"
    video_with(folder / "Ann.mov", beep(2.0), codec="pcm_s16le")
    video_with(folder / "Ben.mov", beep(2.0), codec="pcm_s16le")
    project = str(_new_ingest(tmp_path).ws.path)
    written = folder / "ingest.yaml"
    written.write_text(json.dumps(_speakers(Ann="Ann.mov", Ben="Ben.mov").model_dump()))
    argv = ["ingest", command, "--audio-dir", str(folder), "--manifest", str(written)]
    if command in ("consolidate", "copy"):
        argv = [*argv, "--project", project]
        argv[1] = "consolidate"
    if command == "add-track":
        file = str(folder / "Ann.mov")
        argv = ["episode", "add-track", "--project", project, "--id", "ann", "--file", file]

    def full(*_args: object, **_given: object) -> None:
        raise subprocess.CalledProcessError(1, ["ffmpeg"], stderr=b"No space left on device")

    said = "The disk is full, so the sound of Ann.mov can't be taken out. Free some space, then"
    if command in ("suggest", "report"):  # people would look at the disk with their show
        where = f"in the folder for temporary files, {tempfile.gettempdir()}"
        said = said.replace("space,", f"space {where},")
    if command == "copy":
        argv += ["--extract-start", "0.5"]
        monkeypatch.setattr(FFmpegEngine, "extract_segment", full)
        said = "The disk is full, so the project could not be written. Free some space, then"
    else:
        monkeypatch.setattr(runtime, "_run_cancellable", full)
    result = CliRunner().invoke(app, argv)
    assert isinstance(result.exception, SystemExit) and result.exit_code == 1
    assert f"Error: {said} try again." in result.output
    assert list((tmp_path / "ep" / "raw").rglob("*")) == []


def test_speakers_without_latin_letters_get_ids_of_their_own(tmp_path: Path) -> None:
    folder = tmp_path / "rec"
    names = {"Иван": 0.5, "Борис": 1.0, "Speaker 2": 1.5}
    for name, at in names.items():
        video_with(folder / f"{name}.mov", beep(2.0, at=at), codec="pcm_s16le")
    service = _new_ingest(tmp_path)

    manifest = _speakers(**{name: f"{name}.mov" for name in names})
    for _time in range(2):  # the second time rewrites the files instead of adding more
        done = service.consolidate_to_dialogue_tracks(manifest, folder)
        service.apply_consolidated_tracks(done)
        project = ProjectWorkspace.open(service.ws.path).project
        raw = project.workspace_path()
        assert [
            (track.id, track.speaker, beep_at(samples(raw / track.media.path), 48_000))
            for track in project.tracks
            if track.media is not None
        ] == [
            ("speaker", "Иван", 0.5),
            ("speaker_3", "Борис", 1.0),
            ("speaker_2", "Speaker 2", 1.5),
        ]
    assert len(list((tmp_path / "ep" / "raw").glob("*.wav"))) == 3
