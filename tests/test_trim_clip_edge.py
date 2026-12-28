"""trim_clip_edge: the trim plan geometry, the TrimClipEdge document command, and the
MCP / CLI adapters over EditService.trim_clip_edge (the speech_crosses_cut fix).
Both edit modes and the speech guard are covered in ``test_edit_modes.py``."""

from __future__ import annotations

import json
import struct
import wave
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from actors import HOST_PERSON
from contract_project_helpers import contract_project
from podcast_mcp.cli.main import app
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.ripple import apply_trim_geometry, plan_trim
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.timeline_render import render_track_from_timeline
from podcast_mcp.mcp.tools import timeline as mcp_timeline
from podcast_mcp.models import (
    Clip,
    ClipJoinMode,
    ClipMuteRegion,
    CutIntent,
    EditMode,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.document import TimelineService
from podcast_mcp.services.document.boundary import (
    TrimBoundaryEdit,
    TrimBoundaryTarget,
    boundary_context,
)
from podcast_mcp.services.document.play import PlayService
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.service import DocumentSyncService
from podcast_mcp.util.coded_error import CodedValueError
from ripple_helpers import trim


def _quiet_media(project, seconds):
    path = project.raw_dir() / "host.wav"
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16_000)
        audio.writeframes(bytes(seconds * 16_000 * 2))


def _two_clips_with_cutaway(ws: ProjectWorkspace) -> None:
    _quiet_media(ws.project, 40)
    ws.project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=40.0),
        )
    ]
    # Cutaway source 5..15 between clips; timeline abutting 0..5 and 5..15
    ws.project.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=5.0,
            timeline_start=0.0,
        ),
        Clip(
            id="c2",
            track_id="host",
            source_start=15.0,
            source_end=25.0,
            timeline_start=5.0,
        ),
    ]
    ws.save()


