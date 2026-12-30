"""A guest still loads a project whose person-typed text reads as a host path (#7432)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from tests.guest_helpers import seed_transcript_project

from podcast_mcp.gui.server import create_app
from podcast_mcp.models.comment_parts import CommentActionItem, CommentReply
from podcast_mcp.models.editorial import TimelineComment
from podcast_mcp.models.timeline import ChapterMarker
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.collaboration import drop_absolute_path_strings
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role

PATH_TEXT = "/srv/x is where the take went"
HIDDEN = "Hidden: contains a file path"
AT = "2026-01-01T00:00:00Z"


@pytest.mark.parametrize("follow_latest", [False, True], ids=["pinned", "follow-latest"])
def test_guest_document_state_loads_with_path_led_text(
    minimal_project, sample_wav, follow_latest
) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = seed_transcript_project(minimal_project, sample_wav, with_take=False)
        ws.project.tracks[0].label = PATH_TEXT
        ws.project.tracks[0].speaker = PATH_TEXT
        ws.project.transcripts[0].words[0].text = PATH_TEXT
        ws.project.chapters = [ChapterMarker(time=0.0, title=PATH_TEXT)]
        ws.project.comments = [
            TimelineComment(
                id="k1",
                body=PATH_TEXT,
                author=PATH_TEXT,
                created_at=AT,
                timeline_start=0.5,
                resolved=True,
                resolved_by=PATH_TEXT,
                replies=[CommentReply(id="r1", body=PATH_TEXT, author=PATH_TEXT, created_at=AT)],
                action_items=[CommentActionItem(id="a1", text=PATH_TEXT)],
            )
        ]
        ws.save()
    version = ReviewService(ws).publish(label="v1")["id"]
    token = ShareService(ws).create(
        review_version_id=version,
        capabilities=capabilities_for_role("viewer"),
        follow_latest=follow_latest,
    )["token"]

    client = TestClient(create_app())
    state = f"/api/review/{token}/daw/document/state"
    res = client.get(f"{state}?phase=full")
    shell = client.get(f"{state}?phase=shell")

    assert res.status_code == 200, res.text
    assert shell.status_code == 200, shell.text
    assert "/srv/x" not in shell.text
    # A shell read sends no words, so the Script splits the row text and speaker name.
    row = shell.json()["project"]["transcript"]["utterances"][0]
    assert row["text"] == row["speaker"] == HIDDEN
    assert not row.get("words")
    assert "/srv/x" not in res.text
    body = res.json()
    comment = body["comments"][0]
    assert comment["body"] == comment["author"] == HIDDEN
    assert comment["replies"][0]["body"] == comment["replies"][0]["author"] == HIDDEN
    assert comment["action_items"][0]["text"] == HIDDEN
    assert comment["resolved_by"] is None
    assert body["project"]["tracks"][0]["label"] == HIDDEN
    assert body["project"]["chapters"][0]["title"] == HIDDEN
    row = body["project"]["transcript"]["utterances"][0]
    assert row["text"] == row["speaker"] == HIDDEN


def test_path_guard_keeps_required_text_a_string_and_nulls_the_rest() -> None:
    required = (
        "author",
        "body",
        "display_label",
        "display_name",
        "label",
        "name",
        "participant_name",
        "speaker",
        "title",
    )
    other = {"resolved_by": "/srv/x", "media_path": "C:\\take.wav"}

    action_item = {"text": PATH_TEXT, "done": False}
    spoken = {"text": PATH_TEXT, "word_index": 0}
    preview = {"text": PATH_TEXT, "word_index": 0, "source_id": None}

    row = {"text": PATH_TEXT, "speaker": "Ann"}

    once = drop_absolute_path_strings(
        {"rows": [dict.fromkeys(required, PATH_TEXT) | other, action_item, row, spoken, preview]}
    )

    assert once == {
        "rows": [
            dict.fromkeys(required, HIDDEN) | dict.fromkeys(other),
            {"text": HIDDEN, "done": False},
            {"text": HIDDEN, "speaker": "Ann"},
            {"text": None, "word_index": 0},
            {"text": HIDDEN, "word_index": 0, "source_id": None},
        ]
    }
    assert drop_absolute_path_strings(once) == once
