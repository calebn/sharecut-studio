"""Part export end to end: real ffmpeg cuts, masters and encodes a range of a premix.

Only the premix is supplied: a 30 s sine that is quiet for 15 s and loud after, so the episode
master and a quiet Part cannot share one gain.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import wave
from pathlib import Path
from unittest.mock import patch

import pytest

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.play_audit import premix_path
from podcast_mcp.export.names import sanitize_export_stem
from podcast_mcp.export.part_record import export_parts_path
from podcast_mcp.models import (
    ChapterMarker,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.pipeline import steps as pipeline_steps
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import ExportFilesService, plan_archive
from podcast_mcp.services.pipeline import PipelineService
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress

FFMPEG = os.environ.get("PODCAST_MCP_FFMPEG") or shutil.which("ffmpeg")

pytestmark = [
    pytest.mark.skipif(FFMPEG is None, reason="needs ffmpeg"),
    pytest.mark.unscoped_ok,
]


@pytest.fixture
def ws(minimal_project: Path) -> ProjectWorkspace:
    project = load_project(minimal_project)
    project.tracks = [
        Track(
            id="host", label="host", role=TrackRole.DIALOGUE, media=MediaAsset(path="raw/host.wav")
        )
    ]
    project.timeline.duration_sec = 30.0
    project.chapters = [
        ChapterMarker(time=0.0, title="Intro"),
        ChapterMarker(time=8.0, title="Middle"),
        ChapterMarker(time=20.0, title="Later"),
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text=word, start=start, end=start + 0.4)
                for word, start in [("early", 1.0), ("inside", 6.0), ("more", 9.0), ("late", 25.0)]
            ],
        )
    ]
    save_project(project, minimal_project)
    return ProjectWorkspace.open(minimal_project)


@pytest.fixture
def premix(ws: ProjectWorkspace):
    path = premix_path(ws.project)
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            FFMPEG,
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=30:sample_rate=44100",
            "-af",
            "volume='if(lt(t,15),0.02,0.5)':eval=frame",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(path),
        ],
        check=True,
    )
    with patch.object(pipeline_steps, "ensure_current_premix", lambda *_a, **_k: False):
        yield path


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _plant_episode_files(ws: ProjectWorkspace) -> dict[Path, str]:
    """Stand-ins for everything a Part export must leave alone."""
    project = ws.project
    stem = project.export_dir() / sanitize_export_stem(project.name)
    export_dir = project.export_dir()
    export_dir.mkdir(parents=True, exist_ok=True)
    files = {
        stem.with_suffix(".mp3"): b"EPISODE-MP3",
        stem.with_suffix(".wav"): b"EPISODE-WAV",
        stem.with_name(f"{stem.name}.srt"): b"EPISODE-SRT",
        stem.with_name(f"{stem.name}.feed.xml"): b"<rss/>",
        project.artifacts_dir() / "mastered.wav": b"MASTER",
        project.artifacts_dir() / "mastered.hash": b"hash",
        project.artifacts_dir() / "master_qc.json": b"{}",
        project.artifacts_dir() / "export_render.json": b"{}",
    }
    for path, data in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return {path: _digest(path) for path in files}


def _seconds(path: Path) -> float:
    return FFmpegEngine().probe(path).duration_sec


def test_a_part_is_cut_mastered_and_named_beside_the_episode(ws, premix) -> None:
    untouched = _plant_episode_files(ws)
    vtt_stem = ws.project.export_dir() / sanitize_export_stem(ws.project.name)
    vtt_stem.with_name(f"{vtt_stem.name}.vtt").write_text("WEBVTT\n", encoding="utf-8")

    result = PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}])

    names = sorted(p.name for p in result.paths)
    stem = sanitize_export_stem(ws.project.name)
    assert names == sorted(
        f"{stem} - Part 1.{ext}" for ext in ("wav", "mp3", "md", "srt", "vtt", "chapters.json")
    )
    by_ext = {p.name.split(".", 1)[1]: p for p in result.paths}
    with wave.open(str(by_ext["wav"])) as wav:
        assert abs(wav.getnframes() - 7 * wav.getframerate()) <= 1
    assert abs(_seconds(by_ext["mp3"]) - 7.0) <= 0.06
    measured = FFmpegEngine().measure_loudness_full(by_ext["wav"])
    assert measured is not None
    assert abs(measured["integrated_lufs"] - result.target.integrated_lufs) <= 1.0
    # The episode's gain would leave these seconds well off target: the Part got its own gain.
    eng = FFmpegEngine()
    whole = eng.measure_loudness_full(premix)
    quiet = eng.measure_loudness_full(
        eng.extract_segment(premix, premix.with_name("cut.wav"), 5, 12)
    )
    assert whole is not None and quiet is not None
    episode_gain = result.target.integrated_lufs - whole["integrated_lufs"]
    assert abs(quiet["integrated_lufs"] + episode_gain - result.target.integrated_lufs) > 5.0
    assert result.measured == measured
    assert {path: _digest(path) for path in untouched} == untouched
    assert not (ws.project.artifacts_dir() / "parts").exists() or not any(
        (ws.project.artifacts_dir() / "parts").iterdir()
    )


def test_sidecars_are_cut_to_the_range_and_start_at_zero(ws, premix) -> None:
    result = PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}])
    folder = ws.project.export_dir()
    stem = f"{sanitize_export_stem(ws.project.name)} - Part 1"

    srt = (folder / f"{stem}.srt").read_text(encoding="utf-8")
    chapters = json.loads((folder / f"{stem}.chapters.json").read_text(encoding="utf-8"))

    assert "inside" in srt and "more" in srt
    assert "early" not in srt and "late" not in srt
    assert srt.splitlines()[1].startswith("00:00:01,000")
    assert chapters["chapters"] == [
        {"startTime": 0, "title": "Intro"},
        {"startTime": 3, "title": "Middle"},
    ]
    assert not (folder / f"{stem}.vtt").exists()
    assert not (folder / f"{stem}.txt").exists()
    assert len(result.paths) == 5


def test_the_next_part_is_two_and_the_first_is_left_intact(ws, premix) -> None:
    service = PipelineService(ws)
    first = service.export_part(5.0, 12.0, [{"ext": "mp3"}])
    before = {path: _digest(path) for path in first.paths}

    second = service.export_part(12.0, 20.0, [{"ext": "mp3"}])

    assert (first.number, second.number) == (1, 2)
    assert all(" - Part 2." in path.name for path in second.paths)
    assert {path: _digest(path) for path in first.paths} == before
    record = json.loads(export_parts_path(ws.project).read_text(encoding="utf-8"))
    assert sorted(record["parts"]) == ["1", "2"]
    assert record["parts"]["2"]["start_s"] == 12.0


@pytest.mark.parametrize(
    ("start", "end"), [(5.0, 5.5), (-1.0, 4.0), (10.0, 31.0), (float("nan"), 9.0), (9.0, 3.0)]
)
def test_an_invalid_range_is_refused_before_any_work(ws, premix, start, end) -> None:
    with pytest.raises(CodedValueError) as refused:
        PipelineService(ws).export_part(start, end, [{"ext": "mp3"}])

    assert refused.value.code == "export_range_invalid"
    assert not any(" - Part " in p.name for p in ws.project.export_dir().glob("*"))


def test_a_cancel_before_publishing_leaves_no_file_and_part_one_is_next(ws, premix) -> None:
    import podcast_mcp.export.part as part_module

    cancelled = {"now": False}
    real = part_module.render_audio_formats

    def render_then_cancel(*args, **kwargs) -> None:
        real(*args, **kwargs)
        cancelled["now"] = True

    with patch.object(part_module, "render_audio_formats", render_then_cancel):
        with pytest.raises(CancelledProgress):
            PipelineService(ws).export_part(
                5.0, 12.0, [{"ext": "mp3"}], cancel_check=lambda: cancelled["now"]
            )

    folder = ws.project.export_dir()
    assert [p.name for p in folder.iterdir()] == []
    assert not export_parts_path(ws.project).exists()
    assert PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}]).number == 1


def test_a_failure_on_a_later_publish_removes_the_earlier_files(ws, premix) -> None:
    import podcast_mcp.util.atomic_render as atomic_render

    real = atomic_render._link_new
    calls: list[Path] = []

    def fail_third(temp: Path, dest: Path) -> None:
        calls.append(dest)
        if len(calls) == 3:
            raise OSError("disk full")
        real(temp, dest)

    with patch.object(atomic_render, "_link_new", fail_third):
        with pytest.raises(OSError, match="disk full"):
            PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}])

    assert len(calls) == 3
    assert list(ws.project.export_dir().iterdir()) == []
    assert PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}]).number == 1


def test_a_part_never_replaces_a_file_that_took_its_name(ws, premix) -> None:
    import podcast_mcp.export.part as part_module

    folder = ws.project.export_dir()
    taken = folder / f"{sanitize_export_stem(ws.project.name)} - Part 1.srt"
    real = part_module.render_audio_formats

    def other_writer_wins(*args, **kwargs) -> None:
        real(*args, **kwargs)
        taken.write_text("someone else's", encoding="utf-8")

    with patch.object(part_module, "render_audio_formats", other_writer_wins):
        with pytest.raises(FileExistsError):
            PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}])

    assert taken.read_text(encoding="utf-8") == "someone else's"
    assert [p.name for p in folder.iterdir()] == [taken.name]


def _listed(ws: ProjectWorkspace, *, host: bool) -> dict[str, tuple[str, str, bool]]:
    return {
        f.id: (f.kind, f.label, f.current)
        for f in ExportFilesService(ws, host_files=host).list()
        if f.kind == "part"
    }


def test_the_host_lists_parts_and_a_guest_does_not(ws, premix) -> None:
    PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}])
    stem = sanitize_export_stem(ws.project.name)

    host = _listed(ws, host=True)

    assert host[f"{stem} - Part 1.mp3"] == ("part", "Part 1 \u00b7 0:05\u20130:12", True)
    assert host[f"{stem} - Part 1.chapters.json"][0] == "part"
    assert len(host) == 5
    assert _listed(ws, host=False) == {}
    assert ExportFilesService(ws, host_files=True).open(f"{stem} - Part 1.mp3").kind == "part"


def test_parts_stay_out_of_the_archive(ws, premix) -> None:
    _plant_episode_files(ws)
    before = plan_archive(ExportFilesService(ws, host_files=True).listed(), stem="x")

    PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}])

    after = plan_archive(ExportFilesService(ws, host_files=True).listed(), stem="x")
    assert before is not None and after is not None
    assert len(after.members) == len(before.members)


def test_a_part_goes_stale_after_an_edit(ws, premix) -> None:
    PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}])
    key = f"{sanitize_export_stem(ws.project.name)} - Part 1.mp3"
    assert _listed(ws, host=True)[key][2] is True

    ws.mutate("fader", "fader", lambda p: setattr(p.track_by_id("host"), "fader_db", -3.0))

    assert _listed(ws, host=True)[key][2] is False


def test_a_part_file_the_record_does_not_name_is_not_current(ws, premix) -> None:
    PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}])
    stem = sanitize_export_stem(ws.project.name)
    (ws.project.export_dir() / f"{stem} - Part 9.mp3").write_bytes(b"made by hand")

    assert _listed(ws, host=True)[f"{stem} - Part 9.mp3"] == ("part", "Part 9", False)


def test_a_dotted_episode_name_keeps_every_part_on_its_own_files(ws, premix) -> None:
    ws.mutate("rename", "rename", lambda p: setattr(p, "name", "Vol. 2"))
    service = PipelineService(ws)

    first = service.export_part(5.0, 12.0, [{"ext": "mp3"}])
    second = service.export_part(12.0, 20.0, [{"ext": "mp3"}])

    assert (first.number, second.number) == (1, 2)
    for number, result in ((1, first), (2, second)):
        assert sorted(p.name for p in result.paths) == sorted(
            f"Vol._2 - Part {number}.{ext}" for ext in ("wav", "mp3", "md", "srt", "chapters.json")
        )
    assert not (ws.project.export_dir() / "Vol.mp3").exists()


def _samples(path: Path):
    import numpy as np

    with wave.open(str(path)) as wav:
        data = np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16)
        return data.reshape(-1, wav.getnchannels()).astype(float), wav.getframerate()


def test_an_explicit_wav_format_replaces_the_default_wav(ws, premix) -> None:
    result = PipelineService(ws).export_part(5.0, 12.0, [{"ext": "wav"}, {"ext": "mp3"}])

    audio = sorted(p.suffix for p in result.paths if p.suffix in (".wav", ".mp3"))
    assert audio == [".mp3", ".wav"]


def test_a_part_fades_in_and_out_and_keeps_its_length_and_middle(ws, premix) -> None:
    result = PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}])
    wav = next(p for p in result.paths if p.suffix == ".wav")

    samples, rate = _samples(wav)

    assert abs(len(samples) - 7 * rate) <= 1
    assert abs(samples[0]).max() < 50 and abs(samples[-1]).max() < 50
    middle = samples[rate:-rate]
    assert abs(middle).max() > 1000


def test_a_one_second_part_still_exports_with_faded_edges(ws, premix) -> None:
    result = PipelineService(ws).export_part(20.0, 21.0, [{"ext": "mp3"}])
    wav = next(p for p in result.paths if p.suffix == ".wav")

    samples, rate = _samples(wav)

    assert abs(len(samples) - rate) <= 1
    assert abs(samples[0]).max() < 50 and abs(samples[-1]).max() < 50
    assert abs(samples).max() > 1000


def test_a_name_taken_during_the_export_is_a_coded_error(ws, premix) -> None:
    import podcast_mcp.export.part as part_module

    taken = ws.project.export_dir() / f"{sanitize_export_stem(ws.project.name)} - Part 1.wav"
    real = part_module.render_audio_formats

    def other_writer_wins(*args, **kwargs) -> None:
        real(*args, **kwargs)
        taken.write_bytes(b"theirs")

    with patch.object(part_module, "render_audio_formats", other_writer_wins):
        with pytest.raises(FileExistsError) as refused:
            PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}])

    assert refused.value.code == "export_part_name_taken"  # type: ignore[attr-defined]
    assert taken.read_bytes() == b"theirs"


def test_the_cli_exports_a_part_with_real_ffmpeg(ws, premix) -> None:
    from typer.testing import CliRunner

    from podcast_mcp.cli.main import app

    result = CliRunner().invoke(
        app,
        [
            "pipeline",
            "export-audio",
            "--project",
            str(ws.path),
            "--formats",
            '[{"ext":"mp3"}]',
            "--start",
            "5",
            "--end",
            "12",
        ],
    )

    assert result.exit_code == 0, result.output
    reported = json.loads(result.stdout)
    assert reported["part"]["number"] == 1
    assert all(" - Part 1." in name for name in reported["file_ids"])
    mp3 = next(name for name in reported["file_ids"] if name.endswith(".mp3"))
    assert abs(_seconds(ws.project.export_dir() / mp3) - 7.0) <= 0.06
