"""Inserting a saved segment into an episode."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from actors import HOST_PERSON, guest_actor
from podcast_mcp.cli.main import app
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.envelope_ripple import EnvPoint, level_after
from podcast_mcp.engines.ffmpeg.runtime import resolve_ffmpeg
from podcast_mcp.engines.reconciliation_state import (
    mark_reconciliation_fresh,
    reconciliation_status,
)
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    Clip,
    MediaAsset,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.models.editorial import EditDecision
from podcast_mcp.models.timeline import ChapterMarker
from podcast_mcp.pipeline.steps import write_export_qc
from podcast_mcp.project.io import RETIRED_PROJECT_FILENAME
from podcast_mcp.segments.model import (
    SEGMENT_JSON,
    MediaEntry,
    SegmentClip,
    SegmentFile,
    segment_id_for,
    segment_json,
)
from podcast_mcp.segments.store import SegmentStore, sha256_file
from podcast_mcp.services.collaboration import capabilities_for_role
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.commands import DocumentCommand

runner = CliRunner()


def _flac(out: Path, seconds: float) -> Path:
    subprocess.run(
        [
            resolve_ffmpeg(),
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=330:duration={seconds}",
            "-ar",
            "48000",
            "-ac",
            "1",
            str(out),
        ],
        check=True,
        capture_output=True,
    )
    return out


def _save(
    tmp_path: Path,
    name: str,
    *,
    role: str = "intro",
    fader_db: float = -3.0,
    lanes: tuple[int, ...] = (0,),
    chapter_title: str | None = None,
    seconds: float = 2.0,
) -> SegmentFile:
    """A real two second FLAC per lane, saved into the (test-isolated) default library."""
    folder = tmp_path / f"build-{segment_id_for(name)}"
    folder.mkdir()
    clips, media = [], {}
    for index, lane in enumerate(lanes, start=1):
        audio = f"clip-{index:02d}.flac"
        path = _flac(folder / audio, seconds)
        clips.append(
            SegmentClip(audio=audio, offset_sec=0.0, duration_sec=seconds, fade_in_ms=15, lane=lane)
        )
        media[audio] = MediaEntry(sha256=sha256_file(path), bytes=path.stat().st_size)
    segment = SegmentFile(
        id=segment_id_for(name),
        name=name,
        kind="intro",
        role=TrackRole(role),
        fader_db=fader_db,
        chapter_title=chapter_title,
        clips=clips,
        media=media,
    )
    (folder / SEGMENT_JSON).write_text(segment_json(segment), encoding="utf-8")
    result = SegmentStore().add(folder)
    return SegmentStore().get(result.id, result.version)


@pytest.fixture
def project(tmp_path: Path, ten_second_silence_wav: Path) -> str:
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    proj = load_project(Path(path))
    shutil.copyfile(ten_second_silence_wav, Path(path).parent / "raw" / "host.wav")
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        ),
        Track(
            id="jingles",
            label="Jingles",
            role=TrackRole.INTRO,
            fader_db=-3.0,
        ),
    ]
    proj.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=4.0, timeline_start=0.0),
        Clip(id="c2", track_id="host", source_start=6.0, source_end=10.0, timeline_start=4.0),
    ]
    proj.chapters = [ChapterMarker(time=6.0, title="Later")]
    save_project(proj, Path(path))
    return path


def _layout(path: str) -> list[tuple[str, str, float, float]]:
    return sorted(
        (
            c.track_id,
            c.segment_ref.segment_id if c.segment_ref else "-",
            c.timeline_start,
            c.timeline_end,
        )
        for c in load_project(Path(path)).clips
    )


def _insert(path: str, segment_id: str, at: float | str, *extra: str):
    return runner.invoke(app, ["segment", "insert", path, segment_id, "--at", str(at), *extra])


def test_insert_opens_time_and_places_the_segment_with_a_reference(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "Warm Intro", chapter_title="Welcome")

    result = _insert(project, segment.id, 4.0, "--json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["operation"] == "insert_segment"
    loaded = load_project(Path(project))
    by_id = {c.id: c for c in loaded.clips}
    assert by_id["c1"].timeline_end == 4.0
    assert by_id["c2"].timeline_start == pytest.approx(6.0)
    placed = [c for c in loaded.clips if c.segment_ref]
    assert len(placed) == 1
    clip = placed[0]
    # Lane 0 of a non-dialogue segment lands on the project's track of that role.
    assert (clip.track_id, clip.timeline_start, clip.timeline_end) == ("jingles", 4.0, 6.0)
    assert (clip.fade_in_ms, clip.source_start, clip.source_end) == (15, 0.0, 2.0)
    assert clip.segment_ref.segment_id == segment.id
    assert clip.segment_ref.version == 1
    assert clip.segment_ref.content_sha256 == segment.content_sha256
    source = loaded.source_by_id(clip.source_id)
    assert source is not None
    copied = Path(project).parent / source.path
    assert sha256_file(copied) == segment.media["clip-01.flac"].sha256
    assert loaded.timeline.duration_sec == pytest.approx(10.0)
    # Later chapters move with the content; the segment's own chapter marks the start.
    assert [(c.time, c.title) for c in loaded.chapters] == [(4.0, "Welcome"), (8.0, "Later")]
    assert [r["type"] for r in DocumentSyncService.open(project).store.commands_after(0)] == [
        "InsertSegment"
    ]


def test_insert_is_one_undo_step_and_redo_puts_it_back(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Warm Intro", role="dialogue", lanes=(0, 1))
    before = _layout(project)
    tracks_before = [t.id for t in load_project(Path(project)).tracks]

    assert _insert(project, segment.id, 2.0).exit_code == 0
    after = _layout(project)
    assert after != before

    assert runner.invoke(app, ["undo", "--project", project]).exit_code == 0
    assert _layout(project) == before
    assert [t.id for t in load_project(Path(project)).tracks] == tracks_before

    assert runner.invoke(app, ["redo", "--project", project]).exit_code == 0
    assert _layout(project) == after


def test_tampered_library_audio_is_refused_and_nothing_changes(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "Warm Intro")
    before = _layout(project)
    audio = SegmentStore().path(segment.id, 1) / "clip-01.flac"
    audio.write_bytes(audio.read_bytes()[:-8] + b"tampered")

    result = _insert(project, segment.id, 4.0)

    assert result.exit_code == 1
    assert "segment_hash_mismatch" in result.output
    assert _layout(project) == before
    assert not list((Path(project).parent / "raw").glob("segment-*"))


def test_audio_changed_while_copying_is_refused(
    tmp_path: Path, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hash is checked on the project's copy, not only on the library file."""
    from podcast_mcp.services.document import segment_insert

    segment = _save(tmp_path, "Warm Intro")
    real_copy = shutil.copyfile

    def corrupting_copy(src, dst, **kwargs):
        real_copy(src, dst, **kwargs)
        Path(dst).write_bytes(Path(dst).read_bytes() + b"x")
        return dst

    monkeypatch.setattr(segment_insert.shutil, "copyfile", corrupting_copy)
    result = _insert(project, segment.id, 4.0)
    assert result.exit_code == 1
    assert "segment_hash_mismatch" in result.output
    assert not list((Path(project).parent / "raw").glob("segment-*"))
    assert not list((Path(project).parent / "raw").glob(".segment-*"))


