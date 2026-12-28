"""Guest free text (notes, reasons, vocabulary terms) refuses control characters."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from podcast_mcp.gui.schemas import TranscriptVocabularyPutRequest
from podcast_mcp.services.collaboration.guest_requests import (
    GuestRefineDoneRequest,
    GuestRefineWaiveRequest,
    GuestReplacementPreviewRequest,
    GuestSpeakerSplitRequest,
    GuestVocabularyPutRequest,
    GuestWordTimingContextRequest,
    ShareCommentRequest,
    ShareReplyRequest,
)
from podcast_mcp.services.document_sync.payloads_comments import AddCommentPayload, AddReplyPayload
from podcast_mcp.services.document_sync.payloads_transcript import (
    CorrectTranscriptWordPayload,
    ReplaceTranscriptMatchesPayload,
)

BAD = [
    "a\x00b",
    "a\x07b",
    "a\x1b[31m",
    "a\x7fb",
    "a\u202eb",
    "a\x85b",
    "a\u2066b",
]
INVISIBLE_DENY_LIST = [
    "\u200e",  # LRM
    "\u200f",  # RLM
    "\u061c",  # ALM
    "\ufeff",  # BOM / ZWNBSP
    "\u2060",  # Word Joiner
    "\u2061",  # Function Application
    "\u2062",  # Invisible Times
    "\u2063",  # Invisible Separator
    "\u2064",  # Invisible Plus
    "\U000e0000",  # Tag block start
    "\U000e0001",  # Language Tag
    "\U000e007f",  # Cancel Tag
]
TIMING_TARGET = {"track_id": "host", "source_id": None, "word_index": 0}
PREVIEW_TOKEN = "a" * 64


@pytest.mark.parametrize("text", BAD + [f"a{ch}b" for ch in INVISIBLE_DENY_LIST])
def test_a_control_or_invisible_char_in_all_free_text_models_is_refused(text: str) -> None:
    with pytest.raises(ValidationError):
        GuestRefineDoneRequest(notes=text)
    with pytest.raises(ValidationError):
        GuestRefineWaiveRequest(reason=text)
    with pytest.raises(ValidationError):
        GuestVocabularyPutRequest(terms=[text], guest_names=[], base_revision=None)
    with pytest.raises(ValidationError):
        GuestVocabularyPutRequest(terms=[], guest_names=[text], base_revision=None)
    with pytest.raises(ValidationError):
        GuestWordTimingContextRequest(
            target=TIMING_TARGET,
            expected_word={"text": text, "start": 0.0, "end": 1.0},
        )
    with pytest.raises(ValidationError):
        GuestReplacementPreviewRequest(search=text, replacement="ok")
    with pytest.raises(ValidationError):
        GuestReplacementPreviewRequest(search="ok", replacement=text)
    with pytest.raises(ValidationError):
        GuestSpeakerSplitRequest(track_id="host", speaker_count=2, names=[text, "Ben"])
    with pytest.raises(ValidationError):
        ShareCommentRequest(body=text, author="Ana", timeline_start=0.0)
    with pytest.raises(ValidationError):
        ShareReplyRequest(body=text, author="Ana")
    with pytest.raises(ValidationError):
        AddCommentPayload(body=text, author="Ana", timeline_start=0.0)
    with pytest.raises(ValidationError):
        AddReplyPayload(comment_id="c1", body=text, author="Ana")
    with pytest.raises(ValidationError):
        ReplaceTranscriptMatchesPayload(search=text, replacement="ok", preview_token=PREVIEW_TOKEN)
    with pytest.raises(ValidationError):
        ReplaceTranscriptMatchesPayload(search="ok", replacement=text, preview_token=PREVIEW_TOKEN)
    with pytest.raises(ValidationError):
        CorrectTranscriptWordPayload(track_id="host", word_index=0, text=text)
    with pytest.raises(ValidationError):
        CorrectTranscriptWordPayload(track_id="host", word_index=0, text="ok", expected_text=text)
    with pytest.raises(ValidationError):
        TranscriptVocabularyPutRequest(
            path="/tmp/ep.sharecut", terms=[text], guest_names=[], base_revision=None
        )
    with pytest.raises(ValidationError):
        TranscriptVocabularyPutRequest(
            path="/tmp/ep.sharecut", terms=[], guest_names=[text], base_revision=None
        )


@pytest.mark.parametrize("text", ["a\nb", "a\r\nb", "a\u2028b", "a\u2029b"])
def test_a_vocabulary_term_is_a_single_line(text: str) -> None:
    with pytest.raises(ValidationError):
        GuestVocabularyPutRequest(terms=[text], guest_names=[], base_revision=None)
    with pytest.raises(ValidationError):
        GuestVocabularyPutRequest(terms=[], guest_names=[text], base_revision=None)
    assert GuestRefineDoneRequest(notes=text).notes == text


def test_line_breaks_and_tabs_stay_welcome_in_free_text() -> None:
    text = "first line\r\nsecond\tcolumn\nthird, with é and 日本語"
    assert GuestRefineDoneRequest(notes=text).notes == text
    assert GuestRefineWaiveRequest(reason=text).reason == text
    request = GuestVocabularyPutRequest(
        terms=["Kübler-Ross"], guest_names=["Zoë"], base_revision=None
    )
    assert request.terms == ["Kübler-Ross"]


def test_a_term_is_trimmed_and_a_tab_inside_it_is_kept() -> None:
    request = GuestVocabularyPutRequest(
        terms=["  Kübler-Ross\r\n", "Kübler\tRoss\n"], guest_names=["Zoë\r"], base_revision=None
    )
    assert request.terms == ["Kübler-Ross", "Kübler\tRoss"]
    assert request.guest_names == ["Zoë"]


@pytest.mark.parametrize("char", list("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"))
def test_every_bidi_override_and_isolate_is_refused(char: str) -> None:
    with pytest.raises(ValidationError):
        GuestRefineDoneRequest(notes=f"a{char}b")


def test_joiners_in_persian_and_emoji_text_are_kept_in_every_field() -> None:
    text = "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645 \U0001f469\u200d\U0001f4bb \U0001f3f3\ufe0f\u200d\U0001f308"
    assert GuestRefineDoneRequest(notes=text).notes == text
    assert GuestRefineWaiveRequest(reason=text).reason == text
    request = GuestVocabularyPutRequest(terms=[text], guest_names=[text], base_revision=None)
    assert request.terms == [text]
    assert (
        GuestWordTimingContextRequest(
            target=TIMING_TARGET,
            expected_word={"text": text, "start": 0.0, "end": 1.0},
        ).expected_word.text
        == text
    )
    assert GuestReplacementPreviewRequest(search=text, replacement=text).search == text
    assert GuestSpeakerSplitRequest(
        track_id="host", speaker_count=2, names=[text, "Ben"]
    ).names == [
        text,
        "Ben",
    ]
    assert ShareCommentRequest(body=text, author="Ana", timeline_start=0.0).body == text
    assert ShareReplyRequest(body=text, author="Ana").body == text
    assert AddCommentPayload(body=text, author="Ana", timeline_start=0.0).body == text
    assert AddReplyPayload(comment_id="c1", body=text, author="Ana").body == text
    assert (
        ReplaceTranscriptMatchesPayload(
            search=text, replacement=text, preview_token=PREVIEW_TOKEN
        ).replacement
        == text
    )
    assert (
        CorrectTranscriptWordPayload(
            track_id="host", word_index=0, text=text, expected_text=text
        ).text
        == text
    )
    assert TranscriptVocabularyPutRequest(
        path="/tmp/ep.sharecut", terms=[text], guest_names=[text], base_revision=None
    ).terms == [text]


def test_mcp_and_http_guest_search_and_comments_filter_invisible_chars_but_keep_joiners(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
) -> None:
    import json
    from pathlib import Path

    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.models import load_project, save_project
    from podcast_mcp.project.store import WriteGrantKind, write_grant
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.collaboration.review import ReviewService
    from podcast_mcp.services.collaboration.share import ShareService
    from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
    from podcast_mcp.services.remote_mcp.protocol import handle_mcp_jsonrpc

    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    with write_grant(WriteGrantKind.DISPATCHER):
        ver = ReviewService(ws).publish(label="ft")
        token = ShareService(ws).create(
            review_version_id=ver["id"],
            capabilities=capabilities_for_role("editor", with_mcp=True),
        )["token"]
        client = TestClient(create_app())

        for bad in ("hi\u200e", "hi\ufeff", "hi\u2060", "hi\U000e0001", "hi\x00"):
            for tool, args in (
                ("guest_search_transcript", {"query": bad}),
                ("guest_add_comment", {"body": bad, "author": "Ana", "timeline_start": 0.0}),
                ("guest_add_reply", {"comment_id": "c1", "body": bad, "author": "Ana"}),
            ):
                res = handle_mcp_jsonrpc(
                    token,
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": tool, "arguments": args},
                    },
                )
                assert res["error"]["code"] == -32602, (tool, bad)

            assert (
                client.post(
                    f"/api/review/{token}/comments",
                    json={"body": bad, "author": "Ana", "timeline_start": 0.0},
                ).status_code
                == 422
            )
            assert (
                client.post(
                    f"/api/review/{token}/comments/c1/replies",
                    json={"body": bad, "author": "Ana"},
                ).status_code
                == 422
            )
            assert (
                client.put(
                    "/api/transcript/vocabulary",
                    json={
                        "path": str(minimal_project),
                        "terms": [bad],
                        "guest_names": [],
                        "base_revision": None,
                    },
                ).status_code
                == 422
            )

        joiners = "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645 \U0001f469\u200d\U0001f4bb"
        search_ok = handle_mcp_jsonrpc(
            token,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "guest_search_transcript", "arguments": {"query": joiners}},
            },
        )
        assert "error" not in search_ok
        comment_ok = handle_mcp_jsonrpc(
            token,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "guest_add_comment",
                    "arguments": {"body": joiners, "author": "Ana", "timeline_start": 0.0},
                },
            },
        )
        assert "error" not in comment_ok
        cid = json.loads(comment_ok["result"]["content"][0]["text"])["comment"]["id"]
        reply_ok = handle_mcp_jsonrpc(
            token,
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "guest_add_reply",
                    "arguments": {"comment_id": cid, "body": joiners, "author": "Ana"},
                },
            },
        )
        assert "error" not in reply_ok