def test_trim_clip_edge_out_expands_into_cutaway_and_ripples(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    _two_clips_with_cutaway(ws)
    project = ws.project
    trim(project, "c1", "out", 12.0)
    c1 = next(c for c in project.clips if c.id == "c1")
    c2 = next(c for c in project.clips if c.id == "c2")
    assert c1.source_end == 12.0
    assert c1.timeline_end == pytest.approx(12.0)
    assert c2.timeline_start == pytest.approx(12.0)
    assert c2.source_start == 15.0


def test_trim_clip_edge_out_clamps_to_next_source_start(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    _two_clips_with_cutaway(ws)
    project = ws.project
    trim(project, "c1", "out", 20.0)  # would invade c2 source
    c1 = next(c for c in project.clips if c.id == "c1")
    assert c1.source_end == 15.0


def test_trim_clip_edge_in_restores_cutaway(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    _two_clips_with_cutaway(ws)
    project = ws.project
    trim(project, "c2", "in", 10.0)
    c2 = next(c for c in project.clips if c.id == "c2")
    assert c2.source_start == 10.0
    assert c2.timeline_start == pytest.approx(5.0)
    assert c2.timeline_end == pytest.approx(20.0)  # duration 15


def test_document_trim_clip_edge(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    _two_clips_with_cutaway(ws)
    revision = boundary_context(
        ws.project, TrimBoundaryTarget(clip_id="c1", edge="out"), defaults=load_defaults()
    ).token
    svc = DocumentSyncService.open(minimal_project)
    out = svc.submit(
        DocumentCommand(
            type="TrimClipEdge",
            payload={
                "clip_id": "c1",
                "edge": "out",
                "source_sec": 10.0,
                "mode": "ripple",
                "expected_token": revision,
            },
            client_id="c1",
            role="viewer",
            client_seq=1,
        ),
        actor=HOST_PERSON,
    )
    assert out["ok"]
    ws2 = ProjectWorkspace.open(minimal_project)
    c1 = next(c for c in ws2.project.clips if c.id == "c1")
    c2 = next(c for c in ws2.project.clips if c.id == "c2")
    assert c1.source_end == 10.0
    assert c2.timeline_start == pytest.approx(10.0)


@pytest.mark.parametrize("lane", ["host", "guest"])
@pytest.mark.parametrize("edge", ["in", "out"])
def test_document_trim_refuses_a_follower_before_zero(minimal_project, lane, edge):
    project = load_project(minimal_project)
    project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=30.0),
        )
    ]
    project.timeline.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=30.0),
        )
    )
    project.sources = [SourceRecording(id="alt", path="raw/alt.wav", duration_sec=30.0)]
    project.timeline.clips = [
        Clip(id="anchor", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0),
        Clip(
            id="follower",
            track_id=lane,
            source_id="alt",
            source_start=0.0,
            source_end=19.0,
            timeline_start=1.0,
            fade_in_ms=17,
            fade_out_ms=23,
            join_in_mode=ClipJoinMode.CROSSFADE,
            mute_regions=[ClipMuteRegion(start_s=2.0, end_s=3.0, fade_out_ms=2, fade_in_ms=4)],
        ),
    ]
    if edge == "in":
        project.clips[0].source_start = 10.0
        project.clips[0].source_end = 20.0
    if lane == "guest":
        project.clips.append(
            project.clips[0].model_copy(update={"id": "peer", "track_id": "guest"})
        )
    save_project(project)
    ws = ProjectWorkspace.open(minimal_project)
    target = TrimBoundaryTarget(clip_id="anchor", edge=edge, mode=EditMode.RIPPLE)
    token = boundary_context(ws.project, target, defaults=load_defaults()).token
    before = ws.project.model_dump()
    saved_before = minimal_project.read_bytes()
    history_before = ws.project.history.model_dump()
    history_files = {
        path.relative_to(ws.project.history_dir()): path.read_bytes()
        for path in ws.project.history_dir().rglob("*")
        if path.is_file()
    }
    with pytest.raises(CodedValueError) as caught:
        TimelineService(ws).trim_clip_edge(
            "anchor",
            edge,
            12.0 if edge == "in" else 8.0,
            mode=EditMode.RIPPLE,
            expected_token=token,
            application_intent=CutIntent.HUMAN_BOUNDARIES,
        )
    assert caught.value.code == "ripple_before_zero"
    assert ws.project.model_dump() == before
    assert minimal_project.read_bytes() == saved_before
    assert ws.project.history.model_dump() == history_before
    assert boundary_context(ws.project, target, defaults=load_defaults()).token == token
    assert load_project(minimal_project).model_dump() == before
    with pytest.raises(CodedValueError, match="before the timeline starts"):
        PlayService(ws).audition_boundary(
            target,
            TrimBoundaryEdit(
                clip_id="anchor",
                edge=edge,
                mode=EditMode.RIPPLE,
                source_sec=12.0 if edge == "in" else 8.0,
            ),
            token,
        )
    svc = DocumentSyncService.open(minimal_project)
    journal_before = svc.store.get_snapshot()
    with pytest.raises(CodedValueError) as rejected:
        svc.submit(
            DocumentCommand(
                type="TrimClipEdge",
                client_id="negative-trim",
                role="host",
                client_seq=1,
                payload={
                    "clip_id": "anchor",
                    "edge": edge,
                    "source_sec": 12.0 if edge == "in" else 8.0,
                    "mode": "ripple",
                    "expected_token": token,
                    "confirm_cut_speech": True,
                },
            ),
            actor=HOST_PERSON,
        )
    assert rejected.value.code == "ripple_before_zero"
    assert svc.store.get_snapshot() == journal_before
    assert {
        path.relative_to(ws.project.history_dir()): path.read_bytes()
        for path in ws.project.history_dir().rglob("*")
        if path.is_file()
    } == history_files
    assert minimal_project.read_bytes() == saved_before
    assert ws.project.history.model_dump() == history_before


def test_refused_trim_preserves_rendered_clock_and_source_audio(tmp_path):
    for name, data in (
        ("host", bytes(30 * 48_000 * 2)),
        ("alt", struct.pack("<h", 10_000) * 48_000 + struct.pack("<h", 20_000) * (29 * 48_000)),
    ):
        with wave.open(str(tmp_path / f"{name}.wav"), "wb") as source:
            source.setnchannels(1)
            source.setsampwidth(2)
            source.setframerate(48_000)
            source.writeframes(data)
    project = contract_project(
        [{"id": "host", "role": "dialogue", "media_path": "host.wav", "duration_sec": 30}],
        [{"id": "alt", "path": "alt.wav", "duration_sec": 30}],
        [
            Clip(id="anchor", track_id="host", timeline_start=0, source_start=0, source_end=10),
            Clip(
                id="follower",
                track_id="host",
                source_id="alt",
                timeline_start=1,
                source_start=0,
                source_end=19,
            ),
        ],
    )
    project.workspace_dir = str(tmp_path)
    before = project.model_dump()
    sources = {name: (tmp_path / f"{name}.wav").read_bytes() for name in ("host", "alt")}
    with pytest.raises(CodedValueError, match="before the timeline starts"):
        apply_trim_geometry(
            project,
            plan_trim(project, "anchor", "out", 8, EditMode.RIPPLE),
            defaults=load_defaults(),
        )
    assert project.model_dump() == before
    output = tmp_path / "render.wav"
    render_track_from_timeline(project, project.tracks[0], output, {}, engine=FFmpegEngine())
    assert FFmpegEngine().probe(output).duration_sec == pytest.approx(20, abs=0.001)
    with wave.open(str(output)) as rendered:
        assert rendered.getsampwidth() == 2
        for sec, expected in ((0.5, 0), (1.5, 10_000), (2.5, 20_000)):
            rendered.setpos(round(sec * rendered.getframerate()))
            assert struct.unpack("<h", rendered.readframes(1)[:2])[0] == pytest.approx(
                expected, abs=1
            )
    assert {name: (tmp_path / f"{name}.wav").read_bytes() for name in sources} == sources


