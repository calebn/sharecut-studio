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
from podcast_mcp.export import part as part_module
from podcast_mcp.export.names import (
    MAX_EXPORT_STEM_BYTES,
    classify_part_name,
    sanitize_export_stem,
    validate_part_name,
)
from podcast_mcp.export.part_record import RECORD_VERSION, export_parts_path, read_export_parts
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
from podcast_mcp.services.pipeline import service as service_module
from podcast_mcp.util import atomic_render
from podcast_mcp.util.coded_error import CodedFileExistsError, CodedPermissionError, CodedValueError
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


def test_a_part_has_the_episodes_title_in_a_player(ws, premix) -> None:
    ws.project.name = "Who's next? A/B"
    ws.save()
    [mp3] = [
        p
        for p in PipelineService(ws).export_part(5.0, 7.0, [{"ext": "mp3"}]).paths
        if p.suffix == ".mp3"
    ]
    asked = [FFmpegEngine().ffprobe, "-v", "error", "-of", "json", "-show_entries", "format_tags"]
    found = subprocess.run([*asked, str(mp3)], check=True, capture_output=True, text=True)
    tags = json.loads(found.stdout)["format"]["tags"]
    assert (tags["title"], tags["album"]) == ("Who's next? A/B - Part 1", "Who's next? A/B")


def test_the_next_part_is_two_and_the_first_is_left_intact(ws, premix) -> None:
    service = PipelineService(ws)
    first = service.export_part(5.0, 12.0, [{"ext": "mp3"}])
    before = {path: _digest(path) for path in first.paths}

    second = service.export_part(12.0, 20.0, [{"ext": "mp3"}])

    assert (first.number, second.number) == (1, 2)
    assert all(" - Part 2." in path.name for path in second.paths)
    assert {path: _digest(path) for path in first.paths} == before
    record = json.loads(export_parts_path(ws.project).read_text(encoding="utf-8"))
    stems = [f"{ws.project.name} - Part 1", f"{ws.project.name} - Part 2"]
    assert record["version"] == 2
    assert sorted(record["parts"]) == stems
    assert record["parts"][stems[1]]["start_s"] == 12.0
    assert record["parts"][stems[1]]["number"] == 2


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


EP = "Ep"


@pytest.mark.parametrize(
    "name", ["Interview \u2014 Ana (cut 2)", "Ep. 12 v1.2", "\u30a8\u30d4\u30bd\u30fc\u30c9 \u4e00"]
)
def test_a_plain_part_name_is_kept_as_typed(name) -> None:
    assert validate_part_name(name, EP) == name


def test_a_part_name_is_normalised_to_nfc_and_nothing_else() -> None:
    assert validate_part_name("Cafe\u0301", EP) == "Caf\u00e9"


@pytest.mark.parametrize(
    "name",
    [
        "",
        "  ",
        "a/b",
        "a\\b",
        "../x",
        "a:b",
        "a\x00b",
        "a\u202eb",
        ".hidden",
        "x.",
        "CON",
        "con.notes",
        "x.mp3",
        "X.Chapters.json",
        "x" * (MAX_EXPORT_STEM_BYTES + 1),
        "Ep - Part 3.5",
        "Ep - Part 007",
        " Interview",
        "Interview ",
        "\u00a0Interview",
        "Interview\u00a0",
        "In\u200bterview",
        "\ufeffInterview",
        "Interview\u200e",
        "COM\u00b9",
        "LPT\u00b2.notes",
        "\uff23on",
        "x.1." + "a" * 32 + ".partial",
    ],
)
def test_an_unusable_part_name_is_refused_not_rewritten(name) -> None:
    with pytest.raises(CodedValueError) as refused:
        validate_part_name(name, EP)

    assert refused.value.code == "export_part_name_invalid"


@pytest.mark.parametrize("name", ["ep - part 1", "EP - PART 12", "Ep - part 3", "Ep - Part 1.5"])
def test_a_case_variant_of_a_numbered_default_is_refused(name) -> None:
    with pytest.raises(CodedValueError, match="exactly") as refused:
        validate_part_name(name, EP)

    assert refused.value.code == "export_part_name_invalid"


def test_the_numbered_default_spelled_exactly_is_accepted() -> None:
    assert validate_part_name("Ep - Part 12", EP) == "Ep - Part 12"


