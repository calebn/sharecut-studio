"""Public review share tokens and routes."""

from __future__ import annotations

import errno
import json
import struct
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from actors import HOST_PERSON
from expired_links import let_expire
from pending_baseline import pending_baseline
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.gui.routes import review_share
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp.tools.review import create_review_share_tool
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.review_versions import get_version
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_access import share_allows_mcp
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.collaboration.share_comments import share_add_reply
from podcast_mcp.services.collaboration.share_views import (
    share_daw_project_view,
    share_project_view,
)
from podcast_mcp.services.collaboration.transcript_words import facts_rev
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.session_sync.access import GuestSeat
from podcast_mcp.util.coded_error import GENERIC_GUEST_MESSAGE, guest_message_for_code
from share_patches import patch_share
from transcript_word_helpers import seated, wired


def _seed_premix(minimal_project, sample_wav):
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def test_guest_audio_cache_headers_use_pinned_file(tmp_path, monkeypatch):
    from fastapi import FastAPI

    import podcast_mcp.gui.pinned_file_response as pinned_response
    import podcast_mcp.gui.routes.review_share as review_share
    from podcast_mcp.util.workspace_admission import operation

    audio = tmp_path / "mix.wav"
    audio.write_bytes(b"old audio")
    replacement = tmp_path / "replacement.wav"
    replacement.write_bytes(b"replacement audio")
    expected = f'"{audio.stat().st_mtime_ns}-{audio.stat().st_size}"'
    real_open = pinned_response.open_pinned_media

    def swap_after_open(path):
        source = real_open(path)
        audio.unlink()
        replacement.rename(audio)
        return source

    monkeypatch.setattr(pinned_response, "open_pinned_media", swap_after_open)
    monkeypatch.setattr(review_share, "_audio_slot", lambda _token: None)
    app = FastAPI()

    @app.get("/")
    def stream():
        with operation(tmp_path) as workspace:
            return review_share._audio_file_response("token", audio, workspace, cache_audio=True)

    response = TestClient(app).get("/")
    assert response.headers["etag"] == expected
    assert response.content == b"old audio"
    assert audio.read_bytes() == b"replacement audio"


def test_share_create_and_api(minimal_project, sample_wav, tmp_workspace, monkeypatch, tmp_path):

    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="Guest v1")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        public_base_url="http://example.test:8765",
    )
    assert share["url"].startswith("http://example.test:8765/r/")
    assert share["guest_mode"] == "comment"
    token = share["token"]

    view = share_project_view(token)
    assert view["mode"] == "review"
    assert view["guest_mode"] == "comment"
    assert view["review_version"]["id"] == ver["id"]

    # CI pytest does not build gui/web/dist; mount a minimal shell so /r/{token} exists.
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(
        "<!DOCTYPE html><html><head><title>ShareCut Studio</title></head><body></body></html>",
        encoding="utf-8",
    )
    client = TestClient(create_app(static_dir=dist))
    r = client.get(f"/api/review/{token}/project")
    assert r.status_code == 200
    assert r.json()["meta"]["name"]
    assert r.json()["video_enabled"] is False
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    r_video = client.get(f"/api/review/{token}/project")
    assert r_video.status_code == 200
    assert r_video.json()["video_enabled"] is True
    monkeypatch.delenv("PODCAST_VIDEO", raising=False)

    feats = client.get(f"/api/review/{token}/features")
    assert feats.status_code == 200
    assert "share.ui.routes" in feats.json()["features"]

    audio = client.get(f"/api/review/{token}/audio")
    assert audio.status_code == 200
    assert audio.headers["content-type"].startswith("audio/mpeg")

    spa = client.get(f"/r/{token}")
    assert spa.status_code == 200
    assert "text/html" in spa.headers.get("content-type", "")
    body = spa.text
    # Episode name from fixture project meta
    assert "<title>" in body
    assert 'property="og:title"' in body
    assert 'property="og:audio"' in body
    assert f"/api/review/{token}/audio" in body or "og:audio" in body

    posted = client.post(
        f"/api/review/{token}/comments",
        json={
            "body": "Guest note",
            "author": "guest",
            "timeline_start": 1.5,
        },
    )
    assert posted.status_code == 200
    assert posted.json()["comment"]["body"] == "Guest note"
    assert posted.json()["comment"]["review_version_id"] == ver["id"]

    ShareService(ws).revoke(token)
    denied = client.get(f"/api/review/{token}/project")
    assert denied.status_code == 404


def test_direct_loopback_share_audio_stays_on_app_origin(minimal_project, sample_wav, monkeypatch):
    ws = _seed_premix(minimal_project, sample_wav)
    version = ReviewService(ws).publish(label="Loopback review mix")
    shares = ShareService(ws)
    share = shares.create(review_version_id=version["id"])
    no_play_share = shares.create(review_version_id=version["id"], capabilities=["comment"])
    path = f"/api/review/{share['token']}/audio"
    signed_url = "https://storage.example.test/review.mp3?signature=example"
    redirect = MagicMock(return_value=signed_url)
    monkeypatch.setattr(review_share, "resolve_share_audio_redirect", redirect)
    with TestClient(
        create_app(), base_url="http://127.0.0.1:8765", follow_redirects=False
    ) as client:
        response = client.get(path, headers={"Range": "bytes=0-9"})
        assert response.status_code == 206
        assert response.headers["content-type"] == "audio/mpeg"
        assert response.headers["content-range"].startswith("bytes 0-9/")
        assert len(response.content) == 10
        denied = client.get(f"/api/review/{no_play_share['token']}/audio")
        assert denied.status_code == 403
        redirect.assert_not_called()

        relayed = client.get(path, headers={"X-ShareCut-Relayed": "1"})
        assert relayed.status_code == 302
        assert relayed.headers["location"] == signed_url
        redirect.assert_called_once_with(share["token"])

        response = client.get(f"https://review.example.test{path}")
        assert response.status_code == 302
        assert response.headers["location"] == signed_url


def test_guest_action_done_http_twin(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="Action")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "comment", "action"],
    )
    from podcast_mcp.services.collaboration.share_access import open_share_workspace
    from podcast_mcp.services.document import CommentService

    _row, sws = open_share_workspace(share["token"])
    comment = CommentService(sws).add(
        body="Fix levels",
        author="guest",
        timeline_start=2.0,
        action_texts=["Normalize"],
    )
    cid = comment.id
    aid = comment.action_items[0].id

    client = TestClient(create_app())
    done = client.post(
        f"/api/review/{share['token']}/comments/{cid}/actions/{aid}/done",
        json={"done": True, "by": "guest"},
    )
    assert done.status_code == 200
    assert done.json()["action_item"]["done"] is True

    no_action = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "comment"],
    )
    denied = client.post(
        f"/api/review/{no_action['token']}/comments/{cid}/actions/{aid}/done",
        json={"done": True, "by": "guest"},
    )
    assert denied.status_code == 403


def test_share_capabilities_and_remote_mcp(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="Caps")

    view_only = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    assert view_only["guest_mode"] == "view"
    assert view_only["mcp_url"] is None
    client = TestClient(create_app())
    tok = view_only["token"]
    assert client.get(f"/api/review/{tok}/audio").status_code == 200
    denied = client.post(
        f"/api/review/{tok}/comments",
        json={
            "body": "nope",
            "author": "g",
            "timeline_start": 0.0,
        },
    )
    assert denied.status_code == 403

    mcp_share = ShareService(ws).create(
        review_version_id=ver["id"],
        public_base_url="https://share.example",
        capabilities=["play", "comment", "mcp"],
    )
    assert mcp_share["mcp_url"] == f"https://share.example/mcp/{mcp_share['token']}/mcp"
    info = client.get(f"/mcp/{mcp_share['token']}")
    assert info.status_code == 200
    assert info.json()["ok"] is True

    # view-only share cannot open MCP info
    assert client.get(f"/mcp/{tok}").status_code == 403

    enabled = client.post(
        f"/mcp/{mcp_share['token']}/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}},
    )
    assert enabled.status_code == 200
    assert enabled.json()["result"] == {}
    assert share_allows_mcp(mcp_share["token"]) is True

    # Seed a comment then reply
    posted = client.post(
        f"/api/review/{mcp_share['token']}/comments",
        json={"body": "hi", "author": "a", "timeline_start": 0.1},
    )
    cid = posted.json()["comment"]["id"]
    reply = share_add_reply(mcp_share["token"], cid, body="re", author="b")
    assert reply["reply"]["body"] == "re" or "reply" in reply

    tool_json = create_review_share_tool(
        str(minimal_project),
        ver["id"],
        public_base_url="http://relay.test",
        role="editor",
    )
    assert json.loads(tool_json)["docs_role"] == "editor"


def test_sanitize_guest_project_view_strips_paths():
    from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_project_view

    raw = {
        "project_path": "/Users/host/secret/episode.sharecut",
        "meta": {"name": "ep", "workspace_dir": "/Users/host/secret"},
        "tracks": [
            {"id": "t1", "label": "Host", "media_path": "/Users/host/a.wav"},
        ],
        "history": [{"label": "cut /Users/host/x"}],
        "render_status": {
            "tracks": {"t1": {"stem_is_fresh": True, "stem_path": "/Users/host/t.wav"}},
            "premix": {"path": "/Users/host/premix.wav", "is_fresh": True},
        },
        "secret_abs": "/Users/host/leaked.txt",
        "timeline_duration_sec": 10.0,
    }
    out = sanitize_guest_project_view(raw)
    assert out["project_path"] == ""
    assert out["meta"] == {"name": "ep"}
    assert out["tracks"][0]["media_path"] is None
    assert out["tracks"][0]["has_source_audio"] is True
    empty = sanitize_guest_project_view({"tracks": [{"id": "empty", "media_path": None}]})
    assert empty["tracks"][0]["has_source_audio"] is False
    assert out["history"] == {
        "cursor": 0,
        "head_id": None,
        "can_undo": False,
        "can_redo": False,
        "entries": [],
        "groups": [],
    }
    assert "stem_path" not in out["render_status"]["tracks"]["t1"]
    assert "path" not in out["render_status"]["premix"]
    assert out.get("social_clips") == []
    assert out["edit_impact"] == {
        "pending_review_count": 0,
        "total_removed_sec": 0.0,
        "by_track_sec": {},
    }
    assert out["secret_abs"] is None
    blob = str(out)
    assert "/Users/" not in blob


def test_sanitize_guest_forces_transcript_words_false_when_words_omitted():
    from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_project_view

    out = sanitize_guest_project_view(
        {
            "project_path": "/x",
            "meta": {
                "name": "ep",
                "workspace_dir": "/secret",
                "hydration": {"transcript_words": True, "history_groups": True},
            },
            "transcript": {
                "utterances": [
                    {
                        "text": "hi",
                        "words": [{"text": "hi", "start": 0, "end": 1}],
                    }
                ]
            },
            "timeline_duration_sec": 1.0,
        }
    )
    assert out["meta"]["hydration"]["transcript_words"] is False
    assert "words" not in seated(out["transcript"])["utterances"][0]

    patch = sanitize_guest_project_view(
        {
            "meta": {"name": "ep", "hydration": {"transcript_words": True}},
            "transcript": {"utterances": [{"text": "hi", "words": [{"text": "hi"}]}]},
        }
    )
    assert patch["meta"]["hydration"]["transcript_words"] is False
    assert "words" not in seated(patch["transcript"])["utterances"][0]


def test_sanitize_guest_keeps_integer_word_index_lists_on_utterances():
    """Guests get per-track word indices (integers only), never ``words[]`` (#633, #752)."""
    from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_project_view

    out = sanitize_guest_project_view(
        {
            "meta": {"name": "ep", "hydration": {"transcript_words": True}},
            "transcript": {
                "utterances": [
                    {
                        "text": "to the",
                        "words": [{"text": "welcome", "start": 0, "end": 0.3}],
                        "ignored_word_indices": [0],
                        "edge_suppressed_word_indices": [0],
                    }
                ]
            },
        }
    )
    row = seated(out["transcript"])["utterances"][0]
    assert "words" not in row
    assert row["ignored_word_indices"] == [0]
    assert row["edge_suppressed_word_indices"] == [0]


def test_sanitize_guest_view_drops_suppressed_only_rows():
    """Guests never see a view-only suppressed_only row: its text is suppressed words (#758)."""
    from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_project_view

    out = sanitize_guest_project_view(
        {
            "meta": {"name": "ep", "hydration": {"transcript_words": True}},
            "transcript": {
                "utterances": [
                    {
                        "track_id": "host",
                        "text": "to the",
                        "words": [{"text": "welcome", "start": 0, "end": 0.3}],
                        "ignored_word_indices": [0],
                        "edge_suppressed_word_indices": [0],
                    },
                    {
                        "track_id": "guest",
                        "text": "um uh",
                        "words": [{"text": "um", "start": 0, "end": 0.2}],
                        "suppressed_only": True,
                    },
                ]
            },
        }
    )
    rows = seated(out["transcript"])["utterances"]
    assert len(rows) == 1
    assert rows[0]["track_id"] == "host"
    assert "words" not in rows[0]


def _words_view(*, patch: bool) -> dict:
    word = {
        "text": "hello",
        "start": 0.0,
        "end": 0.3,
        "timeline_start": 0.0,
        "timeline_end": 0.3,
        "mappable": True,
        "word_index": 0,
        "ignored": False,
        "suppressed": False,
        "confidence": 0.4,
        "unsure": True,
        "timing_target": {"track_id": "host", "source_id": None, "word_index": 0},
    }
    bleed = {
        **word,
        "text": "bleed",
        "word_index": 1,
        "suppressed": True,
        "timing_target": {**word["timing_target"], "word_index": 1},
    }
    view: dict = {
        "meta": {"name": "ep", "hydration": {"transcript_words": True}},
        "transcript": wired({"utterances": [{"text": "hello", "words": [word, bleed]}]}),
        "pending_edits": [
            {"id": "e1", "unsure_count": 1, "unsure_words": [{"text": "hello", "word_index": 0}]}
        ],
    }
    if not patch:
        view["project_path"] = "/x"
    return view


@pytest.mark.parametrize("patch", [False, True], ids=["full", "patch"])
def test_sanitize_guest_words_modes(patch):
    from podcast_mcp.services.collaboration.share_capabilities import GuestWords
    from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_project_view

    none = sanitize_guest_project_view(_words_view(patch=patch), words=GuestWords.NONE)
    assert "words" not in seated(none["transcript"])["utterances"][0]
    assert none["meta"]["hydration"]["transcript_words"] is False
    assert "unsure_words" not in none["pending_edits"][0]

    reading = sanitize_guest_project_view(_words_view(patch=patch), words=GuestWords.READING)
    [word] = seated(reading["transcript"])["utterances"][0]["words"]
    assert word == {
        "text": "hello",
        "start": 0.0,
        "end": 0.3,
        "timeline_start": 0.0,
        "timeline_end": 0.3,
        "mappable": True,
        "word_index": 0,
        "ignored": False,
    }
    assert reading["meta"]["hydration"]["transcript_words"] is True
    assert "unsure_words" not in reading["pending_edits"][0]
    assert reading["pending_edits"][0]["unsure_count"] == 1

    selectable = sanitize_guest_project_view(_words_view(patch=patch), words=GuestWords.SELECTABLE)
    [full_word] = seated(selectable["transcript"])["utterances"][0]["words"]
    assert full_word["confidence"] == 0.4
    assert full_word["timing_target"]["track_id"] == "host"
    assert selectable["meta"]["hydration"]["transcript_words"] is True
    assert selectable["pending_edits"][0]["unsure_words"][0]["text"] == "hello"


@pytest.mark.parametrize("bad", [False, True, 0, None, "none"], ids=repr)
def test_guest_transcript_fails_closed_on_a_non_enum_words_value(bad):
    from podcast_mcp.services.collaboration.guest_transcript_rows import guest_transcript
    from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_project_view

    shown = guest_transcript(_words_view(patch=True)["transcript"], words=bad)
    assert "words" not in shown["utterances"][0]
    out = sanitize_guest_project_view(_words_view(patch=False), words=bad)
    assert "words" not in seated(out["transcript"])["utterances"][0]
    assert out["meta"]["hydration"]["transcript_words"] is False
    assert "unsure_words" not in out["pending_edits"][0]


def _transcript_on_every_sanitizer(transcript, mode):
    from podcast_mcp.services.collaboration.frozen_view import frozen_projection
    from podcast_mcp.services.collaboration.share_capabilities import GuestWords
    from podcast_mcp.services.collaboration.share_sanitize import (
        guest_words,
        sanitize_guest_document_event,
        sanitize_guest_project_view,
    )
    from podcast_mcp.services.document_sync import ViewProjection

    words = GuestWords[mode]
    role = {"READING": "viewer", "SELECTABLE": "commenter"}.get(mode)
    reading = capabilities_for_role(role) if role else []
    assert guest_words(reading) is words
    view = {"transcript": transcript}
    event = sanitize_guest_document_event({"snapshot": {"project": view}}, reading=reading)
    shell = frozen_projection({"view": view}, ViewProjection.SHELL)
    return (
        sanitize_guest_project_view(view, words=words)["transcript"],
        event["snapshot"]["project"]["transcript"],
        shell["transcript"],
    )


@pytest.mark.parametrize("mode", ["NONE", "READING", "SELECTABLE"])
def test_guest_transcript_object_is_an_allowlist(mode):
    planted = {"utterances": [{"text": "hello", "extra": "x"}], "extra": "x"}
    for shown in _transcript_on_every_sanitizer(planted, mode):
        assert shown == {"utterances": [{"text": "hello"}]}


@pytest.mark.parametrize(
    "transcript",
    [["secret"], "secret", {"utterances": "secret"}, {"extra": "secret"}],
    ids=["list", "string", "utterances-not-a-list", "no-utterances"],
)
@pytest.mark.parametrize("mode", ["NONE", "READING", "SELECTABLE"])
def test_guest_gets_no_transcript_from_a_malformed_one(mode, transcript):
    assert _transcript_on_every_sanitizer(transcript, mode) == (None, None, None)