runner = CliRunner()


def _spliced_project(minimal_project: Path) -> Path:
    project = load_project(minimal_project)
    _quiet_media(project, 60)
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=60.0),
        )
    ]
    project.clips = [
        Clip(id="c0", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0),
        Clip(id="c1", track_id="host", source_start=20.34, source_end=30.0, timeline_start=10.0),
        Clip(id="c2", track_id="host", source_start=40.0, source_end=45.0, timeline_start=19.66),
    ]
    save_project(project, minimal_project)
    return minimal_project


def test_trim_clip_edge_tool_restores_a_clipped_onset_and_ripples(minimal_project: Path) -> None:
    path = _spliced_project(minimal_project)
    out = json.loads(mcp_timeline.trim_clip_edge_tool(str(path), "c1", "in", 19.94))
    assert out["operation"] == "trim_clip_edge"
    project = load_project(path)
    clips = {c.id: c for c in project.clips}
    assert clips["c1"].source_start == 19.94
    assert clips["c1"].timeline_start == 10.0
    # The clip grew by 0.4 s, so the next clip on the track moved by the same amount.
    assert round(clips["c2"].timeline_start, 6) == 20.06


def test_trim_clip_edge_tool_is_undoable(minimal_project: Path) -> None:
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document import HistoryService

    path = _spliced_project(minimal_project)
    mcp_timeline.trim_clip_edge_tool(str(path), "c0", "out", 9.5)
    assert load_project(path).clips[0].source_end == 9.5
    HistoryService(ProjectWorkspace.open(path)).undo(rerender=False)
    assert load_project(path).clips[0].source_end == 10.0


def test_cli_trim_clip(tmp_path: Path) -> None:
    ws = tmp_path / "ep"
    runner.invoke(app, ["episode", "init", "--dir", str(ws)])
    project = ws / "episode.sharecut"
    with (
        patch("podcast_mcp.cli.edit_timeline.EditService") as service,
        patch("podcast_mcp.services.document_sync.submit_host_command_result") as submit,
    ):
        service.return_value.boundary_context.return_value.token = "current-revision"
        submit.return_value = {"operation": "trim_clip_edge"}
        result = runner.invoke(
            app,
            [
                "edit",
                "trim-clip",
                "--project",
                str(project),
                "--clip",
                "c1",
                "--edge",
                "in",
                "--source-sec",
                "1575.55",
            ],
        )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["operation"] == "trim_clip_edge"
    assert submit.call_args.args[:2] == (project, "TrimClipEdge")
    assert submit.call_args.args[2] == {
        "clip_id": "c1",
        "edge": "in",
        "source_sec": 1575.55,
        "mode": "ripple",
        "expected_token": "current-revision",
        "override_audio_checks": False,
    }


def _session_ripple_project(minimal_project: Path) -> Path:
    """Three dialogue tracks that share one ripple join at timeline 10.0 s."""
    project = load_project(minimal_project)
    _quiet_media(project, 60)
    project.tracks = [
        Track(
            id=tid,
            label=tid,
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=60.0),
        )
        for tid in ("host", "guest", "remote")
    ]
    project.clips = []
    for tid in ("host", "guest", "remote"):
        project.clips += [
            Clip(
                id=f"{tid}_a", track_id=tid, source_start=0.0, source_end=10.0, timeline_start=0.0
            ),
            Clip(
                id=f"{tid}_b",
                track_id=tid,
                source_start=20.34,
                source_end=30.0,
                timeline_start=10.0,
            ),
            Clip(
                id=f"{tid}_c",
                track_id=tid,
                source_start=40.0,
                source_end=45.0,
                timeline_start=19.66,
            ),
        ]
    save_project(project, minimal_project)
    return minimal_project