def test_a_layout_longer_than_a_day_is_refused(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Warm Intro")
    before = _layout(project)
    manifest = SegmentStore().path(segment.id, 1) / SEGMENT_JSON
    crafted = json.loads(manifest.read_text(encoding="utf-8"))
    crafted["clips"][0]["offset_sec"] = 1e300
    manifest.write_text(json.dumps(crafted), encoding="utf-8")

    result = _insert(project, segment.id, 4.0)

    assert result.exit_code == 1
    assert "segment_media_invalid" in result.output
    assert _layout(project) == before
    assert not list((Path(project).parent / "raw").glob("segment-*"))


@pytest.mark.parametrize(
    ("field", "value"),
    [("fade_in_ms", 10**400), ("fade_out_ms", 4_000_000), ("duration_sec", 1e-320)],
)
def test_a_crafted_fade_or_sliver_is_refused_before_any_copy(
    tmp_path: Path, project: str, field: str, value: float
) -> None:
    segment = _save(tmp_path, "Warm Intro")
    before = _layout(project)
    manifest = SegmentStore().path(segment.id, 1) / SEGMENT_JSON
    crafted = json.loads(manifest.read_text(encoding="utf-8"))
    crafted["clips"][0][field] = value
    manifest.write_text(json.dumps(crafted), encoding="utf-8")

    result = _insert(project, segment.id, 4.0)

    assert result.exit_code == 1
    assert "segment_media_invalid" in result.output
    assert _layout(project) == before
    assert not list((Path(project).parent / "raw").glob("segment-*"))


def test_missing_segment_and_version_are_refused(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Warm Intro")
    before = _layout(project)

    unknown = _insert(project, "nothing-12345678", 1.0)
    assert unknown.exit_code == 1 and "segment_unknown" in unknown.output

    no_version = _insert(project, segment.id, 1.0, "--version", "7")
    assert no_version.exit_code == 1 and "segment_unknown" in no_version.output
    assert _layout(project) == before


@pytest.mark.parametrize("at", ["-1", "10.5", "nan", "inf"])
def test_a_position_off_the_timeline_is_refused(tmp_path: Path, project: str, at: str) -> None:
    segment = _save(tmp_path, "Warm Intro")
    before = _layout(project)

    result = _insert(project, segment.id, float(at))

    assert result.exit_code == 1
    assert "segment_position_out_of_range" in result.output
    assert _layout(project) == before


def test_the_start_and_the_end_of_the_timeline_are_valid_positions(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "Warm Intro")
    assert _insert(project, segment.id, 0.0).exit_code == 0
    assert _insert(project, segment.id, 10.0).exit_code == 0
    placed = sorted(
        (c.timeline_start, c.timeline_end)
        for c in load_project(Path(project)).clips
        if c.segment_ref
    )
    assert placed == [(0.0, 2.0), (10.0, 12.0)]


def test_inserting_the_same_segment_twice_stores_its_audio_once(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "Warm Intro")
    assert _insert(project, segment.id, 0.0).exit_code == 0
    assert _insert(project, segment.id, 6.0).exit_code == 0
    loaded = load_project(Path(project))
    assert len(list((Path(project).parent / "raw").glob("segment-*"))) == 1
    assert len([s for s in loaded.sources if s.id.startswith("seg_")]) == 1
    assert not list((Path(project).parent / "raw").glob(".segment-*"))


def test_a_dialogue_segment_gets_its_own_track_with_the_segment_level(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "Sponsor Read", role="dialogue", fader_db=-6.0)
    assert _insert(project, segment.id, 4.0).exit_code == 0
    loaded = load_project(Path(project))
    new = [t for t in loaded.tracks if t.id not in ("host", "jingles")]
    assert [(t.role, t.fader_db, t.label) for t in new] == [
        (TrackRole.DIALOGUE, -6.0, "Sponsor Read")
    ]
    # A dialogue track is in every ripple, so the speakers stay in sync.
    host = {c.id: c.timeline_start for c in loaded.clips if c.track_id == "host"}
    assert host["c2"] == pytest.approx(6.0)


def test_each_lane_gets_its_own_track_and_a_new_role_makes_a_track(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "Bed And Voice", role="music", lanes=(0, 1))
    assert _insert(project, segment.id, 4.0).exit_code == 0
    loaded = load_project(Path(project))
    placed = {c.track_id: c for c in loaded.clips if c.segment_ref}
    assert len(placed) == 2
    music = [t for t in loaded.tracks if t.role is TrackRole.MUSIC]
    assert [t.id for t in music] == sorted(placed)
    assert all(t.fader_db == -3.0 for t in music)
    assert all(c.timeline_start == 4.0 for c in placed.values())
    # The music tracks are edited tracks, so they open the time too and stay aligned.
    assert load_project(Path(project)).timeline.duration_sec == pytest.approx(10.0)


def test_a_pending_decision_after_the_point_moves_with_the_content(
    tmp_path: Path, project: str
) -> None:
    proj = load_project(Path(project))
    proj.editorial.edit_decisions = [
        EditDecision(
            id="later", track_id="host", start=5.0, end=5.5, applied=False, timebase="timeline"
        ),
        EditDecision(
            id="earlier", track_id="host", start=1.0, end=1.5, applied=False, timebase="timeline"
        ),
    ]
    save_project(proj, Path(project))
    segment = _save(tmp_path, "Warm Intro")

    assert _insert(project, segment.id, 4.0).exit_code == 0

    moved = {d.id: (d.start, d.end) for d in load_project(Path(project)).editorial.edit_decisions}
    assert moved == {"later": (7.0, 7.5), "earlier": (1.0, 1.5)}


def test_a_stale_file_at_the_raw_name_is_never_trusted(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Warm Intro")
    digest = segment.media["clip-01.flac"].sha256
    stale = Path(project).parent / "raw" / f"segment-{digest}.flac"
    stale.write_bytes(b"not the audio")

    assert _insert(project, segment.id, 4.0).exit_code == 0

    assert sha256_file(stale) == digest
    source = next(s for s in load_project(Path(project)).sources if s.id.startswith("seg_"))
    assert source.duration_sec == pytest.approx(2.0, abs=0.1)
    assert source.path == f"raw/segment-{digest}.flac"


def test_an_editor_share_cannot_insert_a_segment(tmp_path: Path, project: str) -> None:
    from podcast_mcp.services.document_sync import DocumentSyncService

    segment = _save(tmp_path, "Warm Intro")
    before = _layout(project)
    command = DocumentCommand(
        type="InsertSegment",
        payload={"segment_id": segment.id, "at": 4.0},
        client_id="guest",
        client_seq=None,
        role="guest",
    )
    with pytest.raises(PermissionError, match="InsertSegment"):
        DocumentSyncService.open(project).submit(
            command, actor=guest_actor(capabilities_for_role("editor"))
        )
    assert _layout(project) == before


def test_a_dialogue_segment_named_like_a_speaker_does_not_join_that_speaker(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "host", role="dialogue")
    assert _insert(project, segment.id, 4.0).exit_code == 0
    loaded = load_project(Path(project))
    new = [t for t in loaded.tracks if t.id not in ("host", "jingles")]
    assert len(new) == 1
    assert new[0].speaker == "host (segment)" and new[0].label == "host (segment)"
    assert [t.speaker for t in loaded.tracks if t.id == "host"] == ["Host"]


def test_an_old_clip_has_no_segment_ref_key_on_disk(project: str) -> None:
    text = Path(project).read_text(encoding="utf-8")
    assert "segment_ref" not in text


def test_insert_at_start_and_end_resolve_to_the_timeline_edges(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "Warm Intro")

    assert _insert(project, segment.id, 0, "--json").exit_code == 0
    result = runner.invoke(app, ["segment", "insert", project, segment.id, "--at", "end", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["at"] == pytest.approx(10.0)
    placed = sorted(
        (c.timeline_start, c.timeline_end)
        for c in load_project(Path(project)).clips
        if c.segment_ref
    )
    assert placed == [(0.0, 2.0), (10.0, 12.0)]

    started = runner.invoke(
        app, ["segment", "insert", project, segment.id, "--at", " Start ", "--json"]
    )
    assert started.exit_code == 0, started.output
    assert json.loads(started.output)["at"] == 0.0


@pytest.mark.parametrize("at", ["middle", "-1", "99"])
def test_insert_refuses_a_position_that_is_not_on_the_timeline(
    tmp_path: Path, project: str, at: str
) -> None:
    segment = _save(tmp_path, "Warm Intro")
    before = _layout(project)

    result = runner.invoke(app, ["segment", "insert", project, segment.id, "--at", at])

    assert result.exit_code != 0
    assert "segment_position_out_of_range" in result.output
    assert _layout(project) == before


def test_dry_run_reports_what_moves_and_changes_nothing(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Warm Intro", chapter_title="Welcome", role="dialogue", lanes=(0, 1))
    before_bytes = Path(project).read_bytes()
    raw_files = sorted(p.name for p in (Path(project).parent / "raw").iterdir())

    result = runner.invoke(
        app, ["segment", "insert", project, segment.id, "--at", "4", "--dry-run", "--json"]
    )

    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["dry_run"] is True
    assert report["duration_sec"] == pytest.approx(2.0)
    assert report["timeline_duration_before_sec"] == pytest.approx(8.0)
    assert report["timeline_duration_after_sec"] == pytest.approx(10.0)
    assert report["clips_moved"] == 1
    assert report["chapters_moved"] == [{"title": "Later", "from": 6.0, "to": 8.0}]
    assert report["chapter_added"] == "Welcome"
    assert len(report["tracks_added"]) == 2
    assert Path(project).read_bytes() == before_bytes
    assert sorted(p.name for p in (Path(project).parent / "raw").iterdir()) == raw_files
    assert DocumentSyncService.open(project).store.commands_after(0) == []

    text = runner.invoke(
        app, ["segment", "insert", project, segment.id, "--at", "end", "--dry-run"]
    )
    assert text.exit_code == 0, text.output
    assert "Nothing was changed" in text.output


def _preview_route(project: str, segment_id: str, **query: object):
    client = TestClient(create_app(), client=("127.0.0.1", 50000))
    return client.get(
        f"/api/segments/{segment_id}/insert-preview", params={"path": project, **query}
    )


def test_the_preview_route_returns_the_dry_run_and_writes_nothing(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "Warm Intro", chapter_title="Welcome", role="dialogue", lanes=(0, 1))
    before_bytes = Path(project).read_bytes()
    raw_files = sorted(p.name for p in (Path(project).parent / "raw").iterdir())
    commands = DocumentSyncService.open(project).store.commands_after(0)

    res = _preview_route(project, segment.id, at="4")

    assert res.status_code == 200, res.text
    cli = runner.invoke(
        app, ["segment", "insert", project, segment.id, "--at", "4", "--dry-run", "--json"]
    )
    assert res.json() == json.loads(cli.output)
    assert res.json()["clips_moved"] == 1
    assert res.json()["chapters_moved"] == [{"title": "Later", "from": 6.0, "to": 8.0}]
    assert _preview_route(project, segment.id, at="END", version=1).json()["at"] == 8.0
    assert Path(project).read_bytes() == before_bytes
    assert sorted(p.name for p in (Path(project).parent / "raw").iterdir()) == raw_files
    assert DocumentSyncService.open(project).store.commands_after(0) == commands


@pytest.mark.parametrize(
    ("segment_id", "query", "status", "code"),
    [
        ("nope-00000000", {"at": "1"}, 404, "segment_unknown"),
        ("known", {"at": "500"}, 400, "segment_position_out_of_range"),
        ("known", {"at": "soon"}, 400, "segment_position_out_of_range"),
        ("known", {"at": "1", "version": 0}, 400, "segment_version_invalid"),
        ("known", {"at": "1", "version": 9}, 404, "segment_unknown"),
    ],
)
def test_the_preview_route_refuses_with_a_code(
    tmp_path: Path, project: str, segment_id: str, query: dict[str, object], status: int, code: str
) -> None:
    segment = _save(tmp_path, "Warm Intro")
    before_bytes = Path(project).read_bytes()

    res = _preview_route(project, segment.id if segment_id == "known" else segment_id, **query)

    assert res.status_code == status, res.text
    assert res.headers["X-Sharecut-Error-Code"] == code
    assert Path(project).read_bytes() == before_bytes
    assert DocumentSyncService.open(project).store.commands_after(0) == []


def test_the_preview_route_is_host_only(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Warm Intro")
    client = TestClient(create_app(), client=("127.0.0.1", 50000))
    res = client.get(
        f"/api/segments/{segment.id}/insert-preview",
        params={"path": project, "at": "1"},
        headers={"Origin": "https://evil.example"},
    )
    assert res.status_code == 403


def test_dry_run_refuses_what_a_real_insert_refuses(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Warm Intro")

    result = runner.invoke(
        app, ["segment", "insert", project, segment.id, "--at", "50", "--dry-run"]
    )
    assert result.exit_code != 0
    assert "segment_position_out_of_range" in result.output

    missing = runner.invoke(
        app, ["segment", "insert", project, "nope-00000000", "--at", "1", "--dry-run"]
    )
    assert missing.exit_code != 0
    assert "segment_unknown" in missing.output


def test_host_mcp_tools_list_show_save_and_insert(tmp_path: Path, project: str) -> None:
    from podcast_mcp.mcp.tools import segments as tools

    assert json.loads(tools.segment_list_tool()) == []
    clip = load_project(Path(project)).clips[0]
    saved = json.loads(
        tools.segment_save_tool(project, "Cold Open", clip_ids=[clip.id], kind="intro")
    )
    assert saved["status"] == "added"
    again = json.loads(tools.segment_save_tool(project, "Cold Open", time_range="0:00-0:04"))
    assert again["id"] == saved["id"]

    rows = json.loads(tools.segment_list_tool())
    assert [r["id"] for r in rows] == [saved["id"]]
    shown = json.loads(tools.segment_show_tool(saved["id"]))
    assert shown["name"] == "Cold Open"
    assert shown["versions"] == [saved["version"]]

    before = _layout(project)
    preview = json.loads(tools.segment_insert_tool(project, saved["id"], "end", dry_run=True))
    assert preview["dry_run"] is True
    assert _layout(project) == before

    result = json.loads(tools.segment_insert_tool(project, saved["id"], "start"))
    assert result["operation"] == "insert_segment"
    assert result["at"] == 0.0
    placed = [c for c in load_project(Path(project)).clips if c.segment_ref]
    assert len(placed) == 1 and placed[0].timeline_start == 0.0
    assert [r["type"] for r in DocumentSyncService.open(project).store.commands_after(0)] == [
        "InsertSegment"
    ]

    assert runner.invoke(app, ["undo", "--project", project]).exit_code == 0
    assert _layout(project) == before

    numeric = json.loads(tools.segment_insert_tool(project, saved["id"], 4.0))
    assert numeric["at"] == 4.0


def test_host_mcp_segment_tools_refuse_with_codes(tmp_path: Path, project: str) -> None:
    from podcast_mcp.mcp.tools import segments as tools
    from podcast_mcp.util.coded_error import CodedValueError

    with pytest.raises(CodedValueError) as unknown:
        tools.segment_show_tool("nope-00000000")
    assert unknown.value.code == "segment_unknown"
    with pytest.raises(CodedValueError) as selection:
        tools.segment_save_tool(project, "X")
    assert selection.value.code == "segment_selection_invalid"
    segment = _save(tmp_path, "Warm Intro")
    with pytest.raises(CodedValueError) as where:
        tools.segment_insert_tool(project, segment.id, 99.0)
    assert where.value.code == "segment_position_out_of_range"


def test_segment_tools_are_registered_for_the_host_and_absent_for_guests() -> None:
    import asyncio

    from podcast_mcp.services.remote_mcp.allowlist import ALL_GUEST_TOOLS
    from podcast_mcp.services.remote_mcp.tools import TOOL_HANDLERS

    names = {
        "segment_list_tool",
        "segment_show_tool",
        "segment_save_tool",
        "segment_insert_tool",
        "segment_drift_tool",
    }
    registered = {t.name for t in asyncio.run(mcp_server.mcp.list_tools())}
    assert names <= registered
    assert names.isdisjoint(ALL_GUEST_TOOLS)
    assert names.isdisjoint(TOOL_HANDLERS)
    assert not any("segment" in name for name in ALL_GUEST_TOOLS if "chapter" not in name)


def test_the_journal_names_the_version_that_went_in(tmp_path: Path, project: str) -> None:
    first = _save(tmp_path, "Warm Intro")
    assert _insert(project, first.id, 0).exit_code == 0
    second_dir = tmp_path / "second"
    second_dir.mkdir()
    # Same name, other audio: the next version.
    audio = _flac(second_dir / "clip-01.flac", 2.5)
    newer = first.model_copy(
        update={
            "clips": [first.clips[0].model_copy(update={"duration_sec": 2.5})],
            "media": {
                "clip-01.flac": MediaEntry(sha256=sha256_file(audio), bytes=audio.stat().st_size)
            },
        }
    )
    (second_dir / SEGMENT_JSON).write_text(segment_json(newer), encoding="utf-8")
    assert SegmentStore().add(second_dir).version == 2

    stored = DocumentSyncService.open(project).store.commands_after(0)
    assert stored[0]["payload"]["version"] == 1
    inserted = json.loads(
        runner.invoke(app, ["segment", "insert", project, first.id, "--at", "end", "--json"]).output
    )
    assert inserted["segment_version"] == 2
    again = DocumentSyncService.open(project).store.commands_after(0)
    assert [c["payload"]["version"] for c in again] == [1, 2]
    assert again[1]["payload"]["at"] == "end"


def test_end_is_resolved_under_the_lock_not_from_a_snapshot(tmp_path: Path, project: str) -> None:
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document import insert_saved_segment

    segment = _save(tmp_path, "Warm Intro")
    stale = ProjectWorkspace.open(project)
    # Another writer appends 3 s after the workspace was opened.
    other = ProjectWorkspace.open(project)

    def _append(p) -> None:
        p.clips.append(
            Clip(id="c3", track_id="host", source_start=0.0, source_end=3.0, timeline_start=8.0)
        )

    other.mutate("before append", "after append", _append)
    result = insert_saved_segment(stale, segment.id, "end")

    assert result.at == pytest.approx(11.0)
    placed = [c for c in load_project(Path(project)).clips if c.segment_ref]
    assert placed[0].timeline_start == pytest.approx(11.0)


@pytest.mark.parametrize("version", ["0", "-2"])
def test_a_bad_version_has_the_same_code_on_both_paths(
    tmp_path: Path, project: str, version: str
) -> None:
    segment = _save(tmp_path, "Warm Intro")
    for extra in ([], ["--dry-run"]):
        result = runner.invoke(
            app,
            ["segment", "insert", project, segment.id, "--at", "1", "--version", version, *extra],
        )
        assert result.exit_code != 0
        assert "segment_version_invalid" in result.output, result.output
    from podcast_mcp.services.document_sync.payloads import validate_payload
    from podcast_mcp.util.coded_error import CodedValueError

    for bad in (0, True, "2", 1.5):
        with pytest.raises(CodedValueError) as raised:
            validate_payload("InsertSegment", {"segment_id": "x", "at": 1.0, "version": bad})
        assert raised.value.code == "segment_version_invalid"


@pytest.mark.parametrize("at", ["End", " START ", "soon", "1_0", "0x10", "nan", True, None])
def test_the_mcp_position_goes_through_the_one_parser(
    tmp_path: Path, project: str, at: object
) -> None:
    from podcast_mcp.mcp.tools import segments as tools
    from podcast_mcp.util.coded_error import CodedValueError

    segment = _save(tmp_path, "Warm Intro")
    before = _layout(project)
    if isinstance(at, str) and at.strip().casefold() in ("end", "start"):
        out = json.loads(tools.segment_insert_tool(project, segment.id, at, dry_run=True))
        assert out["at"] == (8.0 if at.strip().casefold() == "end" else 0.0)
        return
    with pytest.raises(CodedValueError) as raised:
        tools.segment_insert_tool(project, segment.id, at)  # type: ignore[arg-type]
    assert raised.value.code == "segment_position_out_of_range"
    assert _layout(project) == before


def test_the_mcp_schema_takes_text_for_at() -> None:
    import asyncio

    tool = next(
        t for t in asyncio.run(mcp_server.mcp.list_tools()) if t.name == "segment_insert_tool"
    )
    kinds = {opt.get("type") for opt in tool.input_schema["properties"]["at"]["anyOf"]}
    assert "string" in kinds and "enum" not in json.dumps(tool.input_schema["properties"]["at"])


def test_dry_run_probes_the_audio_and_refuses_what_the_insert_refuses(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "Warm Intro")
    folder = SegmentStore().path(segment.id)
    # The layout says 2 s but the stored file is 1 s long (hash and size recorded to match).
    short = _flac(tmp_path / "short.flac", 1.0)
    (folder / "clip-01.flac").write_bytes(short.read_bytes())
    stored = json.loads((folder / SEGMENT_JSON).read_text(encoding="utf-8"))
    stored["media"]["clip-01.flac"] = {"sha256": sha256_file(short), "bytes": short.stat().st_size}
    (folder / SEGMENT_JSON).write_text(json.dumps(stored), encoding="utf-8")

    dry = runner.invoke(app, ["segment", "insert", project, segment.id, "--at", "1", "--dry-run"])
    real = _insert(project, segment.id, 1)

    assert dry.exit_code != 0 and real.exit_code != 0
    assert "segment_media_invalid" in dry.output
    assert "segment_media_invalid" in real.output


def test_read_paths_do_not_rename_a_legacy_project_file(tmp_path: Path, project: str) -> None:
    from podcast_mcp.mcp.tools import segments as tools

    segment = _save(tmp_path, "Warm Intro")
    entry = Path(project)
    retired = entry.with_name(RETIRED_PROJECT_FILENAME)
    entry.rename(retired)

    dry = runner.invoke(
        app, ["segment", "insert", str(retired), segment.id, "--at", "end", "--dry-run"]
    )
    assert dry.exit_code == 0, dry.output
    assert retired.exists() and not entry.exists()
    json.loads(tools.segment_insert_tool(str(retired), segment.id, "end", dry_run=True))
    clip = load_project(retired).clips[0]
    tools.segment_save_tool(str(retired), "Cold Open", clip_ids=[clip.id])
    assert retired.exists() and not entry.exists()


def _revision(path: str) -> str:
    from podcast_mcp.services.document.segment_insert import timeline_revision

    return timeline_revision(load_project(Path(path)))


def _preview_wire(segment_id: str, **moved: object) -> dict[str, object]:
    return {
        "dry_run": True,
        "segment_id": segment_id,
        "segment_version": 1,
        "at": 4.0,
        "duration_sec": 2.0,
        "timeline_duration_before_sec": 8.0,
        "timeline_duration_after_sec": 10.0,
        "clips_moved": 1,
        "clips_added": 2,
        "clips_from_segment": 2,
        "chapters_moved": [{"title": "Later", "from": 6.0, "to": 8.0}],
        "chapter_added": "Welcome",
        "comments_moved": [],
        "pending_edits_moved": 0,
        "tracks_added": ["warm_intro", "warm_intro_2"],
        "tracks": {"0": "warm_intro", "1": "warm_intro_2"},
        **moved,
    }


def test_the_insert_reports_print_the_same_bytes_as_before(tmp_path: Path, project: str) -> None:
    from podcast_mcp.mcp.tools import segments as tools

    segment = _save(tmp_path, "Warm Intro", chapter_title="Welcome", role="dialogue", lanes=(0, 1))
    plain = _save(tmp_path, "Plain Sting")

    revision = _revision(project)
    preview = tools.segment_insert_tool(project, segment.id, 4.0, dry_run=True)
    assert preview == json.dumps(_preview_wire(segment.id, timeline_revision=revision), indent=2)

    no_chapter = tools.segment_insert_tool(project, plain.id, "end", dry_run=True)
    assert no_chapter == json.dumps(
        _preview_wire(
            plain.id,
            at=8.0,
            clips_moved=0,
            clips_added=1,
            clips_from_segment=1,
            chapters_moved=[],
            chapter_added=None,
            tracks_added=[],
            tracks={"0": "jingles"},
            timeline_revision=revision,
        ),
        indent=2,
    )

    inserted = tools.segment_insert_tool(project, segment.id, 4.0)
    assert inserted == json.dumps(
        {
            "dry_run": False,
            "segment_id": segment.id,
            "segment_version": 1,
            "at": 4.0,
            "duration_sec": 2.0,
            "operation": "insert_segment",
            "chapter_added": "Welcome",
            "affected_tracks": ["host", "warm_intro", "warm_intro_2"],
            "clip_count": 4,
            "timeline_duration_sec": 10.0,
            "tracks": {"0": "warm_intro", "1": "warm_intro_2"},
        },
        indent=2,
    )
    cli = runner.invoke(app, ["segment", "insert", project, plain.id, "--at", "end", "--json"])
    assert cli.exit_code == 0, cli.output
    assert list(json.loads(cli.output)) == [
        key for key in json.loads(inserted) if key != "chapter_added"
    ]


def test_the_journal_keeps_the_handler_result_in_its_order(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Plain Sting")
    command = DocumentCommand(
        type="InsertSegment",
        payload={"segment_id": segment.id, "at": 2.0},
        client_id="gui",
        client_seq=None,
        role="owner",
    )

    reply = DocumentSyncService.open(project).submit(command, actor=HOST_PERSON)

    expected = {
        "operation": "insert_segment",
        "affected_tracks": ["host", "jingles"],
        "clip_count": 4,
        "timeline_duration_sec": 10.0,
        "segment_id": segment.id,
        "segment_version": 1,
        "at": 2.0,
        "duration_sec": 2.0,
        "tracks": {"0": "jingles"},
    }
    result = reply["command"]["payload"]["result"]
    assert json.dumps(result) == json.dumps(expected)
    stored = DocumentSyncService.open(project).store.commands_after(0)
    assert json.dumps(stored[0]["payload"]["result"]) == json.dumps(expected)


@pytest.mark.parametrize("dry_run", [True, False])
def test_a_refused_insert_keeps_its_code_on_every_path(
    tmp_path: Path, project: str, dry_run: bool
) -> None:
    from podcast_mcp.mcp.tools import segments as tools
    from podcast_mcp.util.coded_error import CodedValueError

    segment = _save(tmp_path, "Plain Sting")
    flags = ["--dry-run"] if dry_run else []

    with pytest.raises(CodedValueError) as refused:
        tools.segment_insert_tool(project, segment.id, 500.0, dry_run=dry_run)
    cli = runner.invoke(app, ["segment", "insert", project, segment.id, "--at", "500", *flags])

    assert refused.value.code == "segment_position_out_of_range"
    assert cli.exit_code == 1
    assert "(code segment_position_out_of_range)" in cli.output


def test_the_insert_results_are_typed_and_refuse_unknown_keys(tmp_path: Path, project: str) -> None:
    from pydantic import ValidationError

    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document import (
        SegmentInsertApplied,
        SegmentInsertPreview,
        insert_saved_segment,
        preview_segment_insert,
    )

    segment = _save(tmp_path, "Warm Intro", chapter_title="Welcome", role="dialogue", lanes=(0, 1))
    ws = ProjectWorkspace.open(project)

    preview = preview_segment_insert(ws, segment.id, 4.0)
    applied = insert_saved_segment(ws, segment.id, 4.0)

    assert isinstance(preview, SegmentInsertPreview)
    assert preview.chapters_moved[0].to == 8.0
    assert isinstance(applied, SegmentInsertApplied)
    assert applied.tracks == {"0": "warm_intro", "1": "warm_intro_2"}
    assert preview.model_dump()["chapters_moved"] == [{"title": "Later", "from": 6.0, "to": 8.0}]
    with pytest.raises(ValidationError):
        SegmentInsertPreview.model_validate({**preview.model_dump(by_alias=False), "surprise": 1})
    with pytest.raises(ValidationError):
        SegmentInsertApplied.model_validate({**applied.model_dump(), "surprise": 1})


def test_a_moved_comment_prints_the_same_bytes_as_before(tmp_path: Path, project: str) -> None:
    from podcast_mcp.mcp.tools import segments as tools
    from podcast_mcp.models.editorial import TimelineComment

    proj = load_project(Path(project))
    proj.review.comments = [
        TimelineComment(
            id="cm1", body="tighten", author="Ana", created_at="2026-11-01", timeline_start=6.0
        )
    ]
    save_project(proj, Path(project))
    segment = _save(tmp_path, "Warm Intro", chapter_title="Welcome", role="dialogue", lanes=(0, 1))

    revision = _revision(project)
    preview = tools.segment_insert_tool(project, segment.id, 4.0, dry_run=True)
    inserted = tools.segment_insert_tool(project, segment.id, 4.0)

    moved = [{"id": "cm1", "from": 6.0, "to": 8.0}]
    assert preview == json.dumps(
        _preview_wire(segment.id, comments_moved=moved, timeline_revision=revision), indent=2
    )
    assert inserted == json.dumps(
        {
            "dry_run": False,
            "segment_id": segment.id,
            "segment_version": 1,
            "at": 4.0,
            "duration_sec": 2.0,
            "operation": "insert_segment",
            "chapter_added": "Welcome",
            "affected_tracks": ["host", "warm_intro", "warm_intro_2"],
            "clip_count": 4,
            "timeline_duration_sec": 10.0,
            "tracks": {"0": "warm_intro", "1": "warm_intro_2"},
        },
        indent=2,
    )
    assert load_project(Path(project)).review.comments[0].timeline_start == 8.0


@pytest.mark.parametrize("title", [None, "  Welcome  "])
def test_a_retried_insert_returns_the_stored_result_and_inserts_once(
    tmp_path: Path, project: str, title: str | None
) -> None:
    from podcast_mcp.services.document import SegmentInsertApplied

    segment = _save(tmp_path, "Plain Sting", chapter_title=title)
    command = DocumentCommand(
        type="InsertSegment",
        payload={"segment_id": segment.id, "at": 2.0},
        client_id="gui",
        client_seq=None,
        role="owner",
    )
    first = DocumentSyncService.open(project).submit(command, actor=HOST_PERSON)
    after_first = _layout(project)

    retry = DocumentSyncService.open(project).submit(command, actor=HOST_PERSON)

    stored = first["command"]["payload"]["result"]
    assert stored.get("chapter_added") == ("Welcome" if title else None)
    assert ("chapter_added" in stored) == (title is not None)
    assert json.dumps(retry["command"]["payload"]["result"]) == json.dumps(stored)
    assert _layout(project) == after_first
    assert json.dumps(SegmentInsertApplied.model_validate(stored).journal()) == json.dumps(stored)


def test_the_web_key_lists_match_the_insert_models() -> None:
    from podcast_mcp.services.document import SegmentInsertApplied, SegmentInsertPreview

    source = (Path(__file__).parent.parent / "gui/web/src/api/segments.ts").read_text("utf-8")

    def keys(name: str) -> set[str]:
        block = re.search(rf"export const {name} = \[(.*?)\] as const", source, re.DOTALL)
        assert block, name
        return set(re.findall(r'"(\w+)"', block.group(1)))

    assert keys("SEGMENT_INSERT_PREVIEW_KEYS") == set(SegmentInsertPreview.model_fields)
    applied = SegmentInsertApplied(
        operation="insert_segment",
        segment_id="a",
        segment_version=1,
        at=0.0,
        duration_sec=1.0,
        affected_tracks=[],
        clip_count=0,
        timeline_duration_sec=None,
        tracks={},
    )
    # ``placement`` is in both lists: a ripple report leaves it out, an own_lane one carries it.
    assert keys("SEGMENT_INSERT_APPLIED_KEYS") == set(applied.journal()) | {
        "placement",
        "chapter_skipped",
        "chapter_added",
    }
    assert "chapter_added" not in applied.journal()
    assert "placement" not in applied.journal()
    assert "chapter_skipped" not in applied.journal()
    own = applied.model_copy(update={"placement": "own_lane"})
    assert set(own.journal()) == set(applied.journal()) | {"placement"}
    skipped = applied.model_copy(update={"chapter_skipped": "Sting gets no chapter. Intro x"})
    assert skipped.journal()["chapter_skipped"] == "Sting gets no chapter. Intro x"
    assert "chapter_added" not in skipped.journal()
    assert json.dumps(
        SegmentInsertApplied.model_validate(skipped.journal()).journal()
    ) == json.dumps(skipped.journal())


# --- placement: own_lane (issue #1777) -------------------------------------------------------


def _with_music_bed(path: str) -> None:
    """An existing music track holding one clip, so an own_lane insert has something to share with."""
    proj = load_project(Path(path))
    proj.tracks.append(
        Track(
            id="bed",
            label="Bed",
            role=TrackRole.MUSIC,
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        )
    )
    proj.clips.append(
        Clip(id="bed1", track_id="bed", source_start=0.0, source_end=8.0, timeline_start=0.0)
    )
    save_project(proj, Path(path))


def _clip_rows(path: str) -> list[tuple[str, str, float, float, float, float]]:
    return sorted(
        (c.id, c.track_id, c.timeline_start, c.timeline_end, c.source_start, c.source_end)
        for c in load_project(Path(path)).clips
        if c.segment_ref is None
    )


def test_own_lane_moves_nothing_and_does_not_split_a_straddling_clip(
    tmp_path: Path, project: str
) -> None:
    _with_music_bed(project)
    segment = _save(tmp_path, "Under Bed", role="music", chapter_title="Bed starts")
    before = _clip_rows(project)
    before_project = load_project(Path(project))

    # 2.0 is inside the host's first clip (0 to 4).
    result = _insert(project, segment.id, 2.0, "--own-lane", "--json")

    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["placement"] == "own_lane"
    assert report["affected_tracks"] == []
    assert _clip_rows(project) == before
    after = load_project(Path(project))
    assert [c.id for c in after.clips if c.track_id == "host"] == ["c1", "c2"]
    # The existing music track is untouched; the segment is on a new track of its own.
    assert [c.id for c in after.clips if c.track_id == "bed"] == ["bed1"]
    placed = [c for c in after.clips if c.segment_ref]
    assert len(placed) == 1
    assert placed[0].track_id not in {t.id for t in before_project.tracks}
    assert (placed[0].timeline_start, placed[0].timeline_end) == (2.0, 4.0)
    new_track = after.track_by_id(placed[0].track_id)
    assert new_track is not None
    assert (new_track.role, new_track.label, new_track.fader_db) == (
        TrackRole.MUSIC,
        "Under Bed",
        -3.0,
    )
    assert report["tracks"] == {"0": new_track.id}
    # The chapter is added at the point and the existing one stays where it was.
    assert [(c.time, c.title) for c in after.chapters] == [(2.0, "Bed starts"), (6.0, "Later")]
    assert after.timeline.duration_sec == pytest.approx(8.0)


def test_a_japanese_named_segment_gets_a_labelled_track_with_an_id_that_stays_free(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "\u30a4\u30f3\u30c8\u30ed", role="music")
    assert segment.id == "segment-0b528ed0"

    assert _insert(project, segment.id, 2.0, "--own-lane").exit_code == 0
    assert _insert(project, segment.id, 2.0, "--own-lane").exit_code == 0

    tracks = load_project(Path(project)).tracks
    new = [t for t in tracks if t.label.startswith(segment.name)]
    assert [(t.id, t.label) for t in new] == [
        ("track", "\u30a4\u30f3\u30c8\u30ed"),
        ("segment", "\u30a4\u30f3\u30c8\u30ed (segment)"),
    ]
    assert len({t.id for t in tracks}) == len(tracks)


def test_own_lane_never_reuses_the_track_of_the_same_role(tmp_path: Path, project: str) -> None:
    # The project's intro track would take lane 0 of an intro segment when it ripples.
    segment = _save(tmp_path, "Warm Intro")
    assert _insert(project, segment.id, 4.0, "--own-lane").exit_code == 0
    after = load_project(Path(project))
    assert [c.id for c in after.clips if c.track_id == "jingles"] == []
    placed = [c for c in after.clips if c.segment_ref]
    assert [c.track_id for c in placed] == ["warm_intro"]


def test_own_lane_gives_every_lane_a_new_track(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Bed And Voice", role="music", lanes=(0, 1))
    result = _insert(project, segment.id, 4.0, "--own-lane", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["tracks"] == {"0": "bed_and_voice", "1": "bed_and_voice_2"}
    after = load_project(Path(project))
    assert [t.id for t in after.tracks] == ["host", "jingles", "bed_and_voice", "bed_and_voice_2"]
    assert [t.label for t in after.tracks[2:]] == ["Bed And Voice", "Bed And Voice 2"]
    assert _clip_rows(project) == [
        ("c1", "host", 0.0, 4.0, 0.0, 4.0),
        ("c2", "host", 4.0, 8.0, 6.0, 10.0),
    ]


def test_own_lane_twice_adds_a_second_track_each_time(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Bed", role="music")
    assert _insert(project, segment.id, 1.0, "--own-lane").exit_code == 0
    assert _insert(project, segment.id, 3.0, "--own-lane").exit_code == 0
    after = load_project(Path(project))
    music = [(t.id, t.label) for t in after.tracks if t.role is TrackRole.MUSIC]
    assert music == [("bed", "Bed"), ("bed_segment", "Bed (segment)")]


def test_own_lane_refuses_a_dialogue_segment_and_changes_nothing(
    tmp_path: Path, project: str
) -> None:
    from podcast_mcp.mcp.tools import segments as tools
    from podcast_mcp.util.coded_error import CodedValueError

    segment = _save(tmp_path, "Sponsor Read", role="dialogue")
    before = Path(project).read_bytes()
    commands = DocumentSyncService.open(project).store.commands_after(0)

    for dry_run in (False, True):
        with pytest.raises(CodedValueError) as refused:
            tools.segment_insert_tool(
                project, segment.id, 2.0, dry_run=dry_run, placement="own_lane"
            )
        assert refused.value.code == "segment_placement_unsupported"
        assert "dialogue" in str(refused.value)
    assert Path(project).read_bytes() == before
    assert DocumentSyncService.open(project).store.commands_after(0) == commands
    assert not [p for p in (Path(project).parent / "raw").iterdir() if "segment-" in p.name]


def test_own_lane_grows_the_duration_when_the_segment_runs_past_the_end(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "Outro Bed", role="music")
    # The fixture's clips end at 8 s, so a 2 s segment at 7 s ends at 9 s.
    assert _insert(project, segment.id, 7.0, "--own-lane").exit_code == 0
    assert load_project(Path(project)).timeline.duration_sec == pytest.approx(9.0)


def test_own_lane_dry_run_matches_the_apply_including_track_ids(
    tmp_path: Path, project: str
) -> None:
    _with_music_bed(project)
    segment = _save(tmp_path, "Under Bed", role="music", lanes=(0, 1), chapter_title="Bed")
    before = Path(project).read_bytes()

    preview = runner.invoke(
        app,
        [
            "segment",
            "insert",
            project,
            segment.id,
            "--at",
            "2",
            "--own-lane",
            "--dry-run",
            "--json",
        ],
    )
    assert preview.exit_code == 0, preview.output
    assert Path(project).read_bytes() == before
    report = json.loads(preview.output)
    assert report["placement"] == "own_lane"
    assert report["clips_moved"] == 0
    assert report["chapters_moved"] == []
    assert report["comments_moved"] == []
    assert report["pending_edits_moved"] == 0
    assert report["tracks_added"] == ["under_bed", "under_bed_2"]

    applied = _insert(project, segment.id, 2.0, "--own-lane", "--json")
    assert applied.exit_code == 0, applied.output
    result = json.loads(applied.output)
    assert result["tracks"] == report["tracks"]
    assert result["placement"] == "own_lane"
    after = load_project(Path(project))
    assert [t.id for t in after.tracks][-2:] == report["tracks_added"]
    assert after.timeline.duration_sec == pytest.approx(report["timeline_duration_after_sec"])


def _set_chapters(path: str, chapters: list[tuple[float, str]]) -> None:
    proj = load_project(Path(path))
    proj.chapters = [ChapterMarker(time=t, title=title) for t, title in chapters]
    save_project(proj, Path(path))


def _chapter_list(path: str) -> list[tuple[float, str]]:
    return [(c.time, c.title) for c in load_project(Path(path)).chapters]


def test_own_lane_adds_no_chapter_when_the_same_title_is_already_there(
    tmp_path: Path, project: str
) -> None:
    _set_chapters(project, [(2.0, "Bed starts"), (6.0, "Later")])
    segment = _save(tmp_path, "Under Bed", role="music", chapter_title="Bed starts")

    result = _insert(project, segment.id, 2.0, "--own-lane", "--json")

    assert result.exit_code == 0, result.output
    assert _chapter_list(project) == [(2.0, "Bed starts"), (6.0, "Later")]
    assert [c for c in load_project(Path(project)).clips if c.segment_ref]


def test_inserting_the_same_own_lane_segment_twice_keeps_one_chapter(
    tmp_path: Path, project: str
) -> None:
    _set_chapters(project, [])
    segment = _save(tmp_path, "Under Bed", role="music", chapter_title="Bed starts")

    assert _insert(project, segment.id, 2.0, "--own-lane").exit_code == 0
    assert _chapter_list(project) == [(2.0, "Bed starts")]
    assert _insert(project, segment.id, 2.0, "--own-lane").exit_code == 0

    assert _chapter_list(project) == [(2.0, "Bed starts")]
    after = load_project(Path(project))
    assert [t.id for t in after.tracks if t.label.startswith("Under Bed")] == [
        "under_bed",
        "under_bed_segment",
    ]


@pytest.mark.parametrize(
    ("existing", "expected_titles"),
    [
        ((2.0, "  bed STARTS "), ["  bed STARTS "]),
        ((2.0, "Intro"), ["Intro"]),
        ((2.0005, "Bed starts"), ["Bed starts"]),
        ((2.002, "Bed starts"), ["Bed starts"]),
        ((1.9995, "Bed starts"), ["Bed starts"]),
        ((2.96, "Intro"), ["Bed starts", "Intro"]),
    ],
)
def test_any_chapter_in_the_second_holds_it(
    tmp_path: Path, project: str, existing: tuple[float, str], expected_titles: list[str]
) -> None:
    _set_chapters(project, [existing])
    segment = _save(tmp_path, "Under Bed", role="music", chapter_title="Bed starts")

    assert _insert(project, segment.id, 2.0, "--own-lane").exit_code == 0

    assert sorted(title for _, title in _chapter_list(project)) == sorted(expected_titles)


def test_a_ripple_insert_still_adds_its_chapter_beside_one_at_the_same_point(
    tmp_path: Path, project: str
) -> None:
    _set_chapters(project, [(2.0, "Bed starts")])
    segment = _save(tmp_path, "Warm Intro", chapter_title="Bed starts")

    assert _insert(project, segment.id, 2.0).exit_code == 0

    assert _chapter_list(project) == [
        (2.0, "Bed starts"),
        (pytest.approx(2.0 + segment.duration_sec), "Bed starts"),
    ]


def test_a_dry_run_of_a_skipped_own_lane_chapter_reports_none_and_no_moves(
    tmp_path: Path, project: str
) -> None:
    _set_chapters(project, [(2.0, "Bed starts"), (6.0, "Later")])
    segment = _save(tmp_path, "Under Bed", role="music", chapter_title="Bed starts")
    before = Path(project).read_bytes()

    preview = runner.invoke(
        app,
        [
            "segment",
            "insert",
            project,
            segment.id,
            "--at",
            "2",
            "--own-lane",
            "--dry-run",
            "--json",
        ],
    )

    assert preview.exit_code == 0, preview.output
    assert Path(project).read_bytes() == before
    report = json.loads(preview.output)
    assert report["chapter_added"] is None
    assert report["chapters_moved"] == []
    assert _insert(project, segment.id, 2.0, "--own-lane").exit_code == 0
    assert _chapter_list(project) == [(2.0, "Bed starts"), (6.0, "Later")]


def test_a_dry_run_keeps_an_earlier_chapter_of_the_same_title_in_the_comparison(
    tmp_path: Path, project: str
) -> None:
    _set_chapters(project, [(1.0, "Bed starts"), (6.0, "Later")])
    segment = _save(tmp_path, "Warm Intro", chapter_title="Bed starts")

    preview = runner.invoke(
        app, ["segment", "insert", project, segment.id, "--at", "2", "--dry-run", "--json"]
    )

    assert preview.exit_code == 0, preview.output
    report = json.loads(preview.output)
    assert report["chapter_added"] == "Bed starts"
    assert report["chapters_moved"] == [
        {"title": "Later", "from": 6.0, "to": pytest.approx(6.0 + segment.duration_sec)}
    ]


def test_a_same_title_insert_at_another_time_adds_a_second_chapter(
    tmp_path: Path, project: str
) -> None:
    _set_chapters(project, [(6.0, "Bed starts")])
    segment = _save(tmp_path, "Under Bed", role="music", chapter_title="Bed starts")

    assert _insert(project, segment.id, 2.0, "--own-lane").exit_code == 0

    assert _chapter_list(project) == [(2.0, "Bed starts"), (6.0, "Bed starts")]


def test_a_dry_run_that_adds_the_chapter_still_reports_it(tmp_path: Path, project: str) -> None:
    _set_chapters(project, [(6.0, "Later")])
    segment = _save(tmp_path, "Under Bed", role="music", chapter_title="Bed starts")

    own = runner.invoke(
        app,
        [
            "segment",
            "insert",
            project,
            segment.id,
            "--at",
            "2",
            "--own-lane",
            "--dry-run",
            "--json",
        ],
    )
    ripple = runner.invoke(
        app, ["segment", "insert", project, segment.id, "--at", "2", "--dry-run", "--json"]
    )

    own_report, ripple_report = json.loads(own.output), json.loads(ripple.output)
    assert (own_report["chapter_added"], own_report["chapters_moved"]) == ("Bed starts", [])
    assert ripple_report["chapter_added"] == "Bed starts"
    assert [m["title"] for m in ripple_report["chapters_moved"]] == ["Later"]


def test_an_own_lane_insert_that_skips_its_chapter_is_one_undo_step(
    tmp_path: Path, project: str
) -> None:
    _set_chapters(project, [])
    segment = _save(tmp_path, "Under Bed", role="music", chapter_title="Bed starts")
    assert _insert(project, segment.id, 2.0, "--own-lane").exit_code == 0
    first = (
        _layout(project),
        _chapter_list(project),
        len(load_project(Path(project)).history.entries),
    )
    assert _insert(project, segment.id, 2.0, "--own-lane").exit_code == 0
    second = (
        _layout(project),
        _chapter_list(project),
        len(load_project(Path(project)).history.entries),
    )
    assert second[2] == first[2] + 1
    assert second[0] != first[0]

    assert runner.invoke(app, ["undo", "--project", project]).exit_code == 0
    assert (_layout(project), _chapter_list(project)) == first[:2]
    assert runner.invoke(app, ["redo", "--project", project]).exit_code == 0
    assert (_layout(project), _chapter_list(project)) == second[:2]
    assert runner.invoke(app, ["undo", "--project", project]).exit_code == 0
    assert runner.invoke(app, ["undo", "--project", project]).exit_code == 0
    assert _chapter_list(project) == []


def test_own_lane_undo_restores_the_tracks_and_redo_does_not_ripple(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "Bed", role="music", lanes=(0, 1))
    before_tracks = [t.id for t in load_project(Path(project)).tracks]
    before_clips = _clip_rows(project)

    assert _insert(project, segment.id, 2.0, "--own-lane").exit_code == 0
    after_tracks = [t.id for t in load_project(Path(project)).tracks]
    after_layout = _layout(project)
    assert after_tracks != before_tracks

    assert runner.invoke(app, ["undo", "--project", project]).exit_code == 0
    assert [t.id for t in load_project(Path(project)).tracks] == before_tracks
    assert _clip_rows(project) == before_clips

    assert runner.invoke(app, ["redo", "--project", project]).exit_code == 0
    assert [t.id for t in load_project(Path(project)).tracks] == after_tracks
    assert _layout(project) == after_layout
    assert _clip_rows(project) == before_clips

    entries = load_project(Path(project)).history.entries
    assert entries[-1].params["placement"] == "own_lane"


def test_ripple_is_the_default_and_leaves_no_placement_key_anywhere(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "Warm Intro")
    for flags in ([], ["--ripple"]):
        result = _insert(project, segment.id, 4.0, "--json", *flags)
        assert result.exit_code == 0, result.output
        assert "placement" not in json.loads(result.output)
        assert runner.invoke(app, ["undo", "--project", project]).exit_code == 0
    dry = _insert(project, segment.id, 4.0, "--dry-run", "--json", "--ripple")
    assert "placement" not in json.loads(dry.output)
    assert _insert(project, segment.id, 4.0, "--json").exit_code == 0
    proj = load_project(Path(project))
    assert "placement" not in proj.history.entries[-1].params
    stored = DocumentSyncService.open(project).store.commands_after(0)
    assert all("placement" not in json.dumps(row) for row in stored)
    last = proj.document_sync.last_command
    assert last is None or "placement" not in json.dumps(last.model_dump(mode="json"))


def test_the_own_lane_value_is_journaled_with_the_command(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Bed", role="music")
    assert _insert(project, segment.id, 2.0, "--own-lane").exit_code == 0
    stored = DocumentSyncService.open(project).store.commands_after(0)
    assert stored[-1]["payload"]["placement"] == "own_lane"


def test_the_cli_refuses_both_placement_flags(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Bed", role="music")
    before = Path(project).read_bytes()
    result = _insert(project, segment.id, 2.0, "--ripple", "--own-lane")
    assert result.exit_code != 0
    plain = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    assert "--ripple" in plain and "--own-lane" in plain
    assert Path(project).read_bytes() == before


def test_the_cli_hints_at_ducking_for_an_own_lane_insert(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Bed", role="music")
    result = _insert(project, segment.id, 2.0, "--own-lane")
    assert result.exit_code == 0, result.output
    assert "podcast edit duck" in result.output
    assert "level the segment was saved with" in result.output


def test_the_cli_own_lane_help_mentions_the_chapter_rule() -> None:
    result = runner.invoke(app, ["segment", "insert", "--help"])
    assert result.exit_code == 0, result.output
    plain = " ".join(re.sub(r"\x1b\[[0-9;]*m", "", result.output).replace("│", " ").split())
    assert (
        "the segment's chapter is added when it has one unless another chapter already starts "
        "in that second"
    ) in plain


def test_the_cli_ripple_help_mentions_the_chapter_rule() -> None:
    result = runner.invoke(app, ["segment", "insert", "--help"])
    assert result.exit_code == 0, result.output
    plain = " ".join(re.sub(r"\x1b\[[0-9;]*m", "", result.output).replace("│", " ").split())
    assert (
        "the segment's chapter is added when it has one, unless another chapter starts in "
        "that second"
    ) in plain


def test_the_cli_dry_run_formats_singular_and_plural_move_counts(
    tmp_path: Path, project: str
) -> None:
    from podcast_mcp.models.editorial import TimelineComment

    segment = _save(tmp_path, "Counted Intro")
    proj = load_project(Path(project))
    proj.review.comments = [
        TimelineComment(
            id="cm1", body="note", author="Ana", created_at="2026-11-01", timeline_start=6.0
        )
    ]
    proj.editorial.edit_decisions = [
        EditDecision(
            id="ed1", track_id="host", start=5.0, end=5.5, applied=False, timebase="timeline"
        )
    ]
    save_project(proj, Path(project))

    singular = _insert(project, segment.id, 4.0, "--dry-run")
    assert singular.exit_code == 0, singular.output
    assert "1 clip, 1 chapter, 1 comment and 1 pending edit move. Nothing was changed." in (
        singular.output
    )

    proj = load_project(Path(project))
    proj.chapters.append(ChapterMarker(time=7.0, title="Endgame"))
    proj.review.comments.append(
        TimelineComment(
            id="cm2", body="note 2", author="Ana", created_at="2026-11-01", timeline_start=7.0
        )
    )
    proj.editorial.edit_decisions.append(
        EditDecision(
            id="ed2", track_id="host", start=6.5, end=7.0, applied=False, timebase="timeline"
        )
    )
    save_project(proj, Path(project))

    plural = _insert(project, segment.id, 0.0, "--dry-run")
    assert plural.exit_code == 0, plural.output
    assert "2 clips, 2 chapters, 2 comments and 2 pending edits move. Nothing was changed." in (
        plural.output
    )


def test_the_mcp_tool_takes_a_placement(tmp_path: Path, project: str) -> None:
    from podcast_mcp.mcp.tools import segments as tools

    segment = _save(tmp_path, "Bed", role="music")
    dry = json.loads(
        tools.segment_insert_tool(project, segment.id, 2.0, dry_run=True, placement="own_lane")
    )
    assert dry["placement"] == "own_lane"
    done = json.loads(tools.segment_insert_tool(project, segment.id, 2.0, placement="own_lane"))
    assert done["placement"] == "own_lane"
    assert "level it was saved with" in (tools.segment_insert_tool.__doc__ or "")
    assert "apply_ducking_tool" in (tools.segment_insert_tool.__doc__ or "")


def test_the_preview_route_takes_a_placement(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Bed", role="music")
    res = _preview_route(project, segment.id, at="2", placement="own_lane")
    assert res.status_code == 200, res.text
    cli = runner.invoke(
        app,
        [
            "segment",
            "insert",
            project,
            segment.id,
            "--at",
            "2",
            "--own-lane",
            "--dry-run",
            "--json",
        ],
    )
    assert res.json() == json.loads(cli.output)
    assert "placement" not in _preview_route(project, segment.id, at="2").json()
    assert "placement" not in _preview_route(project, segment.id, at="2", placement="ripple").json()
    bad = _preview_route(project, segment.id, at="2", placement="sideways")
    assert bad.status_code == 400
    assert bad.headers["X-Sharecut-Error-Code"] == "segment_placement_invalid"
    refused = _preview_route(
        project, _save(tmp_path, "Voice", role="dialogue").id, at="2", placement="own_lane"
    )
    assert refused.status_code == 400
    assert refused.headers["X-Sharecut-Error-Code"] == "segment_placement_unsupported"


def test_an_unknown_placement_has_the_same_code_on_every_path(tmp_path: Path, project: str) -> None:
    from podcast_mcp.mcp.tools import segments as tools
    from podcast_mcp.services.document_sync.payloads import validate_payload
    from podcast_mcp.util.coded_error import CodedValueError

    segment = _save(tmp_path, "Bed", role="music")
    before = Path(project).read_bytes()
    for dry_run in (False, True):
        with pytest.raises(CodedValueError) as refused:
            tools.segment_insert_tool(
                project, segment.id, 2.0, dry_run=dry_run, placement="sideways"
            )
        assert refused.value.code == "segment_placement_invalid"
    with pytest.raises(CodedValueError) as refused:
        validate_payload("InsertSegment", {"segment_id": segment.id, "at": 1.0, "placement": "x"})
    assert refused.value.code == "segment_placement_invalid"
    assert Path(project).read_bytes() == before


# --- reconciliation after an insert (issue #1777) ---------------------------------------------


def _stamp_fresh(path: str) -> None:
    proj = load_project(Path(path))
    mark_reconciliation_fresh(proj, defaults=load_defaults())
    save_project(proj, Path(path))


def _recon(path: str) -> dict:
    return reconciliation_status(load_project(Path(path)), defaults=load_defaults())


def _end(path: str) -> float:
    return max(c.timeline_end for c in load_project(Path(path)).clips)


def _two_speakers(path: str) -> None:
    proj = load_project(Path(path))
    proj.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            speaker="Guest",
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        )
    )
    proj.clips.append(
        Clip(id="g1", track_id="guest", source_start=0.0, source_end=8.0, timeline_start=0.0)
    )
    save_project(proj, Path(path))


@pytest.mark.parametrize("role", ["intro", "music"])
def test_a_ripple_insert_at_the_end_leaves_reconciliation_fresh(
    tmp_path: Path, project: str, role: str
) -> None:
    segment = _save(tmp_path, f"Fresh {role}", role=role)
    _stamp_fresh(project)
    assert _recon(project)["stale"] is False

    assert _insert(project, segment.id, _end(project)).exit_code == 0

    status = _recon(project)
    assert status["stale"] is False
    assert status["reconciliation_stale_flag"] is False
    assert status["last_reconciliation_hash"] == status["fingerprint"]
    unmoved = next(c for c in load_project(Path(project)).clips if c.id == "c2")
    assert unmoved.timeline_start == 4.0


def test_an_insert_that_moves_dialogue_marks_reconciliation_stale(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "Head Intro")
    _stamp_fresh(project)

    assert _insert(project, segment.id, 0.0).exit_code == 0

    assert _recon(project)["stale"] is True


def test_an_insert_between_dialogue_clips_on_two_tracks_marks_reconciliation_stale(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "Gap Intro")
    _two_speakers(project)
    proj = load_project(Path(project))
    for clip in proj.clips:
        if clip.id == "g1":
            clip.timeline_start = 5.01
            clip.source_end = clip.source_start + 3.0
    save_project(proj, Path(project))
    _stamp_fresh(project)

    assert _insert(project, segment.id, 5.0).exit_code == 0

    assert _recon(project)["stale"] is True


def test_an_insert_inside_a_dialogue_clip_marks_reconciliation_stale(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "Split Intro")
    _stamp_fresh(project)

    assert _insert(project, segment.id, 2.0).exit_code == 0

    assert _recon(project)["stale"] is True


def test_a_dialogue_segment_insert_marks_reconciliation_stale(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Spoken Bit", role="dialogue")
    _stamp_fresh(project)

    assert _insert(project, segment.id, 4.0).exit_code == 0

    assert _recon(project)["stale"] is True


def test_a_dialogue_segment_insert_at_end_marks_reconciliation_stale(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "End Tag", role="dialogue")
    _stamp_fresh(project)

    assert _insert(project, segment.id, "end").exit_code == 0

    assert _recon(project)["stale"] is True


def test_an_insert_that_moves_dialogue_with_a_music_bed_marks_reconciliation_stale(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "Before Bed")
    _with_music_bed(project)
    _stamp_fresh(project)

    assert _insert(project, segment.id, 4.0).exit_code == 0

    assert _recon(project)["stale"] is True


def test_an_already_stale_reconciliation_stays_stale(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Stale Intro")
    _stamp_fresh(project)
    proj = load_project(Path(project))
    proj.reconciliation_stale = True
    save_project(proj, Path(project))

    assert _insert(project, segment.id, 4.0).exit_code == 0

    assert _recon(project)["stale"] is True


def test_a_clear_flag_with_a_drifted_hash_stays_stale(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Drift Intro")
    _stamp_fresh(project)
    proj = load_project(Path(project))
    proj.last_reconciliation_hash = "drifted"
    save_project(proj, Path(project))

    assert _insert(project, segment.id, 4.0).exit_code == 0

    status = _recon(project)
    assert status["stale"] is True
    assert status["last_reconciliation_hash"] != status["fingerprint"]


def test_a_project_never_reconciled_stays_stale(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Never Intro")
    assert _recon(project)["stale"] is True

    assert _insert(project, segment.id, 4.0).exit_code == 0

    assert _recon(project)["stale"] is True


def test_an_own_lane_insert_leaves_reconciliation_fresh(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Lane Bed", role="music")
    _stamp_fresh(project)
    before = _recon(project)["fingerprint"]

    assert _insert(project, segment.id, 4.0, "--own-lane").exit_code == 0

    status = _recon(project)
    assert status["stale"] is False
    assert status["fingerprint"] == before


def test_a_ripple_insert_moves_every_dialogue_track_by_the_same_length(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "Even Intro")
    _two_speakers(project)
    _stamp_fresh(project)
    before = {c.id: c for c in load_project(Path(project)).clips}

    assert _insert(project, segment.id, 4.0).exit_code == 0

    after = {c.id: c for c in load_project(Path(project)).clips}
    assert after["c1"].timeline_start == before["c1"].timeline_start
    assert after["c2"].timeline_start - before["c2"].timeline_start == pytest.approx(2.0)
    [guest_tail] = [c for c in after.values() if c.track_id == "guest" and c.timeline_start >= 4.0]
    [guest_head] = [c for c in after.values() if c.track_id == "guest" and c.timeline_end <= 4.0]
    assert guest_head.source_end == pytest.approx(4.0)
    assert guest_tail.timeline_start == pytest.approx(6.0)
    assert guest_tail.source_start == pytest.approx(4.0)
    assert _recon(project)["stale"] is True


def test_export_qc_has_no_stale_reconciliation_issue_after_an_insert_at_the_end(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "Qc Intro")
    _stamp_fresh(project)
    assert _insert(project, segment.id, _end(project)).exit_code == 0

    qc = write_export_qc(load_project(Path(project)), defaults=load_defaults())

    assert not any("reconciliation is stale" in issue for issue in qc["issues"])


def test_export_qc_reports_stale_reconciliation_after_a_dialogue_insert(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "Qc Spoken", role="dialogue")
    _stamp_fresh(project)
    assert _insert(project, segment.id, 4.0).exit_code == 0

    qc = write_export_qc(load_project(Path(project)), defaults=load_defaults())

    assert any("reconciliation is stale" in issue for issue in qc["issues"])


def test_an_own_lane_insert_at_another_time_adds_its_own_chapter(
    tmp_path: Path, project: str
) -> None:
    segment = _save(tmp_path, "Jingle", role="music", chapter_title="Jingle")

    assert _insert(project, segment.id, 2.0, "--own-lane").exit_code == 0
    assert _insert(project, segment.id, 4.0, "--own-lane").exit_code == 0

    titles = [(c.time, c.title) for c in load_project(Path(project)).chapters]
    assert (2.0, "Jingle") in titles
    assert (4.0, "Jingle") in titles


def _mcp_insert(path: str, segment_id: str, at: float, **kwargs) -> dict:
    from podcast_mcp.mcp.tools import segments as tools

    return json.loads(tools.segment_insert_tool(path, segment_id, at, **kwargs))


def test_own_lane_skips_the_chapter_when_its_second_is_held_and_reports_it(
    tmp_path: Path, project: str
) -> None:
    _set_chapters(project, [(2.3, "Intro"), (6.0, "Later")])
    segment = _save(tmp_path, "Under Bed", role="music", chapter_title="Bed starts")
    skip = "Under Bed gets no chapter. Intro already starts at 0:02"

    dry = _insert(project, segment.id, 2.0, "--own-lane", "--dry-run", "--json")
    assert dry.exit_code == 0, dry.output
    report = json.loads(dry.output)
    assert (report["chapter_added"], report["chapter_skipped"]) == (None, skip)
    dry_plain = _insert(project, segment.id, 2.0, "--own-lane", "--dry-run")
    assert dry_plain.exit_code == 0, dry_plain.output
    assert f"{skip}." in dry_plain.output.splitlines()
    mcp_dry = _mcp_insert(project, segment.id, 2.0, dry_run=True, placement="own_lane")
    assert (mcp_dry["chapter_added"], mcp_dry["chapter_skipped"]) == (None, skip)

    applied = _insert(project, segment.id, 2.0, "--own-lane", "--json")
    assert applied.exit_code == 0, applied.output
    assert json.loads(applied.output)["chapter_skipped"] == skip
    plain = _insert(project, segment.id, 2.0, "--own-lane")
    assert plain.exit_code == 0, plain.output
    assert f"{skip}." in plain.output.splitlines()
    assert _mcp_insert(project, segment.id, 2.0, placement="own_lane")["chapter_skipped"] == skip

    assert _chapter_list(project) == [(2.3, "Intro"), (6.0, "Later")]
    assert len([c for c in load_project(Path(project)).clips if c.segment_ref]) == 3


def test_ripple_skips_when_an_earlier_chapter_shares_the_second(
    tmp_path: Path, project: str
) -> None:
    _set_chapters(project, [(2.2, "Intro")])
    segment = _save(tmp_path, "Warm Intro", chapter_title="Welcome")

    result = _mcp_insert(project, segment.id, 2.5)

    assert result["chapter_skipped"] == "Warm Intro gets no chapter. Intro already starts at 0:02"
    assert _chapter_list(project) == [(2.2, "Intro")]
    assert [c for c in load_project(Path(project)).clips if c.segment_ref]


def test_ripple_adds_when_the_chapter_at_the_point_moves_out(tmp_path: Path, project: str) -> None:
    _set_chapters(project, [(2.0, "Intro")])
    segment = _save(tmp_path, "Warm Intro", chapter_title="Welcome", seconds=1.0)

    result = _mcp_insert(project, segment.id, 2.0)

    assert "chapter_skipped" not in result
    assert _chapter_list(project) == [(2.0, "Welcome"), (pytest.approx(3.0), "Intro")]


def test_ripple_skips_when_a_short_segment_leaves_the_old_chapter_in_the_second(
    tmp_path: Path, project: str
) -> None:
    _set_chapters(project, [(2.0, "Intro")])
    segment = _save(tmp_path, "Warm Intro", chapter_title="Welcome", seconds=0.3)

    preview = _mcp_insert(project, segment.id, 2.0, dry_run=True)
    result = _mcp_insert(project, segment.id, 2.0)

    skip = "Warm Intro gets no chapter. Intro already starts at 0:02"
    assert (preview["chapter_added"], preview["chapter_skipped"]) == (None, skip)
    assert result["chapter_skipped"] == skip
    assert _chapter_list(project) == [(pytest.approx(2.3), "Intro")]


def test_whitespace_title_is_stored_stripped_and_blank_adds_nothing(
    tmp_path: Path, project: str
) -> None:
    _set_chapters(project, [(6.0, "Later")])
    spaced = _save(tmp_path, "Warm Intro", chapter_title="  Intro ")

    preview = _mcp_insert(project, spaced.id, 2.0, dry_run=True)
    assert preview["chapter_added"] == "Intro"
    assert preview["chapters_moved"] == [{"title": "Later", "from": 6.0, "to": 8.0}]
    assert "chapter_skipped" not in preview
    _mcp_insert(project, spaced.id, 2.0)
    assert _chapter_list(project) == [(2.0, "Intro"), (8.0, "Later")]

    for index, title in enumerate(("   ", "\ufeff", "\u200b\u2060\u00ad")):
        blank = _save(tmp_path, f"Blank {index}", chapter_title=title)
        dry = _mcp_insert(project, blank.id, 5.0, dry_run=True)
        assert dry["chapter_added"] is None
        assert "chapter_skipped" not in dry
        applied = _mcp_insert(project, blank.id, 5.0)
        assert "chapter_skipped" not in applied
    assert [title for _, title in _chapter_list(project)] == ["Intro", "Later"]


@pytest.mark.parametrize("placement", ["ripple", "own_lane"])
@pytest.mark.parametrize("with_revision", [False, True])
def test_preview_and_apply_agree_on_chapter_added_and_chapter_skipped(
    tmp_path: Path, project: str, placement: str, with_revision: bool
) -> None:
    segment = _save(tmp_path, "Under Bed", role="music", chapter_title="Bed starts")
    for at, chapters in ((2.0, [(2.3, "Intro")]), (4.0, [(2.3, "Intro")])):
        _set_chapters(project, chapters)
        preview = _mcp_insert(project, segment.id, at, dry_run=True, placement=placement)
        revision = {"expected_revision": preview["timeline_revision"]} if with_revision else {}
        applied = _mcp_insert(project, segment.id, at, placement=placement, **revision)
        assert applied.get("chapter_skipped") == preview.get("chapter_skipped")
        assert applied.get("chapter_added") == preview["chapter_added"]
        assert ("chapter_added" in applied) == (preview["chapter_added"] is not None)
        added = [title for t, title in _chapter_list(project) if t == at]
        assert added == ([preview["chapter_added"]] if preview["chapter_added"] else [])
        assert (preview["chapter_added"] is None) == ("chapter_skipped" in preview)


def test_applied_result_reports_the_skip_decided_under_the_lock(
    tmp_path: Path, project: str
) -> None:
    _set_chapters(project, [])
    segment = _save(tmp_path, "Under Bed", role="music", chapter_title="Bed starts")

    preview = _mcp_insert(project, segment.id, 2.0, dry_run=True, placement="own_lane")
    assert (preview["chapter_added"], "chapter_skipped" in preview) == ("Bed starts", False)
    _set_chapters(project, [(2.4, "Intro")])
    applied = _mcp_insert(project, segment.id, 2.0, placement="own_lane")

    assert "chapter_added" not in applied
    assert applied["chapter_skipped"] == "Under Bed gets no chapter. Intro already starts at 0:02"
    assert _chapter_list(project) == [(2.4, "Intro")]


def test_applied_result_reports_the_addition_decided_under_the_lock(
    tmp_path: Path, project: str
) -> None:
    _set_chapters(project, [(2.4, "Intro")])
    segment = _save(tmp_path, "Under Bed", role="music", chapter_title="  Bed starts  ")

    preview = _mcp_insert(project, segment.id, 2.0, dry_run=True, placement="own_lane")
    assert preview["chapter_added"] is None
    assert "chapter_skipped" in preview
    _set_chapters(project, [(3.4, "Intro")])
    applied = _mcp_insert(project, segment.id, 2.0, placement="own_lane")

    assert applied["chapter_added"] == "Bed starts"
    assert "chapter_skipped" not in applied
    assert _chapter_list(project) == [(2.0, "Bed starts"), (3.4, "Intro")]


def test_chapter_skipped_is_left_out_when_none(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Warm Intro", chapter_title="Welcome")
    plain = _save(tmp_path, "Plain Sting")

    for seg in (segment, plain):
        assert "chapter_skipped" not in _mcp_insert(project, seg.id, 2.0, dry_run=True)
        assert "chapter_skipped" not in _mcp_insert(project, seg.id, 2.0)
    journal = DocumentSyncService.open(project).store.commands_after(0)
    assert all("chapter_skipped" not in json.dumps(row) for row in journal)


def test_a_second_own_lane_insert_of_the_same_segment_reports_the_skip(
    tmp_path: Path, project: str
) -> None:
    _set_chapters(project, [])
    segment = _save(tmp_path, "Under Bed", role="music", chapter_title="Bed starts")

    first = _mcp_insert(project, segment.id, 2.0, placement="own_lane")
    second = _mcp_insert(project, segment.id, 2.0, placement="own_lane")

    assert "chapter_skipped" not in first
    assert second["chapter_skipped"] == (
        "Under Bed gets no chapter. Bed starts already starts at 0:02"
    )
    assert _chapter_list(project) == [(2.0, "Bed starts")]
    journal = DocumentSyncService.open(project).store.commands_after(0)
    assert json.dumps(journal[-1]).count("Under Bed gets no chapter.") >= 1


# --- timeline revision: a dry run ties the insert that follows it (issue #3015) --------------


def _move_clip(path: str, clip_id: str, to: float) -> None:
    proj = load_project(Path(path))
    next(c for c in proj.clips if c.id == clip_id).timeline_start = to
    save_project(proj, Path(path))


def test_an_insert_with_the_dry_run_revision_applies(tmp_path: Path, project: str) -> None:
    from podcast_mcp.mcp.tools import segments as tools

    segment = _save(tmp_path, "Warm Intro")
    preview = json.loads(tools.segment_insert_tool(project, segment.id, 4.0, dry_run=True))
    assert re.fullmatch(r"tl-[0-9a-f]{16}", preview["timeline_revision"])
    assert preview["timeline_revision"] == _revision(project)

    result = json.loads(
        tools.segment_insert_tool(
            project, segment.id, 4.0, expected_revision=preview["timeline_revision"]
        )
    )

    assert result["operation"] == "insert_segment"
    assert "timeline_revision" not in result and "expected_revision" not in result
    assert "expected_revision" not in load_project(Path(project)).history.entries[-1].params
    stored = DocumentSyncService.open(project).store.commands_after(0)
    assert stored[-1]["payload"]["expected_revision"] == preview["timeline_revision"]


@pytest.mark.parametrize("dry_run", [False, True])
def test_an_insert_after_the_timeline_changed_is_refused_and_changes_nothing(
    tmp_path: Path, project: str, dry_run: bool
) -> None:
    from podcast_mcp.mcp.tools import segments as tools
    from podcast_mcp.util.coded_error import CodedValueError

    segment = _save(tmp_path, "Warm Intro")
    preview = json.loads(tools.segment_insert_tool(project, segment.id, 4.0, dry_run=True))
    _move_clip(project, "c2", 5.0)
    before = _layout(project)

    if dry_run:
        # A dry run ignores the token and reports the new revision.
        again = json.loads(
            tools.segment_insert_tool(
                project,
                segment.id,
                4.0,
                dry_run=True,
                expected_revision=preview["timeline_revision"],
            )
        )
        assert again["timeline_revision"] not in (None, preview["timeline_revision"])
        return
    with pytest.raises(CodedValueError) as refused:
        tools.segment_insert_tool(
            project, segment.id, 4.0, expected_revision=preview["timeline_revision"]
        )

    assert refused.value.code == "segment_timeline_changed"
    assert _layout(project) == before
    assert DocumentSyncService.open(project).store.commands_after(0) == []
    # The first check runs before any audio is copied into the episode.
    assert not list((Path(project).parent / "raw").glob("segment-*"))


def test_a_track_role_change_is_a_new_revision_and_refuses_the_insert(
    tmp_path: Path, project: str
) -> None:
    """The role picks the lane a segment lands on and which tracks ripple, so it counts."""
    from podcast_mcp.mcp.tools import segments as tools
    from podcast_mcp.util.coded_error import CodedValueError

    segment = _save(tmp_path, "Warm Intro")
    preview = json.loads(tools.segment_insert_tool(project, segment.id, 4.0, dry_run=True))
    proj = load_project(Path(project))
    proj.tracks[0].role = TrackRole.MUSIC
    proj.tracks[1].role = TrackRole.MUSIC
    save_project(proj, Path(project))

    assert _revision(project) != preview["timeline_revision"]
    with pytest.raises(CodedValueError) as refused:
        tools.segment_insert_tool(
            project, segment.id, 4.0, expected_revision=preview["timeline_revision"]
        )
    assert refused.value.code == "segment_timeline_changed"


def test_the_revision_is_checked_again_under_the_lock(tmp_path: Path, project: str) -> None:
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document import insert_saved_segment
    from podcast_mcp.util.coded_error import CodedValueError

    segment = _save(tmp_path, "Warm Intro")
    revision = _revision(project)
    stale = ProjectWorkspace.open(project)
    other = ProjectWorkspace.open(project)

    def _append(p) -> None:
        p.clips.append(
            Clip(id="c3", track_id="host", source_start=0.0, source_end=3.0, timeline_start=8.0)
        )

    other.mutate("before append", "after append", _append)
    before = _layout(project)

    with pytest.raises(CodedValueError) as refused:
        insert_saved_segment(stale, segment.id, 4.0, expected_revision=revision)

    assert refused.value.code == "segment_timeline_changed"
    assert _layout(project) == before


def test_the_revision_follows_positions_not_text_or_level(project: str) -> None:
    from podcast_mcp.models.editorial import TimelineComment

    proj = load_project(Path(project))
    proj.review.comments = [
        TimelineComment(
            id="cm1", body="a", author="Ana", created_at="2026-11-01", timeline_start=6.0
        )
    ]
    save_project(proj, Path(project))
    first = _revision(project)

    proj = load_project(Path(project))
    proj.review.comments[0].body = "tighten this"
    proj.tracks[0].fader_db = -6.0
    save_project(proj, Path(project))
    assert _revision(project) == first

    proj = load_project(Path(project))
    proj.review.comments[0].timeline_start = 7.0
    save_project(proj, Path(project))
    moved_comment = _revision(project)
    assert moved_comment != first

    proj = load_project(Path(project))
    proj.chapters = [ChapterMarker(time=6.5, title="Later")]
    save_project(proj, Path(project))
    moved_chapter = _revision(project)
    assert moved_chapter not in (first, moved_comment)

    proj = load_project(Path(project))
    proj.review.comments[0].timeline_end = 9.0
    save_project(proj, Path(project))
    resized_comment = _revision(project)
    assert resized_comment != moved_chapter


def test_the_revision_follows_whether_a_pending_edit_would_move(project: str) -> None:
    """Applied and exact-range decisions stay put, so flipping either is a new revision."""
    proj = load_project(Path(project))
    proj.editorial.edit_decisions = [
        EditDecision(
            id="later", track_id="host", start=5.0, end=5.5, applied=False, timebase="timeline"
        )
    ]
    save_project(proj, Path(project))
    pending = _revision(project)

    proj = load_project(Path(project))
    proj.editorial.edit_decisions[0].applied = True
    save_project(proj, Path(project))
    applied = _revision(project)
    assert applied != pending

    proj = load_project(Path(project))
    proj.editorial.edit_decisions[0].applied = False
    proj.editorial.edit_decisions[0].timebase = "source"
    save_project(proj, Path(project))
    assert _revision(project) not in (pending, applied)


def test_the_cli_prints_the_revision_and_refuses_a_stale_one(tmp_path: Path, project: str) -> None:
    segment = _save(tmp_path, "Warm Intro")
    revision = _revision(project)

    dry = _insert(project, segment.id, 4.0, "--dry-run")
    assert dry.exit_code == 0, dry.output
    assert f"--expected-revision {revision}" in dry.output

    _move_clip(project, "c2", 5.0)
    stale = _insert(project, segment.id, 4.0, "--expected-revision", revision)
    assert stale.exit_code == 1
    assert "(code segment_timeline_changed)" in stale.output

    fresh = _insert(project, segment.id, 4.0, "--expected-revision", _revision(project))
    assert fresh.exit_code == 0, fresh.output


def test_a_kit_entry_preview_has_no_revision(tmp_path: Path, project: str) -> None:
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document import preview_segment_insert_on

    segment = _save(tmp_path, "Warm Intro")
    ws = ProjectWorkspace.open(project, adopt=False)
    report, _trial = preview_segment_insert_on(
        ws, ws.project.model_copy(deep=True), segment.id, 4.0
    )
    assert "timeline_revision" not in report.model_dump()


# --- ripple segment insert shifts volume envelopes on affected tracks (#1777) ---------------


def _envelope_points(path: str, track_id: str) -> list[tuple[str, float, float]]:
    env = load_project(Path(path)).volume_envelope_for(track_id)
    assert env is not None
    return [(p.id, p.time, p.value) for p in env.points]


def test_ripple_insert_splitting_dialogue_shifts_dialogue_envelope_and_fade_ids(
    tmp_path: Path, project: str
) -> None:
    from podcast_mcp.engines.envelope_fades import fade_point_id

    pristine_at = fade_point_id("in1", 2.0, 1.0)
    pristine_after = fade_point_id("out0", 6.0, 1.0)
    non_pristine = "mix:fade:out1:custom000000"

    proj = load_project(Path(project))
    proj.mix.automation_envelopes = [
        AutomationEnvelope(
            track_id="host",
            points=[
                AutomationPoint(id="user-before", time=1.0, value=0.8),
                AutomationPoint(id=pristine_at, time=2.0, value=1.0),
                AutomationPoint(id="user-at", time=2.0, value=0.6),
                AutomationPoint(id=pristine_after, time=6.0, value=1.0),
                AutomationPoint(id=non_pristine, time=7.0, value=0.5),
                AutomationPoint(id="user-after", time=7.5, value=0.4),
            ],
        )
    ]
    save_project(proj, Path(project))

    segment = _save(tmp_path, "Sponsor Read", role="dialogue")
    assert _insert(project, segment.id, 2.0).exit_code == 0

    loaded = load_project(Path(project))
    host_clips = sorted(
        (c.timeline_start, c.timeline_end) for c in loaded.clips if c.track_id == "host"
    )
    assert host_clips == [(0.0, 2.0), (4.0, 6.0), (6.0, 10.0)]

    assert _envelope_points(project, "host") == [
        ("user-before", 1.0, 0.8),
        # The step at 2.0 opens with the timeline: the level before it stays on the old audio.
        (pristine_at, 2.0, 1.0),
        ("user-at", 4.0, 0.6),
        (fade_point_id("out0", 8.0, 1.0), 8.0, 1.0),
        (non_pristine, 9.0, 0.5),
        ("user-after", 9.5, 0.4),
    ]


def test_ripple_insert_scopes_envelope_shifts_to_affected_tracks_only(
    tmp_path: Path, project: str
) -> None:
    from podcast_mcp.engines.envelope_fades import fade_point_id

    jingle_fade = fade_point_id("out0", 5.0, 1.0)
    bed_fade = fade_point_id("out0", 6.0, 1.0)

    proj = load_project(Path(project))
    proj.tracks.append(Track(id="bed", label="Bed", role=TrackRole.MUSIC))
    proj.clips.append(
        Clip(id="bed-1", track_id="bed", source_start=0.0, source_end=8.0, timeline_start=0.0)
    )
    proj.mix.automation_envelopes = [
        AutomationEnvelope(
            track_id="jingles",
            points=[
                AutomationPoint(id="jingle-before", time=1.0, value=0.7),
                AutomationPoint(id=jingle_fade, time=5.0, value=1.0),
            ],
        ),
        AutomationEnvelope(
            track_id="bed",
            points=[
                AutomationPoint(id="bed-before", time=1.0, value=0.5),
                AutomationPoint(id=bed_fade, time=6.0, value=1.0),
            ],
        ),
    ]
    save_project(proj, Path(project))

    # Intro segment reuses the existing "jingles" (intro) track, so jingles ripples while bed stays put.
    segment = _save(tmp_path, "Warm Intro", role="intro")
    assert _insert(project, segment.id, 4.0).exit_code == 0

    # The ramp keeps its level on both sides of the inserted time, and the segment has the lane's.
    assert [(time, value) for _, time, value in _envelope_points(project, "jingles")] == [
        (1.0, 0.7),
        (4.0, pytest.approx(0.925)),
        (4.0, 1.0),
        (6.0, 1.0),
        (6.0, pytest.approx(0.925)),
        (7.0, 1.0),
    ]
    assert _envelope_points(project, "jingles")[-1][0] == fade_point_id("out0", 7.0, 1.0)
    assert _envelope_points(project, "bed") == [
        ("bed-before", 1.0, 0.5),
        (bed_fade, 6.0, 1.0),
    ]


def test_own_lane_insert_leaves_all_track_envelopes_untouched(tmp_path: Path, project: str) -> None:
    from podcast_mcp.engines.envelope_fades import fade_point_id

    host_pts = [
        AutomationPoint(id="host-before", time=1.0, value=0.9),
        AutomationPoint(id=fade_point_id("out0", 6.0, 1.0), time=6.0, value=1.0),
    ]
    jingle_pts = [
        AutomationPoint(id="jingle-at", time=2.0, value=0.5),
        AutomationPoint(id="jingle-after", time=5.0, value=0.8),
    ]
    bed_pts = [AutomationPoint(id="bed-after", time=7.0, value=0.3)]

    proj = load_project(Path(project))
    proj.tracks.append(Track(id="bed", label="Bed", role=TrackRole.MUSIC))
    proj.mix.automation_envelopes = [
        AutomationEnvelope(track_id="host", points=host_pts),
        AutomationEnvelope(track_id="jingles", points=jingle_pts),
        AutomationEnvelope(track_id="bed", points=bed_pts),
    ]
    save_project(proj, Path(project))

    segment = _save(tmp_path, "Music Stinger", role="music")
    assert _insert(project, segment.id, 2.0, "--own-lane").exit_code == 0

    assert _envelope_points(project, "host") == [(p.id, p.time, p.value) for p in host_pts]
    assert _envelope_points(project, "jingles") == [(p.id, p.time, p.value) for p in jingle_pts]
    assert _envelope_points(project, "bed") == [(p.id, p.time, p.value) for p in bed_pts]


def test_insert_saved_segment_envelope_shifts_round_trip_through_undo_and_redo(
    tmp_path: Path, project: str
) -> None:
    from podcast_mcp.engines.envelope_fades import fade_point_id
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document import HistoryService, insert_saved_segment

    pristine_fade = fade_point_id("out0", 6.0, 1.0)
    non_pristine = "mix:fade:out1:custom000000"

    proj = load_project(Path(project))
    proj.tracks.append(Track(id="bed", label="Bed", role=TrackRole.MUSIC))
    proj.mix.automation_envelopes = [
        AutomationEnvelope(
            track_id="host",
            points=[
                AutomationPoint(id="user-before", time=1.0, value=0.8),
                AutomationPoint(id="user-at", time=2.0, value=0.6),
                AutomationPoint(id=pristine_fade, time=6.0, value=1.0),
                AutomationPoint(id=non_pristine, time=7.0, value=0.5),
            ],
        ),
        AutomationEnvelope(
            track_id="bed",
            points=[AutomationPoint(id="bed-stay", time=5.0, value=0.4)],
        ),
    ]
    save_project(proj, Path(project))

    before_host = _envelope_points(project, "host")
    before_bed = _envelope_points(project, "bed")

    segment = _save(tmp_path, "Warm Intro", role="intro")
    ws = ProjectWorkspace.open(project)
    insert_saved_segment(ws, segment.id, 2.0)

    expected_after_host = [
        ("user-before", 1.0, 0.8),
        # The ramp still ends at 0.6 where the old audio stops.
        ("seam:0", 2.0, 0.6),
        ("user-at", 4.0, 0.6),
        (fade_point_id("out0", 8.0, 1.0), 8.0, 1.0),
        (non_pristine, 9.0, 0.5),
    ]
    assert _envelope_points(project, "host") == expected_after_host
    assert _envelope_points(project, "bed") == before_bed

    HistoryService(ws).undo()
    assert _envelope_points(project, "host") == before_host
    assert _envelope_points(project, "bed") == before_bed

    HistoryService(ws).redo()
    assert _envelope_points(project, "host") == expected_after_host
    assert _envelope_points(project, "bed") == before_bed


@pytest.mark.parametrize("levels", [[0.0, 1.0, 1.0, 0.0], [1.0, 2.0, 2.0, 0.0]])
@pytest.mark.parametrize("at", ["start", 7.5, "end"])
def test_a_segment_plays_as_saved_beside_a_fade_or_a_boost_on_its_lane(
    tmp_path: Path, project: str, at: float | str, levels: list[float]
) -> None:
    points = _curve_on_jingles(project, levels)
    segment = _save(tmp_path, "Credits")
    assert _insert(project, segment.id, at).exit_code == 0

    loaded = load_project(Path(project))
    [clip] = [c for c in loaded.clips if c.segment_ref]
    assert clip.track_id == "jingles"
    env = loaded.volume_envelope_for("jingles")
    assert env is not None
    curve = [EnvPoint(p.id, p.time, p.value) for p in env.points]
    for time in (clip.timeline_start + 0.01, clip.timeline_end - 0.01):
        assert level_after(curve, time) == pytest.approx(1.0)
    before = [EnvPoint(p.id, p.time, p.value) for p in points]
    for time in (0.5, 3.0, 7.0, 7.9):
        now = time if time < clip.timeline_start else time + 2.0
        assert level_after(curve, now) == pytest.approx(level_after(before, time), abs=1e-6)


def _curve_on_jingles(path: str, levels: list[float]) -> list[AutomationPoint]:
    proj = load_project(Path(path))
    proj.clips.append(
        Clip(id="m1", track_id="jingles", source_start=0.0, source_end=8.0, timeline_start=0.0)
    )
    points = [
        AutomationPoint(id=f"p{i}", time=time, value=value)
        for i, (time, value) in enumerate(zip((0.0, 1.0, 6.0, 8.0), levels, strict=True))
    ]
    proj.mix.automation_envelopes = [AutomationEnvelope(track_id="jingles", points=points)]
    save_project(proj, Path(path))
    return points


@pytest.mark.parametrize("why", ["recording", "gain", "curve"])
def test_a_segment_gets_its_own_track_where_the_first_one_is_at_another_level(
    tmp_path: Path, project: str, why: str
) -> None:
    proj = load_project(Path(project))
    track = proj.track_by_id("jingles")
    assert track is not None
    if why == "recording":
        # The mix sets this gain from how loud the recording is, and its fades.
        track.media = MediaAsset(path="raw/host.wav", duration_sec=10.0)
    elif why == "gain":
        track.gain_db = -17.5
    save_project(proj, Path(project))
    if why == "curve":
        _curve_on_jingles(project, [0.5, 0.5, 0.5, 0.5])
    before = load_project(Path(project))
    segment = _save(tmp_path, "Sting")
    for at in (4.0, "end"):
        assert _insert(project, segment.id, at).exit_code == 0

    loaded = load_project(Path(project))
    first, second = (loaded.track_by_id(c.track_id) for c in loaded.clips if c.segment_ref)
    assert first is not None and first == second
    assert (first.label, first.output_gain_db, first.media) == ("Sting", -3.0, None)
    assert loaded.volume_envelope_for(first.id) is None
    assert loaded.track_by_id("jingles") == before.track_by_id("jingles")
    for _ in range(2):
        assert runner.invoke(app, ["undo", "--project", project]).exit_code == 0
    undone = load_project(Path(project))
    assert undone.timeline == before.timeline and undone.mix == before.mix


def test_a_segment_passes_over_a_muted_track_of_its_role(tmp_path: Path, project: str) -> None:
    proj = load_project(Path(project))
    track = proj.track_by_id("jingles")
    assert track is not None
    track.muted = True
    save_project(proj, Path(project))
    assert _insert(project, _save(tmp_path, "Warm Intro").id, 4.0).exit_code == 0
    loaded = load_project(Path(project))
    [clip] = [c for c in loaded.clips if c.segment_ref]
    lane = loaded.track_by_id(clip.track_id)
    assert lane is not None
    assert (lane.label, lane.role, lane.muted) == ("Warm Intro", TrackRole.INTRO, False)


def test_a_segment_keeps_its_level_next_to_another_ones(tmp_path: Path, project: str) -> None:
    theme = _save(tmp_path, "Theme", role="music", fader_db=-3.0)
    bed = _save(tmp_path, "Quiet Bed", role="music", fader_db=-20.0)
    sting = _save(tmp_path, "Sting", role="music", fader_db=-3.0)
    for segment in (theme, bed, sting, theme):
        assert _insert(project, segment.id, "end").exit_code == 0
    loaded = load_project(Path(project))
    placed = sorted((c for c in loaded.clips if c.segment_ref), key=lambda c: c.timeline_start)
    lanes = [loaded.track_by_id(c.track_id) for c in placed]
    assert [lane.label for lane in lanes if lane] == ["Theme", "Quiet Bed", "Theme", "Theme"]
    assert [lane.fader_db for lane in lanes if lane] == [-3.0, -20.0, -3.0, -3.0]


@pytest.mark.parametrize("role", ["intro", "outro"])
def test_a_recorded_track_of_the_segments_role_makes_room_for_it(
    tmp_path: Path, project: str, role: str
) -> None:
    proj = load_project(Path(project))
    track = proj.track_by_id("jingles")
    assert track is not None
    track.role, track.media = TrackRole(role), MediaAsset(path="raw/host.wav", duration_sec=10.0)
    proj.clips.append(
        Clip(id="m1", track_id="jingles", source_start=0.0, source_end=2.0, timeline_start=8.0)
    )
    save_project(proj, Path(project))
    segment = _save(tmp_path, "Sting", role=role)
    assert _insert(project, segment.id, 4.0).exit_code == 0

    loaded = load_project(Path(project))
    [clip] = [c for c in loaded.clips if c.segment_ref]
    assert clip.track_id != "jingles"
    # As late after the talk as before, so it does not play over the last words.
    assert [c.timeline_start for c in loaded.clips if c.id == "m1"] == [10.0]