def test_a_refused_case_variant_leaves_the_default_export_working(ws, premix) -> None:
    service = PipelineService(ws)
    stem = sanitize_export_stem(ws.project.name)
    with pytest.raises(CodedValueError):
        service.export_part(5.0, 12.0, [{"ext": "mp3"}], name=stem.lower() + " - part 1")

    assert service.export_part(5.0, 12.0, [{"ext": "mp3"}]).number == 1


@pytest.mark.parametrize("overwrite", [False, True])
def test_a_case_variant_of_part_one_cannot_replace_it(ws, premix, overwrite) -> None:
    service = PipelineService(ws)
    first = service.export_part(5.0, 12.0, [{"ext": "mp3"}])
    before = {p: _digest(p) for p in first.paths}
    variant = f"{sanitize_export_stem(ws.project.name).lower()} - part 1"

    with pytest.raises(CodedValueError) as refused:
        service.export_part(12.0, 20.0, [{"ext": "mp3"}], name=variant, overwrite=overwrite)

    assert refused.value.code == "export_part_name_invalid"
    assert {p: _digest(p) for p in first.paths} == before
    assert service.export_part(12.0, 20.0, [{"ext": "mp3"}]).number == 2


def test_a_name_that_looks_like_an_unfinished_temp_is_refused() -> None:
    with pytest.raises(CodedValueError, match="unfinished") as refused:
        validate_part_name("Ep.1." + "ab" * 16 + ".partial", EP)

    assert refused.value.code == "export_part_name_invalid"


def test_a_name_at_the_byte_limit_is_accepted() -> None:
    name = "x" * MAX_EXPORT_STEM_BYTES
    assert validate_part_name(name, EP) == name


def test_an_extension_refusal_says_to_leave_it_off() -> None:
    with pytest.raises(CodedValueError, match="without an extension"):
        validate_part_name("x.mp3", EP)


def _dir(tmp_path: Path, *names: str) -> Path:
    for name in names:
        (tmp_path / name).write_bytes(b"x")
    return tmp_path


@pytest.mark.parametrize(
    "stem", ["Ep", "ep", "Ep captions", "Ep captions 9x16", "Ep.readable", "e\u0070".upper()]
)
def test_the_episodes_own_names_are_reserved(tmp_path, stem) -> None:
    with pytest.raises(CodedFileExistsError) as refused:
        classify_part_name(tmp_path, EP, stem)

    assert refused.value.code == "export_part_name_reserved"


def test_an_nfd_variant_of_the_episode_stem_is_reserved(tmp_path) -> None:
    with pytest.raises(CodedFileExistsError) as refused:
        classify_part_name(tmp_path, "Caf\u00e9", "Cafe\u0301")

    assert refused.value.code == "export_part_name_reserved"


def test_a_directory_or_a_symlink_in_the_set_is_reserved(tmp_path) -> None:
    (tmp_path / "X.mp3").mkdir()
    (tmp_path / "Y.md").symlink_to(tmp_path / "elsewhere")
    for stem in ("X", "Y"):
        with pytest.raises(CodedFileExistsError) as refused:
            classify_part_name(tmp_path, EP, stem)
        assert refused.value.code == "export_part_name_reserved"


def test_one_hand_placed_file_makes_a_name_exist_and_temps_and_backups_do_not(tmp_path) -> None:
    _dir(tmp_path, f"X.{12}.{'a' * 32}.partial.mp3", f".X.mp3.{'b' * 32}.replaced")
    assert classify_part_name(tmp_path, EP, "X") == []

    _dir(tmp_path, "X.srt")

    assert [p.name for p in classify_part_name(tmp_path, EP, "X")] == ["X.srt"]


def test_a_custom_name_writes_its_set_and_keeps_the_number(ws, premix) -> None:
    export_dir = ws.project.export_dir()

    result = PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}], name="Interview")

    assert result.number is None and result.name == "Interview"
    assert {p.name for p in result.paths} == {
        "Interview.mp3",
        "Interview.wav",
        "Interview.md",
        "Interview.srt",
        "Interview.chapters.json",
    }
    record = json.loads(export_parts_path(ws.project).read_text(encoding="utf-8"))
    assert record["parts"]["Interview"]["number"] is None
    assert PipelineService(ws).export_part(12.0, 20.0, [{"ext": "mp3"}]).number == 1
    assert (export_dir / f"{sanitize_export_stem(ws.project.name)} - Part 1.mp3").is_file()


