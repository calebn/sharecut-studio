from __future__ import annotations

import json
import math
import wave
from array import array
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp.client import Client
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import edits as mcp_edits
from podcast_mcp.mcp.tools import timeline as mcp_timeline
from podcast_mcp.models import (
    ChapterMarker,
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document import TimelineService
from podcast_mcp.services.document_sync import (
    submit_host_command_result,
    submit_host_history_command,
)
from podcast_mcp.util.coded_error import CodedValueError, guest_message_for_code

pytestmark = pytest.mark.unscoped_ok

runner = CliRunner()
TRACEBACK_HINT = " (set PODCAST_DEBUG=1 for the traceback)\n"


def _silence(path: Path, seconds: float = 20.0, rate: int = 16_000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(array("h", [0] * int(seconds * rate)).tobytes())


def _project(tmp_path: Path, chapters: list[ChapterMarker]) -> str:
    ws_dir = tmp_path / "episode"
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(ws_dir, "chapter-rules")
        _silence(ws_dir / "raw" / "host.wav")

        def seed(p: EpisodeProject) -> None:
            p.timeline.tracks = [
                Track(
                    id="host",
                    label="Host",
                    speaker="Host",
                    role=TrackRole.DIALOGUE,
                    media=MediaAsset(
                        path="raw/host.wav", duration_sec=20.0, sample_rate=16_000, channels=1
                    ),
                )
            ]
            p.timeline.clips = [
                Clip(
                    id="c_host",
                    track_id="host",
                    source_start=0.0,
                    source_end=20.0,
                    timeline_start=0.0,
                )
            ]
            p.timeline.duration_sec = 20.0
            p.chapters = list(chapters)

        ws.mutate("before seed", "after seed", seed)
    return str(ws.path)


def _seeded(tmp_path: Path) -> str:
    return _project(
        tmp_path,
        [ChapterMarker(time=0.0, title="Intro"), ChapterMarker(time=5.4, title="The old mill")],
    )


def _legacy(tmp_path: Path) -> str:
    return _project(
        tmp_path,
        [
            ChapterMarker(time=0.0, title="Intro"),
            ChapterMarker(time=4.1, title=""),
            ChapterMarker(time=10.2, title="Legacy A"),
            ChapterMarker(time=10.7, title="Legacy B"),
        ],
    )


def _chapters(path: str) -> list[tuple[float, str]]:
    return [(c.time, c.title) for c in load_project(Path(path)).chapters]


def _history_len(path: str) -> int:
    return len(ProjectWorkspace.open(path).project.history.entries)


def _refused(path: str, command: str, payload: dict[str, Any]) -> CodedValueError:
    with pytest.raises(CodedValueError) as caught:
        submit_host_command_result(path, command, payload)
    return caught.value


def test_add_chapter_command_refuses_a_taken_second(tmp_path: Path) -> None:
    path = _seeded(tmp_path)
    before = Path(path).read_bytes()
    history = _history_len(path)
    err = _refused(path, "AddChapter", {"time": 5.9, "title": "New"})
    assert (err.code, str(err)) == ("chapter_time_taken", "The old mill already starts at 0:05")
    assert Path(path).read_bytes() == before
    assert _history_len(path) == history


def test_add_chapter_command_refuses_a_blank_title_with_title_required(tmp_path: Path) -> None:
    path = _seeded(tmp_path)
    for blank in ("  ", "\u200b\u2060\u00ad"):
        err = _refused(path, "AddChapter", {"time": 9.0, "title": blank})
        assert (err.code, str(err)) == ("chapter_title_required", "A chapter needs a title")
    assert _chapters(path) == [(0.0, "Intro"), (5.4, "The old mill")]


def test_update_chapter_refuses_blanking_and_keeps_the_title(tmp_path: Path) -> None:
    path = _seeded(tmp_path)
    for blank in (" ", "\u200b\u2060\u00ad"):
        err = _refused(
            path, "UpdateChapter", {"old_time": 0, "old_title": "Intro", "time": 0, "title": blank}
        )
        assert (err.code, str(err)) == (
            "chapter_title_required",
            "A chapter needs a title. Kept Intro",
        )
    assert _chapters(path)[0] == (0.0, "Intro")


def test_update_chapter_refuses_a_retime_into_a_held_second(tmp_path: Path) -> None:
    path = _seeded(tmp_path)
    err = _refused(
        path, "UpdateChapter", {"old_time": 0, "old_title": "Intro", "time": 5.0, "title": "Intro"}
    )
    assert (err.code, str(err)) == ("chapter_time_taken", "The old mill already starts at 0:05")
    assert _chapters(path) == [(0.0, "Intro"), (5.4, "The old mill")]


def test_update_chapter_moves_inside_its_own_legacy_second(tmp_path: Path) -> None:
    path = _legacy(tmp_path)
    submit_host_command_result(
        path,
        "UpdateChapter",
        {"old_time": 10.2, "old_title": "Legacy A", "time": 10.4, "title": "Legacy A"},
    )
    assert (10.4, "Legacy A") in _chapters(path)


def test_update_chapter_may_keep_a_legacy_blank_title_while_it_moves(tmp_path: Path) -> None:
    path = _legacy(tmp_path)
    submit_host_command_result(
        path, "UpdateChapter", {"old_time": 4.1, "old_title": "", "time": 6.5, "title": ""}
    )
    assert (6.5, "") in _chapters(path)


@pytest.mark.parametrize("bad", [math.nan, math.inf, -1.0])
def test_update_chapter_refuses_nan_inf_and_negative_with_invalid_chapter(
    tmp_path: Path, bad: float
) -> None:
    ws = ProjectWorkspace.open(_seeded(tmp_path))
    with pytest.raises(CodedValueError) as caught:
        TimelineService(ws).update_chapter(0.0, "Intro", time=bad, title="Intro")
    assert caught.value.code == "invalid_chapter"


def test_update_chapter_keeps_an_unchanged_title_byte_for_byte_and_strips_a_changed_one(
    tmp_path: Path,
) -> None:
    path = _project(tmp_path, [ChapterMarker(time=1.0, title="Intro ")])
    submit_host_command_result(
        path,
        "UpdateChapter",
        {"old_time": 1.0, "old_title": "Intro ", "time": 2.0, "title": "Intro "},
    )
    assert _chapters(path) == [(2.0, "Intro ")]
    submit_host_command_result(
        path,
        "UpdateChapter",
        {"old_time": 2.0, "old_title": "Intro ", "time": 2.0, "title": " Opening "},
    )
    assert _chapters(path) == [(2.0, "Opening")]


def test_update_chapter_keeps_image_url(tmp_path: Path) -> None:
    path = _project(
        tmp_path, [ChapterMarker(time=1.0, title="Pic", image_url="https://cdn.example/a.jpg")]
    )
    submit_host_command_result(
        path, "UpdateChapter", {"old_time": 1.0, "old_title": "Pic", "time": 3.0, "title": "Pic 2"}
    )
    chapter = load_project(Path(path)).chapters[0]
    assert (chapter.time, chapter.title, chapter.image_url) == (
        3.0,
        "Pic 2",
        "https://cdn.example/a.jpg",
    )


@pytest.mark.asyncio
async def test_add_chapter_tool_returns_error_code_chapter_time_taken(tmp_path: Path) -> None:
    path = _seeded(tmp_path)
    async with Client(mcp_server.mcp) as client:
        result = await client.call_tool(
            "add_chapter_tool",
            {"project_path": path, "at_time": 5.2, "title": "New", "review_required": False},
        )
    assert result.is_error is True
    assert result.structured_content["error_code"] == "chapter_time_taken"
    assert "The old mill already starts at 0:05" in result.content[0].text
    assert _chapters(path) == [(0.0, "Intro"), (5.4, "The old mill")]


def test_add_chapter_tool_proposal_is_refused_at_propose_time(tmp_path: Path) -> None:
    path = _seeded(tmp_path)
    with pytest.raises(CodedValueError) as caught:
        mcp_timeline.add_chapter_tool(path, 0.3, "Cold open")
    assert (caught.value.code, str(caught.value)) == (
        "chapter_time_taken",
        "Intro already starts at 0:00",
    )
    assert load_project(Path(path)).edit_decisions == []


def test_cli_add_chapter_prints_the_refusal_and_code(tmp_path: Path) -> None:
    path = _seeded(tmp_path)
    result = runner.invoke(
        app, ["edit", "add-chapter", "--project", path, "--at-time", "5.9", "--title", "New"]
    )
    assert result.exit_code == 1
    assert result.output == (
        "Error: The old mill already starts at 0:05 (code chapter_time_taken)" + TRACEBACK_HINT
    )


def test_update_chapter_tool_renames_and_retimes(tmp_path: Path) -> None:
    path = _seeded(tmp_path)
    history = _history_len(path)
    renamed = json.loads(mcp_timeline.update_chapter_tool(path, "Intro", new_title="Cold open"))
    assert renamed["title"] == "Cold open"
    assert _history_len(path) == history + 1
    retimed = json.loads(mcp_timeline.update_chapter_tool(path, "Cold open", new_time=2.0))
    assert (retimed["time"], retimed["title"]) == (2.0, "Cold open")
    assert _history_len(path) == history + 2
    submit_host_history_command(path, "UndoHistory", {}, unguarded=True)
    assert _chapters(path) == [(0.0, "Cold open"), (5.4, "The old mill")]


def test_update_chapter_tool_refuses_taken_blank_not_found_and_ambiguous(tmp_path: Path) -> None:
    path = _project(
        tmp_path,
        [
            ChapterMarker(time=0.0, title="Intro"),
            ChapterMarker(time=5.4, title="Recap"),
            ChapterMarker(time=9.0, title="Recap"),
        ],
    )
    cases = [
        ({"title": "Intro", "new_time": 5.1}, "chapter_time_taken", "Recap already starts at 0:05"),
        (
            {"title": "Intro", "new_title": " "},
            "chapter_title_required",
            "A chapter needs a title. Kept Intro",
        ),
        ({"title": "Outro", "new_title": "X"}, "chapter_not_found", "No chapter is titled Outro"),
        (
            {"title": "Recap", "new_title": "X"},
            "chapter_ambiguous",
            "2 chapters are titled Recap, at 0:05, 0:09. Pass the time of the one to change.",
        ),
        ({"title": "Intro"}, "invalid_chapter", "Pass new_title, new_time or both"),
    ]
    for kwargs, code, message in cases:
        with pytest.raises(CodedValueError) as caught:
            mcp_timeline.update_chapter_tool(path, **kwargs)
        assert (caught.value.code, str(caught.value)) == (code, message)
    resolved = json.loads(
        mcp_timeline.update_chapter_tool(path, "Recap", at_time=9.0, new_title="Wrap")
    )
    assert resolved["title"] == "Wrap"
    assert _chapters(path) == [(0.0, "Intro"), (5.4, "Recap"), (9.0, "Wrap")]


def test_cli_update_chapter_retimes_and_refuses(tmp_path: Path) -> None:
    path = _seeded(tmp_path)
    moved = runner.invoke(
        app, ["edit", "update-chapter", "--project", path, "--title", "Intro", "--new-time", "2"]
    )
    assert moved.exit_code == 0, moved.output
    assert json.loads(moved.output)["time"] == 2.0
    refused = runner.invoke(
        app,
        [
            "edit",
            "update-chapter",
            "--project",
            path,
            "--title",
            "Intro",
            "--at-time",
            "2",
            "--new-time",
            "5.6",
        ],
    )
    assert refused.exit_code == 1
    assert refused.output == (
        "Error: The old mill already starts at 0:05 (code chapter_time_taken)" + TRACEBACK_HINT
    )
    assert _chapters(path) == [(2.0, "Intro"), (5.4, "The old mill")]


def test_editor_guest_gets_the_fixed_guest_message_for_both_codes(
    tmp_path: Path, sample_wav: Path
) -> None:
    path = _seeded(tmp_path)
    ws = ProjectWorkspace.open(path)
    artifacts = Path(ws.project.workspace_dir) / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / "premix.wav").write_bytes(sample_wav.read_bytes())
    version = ReviewService(ws).publish(label="rules")
    token = ShareService(ws).create(
        review_version_id=version["id"], capabilities=capabilities_for_role("editor")
    )["token"]
    client = TestClient(create_app())
    for seq, (payload, code) in enumerate(
        [
            ({"time": 5.9, "title": "New"}, "chapter_time_taken"),
            ({"time": 9.0, "title": " "}, "chapter_title_required"),
        ],
        start=1,
    ):
        response = client.post(
            f"/api/review/{token}/daw/document/command",
            json={
                "type": "AddChapter",
                "payload": payload,
                "client_id": "editor-tab",
                "client_seq": seq,
                "role": "guest",
            },
        )
        assert response.status_code == 400, response.text
        assert response.headers["X-Sharecut-Error-Code"] == code
        detail = response.json()["detail"]
        assert detail == GUEST_TEXT[code] == guest_message_for_code(code)
        assert "Intro" not in detail and "0:0" not in detail
    assert _chapters(path) == [(0.0, "Intro"), (5.4, "The old mill")]


GUEST_TEXT = {
    "chapter_time_taken": "Another chapter already starts in that second. Choose a different time.",
    "chapter_title_required": "A chapter needs a title. Name it and try again.",
}


def test_update_chapter_tool_moves_to_the_very_start(tmp_path: Path) -> None:
    path = _project(tmp_path, [ChapterMarker(time=3.0, title="A")])
    moved = json.loads(mcp_timeline.update_chapter_tool(path, "A", new_time=0.0))
    assert (moved["time"], moved["title"]) == (0.0, "A")
    assert _chapters(path) == [(0.0, "A")]


def test_an_empty_new_title_is_refused_not_ignored(tmp_path: Path) -> None:
    path = _seeded(tmp_path)
    with pytest.raises(CodedValueError) as caught:
        mcp_timeline.update_chapter_tool(path, "Intro", new_title="")
    assert (caught.value.code, str(caught.value)) == (
        "chapter_title_required",
        "A chapter needs a title. Kept Intro",
    )
    cli = runner.invoke(
        app, ["edit", "update-chapter", "--project", path, "--title", "Intro", "--new-title", ""]
    )
    assert cli.exit_code == 1
    assert cli.output == (
        "Error: A chapter needs a title. Kept Intro (code chapter_title_required)" + TRACEBACK_HINT
    )
    assert _chapters(path) == [(0.0, "Intro"), (5.4, "The old mill")]


def test_cli_update_chapter_picks_a_same_titled_chapter_by_time(tmp_path: Path) -> None:
    path = _project(
        tmp_path, [ChapterMarker(time=1.0, title="Dup"), ChapterMarker(time=5.0, title="Dup")]
    )
    base = ["edit", "update-chapter", "--project", path, "--title", "Dup"]
    ambiguous = runner.invoke(app, [*base, "--new-title", "Five"])
    assert ambiguous.exit_code == 1
    assert ambiguous.output == (
        "Error: 2 chapters are titled Dup, at 0:01, 0:05. Pass the time of the one to change."
        " (code chapter_ambiguous)" + TRACEBACK_HINT
    )
    nothing = runner.invoke(app, [*base, "--at-time", "5"])
    assert nothing.exit_code == 1
    assert nothing.output == (
        "Error: Pass new_title, new_time or both (code invalid_chapter)" + TRACEBACK_HINT
    )
    renamed = runner.invoke(app, [*base, "--at-time", "5", "--new-title", "Five"])
    assert renamed.exit_code == 0, renamed.output
    assert _chapters(path) == [(1.0, "Dup"), (5.0, "Five")]


def test_update_chapter_tool_finds_a_time_within_half_a_millisecond(tmp_path: Path) -> None:
    path = _project(
        tmp_path, [ChapterMarker(time=9.2, title="D"), ChapterMarker(time=9.7, title="D")]
    )
    mcp_timeline.update_chapter_tool(path, "D", at_time=9.7, new_title="Late")
    mcp_timeline.update_chapter_tool(path, "D", at_time=9.2004, new_title="Early")
    assert _chapters(path) == [(9.2, "Early"), (9.7, "Late")]
    with pytest.raises(CodedValueError) as caught:
        mcp_timeline.update_chapter_tool(path, "Early", at_time=9.201, new_title="X")
    assert caught.value.code == "chapter_not_found"


def test_exact_duplicate_legacy_rows_update_the_first(tmp_path: Path) -> None:
    path = _project(
        tmp_path,
        [
            ChapterMarker(time=10.0, title="Ads"),
            ChapterMarker(time=10.0, title="Ads"),
            ChapterMarker(time=20.0, title="Outro"),
        ],
    )
    mcp_timeline.update_chapter_tool(path, "Ads", new_title="Promo")
    assert _chapters(path) == [(10.0, "Promo"), (10.0, "Ads"), (20.0, "Outro")]
    moved = runner.invoke(
        app, ["edit", "update-chapter", "--project", path, "--title", "Ads", "--new-time", "30"]
    )
    assert moved.exit_code == 0, moved.output
    assert _chapters(path) == [(10.0, "Promo"), (20.0, "Outro"), (30.0, "Ads")]


def test_a_whitespace_legacy_title_may_stay_blank_while_it_moves(tmp_path: Path) -> None:
    path = _project(tmp_path, [ChapterMarker(time=1.0, title=" \u3000 ")])
    mcp_timeline.update_chapter_tool(path, " \u3000 ", new_time=2.0)
    submit_host_command_result(
        path,
        "UpdateChapter",
        {"old_time": 2.0, "old_title": " \u3000 ", "time": 3.0, "title": "\ufeff"},
    )
    assert _chapters(path) == [(3.0, " \u3000 ")]


def test_add_chapter_stores_a_title_trimmed_of_bom_and_separators(tmp_path: Path) -> None:
    path = _seeded(tmp_path)
    submit_host_command_result(path, "AddChapter", {"time": 9.0, "title": "\ufeffMail\u0085\x1f"})
    refusal = _refused(path, "AddChapter", {"time": 12.0, "title": "\ufeff\x1c\x85"})
    assert (refusal.code, str(refusal)) == ("chapter_title_required", "A chapter needs a title")
    assert _chapters(path)[-1] == (9.0, "Mail")


def test_propose_chapter_blank_returns_the_domain_code_not_a_payload_error(
    tmp_path: Path,
) -> None:
    path = _seeded(tmp_path)
    err = _refused(path, "ProposeChapter", {"time": 9.0, "title": "   "})
    assert (err.code, str(err)) == ("chapter_title_required", "A chapter needs a title")


def test_approving_a_proposal_whose_second_was_taken_holds_it_out(tmp_path: Path) -> None:
    path = _seeded(tmp_path)
    first = json.loads(mcp_timeline.add_chapter_tool(path, 9.0, "Late"))
    second = json.loads(mcp_timeline.add_chapter_tool(path, 12.0, "Later"))
    submit_host_command_result(path, "AddChapter", {"time": 9.4, "title": "Host"})
    approved = json.loads(
        mcp_edits.approve_edits_tool(path, ids=[first["decision_id"], second["decision_id"]])
    )
    assert approved["ids"] == [second["decision_id"]]
    assert [(h["id"], h["reason"], h.get("code")) for h in approved["held"]] == [
        (first["decision_id"], "Host already starts at 0:09", "chapter_time_taken")
    ]
    assert _chapters(path) == [
        (0.0, "Intro"),
        (5.4, "The old mill"),
        (9.4, "Host"),
        (12.0, "Later"),
    ]
    pending = [d.id for d in load_project(Path(path)).edit_decisions if not d.applied]
    assert pending == [first["decision_id"]]


def test_legacy_project_allows_unrelated_edits(tmp_path: Path) -> None:
    path = _legacy(tmp_path)
    submit_host_command_result(path, "AddChapter", {"time": 15.0, "title": "Wrap"})
    submit_host_command_result(
        path, "UpdateChapter", {"old_time": 4.1, "old_title": "", "time": 4.1, "title": "Ads"}
    )
    submit_host_command_result(
        path, "CutRange", {"start": 1.0, "end": 2.0, "mode": "ripple", "use_inaudible_opt": False}
    )
    assert _chapters(path) == [
        (0.0, "Intro"),
        (pytest.approx(3.1), "Ads"),
        (pytest.approx(9.2), "Legacy A"),
        (pytest.approx(9.7), "Legacy B"),
        (14.0, "Wrap"),
    ]
    submit_host_command_result(
        path, "DeleteChapter", {"time": _chapters(path)[3][0], "title": "Legacy B"}
    )
    assert [title for _, title in _chapters(path)] == ["Intro", "Ads", "Legacy A", "Wrap"]


def test_undo_and_redo_are_never_refused_by_the_rule(tmp_path: Path) -> None:
    path = _legacy(tmp_path)
    submit_host_command_result(path, "DeleteChapter", {"time": 10.7, "title": "Legacy B"})
    submit_host_history_command(path, "UndoHistory", {}, unguarded=True)
    assert (10.7, "Legacy B") in _chapters(path)
    submit_host_history_command(path, "RedoHistory", {}, unguarded=True)
    assert (10.7, "Legacy B") not in _chapters(path)

    submit_host_command_result(path, "AddChapter", {"time": 15.0, "title": "Mine"})
    submit_host_history_command(path, "UndoHistory", {}, unguarded=True)
    project = load_project(Path(path))
    project.chapters.append(ChapterMarker(time=15.5, title="Theirs"))
    save_project(project, Path(path))
    submit_host_history_command(path, "RedoHistory", {}, unguarded=True)
    assert (15.0, "Mine") in _chapters(path)


def test_two_writers_for_one_second_serialize_and_the_second_is_refused(tmp_path: Path) -> None:
    path = _seeded(tmp_path)
    first = TimelineService(ProjectWorkspace.open(path))
    second = TimelineService(ProjectWorkspace.open(path))
    first.add_chapter(9.0, "First")
    with pytest.raises(CodedValueError) as caught:
        second.add_chapter(9.3, "Second")
    assert (caught.value.code, str(caught.value)) == (
        "chapter_time_taken",
        "First already starts at 0:09",
    )
    assert _chapters(path) == [(0.0, "Intro"), (5.4, "The old mill"), (9.0, "First")]


def test_ambiguous_titles_with_one_clock_list_exact_times(tmp_path: Path) -> None:
    path = _project(
        tmp_path, [ChapterMarker(time=12.1, title="Recap"), ChapterMarker(time=12.6, title="Recap")]
    )
    with pytest.raises(CodedValueError) as caught:
        mcp_timeline.update_chapter_tool(path, "Recap", new_title="X")
    assert (caught.value.code, str(caught.value)) == (
        "chapter_ambiguous",
        "2 chapters are titled Recap, at 12.1 s, 12.6 s. Pass the time of the one to change.",
    )
    mcp_timeline.update_chapter_tool(path, "Recap", at_time=12.6, new_title="Later")
    assert _chapters(path) == [(12.1, "Recap"), (12.6, "Later")]


def test_ambiguous_titles_with_distinct_clocks_list_clocks(tmp_path: Path) -> None:
    path = _project(
        tmp_path,
        [
            ChapterMarker(time=3.0, title="Recap"),
            ChapterMarker(time=61.4, title="Recap"),
            ChapterMarker(time=3725.0, title="Recap"),
        ],
    )
    with pytest.raises(CodedValueError) as caught:
        mcp_timeline.update_chapter_tool(path, "Recap", new_title="X")
    assert str(caught.value) == (
        "3 chapters are titled Recap, at 0:03, 1:01, 1:02:05. Pass the time of the one to change."
    )


def test_at_time_picks_the_closest_of_two_sub_millisecond_twins(tmp_path: Path) -> None:
    path = _project(
        tmp_path, [ChapterMarker(time=5.0, title="D"), ChapterMarker(time=5.0003, title="D")]
    )
    mcp_timeline.update_chapter_tool(path, "D", at_time=5.0003, new_title="Twin")
    assert _chapters(path) == [(5.0, "D"), (5.0003, "Twin")]
    renamed = runner.invoke(
        app,
        [
            "edit",
            "update-chapter",
            "--project",
            path,
            "--title",
            "D",
            "--at-time",
            "5.0",
            "--new-title",
            "First",
        ],
    )
    assert renamed.exit_code == 0, renamed.output
    assert _chapters(path) == [(5.0, "First"), (5.0003, "Twin")]

    path = _project(
        tmp_path / "cli",
        [ChapterMarker(time=5.0, title="D"), ChapterMarker(time=5.0003, title="D")],
    )
    picked = runner.invoke(
        app,
        [
            "edit",
            "update-chapter",
            "--project",
            path,
            "--title",
            "D",
            "--at-time",
            "5.0003",
            "--new-title",
            "Twin",
        ],
    )
    assert picked.exit_code == 0, picked.output
    mcp_timeline.update_chapter_tool(path, "D", at_time=5.0, new_title="First")
    assert _chapters(path) == [(5.0, "First"), (5.0003, "Twin")]


def test_update_chapter_tool_refuses_a_huge_new_time_with_invalid_chapter(tmp_path: Path) -> None:
    path = _seeded(tmp_path)
    history = _history_len(path)
    for huge in (1e308, 1e12 + 1):
        with pytest.raises(CodedValueError) as caught:
            mcp_timeline.update_chapter_tool(path, "Intro", new_time=huge)
        assert (caught.value.code, str(caught.value)) == (
            "invalid_chapter",
            "chapter time must be at most 1e12 seconds",
        )
    assert _history_len(path) == history
    assert _chapters(path) == [(0.0, "Intro"), (5.4, "The old mill")]