def test_ripple_trim_moves_the_session_join_on_every_track(
    minimal_project: Path,
) -> None:
    path = _session_ripple_project(minimal_project)
    out = json.loads(mcp_timeline.trim_clip_edge_tool(str(path), "remote_b", "in", 19.94))
    assert out["mode"] == "ripple"
    assert sorted(out["clip_ids"]) == ["guest_b", "host_b", "remote_b"]
    clips = {c.id: c for c in load_project(path).clips}
    for tid in ("host", "guest", "remote"):
        assert clips[f"{tid}_b"].source_start == pytest.approx(19.94)
        assert clips[f"{tid}_b"].timeline_start == 10.0
        assert clips[f"{tid}_c"].timeline_start == pytest.approx(20.06)


def test_zero_delta_ripple_trim_does_not_save_or_add_history(minimal_project: Path) -> None:
    path = _session_ripple_project(minimal_project)
    ws = ProjectWorkspace.open(path)
    revision = boundary_context(
        ws.project, TrimBoundaryTarget(clip_id="remote_b", edge="in"), defaults=load_defaults()
    ).token
    before = path.read_bytes()
    history = len(ws.project.history.entries)
    result = TimelineService(ws).trim_clip_edge(
        "remote_b", "in", 20.34, mode=EditMode.RIPPLE, expected_token=revision
    )
    assert result.unchanged is True
    assert path.read_bytes() == before
    assert len(load_project(path).history.entries) == history


def test_gap_trim_moves_only_a_track_local_edge(minimal_project: Path) -> None:
    path = _session_ripple_project(minimal_project)
    project = load_project(path)
    # A punch on one track: its later clip resumes where no other track has an edge.
    project.clips.append(
        Clip(id="host_d", track_id="host", source_start=50.0, source_end=52.0, timeline_start=30.0)
    )
    save_project(project, path)
    before = {c.id: c.timeline_start for c in load_project(path).clips if c.id != "host_d"}
    out = json.loads(mcp_timeline.trim_clip_edge_tool(str(path), "host_d", "in", 49.5, mode="gap"))
    assert out["clip_ids"] == ["host_d"]
    clips = {c.id: c for c in load_project(path).clips}
    assert (clips["host_d"].source_start, clips["host_d"].timeline_start) == (49.5, 29.5)
    assert {cid: clips[cid].timeline_start for cid in before} == before


def test_cli_trim_clip_gap_mode(tmp_path: Path) -> None:
    ws = tmp_path / "ep"
    runner.invoke(app, ["episode", "init", "--dir", str(ws)])
    project = ws / "episode.sharecut"
    with (
        patch("podcast_mcp.cli.edit_timeline.EditService") as service,
        patch("podcast_mcp.services.document_sync.submit_host_command_result") as submit,
    ):
        service.return_value.boundary_context.return_value.token = "current-revision"
        submit.return_value = {"operation": "trim_clip_edge"}
        result = runner.invoke(
            app,
            [
                "edit",
                "trim-clip",
                "--project",
                str(project),
                "--clip",
                "c1",
                "--edge",
                "in",
                "--source-sec",
                "1575.55",
                "--mode",
                "gap",
            ],
        )
    assert result.exit_code == 0, result.output
    assert submit.call_args.args[:2] == (project, "TrimClipEdge")
    assert submit.call_args.args[2] == {
        "clip_id": "c1",
        "edge": "in",
        "source_sec": 1575.55,
        "mode": "gap",
        "expected_token": "current-revision",
        "override_audio_checks": False,
    }


def test_a_peer_that_cannot_reveal_as_much_gets_silence_and_stays_in_sync(
    minimal_project: Path,
) -> None:
    """A punch-in clip on host ends 140 ms before the join, so host cannot reveal the
    400 ms the others do: host gets 400 ms of silence there instead, and every track
    still moves the same amount."""
    path = _session_ripple_project(minimal_project)
    project = load_project(path)
    project.clips.append(
        Clip(id="host_p", track_id="host", source_start=19.7, source_end=20.2, timeline_start=9.5)
    )
    save_project(project, path)
    out = json.loads(mcp_timeline.trim_clip_edge_tool(str(path), "remote_b", "in", 19.94))
    assert sorted(out["clip_ids"]) == ["guest_b", "remote_b"]
    clips = {c.id: c for c in load_project(path).clips}
    assert [clips[f"{tid}_b"].source_start for tid in ("host", "guest", "remote")] == [
        20.34,
        19.94,
        19.94,
    ]
    assert round(clips["host_b"].timeline_start, 6) == 10.4
    assert [round(clips[f"{tid}_c"].timeline_start, 6) for tid in ("host", "guest", "remote")] == [
        20.06
    ] * 3