def test_naming_a_default_pattern_part_records_its_number(ws, premix) -> None:
    stem = f"{sanitize_export_stem(ws.project.name)} - Part 7"

    result = PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}], name=stem)

    assert result.number == 7
    assert read_export_parts(ws.project)[stem.casefold()]["number"] == 7
    assert PipelineService(ws).export_part(12.0, 20.0, [{"ext": "mp3"}]).number == 8


def test_an_existing_name_is_refused_without_overwrite_and_nothing_changes(ws, premix) -> None:
    service = PipelineService(ws)
    first = service.export_part(5.0, 12.0, [{"ext": "mp3"}], name="Interview")
    before = {p: _digest(p) for p in first.paths}
    record = export_parts_path(ws.project).read_bytes()
    listing = sorted(p.name for p in ws.project.export_dir().iterdir())

    with pytest.raises(CodedFileExistsError) as refused:
        service.export_part(15.0, 25.0, [{"ext": "mp3"}], name="Interview")

    assert refused.value.code == "export_part_name_exists"
    assert str(ws.project.export_dir()) not in str(refused.value)
    assert {p: _digest(p) for p in first.paths} == before
    assert export_parts_path(ws.project).read_bytes() == record
    assert sorted(p.name for p in ws.project.export_dir().iterdir()) == listing


def test_overwrite_replaces_the_whole_set_and_the_record(ws, premix) -> None:
    service = PipelineService(ws)
    service.export_part(5.0, 12.0, [{"ext": "flac"}, {"ext": "mp3"}], name="Interview")
    export_dir = ws.project.export_dir()
    old_mp3 = _digest(export_dir / "Interview.mp3")
    assert (export_dir / "Interview.chapters.json").is_file()
    ws.mutate("chapters", "chapters", lambda p: setattr(p, "chapters", []))

    result = service.export_part(21.0, 25.0, [{"ext": "mp3"}], name="Interview", overwrite=True)

    assert _digest(export_dir / "Interview.mp3") != old_mp3
    assert not (export_dir / "Interview.chapters.json").exists()
    assert not (export_dir / "Interview.flac").exists()
    assert "Interview.flac" in result.replaced and "Interview.chapters.json" in result.replaced
    assert not [p for p in export_dir.iterdir() if p.name.endswith(".replaced")]
    entry = read_export_parts(ws.project)["interview"]
    assert (entry["start_s"], entry["end_s"]) == (21.0, 25.0)


def test_overwrite_never_takes_the_episodes_own_files(ws, premix) -> None:
    untouched = _plant_episode_files(ws)
    stem = sanitize_export_stem(ws.project.name)

    with pytest.raises(CodedFileExistsError) as refused:
        PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}], name=stem, overwrite=True)

    assert refused.value.code == "export_part_name_reserved"
    assert {path: _digest(path) for path in untouched} == untouched


def test_overwrite_takes_a_hand_placed_file_of_the_name(ws, premix) -> None:
    export_dir = ws.project.export_dir()
    export_dir.mkdir(parents=True, exist_ok=True)
    (export_dir / "Notes.vtt").write_bytes(b"hand made")

    result = PipelineService(ws).export_part(
        5.0, 12.0, [{"ext": "mp3"}], name="Notes", overwrite=True
    )

    assert result.replaced == ["Notes.vtt"]
    assert not (export_dir / "Notes.vtt").exists()


def test_a_cancel_after_rendering_leaves_the_old_set_byte_for_byte(ws, premix) -> None:
    service = PipelineService(ws)
    first = service.export_part(5.0, 12.0, [{"ext": "mp3"}], name="Interview")
    before = {p: p.read_bytes() for p in first.paths}
    rendered = {"done": False}
    real = part_module.render_audio_formats

    def render_then_flag(*args, **kwargs):
        real(*args, **kwargs)
        rendered["done"] = True

    # Only the check right before the swap can see this cancel: every earlier one runs before it.
    with patch.object(part_module, "render_audio_formats", render_then_flag):
        with pytest.raises(CancelledProgress):
            service.export_part(
                15.0,
                25.0,
                [{"ext": "mp3"}],
                name="Interview",
                overwrite=True,
                cancel_check=lambda: rendered["done"],
            )

    assert rendered["done"]
    assert {p: p.read_bytes() for p in first.paths} == before
    assert not [p for p in ws.project.export_dir().iterdir() if p.name.endswith(".replaced")]


