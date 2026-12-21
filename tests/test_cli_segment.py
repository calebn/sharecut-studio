"""``podcast segment``, through the real CLI."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.models import Clip, EpisodeProject, Track, load_project, save_project
from podcast_mcp.models.timeline import ChapterMarker, MediaAsset
from podcast_mcp.segments.store import SegmentStore
from segment_helpers import make_segment_dir
from test_segments_insert import _save as _save_flac

runner = CliRunner()


@pytest.fixture
def project(tmp_workspace: Path, sample_wav: Path) -> Path:
    raw = tmp_workspace / "raw"
    raw.mkdir()
    (raw / "host.wav").write_bytes(sample_wav.read_bytes())
    episode = EpisodeProject.create("episode", str(tmp_workspace))
    episode.ensure_dirs()
    episode.tracks = [Track(id="host", label="Host", media=MediaAsset(path="raw/host.wav"))]
    episode.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=1.0, timeline_start=2.0),
        Clip(id="c2", track_id="host", source_start=1.0, source_end=2.0, timeline_start=4.0),
    ]
    return save_project(episode)


@pytest.fixture(autouse=True)
def _config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config = tmp_path / "cli-config"
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(config))
    return config


def _save(project: Path, *extra: str) -> object:
    return runner.invoke(
        app, ["segment", "save", "-p", str(project), "--name", "Warm Intro", *extra]
    )


def test_save_by_clips_then_list_and_show(project: Path, _config_dir: Path) -> None:
    saved = _save(project, "--clips", "c1,c2")
    assert saved.exit_code == 0, saved.output
    assert "Saved warm-intro-" in saved.stdout
    assert (_config_dir / "segments").is_dir()

    listed = runner.invoke(app, ["segment", "list"])
    assert listed.exit_code == 0
    assert "intro" in listed.stdout and "Warm Intro" in listed.stdout

    rows = json.loads(runner.invoke(app, ["segment", "list", "--json"]).stdout)
    assert len(rows) == 1 and rows[0]["versions"] == [1]
    segment_id = rows[0]["id"]

    shown = runner.invoke(app, ["segment", "show", segment_id])
    assert shown.exit_code == 0
    assert "lane 0" in shown.stdout and "versions: v1" in shown.stdout
    detail = json.loads(runner.invoke(app, ["segment", "show", segment_id, "--json"]).stdout)
    assert detail["clips"][1]["offset_sec"] == 2.0


def test_save_by_range_and_kind_as_json(project: Path) -> None:
    result = _save(project, "--range", "0:00-0:05", "--kind", "sponsor", "--json")
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["status"] == "added" and payload["version"] == 1
    shown = json.loads(runner.invoke(app, ["segment", "show", payload["id"], "--json"]).stdout)
    assert shown["kind"] == "sponsor"


def test_saving_the_same_thing_twice_says_so(project: Path) -> None:
    _save(project, "--clips", "c1")
    again = _save(project, "--clips", "c1")
    assert again.exit_code == 0
    assert "Already in the library " in again.stdout
    assert "Already in the library:" not in again.stdout


def test_export_then_import_into_an_empty_library(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    segment_id = json.loads(_save(project, "--clips", "c1", "--json").stdout)["id"]
    out = tmp_path / "warm.sharecutseg"

    exported = runner.invoke(app, ["segment", "export", segment_id, "-o", str(out)])
    assert exported.exit_code == 0 and out.is_file()

    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path / "other-config"))
    imported = runner.invoke(app, ["segment", "import", str(out), "--json"])
    assert imported.exit_code == 0, imported.output
    assert json.loads(imported.stdout) == {"status": "added", "id": segment_id, "version": 1}
    again = runner.invoke(app, ["segment", "import", str(out)])
    assert "Already in the library " in again.stdout
    assert "Already in the library:" not in again.stdout


def test_an_empty_library_says_how_to_start() -> None:
    result = runner.invoke(app, ["segment", "list"])
    assert result.exit_code == 0
    assert "podcast segment save" in result.stdout
    assert json.loads(runner.invoke(app, ["segment", "list", "--json"]).stdout) == []


@pytest.mark.parametrize("output_flags", [[], ["--json"]])
def test_listing_reads_audio_only_with_deep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output_flags: list[str]
) -> None:
    store = SegmentStore()
    added = store.add(make_segment_dir(tmp_path / "source"))
    audio = store.path(added.id) / "clip-01.flac"
    reads: list[Path] = []
    real_open = Path.open

    def observe_open(path: Path, *args, **kwargs):
        if path == audio:
            reads.append(path)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", observe_open)
    listed = runner.invoke(app, ["segment", "list", *output_flags])
    assert listed.exit_code == 0, listed.output
    assert added.id in listed.output
    assert reads == []

    deep = runner.invoke(app, ["segment", "list", "--deep", *output_flags])
    assert deep.exit_code == 0, deep.output
    assert added.id in deep.output
    assert audio in reads


@pytest.mark.parametrize("output_flags", [[], ["--json"]])
def test_only_deep_listing_reports_same_size_audio_damage(
    tmp_path: Path, output_flags: list[str]
) -> None:
    store = SegmentStore()
    added = store.add(make_segment_dir(tmp_path / "source"))
    (store.path(added.id) / "clip-01.flac").write_bytes(b"fLaC-onX")

    listed = runner.invoke(app, ["segment", "list", *output_flags])
    deep = runner.invoke(app, ["segment", "list", "--deep", *output_flags])
    assert listed.exit_code == 0, listed.output
    assert deep.exit_code == 0, deep.output
    if output_flags:
        row = json.loads(listed.stdout)[0]
        assert row["id"] == added.id and row["versions"] == [1]
        assert "damaged" not in row
        damaged = json.loads(deep.stdout)[0]
        assert damaged["id"] == added.id and damaged["damaged"] is True
        assert damaged["code"] == "segment_hash_mismatch"
    else:
        assert added.id in listed.stdout and "DAMAGED" not in listed.stdout
        assert added.id in deep.stdout and "DAMAGED" in deep.stdout


@pytest.mark.parametrize("output_flags", [[], ["--json"]])
@pytest.mark.parametrize("damage", ["missing", "resized", "manifest"])
def test_default_listing_still_reports_visible_damage(
    tmp_path: Path, output_flags: list[str], damage: str
) -> None:
    store = SegmentStore()
    added = store.add(make_segment_dir(tmp_path / "source"))
    folder = store.path(added.id)
    if damage == "missing":
        (folder / "clip-01.flac").unlink()
    elif damage == "resized":
        (folder / "clip-01.flac").write_bytes(b"short")
    else:
        (folder / "segment.json").write_text("{", encoding="utf-8")

    listed = runner.invoke(app, ["segment", "list", *output_flags])
    assert listed.exit_code == 0, listed.output
    if output_flags:
        row = json.loads(listed.stdout)[0]
        assert row["id"] == added.id and row["damaged"] is True
        if damage != "manifest":
            assert row["code"] == "segment_hash_mismatch"
    else:
        assert added.id in listed.stdout and "DAMAGED" in listed.stdout
    if damage == "resized":
        assert "recorded size" in listed.stdout
        assert "recorded hash" not in listed.stdout


def test_mcp_listing_keeps_full_content_verification(tmp_path: Path) -> None:
    from podcast_mcp.mcp.tools.segments import segment_list_tool

    store = SegmentStore()
    added = store.add(make_segment_dir(tmp_path / "source"))
    (store.path(added.id) / "clip-01.flac").write_bytes(b"fLaC-onX")

    row = json.loads(segment_list_tool())[0]
    assert row["id"] == added.id and row["damaged"] is True
    assert row["code"] == "segment_hash_mismatch"


@pytest.mark.parametrize(
    ("arguments", "code"),
    [
        (["--kind", "jingle", "--clips", "c1"], "segment_kind_invalid"),
        (["--clips", "nope"], "segment_clip_unknown"),
        (["--range", "banana"], "segment_range_invalid"),
        ([], "segment_selection_invalid"),
    ],
)
def test_save_errors_carry_a_code(project: Path, arguments: list[str], code: str) -> None:
    result = _save(project, *arguments)
    assert result.exit_code == 1
    assert f"(code {code})" in result.output


def test_show_export_and_import_errors(tmp_path: Path) -> None:
    shown = runner.invoke(app, ["segment", "show", "nope"])
    assert shown.exit_code == 1 and "(code segment_unknown)" in shown.output
    exported = runner.invoke(app, ["segment", "export", "nope", "-o", str(tmp_path / "x")])
    assert exported.exit_code == 1 and "(code segment_unknown)" in exported.output
    bad = tmp_path / "bad.sharecutseg"
    bad.write_text("nope")
    imported = runner.invoke(app, ["segment", "import", str(bad)])
    assert imported.exit_code == 1 and "(code segment_bundle_invalid)" in imported.output


def test_remove_deletes_a_segment_and_a_damaged_one_shows_in_list(
    project: Path, _config_dir: Path
) -> None:
    assert _save(project, "--clips", "c1").exit_code == 0
    segment_id = json.loads(runner.invoke(app, ["segment", "list", "--json"]).stdout)[0]["id"]
    (_config_dir / "segments" / segment_id / "v1" / "clip-01.flac").write_bytes(b"rot")

    listed = runner.invoke(app, ["segment", "list"])
    assert "DAMAGED" in listed.stdout and segment_id in listed.stdout
    assert "No segments yet" not in listed.stdout
    rows = json.loads(runner.invoke(app, ["segment", "list", "--json"]).stdout)
    assert rows[0]["damaged"] is True and rows[0]["code"] == "segment_hash_mismatch"

    assert _save(project, "--clips", "c1").exit_code == 0  # repairs as a new version
    assert "DAMAGED" not in runner.invoke(app, ["segment", "list"]).stdout

    removed = runner.invoke(app, ["segment", "remove", segment_id])
    assert removed.exit_code == 0
    assert json.loads(runner.invoke(app, ["segment", "list", "--json"]).stdout) == []
    again = runner.invoke(app, ["segment", "remove", segment_id])
    assert again.exit_code == 1 and "(code segment_unknown)" in again.output


def test_insert_help_states_each_placement_effect(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "300")
    result = runner.invoke(app, ["segment", "insert", "--help"])
    assert result.exit_code == 0
    plain = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    text = " ".join(plain.replace("\u2502", " ").split())
    at = text.split("--at")[1].split("--version")[0]
    ripple = text.split("--ripple")[1].split("--own-lane")[0]
    own_lane = text.split("--own-lane")[1].split("--json")[0]
    assert "later" not in at.lower()
    assert "move by the segment's length" in ripple
    assert "pending edits" in ripple
    assert "chapter is added when it has one" in ripple
    assert "Move nothing" in own_lane
    assert "new track" in own_lane
    assert "level the segment was saved with" in own_lane
    assert "full level" not in own_lane
    assert "nothing ducks it unless you run `podcast edit duck`" in own_lane
    assert "dialogue segment is refused (segment_placement_unsupported)" in own_lane


def test_plain_insert_output_prints_the_skipped_chapter_line(project: Path, tmp_path: Path) -> None:
    episode = load_project(project)
    episode.chapters = [ChapterMarker(time=2.2, title="Intro")]
    save_project(episode, project)
    segment = _save_flac(tmp_path, "Ad Break", chapter_title="Ads")
    skip = "Ad Break gets no chapter. Intro already starts at 0:02"

    dry = runner.invoke(
        app, ["segment", "insert", str(project), segment.id, "--at", "2.5", "--dry-run"]
    )
    assert dry.exit_code == 0, dry.output
    assert dry.stdout.splitlines()[1] == f"{skip}."

    applied = runner.invoke(app, ["segment", "insert", str(project), segment.id, "--at", "2.5"])
    assert applied.exit_code == 0, applied.output
    assert applied.stdout.splitlines()[1] == f"{skip}."
    assert [(c.time, c.title) for c in load_project(project).chapters] == [(2.2, "Intro")]