@pytest.mark.parametrize("mode", ["NONE", "READING", "SELECTABLE"])
def test_guest_utterance_rows_carry_only_allowlisted_keys(mode):
    from podcast_mcp.services.collaboration.guest_transcript_rows import guest_transcript
    from podcast_mcp.services.collaboration.share_capabilities import GuestWords

    shared_fields = {
        "track_id": "host",
        "source_id": "second-take",
        "speaker": "Host",
        "start": 0.0,
        "end": 1.0,
        "text": "hello",
        "timeline_start": 2.0,
        "timeline_end": 3.0,
        "timeline_spans": [{"start": 2.0, "end": 3.0}],
        "mappable": True,
        "edge_suppressed_word_indices": [3],
        "ignored_word_indices": [4],
        "locked_word_indices": [5],
    }
    words = _words_view(patch=True)["transcript"]["words"]
    row = {**shared_fields, "future_row_metadata": {"unrelated_host_detail": "fixture marker"}}
    transcript = {"utterances": [row], "words": words}
    shown = guest_transcript(transcript, words=GuestWords[mode])

    assert shown["utterances"] == [shared_fields]
    assert ("words" in shown) == (mode != "NONE")
    assert "future_row_metadata" in transcript["utterances"][0]


@pytest.mark.parametrize("mode", ["NONE", "READING", "SELECTABLE"])
def test_guest_rows_keep_locked_word_indices_in_every_mode(mode):
    from podcast_mcp.services.collaboration.guest_transcript_rows import guest_transcript
    from podcast_mcp.services.collaboration.share_capabilities import GuestWords

    transcript = {
        "utterances": [
            {
                "text": "hello",
                "words": [{"text": "hello", "word_index": 0}],
                "locked_word_indices": [0],
                "ignored_word_indices": [0],
            }
        ]
    }
    row = guest_transcript(transcript, words=GuestWords[mode])["utterances"][0]
    assert row["locked_word_indices"] == [0]
    assert row["ignored_word_indices"] == [0]


@pytest.mark.parametrize("mode", ["READING", "SELECTABLE"])
def test_guest_timed_words_keep_indices_when_hidden_words_are_omitted(mode):
    from podcast_mcp.services.collaboration.guest_transcript_rows import guest_transcript
    from podcast_mcp.services.collaboration.share_capabilities import GuestWords

    timed = [
        {"text": "the", "word_index": 0},
        {"text": "omit", "word_index": 1, "ignored": True},
        {"text": "suppressed", "word_index": 2, "suppressed": True},
        {"text": "rest", "word_index": 3},
    ]
    transcript = wired({"utterances": [{"text": "the rest", "words": timed}]})
    [row] = seated(guest_transcript(transcript, words=GuestWords[mode]))["utterances"]
    assert [(word["text"], word["word_index"]) for word in row["words"]] == [
        ("the", 0),
        ("rest", 3),
    ]
    assert len(timed) == 4


@pytest.mark.parametrize("mode", ["NONE", "READING", "SELECTABLE"])
def test_guest_spoken_text_keeps_a_path_said_inside_it(mode):
    from podcast_mcp.services.collaboration.share_capabilities import GuestWords
    from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_project_view

    spoken = "The sample is named /synthetic/example.wav in this recording."
    view = {
        "transcript": wired(
            {
                "utterances": [
                    {"text": spoken, "words": [{"text": "/synthetic/example.wav"}]},
                    {"text": "/synthetic/example.wav", "words": []},
                ]
            }
        )
    }
    out = sanitize_guest_project_view(view, words=GuestWords[mode])
    episode_row, path_row = seated(out["transcript"])["utterances"]
    assert episode_row["text"] == spoken
    assert path_row["text"] is None
    if mode == "NONE":
        assert "words" not in episode_row
    else:
        assert episode_row["words"][0]["text"] is None


def test_sanitize_guest_reading_words_still_null_an_absolute_path_text():
    from podcast_mcp.services.collaboration.share_capabilities import GuestWords
    from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_project_view

    view = {
        "meta": {"name": "ep", "hydration": {"transcript_words": True}},
        "transcript": wired(
            {"utterances": [{"text": "x", "words": [{"text": "/Users/host/a.wav", "start": 0.0}]}]}
        ),
    }
    out = sanitize_guest_project_view(view, words=GuestWords.READING)
    assert seated(out["transcript"])["utterances"][0]["words"][0]["text"] is None
    # A hash of the removed path would confirm a guess at it.
    [recording] = out["transcript"]["words"]["recordings"]
    assert recording["rev"] == facts_rev(recording["facts"])


def test_sanitize_guest_tracks_patch_does_not_inject_keys():
    from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_project_view

    out = sanitize_guest_project_view(
        {
            "tracks": [{"id": "t1", "media_path": "/Users/host/a.wav"}],
        }
    )
    assert list(out.keys()) == ["tracks"]
    assert out["tracks"][0]["media_path"] is None


def test_sanitize_guest_clips_patch_does_not_inject_keys():
    from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_project_view

    out = sanitize_guest_project_view(
        {
            "clips": {"tracks": {"host": [{"id": "c1"}]}, "clip_count": 1},
        }
    )
    assert list(out.keys()) == ["clips"]
    assert "edit_impact" not in out
    assert "social_clips" not in out
    assert "project_path" not in out


def test_sanitize_guest_project_view_proxy_and_edges():
    from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_project_view

    raw = {
        "project_path": "/x",
        "meta": {"name": "ep"},
        "tracks": [
            "skip-me",
            {
                "id": "t1",
                "media_path": "/secret.wav",
                "proxy": {
                    "hash": "abc",
                    "chunk_count": 1,
                    "object_store_prefix": "proxy/t1/abc/",
                    "object_store_uploaded_at": "2020-01-01T00:00:00Z",
                },
            },
        ],
        "history": [{"x": 1}],
        "render_status": {
            "tracks": {
                "t1": {"stem_path": "/s.wav", "ok": True},
                "t2": "raw",
            },
            "premix": "not-a-dict",
        },
    }
    out = sanitize_guest_project_view(raw)
    assert len(out["tracks"]) == 1
    assert out["tracks"][0]["proxy"]["hash"] == "abc"
    assert "object_store_prefix" not in out["tracks"][0]["proxy"]
    assert "object_store_uploaded_at" not in out["tracks"][0]["proxy"]
    assert out["render_status"]["tracks"]["t2"] == "raw"
    assert out["render_status"]["premix"] == "not-a-dict"


def test_share_create_proxy_ensure_failure_swallowed(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    monkeypatch.setattr(
        "podcast_mcp.services.media.ensure_and_upload_all_proxies",
        MagicMock(side_effect=RuntimeError("proxy boom")),
    )
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="ProxyFail")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    assert share["token"]


def test_share_revoke_proxy_cleanup_failure_swallowed(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.load_object_store_config",
        lambda config_path=None: None,
    )
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="RevokeProxy")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.delete_all_proxies_if_unused",
        MagicMock(side_effect=RuntimeError("cleanup boom")),
    )
    out = ShareService(ws).revoke(share["token"])
    assert out["revoked"] is True


def test_share_daw_routes_view_cap(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="Daw")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view", "comment"],
    )
    token = share["token"]
    client = TestClient(create_app())

    daw = client.get(f"/api/review/{token}/daw/project")
    assert daw.status_code == 200
    body = daw.json()
    assert body["meta"]["name"]
    assert "workspace_dir" not in body["meta"]
    assert body["project_path"] == ""
    assert body["history"] == {
        "cursor": 0,
        "head_id": HistoryService(ProjectWorkspace.open(minimal_project)).status().head_id,
        "can_undo": False,
        "can_redo": False,
        "entries": [],
        "groups": [],
    }
    assert "/Users/" not in daw.text

    detail = client.get(f"/api/review/{token}/daw/project", params={"phase": "detail"})
    assert detail.status_code == 200
    dbody = detail.json()
    assert "tracks" not in dbody
    assert dbody["meta"]["hydration"]["transcript_words"] is False
    assert dbody["meta"]["hydration"]["history_groups"] is False
    assert dbody.get("transcript") is None

    bad_phase = client.get(f"/api/review/{token}/daw/project", params={"phase": "nope"})
    assert bad_phase.status_code == 422

    meta = client.get(f"/api/review/{token}/daw/meta")
    assert meta.status_code == 200
    assert "mtime_ns" in meta.json()
    assert "path" not in meta.json()

    audio = client.get(f"/api/review/{token}/daw/audio?kind=premix")
    assert audio.status_code == 200

    review_audio = client.get(f"/api/review/{token}/daw/audio?kind=review")
    assert review_audio.status_code == 200

    raw_denied = client.get(f"/api/review/{token}/daw/audio?kind=raw")
    assert raw_denied.status_code == 403

    rerender_denied = client.get(f"/api/review/{token}/daw/audio?kind=premix&rerender=true")
    assert rerender_denied.status_code == 403


def test_guest_detail_http_does_not_build_words(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="DawDetail")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view", "comment"],
    )

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("guest DETAIL must not map transcript words")

    monkeypatch.setattr(
        "podcast_mcp.services.document_sync.projection_assembler.map_transcript_utterances_to_timeline",
        _boom,
    )
    monkeypatch.setattr(
        "podcast_mcp.services.document_sync.projection_assembler.HistoryService.list_entries",
        _boom,
    )
    body = share_daw_project_view(share["token"], phase="detail")
    assert body.get("transcript") is None
    assert body["meta"]["hydration"]["transcript_words"] is False
    assert "history" not in body


def test_share_daw_requires_view_cap(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="NoView")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "comment"],
    )
    client = TestClient(create_app())
    assert client.get(f"/api/review/{share['token']}/daw/project").status_code == 403


def test_share_expired_token(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="Exp")
    share = ShareService(ws).create(review_version_id=ver["id"], capabilities=["play", "view"])
    let_expire(ws.project, share)
    client = TestClient(create_app())
    assert client.get(f"/api/review/{share['token']}/project").status_code == 404
    assert client.get(f"/api/review/{share['token']}/daw/project").status_code == 404


@pytest.mark.usefixtures("live_review_view")
def test_guest_tells_its_own_suggestions_from_the_author_ref(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole

    ws = _seed_premix(minimal_project, sample_wav)
    ws.project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        )
    ]
    ws.project.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0)
    ]
    ws.save()
    ver = ReviewService(ws).publish(label="Authors")
    client = TestClient(create_app())
    tokens = [
        ShareService(ws).create(
            review_version_id=ver["id"], capabilities=capabilities_for_role("commenter")
        )["token"]
        for _ in range(2)
    ]
    for seq, (token, start) in enumerate(zip(tokens, (0.2, 2.0), strict=True), start=1):
        suggested = client.post(
            f"/api/review/{token}/daw/document/command",
            json={
                "client_id": token,
                "client_seq": seq,
                "role": "guest",
                "type": "SuggestPendingEdit",
                "payload": {"track_id": "host", "start": start, "end": start + 0.3},
            },
        )
        assert suggested.status_code == 200, suggested.text

    authors = [client.get(f"/api/review/{t}/project").json()["author"] for t in tokens]
    assert len(set(authors)) == 2
    for token, author in zip(tokens, authors, strict=True):
        assert author.startswith("share:")
        assert token not in author
        assert client.get(f"/api/review/{author.removeprefix('share:')}/project").status_code == 404
        state = client.get(f"/api/review/{token}/daw/document/state?phase=full").json()
        by_start = {
            round(e["source_start"], 3): e["author"] for e in state["project"]["pending_edits"]
        }
        assert by_start == {0.2: authors[0], 2.0: authors[1]}


@pytest.mark.usefixtures("live_review_view")
def test_share_daw_document_command_caps(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    from podcast_mcp.models import (
        Clip,
        EditDecision,
        EditDecisionType,
        MediaAsset,
        Track,
        TrackRole,
    )

    ws = _seed_premix(minimal_project, sample_wav)
    ws.project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        )
    ]
    ws.project.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=10.0,
            timeline_start=0.0,
        )
    ]
    ws.save()

    ver = ReviewService(ws).publish(label="DocCaps")
    client = TestClient(create_app())

    view_share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    view_tok = view_share["token"]
    denied = client.post(
        f"/api/review/{view_tok}/daw/document/command",
        json={
            "client_id": "t",
            "client_seq": 1,
            "role": "guest",
            "type": "SuggestPendingEdit",
            "payload": {
                "track_id": "host",
                "start": 0.1,
                "end": 0.3,
                "reason": "nope",
            },
        },
    )
    assert denied.status_code == 403

    suggest_share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=capabilities_for_role("commenter"),
    )
    sug_tok = suggest_share["token"]
    suggested = client.post(
        f"/api/review/{sug_tok}/daw/document/command",
        json={
            "client_id": "t",
            "client_seq": 1,
            "role": "guest",
            "type": "SuggestPendingEdit",
            "payload": {
                "track_id": "host",
                "start": 0.2,
                "end": 0.4,
                "reason": "guest:suggest",
            },
        },
    )
    assert suggested.status_code == 200
    assert suggested.json()["ok"] is True

    ws = ProjectWorkspace.open(minimal_project)
    ws.project.edit_decisions.append(
        EditDecision(
            id="pend-share-1",
            type=EditDecisionType.REMOVE,
            track_id="host",
            start=0.5,
            end=1.0,
            reason="test",
            review_required=True,
            applied=False,
        )
    )
    ws.save()

    def nudge(edit_id: str, seq: int):
        return client.post(
            f"/api/review/{sug_tok}/daw/document/command",
            json={
                "client_id": "t",
                "client_seq": seq,
                "role": "guest",
                "type": "UpdatePendingEdit",
                "payload": {
                    "id": edit_id,
                    "start": 0.55,
                    "end": 1.05,
                    "snap": False,
                    "expected": pending_baseline(load_project(minimal_project), edit_id),
                },
            },
        )

    assert nudge("pend-share-1", 2).status_code == 403
    own = next(e.id for e in load_project(minimal_project).edit_decisions if e.id != "pend-share-1")
    assert nudge(own, 2).status_code == 200

    approve_blocked = client.post(
        f"/api/review/{sug_tok}/daw/document/command",
        json={
            "client_id": "t",
            "client_seq": 3,
            "role": "guest",
            "type": "ApproveEdits",
            "payload": {"ids": ["pend-share-1"]},
        },
    )
    assert approve_blocked.status_code == 403

    edit_share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=capabilities_for_role("editor"),
    )
    edit_tok = edit_share["token"]
    approved = client.post(
        f"/api/review/{edit_tok}/daw/document/command",
        json={
            "client_id": "t",
            "client_seq": 4,
            "role": "guest",
            "type": "ApproveEdits",
            "payload": {"ids": ["pend-share-1"]},
        },
    )
    assert approved.status_code == 200
    assert approved.json()["ok"] is True


def test_guest_render_preview_requires_edit(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.services.collaboration.review import ReviewService
    from podcast_mcp.services.collaboration.share import ShareService

    monkeypatch.setenv("PODCAST_GUEST_RENDER", "1")
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="RenderPreview")
    client = TestClient(create_app())

    view_tok = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )["token"]
    denied = client.post(f"/api/review/{view_tok}/daw/render-preview")
    assert denied.status_code == 403
    comment_tok = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=capabilities_for_role("commenter"),
    )["token"]
    assert client.post(f"/api/review/{comment_tok}/daw/render-preview").status_code == 403

    calls: list[bool] = []

    def fake_preview(
        self, *, rerender=True, progress=None, cancel_check=None, defer_reconcile=False
    ):
        calls.append(rerender)
        return {"ok": True}

    monkeypatch.setattr(
        "podcast_mcp.services.pipeline.PipelineService.render_preview",
        fake_preview,
    )
    edit_tok = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=capabilities_for_role("editor"),
    )["token"]
    ok = client.post(f"/api/review/{edit_tok}/daw/render-preview")
    assert ok.status_code == 202
    job_id = ok.json()["job"]["id"]
    status = client.get(f"/api/review/{edit_tok}/daw/render-preview/{job_id}")
    assert status.status_code == 200
    assert status.json()["job"]["status"] in {"queued", "running", "ok"}
    assert "project_path" not in status.json()["job"]
    assert "path" not in str(status.json())
    assert client.get(f"/api/review/{view_tok}/daw/render-preview/{job_id}").status_code == 403
    assert client.get(f"/api/review/{comment_tok}/daw/render-preview/{job_id}").status_code == 403
    from types import SimpleNamespace

    other_job = SimpleNamespace(
        kind="render_preview",
        project_path="/another/episode.sharecut",
    )
    monkeypatch.setattr(client.app.state.jobs, "get_job", lambda _id: other_job)
    assert client.get(f"/api/review/{edit_tok}/daw/render-preview/{job_id}").status_code == 404


def test_guest_render_and_upload_follow_the_document_command_gate(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
) -> None:
    from podcast_mcp.services.collaboration.review import ReviewService
    from podcast_mcp.services.collaboration.share import ShareService

    monkeypatch.setenv("PODCAST_GUEST_RENDER", "1")
    monkeypatch.setattr(
        "podcast_mcp.services.pipeline.PipelineService.render_preview",
        lambda self, **_kwargs: {"ok": True},
    )
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="EditGate")
    client = TestClient(create_app())
    blind_tok = ShareService(ws).create(review_version_id=ver["id"], capabilities=["play", "edit"])[
        "token"
    ]
    comment_tok = ShareService(ws).create(
        review_version_id=ver["id"], capabilities=capabilities_for_role("commenter")
    )["token"]
    edit_tok = ShareService(ws).create(
        review_version_id=ver["id"], capabilities=capabilities_for_role("editor")
    )["token"]
    wav = sample_wav.read_bytes()

    def upload(token: str):
        return client.post(
            f"/api/review/{token}/daw/media/upload?filename=g.wav",
            content=wav,
            headers={"Content-Type": "application/octet-stream"},
        )

    assert client.post(f"/api/review/{blind_tok}/daw/render-preview").status_code == 403
    assert upload(blind_tok).status_code == 403
    assert client.post(f"/api/review/{comment_tok}/daw/render-preview").status_code == 403
    assert upload(comment_tok).status_code == 403

    render = client.post(f"/api/review/{edit_tok}/daw/render-preview")
    assert render.status_code == 202
    job_id = render.json()["job"]["id"]
    assert client.get(f"/api/review/{edit_tok}/daw/render-preview/{job_id}").status_code == 200
    assert client.get(f"/api/review/{blind_tok}/daw/render-preview/{job_id}").status_code == 403
    uploaded = upload(edit_tok)
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["complete"] is True


