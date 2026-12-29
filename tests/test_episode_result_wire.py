"""The episode MCP tools, CLI and document-sync handlers keep their JSON shape (#1811)."""

from __future__ import annotations

import json

from typer.testing import CliRunner

from podcast_mcp.cli.episode import episode_app
from podcast_mcp.cli.main import app
from podcast_mcp.mcp.tools import episode as tools
from podcast_mcp.models import load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EpisodeService, HistoryService
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.registry import apply_command


def _keys(result: dict) -> list[str]:
    return list(result)


def test_mcp_tools_return_the_documented_keys_in_order(minimal_project, sample_wav):
    p = str(minimal_project)
    added = tools.track_add_empty_tool(p, "a")
    assert added == {"track_id": "a", "label": "a", "role": "dialogue"}
    assert _keys(added) == ["track_id", "label", "role"]

    labelled = tools.track_add_empty_tool(p, "b", role="music", label="Bee", speaker="Bo")
    assert labelled == {"track_id": "b", "label": "Bee", "role": "music"}

    media = tools.track_set_media_tool(p, "a", str(sample_wav))
    assert _keys(media) == ["track_id", "media_path", "duration_sec", "note", "cameras_to_sync"]
    assert media["track_id"] == "a"
    assert media["duration_sec"] == 2.0 and media["note"] is None

    meta = tools.track_set_meta_tool(p, "a", label="L", role="dialogue", speaker="S")
    assert meta == {"track_id": "a", "label": "L", "role": "dialogue", "speaker": "S"}
    assert _keys(meta) == ["track_id", "label", "role", "speaker"]

    volume = tools.track_set_volume_tool(p, "a", -6.5)
    assert volume == {"track_id": "a", "fader_db": -6.5, "output_gain_db": -6.5}
    assert _keys(volume) == ["track_id", "fader_db", "output_gain_db"]

    mute = tools.track_set_mute_tool(p, "a", True)
    assert mute == {"track_id": "a", "muted": True}

    reordered = tools.track_reorder_tool(p, "b", 0)
    assert reordered == {"track_id": "b", "index": 0, "track_ids": ["b", "a"]}
    assert _keys(reordered) == ["track_id", "index", "track_ids"]

    removed = tools.track_remove_tool(p, "b")
    assert removed == {"track_id": "b", "removed": True}


def test_document_sync_handlers_return_plain_dicts_with_the_same_keys(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)

    assert apply_command(ws, "RenameProject", {"name": " Show "}) == {"name": "Show"}
    added = apply_command(ws, "AddTrack", {"track_id": "a", "label": "Alpha"})
    assert added == {"track_id": "a", "label": "Alpha", "role": "dialogue"}
    assert _keys(added) == ["track_id", "label", "role"]
    apply_command(ws, "AddTrack", {"track_id": "b"})
    reordered = apply_command(ws, "ReorderTrack", {"track_id": "b", "index": 0})
    assert reordered == {"track_id": "b", "index": 0, "track_ids": ["b", "a"]}
    assert apply_command(ws, "RemoveTrack", {"track_id": "b"}) == {
        "track_id": "b",
        "removed": True,
    }


def test_cli_prints_the_same_json_keys(minimal_project):
    p = str(minimal_project)
    ws = ProjectWorkspace.open(p)
    EpisodeService(ws).add_empty_track("a")
    EpisodeService(ws).add_empty_track("b")

    def run(*args: str) -> dict:
        result = CliRunner().invoke(episode_app, [*args, "--project", p])
        assert result.exit_code == 0, result.output
        return json.loads(result.output)

    assert run("set-track-volume", "--id", "a", "--db", "-6.5") == {
        "track_id": "a",
        "fader_db": -6.5,
        "output_gain_db": -6.5,
    }
    assert run("set-track-mute", "--id", "a", "--muted") == {"track_id": "a", "muted": True}
    assert run("reorder-track", "--id", "b", "--index", "0") == {
        "track_id": "b",
        "index": 0,
        "track_ids": ["b", "a"],
    }
    assert run("mark-streams-current") == {"analysis_reads_first_audio_stream": True}


