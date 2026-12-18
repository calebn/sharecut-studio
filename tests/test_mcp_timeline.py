from __future__ import annotations

import json
import shutil
from pathlib import Path

from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import load_project
from podcast_mcp.services.document_sync import submit_host_command_result


def _project(path: Path, audio: Path) -> None:
    from podcast_mcp.models import (
        Clip,
        MediaAsset,
        Track,
        TrackRole,
    )

    p = load_project(path)
    media_path = p.workspace_path() / "raw" / "host.wav"
    media_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(audio, media_path)
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        )
    ]
    p.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=10.0,
            timeline_start=0.0,
        )
    ]
    from podcast_mcp.models import save_project

    save_project(p, path)


def test_timeline_mcp_tools(tmp_path, ten_second_silence_wav) -> None:
    path = mcp_server.episode_create(str(tmp_path / "ws"))
    _project(Path(path), ten_second_silence_wav)
    out = mcp_server.ripple_delete_tool(path, 1.0, 2.0)
    assert "ripple_delete" in out
    out = mcp_server.list_clips_tool(path)
    assert "host" in out
    out = mcp_server.add_chapter_tool(path, 0.0, "Start")
    assert "Start" in out
    submit_host_command_result(path, "ApproveEdits", {"ids": [json.loads(out)["decision_id"]]})
    removed = json.loads(mcp_server.remove_chapter_tool(path, "Start"))
    assert removed["removed"] is True
    out = mcp_server.list_effects_tool(path)
    data = json.loads(out)
    assert "presets" in data