def test_guest_render_preview_disabled_by_default(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.services.collaboration.review import ReviewService
    from podcast_mcp.services.collaboration.share import ShareService

    monkeypatch.delenv("PODCAST_GUEST_RENDER", raising=False)
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="NoGuestRender")
    client = TestClient(create_app())
    edit_tok = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=capabilities_for_role("editor"),
    )["token"]
    denied = client.post(f"/api/review/{edit_tok}/daw/render-preview")
    assert denied.status_code == 403
    assert denied.json() == {
        "detail": "Heavy rendering on shared links is turned off on this host. Ask the host to enable it."
    }
    assert denied.headers["x-sharecut-error-code"] == "guest_render_disabled"


def test_guest_render_preview_returns_before_render_finishes(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
) -> None:
    pytest.importorskip("fastapi")
    import threading

    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.services.collaboration.review import ReviewService
    from podcast_mcp.services.collaboration.share import ShareService

    monkeypatch.setenv("PODCAST_GUEST_RENDER", "1")
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="RenderAsync")
    token = ShareService(ws).create(
        review_version_id=ver["id"], capabilities=capabilities_for_role("editor")
    )["token"]
    started = threading.Event()
    release = threading.Event()

    def slow_preview(
        self, *, rerender=True, progress=None, cancel_check=None, defer_reconcile=False
    ):
        started.set()
        release.wait(timeout=5)
        return {"ok": True}

    monkeypatch.setattr(
        "podcast_mcp.services.pipeline.PipelineService.render_preview", slow_preview
    )
    client = TestClient(create_app())
    try:
        response = client.post(f"/api/review/{token}/daw/render-preview")
        assert response.status_code == 202
        assert response.json()["job"]["id"]
        assert started.wait(timeout=5)
        status = client.get(
            f"/api/review/{token}/daw/render-preview/{response.json()['job']['id']}"
        )
        assert status.json()["job"]["status"] == "running"
    finally:
        release.set()


def test_guest_render_preview_conflict_when_host_job_running(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
) -> None:
    pytest.importorskip("fastapi")
    import threading

    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.services.collaboration.review import ReviewService
    from podcast_mcp.services.collaboration.share import ShareService

    monkeypatch.setenv("PODCAST_GUEST_RENDER", "1")
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="RenderBusy")
    app = create_app()
    client = TestClient(app)

    started = threading.Event()
    release = threading.Event()

    def slow_preview(
        self, *, rerender=True, progress=None, cancel_check=None, defer_reconcile=False
    ):
        started.set()
        release.wait(timeout=5)
        return {"ok": True}

    monkeypatch.setattr(
        "podcast_mcp.services.pipeline.PipelineService.render_preview",
        slow_preview,
    )
    edit_tok = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=capabilities_for_role("editor"),
    )["token"]
    job = app.state.jobs.start_render_preview(ws.path)
    assert started.wait(timeout=5)
    try:
        denied = client.post(f"/api/review/{edit_tok}/daw/render-preview")
        assert denied.status_code == 409
    finally:
        release.set()
        app.state.jobs.wait(job, timeout=5)


def test_sanitize_guest_session_snapshot_strips_wav():
    from podcast_mcp.services.collaboration.share_sanitize import (
        sanitize_guest_session_event,
        sanitize_guest_session_snapshot,
    )

    snap = sanitize_guest_session_snapshot(
        {
            "playhead_sec": 1.0,
            "wav": "/Users/secret/a.wav",
            "compare_segments": [{"wav": "/Users/secret/b.wav"}],
            "source": "premix",
        }
    )
    assert snap["wav"] is None
    assert snap["compare_segments"] is None
    assert snap["source"] == "premix"
    assert snap.get("playhead_sec") == 1.0
    event = sanitize_guest_session_event(
        {
            "type": "Applied",
            "snapshot": {"wav": "/tmp/x.wav", "source": "premix"},
            "wav": "/Users/secret/top.wav",
            "compare_segments": [{"wav": "/tmp/y.wav"}],
            "ok_url": "/api/review/tok/project",
            "win_path": r"C:\Users\secret\a.wav",
            "nested": {"leak": "/etc/passwd", "safe": "raw/host.wav"},
        }
    )
    assert event["snapshot"]["wav"] is None
    assert event["wav"] is None
    assert event["compare_segments"] is None
    assert event["ok_url"] == "/api/review/tok/project"
    assert event["win_path"] is None
    assert event["nested"]["leak"] is None
    assert event["nested"]["safe"] == "raw/host.wav"


def test_share_service_refuses_restricted_without_accounts_flag(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    monkeypatch.delenv("PODCAST_SHARE_ACCOUNTS", raising=False)
    ws = _seed_premix(minimal_project, sample_wav)
    from podcast_mcp.services.collaboration.review import ReviewService
    from podcast_mcp.services.collaboration.share import ShareService

    ver = ReviewService(ws).publish(label="NoRestricted")
    with pytest.raises(ValueError, match="ROADMAP"):
        ShareService(ws).create(
            review_version_id=ver["id"],
            general_access="restricted",
        )
    with pytest.raises(ValueError, match="ROADMAP"):
        ShareService(ws).create(
            review_version_id=ver["id"],
            require_sign_in=True,
        )


def test_auth_router_404_without_share_accounts(monkeypatch):
    monkeypatch.delenv("PODCAST_SHARE_ACCOUNTS", raising=False)
    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app

    client = TestClient(create_app())
    assert client.get("/auth/providers").status_code == 404


def test_sanitize_guest_document_event_strips_paths():
    from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_document_event

    event = {
        "type": "Applied",
        "plane": "document",
        "command": {
            "type": "ApproveEdits",
            "client_id": "agent",
            "payload": {"ids": ["e1"]},
            "path": "/Users/host/secret",
        },
        "snapshot": {
            "server_seq": 3,
            "history": {
                "cursor": 1,
                "can_undo": True,
                "groups": [{"kind": "mutation", "title": "add comment"}],
            },
            "project": {
                "project_path": "/Users/host/secret/episode.sharecut",
                "meta": {"name": "ep", "workspace_dir": "/Users/host/secret"},
                "tracks": [{"id": "t1", "media_path": "/Users/host/a.wav"}],
                "history": [],
            },
            "comments": [],
        },
        "server_seq": 3,
    }
    out = sanitize_guest_document_event(event)
    assert out["command"] == {"type": "ApproveEdits"}
    assert out["snapshot"]["history"]["groups"] == []
    assert "add comment" not in str(out)
    assert out["snapshot"]["project"]["project_path"] == ""
    assert "workspace_dir" not in out["snapshot"]["project"]["meta"]
    blob = str(out)
    assert "/Users/" not in blob
    assert "workspace_dir" not in blob


def test_sanitize_guest_document_event_keeps_file_signature():
    from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_document_event

    event = {
        "type": "Applied",
        "plane": "document",
        "command": {"type": "AddComment", "client_id": "agent", "payload": {}},
        "snapshot": {
            "server_seq": 3,
            "comments": [],
            "file": {"mtime_ns": 111, "size": 22},
            "file_before": {"mtime_ns": 100, "size": 20},
        },
        "server_seq": 3,
    }
    out = sanitize_guest_document_event(event)
    assert out["snapshot"]["file"] == {"mtime_ns": 111, "size": 22}
    assert out["snapshot"]["file_before"] == {"mtime_ns": 100, "size": 20}


def test_sanitize_guest_document_event_reduces_file_signature_to_numbers():
    from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_document_event

    event = {
        "type": "Applied",
        "plane": "document",
        "snapshot": {
            "server_seq": 3,
            "file": {"mtime_ns": 111, "size": 22, "ino": 9, "path": "/Users/host/ep.json"},
            "file_before": {"mtime_ns": "100", "size": 20},
        },
        "server_seq": 3,
    }
    out = sanitize_guest_document_event(event)
    assert out["snapshot"]["file"] == {"mtime_ns": 111, "size": 22}
    assert "file_before" not in out["snapshot"]


@pytest.mark.usefixtures("live_review_view")
def test_guest_daw_ws_snapshots_and_fanout(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="GuestWS")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    token = share["token"]
    client = TestClient(create_app())

    from podcast_mcp.services.document_sync import DocumentSyncService
    from podcast_mcp.services.document_sync.commands import DocumentCommand
    from podcast_mcp.services.session_sync.service import SessionSyncService

    SessionSyncService(ws.project).submit_control(
        "SetPlayhead", {"playhead_sec": 2.5}, client_id="host-a"
    )

    with client.websocket_connect(f"/api/review/{token}/daw/ws") as guest_ws:
        first = guest_ws.receive_json()
        second = guest_ws.receive_json()
        planes = {first["plane"], second["plane"]}
        assert planes == {"session", "document"}
        by_plane = {first["plane"]: first, second["plane"]: second}
        assert by_plane["session"]["type"] == "Snapshot"
        assert str(by_plane["session"].get("client_id") or "").startswith("guest-")
        assert by_plane["document"]["type"] == "Snapshot"
        doc_snap = by_plane["document"]["snapshot"]
        assert doc_snap["project"]["project_path"] == ""
        assert "workspace_dir" not in doc_snap["project"]["meta"]
        assert doc_snap["history"]["groups"] == []
        assert set(doc_snap["history"]) == {
            "cursor",
            "head_id",
            "edit_head_id",
            "can_undo",
            "can_redo",
            "entries",
            "groups",
        }

        # PresenceHeartbeat on connect may fan out a Presence event - drain it.
        SessionSyncService(ws.project).submit_control(
            "SetPlayhead", {"playhead_sec": 4.0}, client_id="host-b"
        )
        applied = None
        for _ in range(10):
            msg = guest_ws.receive_json()
            if (
                msg.get("type") == "Applied"
                and msg.get("plane") == "session"
                and (msg.get("snapshot") or {}).get("playhead_sec") == 4.0
            ):
                applied = msg
                break
        assert applied is not None
        assert applied["snapshot"]["playhead_sec"] == 4.0
        assert str(applied.get("client_id") or "").startswith("guest-")

        DocumentSyncService(ws).submit(
            DocumentCommand(
                type="AddComment",
                payload={
                    "body": "live note",
                    "author": "host",
                    "timeline_start": 1.0,
                },
                client_id="host-c",
                role="viewer",
                client_seq=1,
            ),
            actor=HOST_PERSON,
        )
        doc_evt = None
        for _ in range(10):
            msg = guest_ws.receive_json()
            if msg.get("type") == "Applied" and msg.get("plane") == "document":
                doc_evt = msg
                break
        assert doc_evt is not None
        assert doc_evt["command"] == {"type": "AddComment"}
        assert "project" not in doc_evt["snapshot"]
        delta = doc_evt["snapshot"]["delta"]
        assert delta["audience"] == "guest"
        assert delta["base_token"] == doc_snap["state_token"]
        state = client.get(f"/api/review/{token}/daw/document/state").json()
        assert state["server_seq"] == doc_evt["snapshot"]["server_seq"]
        assert state["state_token"] == doc_evt["snapshot"]["state_token"]
        assert "live note" in [c["body"] for c in state["project"]["comments"]]
        assert "workspace_dir" not in state["project"]["meta"]
        blob = str(doc_evt)
        assert "workspace_dir" not in blob
        assert "/Users/" not in blob


def test_guest_daw_ws_leases_the_cross_process_watcher(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="LeaseWS")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    token = share["token"]
    client = TestClient(create_app())

    events: list[str] = []

    class _FakeLease:
        def release(self) -> None:
            events.append("release")

    def _fake_watch(project_ws):
        events.append("acquire")
        return _FakeLease()

    import podcast_mcp.services.document.cross_process_sync as cross_process_sync_module

    monkeypatch.setattr(cross_process_sync_module, "watch_cross_process_writes", _fake_watch)

    with client.websocket_connect(f"/api/review/{token}/daw/ws") as guest_ws:
        guest_ws.receive_json()
        guest_ws.receive_json()

    assert events.count("acquire") == 1
    assert events[-1] == "release"


def test_guest_daw_ws_rejects_invalid_token(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    client = TestClient(create_app())
    with client.websocket_connect("/api/review/no-such-token/daw/ws") as ws:
        payload = ws.receive()
    assert payload["code"] == 4403
    assert payload["reason"] == "invalid or revoked share token"


def test_guest_daw_ws_requires_view_cap(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="NoViewWS")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "comment"],
    )
    client = TestClient(create_app())
    try:
        with client.websocket_connect(f"/api/review/{share['token']}/daw/ws") as guest_ws:
            guest_ws.receive_json()
            raise AssertionError("expected websocket close without view")
    except Exception:
        pass


def test_guest_daw_ws_host_concurrency_gate(monkeypatch):
    from podcast_mcp.services.remote_mcp.limits import (
        get_host_limiters,
        reset_host_limiters_for_tests,
    )

    monkeypatch.setenv("PODCAST_GUEST_WS_CONCURRENT", "1")
    reset_host_limiters_for_tests()
    lim = get_host_limiters()
    assert lim.guest_ws_concurrent.try_enter("tok").allowed
    assert not lim.guest_ws_concurrent.try_enter("tok").allowed
    lim.guest_ws_concurrent.exit("tok")
    assert lim.guest_ws_concurrent.try_enter("tok").allowed


def test_sanitize_guest_document_event_non_dict_fields():
    from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_document_event

    out = sanitize_guest_document_event({"type": "Applied", "command": "raw", "snapshot": "raw"})
    assert out["command"] == "raw"
    assert out["snapshot"] == "raw"

    out2 = sanitize_guest_document_event(
        {
            "type": "Applied",
            "command": {"type": "X", "extra": 1},
            "snapshot": {"comments": [], "server_seq": 1},
        }
    )
    assert out2["command"] == {"type": "X"}
    assert "history" not in out2["snapshot"]


def test_guest_daw_ws_authz_denied(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="AuthzDeny")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.review_share.authorize_share_token",
        lambda **kwargs: type("D", (), {"allowed": False, "reason": "nope"})(),
    )
    client = TestClient(create_app())
    try:
        with client.websocket_connect(f"/api/review/{share['token']}/daw/ws") as guest_ws:
            guest_ws.receive_json()
            raise AssertionError("expected close")
    except Exception:
        pass


def test_guest_daw_ws_rate_limit_disabled(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    monkeypatch.setenv("PODCAST_RATE_LIMIT", "0")
    from podcast_mcp.services.remote_mcp.limits import reset_host_limiters_for_tests

    reset_host_limiters_for_tests()
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="NoLim")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    client = TestClient(create_app())
    with client.websocket_connect(f"/api/review/{share['token']}/daw/ws") as guest_ws:
        assert guest_ws.receive_json()["plane"] in {"session", "document"}
        assert guest_ws.receive_json()["plane"] in {"session", "document"}


@pytest.mark.usefixtures("raising_stop_tasks")
def test_guest_daw_ws_cleanup_runs_when_stop_tasks_raises(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, removed_session_clients
):
    import contextlib

    from podcast_mcp.services.remote_mcp.limits import (
        get_host_limiters,
        reset_host_limiters_for_tests,
    )

    monkeypatch.setenv("PODCAST_GUEST_WS_CONCURRENT", "1")
    reset_host_limiters_for_tests()
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="StopRaises")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    token = share["token"]
    client = TestClient(create_app())
    with contextlib.suppress(RuntimeError):
        with client.websocket_connect(f"/api/review/{token}/daw/ws?client_id=g1") as guest_ws:
            assert guest_ws.receive_json()["plane"] in {"session", "document"}
            assert guest_ws.receive_json()["plane"] in {"session", "document"}
    assert len(removed_session_clients) == 1
    lim = get_host_limiters()
    assert lim.guest_ws_concurrent.try_enter(token).allowed  # slot was released
    lim.guest_ws_concurrent.exit(token)


def test_guest_daw_ws_concurrency_rejected(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    from podcast_mcp.services.remote_mcp.limits import (
        get_host_limiters,
        reset_host_limiters_for_tests,
    )

    monkeypatch.setenv("PODCAST_GUEST_WS_CONCURRENT", "1")
    reset_host_limiters_for_tests()
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="GateFull")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    token = share["token"]
    assert get_host_limiters().guest_ws_concurrent.try_enter(token).allowed
    client = TestClient(create_app())
    try:
        with client.websocket_connect(f"/api/review/{token}/daw/ws") as guest_ws:
            guest_ws.receive_json()
            raise AssertionError("expected 4429 close")
    except Exception:
        pass
    finally:
        get_host_limiters().guest_ws_concurrent.exit(token)


def test_guest_daw_ws_missing_project(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="Missing")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )

    def _boom(token, cap):
        raise FileNotFoundError("gone")

    monkeypatch.setattr("podcast_mcp.gui.routes.review_share.require_share_cap", _boom)
    client = TestClient(create_app())
    try:
        with client.websocket_connect(f"/api/review/{share['token']}/daw/ws") as guest_ws:
            guest_ws.receive_json()
            raise AssertionError("expected close")
    except Exception:
        pass


def _seed_track_for_proxy(ws):
    from podcast_mcp.models import MediaAsset, Track, TrackRole

    if not any(t.id == "host" for t in ws.project.tracks):
        ws.project.tracks = [
            *list(ws.project.tracks),
            Track(
                id="host",
                label="Host",
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
            ),
        ]
        ws.save()


@pytest.mark.usefixtures("live_review_view")
def test_proxy_manifest_local_fallback(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.load_object_store_config",
        lambda config_path=None: None,
    )
    ws = _seed_premix(minimal_project, sample_wav)
    _seed_track_for_proxy(ws)
    ver = ReviewService(ws).publish(label="ProxyLocal")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    client = TestClient(create_app())
    r = client.get(f"/api/review/{share['token']}/daw/proxy/manifest")
    assert r.status_code == 200
    body = r.json()
    assert "host" in body["tracks"]
    entry = body["tracks"]["host"]
    assert entry["chunk_count"] >= 1
    assert entry["urls"][0].startswith(f"/api/review/{share['token']}/daw/proxy/host/")
    assert "/Users/" not in str(body)
    chunk = client.get(entry["urls"][0])
    assert chunk.status_code == 200
    assert chunk.headers["content-type"].startswith("audio/mpeg")
    # The guest's page keeps the audio in Cache Storage, which it can clear when
    # the link ends; no browser or shared cache may keep it for the link's holder.
    assert chunk.headers["cache-control"] == "private, no-store"