def test_the_record_is_version_two_and_a_version_one_file_reads_empty(ws, premix) -> None:
    PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}], name="Interview")
    path = export_parts_path(ws.project)
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["version"] == RECORD_VERSION == 2

    record["version"] = 1
    path.write_text(json.dumps(record), encoding="utf-8")

    assert read_export_parts(ws.project) == {}
    # A custom name is found through the record alone, so without it the files are not listed.
    assert "Interview.mp3" not in _listed(ws, host=True)


def test_a_custom_part_is_listed_labelled_and_follows_the_edit_head(ws, premix) -> None:
    service = PipelineService(ws)
    service.export_part(5.0, 12.0, [{"ext": "mp3"}], name="Interview")
    service.export_part(5.0, 12.0, [{"ext": "mp3"}])
    stem = sanitize_export_stem(ws.project.name)

    host = _listed(ws, host=True)

    assert host["Interview.mp3"] == ("part", "Interview \u00b7 0:05\u20130:12", True)
    order = [k for k in host if k.endswith(".mp3")]
    assert order == [f"{stem} - Part 1.mp3", "Interview.mp3"]
    assert _listed(ws, host=False) == {}

    ws.mutate("fader", "fader", lambda p: setattr(p.track_by_id("host"), "fader_db", -3.0))
    assert _listed(ws, host=True)["Interview.mp3"][2] is False

    service.export_part(5.0, 12.0, [{"ext": "mp3"}], name="Interview", overwrite=True)
    assert _listed(ws, host=True)["Interview.mp3"][2] is True


def test_a_record_stem_equal_to_the_episode_stem_is_not_listed(ws, premix) -> None:
    from podcast_mcp.export.part_record import write_export_part

    stem = sanitize_export_stem(ws.project.name)
    path = ws.project.export_dir() / f"{stem}.mp3"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"EPISODE")
    write_export_part(ws.project, stem, None, "head", 1.0, 5.0, [path])

    assert _listed(ws, host=True) == {}
    assert [f.kind for f in ExportFilesService(ws, host_files=True).list()] == ["audio"]


def test_a_caption_file_and_a_part_of_its_name_keep_apart(ws, premix, monkeypatch) -> None:
    from podcast_mcp.export.part_record import caption_file_names, write_export_part

    folder = ws.project.export_dir()
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{sanitize_export_stem(ws.project.name)} captions"
    # Exported before the name was the episode's own.
    mine = [folder / f"{stem}.mp3", folder / f"{stem}.srt"]
    for path in mine:
        path.write_bytes(b"PART")
    write_export_part(ws.project, stem, None, ws.project.history.edit_head_id(), 1.0, 5.0, mine)

    names = caption_file_names(ws.project)
    assert names["16:9", "srt"] == f"{stem} (2).srt"
    assert names["16:9", "vtt"] == f"{stem}.vtt"
    for fmt in ("srt", "vtt"):
        (folder / names["16:9", fmt]).write_bytes(b"CAPTIONS")

    label = f"{stem} \u00b7 0:01\u20130:05"
    assert _listed(ws, host=True) == {
        f"{stem}.mp3": ("part", label, True),
        f"{stem}.srt": ("part", label, True),
    }
    video = [f for f in ExportFilesService(ws, host_files=True).list() if f.kind == "video"]
    assert [(f.id, f.label) for f in video] == [
        (f"{stem} (2).srt", "Captions, SRT"),
        (f"{stem}.vtt", "Captions, VTT"),
    ]


class _Killed(BaseException):
    pass


def _die_mid_overwrite(monkeypatch, ws: ProjectWorkspace, premix, step: str) -> None:
    """Overwrite Part "Interview" and leave the folder as a process killed after *step* would."""
    export_dir = ws.project.export_dir()
    snapshot = export_dir.parent / "export-at-kill"

    def checkpoint(reached: str) -> None:
        if reached == step:
            shutil.copytree(export_dir, snapshot)
            raise _Killed

    monkeypatch.setattr(atomic_render, "_swap_checkpoint", checkpoint)
    with pytest.raises(_Killed):
        PipelineService(ws).export_part(
            21.0, 25.0, [{"ext": "mp3"}], name="Interview", overwrite=True
        )
    monkeypatch.undo()
    shutil.rmtree(export_dir)
    shutil.copytree(snapshot, export_dir)


