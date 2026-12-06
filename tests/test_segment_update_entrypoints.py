from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.ffmpeg.runtime import resolve_ffmpeg
from podcast_mcp.engines.play_audit import premix_is_stale, premix_path
from podcast_mcp.mcp.tools.history import history_undo
from podcast_mcp.mcp.tools.segments import segment_update_tool
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.pipeline import steps
from podcast_mcp.segments.model import (
    SEGMENT_JSON,
    MediaEntry,
    SegmentClip,
    SegmentFile,
    segment_id_for,
    segment_json,
)
from podcast_mcp.segments.store import SegmentStore, sha256_file
from podcast_mcp.services.document_sync import submit_segment_insert

runner = CliRunner()


def _real_version(root: Path, frequency: int) -> SegmentFile:
    root.mkdir()
    audio = root / "clip-01.flac"
    subprocess.run(
        [
            resolve_ffmpeg(),
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={frequency}:duration=2:sample_rate=48000",
            "-ac",
            "1",
            str(audio),
        ],
        check=True,
        capture_output=True,
    )
    name = "Season intro"
    segment = SegmentFile(
        id=segment_id_for(name),
        name=name,
        kind="intro",
        role=TrackRole.INTRO,
        clips=[SegmentClip(audio=audio.name, offset_sec=0, duration_sec=2, fade_in_ms=15)],
        media={audio.name: MediaEntry(sha256=sha256_file(audio), bytes=audio.stat().st_size)},
    )
    (root / SEGMENT_JSON).write_text(segment_json(segment), encoding="utf-8")
    result = SegmentStore().add(root)
    return SegmentStore().get(result.id, result.version)


def _mix_pcm(project: EpisodeProject, proof: Path) -> bytes:
    defaults = load_defaults()
    steps.assemble_timeline(project, defaults)
    steps.mix_with_music(project, defaults)
    shutil.copyfile(premix_path(project), proof)
    return subprocess.run(
        [
            resolve_ffmpeg(),
            "-v",
            "error",
            "-i",
            str(proof),
            "-f",
            "s16le",
            "-ac",
            "1",
            "-ar",
            "48000",
            "pipe:1",
        ],
        check=True,
        capture_output=True,
    ).stdout


def test_update_preview_cli_mcp_and_one_document_undo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ten_second_silence_wav: Path
) -> None:
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path / "config"))
    project_root = tmp_path / "ws"
    project_root.mkdir()
    project = EpisodeProject.create("episode", str(project_root))
    project.ensure_dirs()
    shutil.copyfile(ten_second_silence_wav, project_root / "raw" / "host.wav")
    project.tracks = [
        Track(
            id="host",
            label="Host",
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=10),
        )
    ]
    project.clips = [
        Clip(id="lead", track_id="host", source_start=0, source_end=4, timeline_start=0)
    ]
    path = save_project(project)
    first = _real_version(tmp_path / "first", 330)
    submit_segment_insert(path, first.id, 1.0, version=1, placement="own_lane")
    second = _real_version(tmp_path / "second", 510)
    assert second.version == 2
    before = load_project(path)
    clip = next(c for c in before.clips if c.segment_ref is not None)
    before_pcm = _mix_pcm(before, tmp_path / "Before.wav")
    assert clip.segment_ref is not None
    source = before.source_by_id(clip.source_id or "")
    assert source is not None
    old_file = project_root / source.path
    old_bytes = old_file.read_bytes()
    saved = path.read_bytes()
    args = ["segment", "update", str(path), clip.id, "--version", "2"]
    preview = runner.invoke(app, args)
    assert preview.exit_code == 0, preview.output
    report = json.loads(preview.stdout)
    assert report["dry_run"] is True
    assert report["installed_version"] == 1
    assert report["target_version"] == 2
    assert path.read_bytes() == saved
    assert json.loads(segment_update_tool(str(path), clip.id, 2)) == report
    refused = runner.invoke(app, [*args, "--apply"])
    assert refused.exit_code != 0
    assert path.read_bytes() == saved
    applied = runner.invoke(app, [*args, "--apply", "--expected-revision", report["revision"]])
    assert applied.exit_code == 0, applied.output
    assert json.loads(applied.stdout)["operation"] == "update_segment"
    after = load_project(path)
    changed = next(c for c in after.clips if c.id == clip.id)
    assert changed.id == clip.id and changed.track_id == clip.track_id
    assert changed.timeline_start == clip.timeline_start
    assert changed.timeline_end == clip.timeline_end
    assert changed.segment_ref is not None and changed.segment_ref.version == 2
    assert changed.source_id != clip.source_id
    assert old_file.read_bytes() == old_bytes
    new_source = after.source_by_id(changed.source_id or "")
    assert new_source is not None
    assert sha256_file(project_root / new_source.path) == second.media[second.clips[0].audio].sha256
    assert next(c for c in after.clips if c.id == "lead") == next(
        c for c in before.clips if c.id == "lead"
    )
    assert premix_is_stale(after, load_defaults())
    after_pcm = _mix_pcm(after, tmp_path / "After.wav")
    assert len(before_pcm) == len(after_pcm)
    start, end = int(clip.timeline_start * 48000 * 2), int(clip.timeline_end * 48000 * 2)
    assert before_pcm[:start] == after_pcm[:start]
    assert before_pcm[end:] == after_pcm[end:]
    assert before_pcm[start:end] != after_pcm[start:end]
    history_undo(str(path))
    restored = load_project(path)
    assert restored.clips == before.clips
    assert old_file.read_bytes() == old_bytes
    assert _mix_pcm(restored, tmp_path / "Undo.wav") == before_pcm

    second_preview = json.loads(segment_update_tool(str(path), clip.id, 2))
    applied_mcp = json.loads(
        segment_update_tool(
            str(path), clip.id, 2, apply=True, expected_revision=second_preview["revision"]
        )
    )
    assert applied_mcp["operation"] == "update_segment"
    assert _mix_pcm(load_project(path), tmp_path / "AfterMcp.wav") == after_pcm