@pytest.mark.usefixtures("live_review_view")
def test_proxy_manifest_binds_second_recording_for_review_link(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import wave

    import numpy as np

    from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole
    from podcast_mcp.models.timeline import SourceRecording
    from podcast_mcp.services.media import proxy_media as pm

    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.load_object_store_config",
        lambda config_path=None: None,
    )
    ws = _seed_premix(minimal_project, sample_wav)
    second = ws.project.workspace_path() / "raw/host_src1.wav"
    with wave.open(str(second), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(48000)
        output.writeframes(np.full(96000, 12000, dtype="<i2").tobytes())
    ws.project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        )
    ]
    ws.project.sources = [
        SourceRecording(id="host_src0", path="raw/host.wav"),
        SourceRecording(id="host_src1", path="raw/host_src1.wav"),
    ]
    ws.project.clips = [
        Clip(
            id="second",
            track_id="host",
            source_id="host_src1",
            source_start=0.5,
            source_end=1.5,
            timeline_start=1,
        )
    ]
    ws.save()

    def encode(_engine, wav, output, start, duration, **_kwargs):
        with wave.open(str(wav), "rb") as handle:
            samples = np.frombuffer(handle.readframes(handle.getnframes()), dtype="<i2")
        output.write_bytes(f"{int(np.abs(samples).max())}".encode())

    monkeypatch.setattr(pm, "_encode_chunk", encode)
    ver = ReviewService(ws).publish(label="TwoRecordings")
    share = ShareService(ws).create(review_version_id=ver["id"], capabilities=["play", "view"])
    client = TestClient(create_app())
    body = client.get(f"/api/review/{share['token']}/daw/proxy/manifest").json()
    binding = body["occurrences"]["second"]
    assert binding["bakesMutes"] is False
    chunk = client.get(body["artifacts"][binding["artifactId"]]["urls"][0])
    assert chunk.status_code == 200
    assert abs(int(chunk.content) - 12000) < 200


def test_proxy_manifest_requires_view(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws = _seed_premix(minimal_project, sample_wav)
    _seed_track_for_proxy(ws)
    ver = ReviewService(ws).publish(label="ProxyNoView")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play"],
    )
    client = TestClient(create_app())
    r = client.get(f"/api/review/{share['token']}/daw/proxy/manifest")
    assert r.status_code == 403


@pytest.mark.usefixtures("live_review_view")
def test_proxy_manifest_presigned(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    from podcast_mcp.util.object_store import ObjectStoreConfig

    cfg = ObjectStoreConfig(
        endpoint_url="https://s3.example.test",
        region="us-test-1",
        bucket="b",
        access_key_id="k",
        secret_access_key="s",
    )

    class _Fake:
        def upload_fileobj(self, source, *a, **k):
            assert source.read(1)
            return None

        def presigned_get_url(self, object_key, *, expires_in):
            return f"https://object-store.example.test/{object_key}?e={expires_in}"

        def delete_object(self, *a, **k):
            return None

    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.load_object_store_config",
        lambda config_path=None: cfg,
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.ObjectStoreClient",
        lambda _cfg: _Fake(),
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.review_media.load_object_store_config",
        lambda config_path=None: cfg,
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.review_media.ObjectStoreClient",
        lambda _cfg: _Fake(),
    )
    ws = _seed_premix(minimal_project, sample_wav)
    _seed_track_for_proxy(ws)
    ver = ReviewService(ws).publish(label="ProxySpaces")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    client = TestClient(create_app())
    r = client.get(f"/api/review/{share['token']}/daw/proxy/manifest")
    assert r.status_code == 200
    urls = r.json()["tracks"]["host"]["urls"]
    assert urls[0].startswith(f"/api/review/{share['token']}/daw/proxy/host/")
    chunk = client.get(urls[0], follow_redirects=False)
    assert chunk.status_code == 302
    assert chunk.headers["location"].startswith("https://object-store.example.test/guest-proxy/")


@pytest.mark.usefixtures("live_review_view")
def test_proxy_chunk_unknown_404(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.load_object_store_config",
        lambda config_path=None: None,
    )
    ws = _seed_premix(minimal_project, sample_wav)
    _seed_track_for_proxy(ws)
    ver = ReviewService(ws).publish(label="Proxy404")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    client = TestClient(create_app())
    r = client.get(f"/api/review/{share['token']}/daw/proxy/nope/abc123/0")
    assert r.status_code == 404


@pytest.mark.usefixtures("live_review_view")
def test_proxy_manifest_lazy_ensure_failure(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.load_object_store_config",
        lambda config_path=None: None,
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.ensure_and_upload_all_proxies",
        lambda _ws: None,
    )
    ws = _seed_premix(minimal_project, sample_wav)
    _seed_track_for_proxy(ws)
    ver = ReviewService(ws).publish(label="ProxyLazyFail")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    from podcast_mcp.util.coded_error import CodedValueError

    monkeypatch.setattr(
        "podcast_mcp.services.media.ensure_proxy_manifest",
        MagicMock(
            side_effect=CodedValueError(
                "Proxy artifact is incomplete or damaged", code="proxy_artifact_damaged"
            )
        ),
    )
    client = TestClient(create_app())
    r = client.get(f"/api/review/{share['token']}/daw/proxy/manifest")
    assert r.status_code == 400
    assert r.headers["X-Sharecut-Error-Code"] == "proxy_artifact_damaged"


def test_share_proxy_manifest_play_denied(monkeypatch, minimal_project, sample_wav, tmp_workspace):
    from podcast_mcp.services.collaboration import share_access, share_playback

    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.load_object_store_config",
        lambda config_path=None: None,
    )
    ws = _seed_premix(minimal_project, sample_wav)
    _seed_track_for_proxy(ws)
    ver = ReviewService(ws).publish(label="ProxyPlayDeny")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )

    real_has = share_access.has_capability

    def _has(caps, cap):
        if cap == share_playback.CAP_PLAY:
            return False
        return real_has(caps, cap)

    patch_share(monkeypatch, "has_capability", _has)
    with pytest.raises(PermissionError, match="play"):
        share_playback.share_proxy_manifest(share["token"])
    with pytest.raises(PermissionError, match="play"):
        share_playback.share_proxy_chunk_path(share["token"], "host", 0)


def test_sanitize_guest_session_event_passes_presence() -> None:
    from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_session_event

    event = {
        "type": "Presence",
        "server_seq": 3,
        "server_time_ns": 1,
        "clients": [
            {
                "client_id": "viewer-a",
                "role": "viewer",
                "label": "Host",
                "meta": {
                    "cursor": {"t_sec": 1.0, "track_id": "host"},
                    "display_name": "Host",
                },
            }
        ],
    }
    out = sanitize_guest_session_event(event)
    assert out["clients"][0]["meta"]["cursor"]["t_sec"] == 1.0
    assert out["type"] == "Presence"


def test_sanitize_guest_session_frozen_strips_host_presence_only() -> None:
    from copy import deepcopy

    from podcast_mcp.services.collaboration.share_sanitize import (
        sanitize_guest_session_event,
        sanitize_guest_session_snapshot,
    )

    raw_snap = {
        "playhead_sec": 12.5,
        "selection": {"kind": "clip", "id": "c1", "track_id": "host"},
        "agent_selection_seq": 7,
        "fields": {
            "playhead_sec": {"value": 12.5, "server_seq": 2},
            "selection": {"value": {"kind": "clip", "id": "c1"}, "server_seq": 3},
            "audition_mode": {"value": "mix", "server_seq": 1},
        },
        "clients": [
            {
                "client_id": "host-1",
                "role": "viewer",
                "playhead_sec": 12.5,
                "meta": {
                    "display_name": "Host",
                    "selection": {"kind": "clip", "id": "c1"},
                    "transport": {"playing": True, "playhead_sec": 12.5, "rate": 1.0},
                    "cursor": {"t_sec": 3.0},
                },
            },
            {
                "client_id": "guest-abc-1",
                "role": "viewer",
                "playhead_sec": 4.25,
                "meta": {
                    "display_name": "Guest",
                    "selection": {"kind": "comment", "id": "cm1"},
                    "transport": {"playing": False, "playhead_sec": 4.25, "rate": 1.0},
                },
            },
        ],
    }
    snap_before = deepcopy(raw_snap)
    frozen_snap = sanitize_guest_session_snapshot(raw_snap, frozen=True)
    assert raw_snap == snap_before
    assert frozen_snap["playhead_sec"] is None
    assert frozen_snap["selection"] is None
    assert frozen_snap["agent_selection_seq"] == 0
    assert list(frozen_snap["fields"].keys()) == ["audition_mode"]
    host_row, guest_row = frozen_snap["clients"]
    assert host_row["playhead_sec"] is None
    assert host_row["meta"]["display_name"] == "Host"
    assert host_row["meta"]["cursor"] == {"t_sec": 3.0}
    assert "selection" not in host_row["meta"]
    assert "transport" not in host_row["meta"]
    assert guest_row["playhead_sec"] == 4.25
    assert guest_row["meta"]["selection"] == {"kind": "comment", "id": "cm1"}

    delta_event = {
        "type": "PresenceDelta",
        "author_client_id": "host-1",
        "changes": {
            "last_seen_ns": 999,
            "playhead_sec": 20.0,
            "meta": {
                "display_name": "Host",
                "selection": {"kind": "clip", "id": "c2"},
                "transport": {"playing": True, "playhead_sec": 20.0, "rate": 1.0},
            },
        },
        "roster_version": 5,
    }
    clean_delta = sanitize_guest_session_event(delta_event, frozen=True)
    assert "playhead_sec" not in clean_delta["changes"]
    assert clean_delta["changes"]["meta"] == {"display_name": "Host"}

    guest_delta = {
        "type": "PresenceDelta",
        "author_client_id": "guest-abc-1",
        "changes": {"last_seen_ns": 1000, "playhead_sec": 8.0},
        "roster_version": 5,
    }
    assert sanitize_guest_session_event(guest_delta, frozen=True)["changes"]["playhead_sec"] == 8.0


def test_guest_restricted_origin_helper(monkeypatch) -> None:
    from podcast_mcp.gui.routes.review_share import guest_restricted_origin_allowed

    monkeypatch.setattr(
        "podcast_mcp.services.collaboration.share_public_origin",
        lambda request_base=None: "https://share.example",
    )
    assert guest_restricted_origin_allowed(None) is True
    assert guest_restricted_origin_allowed("http://127.0.0.1:8765") is True
    assert guest_restricted_origin_allowed("https://share.example") is True
    assert guest_restricted_origin_allowed("https://evil.example") is False


def _await_fanout_cursor(peer, *, t_sec, suffix=None, max_frames=50):
    """Block on a peer guest socket until a fan-out frame carries ``cursor.t_sec``.

    The peer only sees a client's presence after the server has committed it, and a socket
    never receives its own cursor delta, so this is the commit barrier for a sender's frame.
    """
    for _ in range(max_frames):
        frame = peer.receive_json()
        if frame.get("type") == "PresenceDelta":
            rows = [
                (
                    str(frame.get("author_client_id") or ""),
                    ((frame.get("changes") or {}).get("meta") or {}).get("cursor") or {},
                )
            ]
        elif frame.get("type") == "Presence":
            rows = [
                (str(c.get("client_id") or ""), (c.get("meta") or {}).get("cursor") or {})
                for c in frame.get("clients") or []
            ]
        else:
            continue
        if any(
            (suffix is None or who.endswith(suffix)) and cursor.get("t_sec") == t_sec
            for who, cursor in rows
        ):
            return
    raise AssertionError(f"no fan-out carried cursor t_sec={t_sec}")


def test_guest_daw_ws_presence_inbound(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="GuestPresence")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    token = share["token"]
    client = TestClient(create_app())
    from podcast_mcp.services.session_sync.service import SessionSyncService

    url = f"/api/review/{token}/daw/ws?client_id=tab-one&name=Alice"
    peer_url = f"/api/review/{token}/daw/ws?client_id=tab-peer&name=Peer"
    with client.websocket_connect(url) as sock, client.websocket_connect(peer_url) as peer:
        sock.receive_json()
        sock.receive_json()
        peer.receive_json()
        peer.receive_json()
        sock.send_json(
            {
                "type": "Presence",
                "client_seq": 2,
                "playhead_sec": 1.5,
                "meta": {"cursor": {"t_sec": 1.5, "track_id": "host"}},
            }
        )
        _await_fanout_cursor(peer, t_sec=1.5, suffix="-tab-one")
        clients = SessionSyncService(ws.project).snapshot()["clients"]
        alice = next((c for c in clients if str(c["client_id"]).endswith("-tab-one")), None)
        assert alice is not None
        assert alice["client_id"].startswith("guest-")
        assert (alice.get("meta") or {}).get("cursor", {}).get("t_sec") == 1.5
        sock.send_json(
            {
                "type": "Command",
                "command_type": "SetPlayhead",
                "payload": {"playhead_sec": 99.0},
                "client_seq": 3,
            }
        )
        assert SessionSyncService(ws.project).snapshot()["playhead_sec"] != 99.0


def test_guest_daw_ws_reserved_name(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="GuestName")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    token = share["token"]
    client = TestClient(create_app())
    with client.websocket_connect(f"/api/review/{token}/daw/ws?name=Host") as guest_ws:
        first = guest_ws.receive_json()
        second = guest_ws.receive_json()
        snap = first["snapshot"] if first["type"] == "Snapshot" else second["snapshot"]
        if "clients" not in snap:
            snap = (first if first.get("plane") == "session" else second)["snapshot"]
        labels = [c.get("label") for c in snap.get("clients") or []]
        assert any(lbl and "guest" in lbl.lower() for lbl in labels)


def test_guest_daw_ws_malformed_and_oversize(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="GuestBad")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    token = share["token"]
    client = TestClient(create_app())

    def _until_close(sock) -> bool:
        try:
            for _ in range(40):
                sock.receive_json()
        except Exception:
            return True
        return False

    with client.websocket_connect(f"/api/review/{token}/daw/ws") as guest_ws:
        guest_ws.receive_json()
        guest_ws.receive_json()
        guest_ws.send_text("x" * 5000)
        for _ in range(20):
            guest_ws.send_text("not-json")
        assert _until_close(guest_ws)


def test_guest_daw_ws_revocation_recheck(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.guest_ws_common.GUEST_SHARE_RECHECK_ON_FRAME_S",
        0.0,
    )
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="GuestRevoke")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    token = share["token"]
    client = TestClient(create_app())
    with client.websocket_connect(f"/api/review/{token}/daw/ws") as guest_ws:
        guest_ws.receive_json()
        guest_ws.receive_json()
        ShareService(ws).revoke(token)
        guest_ws.send_json({"type": "Presence", "client_seq": 2})
        closed = False
        try:
            for _ in range(40):
                guest_ws.receive_json()
        except Exception:
            closed = True
        assert closed


def test_guest_daw_ws_revocation_recheck_idle(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.guest_ws_common.GUEST_SHARE_RECHECK_S",
        0.05,
    )
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="GuestIdleRevoke")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    token = share["token"]
    client = TestClient(create_app())
    with client.websocket_connect(f"/api/review/{token}/daw/ws") as guest_ws:
        guest_ws.receive_json()
        guest_ws.receive_json()
        ShareService(ws).revoke(token)
        closed = False
        try:
            for _ in range(40):
                guest_ws.receive_json()
        except Exception:
            closed = True
        assert closed


def test_guest_daw_ws_drops_invalid_playhead(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.services.remote_mcp.limits import reset_host_limiters_for_tests

    monkeypatch.setenv("PODCAST_RATE_LIMIT", "0")
    reset_host_limiters_for_tests()
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="GuestPlayhead")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    token = share["token"]
    client = TestClient(create_app())
    peer_url = f"/api/review/{token}/daw/ws?client_id=tab-peer&name=Peer"
    with (
        client.websocket_connect(f"/api/review/{token}/daw/ws") as guest_ws,
        client.websocket_connect(peer_url) as peer,
    ):
        guest_ws.receive_json()
        guest_ws.receive_json()
        peer.receive_json()
        peer.receive_json()
        guest_ws.send_json({"type": "Presence", "client_seq": 2, "playhead_sec": 1.5})
        guest_ws.send_text('{"type":"Presence","client_seq":3,"playhead_sec":NaN}')
        guest_ws.send_json({"type": "Presence", "client_seq": 4, "playhead_sec": -9})
        guest_ws.send_json(
            {
                "type": "Presence",
                "client_seq": 5,
                "playhead_sec": -1,
                "meta": {"cursor": {"t_sec": 7.25}},
            }
        )
        _await_fanout_cursor(peer, t_sec=7.25)
        mine = None
        with client.websocket_connect(f"/api/review/{token}/daw/ws") as obs:
            snaps = [obs.receive_json(), obs.receive_json()]
        for frame in snaps:
            for c in (frame.get("snapshot") or {}).get("clients") or []:
                if c.get("client_id", "").startswith("guest-") and (c.get("meta") or {}).get(
                    "cursor"
                ):
                    mine = c
        assert mine is not None
        assert mine["playhead_sec"] == 1.5


def test_handle_guest_presence_frame_invalid_playhead_not_malformed(minimal_project) -> None:
    from podcast_mcp.gui.routes.review_share import _handle_guest_presence_frame
    from podcast_mcp.services.session_sync.service import SessionSyncService

    svc = SessionSyncService(load_project(minimal_project))
    result = _handle_guest_presence_frame(
        '{"type":"Presence","client_seq":3,"playhead_sec":NaN}',
        session_svc=svc,
        seat=GuestSeat("guest-abcd-tab", "A", {"kind": "guest"}),
        seq=3,
        token="abcd1234token",
        share_id="a1b2c3d4e5f6",
        websocket=MagicMock(),
        malformed=0,
    )
    assert (result.seq, result.malformed, result.close_reason) == (4, 0, None)
    assert result.reply is None
    client = next(c for c in svc.snapshot()["clients"] if c["client_id"] == "guest-abcd-tab")
    assert client["playhead_sec"] is None


