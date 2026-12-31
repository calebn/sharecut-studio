"""An assistant's export that would replace a file waits for the host."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.types import Implementation

from hold_support import held_items, hold, host
from podcast_mcp.clips import social
from podcast_mcp.edits.edit_reasons import GUEST_HOST_EDIT_REASON
from podcast_mcp.export.held_exports import NAMES_CHANGED
from podcast_mcp.export.names import sanitize_export_stem
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import (
    EpisodeProject,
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
from podcast_mcp.project.store import ProjectStore, WriteGrantKind, write_grant
from podcast_mcp.services.collaboration.guest_scope import guest_applied_row
from podcast_mcp.services.document.pending_mapper import map_pending_edits_to_timeline
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.projection_types import ViewProjection

pytestmark = pytest.mark.agent_review_required

CLAUDE = Implementation(name="claude-code", version="1")
LAST_LINE = "Uses the episode as it is when you approve."


def _edit(path: Path, change: Any) -> None:
    episode: EpisodeProject = load_project(path)
    change(episode)
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(episode)


def _clip(clip_id: str, title: str) -> SocialClipCandidate:
    return SocialClipCandidate(
        id=clip_id,
        track_id="host",
        start=0.1,
        end=1.0,
        score=1.0,
        title_suggestion=title,
        approved=True,
        review_required=False,
    )


@pytest.fixture
def project(minimal_project: Path) -> Path:
    def seed(p: EpisodeProject) -> None:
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
        p.social_clip_candidates = [_clip("a", "one"), _clip("b", "two")]

    _edit(minimal_project, seed)
    return minimal_project


def _export_dir(path: Path) -> Path:
    return load_project(path).export_dir()


def _transcript(path: Path, fmt: str) -> Path:
    return _export_dir(path) / f"{sanitize_export_stem(load_project(path).name)}.{fmt}"


def _clip_file(path: Path, name: str) -> Path:
    return _export_dir(path) / "clips" / name


def _snapshot(path: Path) -> dict[str, bytes]:
    root = _export_dir(path)
    return {str(f.relative_to(root)): f.read_bytes() for f in root.rglob("*") if f.is_file()}


async def _call(path: Path, tool: str, **arguments: Any) -> Any:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            return await client.call_tool(tool, {"project_path": str(path), **arguments})


async def _reply(path: Path, tool: str, **arguments: Any) -> Any:
    reply = await _call(path, tool, **arguments)
    assert not reply.is_error, reply.content
    return json.loads(reply.content[0].text)


async def _transcripts(path: Path, *formats: str, **arguments: Any) -> Any:
    return await _reply(path, "export_transcript", formats=list(formats), **arguments)


async def _clips(path: Path, *ids: str) -> Any:
    return await _reply(path, "export_social_clips_tool", **({"ids": list(ids)} if ids else {}))


def _approve(path: Path, item_id: str) -> dict[str, Any]:
    return host(DocumentSyncService.open(path), "ApproveEdits", ids=[item_id])


def _pending(path: Path) -> list[Any]:
    return held_items(DocumentSyncService.open(path))


def _details(path: Path, item_id: str) -> list[str]:
    episode = load_project(path)
    (row,) = [
        row
        for row in map_pending_edits_to_timeline(episode, episode.edit_decisions)
        if row["id"] == item_id
    ]
    return row["details"]


@pytest.mark.asyncio
async def test_new_transcript_files_are_written_and_a_replacement_waits(project: Path) -> None:
    first = await _transcripts(project, "md", "srt")

    assert [f["format"] for f in first["files"]] == ["md", "srt"]
    assert _pending(project) == []
    md = _transcript(project, "md")
    md.write_text("corrected by hand", encoding="utf-8")
    before = _snapshot(project)

    reply = await _transcripts(project, "md", "srt")

    assert reply["status"] == "pending_host_approval"
    assert _snapshot(project) == before
    again = await _transcripts(project, "srt", "md")
    assert again["proposal_ids"] == reply["proposal_ids"]
    (item,) = _pending(project)
    assert item.reason == "Export the transcript again (md, srt)"
    assert _details(project, item.id) == [f"Replaces {md.name}, {md.stem}.srt.", LAST_LINE]

    assert _approve(project, item.id)["held"] == []
    assert "corrected by hand" not in md.read_text(encoding="utf-8")
    assert _pending(project) == []


@pytest.mark.asyncio
async def test_one_taken_name_holds_the_whole_call(project: Path) -> None:
    await _transcripts(project, "md")
    before = _snapshot(project)

    reply = await _transcripts(project, "md", "vtt")

    assert reply["status"] == "pending_host_approval"
    assert _snapshot(project) == before
    md, vtt = _transcript(project, "md").name, _transcript(project, "vtt").name
    assert _details(project, reply["proposal_ids"][0]) == [
        f"Replaces {md}.",
        f"New: {vtt}.",
        LAST_LINE,
    ]
    assert (await _transcripts(project, "txt"))["files"][0]["written"]


@pytest.mark.asyncio
async def test_a_dry_run_and_the_host_never_wait_but_an_agent_at_off_does(project: Path) -> None:
    await _transcripts(project, "md")

    assert (await _transcripts(project, "md", dry_run=True))["files"] == []
    mcp_server.export_transcript(str(project), formats=["md"])
    assert _pending(project) == []
    _edit(project, lambda p: setattr(p.meta, "agent_review", "off"))
    assert (await _transcripts(project, "md"))["status"] == "pending_host_approval"


@pytest.mark.asyncio
async def test_identical_content_still_waits_and_approval_settles(project: Path) -> None:
    await _transcripts(project, "md")
    before = _snapshot(project)

    reply = await _transcripts(project, "md")

    assert _approve(project, reply["proposal_ids"][0])["held"] == []
    assert _snapshot(project) == before
    assert _pending(project) == []


@pytest.mark.asyncio
async def test_an_error_that_refuses_an_export_holds_nothing(project: Path) -> None:
    await _transcripts(project, "md")

    reply = await _call(project, "export_transcript", formats=["md", "docx"])

    assert reply.is_error
    assert _pending(project) == []


@pytest.mark.asyncio
async def test_a_card_is_rebuilt_when_a_named_file_appears(project: Path) -> None:
    await _transcripts(project, "md")
    item_id = (await _transcripts(project, "md", "srt"))["proposal_ids"][0]

    def lines() -> list[str]:
        snapshot = DocumentSyncService.open(project).document_snapshot(
            projection=ViewProjection.SHELL
        )
        (row,) = [r for r in snapshot["project"]["pending_edits"] if r["id"] == item_id]
        return row["details"]

    assert lines()[1].startswith("New: ")
    _transcript(project, "srt").write_text("made since", encoding="utf-8")

    assert lines() == [
        f"Replaces {_transcript(project, 'md').name}, {_transcript(project, 'srt').name}.",
        LAST_LINE,
    ]


@pytest.mark.asyncio
async def test_a_failed_save_after_the_write_keeps_the_item(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _transcripts(project, "md")
    _transcript(project, "md").write_text("old", encoding="utf-8")
    item_id = (await _transcripts(project, "md"))["proposal_ids"][0]
    commit = ProjectStore.commit

    def full_disk(self: ProjectStore, episode: EpisodeProject, *args: Any, **kw: Any) -> Any:
        if item_id not in [d.id for d in episode.edit_decisions]:
            raise OSError(28, "No space left on device")
        return commit(self, episode, *args, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(ProjectStore, "commit", full_disk)
        result = _approve(project, item_id)

    assert [h["id"] for h in result["held"]] == [item_id]
    assert [item.id for item in _pending(project)] == [item_id]
    assert _transcript(project, "md").read_text(encoding="utf-8") != "old"

    assert _approve(project, item_id)["held"] == []
    assert _pending(project) == []


@pytest.mark.asyncio
async def test_new_clips_are_written_and_a_lone_sidecar_holds_the_call(project: Path) -> None:
    first = await _clips(project, "a")

    assert [row["id"] for row in first] == ["a"]
    assert _pending(project) == []
    _clip_file(project, "one_a.wav").unlink()
    before = _snapshot(project)

    reply = await _clips(project)

    assert reply["status"] == "pending_host_approval"
    assert _snapshot(project) == before
    (item,) = _pending(project)
    assert item.reason == "Export 2 social clips"
    assert _details(project, item.id) == [
        "Replaces one_a.json.",
        "New: one_a.wav, two_b.wav, two_b.json.",
        LAST_LINE,
    ]

    assert _approve(project, item.id)["held"] == []
    assert sorted(_snapshot(project)) == [
        "clips/one_a.json",
        "clips/one_a.wav",
        "clips/two_b.json",
        "clips/two_b.wav",
    ]
    assert load_project(project).social_clip_candidates[1].exported_path == "export/clips/two_b.wav"
    assert _pending(project) == []


@pytest.mark.asyncio
async def test_a_clip_export_that_fails_part_way_can_be_approved_again(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _clips(project)
    item_id = (await _clips(project))["proposal_ids"][0]
    publish = social.publish_completed_file

    def full_disk_on_the_second(staged: Path, out: Path) -> None:
        if out.name == "two_b.wav":
            raise OSError(28, "No space left on device")
        publish(staged, out)

    with monkeypatch.context() as patch:
        patch.setattr(social, "publish_completed_file", full_disk_on_the_second)
        result = _approve(project, item_id)

    assert [h["id"] for h in result["held"]] == [item_id]
    assert [item.id for item in _pending(project)] == [item_id]

    assert _approve(project, item_id)["held"] == []
    assert _pending(project) == []


@pytest.mark.asyncio
async def test_a_clip_removed_after_the_hold_writes_nothing(project: Path) -> None:
    await _clips(project)
    item_id = (await _clips(project))["proposal_ids"][0]
    _edit(project, lambda p: p.social_clip_candidates.pop(0))
    before = _snapshot(project)

    result = _approve(project, item_id)

    assert [h["code"] for h in result["held"]] == ["social_clip_not_found"]
    assert _snapshot(project) == before
    assert _details(project, item_id) == [
        "A clip in this request no longer exists. Reject it and ask again."
    ]


@pytest.mark.asyncio
async def test_a_shared_file_name_after_the_hold_is_said_on_the_card(project: Path) -> None:
    await _clips(project)
    item_id = (await _clips(project))["proposal_ids"][0]

    def clash(p: EpisodeProject) -> None:
        p.social_clip_candidates = [_clip("x y", "same"), _clip("x-y", "same")]
        p.edit_decisions[0].command_proposal.payload["ids"] = ["x y", "x-y"]  # type: ignore[union-attr]

    _edit(project, clash)

    assert _details(project, item_id) == ["two social clips share the file name 'same_x-y'"]


@pytest.mark.asyncio
async def test_a_long_list_of_files_is_cut_short_on_the_card(project: Path) -> None:
    _edit(
        project,
        lambda p: setattr(p, "social_clip_candidates", [_clip(f"c{n}", f"t{n}") for n in range(5)]),
    )
    await _clips(project)

    reply = await _clips(project)

    assert _details(project, reply["proposal_ids"][0])[0] == (
        "Replaces t0_c0.wav, t0_c0.json, t1_c1.wav, t1_c1.json, t2_c2.wav, t2_c2.json, "
        "t3_c3.wav, t3_c3.json and 2 more."
    )


def _hold_first(path: Path, command: str, **payload: Any) -> str:
    """An assistant's held command, queued ahead of the export."""
    return hold(DocumentSyncService.open(path), command, **payload)


