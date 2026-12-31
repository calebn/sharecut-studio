"""Typed document-command payloads and published JSON Schema."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from podcast_mcp.services.document_sync.payloads import (
    document_command_json_schema,
    parse_document_command,
    validate_payload,
)
from podcast_mcp.services.document_sync.payloads_comments import COMMENT_BODY_MAX
from podcast_mcp.services.remote_mcp.tools import tool_input_schema

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "schemas" / "document-commands.schema.json"
DOCS_SITE_SCHEMA = ROOT / "docs-site" / "schemas" / "document-commands.schema.json"
DOCS_COMMANDS_PAGE = ROOT / "docs-site" / "pages" / "document-commands.md"


def test_checked_in_schema_matches_pydantic():
    assert SCHEMA_PATH.is_file()
    on_disk = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    generated = document_command_json_schema()
    generated["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    generated["$id"] = (
        "https://github.com/calebn/sharecut-studio/schemas/document-commands.schema.json"
    )
    generated["title"] = "DocumentCommandBody"
    generated["description"] = on_disk.get("description")
    assert json.dumps(on_disk, sort_keys=True) == json.dumps(generated, sort_keys=True)


def test_docs_site_schema_matches_checked_in():
    assert DOCS_SITE_SCHEMA.is_file()
    assert DOCS_SITE_SCHEMA.read_text(encoding="utf-8") == SCHEMA_PATH.read_text(encoding="utf-8")


def test_docs_site_document_commands_page_has_generated_catalog():
    text = DOCS_COMMANDS_PAGE.read_text(encoding="utf-8")
    assert "<!-- document-commands:generated -->" in text
    assert "<!-- /document-commands:generated -->" in text
    assert "`ApproveEdits`" in text
    assert "`guest_submit_document_command`" in text
    assert "`SetJoinMode`" in text
    assert "fade \\| crossfade \\| cut" in text


def test_docs_site_maturity_pack_files_exist():
    site = ROOT / "docs-site"
    for rel in (
        "pages/quickstart.md",
        "pages/errors.md",
        "pages/threat-model.md",
        "llms.txt",
        ".well-known/security.txt",
        ".well-known/api-catalog",
        "schemas/guest-share.openapi.json",
    ):
        assert (site / rel).is_file(), rel
    home = (site / "pages/home.md").read_text(encoding="utf-8")
    assert "Alpha" in home
    assert "may change" in home.lower() or "may break" in home.lower()
    share = (site / "pages/share-http.md").read_text(encoding="utf-8")
    assert "<!-- share-http-routes:generated -->" in share
    remote = (site / "pages/remote-mcp.md").read_text(encoding="utf-8")
    assert "<!-- remote-mcp-tools:generated -->" in remote
    oa = json.loads((site / "schemas/guest-share.openapi.json").read_text(encoding="utf-8"))
    assert "/api/review/{token}/daw/document/command" in oa["paths"]
    schemas = (oa.get("components") or {}).get("schemas") or {}
    assert "ShareCreateRequest" not in schemas


def test_mcp_guest_submit_schema_names_every_exported_command():
    mcp_schema = tool_input_schema("guest_submit_document_command")
    published = document_command_json_schema()
    assert mcp_schema["properties"]["type"]["enum"] == list(published["discriminator"]["mapping"])


def test_parse_rejects_unknown_payload_field():
    with pytest.raises(ValidationError):
        parse_document_command(
            {
                "type": "ApproveEdits",
                "payload": {"decision_ids": ["x"]},
                "client_id": "t",
                "client_seq": 1,
            }
        )


def test_apply_word_list_payload_is_strict_and_bounds_the_token():
    assert validate_payload("ApplyWordList", {}) == {"dry_run": False, "expected_plan_token": None}
    assert validate_payload("ApplyWordList", {"dry_run": True})["dry_run"] is True
    for bad in ({"extra": 1}, {"expected_plan_token": ""}, {"expected_plan_token": "x" * 129}):
        with pytest.raises(ValidationError):
            parse_document_command(
                {"type": "ApplyWordList", "payload": bad, "client_id": "t", "client_seq": 1}
            )


def test_validate_payload_split_at_time():
    out = validate_payload("SplitAtTime", {"at_time": 12.5, "track_ids": ["host"]})
    assert out["at_time"] == 12.5
    assert out["track_ids"] == ["host"]
    assert out.get("extra_at_times") is None
    both = validate_payload("SplitAtTime", {"at_time": 1.0, "extra_at_times": [2.0]})
    assert both["extra_at_times"] == [2.0]


@pytest.mark.parametrize(
    "extra",
    [[-0.5], [float("nan")], [float("inf")], [float("-inf")], [float(i) for i in range(17)]],
)
def test_split_at_time_rejects_bad_extra_times(extra):
    with pytest.raises(ValidationError):
        validate_payload("SplitAtTime", {"at_time": 1.0, "extra_at_times": extra})


def test_split_at_time_accepts_zero_and_sixteen_extra_times():
    zero = validate_payload("SplitAtTime", {"at_time": 1.0, "extra_at_times": [0.0]})
    assert zero["extra_at_times"] == [0.0]
    sixteen = [float(i) for i in range(16)]
    full = validate_payload("SplitAtTime", {"at_time": 1.0, "extra_at_times": sixteen})
    assert full["extra_at_times"] == sixteen


def test_suggest_pending_edit_rejects_nan_and_inverted():
    with pytest.raises(ValidationError):
        validate_payload(
            "SuggestPendingEdit", {"track_id": "host", "start": float("nan"), "end": 1.0}
        )
    with pytest.raises(ValidationError):
        validate_payload("SuggestPendingEdit", {"track_id": "host", "start": 1.0, "end": 0.25})


def test_comment_body_max_constant():
    assert COMMENT_BODY_MAX == 8000


@pytest.mark.parametrize("at", [-1.0, float("nan"), float("inf"), float("-inf")])
def test_split_at_time_rejects_invalid_primary_time(at):
    with pytest.raises(ValidationError):
        validate_payload("SplitAtTime", {"at_time": at, "track_ids": ["host"]})


def test_split_at_time_accepts_zero_primary_time():
    assert validate_payload("SplitAtTime", {"at_time": 0.0})["at_time"] == 0.0


@pytest.mark.parametrize("bad", ["a\u200eb", "a\ufeffb", "a\u2060b", "a\U000e0001b", "a\x00b"])
def test_text_payloads_reject_control_and_invisible_format_chars(bad: str):
    from podcast_mcp.util.coded_error import CodedValueError

    for cmd_type, payload in (
        ("AddComment", {"body": bad, "author": "Ana", "timeline_start": 0.0}),
        ("AddReply", {"comment_id": "c1", "body": bad, "author": "Ana"}),
        (
            "ReplaceTranscriptMatches",
            {"search": bad, "replacement": "ok", "preview_token": "a" * 64},
        ),
        (
            "ReplaceTranscriptMatches",
            {"search": "ok", "replacement": bad, "preview_token": "a" * 64},
        ),
        ("CorrectTranscriptWord", {"track_id": "host", "word_index": 0, "text": bad}),
        (
            "CorrectTranscriptWord",
            {"track_id": "host", "word_index": 0, "text": "ok", "expected_text": bad},
        ),
    ):
        with pytest.raises((ValidationError, CodedValueError)):
            validate_payload(cmd_type, payload)