def test_handle_guest_presence_frame_rejects(minimal_project, monkeypatch) -> None:
    from podcast_mcp.gui.routes.review_share import _handle_guest_presence_frame
    from podcast_mcp.services.session_sync.service import SessionSyncService

    class _Dec:
        def __init__(self, allowed: bool) -> None:
            self.allowed = allowed

    class _Bucket:
        def __init__(self, allowed: bool) -> None:
            self._allowed = allowed

        def allow(self, _key: str) -> _Dec:
            return _Dec(self._allowed)

    class _Lim:
        def __init__(self, *, conn: bool, token: bool) -> None:
            self.guest_ws_presence = _Bucket(conn)
            self.guest_ws_presence_token = _Bucket(token)

    svc = SessionSyncService(load_project(minimal_project))
    ws = MagicMock()
    kwargs = {
        "session_svc": svc,
        "seat": GuestSeat("guest-abcd-tab", "A", {"kind": "guest"}),
        "seq": 2,
        "token": "abcd1234token",
        "share_id": "a1b2c3d4e5f6",
        "websocket": ws,
    }

    def _handle(text: str, *, malformed: int):
        return _handle_guest_presence_frame(text, malformed=malformed, **kwargs)

    mal = _handle("x" * 5000, malformed=0).malformed
    assert mal == 1
    mal = _handle("not-json", malformed=mal).malformed
    assert mal == 2
    mal = _handle('{"type":"Command"}', malformed=mal).malformed
    assert mal == 3
    mal = _handle('{"type":"Presence","client_seq":"nope"}', malformed=mal).malformed
    assert mal == 4
    reason = _handle('{"type":"Presence"}', malformed=21).close_reason
    assert reason == "too many malformed frames"
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.review_share.host_rate_limit_enabled",
        lambda: True,
    )
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.review_share.get_host_limiters",
        lambda: _Lim(conn=False, token=True),
    )
    result = _handle('{"type":"Presence"}', malformed=0)
    assert (result.seq, result.malformed, result.close_reason) == (2, 0, None)
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.review_share.get_host_limiters",
        lambda: _Lim(conn=True, token=False),
    )
    result = _handle('{"type":"Presence"}', malformed=0)
    assert (result.seq, result.malformed, result.close_reason) == (2, 0, None)


@pytest.mark.parametrize(
    ("rejection", "frame", "limited"),
    [
        ("size", "x" * 5000, None),
        ("malformed", "{not json", None),
        ("type", '{"type":"Nope"}', None),
        ("validation", '{"type":"Presence","client_seq":"x"}', None),
        ("rate", '{"type":"Presence"}', "guest_ws_presence"),
        ("token-rate", '{"type":"Presence"}', "guest_ws_presence_token"),
    ],
)
def test_presence_rejection_logs_name_the_share_and_not_its_token(
    minimal_project, caplog, monkeypatch, rejection, frame, limited
) -> None:
    import logging
    from types import SimpleNamespace

    from podcast_mcp.gui.routes.review_share import _handle_guest_presence_frame
    from podcast_mcp.services.session_sync.service import SessionSyncService

    caplog.set_level(logging.INFO, logger="podcast_mcp.gui.routes.review_share")
    svc = SessionSyncService(load_project(minimal_project))
    allow = SimpleNamespace(allow=lambda _key: SimpleNamespace(allowed=True))
    deny = SimpleNamespace(allow=lambda _key: SimpleNamespace(allowed=False))
    monkeypatch.setattr(review_share, "host_rate_limit_enabled", lambda: limited is not None)
    monkeypatch.setattr(
        review_share,
        "get_host_limiters",
        lambda: SimpleNamespace(
            guest_ws_presence=deny if limited == "guest_ws_presence" else allow,
            guest_ws_presence_token=deny if limited == "guest_ws_presence_token" else allow,
        ),
    )

    _handle_guest_presence_frame(
        frame,
        session_svc=svc,
        seat=GuestSeat("guest-tab", "A", {"kind": "guest"}),
        seq=1,
        token="velvet-quokka-umbra",
        share_id="a1b2c3d4e5f6",
        websocket=MagicMock(),
        malformed=0,
    )

    assert f"guest presence rejected {rejection} share=a1b2c3d4e5f6" in caplog.text
    assert "velvet" not in caplog.text


@pytest.mark.parametrize(
    ("plane", "pump"),
    [("session", "session"), ("document", "document")],
)
def test_a_failed_guest_pump_names_the_share_and_not_its_token(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, caplog, plane, pump
) -> None:
    from starlette.websockets import WebSocketDisconnect

    from podcast_mcp.services.document_sync.service import document_hub_key
    from podcast_mcp.services.session_sync.hub import get_hub

    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="PumpFail")
    share = ShareService(ws).create(review_version_id=ver["id"], capabilities=["play", "view"])
    token = share["token"]
    key = str(ws.project.workspace_path()) if plane == "session" else document_hub_key(ws.project)
    client = TestClient(create_app())

    with caplog.at_level("ERROR", logger="podcast_mcp.gui.routes.review_share"):
        with client.websocket_connect(f"/api/review/{token}/daw/ws") as guest_ws:
            guest_ws.receive_json()
            guest_ws.receive_json()
            get_hub().publish(key, {"type": "Applied", "plane": plane, "bad": object()})
            with pytest.raises(WebSocketDisconnect):
                for _ in range(20):
                    guest_ws.receive_json()

    lines = [
        r.getMessage() for r in caplog.records if f"guest {pump} pump failed" in r.getMessage()
    ]
    assert lines
    assert all("share=" in line and token not in line for line in lines)
    assert token not in caplog.text


def test_a_failed_progress_pump_names_the_share_and_not_its_token(caplog) -> None:
    import asyncio

    from podcast_mcp.gui.routes.review_share import _pump_guest_progress

    class Guard:
        async def send_json(self, _event: dict) -> None:
            raise RuntimeError("socket gone")

        async def close(self, _code: int, _reason: str) -> None:
            return None

    events: asyncio.Queue = asyncio.Queue()
    events.put_nowait({"type": "progress"})

    with pytest.raises(RuntimeError):
        asyncio.run(_pump_guest_progress("a1b2c3d4e5f6", Guard(), events))

    assert "guest progress pump failed share=a1b2c3d4e5f6" in caplog.text


def test_handle_guest_presence_frame_rejects_viewer_state(minimal_project) -> None:
    from podcast_mcp.gui.routes.review_share import _handle_guest_presence_frame
    from podcast_mcp.services.session_sync.service import SessionSyncService

    svc = SessionSyncService(load_project(minimal_project))
    result = _handle_guest_presence_frame(
        '{"type":"ViewerState","snapshot":{"selection":{"kind":"track","track_id":"host"}}}',
        session_svc=svc,
        seat=GuestSeat("guest-abcd-tab", "A", {"kind": "guest"}),
        seq=2,
        token="abcd1234token",
        share_id="a1b2c3d4e5f6",
        websocket=MagicMock(),
        malformed=0,
    )
    assert (result.seq, result.malformed, result.close_reason) == (2, 1, None)
    assert svc.state_or_none() is None


def test_handle_guest_presence_frame_roster_request(minimal_project) -> None:
    from podcast_mcp.gui.routes.review_share import _handle_guest_presence_frame
    from podcast_mcp.services.session_sync.service import SessionSyncService

    svc = SessionSyncService(load_project(minimal_project))
    kwargs = {
        "session_svc": svc,
        "seat": GuestSeat("guest-abcd-tab", "A", {"kind": "guest"}),
        "seq": 2,
        "token": "abcd1234token",
        "share_id": "a1b2c3d4e5f6",
        "websocket": MagicMock(),
        "malformed": 0,
    }
    result = _handle_guest_presence_frame('{"type":"RosterRequest"}', **kwargs)
    assert result.close_reason is None
    assert result.reply is not None
    assert result.reply["type"] == "Presence"
    assert result.reply["plane"] == "session"
    assert result.reply["client_id"] == "guest-abcd-tab"

    # Throttled: a second RosterRequest within one second gets no reply.
    again = _handle_guest_presence_frame('{"type":"RosterRequest"}', **kwargs)
    assert again.reply is None

    # A reconnect (new socket, same assigned guest client id) does not reset the budget.
    reconnect = _handle_guest_presence_frame(
        '{"type":"RosterRequest"}', **{**kwargs, "websocket": MagicMock()}
    )
    assert reconnect.reply is None
    # A different guest client gets its own budget.
    other = _handle_guest_presence_frame(
        '{"type":"RosterRequest"}',
        **{**kwargs, "seat": GuestSeat("guest-abcd-tab2", "A", {"kind": "guest"})},
    )
    assert other.reply is not None


def test_share_review_audio_rejects_escaped_media_paths(minimal_project, sample_wav, tmp_workspace):
    from podcast_mcp.services.collaboration.review_versions import get_version, version_mp3_path
    from podcast_mcp.services.document import PlayService

    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="Escape")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    token = share["token"]

    # Host and guest review streams retain byte ranges on the pinned source.
    mp3 = version_mp3_path(load_project(minimal_project), ver["id"])
    assert mp3 is not None
    ranged = TestClient(create_app()).get(
        f"/api/review/{token}/daw/audio?kind=review",
        headers={"Range": "bytes=0-3"},
    )
    assert ranged.status_code == 206
    assert ranged.content == mp3.read_bytes()[:4]
    host_ranged = TestClient(create_app()).get(
        "/api/audio",
        params={"path": str(minimal_project), "kind": f"review:{ver['id']}"},
        headers={"Range": "bytes=0-3"},
    )
    assert host_ranged.status_code == 206
    assert host_ranged.content == sample_wav.read_bytes()[:4]

    outside = tmp_workspace.parent / "outside.wav"
    outside.write_bytes(sample_wav.read_bytes())

    p = load_project(minimal_project)
    get_version(p, ver["id"]).audio_relpath = "../outside.wav"
    get_version(p, ver["id"]).mp3_relpath = "../outside.wav"
    save_project(p, minimal_project)

    client = TestClient(create_app())
    audio = client.get(f"/api/review/{token}/audio")
    assert audio.status_code == 400
    assert audio.headers["x-sharecut-error-code"] == "review_media_outside_workspace"
    assert str(outside) not in audio.text

    daw_audio = client.get(f"/api/review/{token}/daw/audio?kind=review")
    assert daw_audio.status_code == 400

    host_kind = client.get(
        "/api/audio",
        params={"path": str(minimal_project), "kind": f"review:{ver['id']}"},
    )
    assert host_kind.status_code == 400
    assert "audio_relpath must stay under artifacts/review/" in host_kind.json()["detail"]
    assert str(outside) not in host_kind.text

    host_alias = client.get(
        "/api/audio",
        params={"path": str(minimal_project), "review_version_id": ver["id"]},
    )
    assert host_alias.status_code == 400
    assert str(outside) not in host_alias.text

    reopened = ProjectWorkspace.open(minimal_project)
    with pytest.raises(ValueError):
        PlayService(reopened).resolve_transport_path(f"review:{ver['id']}")


def _waveform_share(minimal_project, sample_wav, capabilities, *, follow_latest=False):
    from podcast_mcp.engines.play_audit import write_stem_hash
    from podcast_mcp.engines.waveform_pyramid import wait_pyramid_jobs
    from podcast_mcp.models import MediaAsset, Track

    proj = load_project(minimal_project)
    proj.timeline.tracks = [Track(id="host", label="Host", media=MediaAsset(path="raw/host.wav"))]
    save_project(proj, minimal_project)
    # A current stem, mixed into the premix after it, so publish sees a fresh mix.
    (proj.artifacts_dir() / "tracks").mkdir(parents=True, exist_ok=True)
    (proj.artifacts_dir() / "tracks" / "host.wav").write_bytes(sample_wav.read_bytes())
    write_stem_hash(proj, "host", clear_invalidations=False, defaults=load_defaults())
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="Waveform")
    share = ShareService(ws).create(
        review_version_id=ver["id"], capabilities=capabilities, follow_latest=follow_latest
    )
    client = TestClient(create_app())
    client.get(f"/api/review/{share['token']}/daw/waveform/status")
    wait_pyramid_jobs()
    return client, share["token"]


def test_guest_waveform_status_and_tiles(minimal_project, sample_wav, monkeypatch):
    import podcast_mcp.engines.waveform_media as wm

    monkeypatch.setattr(wm, "stem_is_fresh", lambda *_a, **_kw: True)
    client, token = _waveform_share(minimal_project, sample_wav, ["play", "view"])
    status = client.get(f"/api/review/{token}/daw/waveform/status")
    assert status.status_code == 200
    assert status.headers["cache-control"] == "no-store"
    media = status.json()["media"]
    assert set(media) == {"track:host"}  # raw only, even with a fresh stem
    key = media["track:host"]["key"]
    assert media["track:host"]["status"] == "ready"
    assert str(minimal_project.parent) not in status.text

    tiles = client.get(
        f"/api/review/{token}/daw/waveform/tiles/{key}",
        params={"ref": "track:host", "level": 0, "start": 0},
    )
    assert tiles.status_code == 200
    assert tiles.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert "etag" not in tiles.headers
    assert len(tiles.content) % 6 == 0 and tiles.content

    foreign = client.get(
        f"/api/review/{token}/daw/waveform/tiles/{'0' * 20}",
        params={"ref": "track:host", "level": 0, "start": 0},
    )
    assert foreign.status_code == 404
    assert foreign.headers["cache-control"] == "no-store"
    stem = client.get(
        f"/api/review/{token}/daw/waveform/tiles/{key}",
        params={"ref": "stem:host", "level": 0, "start": 0},
    )
    assert stem.status_code == 400
    unknown = client.get(
        f"/api/review/{token}/daw/waveform/tiles/{key}",
        params={"ref": "track:nope", "level": 0, "start": 0},
    )
    assert unknown.status_code == 404
    bad_count = client.get(
        f"/api/review/{token}/daw/waveform/tiles/{key}",
        params={"ref": "track:host", "level": 0, "start": 0, "count": 99},
    )
    assert bad_count.status_code == 400
    # There is never a guest PCM route.
    pcm = client.get(
        f"/api/review/{token}/daw/waveform/pcm/{key}", params={"ref": "track:host", "block": 0}
    )
    assert pcm.status_code in {404, 405}


def test_guest_waveform_warm_tiles_do_not_parse_project(minimal_project, sample_wav):
    import podcast_mcp.services.app.workspace as workspace
    import podcast_mcp.services.media.waveform as waveform
    from podcast_mcp.services.collaboration import share_playback
    from podcast_mcp.services.collaboration.review_versions import review_artifacts_dir

    client, token = _waveform_share(minimal_project, sample_wav, ["play", "view"])
    key = client.get(f"/api/review/{token}/daw/waveform/status").json()["media"]["track:host"][
        "key"
    ]
    url = f"/api/review/{token}/daw/waveform/tiles/{key}"
    params = {"ref": "track:host", "level": 0, "start": 0}
    expected = client.get(url, params=params)
    assert expected.status_code == 200 and expected.content
    assert expected.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert len(expected.content) == 9000
    minimum, maximum, rms = struct.unpack_from("<hhh", expected.content)
    assert -4096 <= minimum < 0 < maximum <= 4096
    assert 1000 < rms < 4096

    project = load_project(minimal_project)
    version = project.review.versions[0]
    sidecar = review_artifacts_dir(project) / version.id / "timeline.json"
    with (
        patch.object(workspace, "open_project", wraps=workspace.open_project) as workspace_load,
        patch.object(waveform, "open_project", wraps=waveform.open_project) as media_load,
        patch.object(
            share_playback, "open_project", wraps=share_playback.open_project
        ) as review_load,
    ):
        for _ in range(20):
            tile = client.get(url, params=params)
            assert tile.status_code == 200
            assert tile.content == expected.content
        sidecar.unlink()
        unavailable = client.get(url, params=params)
        assert unavailable.status_code == 409
        assert unavailable.headers["x-sharecut-error-code"] == "frozen_review_view_unavailable"
        assert unavailable.headers["cache-control"] == "no-store"
        assert workspace_load.call_count == 0
        assert media_load.call_count == 0
        assert review_load.call_count == 0


def test_guest_waveform_live_sidecar_access_and_registry_capability(minimal_project, sample_wav):
    from podcast_mcp.services.collaboration.review_shares import (
        resolve_share,
        shares_path_for_workspace,
    )
    from podcast_mcp.services.collaboration.share_registry import get_share_registry

    client, token = _waveform_share(minimal_project, sample_wav, ["play", "view"])
    key = client.get(f"/api/review/{token}/daw/waveform/status").json()["media"]["track:host"][
        "key"
    ]
    url = f"/api/review/{token}/daw/waveform/tiles/{key}"
    params = {"ref": "track:host", "level": 0, "start": 0}
    assert client.get(url, params=params).status_code == 200

    share_id = resolve_share(token)["id"]
    path = shares_path_for_workspace(minimal_project.parent)
    rows = json.loads(path.read_text(encoding="utf-8"))
    next(row for row in rows if row["id"] == share_id)["require_sign_in"] = True
    path.write_text(json.dumps(rows), encoding="utf-8")
    sign_in = client.get(url, params=params)
    assert sign_in.status_code == 401

    row = next(row for row in rows if row["id"] == share_id)
    row["require_sign_in"] = False
    path.write_text(json.dumps(rows), encoding="utf-8")
    get_share_registry().upsert_active_metadata({**resolve_share(token), "capabilities": ["play"]})
    denied = client.get(url, params=params)
    assert denied.status_code == 403
    assert denied.headers["cache-control"] == "no-store"


def test_guest_waveform_symlinked_project_uses_target_sidecar(
    minimal_project, sample_wav, tmp_path
):
    import podcast_mcp.services.app.workspace as workspace
    from podcast_mcp.services.collaboration import share_playback
    from podcast_mcp.services.collaboration.review_shares import (
        resolve_share,
        shares_path_for_workspace,
    )
    from podcast_mcp.services.collaboration.share_registry import get_share_registry

    client, token = _waveform_share(minimal_project, sample_wav, ["play", "view"])
    key = client.get(f"/api/review/{token}/daw/waveform/status").json()["media"]["track:host"][
        "key"
    ]
    url = f"/api/review/{token}/daw/waveform/tiles/{key}"
    params = {"ref": "track:host", "level": 0, "start": 0}
    assert client.get(url, params=params).status_code == 200

    target_sidecar = shares_path_for_workspace(minimal_project.parent)
    rows = json.loads(target_sidecar.read_text(encoding="utf-8"))
    share_id = resolve_share(token)["id"]
    target_row = next(row for row in rows if row["id"] == share_id)
    target_row["require_sign_in"] = True
    target_row["last_used_at"] = "2000-01-01T00:00:00+00:00"
    target_sidecar.write_text(json.dumps(rows), encoding="utf-8")
    alias = tmp_path / "alias"
    alias.mkdir()
    (alias / "episode.sharecut").symlink_to(minimal_project)
    get_share_registry()._conn.execute(
        "UPDATE active_shares SET project_workspace = ? WHERE token = ?",
        (str(alias), token),
    )
    aged = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    get_share_registry()._conn.execute(
        "UPDATE active_shares SET last_used_at = ? WHERE token = ?",
        (aged, token),
    )

    with (
        patch.object(workspace, "open_project", wraps=workspace.open_project) as workspace_load,
        patch.object(
            share_playback, "open_project", wraps=share_playback.open_project
        ) as review_load,
    ):
        denied = client.get(url, params=params)
    assert denied.status_code == 401
    assert workspace_load.call_count == 0
    assert review_load.call_count == 0
    refreshed = json.loads(target_sidecar.read_text(encoding="utf-8"))
    assert (
        next(row for row in refreshed if row["id"] == target_row["id"])["last_used_at"]
        != target_row["last_used_at"]
    )
    assert not shares_path_for_workspace(alias).exists()