def _approve_both(path: Path, *ids: str) -> dict[str, Any]:
    return host(DocumentSyncService.open(path), "ApproveEdits", ids=list(ids))


@pytest.mark.asyncio
async def test_a_rename_approved_with_an_export_replaces_no_unnamed_file(project: Path) -> None:
    await _transcripts(project, "md")
    rename = _hold_first(project, "RenameProject", name="other")
    item_id = (await _transcripts(project, "md"))["proposal_ids"][0]
    other = _export_dir(project) / "other.md"
    other.write_text("corrected by hand", encoding="utf-8")

    result = _approve_both(project, rename, item_id)

    assert result["count"] == 1
    assert [(h["id"], h["code"]) for h in result["held"]] == [(item_id, "export_names_changed")]
    assert other.read_text(encoding="utf-8") == "corrected by hand"
    assert [item.id for item in _pending(project)] == [item_id]
    assert _details(project, item_id) == [NAMES_CHANGED]


@pytest.mark.asyncio
async def test_a_retitle_approved_with_an_export_replaces_no_unnamed_file(project: Path) -> None:
    await _clips(project, "a")
    retitle = _hold_first(project, "UpdateSocialClipDetails", id="a", title="other")
    item_id = (await _clips(project, "a"))["proposal_ids"][0]
    _clip_file(project, "other_a.json").write_text("by hand", encoding="utf-8")
    before = _snapshot(project)

    result = _approve_both(project, retitle, item_id)

    assert [h["code"] for h in result["held"]] == ["export_names_changed"]
    assert _snapshot(project) == before