def test_cli_episode_edits_journal_the_named_commands_and_undo(minimal_project):
    p = str(minimal_project)
    ws = ProjectWorkspace.open(p)
    EpisodeService(ws).add_empty_track("a")
    EpisodeService(ws).add_empty_track("b")
    store = DocumentSyncService.open(minimal_project).store
    start = len(store.commands_after(0))
    baseline = HistoryService(ProjectWorkspace.open(p)).list_entries()
    runner = CliRunner()

    def run(command, *args):
        result = runner.invoke(app, ["episode", command, "--project", p, *args])
        assert result.exit_code == 0, result.output
        return json.loads(result.stdout)

    steps = [
        (
            "set-track-volume",
            ["--id", "a", "--db", "-6.125"],
            "SetTrackFader",
            {"track_id": "a", "fader_db": -6.12, "output_gain_db": -6.12},
        ),
        (
            "set-track-mute",
            ["--id", "a", "--muted"],
            "SetTrackMute",
            {"track_id": "a", "muted": True},
        ),
        (
            "reorder-track",
            ["--id", "b", "--index", "-99"],
            "ReorderTrack",
            {"track_id": "b", "index": 0, "track_ids": ["b", "a"]},
        ),
        ("set-join-fade-limit", ["--ms", "75"], "SetJoinFadeLimit", None),
        ("set-join-fade-limit", ["--reset"], "SetJoinFadeLimit", None),
    ]
    results = []
    for command, args, _, expected in steps:
        result = run(command, *args)
        if expected is not None:
            assert result == expected
            assert list(result) == list(expected)
        results.append(result)
    assert results[3]["stored_ms"] == 75
    assert results[3]["join_fade_limit_ms"] == 75
    assert results[4]["stored_ms"] is None
    assert results[4]["join_fade_limit_ms"] == 40
    saved = load_project(minimal_project)
    assert [track.id for track in saved.tracks] == ["b", "a"]
    assert saved.tracks[1].fader_db == -6.12
    assert saved.tracks[1].muted
    assert saved.timeline.join_fade_max_ms is None

    rows = store.commands_after(0)[start:]
    assert [row["type"] for row in rows] == [step[2] for step in steps]
    assert all(row["role"] == "cli" for row in rows)
    assert all(row["client_id"].startswith("cli:") for row in rows)
    assert [row["payload"]["result"] for row in rows] == results
    assert rows[0]["payload"]["fader_db"] == -6.125
    assert rows[2]["payload"]["index"] == -99
    assert rows[4]["payload"]["ms"] is None

    history = HistoryService(ProjectWorkspace.open(p)).list_entries()
    assert [group.operation for group in history.groups[len(baseline.groups) :]] == [
        "set_track_volume",
        "set_track_mute",
        "reorder_track",
        "set_join_fade_limit",
        "set_join_fade_limit",
    ]
    for _ in steps:
        undo = runner.invoke(app, ["undo", "--project", p])
        assert undo.exit_code == 0, undo.output
    saved = load_project(minimal_project)
    assert [track.id for track in saved.tracks] == ["a", "b"]
    assert saved.tracks[0].fader_db == 0
    assert not saved.tracks[0].muted
    assert saved.timeline.join_fade_max_ms is None


def test_cli_episode_edit_refusals_do_not_record_or_mutate(minimal_project):
    p = str(minimal_project)
    EpisodeService(ProjectWorkspace.open(p)).add_empty_track("a")
    store = DocumentSyncService.open(minimal_project).store
    before, rows = minimal_project.read_bytes(), store.commands_after(0)
    runner = CliRunner()
    for command, args, code in (
        ("set-track-volume", ["--id", "a", "--db", "13"], "out_of_range"),
        ("set-track-volume", ["--id", "missing", "--db", "0"], "track_not_found"),
        ("set-track-mute", ["--id", "missing"], "track_not_found"),
        ("reorder-track", ["--id", "missing", "--index", "0"], "track_not_found"),
    ):
        result = runner.invoke(app, ["episode", command, "--project", p, *args])
        assert result.exit_code == 1
        assert f"(code {code})" in result.stderr
        assert minimal_project.read_bytes() == before
        assert store.commands_after(0) == rows