def test_review_version_cache_retries_racing_load(minimal_project, sample_wav, monkeypatch):
    from podcast_mcp.services.collaboration import share_playback

    ws = _seed_premix(minimal_project, sample_wav)
    version = ReviewService(ws).publish(label="Race")
    share_playback._review_versions_at_revision.cache_clear()
    real_open = share_playback.open_project
    calls = 0

    def changed_once(path):
        nonlocal calls
        loaded = real_open(path)
        calls += 1
        if calls == 1:
            project = load_project(path)
            project.review.versions = []
            save_project(project, path)
        return loaded

    monkeypatch.setattr(share_playback, "open_project", changed_once)
    assert share_playback._current_review_versions(minimal_project).ids == frozenset()
    assert version["id"] not in share_playback._current_review_versions(minimal_project).ids
    assert calls == 2
    assert share_playback._review_versions_at_revision.cache_info().currsize == 1


def test_review_version_cache_stops_after_two_races(minimal_project, monkeypatch):
    from podcast_mcp.services.collaboration import share_playback
    from podcast_mcp.util.project_state import ProjectBusyError

    share_playback._review_versions_at_revision.cache_clear()
    real_open = share_playback.open_project
    calls = 0

    def changing(path):
        nonlocal calls
        loaded = real_open(path)
        calls += 1
        project = load_project(path)
        project.meta.name = f"Changed {calls}"
        save_project(project, path)
        return loaded

    monkeypatch.setattr(share_playback, "open_project", changing)
    with pytest.raises(ProjectBusyError):
        share_playback._current_review_versions(minimal_project)
    assert calls == 2
    assert share_playback._review_versions_at_revision.cache_info().currsize == 0


def test_review_version_cache_is_bounded(minimal_project, tmp_path, monkeypatch):
    from podcast_mcp.services.collaboration import share_playback

    share_playback._review_versions_at_revision.cache_clear()
    real_open = share_playback.open_project
    loaded_paths = []

    def counted(path):
        loaded_paths.append(path)
        return real_open(path)

    monkeypatch.setattr(share_playback, "open_project", counted)
    first = tmp_path / "project-0.json"
    for index in range(17):
        path = tmp_path / f"project-{index}.json"
        path.write_bytes(minimal_project.read_bytes())
        assert share_playback._current_review_versions(path).ids == frozenset()
    assert share_playback._review_versions_at_revision.cache_info().currsize == 16
    assert share_playback._current_review_versions(first).ids == frozenset()
    assert loaded_paths.count(first) == 2


def test_guest_waveform_vanished_tile_returns_404_then_status_rebuilds(minimal_project, sample_wav):
    from podcast_mcp.engines.waveform_pyramid import pyramid_path, wait_pyramid_jobs

    client, token = _waveform_share(minimal_project, sample_wav, ["play", "view"])
    base = f"/api/review/{token}/daw/waveform"
    key = client.get(f"{base}/status").json()["media"]["track:host"]["key"]
    out = pyramid_path(minimal_project.parent / "artifacts" / "peaks", "track-host", key)
    out.unlink()

    missing = client.get(
        f"{base}/tiles/{key}", params={"ref": "track:host", "level": 0, "start": 0}
    )
    assert missing.status_code == 404
    assert missing.headers["cache-control"] == "no-store"
    assert client.get(f"{base}/status").json()["media"]["track:host"] == {"status": "generating"}
    wait_pyramid_jobs()
    assert client.get(f"{base}/status").json()["media"]["track:host"]["status"] == "ready"


def test_guest_waveform_requires_view(minimal_project, sample_wav):
    client, token = _waveform_share(minimal_project, sample_wav, ["play", "comment"])
    status = client.get(f"/api/review/{token}/daw/waveform/status")
    assert status.status_code == 403
    assert status.headers["cache-control"] == "no-store"
    tiles = client.get(
        f"/api/review/{token}/daw/waveform/tiles/{'0' * 20}",
        params={"ref": "track:host", "level": 0, "start": 0},
    )
    assert tiles.status_code == 403
    bad_token = client.get("/api/review/not-a-token/daw/waveform/status")
    assert bad_token.status_code in {401, 403, 404}
    assert bad_token.headers["cache-control"] == "no-store"


def test_guest_waveform_tiles_hold_an_audio_slot(minimal_project, sample_wav, monkeypatch):
    from podcast_mcp.services.remote_mcp import limits

    client, token = _waveform_share(minimal_project, sample_wav, ["play", "view"])
    key = client.get(f"/api/review/{token}/daw/waveform/status").json()["media"]["track:host"][
        "key"
    ]
    monkeypatch.setenv("PODCAST_RATE_LIMIT", "1")
    lim = limits.get_host_limiters()
    params = {"ref": "track:host", "level": 0, "start": 0}
    url = f"/api/review/{token}/daw/waveform/tiles/{key}"
    denied = limits.RateLimitDecision(allowed=False, bucket="host_audio", retry_after_sec=1.0)
    monkeypatch.setattr(lim.audio_concurrent, "try_enter", lambda _t: denied)
    busy = client.get(url, params=params)
    assert busy.status_code == 429
    assert busy.headers["cache-control"] == "no-store"
    exits: list[str] = []
    allowed = limits.RateLimitDecision(allowed=True, bucket="host_audio")
    monkeypatch.setattr(lim.audio_concurrent, "try_enter", lambda _t: allowed)
    monkeypatch.setattr(lim.audio_concurrent, "exit", exits.append)
    assert client.get(url, params=params).status_code == 200
    assert exits == [token]  # released after the response
    exits.clear()
    missing = client.get(f"/api/review/{token}/daw/waveform/tiles/{'0' * 20}", params=params)
    assert missing.status_code == 404
    assert exits == [token]  # a failure releases exactly once


def test_guest_waveform_tiles_take_the_slot_before_work(minimal_project, sample_wav, monkeypatch):
    from podcast_mcp.services.remote_mcp import limits

    client, token = _waveform_share(minimal_project, sample_wav, ["play", "view"])
    key = client.get(f"/api/review/{token}/daw/waveform/status").json()["media"]["track:host"][
        "key"
    ]
    monkeypatch.setenv("PODCAST_RATE_LIMIT", "1")
    lim = limits.get_host_limiters()
    order: list[str] = []
    allowed = limits.RateLimitDecision(allowed=True, bucket="host_audio")
    monkeypatch.setattr(
        lim.audio_concurrent, "try_enter", lambda _t: (order.append("slot"), allowed)[1]
    )
    monkeypatch.setattr(lim.audio_concurrent, "exit", lambda _t: order.append("exit"))

    def work(*_a, **_k):
        order.append("work")
        return b"\0" * 6

    monkeypatch.setattr("podcast_mcp.gui.routes.review_share.share_daw_waveform_tiles", work)
    res = client.get(
        f"/api/review/{token}/daw/waveform/tiles/{key}",
        params={"ref": "track:host", "level": 0, "start": 0},
    )
    assert res.status_code == 200
    assert order == ["slot", "work", "exit"]


def test_guest_audio_file_route_releases_slot_once_on_success_and_pin_failure(
    minimal_project, sample_wav, monkeypatch
):
    from podcast_mcp.gui.routes import review_share, share_common
    from podcast_mcp.services.remote_mcp import limits

    client, token = _waveform_share(minimal_project, sample_wav, ["play", "view"])
    limiter = limits.get_host_limiters().audio_concurrent
    allowed = limits.RateLimitDecision(allowed=True, bucket="host_audio")
    exits: list[str] = []
    monkeypatch.setattr(share_common, "host_rate_limit_enabled", lambda: True)
    monkeypatch.setattr(limiter, "try_enter", lambda _token: allowed)
    monkeypatch.setattr(limiter, "exit", exits.append)

    response = client.get(f"/api/review/{token}/audio")
    assert response.status_code == 200
    assert response.content
    assert exits == [token]

    monkeypatch.setattr(
        review_share, "share_audio_path", lambda _token: sample_wav.with_name("missing.mp3")
    )
    missing = client.get(f"/api/review/{token}/audio")
    assert missing.status_code == 404
    assert exits == [token, token]


def test_guest_audio_slot_is_not_acquired_when_host_rate_limits_are_disabled(monkeypatch):
    from podcast_mcp.gui.routes import review_share, share_common

    monkeypatch.setattr(share_common, "host_rate_limit_enabled", lambda: False)
    monkeypatch.setattr(
        share_common,
        "get_host_limiters",
        lambda: pytest.fail("disabled host limits must not access the limiter"),
    )

    assert review_share._audio_slot("token") is None


def test_guest_waveform_tiles_openapi_is_octet_stream():
    from podcast_mcp.gui.server import create_app

    path = "/api/review/{token}/daw/waveform/tiles/{key}"
    content = create_app().openapi()["paths"][path]["get"]["responses"]["200"]["content"]
    assert content == {"application/octet-stream": {}}


def test_guest_client_ids_carry_the_prefix_the_gui_counts_as_guests() -> None:
    """Pin the Python GUEST_CLIENT_ID_PREFIX (producer and consumers) to the GUI's."""
    import re

    from podcast_mcp.config.defaults import repo_root
    from podcast_mcp.gui.routes.review_share import _guest_client_id
    from podcast_mcp.services.session_sync.commands import GUEST_CLIENT_ID_PREFIX

    ts = (repo_root() / "gui" / "web" / "src" / "presence" / "followSync.ts").read_text(
        encoding="utf-8"
    )
    match = re.search(r'export const GUEST_CLIENT_ID_PREFIX = "([^"]+)";', ts)
    assert match
    assert match.group(1) == GUEST_CLIENT_ID_PREFIX
    for raw in ("tab-1", None, "!!"):
        assert _guest_client_id("abcdefghijkl", raw).startswith(GUEST_CLIENT_ID_PREFIX)


