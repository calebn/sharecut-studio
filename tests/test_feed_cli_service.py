"""Unit tests for the CLI-extracted feed orchestration helpers in ``services.document.feed_cli``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from tests.test_grounded_copy_service import _make_episode

from feed_helpers import complete_show
from podcast_mcp.feed.model import NoShows
from podcast_mcp.models import ChapterMarker, Track, TrackRole, load_project, save_project
from podcast_mcp.services.document import (
    build_feed_show_response,
    check_grounded_copy_for_project,
    decide_grounded_copy_for_project,
    feed_edit_wire,
    format_feed_fields,
    format_feed_report,
    list_grounded_copy_for_project,
    load_grounded_copy_proposal_file,
    parse_proposal_status,
    propose_grounded_copy_from_file,
    read_feed_text_value,
    set_feed_field_for_person,
    unset_feed_field_for_person,
    write_feed_for_project,
)
from podcast_mcp.services.document import feed as feed_service
from podcast_mcp.util.coded_error import CodedValueError


class _OneShow(NoShows):
    def __init__(self) -> None:
        self.profile_ = complete_show()

    def shows(self) -> tuple[Any, ...]:
        return ()

    def profile(self, show_id: str) -> Any:
        return self.profile_


@pytest.fixture
def episode(minimal_project: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    project = load_project(minimal_project)
    project.tracks = [Track(id="host", label="Host", role=TrackRole.DIALOGUE, speaker="Ana Reyes")]
    project.chapters = [ChapterMarker(time=0, title="Cold open")]
    project.feed.show_id = "long-river"
    save_project(project, minimal_project)
    monkeypatch.setattr(feed_service, "default_show_source", _OneShow)
    return minimal_project


def test_read_feed_text_value_supports_inline_and_at_file(tmp_path: Path) -> None:
    assert read_feed_text_value("hello") == "hello"

    note = tmp_path / "intro.txt"
    note.write_text("Line one\nLine two", encoding="utf-8")
    assert read_feed_text_value(f"@{note}") == "Line one\nLine two"

    missing = tmp_path / "missing.txt"
    with pytest.raises(CodedValueError) as exc_info:
        read_feed_text_value(f"@{missing}")
    assert exc_info.value.code == "feed_file_unreadable"

    bad_utf8 = tmp_path / "bad.bin"
    bad_utf8.write_bytes(b"\xff\xfe")
    with pytest.raises(CodedValueError) as bad_info:
        read_feed_text_value(f"@{bad_utf8}")
    assert bad_info.value.code == "feed_file_unreadable"


def test_format_feed_report_and_fields() -> None:
    wire: dict[str, Any] = {
        "file": "missing",
        "channel": {
            "channel.title": {"value": "Long River", "source": {"kind": "rule", "rule": "show"}},
        },
        "item": {
            "item.intro": {
                "value": "Pinned intro",
                "source": {"kind": "pinned", "by": "person", "drifted": True},
            },
            "item.notes": {"value": None, "source": {"kind": "pending", "why": "Add notes."}},
        },
        "sections": {
            "credits": {"value": None, "source": {"kind": "pending", "why": "No credits yet."}},
            "chapters": {"value": [1], "source": {"kind": "rule", "rule": "chapter markers"}},
        },
        "findings": [
            {
                "key": "item.enclosure.url",
                "platform": "RSS",
                "severity": "blocker",
                "message": "Need audio URL",
                "fix": {"kind": "input", "key": "item.enclosure.url"},
            },
            {
                "key": "channel.image",
                "platform": None,
                "severity": "warn",
                "message": "Pick artwork",
                "fix": {"kind": "command", "command": "choose_art"},
            },
            {
                "key": "item.title",
                "platform": None,
                "severity": "warn",
                "message": "Clear pin",
                "fix": {"kind": "edit", "edit": {"op": "unset", "key": "item.title", "value": ""}},
            },
            {
                "key": "item.chapters",
                "platform": None,
                "severity": "warn",
                "message": "Unnamed chapter",
                "fix": None,
            },
        ],
    }

    report = format_feed_report(wire)
    assert "File: missing" in report
    assert "item.intro: Pinned intro  [person pin, changed since]" in report
    assert "item.notes: (missing) Add notes." in report
    assert "credits: (missing) No credits yet." in report
    assert "chapters: chapter markers" in report
    assert "blocker RSS: Need audio URL  (podcast feed set item.enclosure.url <value>)" in report
    assert "podcast feed set channel.image <https address or .jpg or .png file>" in report
    assert "podcast feed unset item.title" in report
    assert "podcast edit list-chapters" in report

    fields_json = json.loads(format_feed_fields(as_json=True))
    assert any(row["key"] == "item.intro" for row in fields_json)
    assert "item.intro" in format_feed_fields(as_json=False)


def test_build_feed_show_response_and_person_edits(episode: Path) -> None:
    xml_resp = build_feed_show_response(episode, mode="xml", check=False, strict=False)
    assert xml_resp["exit_code"] == 1
    assert xml_resp["trailing_newline"] is False
    assert xml_resp["warning"] is not None
    assert "blocker" in xml_resp["warning"]

    strict_resp = build_feed_show_response(episode, mode="json", check=True, strict=True)
    assert strict_resp["exit_code"] == 1
    assert json.loads(strict_resp["output"])["file"] == "none"

    edited = set_feed_field_for_person(episode, "item.intro", "Service helper intro")
    assert edited["key"] == "item.intro"
    assert edited["fact"]["value"] == "Service helper intro"

    credit_edit = set_feed_field_for_person(episode, "item.person[Ana Reyes].role", "guest")
    assert credit_edit["key"] == "item.person[Ana Reyes].role"
    assert credit_edit["fact"] is not None

    cleared = unset_feed_field_for_person(episode, "item.intro")
    assert cleared["key"] == "item.intro"

    with pytest.raises(CodedValueError) as write_err:
        write_feed_for_project(episode)
    assert write_err.value.code == "feed_blocked"

    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document import FeedService

    show_wire = feed_edit_wire(FeedService(ProjectWorkspace.open(episode)).read(), "show")
    assert show_wire["key"] == "show"
    assert show_wire["show"]["id"] == "long-river"


def test_parse_proposal_status_and_file_loading(tmp_path: Path) -> None:
    assert parse_proposal_status(None) is None
    assert parse_proposal_status("pending") == "pending"
    assert parse_proposal_status("accepted") == "accepted"
    assert parse_proposal_status("rejected") == "rejected"
    with pytest.raises(
        CodedValueError, match="status must be pending, accepted, or rejected"
    ) as err:
        parse_proposal_status("other")
    assert err.value.code == "invalid_proposal_status"

    assert load_grounded_copy_proposal_file(None) == (None, None)

    missing = tmp_path / "none.json"
    with pytest.raises(CodedValueError) as missing_err:
        load_grounded_copy_proposal_file(missing)
    assert missing_err.value.code == "invalid_input_file"

    not_obj = tmp_path / "list.json"
    not_obj.write_text("[]", encoding="utf-8")
    with pytest.raises(CodedValueError) as obj_err:
        load_grounded_copy_proposal_file(not_obj)
    assert obj_err.value.code == "invalid_input_file"

    bad_notes = tmp_path / "bad_notes.json"
    bad_notes.write_text(json.dumps({"show_notes": "wrong"}), encoding="utf-8")
    with pytest.raises(CodedValueError) as notes_err:
        load_grounded_copy_proposal_file(bad_notes)
    assert notes_err.value.code == "invalid_input_file"

    bad_clips = tmp_path / "bad_clips.json"
    bad_clips.write_text(json.dumps({"clip_copy": {}}), encoding="utf-8")
    with pytest.raises(CodedValueError) as clips_err:
        load_grounded_copy_proposal_file(bad_clips)
    assert clips_err.value.code == "invalid_input_file"


def test_grounded_copy_cli_service_wrappers(tmp_path: Path) -> None:
    ws = _make_episode(tmp_path)
    proj = ws.project.workspace_path()
    payload = tmp_path / "proposals.json"
    payload.write_text(
        json.dumps(
            {
                "show_notes": [
                    {
                        "at_sec": 4.0,
                        "text": "Tested 3 studio microphones and cut noise by 40%.",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    proposed = propose_grounded_copy_from_file(proj, from_file=payload)
    ids = [row["id"] for row in proposed["proposed_show_notes"]]
    assert len(ids) == 2

    listed = list_grounded_copy_for_project(proj, status="pending", detect_callouts=False)
    assert len(listed["show_notes"]) == 2

    checked = check_grounded_copy_for_project(proj, ids=[ids[0]])
    assert len(checked["show_notes"]) == 1

    decided = decide_grounded_copy_for_project(proj, accept_ids=[ids[0]], reject_ids=[ids[1]])
    assert decided["accepted_ids"] == [ids[0]]
    assert decided["rejected_ids"] == [ids[1]]