@pytest.mark.asyncio
async def test_a_rename_to_a_free_name_still_exports(project: Path) -> None:
    await _transcripts(project, "md")
    item_id = (await _transcripts(project, "md"))["proposal_ids"][0]
    _edit(project, lambda p: setattr(p, "name", "other"))

    assert _approve(project, item_id)["held"] == []
    assert _transcript(project, "md").name == "other.md"
    assert _transcript(project, "md").is_file()
    assert _pending(project) == []


@pytest.mark.asyncio
async def test_more_than_500_clips_can_wait(project: Path) -> None:
    _edit(
        project,
        lambda p: setattr(
            p, "social_clip_candidates", [_clip(f"c{n}", f"t{n}") for n in range(501)]
        ),
    )
    taken = _clip_file(project, "t0_c0.wav")
    taken.parent.mkdir(parents=True)
    taken.write_bytes(b"x")

    assert (await _clips(project))["status"] == "pending_host_approval"


@pytest.mark.asyncio
async def test_a_link_to_a_missing_file_is_a_taken_name(project: Path) -> None:
    md = _transcript(project, "md")
    md.parent.mkdir(parents=True, exist_ok=True)
    md.symlink_to(md.with_name("gone"))

    reply = await _transcripts(project, "md")

    assert reply["status"] == "pending_host_approval"
    assert md.is_symlink()
    assert _details(project, reply["proposal_ids"][0]) == [f"Replaces {md.name}.", LAST_LINE]


@pytest.mark.parametrize("command_type", ["ExportTranscript", "ExportSocialClips"])
def test_a_guest_reads_neither_the_command_nor_its_file_names(command_type: str) -> None:
    row = {"reason": "Export again", "params": {"command_type": command_type, "ids": ["a"]}}

    masked = guest_applied_row(row)

    assert masked["params"] == {}
    assert masked["reason"] == GUEST_HOST_EDIT_REASON