def test_guest_document_key_error_is_fixed_conflict_without_laundering_secret(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import podcast_mcp.services.document_sync.service as sync

    ws = _seed_premix(minimal_project, sample_wav)
    version = ReviewService(ws).publish(label="Guest")
    share = ShareService(ws).create(
        review_version_id=version["id"], capabilities=capabilities_for_role("editor")
    )

    def fail(*_args, **_kwargs):
        raise KeyError("private secret phrase /private/host/project.json")

    monkeypatch.setattr(sync, "apply_command", fail)
    response = TestClient(create_app()).post(
        f"/api/review/{share['token']}/daw/document/command",
        json={
            "client_id": "guest",
            "client_seq": 1,
            "role": "guest",
            "type": "ApproveEdits",
            "payload": {"ids": ["missing"]},
        },
    )
    assert response.status_code == 409
    text = guest_message_for_code("document_conflict")
    assert response.json() == {"detail": {"detail": text, "conflict": True}}
    assert response.headers["x-sharecut-error-code"] == "document_conflict"


MISSING_VERSION_SENTENCE = "This link's audio isn't available right now. Ask the host to check it."


def _share_row(minimal_project, share_id: str) -> dict:
    from podcast_mcp.services.collaboration.review_shares import list_shares_for_workspace

    return next(r for r in list_shares_for_workspace(minimal_project.parent) if r["id"] == share_id)


def _sidecar_rows(minimal_project) -> list[dict]:
    from podcast_mcp.services.collaboration.review_shares import shares_path_for_workspace
    from podcast_mcp.services.collaboration.share_rows import read_rows

    return read_rows(shares_path_for_workspace(minimal_project.parent))


def _drop_versions(minimal_project) -> list:
    project = load_project(minimal_project)
    versions = list(project.review.versions)
    project.review.versions = []
    save_project(project, minimal_project)
    return versions


def _bring_versions_back(minimal_project, versions: list) -> None:
    project = load_project(minimal_project)
    project.review.versions = versions
    save_project(project, minimal_project)


@pytest.mark.parametrize("check", ["admission", "presence", "idle"])
@pytest.mark.parametrize(("role", "close_code"), [("editor", 1013), ("viewer", 4403)])
def test_guest_daw_ws_closes_on_a_missing_review_version(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, check, role, close_code
):
    from starlette.websockets import WebSocketDisconnect

    monkeypatch.setattr(
        "podcast_mcp.gui.routes.guest_ws_common.GUEST_SHARE_RECHECK_ON_FRAME_S", 0.0
    )
    if check == "idle":
        monkeypatch.setattr("podcast_mcp.gui.routes.guest_ws_common.GUEST_SHARE_RECHECK_S", 0.05)
    ws = _seed_premix(minimal_project, sample_wav)
    version = ReviewService(ws).publish(label="Temporary missing version")
    token = ShareService(ws).create(
        review_version_id=version["id"], capabilities=capabilities_for_role(role)
    )["token"]
    client = TestClient(create_app())
    path = f"/api/review/{token}/daw/ws"

    def receive_close(guest):
        with pytest.raises(WebSocketDisconnect) as closed:
            for _ in range(8):
                assert guest.receive_json()["plane"] == "session"
        return closed.value.code

    if check == "admission":
        versions = _drop_versions(minimal_project)
    with client.websocket_connect(path) as guest:
        if check == "admission":
            with pytest.raises(WebSocketDisconnect) as closed:
                guest.receive_json()
            assert closed.value.code == close_code
        else:
            assert {guest.receive_json()["plane"], guest.receive_json()["plane"]} == {
                "session",
                "document",
            }
            versions = _drop_versions(minimal_project)
            if check == "presence":
                guest.send_json({"type": "Presence", "client_seq": 2})
            assert receive_close(guest) == close_code
    _bring_versions_back(minimal_project, versions)
    with client.websocket_connect(path) as guest:
        assert {guest.receive_json()["plane"], guest.receive_json()["plane"]} == {
            "session",
            "document",
        }
        ShareService(ProjectWorkspace.open(minimal_project)).revoke(token)
        guest.send_json({"type": "Presence", "client_seq": 2})
        assert receive_close(guest) == 4403


@pytest.mark.parametrize(
    ("policy", "headers", "close_code"),
    [
        ("no-view", {}, 4403),
        ("revoked", {}, 4403),
        ("restricted", {"origin": "https://outside.example"}, 4403),
        ("restricted", {}, 4401),
    ],
)
def test_guest_daw_ws_authorization_denials_precede_missing_review_version(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, policy, headers, close_code
):
    from starlette.websockets import WebSocketDisconnect

    monkeypatch.setenv("PODCAST_SHARE_ACCOUNTS", "1")
    ws = _seed_premix(minimal_project, sample_wav)
    version = ReviewService(ws).publish(label="Missing restricted version")
    service = ShareService(ws)
    token = service.create(
        review_version_id=version["id"],
        capabilities=["play"] if policy == "no-view" else ["play", "view"],
        general_access="restricted" if policy == "restricted" else "link",
    )["token"]
    if policy == "revoked":
        service.revoke(token)
    _drop_versions(minimal_project)
    client = TestClient(create_app())
    with client.websocket_connect(f"/api/review/{token}/daw/ws", headers=headers) as guest:
        with pytest.raises(WebSocketDisconnect) as closed:
            guest.receive_json()
    assert closed.value.code == close_code
    if policy == "no-view":
        assert (
            closed.value.reason
            == "This action isn't available on this link. Ask the host to update its access."
        )


@pytest.mark.parametrize("role", ["viewer", "commenter", "editor"])
def test_a_link_whose_version_is_missing_is_refused_and_not_revoked(
    minimal_project, sample_wav, tmp_workspace, role
):
    from podcast_mcp.services.collaboration.share_access import open_share_workspace
    from podcast_mcp.services.collaboration.share_registry import get_share_registry
    from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError

    ws = _seed_premix(minimal_project, sample_wav)
    version = ReviewService(ws).publish(label="Missing")
    share = ShareService(ws).create(
        review_version_id=version["id"], capabilities=capabilities_for_role(role)
    )
    token = share["token"]
    versions = _drop_versions(minimal_project)

    if role == "editor":
        refusal_type, status, code = CodedKeyError, 404, "review_version_not_found"
    else:
        refusal_type, status, code = CodedValueError, 409, "frozen_review_view_unavailable"
    with pytest.raises(refusal_type) as refused:
        open_share_workspace(token)
    assert refused.value.code == code
    response = TestClient(create_app()).get(f"/api/review/{token}/daw/project")
    assert response.status_code == status
    assert response.json() == {"detail": guest_message_for_code(code)}
    assert response.headers["x-sharecut-error-code"] == code
    assert _share_row(minimal_project, share["id"])["revoked"] is False
    assert get_share_registry().get_active(token) is not None

    _bring_versions_back(minimal_project, versions)
    assert TestClient(create_app()).get(f"/api/review/{token}/daw/project").status_code == 200


def test_a_refused_link_warns_once_per_version_and_logs_the_rest_quietly(
    minimal_project, sample_wav, tmp_workspace, caplog
):
    import logging

    from podcast_mcp.services.collaboration.share_access import open_share_workspace
    from podcast_mcp.util.coded_error import CodedValueError

    ws = _seed_premix(minimal_project, sample_wav)
    version = ReviewService(ws).publish(label="Missing")
    token = ShareService(ws).create(review_version_id=version["id"], capabilities=["view"])["token"]
    _drop_versions(minimal_project)

    with caplog.at_level(logging.DEBUG, logger="podcast_mcp.services.collaboration.share"):
        for _ in range(2):
            with pytest.raises(CodedValueError):
                open_share_workspace(token)

    refusals = [r for r in caplog.records if "Refusing share" in r.getMessage()]
    assert [r.levelno for r in refusals] == [logging.WARNING, logging.DEBUG]


def test_a_version_lost_again_after_it_came_back_warns_again(
    minimal_project, sample_wav, tmp_workspace, caplog
):
    import logging

    from podcast_mcp.services.collaboration.share_access import open_share_workspace
    from podcast_mcp.util.coded_error import CodedValueError

    ws = _seed_premix(minimal_project, sample_wav)
    version = ReviewService(ws).publish(label="Comes and goes")
    token = ShareService(ws).create(review_version_id=version["id"], capabilities=["view"])["token"]

    with caplog.at_level(logging.DEBUG, logger="podcast_mcp.services.collaboration.share"):
        versions = _drop_versions(minimal_project)
        with pytest.raises(CodedValueError):
            open_share_workspace(token)
        _bring_versions_back(minimal_project, versions)
        open_share_workspace(token)
        _drop_versions(minimal_project)
        with pytest.raises(CodedValueError):
            open_share_workspace(token)

    refusals = [r for r in caplog.records if "Refusing share" in r.getMessage()]
    assert [r.levelno for r in refusals] == [logging.WARNING, logging.WARNING]


def test_a_follow_latest_link_lost_again_after_a_newer_version_warns_again(
    minimal_project, sample_wav, tmp_workspace, caplog
):
    import logging

    from podcast_mcp.services.collaboration.share_access import open_share_workspace
    from podcast_mcp.util.coded_error import CodedKeyError

    ws = _seed_premix(minimal_project, sample_wav)
    first = ReviewService(ws).publish(label="First")
    token = ShareService(ws).create(
        review_version_id=first["id"], capabilities=["view"], follow_latest=True
    )["token"]
    ReviewService(ws).publish(label="Second")

    with caplog.at_level(logging.DEBUG, logger="podcast_mcp.services.collaboration.share"):
        versions = _drop_versions(minimal_project)
        with pytest.raises(CodedKeyError):
            open_share_workspace(token)
        _bring_versions_back(minimal_project, versions)
        open_share_workspace(token)
        _drop_versions(minimal_project)
        with pytest.raises(CodedKeyError):
            open_share_workspace(token)

    refusals = [r for r in caplog.records if "Refusing share" in r.getMessage()]
    assert [r.levelno for r in refusals] == [logging.WARNING, logging.WARNING]


def test_a_refusal_warns_again_for_another_version_in_the_same_workspace(
    minimal_project, sample_wav, tmp_workspace, caplog
):
    import logging

    from podcast_mcp.services.collaboration.share_access import open_share_workspace
    from podcast_mcp.util.coded_error import CodedValueError

    ws = _seed_premix(minimal_project, sample_wav)
    first = ReviewService(ws).publish(label="First")
    second = ReviewService(ws).publish(label="Second")
    tokens = [
        ShareService(ws).create(review_version_id=v["id"], capabilities=["view"])["token"]
        for v in (first, second)
    ]
    _drop_versions(minimal_project)

    with caplog.at_level(logging.DEBUG, logger="podcast_mcp.services.collaboration.share"):
        for token in (tokens[0], tokens[1], tokens[0], tokens[1]):
            with pytest.raises(CodedValueError):
                open_share_workspace(token)

    refusals = [r for r in caplog.records if "Refusing share" in r.getMessage()]
    assert [r.levelno for r in refusals] == [
        logging.WARNING,
        logging.WARNING,
        logging.DEBUG,
        logging.DEBUG,
    ]


def test_a_link_whose_version_is_missing_serves_nothing(minimal_project, sample_wav, tmp_workspace):
    ws = _seed_premix(minimal_project, sample_wav)
    version = ReviewService(ws).publish(label="Missing")
    token = ShareService(ws).create(
        review_version_id=version["id"], capabilities=capabilities_for_role("editor")
    )["token"]
    _drop_versions(minimal_project)
    client = TestClient(create_app())

    for path in ("daw/project", "daw/document/state", "daw/meta", "audio"):
        response = client.get(f"/api/review/{token}/{path}")
        assert response.status_code == 404, path
        assert response.headers["x-sharecut-error-code"] == "review_version_not_found", path


def test_the_tile_route_refuses_a_missing_version_and_does_not_revoke(minimal_project, sample_wav):
    from podcast_mcp.services.collaboration.review_shares import resolve_share

    client, token = _waveform_share(minimal_project, sample_wav, ["play", "view"])
    share_id = resolve_share(token)["id"]
    key = client.get(f"/api/review/{token}/daw/waveform/status").json()["media"]["track:host"][
        "key"
    ]
    url = f"/api/review/{token}/daw/waveform/tiles/{key}"
    params = {"ref": "track:host", "level": 0, "start": 0}
    assert client.get(url, params=params).status_code == 200
    versions = _drop_versions(minimal_project)

    denied = client.get(url, params=params)

    assert denied.status_code == 409
    assert denied.headers["x-sharecut-error-code"] == "frozen_review_view_unavailable"
    assert denied.headers["cache-control"] == "no-store"
    assert resolve_share(token) is not None
    assert _share_row(minimal_project, share_id)["revoked"] is False
    sidecar = _sidecar_rows(minimal_project)
    assert [row["id"] for row in sidecar] == [share_id]
    assert "token" not in sidecar[0]
    _bring_versions_back(minimal_project, versions)
    assert client.get(url, params=params).status_code == 200


def test_the_tile_route_refuses_a_missing_version_before_it_checks_the_capability(
    minimal_project, sample_wav
):
    client, token = _waveform_share(minimal_project, sample_wav, ["play"])
    _drop_versions(minimal_project)

    denied = client.get(
        f"/api/review/{token}/daw/waveform/tiles/anykey",
        params={"ref": "track:host", "level": 0, "start": 0},
    )

    assert denied.status_code == 404
    assert denied.headers["x-sharecut-error-code"] == "review_version_not_found"


def test_a_follow_latest_link_whose_project_has_no_version_is_refused_and_not_revoked(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.services.collaboration.share_access import open_share_workspace
    from podcast_mcp.services.collaboration.share_registry import get_share_registry
    from podcast_mcp.util.coded_error import CodedKeyError

    ws = _seed_premix(minimal_project, sample_wav)
    version = ReviewService(ws).publish(label="Latest")
    share = ShareService(ws).create(
        review_version_id=version["id"],
        capabilities=capabilities_for_role("viewer"),
        follow_latest=True,
    )
    token = share["token"]
    versions = _drop_versions(minimal_project)

    with pytest.raises(CodedKeyError) as refused:
        open_share_workspace(token)
    assert refused.value.code == "review_version_not_found"
    assert _share_row(minimal_project, share["id"])["revoked"] is False
    assert get_share_registry().get_active(token) is not None

    _bring_versions_back(minimal_project, versions)
    row, _ws = open_share_workspace(token)
    assert row["review_version_id"] == version["id"]


def test_the_tile_route_refuses_a_follow_latest_link_whose_project_has_no_version(
    minimal_project, sample_wav
):
    from podcast_mcp.services.collaboration.review_shares import resolve_share

    client, token = _waveform_share(
        minimal_project, sample_wav, ["play", "view"], follow_latest=True
    )
    share_id = resolve_share(token)["id"]
    key = client.get(f"/api/review/{token}/daw/waveform/status").json()["media"]["track:host"][
        "key"
    ]
    url = f"/api/review/{token}/daw/waveform/tiles/{key}"
    params = {"ref": "track:host", "level": 0, "start": 0}
    assert client.get(url, params=params).status_code == 200
    versions = _drop_versions(minimal_project)

    denied = client.get(url, params=params)

    assert denied.status_code == 404
    assert denied.headers["x-sharecut-error-code"] == "review_version_not_found"
    assert _share_row(minimal_project, share_id)["revoked"] is False
    _bring_versions_back(minimal_project, versions)
    assert client.get(url, params=params).status_code == 200


@pytest.mark.parametrize("missing", ["proxy", "hash", "index", "file"])
@pytest.mark.usefixtures("live_review_view")
def test_guest_proxy_missing_guards_are_coded_404(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, missing
):
    from podcast_mcp.models import TrackProxy

    ws = _seed_premix(minimal_project, sample_wav)
    _seed_track_for_proxy(ws)
    version = ReviewService(ws).publish(label="Proxy")
    token = ShareService(ws).create(review_version_id=version["id"], capabilities=["view", "play"])[
        "token"
    ]
    project = load_project(minimal_project)
    track = project.track_by_id("host")
    assert track is not None
    if missing == "proxy":
        track.proxy = None
    else:
        track.proxy = TrackProxy(
            hash="current",
            chunk_sec=60,
            overlap_ms=200,
            chunk_count=1,
            duration_sec=1,
            codec="mp3",
            bitrate_kbps=64,
        )
    save_project(project, minimal_project)
    monkeypatch.setattr("podcast_mcp.services.media.ensure_track_proxy", lambda *_a: None)
    hash_ = "stale" if missing == "hash" else "current"
    index = 2 if missing == "index" else 0
    response = TestClient(create_app()).get(f"/api/review/{token}/daw/proxy/host/{hash_}/{index}")
    assert response.status_code == 404
    assert response.headers["x-sharecut-error-code"] == "proxy_not_found"
    assert response.json() == {"detail": GENERIC_GUEST_MESSAGE}


def test_guest_review_mix_missing_is_coded_404(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.services.collaboration.review_versions import get_version, version_audio_path

    ws = _seed_premix(minimal_project, sample_wav)
    version = ReviewService(ws).publish(label="Missing mix")
    token = ShareService(ws).create(review_version_id=version["id"], capabilities=["view", "play"])[
        "token"
    ]
    project = load_project(minimal_project)
    frozen = version_audio_path(project, version["id"])
    frozen.unlink()
    mp3_relpath = get_version(project, version["id"]).mp3_relpath
    if mp3_relpath:
        (project.workspace_path() / mp3_relpath).unlink(missing_ok=True)
    response = TestClient(create_app()).get(f"/api/review/{token}/audio")
    assert response.status_code == 404
    assert response.headers["x-sharecut-error-code"] == "review_media_not_found"
    assert response.json() == {
        "detail": "This review's audio isn't available right now; ask the host to republish."
    }


def test_guest_audio_pin_missing_is_coded_404(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.gui.routes import review_share

    client, token = _waveform_share(minimal_project, sample_wav, ["play", "view"])
    monkeypatch.setattr(
        review_share, "share_audio_path", lambda _token: sample_wav.with_name("missing.mp3")
    )
    response = client.get(f"/api/review/{token}/audio")
    assert response.status_code == 404
    assert response.json() == {
        "detail": "This review's audio isn't available right now; ask the host to republish."
    }
    assert response.headers["x-sharecut-error-code"] == "review_media_not_found"


def _shell_client(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(
        "<!DOCTYPE html><html><head><title>ShareCut Studio</title>"
        '<script type="module" src="./assets/index.js"></script>'
        '<link rel="stylesheet" href="./assets/index.css"></head>'
        '<body><div id="root"></div></body></html>',
        encoding="utf-8",
    )
    return TestClient(create_app(static_dir=dist))


def _assert_shell(response, token=None):
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-cache"
    assert '<div id="root"></div>' in response.text
    assert "og:audio" not in response.text
    assert '<base href="/" />' in response.text
    assert response.text.index("<base") < response.text.index("./assets/index.js")
    assert response.headers["x-robots-tag"] == "noindex"
    assert '<meta name="robots" content="noindex" />' in response.text
    if token is not None:
        assert token not in response.text


@pytest.mark.parametrize("prefix", ["r", "rec"])
def test_unknown_share_page_serves_the_app(prefix, tmp_path, tmp_workspace):
    client = _shell_client(tmp_path)
    _assert_shell(client.get(f"/{prefix}/definitely-missing"), "definitely-missing")
    _assert_shell(client.get(f"/{prefix}/%3Cscript%3Ealert(1)%3C"))


def test_revoked_share_page_matches_the_unknown_one(
    minimal_project, sample_wav, tmp_path, tmp_workspace
):
    ws = _seed_premix(minimal_project, sample_wav)
    version = ReviewService(ws).publish(label="Revoked")
    service = ShareService(ws)
    token = service.create(review_version_id=version["id"], capabilities=["view", "play"])["token"]
    client = _shell_client(tmp_path)
    service.revoke(token)
    revoked = client.get(f"/r/{token}")
    _assert_shell(revoked, token)
    assert revoked.text == client.get("/r/definitely-missing").text
    dead_api = client.get(f"/api/review/{token}/project")
    assert dead_api.status_code == 404
    assert dead_api.headers["x-sharecut-error-code"] == "share_not_found"


def test_revoked_record_room_page_serves_the_app(
    minimal_project, sample_wav, tmp_path, tmp_workspace
):
    ws = _seed_premix(minimal_project, sample_wav)
    service = ShareService(ws)
    token = service.create_record_room()["guest"]["token"]
    client = _shell_client(tmp_path)
    service.revoke(token)
    _assert_shell(client.get(f"/rec/{token}"), token)
    dead_api = client.get(f"/api/rec/{token}/bootstrap")
    assert dead_api.status_code == 404
    assert dead_api.headers["x-sharecut-error-code"] == "share_not_found"


def test_superseded_record_room_page_serves_the_app(
    minimal_project, sample_wav, tmp_path, tmp_workspace
):
    ws = _seed_premix(minimal_project, sample_wav)
    service = ShareService(ws)
    old = service.create_record_room()
    new = service.create_record_room()
    client = _shell_client(tmp_path)
    for role in ("guest", "producer"):
        token = old[role]["token"]
        _assert_shell(client.get(f"/rec/{token}"), token)
        dead_api = client.get(f"/api/rec/{token}/bootstrap")
        assert dead_api.status_code == 404
        assert dead_api.headers["x-sharecut-error-code"] == "share_not_found"
    assert client.get(f"/api/rec/{new['guest']['token']}/bootstrap").status_code == 200


def test_review_token_on_the_record_page_serves_the_app(
    minimal_project, sample_wav, tmp_path, tmp_workspace
):
    ws = _seed_premix(minimal_project, sample_wav)
    version = ReviewService(ws).publish(label="Kind")
    token = ShareService(ws).create(review_version_id=version["id"], capabilities=["view"])["token"]
    _assert_shell(_shell_client(tmp_path).get(f"/rec/{token}"), token)


def test_expired_share_pages_serve_the_app(
    monkeypatch, minimal_project, sample_wav, tmp_path, tmp_workspace
):
    ws = _seed_premix(minimal_project, sample_wav)
    version = ReviewService(ws).publish(label="Expired")
    service = ShareService(ws)
    review = service.create(review_version_id=version["id"], capabilities=["view"])["token"]
    record = service.create_record_room()["guest"]["token"]
    client = _shell_client(tmp_path)
    patch_share(monkeypatch, "share_hard_expired", lambda *_a, **_k: True)
    _assert_shell(client.get(f"/r/{review}"), review)
    _assert_shell(client.get(f"/rec/{record}"), record)


def test_record_token_on_the_review_page_serves_the_app(
    minimal_project, sample_wav, tmp_path, tmp_workspace
):
    ws = _seed_premix(minimal_project, sample_wav)
    token = ShareService(ws).create_record_room()["guest"]["token"]
    _assert_shell(_shell_client(tmp_path).get(f"/r/{token}"), token)


# --- GET /api/review/{token}/peaks (issue #3486, PR 2b) ---

PEAK_COUNT = 512


def _peaks_published(minimal_project, sample_wav, capabilities=("play", "comment")):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="Peaks")
    share = ShareService(ws).create(review_version_id=ver["id"], capabilities=list(capabilities))
    return ws, ver, share["token"]


def _peaks_sidecar(ws: ProjectWorkspace, version_id: str) -> Path:
    return Path(ws.project.workspace_dir) / "artifacts" / "review" / version_id / "peaks.json"


def test_peaks_are_512_rounded_floats_in_unit_range_with_a_peak_at_one(
    minimal_project, sample_wav, tmp_workspace
):
    _ws, _ver, token = _peaks_published(minimal_project, sample_wav)
    r = TestClient(create_app()).get(f"/api/review/{token}/peaks")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    peaks = r.json()
    assert isinstance(peaks, list)
    assert len(peaks) == PEAK_COUNT
    assert all(isinstance(p, (int, float)) and 0.0 <= p <= 1.0 for p in peaks)
    assert all(round(p, 2) == p for p in peaks)
    assert max(peaks) == 1.0


def test_peaks_require_the_play_capability(minimal_project, sample_wav, tmp_workspace):
    _ws, _ver, token = _peaks_published(minimal_project, sample_wav, capabilities=("comment",))
    client = TestClient(create_app())
    audio = client.get(f"/api/review/{token}/audio")
    assert audio.status_code == 403
    r = client.get(f"/api/review/{token}/peaks")
    assert r.status_code == audio.status_code
    assert not isinstance(r.json(), list)


def test_peaks_are_empty_when_the_audio_file_is_missing_locally(
    minimal_project, sample_wav, tmp_workspace
):
    _ws, ver, token = _peaks_published(minimal_project, sample_wav)
    project = load_project(minimal_project)
    version = get_version(project, ver["id"])
    root = project.workspace_path()
    for rel in (version.audio_relpath, version.mp3_relpath):
        if rel:
            (root / rel).unlink(missing_ok=True)
    r = TestClient(create_app()).get(f"/api/review/{token}/peaks")
    assert r.status_code == 200
    assert r.json() == []


def test_peaks_are_decoded_once_and_cached_on_disk_per_version(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, ver, token = _peaks_published(minimal_project, sample_wav)
    from podcast_mcp.services.collaboration import review_peaks

    calls: list[Path] = []
    real = review_peaks.peak_envelope

    def counting(path, *args, **kwargs):
        calls.append(Path(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(review_peaks, "peak_envelope", counting)
    client = TestClient(create_app())
    first = client.get(f"/api/review/{token}/peaks").json()
    second = client.get(f"/api/review/{token}/peaks").json()
    assert first == second and len(first) == PEAK_COUNT
    assert len(calls) == 1
    sidecar = _peaks_sidecar(ws, ver["id"])
    assert sidecar.is_file()
    assert json.loads(sidecar.read_text(encoding="utf-8")) == first


def test_peaks_ffmpeg_runtime_error_is_a_decode_error_not_cached_and_retried(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, ver, token = _peaks_published(minimal_project, sample_wav)
    from podcast_mcp.services.collaboration import review_peaks

    real = review_peaks.peak_envelope
    calls: list[Path] = []

    def failing(path, *args, **kwargs):
        calls.append(Path(path))
        raise RuntimeError("ffmpeg exited 1")

    monkeypatch.setattr(review_peaks, "peak_envelope", failing)
    client = TestClient(create_app())
    r = client.get(f"/api/review/{token}/peaks")
    assert r.status_code == 200
    assert r.json() == []
    assert not _peaks_sidecar(ws, ver["id"]).exists()

    monkeypatch.setattr(review_peaks, "peak_envelope", real)
    again = client.get(f"/api/review/{token}/peaks").json()
    assert len(again) == PEAK_COUNT
    assert len(calls) == 1


class _OddDecodeError(Exception):
    pass


@pytest.mark.parametrize(
    "make_exc",
    [
        lambda: subprocess.CalledProcessError(1, ["ffprobe"]),
        lambda: subprocess.TimeoutExpired(["ffprobe"], 120),
        lambda: _OddDecodeError("unexpected"),
    ],
    ids=["called-process-error", "timeout-expired", "arbitrary-exception"],
)
def test_peaks_any_decode_exception_gives_empty_uncached(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, make_exc
):
    ws, ver, token = _peaks_published(minimal_project, sample_wav)
    from podcast_mcp.services.collaboration import review_peaks

    def failing(*_a, **_k):
        raise make_exc()

    monkeypatch.setattr(review_peaks, "peak_envelope", failing)
    r = TestClient(create_app()).get(f"/api/review/{token}/peaks")
    assert r.status_code == 200
    assert r.json() == []
    assert not _peaks_sidecar(ws, ver["id"]).exists()


def test_peaks_garbage_mix_mp3_gives_empty_with_the_real_ffprobe(
    minimal_project, sample_wav, tmp_workspace
):
    ws, ver, token = _peaks_published(minimal_project, sample_wav)
    version_dir = _peaks_sidecar(ws, ver["id"]).parent
    (version_dir / "mix.mp3").write_bytes(bytes(range(256)) * 12)
    project = load_project(minimal_project)
    entry = next(v for v in project.review.versions if v.id == ver["id"])
    entry.mp3_relpath = (Path(entry.audio_relpath).parent / "mix.mp3").as_posix()
    save_project(project, minimal_project)
    r = TestClient(create_app()).get(f"/api/review/{token}/peaks")
    assert r.status_code == 200
    assert r.json() == []
    assert not _peaks_sidecar(ws, ver["id"]).exists()


def test_peaks_a_deeply_nested_sidecar_is_redecoded_not_a_500(
    minimal_project, sample_wav, tmp_workspace
):
    ws, ver, token = _peaks_published(minimal_project, sample_wav)
    sidecar = _peaks_sidecar(ws, ver["id"])
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    sidecar.write_text("[" * 200_000, encoding="utf-8")
    r = TestClient(create_app()).get(f"/api/review/{token}/peaks")
    assert r.status_code == 200
    assert len(r.json()) == PEAK_COUNT


@pytest.mark.parametrize(
    "exc", [OSError("too many levels of symbolic links"), RuntimeError("loop")]
)
def test_peaks_a_path_that_cannot_be_resolved_gives_empty(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, exc
):
    _ws, _ver, token = _peaks_published(minimal_project, sample_wav)
    from podcast_mcp.services.collaboration import review_peaks

    def unresolvable(*_a, **_k):
        raise exc

    monkeypatch.setattr(review_peaks, "review_guest_audio_path", unresolvable)
    r = TestClient(create_app()).get(f"/api/review/{token}/peaks")
    assert r.status_code == 200
    assert r.json() == []


_UNRESOLVABLE = [
    OSError(errno.ELOOP, "Too many levels of symbolic links"),
    RuntimeError("Symlink loop"),
]
_MISSING_MIX_BODY = {
    "detail": "This review's audio isn't available right now; ask the host to republish."
}


def _break_resolve(monkeypatch, names, exc):
    real = Path.resolve

    def resolve(self, *args, **kwargs):
        if self.name in names:
            raise exc
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)


def _published_share(minimal_project, sample_wav):
    from podcast_mcp.services.collaboration.review_versions import get_version

    ws = _seed_premix(minimal_project, sample_wav)
    version = ReviewService(ws).publish(label="Unresolvable")
    token = ShareService(ws).create(review_version_id=version["id"], capabilities=["view", "play"])[
        "token"
    ]
    project = load_project(minimal_project)
    ver = get_version(project, version["id"])
    return project, ver, token


@pytest.mark.parametrize("exc", _UNRESOLVABLE, ids=["oserror", "runtimeerror"])
def test_guest_audio_unresolvable_mix_is_coded_404(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, exc
):
    _project, _ver, token = _published_share(minimal_project, sample_wav)
    _break_resolve(monkeypatch, {"mix.wav", "mix.mp3"}, exc)
    response = TestClient(create_app()).get(f"/api/review/{token}/audio")
    assert response.status_code == 404
    assert response.headers["x-sharecut-error-code"] == "review_media_not_found"
    assert response.json() == _MISSING_MIX_BODY


def test_guest_audio_looped_mp3_falls_back_to_wav(minimal_project, sample_wav, tmp_workspace):
    project, ver, token = _published_share(minimal_project, sample_wav)
    mp3 = project.workspace_path() / ver.mp3_relpath
    mp3.unlink(missing_ok=True)
    try:
        mp3.symlink_to(mp3.name)
    except OSError as exc:
        pytest.skip(f"symlinks unsupported: {exc}")
    response = TestClient(create_app()).get(f"/api/review/{token}/audio")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("audio/")


def test_guest_audio_real_symlink_loop_mix_is_coded_404(minimal_project, sample_wav, tmp_workspace):
    project, ver, token = _published_share(minimal_project, sample_wav)
    wav = project.workspace_path() / ver.audio_relpath
    if ver.mp3_relpath:
        (project.workspace_path() / ver.mp3_relpath).unlink(missing_ok=True)
    wav.unlink()
    try:
        wav.symlink_to(wav.name)
    except OSError as exc:
        pytest.skip(f"symlinks unsupported: {exc}")
    response = TestClient(create_app()).get(f"/api/review/{token}/audio")
    assert response.status_code == 404
    assert response.headers["x-sharecut-error-code"] == "review_media_not_found"
    assert response.json() == _MISSING_MIX_BODY


@pytest.mark.parametrize("exc", _UNRESOLVABLE, ids=["oserror", "runtimeerror"])
def test_daw_audio_review_unresolvable_is_coded_404(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, exc
):
    _project, _ver, token = _published_share(minimal_project, sample_wav)
    _break_resolve(monkeypatch, {"mix.wav", "mix.mp3"}, exc)
    response = TestClient(create_app()).get(f"/api/review/{token}/daw/audio?kind=review")
    assert response.status_code == 404
    assert response.headers["x-sharecut-error-code"] == "review_media_not_found"


@pytest.mark.parametrize("exc", _UNRESOLVABLE, ids=["oserror", "runtimeerror"])
def test_peaks_real_resolver_unresolvable_gives_empty(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, exc
):
    _ws, _ver, token = _peaks_published(minimal_project, sample_wav)
    _break_resolve(monkeypatch, {"mix.wav", "mix.mp3"}, exc)
    r = TestClient(create_app()).get(f"/api/review/{token}/peaks")
    assert r.status_code == 200
    assert r.json() == []


@pytest.mark.parametrize("exc", [PermissionError("read-only"), ValueError("not serializable")])
def test_peaks_a_sidecar_that_cannot_be_written_still_serves_the_peaks(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, exc
):
    ws, ver, token = _peaks_published(minimal_project, sample_wav)
    from podcast_mcp.services.collaboration import review_peaks

    def unwritable(*_a, **_k):
        raise exc

    monkeypatch.setattr(review_peaks, "write_json_atomic", unwritable)
    r = TestClient(create_app()).get(f"/api/review/{token}/peaks")
    assert r.status_code == 200
    assert len(r.json()) == PEAK_COUNT
    assert not _peaks_sidecar(ws, ver["id"]).exists()


def test_peaks_the_decode_is_bounded_by_the_peaks_timeout(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _ws, _ver, token = _peaks_published(minimal_project, sample_wav)
    from podcast_mcp.services.collaboration import review_peaks

    real = review_peaks.peak_envelope
    seen: list[float | None] = []

    def spying(path, **kwargs):
        seen.append(kwargs.get("timeout_sec"))
        return real(path, **kwargs)

    monkeypatch.setattr(review_peaks, "peak_envelope", spying)
    assert TestClient(create_app()).get(f"/api/review/{token}/peaks").status_code == 200
    assert seen == [60.0]


def test_peaks_version_id_over_length_422_is_not_cached(minimal_project, sample_wav, tmp_workspace):
    _ws, _ver, token = _peaks_published(minimal_project, sample_wav)
    r = TestClient(create_app()).get(f"/api/review/{token}/peaks", params={"version_id": "x" * 129})
    assert r.status_code == 422
    assert r.headers["cache-control"] == "no-store"


def test_peaks_openapi_lists_every_error_status_and_an_array_of_numbers_for_200():
    spec = create_app().openapi()
    op = spec["paths"]["/api/review/{token}/peaks"]["get"]["responses"]
    assert {"400", "403", "404", "429", "500", "503"} <= set(op)
    assert op["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ReviewPeaksResponse"
    }
    resolved = spec["components"]["schemas"]["ReviewPeaksResponse"]
    assert resolved["type"] == "array"
    assert resolved["items"] == {"type": "number"}


def test_peaks_sidecar_from_an_earlier_process_is_served_without_decoding(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, ver, token = _peaks_published(minimal_project, sample_wav)
    sidecar = _peaks_sidecar(ws, ver["id"])
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    marker = [round(i / (PEAK_COUNT - 1), 2) for i in range(PEAK_COUNT)]
    sidecar.write_text(json.dumps(marker), encoding="utf-8")

    from podcast_mcp.services.collaboration import review_peaks

    def boom(*_a, **_k):
        raise AssertionError("must not decode when the sidecar exists")

    monkeypatch.setattr(review_peaks, "peak_envelope", boom)
    r = TestClient(create_app()).get(f"/api/review/{token}/peaks")
    assert r.status_code == 200
    assert r.json() == marker


def test_peaks_hold_an_audio_slot_like_audio(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _ws, _ver, token = _peaks_published(minimal_project, sample_wav)
    taken: list[str] = []
    released: list[str] = []

    def slot(tok):
        taken.append(tok)
        return lambda: released.append(tok)

    monkeypatch.setattr(review_share, "_audio_slot", slot)
    r = TestClient(create_app()).get(f"/api/review/{token}/peaks")
    assert r.status_code == 200
    assert taken == [token]
    assert released == [token]


def test_peaks_use_the_audio_rate_class(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _ws, _ver, token = _peaks_published(minimal_project, sample_wav)
    classes: list[str] = []
    real = review_share._rate_limit

    def spy(tok, kind):
        classes.append(kind)
        return real(tok, kind)

    monkeypatch.setattr(review_share, "_rate_limit", spy)
    TestClient(create_app()).get(f"/api/review/{token}/peaks")
    assert "audio" in classes


def test_concurrent_first_requests_decode_once_and_leave_one_valid_sidecar(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import threading

    ws, ver, token = _peaks_published(minimal_project, sample_wav)
    from podcast_mcp.services.collaboration import review_peaks

    calls: list[int] = []
    gate = threading.Event()
    arrived = threading.Semaphore(0)
    real = review_peaks.peak_envelope
    real_read = review_peaks._read_sidecar

    def slow(path, *args, **kwargs):
        calls.append(1)
        gate.wait()
        return real(path, *args, **kwargs)

    def counting_read(path):
        arrived.release()
        return real_read(path)

    monkeypatch.setattr(review_peaks, "peak_envelope", slow)
    monkeypatch.setattr(review_peaks, "_read_sidecar", counting_read)
    client = TestClient(create_app())
    results: list[list[float]] = []

    def ask():
        results.append(client.get(f"/api/review/{token}/peaks").json())

    threads = [threading.Thread(target=ask) for _ in range(4)]
    for t in threads:
        t.start()
    for _ in threads:
        assert arrived.acquire(timeout=30)
    gate.set()
    for t in threads:
        t.join()
    assert len(calls) == 1
    assert len(results) == 4 and all(r == results[0] and len(r) == PEAK_COUNT for r in results)
    sidecar = _peaks_sidecar(ws, ver["id"])
    assert json.loads(sidecar.read_text(encoding="utf-8")) == results[0]
    assert not list(sidecar.parent.glob("*.tmp"))


def test_a_silent_mix_is_cached_as_empty_on_disk(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import numpy as np

    ws, ver, token = _peaks_published(minimal_project, sample_wav)
    from podcast_mcp.services.collaboration import review_peaks

    calls: list[int] = []

    def silent(*_a, **_k):
        calls.append(1)
        return np.zeros(1000, dtype=np.float32), 100

    monkeypatch.setattr(review_peaks, "peak_envelope", silent)
    client = TestClient(create_app())
    assert client.get(f"/api/review/{token}/peaks").json() == []
    assert client.get(f"/api/review/{token}/peaks").json() == []
    assert len(calls) == 1
    assert json.loads(_peaks_sidecar(ws, ver["id"]).read_text(encoding="utf-8")) == []


def test_a_decode_error_gives_empty_but_is_not_cached_and_is_retried(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, ver, token = _peaks_published(minimal_project, sample_wav)
    from podcast_mcp.services.collaboration import review_peaks
    from podcast_mcp.util.pcm_stream import NoAudioDecodedError

    real = review_peaks.peak_envelope
    state = {"fail": True}

    def flaky(path, *args, **kwargs):
        if state["fail"]:
            raise NoAudioDecodedError("boom")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(review_peaks, "peak_envelope", flaky)
    client = TestClient(create_app())
    r = client.get(f"/api/review/{token}/peaks")
    assert r.status_code == 200 and r.json() == []
    assert not _peaks_sidecar(ws, ver["id"]).exists()
    state["fail"] = False
    assert len(client.get(f"/api/review/{token}/peaks").json()) == PEAK_COUNT


def test_an_unknown_version_gives_empty_and_reads_no_sidecar(
    minimal_project, sample_wav, tmp_workspace
):
    ws, _ver, _token = _peaks_published(minimal_project, sample_wav)
    from podcast_mcp.services.collaboration.review_peaks import episode_peaks

    project = load_project(minimal_project)
    stray = _peaks_sidecar(ws, "../escape")
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_text(json.dumps([0.5] * PEAK_COUNT), encoding="utf-8")
    assert episode_peaks(project, "no-such-version") == []
    assert episode_peaks(project, "../escape") == []


def test_peaks_for_the_version_the_link_plays_are_served_and_another_is_refused(
    minimal_project, sample_wav, tmp_workspace
):
    _ws, ver, token = _peaks_published(minimal_project, sample_wav)
    client = TestClient(create_app())
    ok = client.get(f"/api/review/{token}/peaks", params={"version_id": ver["id"]})
    assert ok.status_code == 200 and len(ok.json()) == PEAK_COUNT
    other = client.get(f"/api/review/{token}/peaks", params={"version_id": "other"})
    assert other.status_code == 404
    assert other.headers["cache-control"] == "no-store"
    assert not isinstance(other.json(), list)


def test_peaks_check_play_before_taking_the_rate_bucket_or_audio_slot(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _ws, _ver, token = _peaks_published(minimal_project, sample_wav, capabilities=("comment",))
    touched: list[str] = []
    monkeypatch.setattr(review_share, "_rate_limit", lambda *_a: touched.append("rate"))
    monkeypatch.setattr(review_share, "_audio_slot", lambda *_a: touched.append("slot"))
    r = TestClient(create_app()).get(f"/api/review/{token}/peaks")
    assert r.status_code == 403
    assert r.headers["cache-control"] == "no-store"
    assert touched == []


def next_frame(sock, predicate, *, limit: int = 20) -> dict:
    for _ in range(limit):
        frame = sock.receive_json()
        if predicate(frame):
            return frame
    raise AssertionError(f"no matching frame in the first {limit}")


def test_guest_daw_ws_names_the_guest_by_share_id_not_token(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    monkeypatch.setattr(
        "podcast_mcp.services.collaboration.share_registry.generate_slug",
        lambda _words: "zephyr-nimbus-ocelot",
    )
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="GuestWS")
    share = ShareService(ws).create(review_version_id=ver["id"], capabilities=["play", "view"])
    token = share["token"]
    client = TestClient(create_app())

    with client.websocket_connect(f"/api/review/{token}/daw/ws") as guest_ws:
        session = next_frame(
            guest_ws, lambda f: f.get("plane") == "session" and f.get("type") == "Snapshot"
        )
    guest_id = session["client_id"]
    assert guest_id.startswith(f"guest-{share['id']}-")
    assert not any(token[:size] in guest_id or token[:size] in str(session) for size in (4, 6, 8))
    labels = [
        c.get("label") for c in session["snapshot"].get("clients", []) if c["client_id"] == guest_id
    ]
    assert labels == ["Guest"]


def test_guest_review_response_models_omit_host_fields_and_preserve_all_phases(
    minimal_project, sample_wav, tmp_workspace
) -> None:
    from podcast_mcp.gui.response_schemas_review import (
        GuestDocumentCommandRecordResponse,
        GuestProjectMetaResponse,
        GuestReviewVersionResponse,
    )
    from podcast_mcp.services.collaboration.share_views import share_daw_project_view
    from podcast_mcp.services.document_sync import ViewProjection

    assert not (
        {"object_store_key", "object_store_uploaded_at"}
        & set(GuestReviewVersionResponse.model_fields)
    )
    assert "path" not in GuestProjectMetaResponse.model_fields
    assert set(GuestDocumentCommandRecordResponse.model_fields) == {"type"}

    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="Phases")
    share = ShareService(ws).create(
        review_version_id=ver["id"], capabilities=["play", "view", "comment"]
    )
    token = share["token"]
    client = TestClient(create_app())

    for projection in ViewProjection:
        res = client.get(f"/api/review/{token}/daw/project", params={"phase": projection.value})
        assert res.status_code == 200, (projection, res.text)
        body = res.json()
        expected = share_daw_project_view(token, phase=projection.value)
        assert set(body.keys()) == set(expected.keys()), projection
        assert "session_suggestions" not in body