def test_an_export_rolls_back_an_interrupted_overwrite_before_anything_else(
    ws, premix, monkeypatch
) -> None:
    export_dir = ws.project.export_dir()
    first = PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}], name="Interview")
    before = {p.name: _digest(p) for p in first.paths}
    record = export_parts_path(ws.project).read_bytes()
    _die_mid_overwrite(monkeypatch, ws, premix, "linked[0]")
    assert any(p.name.endswith(".replaced") for p in export_dir.iterdir())

    PipelineService(ws).export_part(12.0, 20.0, [{"ext": "mp3"}], name="Other")

    assert {p.name: _digest(p) for p in export_dir.glob("Interview.*")} == before
    assert not [p for p in export_dir.iterdir() if p.name.endswith(".replaced")]
    assert not [p for p in export_dir.iterdir() if p.name.startswith(".Interview.")]
    assert export_parts_path(ws.project).read_bytes() != record
    assert read_export_parts(ws.project)["interview"]["end_s"] == 12.0
    listed = {e.name: e.current for e, _ in ExportFilesService(ws, host_files=True).listed()}
    assert listed["Interview.mp3"] is True


def test_an_overwrite_recovers_the_interrupted_one_then_replaces_the_set(
    ws, premix, monkeypatch
) -> None:
    export_dir = ws.project.export_dir()
    PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}], name="Interview")
    old = _digest(export_dir / "Interview.mp3")
    _die_mid_overwrite(monkeypatch, ws, premix, "renamed[0]")

    result = PipelineService(ws).export_part(
        21.0, 25.0, [{"ext": "mp3"}], name="Interview", overwrite=True
    )

    assert "Interview.mp3" in [p.name for p in result.paths]
    assert _digest(export_dir / "Interview.mp3") != old
    assert not [p for p in export_dir.iterdir() if p.name.startswith(".Interview.")]
    assert read_export_parts(ws.project)["interview"]["start_s"] == 21.0


def test_an_export_after_a_committed_swap_drops_the_backups(ws, premix, monkeypatch) -> None:
    export_dir = ws.project.export_dir()
    PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}], name="Interview")
    _die_mid_overwrite(monkeypatch, ws, premix, "published")
    new = _digest(export_dir / "Interview.mp3")

    PipelineService(ws).export_part(12.0, 20.0, [{"ext": "mp3"}], name="Other")

    assert _digest(export_dir / "Interview.mp3") == new
    assert not [p for p in export_dir.iterdir() if p.name.startswith(".Interview.")]


def test_a_recovery_the_system_refuses_stops_the_export_with_a_code(
    ws, premix, monkeypatch
) -> None:
    def refuse(*_args: object) -> list[str]:
        raise PermissionError("in use")

    monkeypatch.setattr(service_module, "recover_replace_journals", refuse)
    before = (
        sorted(p.name for p in ws.project.export_dir().iterdir())
        if ws.project.export_dir().is_dir()
        else []
    )

    with pytest.raises(CodedPermissionError) as refused:
        PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}], name="Interview")

    assert refused.value.code == "export_part_recovery_failed"
    export_dir = ws.project.export_dir()
    assert (sorted(p.name for p in export_dir.iterdir()) if export_dir.is_dir() else []) == before


def test_an_export_with_no_journal_leaves_the_folder_as_it_found_it(ws, premix) -> None:
    untouched = _plant_episode_files(ws)

    PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}], name="Interview")

    assert {path: _digest(path) for path in untouched} == untouched


def test_an_export_removes_the_temps_a_crashed_part_left_but_not_the_episodes(ws, premix) -> None:
    export_dir = ws.project.export_dir()
    export_dir.mkdir(parents=True, exist_ok=True)
    episode = sanitize_export_stem(ws.project.name)
    crashed = export_dir / f"Interview.4242.{'a' * 32}.partial.mp3"
    chapters = export_dir / f"Interview.4242.{'b' * 32}.partial.chapters.json"
    episode_temp = export_dir / f"{episode}.4242.{'c' * 32}.partial.mp3"
    for path in (crashed, chapters, episode_temp):
        path.write_bytes(b"half")

    PipelineService(ws).export_part(5.0, 12.0, [{"ext": "mp3"}], name="Other")

    assert not crashed.exists() and not chapters.exists()
    assert episode_temp.read_bytes() == b"half"
