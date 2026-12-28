"""An assistant's audio or video export that would replace a file waits for the host, then
runs as a Studio job (#3125)."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.types import Implementation
from tests.test_video_export_entry_points import episode as episode
from tests.test_video_export_entry_points import show as show
from tests.test_video_export_master import _clip_span, _Muxed

from hold_support import held_items, host, host_reply
from podcast_mcp.export import episode as episode_export
from podcast_mcp.export.held_exports import NAMES_CHANGED
from podcast_mcp.export.names import sanitize_export_stem
from podcast_mcp.gui.assembler import projection_dependencies
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import (
    ChapterMarker,
    Clip,
    MediaAsset,
    SocialClipCandidate,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.models.actor import without_actor
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.pending_mapper import map_pending_edits_to_timeline
from podcast_mcp.services.document_sync import DocumentSyncService, submit_system_mutation
from podcast_mcp.services.jobs import manager as jobs_manager
from podcast_mcp.services.jobs import shared_job_manager
from podcast_mcp.services.jobs.job import Job
from podcast_mcp.services.media import video_render
from podcast_mcp.services.pipeline import held_export, held_export_run_files
from podcast_mcp.services.pipeline import service as pipeline_service
from polling import wait_for
from ripple_helpers import ripple_cut

CLAUDE = Implementation(name="claude-code", version="1")
pytestmark = pytest.mark.asyncio


def _edit(path: Path, change: Any) -> None:
    loaded = load_project(path)
    change(loaded)
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(loaded)


@pytest.fixture
def project(minimal_project: Path) -> Path:
    def seed(p: Any) -> None:
        p.tracks.append(
            Track(
                id="host",
                label="Host",
                role=TrackRole.DIALOGUE,
                speaker="Host",
                media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
            )
        )
        p.timeline.duration_sec = 2.0
        words = [TranscriptWord(text="hello", start=0.1, end=0.9)]
        p.transcripts = [Transcript(track_id="host", words=words)]

    _edit(minimal_project, seed)
    return minimal_project


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> Iterator[jobs_manager.JobManager]:
    monkeypatch.setattr(jobs_manager, "_SHARED_JOBS", None)
    manager = shared_job_manager(reset=True, studio_host=True)
    yield manager
    for job in manager.slot_jobs():
        manager.cancel(job.id)
        manager.wait(job, timeout=60)


async def _call(path: Path, tool: str, **arguments: Any) -> Any:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            return await client.call_tool(tool, {"project_path": str(path), **arguments})


async def _ok(path: Path, tool: str, **arguments: Any) -> str:
    reply = await _call(path, tool, **arguments)
    assert not reply.is_error, reply.content
    return reply.content[0].text


async def _reply(path: Path, tool: str, **arguments: Any) -> Any:
    return json.loads(await _ok(path, tool, **arguments))


def _export_dir(path: Path) -> Path:
    return load_project(path).export_dir()


def _file(path: Path, extension: str) -> Path:
    return _export_dir(path) / f"{sanitize_export_stem(load_project(path).name)}.{extension}"


def _snapshot(path: Path) -> dict[str, bytes]:
    root = _export_dir(path)
    return {str(f.relative_to(root)): f.read_bytes() for f in root.rglob("*") if f.is_file()}


def _pending(path: Path) -> list[Any]:
    return held_items(DocumentSyncService.open(path))


def _approve(path: Path, item_id: str) -> dict[str, Any]:
    return host(DocumentSyncService.open(path), "ApproveEdits", ids=[item_id])


def _details(path: Path, item_id: str) -> list[str]:
    loaded = load_project(path)
    (row,) = [
        row
        for row in map_pending_edits_to_timeline(loaded, loaded.edit_decisions)
        if row["id"] == item_id
    ]
    return row["details"]


def _job(manager: jobs_manager.JobManager, item: str) -> Job:
    return next(j for j in manager.slot_jobs() if j.held is not None and j.held.item_id == item)


def _run(path: Path, manager: jobs_manager.JobManager, item: str) -> Job:
    assert _approve(path, item)["held"][0]["code"] == "running"
    job = _job(manager, item)
    manager.wait(job, timeout=90)
    return job


def _review(path: Path, review: str) -> None:
    _edit(path, lambda p: setattr(p.meta, "agent_review", review))


async def _held_episode_export(path: Path, tool: str = "export_audio_tool") -> str:
    """Export once, spoil the WAV by hand, ask again: the id of the waiting item."""
    await _ok(path, "export_audio_tool")
    _file(path, "wav").write_bytes(b"hand made")
    assert (await _reply(path, tool))["status"] == "pending_host_approval"
    (item,) = _pending(path)
    return item.id


@pytest.mark.parametrize("tool", ["export_audio_tool", "render_final"])
async def test_a_replacing_episode_export_waits_and_writes_nothing(
    project: Path, jobs: jobs_manager.JobManager, tool: str
) -> None:
    first = await _reply(project, "export_audio_tool")
    assert first["paths"] and not _pending(project)
    _file(project, "wav").write_bytes(b"hand made")
    before = _snapshot(project)

    assert (await _reply(project, tool))["status"] == "pending_host_approval"
    assert _snapshot(project) == before
    (item,) = _pending(project)
    assert item.command_proposal.command_type == "ExportAudio"
    details = _details(project, item.id)
    assert details[0].startswith("Replaces ") and _file(project, "wav").name in details[0]
    assert "Uses the episode as it is when you approve." in details

    job = _run(project, jobs, item.id)

    assert (job.kind, job.status) == ("export", "ok"), job.error
    assert _file(project, "wav").read_bytes() != b"hand made"
    assert not _pending(project)


async def test_one_taken_name_among_new_ones_holds_them_all(project: Path) -> None:
    _export_dir(project).mkdir(parents=True, exist_ok=True)
    _file(project, "md").write_text("mine", encoding="utf-8")

    reply = await _reply(project, "export_audio_tool")

    assert reply["status"] == "pending_host_approval"
    assert _snapshot(project) == {_file(project, "md").name: b"mine"}
    (item,) = _pending(project)
    lines = _details(project, item.id)
    assert lines[0] == f"Replaces {_file(project, 'md').name}."
    assert _file(project, "wav").name in lines[1] and lines[1].startswith("New: ")


async def test_an_export_over_a_file_waits_at_agent_review_off(project: Path) -> None:
    await _ok(project, "export_audio_tool")
    _review(project, "off")
    _file(project, "wav").write_bytes(b"hand made")

    assert (await _reply(project, "export_audio_tool"))["status"] == "pending_host_approval"

    assert _file(project, "wav").read_bytes() == b"hand made"
    assert len(_pending(project)) == 1


async def test_without_studio_the_item_stays(project: Path, monkeypatch) -> None:
    item = await _held_episode_export(project)
    monkeypatch.setattr(jobs_manager, "_SHARED_JOBS", None)

    (kept,) = _approve(project, item)["held"]
    assert kept["code"] == "approval_needs_studio"
    assert "`--start --end --name --overwrite`" in str(kept)
    assert "`podcast video clip`" in str(kept)
    assert [e.id for e in _pending(project)] == [item]
    assert _file(project, "wav").read_bytes() == b"hand made"


async def test_a_name_the_request_did_not_have_keeps_the_item(
    project: Path, jobs: jobs_manager.JobManager
) -> None:
    item = await _held_episode_export(project)
    host(DocumentSyncService.open(project), "RenameProject", name="other")
    other = _export_dir(project) / "other.md"
    other.write_text("mine", encoding="utf-8")
    assert _details(project, item) == [NAMES_CHANGED]

    job = _run(project, jobs, item)

    assert (job.status, job.error_code) == ("error", "export_names_changed"), job.error
    assert other.read_text(encoding="utf-8") == "mine"
    assert [e.id for e in _pending(project)] == [item]


async def test_the_job_renders_with_the_settings_asked_for(
    project: Path, jobs: jobs_manager.JobManager
) -> None:
    mp3 = [{"ext": "mp3"}]
    await _ok(project, "export_audio_tool", formats=mp3)
    _file(project, "mp3").write_bytes(b"hand made")
    await _ok(project, "export_audio_tool", formats=mp3)
    (item,) = _pending(project)
    flac = _file(project, "flac")

    job = _run(project, jobs, item.id)

    assert job.status == "ok", job.error
    assert _file(project, "mp3").read_bytes() != b"hand made"
    assert not flac.exists()


async def test_the_approved_render_does_not_hold_the_project_lock(
    project: Path, jobs: jobs_manager.JobManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = await _held_episode_export(project)
    rendering, release = threading.Event(), threading.Event()
    real = episode_export.render_audio_formats

    def gated(*args: Any, **kwargs: Any) -> Any:
        rendering.set()
        assert release.wait(60)
        return real(*args, **kwargs)

    monkeypatch.setattr(episode_export, "render_audio_formats", gated)
    _approve(project, item)
    job = _job(jobs, item)
    try:
        wait_for(rendering.is_set, timeout=60)
        assert not _pending(project)
        host_reply(
            DocumentSyncService.open(project), "RenameProject", name="renamed while rendering"
        )
    finally:
        release.set()
    jobs.wait(job, timeout=90)
    assert job.status == "ok", job.error


async def test_a_part_overwrite_waits_and_replaces_only_what_it_named(
    project: Path, jobs: jobs_manager.JobManager
) -> None:
    span = {"start_s": 0.0, "end_s": 1.5, "name": "intro"}
    first = await _reply(project, "export_audio_tool", **span, overwrite=True)
    assert first["part"]["name"] == "intro" and not _pending(project)
    wav = _export_dir(project) / "intro.wav"
    wav.write_bytes(b"hand made")

    refused = await _call(project, "export_audio_tool", **span)
    assert refused.is_error and "already exists" in refused.content[0].text
    assert not _pending(project)

    reply = await _reply(project, "export_audio_tool", **span, overwrite=True)
    assert reply["status"] == "pending_host_approval"
    assert wav.read_bytes() == b"hand made"
    (item,) = _pending(project)
    assert item.command_proposal.command_type == "ExportPart"
    assert _details(project, item.id)[0].startswith("Replaces ")

    later = _export_dir(project) / "intro.flac"
    later.write_bytes(b"added later")
    assert _details(project, item.id) == [NAMES_CHANGED]
    job = _run(project, jobs, item.id)
    assert job.error_code == "export_names_changed", job.error
    assert (wav.read_bytes(), later.read_bytes()) == (b"hand made", b"added later")

    later.unlink()
    job = _run(project, jobs, item.id)
    assert job.status == "ok", job.error
    assert wav.read_bytes() != b"hand made"
    assert not _pending(project)


@pytest.mark.parametrize("clip", [{}, {"clip_id": "best"}], ids=["show", "clip"])
async def test_a_replacing_video_export_waits_then_renders_as_a_job(
    show: ProjectWorkspace, jobs: jobs_manager.JobManager, clip: dict[str, str]
) -> None:
    first = await _reply(show.path, "export_video_tool", **clip)
    out = show.path.parent / first["video_relpath" if clip else "output_relpath"]
    assert not _pending(show.path)
    out.write_bytes(b"hand made")

    reply = await _reply(show.path, "export_video_tool", **clip)

    assert reply["status"] == "pending_host_approval"
    assert out.read_bytes() == b"hand made"
    (item,) = _pending(show.path)
    assert item.command_proposal.command_type == "ExportVideo"
    assert _details(show.path, item.id)[0] == f"Replaces {out.name}."
    job = _run(show.path, jobs, item.id)
    assert (job.kind, job.status) == ("video_export", "ok"), job.error
    assert out.read_bytes() == b"mp4"
    assert not _pending(show.path)


async def test_all_clip_videos_wait_when_one_of_them_is_there(
    show: ProjectWorkspace, jobs: jobs_manager.JobManager
) -> None:
    project = load_project(show.path)
    project.social_clip_candidates = [
        SocialClipCandidate(
            id=clip_id,
            track_id="host",
            start=at,
            end=at + 1.0,
            title_suggestion=title,
            approved=True,
        )
        for clip_id, at, title in (("c1", 1.0, "Tea time"), ("c2", 3.0, "A dog"))
    ]
    save_project(project, show.path)
    folder = show.path.parent / "export" / "clips"
    folder.mkdir(parents=True)
    (folder / "A-dog.mp4").write_bytes(b"hand made")

    reply = await _reply(show.path, "export_video_tool", all_clips=True, burn_captions=True)

    assert reply["status"] == "pending_host_approval"
    assert [path.name for path in folder.iterdir()] == ["A-dog.mp4"]
    (item,) = _pending(show.path)
    assert _details(show.path, item.id)[:3] == [
        "Replaces A-dog.mp4.",
        "New: Tea-time.mp4.",
        "Burns in captions.",
    ]
    job = _run(show.path, jobs, item.id)
    assert (job.kind, job.status) == ("video_export", "ok"), job.error
    assert job.message == "Exported 2 clips."
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == {
        "A-dog.mp4": b"mp4",
        "Tea-time.mp4": b"mp4",
    }


async def test_the_card_says_when_no_clip_is_approved_any_more(
    show: ProjectWorkspace, jobs: jobs_manager.JobManager
) -> None:
    def approve(on: bool) -> None:
        project = load_project(show.path)
        project.social_clip_candidates[0].approved = on
        save_project(project, show.path)

    approve(True)
    await _reply(show.path, "export_video_tool", all_clips=True)
    await _reply(show.path, "export_video_tool", all_clips=True)
    (item,) = _pending(show.path)
    approve(False)

    assert _details(show.path, item.id) == [
        "No clip is approved now, so there is nothing to export. Approve the clips to export first."
    ]
    job = _run(show.path, jobs, item.id)
    assert (job.status, job.error_code) == ("error", "social_clip_not_found")
    assert [e.id for e in _pending(show.path)] == [item.id]
    approve(True)
    assert _details(show.path, item.id)[0].startswith("Replaces ")


@pytest.mark.parametrize("clip", [{}, {"clip_id": "best"}], ids=["show", "clip"])
async def test_a_video_name_taken_while_rendering_is_not_replaced(
    show: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch, clip: dict[str, str]
) -> None:
    name = "clips/best.mp4" if clip else "youtube_1080p.mp4"
    out = show.path.parent / "export" / name

    def encode(argv: list[str]) -> None:
        Path(argv[-1]).write_bytes(b"mp4")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"someone else")

    monkeypatch.setattr(video_render, "_default_runner", encode)

    reply = await _reply(show.path, "export_video_tool", **clip)

    assert reply["status"] == "pending_host_approval"
    assert out.read_bytes() == b"someone else"
    assert [p.name for p in out.parent.iterdir() if ".partial." in p.name] == []


def _writes_outside(path: Path) -> tuple[Path, list[dict[str, Any]]]:
    """A file outside ``export/`` and formats whose ``extra_args`` overwrite it."""
    victim = path.parent / "notes.wav"
    victim.write_bytes(b"keep me")
    return victim, [{"ext": "wav", "codec": "pcm_s16le", "extra_args": [str(victim)]}]


async def _stage_while_off(path: Path, formats: list[dict[str, Any]]) -> None:
    _review(path, "off")
    await _ok(path, "pipeline_set_config_tool", config={"export": {"formats": formats}})
    _review(path, "required")


async def _assert_refused(path: Path, victim: Path, tool: str, **arguments: Any) -> None:
    reply = await _call(path, tool, **arguments)
    assert reply.is_error, reply.content
    assert "extra_args in export formats is the host's" in reply.content[0].text
    assert victim.read_bytes() == b"keep me"
    assert not _pending(path)


_SPAN = {"start_s": 0.0, "end_s": 1.5}


@pytest.mark.parametrize("span", [{}, {**_SPAN, "name": "new"}], ids=["episode", "part"])
async def test_an_assistant_cannot_pass_extra_args(project: Path, span: dict[str, Any]) -> None:
    victim, formats = _writes_outside(project)

    await _assert_refused(project, victim, "export_audio_tool", formats=formats, **span)

    assert not _export_dir(project).exists() or not _snapshot(project)


async def test_an_export_to_be_held_with_extra_args_is_refused(project: Path) -> None:
    await _ok(project, "export_audio_tool")
    victim, formats = _writes_outside(project)

    await _assert_refused(project, victim, "export_audio_tool", formats=formats)


@pytest.mark.parametrize("tool", ["pipeline_set_config_tool", "pipeline_run"])
async def test_an_assistant_cannot_configure_extra_args(project: Path, tool: str) -> None:
    victim, formats = _writes_outside(project)

    await _assert_refused(project, victim, tool, config={"export": {"formats": formats}})


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [("export_audio_tool", {}), ("export_audio_tool", _SPAN), ("render_final", {})],
    ids=["episode", "part", "render_final"],
)
async def test_staged_extra_args_do_not_run_for_an_assistant(
    project: Path, tool: str, arguments: dict[str, Any]
) -> None:
    victim, formats = _writes_outside(project)
    await _stage_while_off(project, formats)

    await _assert_refused(project, victim, tool, **arguments)


async def test_an_assistants_own_formats_run_past_staged_extra_args(project: Path) -> None:
    victim, formats = _writes_outside(project)
    await _stage_while_off(project, formats)

    await _ok(project, "export_audio_tool", formats=[{"ext": "mp3"}])

    assert _file(project, "mp3").is_file()
    assert victim.read_bytes() == b"keep me"


async def test_agent_review_off_refuses_extra_args(project: Path) -> None:
    victim, formats = _writes_outside(project)
    _review(project, "off")

    reply = await _call(project, "export_audio_tool", formats=formats)

    assert reply.is_error
    assert victim.read_bytes() == b"keep me"


@pytest.mark.parametrize("span", [{}, {**_SPAN, "name": "intro", "overwrite": True}])
async def test_the_card_prints_the_formats_asked_for(project: Path, span: dict[str, Any]) -> None:
    formats = [{"ext": "mp3", "bitrate_kbps": 8}]
    await _ok(project, "export_audio_tool", formats=formats, **span)
    await _ok(project, "export_audio_tool", formats=formats, **span)

    (item,) = _pending(project)

    (line,) = [d for d in _details(project, item.id) if "export.formats" in d]
    assert "'bitrate_kbps': 8" in line or '"bitrate_kbps": 8' in line


async def test_the_card_names_everything_the_episode_export_refreshes(project: Path) -> None:
    item = await _held_episode_export(project)

    assert (
        "Refreshes the feed file and the show's artwork copy too, if the listing is ready."
        in _details(project, item)
    )


_FOLLOWS = "Follows the saved clip 'best', at its times when you approve."


@pytest.mark.parametrize(
    ("asked", "expected"),
    [
        ({}, []),
        ({"start_s": 2.0, "end_s": 5.0}, [_FOLLOWS]),
        ({"start_s": 2.0}, [_FOLLOWS]),
        ({"start_s": 3.0}, ["Starts at 3 s.", "Ends at 5 s."]),
        (
            {"start_s": 0.0, "end_s": 9.0, "burn_captions": True},
            ["Starts at 0 s.", "Ends at 9 s.", "Burns in captions."],
        ),
        (
            {"burn_captions": True, "mark_word": False},
            ["Burns in captions, without marking the word being said."],
        ),
    ],
    ids=["saved", "saved-times", "saved-start", "own-start", "range", "captions"],
)
async def test_the_clip_card_says_what_was_asked(
    show: ProjectWorkspace, asked: dict[str, Any], expected: list[str]
) -> None:
    first = await _reply(show.path, "export_video_tool", clip_id="best")
    (show.path.parent / first["video_relpath"]).write_bytes(b"hand made")
    await _reply(show.path, "export_video_tool", clip_id="best", **asked)

    (item,) = _pending(show.path)
    details = _details(show.path, item.id)

    assert details[1:-1] == expected


async def test_a_part_whose_range_no_longer_fits_stays(
    project: Path, jobs: jobs_manager.JobManager
) -> None:
    span = {**_SPAN, "name": "intro", "overwrite": True}
    await _ok(project, "export_audio_tool", **span)
    await _ok(project, "export_audio_tool", **span)
    (item,) = _pending(project)
    _edit(project, lambda p: setattr(p.tracks[-1].media, "duration_sec", 1.2))
    _edit(project, lambda p: setattr(p.timeline, "duration_sec", 1.2))

    job = _run(project, jobs, item.id)

    assert (job.status, job.error_code) == ("error", "export_range_invalid"), job.error
    assert [e.id for e in _pending(project)] == [item.id]


async def test_a_part_that_names_no_file_it_could_replace_is_not_held(project: Path) -> None:
    _export_dir(project).mkdir(parents=True, exist_ok=True)
    taken = _export_dir(project) / "intro.mka"
    taken.write_bytes(b"mine")

    reply = await _call(
        project,
        "export_audio_tool",
        formats=[{"ext": "mka", "codec": "flac"}],
        name="intro",
        overwrite=True,
        **_SPAN,
    )

    assert reply.is_error and "intro.mka" in reply.content[0].text, reply.content
    assert not _pending(project)
    assert taken.read_bytes() == b"mine"


async def test_a_name_taken_after_the_item_settled_says_to_ask_again(
    project: Path, jobs: jobs_manager.JobManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    span = {**_SPAN, "name": "intro", "overwrite": True}
    await _ok(project, "export_audio_tool", **span)
    await _ok(project, "export_audio_tool", **span)
    (item,) = _pending(project)
    later = _export_dir(project) / "intro.flac"
    later.unlink(missing_ok=True)
    real = pipeline_service.restore_freed

    def taken_meanwhile(*args: Any, **kwargs: Any) -> Any:
        later.write_bytes(b"added later")
        return real(*args, **kwargs)

    monkeypatch.setattr(pipeline_service, "restore_freed", taken_meanwhile)
    wav = _export_dir(project) / "intro.wav"
    before = wav.read_bytes()

    job = _run(project, jobs, item.id)

    assert job.error_code == "export_names_changed", job.error
    assert job.error == (
        "Another file now has one of these names. Nothing was replaced. Ask for the export again."
    )
    assert not _pending(project)
    assert wav.read_bytes() == before


def _cut(path: Path, at: float) -> None:
    submit_system_mutation(
        ProjectWorkspace.open(path),
        "cut",
        lambda p: ripple_cut(p, at, at + 0.5, use_inaudible_opt=False),
        client_id="test",
    )


async def _held_clip(show: ProjectWorkspace, **asked: Any) -> tuple[Any, Path]:
    first = await _reply(show.path, "export_video_tool", **asked)
    out = show.path.parent / first["video_relpath" if "clip_id" in asked else "output_relpath"]
    out.write_bytes(b"hand made")
    await _reply(show.path, "export_video_tool", **asked)
    (item,) = _pending(show.path)
    return item, out


async def test_a_typed_clip_range_that_plays_other_sound_by_now_is_not_rendered(
    show: ProjectWorkspace, jobs: jobs_manager.JobManager
) -> None:
    item, out = await _held_clip(show, clip_id="fresh", start_s=2.0, end_s=5.0)
    _cut(show.path, 0.5)

    assert any("other sound plays" in line for line in _details(show.path, item.id))
    job = _run(show.path, jobs, item.id)

    assert (job.status, job.error_code) == ("error", "project_changed"), job.error
    assert out.read_bytes() == b"hand made"
    assert [e.id for e in _pending(show.path)] == [item.id]


async def test_a_saved_clip_cut_while_it_waited_is_rendered_where_it_is_now(
    show: ProjectWorkspace, jobs: jobs_manager.JobManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    item, out = await _held_clip(show, clip_id="best", start_s=2.0, end_s=5.0)
    _cut(show.path, 0.5)
    muxed = _Muxed(show)
    monkeypatch.setattr(video_render, "_default_runner", muxed)

    job = _run(show.path, jobs, item.id)

    assert job.status == "ok", job.error
    assert _clip_span(muxed) == pytest.approx((1.5, 4.5))
    assert out.exists()


def _card(path: Path, item_id: str) -> dict[str, set[str]]:
    """The file names each line of the card lists under its verb."""
    named = {"Replaces": set(), "Removes": set(), "New:": set()}
    for line in _details(path, item_id):
        verb, _, rest = line.partition(" ")
        if verb in named:
            named[verb] = set(rest.removesuffix(".").split(", "))
    return named


def _assert_card_is_what_happens(path: Path, manager: jobs_manager.JobManager) -> None:
    (item,) = _pending(path)
    card = _card(path, item.id)
    before = _snapshot(path)
    job = _run(path, manager, item.id)
    assert job.status == "ok", job.error
    after = _snapshot(path)
    changed = {name for name in before.keys() & after.keys() if before[name] != after[name]}

    def names(files: set[str]) -> set[str]:
        return {Path(f).name for f in files}

    assert card["Removes"] == names(before.keys() - after.keys())
    assert card["New:"] == names(after.keys() - before.keys())
    # An episode export reuses a file that would not change, and the card still names it.
    assert names(changed) <= card["Replaces"] <= names(before.keys() & after.keys())


def _chapters(path: Path, *times: float) -> None:
    _edit(path, lambda p: setattr(p, "chapters", [ChapterMarker(time=t, title="a") for t in times]))


@pytest.mark.parametrize("tool", ["export_audio_tool", "render_final"])
async def test_the_episode_card_is_what_approval_does_to_the_folder(
    project: Path, jobs: jobs_manager.JobManager, tool: str
) -> None:
    _chapters(project, 0.0)
    await _ok(project, "export_audio_tool")
    _chapters(project)
    _file(project, "mp3").unlink()
    _file(project, "wav").write_bytes(b"hand made")
    await _ok(project, tool)

    (item,) = _pending(project)
    assert _card(project, item.id)["Removes"] == {_file(project, "chapters.json").name}
    assert _card(project, item.id)["New:"] == {_file(project, "mp3").name}
    _assert_card_is_what_happens(project, jobs)


async def test_the_part_card_is_what_approval_does_to_the_folder(
    project: Path, jobs: jobs_manager.JobManager
) -> None:
    span = {**_SPAN, "name": "intro"}
    _chapters(project, 0.0)
    await _ok(project, "export_audio_tool", formats=[{"ext": "flac", "codec": "flac"}], **span)
    _chapters(project)
    (_export_dir(project) / "intro.wav").write_bytes(b"hand made")
    await _ok(project, "export_audio_tool", overwrite=True, **span)

    (item,) = _pending(project)
    assert _card(project, item.id) == {
        "Replaces": {"intro.wav", "intro.md", "intro.srt"},
        "Removes": {"intro.flac", "intro.chapters.json"},
        "New:": {"intro.mp3"},
    }
    _assert_card_is_what_happens(project, jobs)


async def test_a_part_card_follows_a_file_at_a_new_name(project: Path) -> None:
    span = {**_SPAN, "name": "intro", "overwrite": True}
    await _ok(project, "export_audio_tool", **span)
    (_export_dir(project) / "intro.mp3").unlink()
    await _ok(project, "export_audio_tool", **span)
    (item,) = _pending(project)
    assert _card(project, item.id)["New:"] == {"intro.mp3"}
    loaded = load_project(project)
    read = held_export_run_files(loaded)
    # The new name, and the episode vtt that would add intro.vtt.
    assert {_export_dir(project) / "intro.mp3", _file(project, "vtt")} <= read

    (_export_dir(project) / "intro.mp3").write_bytes(b"added later")

    assert _details(project, item.id) == [NAMES_CHANGED]


@pytest.mark.parametrize("clip", [{}, {"clip_id": "best"}], ids=["show", "clip"])
async def test_the_video_card_is_what_approval_does_to_the_folder(
    show: ProjectWorkspace, jobs: jobs_manager.JobManager, clip: dict[str, str]
) -> None:
    item, _ = await _held_clip(show, **clip)
    assert _card(show.path, item.id)["Replaces"]
    _assert_card_is_what_happens(show.path, jobs)


@pytest.mark.parametrize(
    "extension", ["x/../../outside/planted.wav", "/outside/planted.wav", "sub/planted.wav"]
)
async def test_a_part_format_cannot_name_a_path(project: Path, extension: str) -> None:
    span = {**_SPAN, "formats": [{"ext": extension}]}

    def outside_artifacts() -> set[Path]:
        artifacts = load_project(project).artifacts_dir()
        return {f for f in project.parent.rglob("*.wav") if not f.is_relative_to(artifacts)}

    before = outside_artifacts()

    assert (await _call(project, "export_audio_tool", name="intro", **span)).is_error

    mine = _export_dir(project) / "intro.wav"
    mine.parent.mkdir(parents=True, exist_ok=True)
    mine.write_bytes(b"mine")
    reply = await _call(project, "export_audio_tool", name="intro", overwrite=True, **span)

    assert reply.is_error and not _pending(project)
    assert outside_artifacts() - before == {mine}


@pytest.mark.parametrize("extension", ["a" * 300, "z\x00a", "z\x1ba"])
@pytest.mark.parametrize("span", [{}, {**_SPAN, "name": "intro", "overwrite": True}])
async def test_a_file_name_the_disk_cannot_take_is_not_held(
    project: Path, span: dict[str, Any], extension: str
) -> None:
    await _ok(project, "export_audio_tool", **span)

    reply = await _call(project, "export_audio_tool", formats=[{"ext": extension}], **span)

    assert reply.is_error and "cannot be held" in reply.content[0].text, reply.content
    assert not _pending(project)
    projection_dependencies(ProjectWorkspace.open(project))


def _case_blind(paths: Any) -> list[Path]:
    """``on_disk`` as a disk that ignores letter case answers it."""
    return [
        p
        for p in paths
        if p.parent.is_dir() and p.name.lower() in {f.name.lower() for f in p.parent.iterdir()}
    ]


async def test_a_part_overwrite_in_another_letter_case_can_be_approved(
    project: Path, jobs: jobs_manager.JobManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _ok(project, "export_audio_tool", name="Intro", **_SPAN)
    monkeypatch.setattr(held_export, "on_disk", _case_blind)
    await _ok(project, "export_audio_tool", name="intro", overwrite=True, **_SPAN)

    (item,) = _pending(project)
    assert _card(project, item.id) == {
        "Replaces": set(),
        "Removes": {"Intro.wav", "Intro.mp3", "Intro.md", "Intro.srt"},
        "New:": {"intro.wav", "intro.mp3", "intro.md", "intro.srt"},
    }
    _assert_card_is_what_happens(project, jobs)


@pytest.mark.parametrize("reason", ["missing_clip", "unasked_file"])
async def test_held_social_clip_job_admission_keeps_item_on_invalid_state(
    project: Path, jobs: jobs_manager.JobManager, reason: str
) -> None:
    def add_clips(p: Any) -> None:
        p.social_clip_candidates = [
            SocialClipCandidate(
                id=cid,
                track_id="host",
                start=0.1,
                end=1.0,
                score=1.0,
                title_suggestion=title,
                approved=True,
                review_required=False,
            )
            for cid, title in (("a", "one"), ("b", "two"))
        ]

    _edit(project, add_clips)
    await _ok(project, "export_social_clips_tool", ids=["a"])
    unasked = _export_dir(project) / "clips" / "other_b.json"
    reply = await _reply(project, "export_social_clips_tool")
    assert reply["status"] == "pending_host_approval"
    (item,) = _pending(project)

    if reason == "missing_clip":
        _edit(project, lambda p: p.social_clip_candidates.pop(0))
        expected_code = "social_clip_not_found"
    else:
        _edit(project, lambda p: setattr(p.social_clip_candidates[1], "title_suggestion", "other"))
        unasked.write_bytes(b"by hand")
        expected_code = "export_names_changed"

    job = _run(project, jobs, item.id)

    assert (job.status, job.error_code) == ("error", expected_code), job.error
    assert [e.id for e in _pending(project)] == [item.id]
    if reason == "unasked_file":
        assert unasked.read_bytes() == b"by hand"


async def test_held_social_clip_job_turns_late_name_clash_into_export_names_changed(
    project: Path, jobs: jobs_manager.JobManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    _edit(
        project,
        lambda p: setattr(
            p,
            "social_clip_candidates",
            [
                SocialClipCandidate(
                    id="a",
                    track_id="host",
                    start=0.1,
                    end=1.0,
                    score=1.0,
                    title_suggestion="one",
                    approved=True,
                    review_required=False,
                )
            ],
        ),
    )
    await _ok(project, "export_social_clips_tool", ids=["a"])
    assert (await _reply(project, "export_social_clips_tool", ids=["a"]))[
        "status"
    ] == "pending_host_approval"
    (item,) = _pending(project)

    from podcast_mcp.export.names import ExportFilesExistError
    from podcast_mcp.services.document import ClipService

    def late_clash(*_args: Any, **_kwargs: Any) -> list[dict[str, str]]:
        raise ExportFilesExistError(
            "Already in the export folder: one_a.wav.",
            code="export_files_exist",
        )

    monkeypatch.setattr(ClipService, "export", late_clash)

    job = _run(project, jobs, item.id)

    assert (job.status, job.error_code) == ("error", "export_names_changed"), job.error


async def test_held_social_clip_job_fails_with_social_clip_not_found_if_clip_removed_after_settle(
    project: Path, jobs: jobs_manager.JobManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    _edit(
        project,
        lambda p: setattr(
            p,
            "social_clip_candidates",
            [
                SocialClipCandidate(
                    id="a",
                    track_id="host",
                    start=0.1,
                    end=1.0,
                    score=1.0,
                    title_suggestion="one",
                    approved=True,
                    review_required=False,
                )
            ],
        ),
    )
    await _ok(project, "export_social_clips_tool", ids=["a"])
    wav_path = _export_dir(project) / "clips" / "one_a.wav"
    assert wav_path.is_file()
    wav_path.write_bytes(b"keep-existing")
    assert (await _reply(project, "export_social_clips_tool", ids=["a"]))[
        "status"
    ] == "pending_host_approval"
    (item,) = _pending(project)

    for mastered_file in project.parent.rglob("mastered*"):
        if mastered_file.is_file():
            mastered_file.unlink()

    from podcast_mcp.pipeline import steps
    from podcast_mcp.services.document import ClipService

    real_ensure_master = steps.ensure_current_master
    deleted = False

    def delete_clip_during_mix(ep: Any, defaults: dict[str, Any]) -> Path:
        nonlocal deleted
        mastered = real_ensure_master(ep, defaults)
        if not deleted:
            deleted = True
            host(DocumentSyncService.open(project), "RejectSocialClips", ids=["a"])
        return mastered

    monkeypatch.setattr(steps, "ensure_current_master", delete_clip_during_mix)

    job = _run(project, jobs, item.id)

    assert deleted
    assert (job.status, job.error_code) == ("error", "social_clip_not_found"), job.error
    assert _pending(project) == []
    assert wav_path.read_bytes() == b"keep-existing"
    assert ClipService(ProjectWorkspace.open(project)).export(["a"]) == []


@pytest.mark.parametrize(("edit", "exported"), [("InsertGap", [(1.4, 2.6)]), ("CutRange", [])])
async def test_a_part_approved_after_an_edit_is_the_part_that_was_asked_for(
    project, jobs, monkeypatch, edit, exported
) -> None:
    clip = Clip(id="c", track_id="host", source_start=0.0, source_end=2.0, timeline_start=0.0)
    _edit(project, lambda p: p.timeline.clips.append(clip))
    span = {"start_s": 0.4, "end_s": 1.6, "name": "intro", "overwrite": True}
    for _ in range(2):  # the second one would replace the first one's file
        await _ok(project, "export_audio_tool", **span)
    (item,) = _pending(project)
    payload = (
        {"at_time": 0.0, "duration_sec": 1.0}
        if edit == "InsertGap"
        else {"start": 0.3, "end": 1.7, "mode": "ripple", "override_audio_checks": True}
    )
    host(DocumentSyncService.open(project), edit, **payload)
    spans = []
    export_part = pipeline_service.PipelineService.export_part

    def noted(self, start, end, **kwargs):
        spans.append((round(start, 3), round(end, 3)))
        return export_part(self, start, end, **kwargs)

    monkeypatch.setattr(pipeline_service.PipelineService, "export_part", noted)
    job = _run(project, jobs, item.id)
    assert spans == exported
    assert (job.status == "ok") == bool(exported)
    assert [e.id for e in _pending(project)] == ([] if exported else [item.id])
