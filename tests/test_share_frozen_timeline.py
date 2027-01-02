"""Viewer and Commenter links see the timeline of the version they hear (#3605).

``ReviewService.publish`` freezes a guest-sanitized view of the timeline next to
``mix.wav``; Viewer/Commenter guests are served that view (and the review MP3), while
Editors and the host stay live.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from starlette.websockets import WebSocketDisconnect

from aligned_share_world import (
    MOODY,
    UNCLE,
    AlignedShareWorld,
    build_aligned_share_world,
    render_stems,
)
from guest_helpers import mcp_ok, mcp_refusal
from podcast_mcp.models import load_project, save_project
from podcast_mcp.project.io import RETIRED_PROJECT_FILENAME
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.frozen_view import ShareFrozenState, frozen_snapshot_for
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.review_versions import (
    review_artifacts_dir,
    version_audio_path,
    version_mp3_path,
    version_timeline_snapshot,
)
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.collaboration.share_views import share_project_view
from podcast_mcp.services.document_sync import projection_assembler as assembler
from podcast_mcp.util.coded_error import CodedValueError, guest_message_for_code
from podcast_mcp.util.workspace_admission import StaleWorkspaceError, exclusive_relocation
from share_patches import patch_share
from transcript_word_helpers import seated

FROZEN = "frozen_review_view"


@pytest.fixture
def world(tmp_path, tmp_workspace) -> AlignedShareWorld:
    return build_aligned_share_world(
        tmp_path,
        {
            "viewer": capabilities_for_role("viewer"),
            "commenter": capabilities_for_role("commenter"),
            "editor": capabilities_for_role("editor"),
            "viewer_mcp": capabilities_for_role("viewer", with_mcp=True),
            "commenter_mcp": capabilities_for_role("commenter", with_mcp=True),
            "editor_mcp": capabilities_for_role("editor", with_mcp=True),
        },
    )


def _api(world: AlignedShareWorld, link: str, suffix: str) -> str:
    return f"/api/review/{world.tokens[link]}/{suffix}"


def _project(world: AlignedShareWorld, link: str, phase: str = "full") -> dict[str, Any]:
    res = world.client.get(_api(world, link, f"daw/project?phase={phase}"))
    assert res.status_code == 200, res.text
    return res.json()


def _clip_count(view: dict[str, Any]) -> int:
    return sum(len(rows) for rows in view["clips"]["tracks"].values())


def _cut(world: AlignedShareWorld, word: int = UNCLE) -> None:
    res = world.host("EditSelectedRange", {"action": "cut", "targets": [world.target(word)]})
    assert res.status_code == 200, res.text


def _version_id(world: AlignedShareWorld) -> str:
    return load_project(world.path).review.versions[0].id


def _sidecar(world: AlignedShareWorld, version_id: str | None = None) -> Path:
    project = load_project(world.path)
    return review_artifacts_dir(project) / (version_id or _version_id(world)) / "timeline.json"


def _publish(world: AlignedShareWorld, label: str) -> dict[str, Any]:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(world.path)
        premix = ws.project.artifacts_dir() / "premix.wav"
        premix.write_bytes(premix.read_bytes() + b"\0\0" * 8)
        return ReviewService(ws).publish(label=label)


def _error_code(res) -> str | None:
    return res.headers.get("x-sharecut-error-code")


def _is_frozen_refusal(res) -> bool:
    return res.status_code == 403 and _error_code(res) == FROZEN


def _not_frozen_refusal(res) -> bool:
    return _error_code(res) != FROZEN


# 1. Viewer and Commenter get the published timeline; the Editor stays live.


@pytest.mark.parametrize("link", ["viewer", "commenter"])
def test_guest_keeps_the_published_timeline_while_the_host_edits(world, link):
    published = _clip_count(_project(world, link))
    _cut(world)
    assert _clip_count(_project(world, "editor")) > published
    assert _clip_count(_project(world, link)) == published
    assert _clip_count(_project(world, link, "clips")) == published
    state = world.client.get(_api(world, link, "daw/document/state?phase=full"))
    assert state.status_code == 200, state.text
    assert _clip_count(state.json()["project"]) == published


# 2. Phase slices are frozen; comments stay live.


def test_commenter_slices_are_frozen_and_comments_are_live(world):
    frozen_tracks = _project(world, "commenter", "tracks")
    frozen_clips = _project(world, "commenter", "clips")
    _cut(world)
    assert _project(world, "commenter", "tracks") == frozen_tracks
    assert _project(world, "commenter", "clips") == frozen_clips
    assert set(frozen_clips) >= {"clips", "tracks", "render_status"}
    posted = world.client.post(
        _api(world, "commenter", "comments"),
        json={"body": "new note", "author": "guest", "timeline_start": 1.0},
    )
    assert posted.status_code == 200, posted.text
    live = world.client.get(_api(world, "viewer", "daw/project?phase=comments")).json()
    assert [c["body"] for c in live["comments"]] == ["new note"]
    again = world.client.get(_api(world, "commenter", "daw/project?phase=full")).json()
    assert [c["body"] for c in again["comments"]] == ["new note"]


# 3. Follow-latest links move to the new snapshot; a pinned link keeps its own.


def test_follow_latest_serves_the_next_snapshot_and_pinned_keeps_the_first(world):
    published = _clip_count(_project(world, "viewer"))
    first = _version_id(world)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(world.path)
        follow = ShareService(ws).create(
            review_version_id=first,
            capabilities=capabilities_for_role("viewer"),
            follow_latest=True,
        )["token"]
    _cut(world)
    second = _publish(world, "after cut")
    assert _clip_count(_project(world, "editor")) > published
    followed = world.client.get(f"/api/review/{follow}/daw/project?phase=clips").json()
    assert _clip_count(followed) > published
    assert _clip_count(_project(world, "viewer", "clips")) == published
    assert version_timeline_snapshot(load_project(world.path), second["id"]) is not None


UNAVAILABLE = "frozen_review_view_unavailable"


@pytest.mark.parametrize("state", ["missing", "empty", "pruned"])
def test_unavailable_pinned_version_refuses_guest_reads_and_socket(world, state):
    version = _version_id(world)
    assert _project(world, "viewer")["meta"]["name"]
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(world.path)
        service = ShareService(ws)
        world.tokens["listen"] = service.create(
            review_version_id=version, capabilities=capabilities_for_role("viewer")
        )["token"]
        world.tokens["latest"] = service.create(
            review_version_id=version,
            capabilities=capabilities_for_role("viewer"),
            follow_latest=True,
        )["token"]

    if state == "pruned":
        _publish(world, "New version")
        with write_grant(WriteGrantKind.DISPATCHER):
            project = load_project(world.path)
            project.review.versions = [row for row in project.review.versions if row.id != version]
            save_project(project, world.path)
    elif state == "empty":
        _sidecar(world).write_text("")
    else:
        _sidecar(world).unlink()

    for link in ("viewer", "commenter", "listen"):
        for route in (
            "project",
            "daw/project?phase=full",
            "daw/document/state",
            "daw/meta",
            "daw/waveform/status",
            "daw/waveform/tiles/test?ref=track:host&level=0&start=0&count=1",
            "audio",
            "peaks",
            "daw/audio?kind=premix",
            "daw/audio?kind=review",
        ):
            response = world.client.get(_api(world, link, route))
            assert response.status_code == 409, (link, route)
            assert _error_code(response) == UNAVAILABLE, (link, route)
            assert response.json() == {"detail": guest_message_for_code(UNAVAILABLE)}
        with world.client.websocket_connect(_api(world, link, "daw/ws")) as socket:
            with pytest.raises(WebSocketDisconnect) as denied:
                socket.receive_json()
        assert denied.value.code == 4403
        assert denied.value.reason == guest_message_for_code(UNAVAILABLE)

    assert share_project_view(world.tokens["latest"])["frozen_review_view"] is False
    assert _project(world, "latest")["meta"]["name"]


@pytest.mark.parametrize("damage", ["garbage", "shape", "duration", "symlink", "directory"])
def test_unreadable_sidecar_fails_closed_for_frozen_roles(world, caplog, damage):
    path = _sidecar(world)
    path.unlink()
    if damage == "garbage":
        path.write_text("{ not json")
    elif damage == "shape":
        path.write_text(json.dumps({"format": 2, "view": "nope"}))
    elif damage == "duration":
        snap = {"format": 2, "view": {"timeline_duration_sec": "soon"}}
        path.write_text(json.dumps(snap))
    elif damage == "symlink":
        path.symlink_to(path.parent / "mix.wav")
    else:
        path.mkdir()
    with caplog.at_level(logging.WARNING):
        for link in ("viewer", "commenter"):
            res = world.client.get(_api(world, link, "daw/project?phase=full"))
            assert res.status_code == 409, (link, res.text)
            assert _error_code(res) == UNAVAILABLE
            audio = world.client.get(_api(world, link, "daw/audio?kind=premix"))
            assert _error_code(audio) == UNAVAILABLE
            cmd = _command(
                world,
                link,
                "EditSelectedRange",
                {"action": "cut", "targets": [world.target(UNCLE)]},
            )
            if link == "commenter":
                assert _error_code(cmd) == UNAVAILABLE
    # Editors never read the snapshot.
    assert world.client.get(_api(world, "editor", "daw/project?phase=full")).status_code == 200
    if damage in ("garbage", "shape", "duration"):
        assert any("timeline" in r.getMessage().lower() for r in caplog.records)


def test_bootstrap_says_whether_the_link_plays_a_published_version(world):
    for link, frozen in (("viewer", True), ("commenter", True), ("editor", False)):
        assert share_project_view(world.tokens[link])["frozen_review_view"] is frozen
    _sidecar(world).unlink()
    with pytest.raises(CodedValueError) as denied:
        share_project_view(world.tokens["viewer"])
    assert denied.value.code == UNAVAILABLE


def test_a_zero_published_duration_is_not_replaced_by_the_live_one(world):
    path = _sidecar(world)
    snap = json.loads(path.read_text())
    snap["view"]["timeline_duration_sec"] = 0.0
    path.write_text(json.dumps(snap))
    assert share_project_view(world.tokens["viewer"])["timeline_duration_sec"] == 0.0


def test_feed_serves_the_published_chapters(world):
    from podcast_mcp.models.timeline import ChapterMarker

    def chapters(link: str) -> list[Any]:
        res = world.client.get(_api(world, link, "feed"))
        assert res.status_code == 200, (link, res.text)
        return res.json()["view"]["sections"]["chapters"]["value"] or []

    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(world.path)
        ws.project.chapters = [ChapterMarker(time=12.0, title="Added later")]
        ws.save()
    assert len(chapters("editor")) == 1
    assert chapters("viewer") == []
    assert chapters("commenter") == []


# 5. The snapshot is private and sanitized.


def test_sidecar_is_private_and_free_of_host_paths(world, tmp_path):
    path = _sidecar(world)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    raw = path.read_text()
    assert str(tmp_path) not in raw
    assert "workspace_dir" not in raw
    assert "session_suggestions" not in raw
    stored = json.loads(raw)
    assert "comments" not in stored["view"]
    groups = (stored["view"].get("history") or {}).get("groups") or []
    assert groups == []


@pytest.mark.parametrize("link", ["viewer", "commenter"])
def test_served_snapshot_is_sanitized_again(world, link, tmp_path):
    body = json.dumps(_project(world, link, "full"))
    assert str(tmp_path) not in body
    assert "session_suggestions" not in body
    view = _project(world, link, "full")
    assert view["project_path"] == ""
    assert "workspace_dir" not in view["meta"]
    assert view["history"]["groups"] == []


def test_words_follow_the_role_not_the_snapshot(world):
    viewer = _project(world, "viewer", "full")["transcript"]["utterances"]
    assert viewer and all("words" not in u for u in viewer)
    state = world.client.get(_api(world, "commenter", "daw/document/state?phase=full")).json()
    commenter = seated(state["project"]["transcript"])["utterances"]
    assert any(u.get("words") for u in commenter)


def test_duration_is_the_published_one(world, monkeypatch):

    first = share_project_view(world.tokens["viewer"])["timeline_duration_sec"]
    patch_share(monkeypatch, "timeline_duration_sec", lambda _project: first + 90.0)
    assert share_project_view(world.tokens["viewer"])["timeline_duration_sec"] == first
    assert share_project_view(world.tokens["commenter"])["timeline_duration_sec"] == first
    assert share_project_view(world.tokens["editor"])["timeline_duration_sec"] == first + 90.0


# 6. Audio: the review MP3 for frozen premix; stem and processed are refused.


def _published_mp3(world, version_id: str) -> bytes:
    path = version_mp3_path(load_project(world.path), version_id)
    assert path is not None
    return path.read_bytes()


def test_frozen_premix_is_the_review_mp3(world):
    render_stems(world)
    version = load_project(world.path).review.versions[0]
    mp3 = _published_mp3(world, version.id)
    premix = load_project(world.path).artifacts_dir() / "premix.wav"
    premix.write_bytes(premix.read_bytes() + b"\1\1" * 64)
    viewer = world.client.get(_api(world, "viewer", "daw/audio?kind=premix"))
    assert viewer.status_code == 200
    assert viewer.headers["content-type"] == "audio/mpeg"
    assert viewer.content == mp3
    editor = world.client.get(_api(world, "editor", "daw/audio?kind=premix"))
    assert editor.status_code == 200
    assert hashlib.sha256(editor.content).hexdigest() != version.sha256
    track = load_project(world.path).tracks[0].id
    for kind in ("stem", "processed"):
        res = world.client.get(_api(world, "commenter", f"daw/audio?kind={kind}&track_id={track}"))
        assert _is_frozen_refusal(res), (kind, res.status_code, res.text)


# 7. WebSocket: no live patch, project or delta reaches a frozen guest.


def _frames_until(socket, done, *, limit: int = 60) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    for _ in range(limit):
        frame = socket.receive_json()
        seen.append(frame)
        if done(frame):
            return seen
    raise AssertionError("expected frame never arrived")


def _is_document(frame: dict[str, Any]) -> bool:
    return frame.get("plane") == "document"


def _carries_comment(frame: dict[str, Any], body: str) -> bool:
    snapshot = frame.get("snapshot") or {}
    return _is_document(frame) and any(c.get("body") == body for c in snapshot.get("comments", []))


def test_frozen_guest_socket_gets_comments_but_no_live_timeline(world):
    published = _clip_count(_project(world, "viewer"))
    with world.client.websocket_connect(_api(world, "viewer", "daw/ws")) as socket:
        hello = _frames_until(socket, lambda f: _is_document(f) and "snapshot" in f)
        _cut(world)
        posted = world.client.post(
            _api(world, "commenter", "comments"),
            json={"body": "ws note", "author": "guest", "timeline_start": 1.0},
        )
        assert posted.status_code == 200, posted.text
        frames = _frames_until(socket, lambda f: _carries_comment(f, "ws note"))
    for frame in [*hello[-1:], *frames]:
        if not _is_document(frame):
            continue
        assert "_frozen_snapshot" not in frame and "_guest_deltas" not in frame
        snapshot = frame.get("snapshot") or {}
        assert "patch" not in snapshot and "delta" not in snapshot, snapshot.keys()
        if "comments" in snapshot:
            assert "state_token" in snapshot, snapshot.keys()
        if "project" in snapshot:
            assert _clip_count(snapshot["project"]) == published


def test_frozen_guest_socket_gets_host_comment_reply_and_action_updates(world):
    with world.client.websocket_connect(_api(world, "viewer", "daw/ws")) as socket:
        _frames_until(socket, lambda f: _is_document(f) and "snapshot" in f)
        added = world.host(
            "AddComment",
            {
                "body": "host note",
                "author": "Host",
                "timeline_start": 1.0,
                "action_texts": ["Trim intro"],
            },
        )
        assert added.status_code == 200, added.text
        comment = added.json()["command"]["payload"]["result"]
        comment_id = comment["id"]
        action_id = comment["action_items"][0]["id"]
        host_frames = _frames_until(socket, lambda f: _carries_comment(f, "host note"))

        replied = world.client.post(
            _api(world, "commenter", f"comments/{comment_id}/replies"),
            json={"body": "guest reply", "author": "Guest"},
        )
        assert replied.status_code == 200, replied.text
        reply_frames = _frames_until(
            socket,
            lambda f: (
                _is_document(f)
                and any(
                    any(r.get("body") == "guest reply" for r in c.get("replies", []))
                    for c in (f.get("snapshot") or {}).get("comments", [])
                )
            ),
        )

        checked = world.client.post(
            _api(world, "commenter", f"comments/{comment_id}/actions/{action_id}/done"),
            json={"done": True},
        )
        assert checked.status_code == 200, checked.text
        action_frames = _frames_until(
            socket,
            lambda f: (
                _is_document(f)
                and any(
                    any(a.get("done") is True for a in c.get("action_items", []))
                    for c in (f.get("snapshot") or {}).get("comments", [])
                )
            ),
        )
    for frame in [*host_frames, *reply_frames, *action_frames]:
        if not _is_document(frame):
            continue
        assert "_frozen_snapshot" not in frame and "_guest_deltas" not in frame
        snap = frame.get("snapshot") or {}
        assert "patch" not in snap and "delta" not in snap, snap.keys()
        assert "state_token" in snap and "comments" in snap, snap.keys()


def test_frozen_hello_snapshot_is_the_published_timeline(world):
    published = _clip_count(_project(world, "commenter"))
    _cut(world)
    with world.client.websocket_connect(_api(world, "commenter", "daw/ws")) as socket:
        frames = _frames_until(socket, lambda f: _is_document(f) and "snapshot" in f)
    project = frames[-1]["snapshot"]["project"]
    assert _clip_count(project) == published


def test_editor_socket_still_gets_live_frames(world):
    with world.client.websocket_connect(_api(world, "editor", "daw/ws")) as socket:
        _frames_until(socket, lambda f: _is_document(f) and "snapshot" in f)
        _cut(world)
        frames = _frames_until(
            socket,
            lambda f: (
                _is_document(f)
                and any(k in (f.get("snapshot") or {}) for k in ("patch", "delta", "project"))
            ),
        )
    assert frames


# 8. Commands, range audio, previews, snap and proxies are refused for frozen guests.


def _command(world, link: str, type_: str, payload: dict[str, Any]):
    return world.guest(link, type_, payload)


def test_every_document_command_is_refused_for_a_frozen_commenter(world):
    suggested = _command(
        world,
        "commenter",
        "EditSelectedRange",
        {"action": "cut", "targets": [world.target(UNCLE)]},
    )
    assert _is_frozen_refusal(suggested), suggested.text
    assert load_project(world.path).edit_decisions == []
    other = _command(world, "commenter", "SetTrackFader", {"track_id": "x", "fader_db": -3.0})
    assert other.status_code in (400, 403) and _not_frozen_refusal(other)


def test_editor_commands_are_not_frozen_out(world):
    res = _command(
        world, "editor", "EditSelectedRange", {"action": "cut", "targets": [world.target(UNCLE)]}
    )
    assert res.status_code == 200, res.text


def test_frozen_read_paths_refuse_but_editor_paths_do_not_say_frozen(world):
    track = load_project(world.path).tracks[0].id
    target = world.target(UNCLE)
    gets = [
        "daw/waveform-snap?track_id={t}&start=0&end=1&timeline=true",
        "daw/pending-preview?edit_id=e1",
        "daw/pending-preview-image?edit_id=e1",
        "daw/audition-context?start=0&end=1",
        "daw/audition-context-image?start=0&end=1&track_id={t}",
        "daw/proxy/manifest",
        "daw/proxy/{t}/abc/0",
    ]
    for link in ("viewer", "commenter"):
        for path in gets:
            res = world.client.get(_api(world, link, path.format(t=track)))
            if link == "viewer" and "waveform-snap" in path:
                # A Viewer never holds EditSelectedRange, so the older refusal stays.
                assert res.status_code == 403
                continue
            assert _is_frozen_refusal(res), (link, path, res.status_code, res.text)
        ranged = world.client.post(_api(world, link, "daw/range-audio"), json={"target": target})
        assert _is_frozen_refusal(ranged), (link, ranged.status_code, ranged.text)
    for path in gets:
        res = world.client.get(_api(world, "editor", path.format(t=track)))
        assert _not_frozen_refusal(res), (path, res.status_code, res.text)
    ranged = world.client.post(_api(world, "editor", "daw/range-audio"), json={"target": target})
    assert _not_frozen_refusal(ranged)


# 8b. The guest MCP surface follows the same rules.


def _tool(world, link: str, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    from guest_helpers import call_tool

    return call_tool(world, name, arguments, link)


def test_mcp_reads_are_frozen_and_actions_refused(world):
    published = _clip_count(_project(world, "viewer_mcp"))
    _cut(world)
    project = mcp_ok(_tool(world, "commenter_mcp", "guest_get_project"))
    assert _clip_count(project) == published
    live = mcp_ok(_tool(world, "editor_mcp", "guest_get_project"))
    assert _clip_count(live) > published

    code, _ = mcp_refusal(_tool(world, "commenter_mcp", "guest_pending_preview", {"edit_id": "e1"}))
    assert code == FROZEN
    code, _ = mcp_refusal(
        _tool(world, "viewer_mcp", "guest_audition_context", {"start": 0.0, "end": 1.0})
    )
    assert code == FROZEN
    command = world.mcp(
        "commenter_mcp",
        "EditSelectedRange",
        {"action": "cut", "targets": [world.target(MOODY)]},
    )
    code, _ = mcp_refusal(command)
    assert code == FROZEN
    editor = world.mcp(
        "editor_mcp", "EditSelectedRange", {"action": "cut", "targets": [world.target(MOODY)]}
    )
    assert "error" not in editor
    assert editor["result"]["structuredContent"].get("error_code") != FROZEN, editor


# 9. Publication: a failed snapshot leaves nothing; the snapshot builder is read-only.


def test_snapshot_failure_leaves_no_version_and_no_stage(world, monkeypatch):
    before = load_project(world.path)
    root = review_artifacts_dir(before)
    dirs_before = sorted(p.name for p in root.iterdir())

    def boom(*_a, **_k):
        raise RuntimeError("snapshot exploded")

    monkeypatch.setattr(assembler, "dump_project_projection", boom)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(world.path)
        with pytest.raises(RuntimeError, match="snapshot exploded"):
            ReviewService(ws).publish(label="never")
    after = load_project(world.path)
    assert [v.id for v in after.review.versions] == [v.id for v in before.review.versions]
    assert sorted(p.name for p in root.iterdir()) == dirs_before


def test_publish_snapshot_does_not_swap_or_write_the_live_project(world, monkeypatch):
    real = assembler.dump_project_projection
    seen: list[tuple[int, int, bytes, bytes]] = []

    def spy(source, **kwargs):
        project = source.project
        before = (id(project), source.path.read_bytes())
        out = real(source, **kwargs)
        seen.append((before[0], id(source.project), before[1], source.path.read_bytes()))
        return out

    monkeypatch.setattr(assembler, "dump_project_projection", spy)
    _publish(world, "spied")
    assert seen, "publish never built a snapshot"
    for id_before, id_after, bytes_before, bytes_after in seen:
        assert id_before == id_after
        assert bytes_before == bytes_after


def test_publish_leaves_the_in_memory_project_as_it_was(world):
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(world.path)
        ws.project.combined_transcript = None
        project = ws.project
        ReviewService(ws).publish(label="cache check")
        assert ws.project is project
        assert project.combined_transcript is None


def test_stage_snapshot_writes_a_private_file(world):
    version_id = _publish(world, "second")["id"]
    path = _sidecar(world, version_id)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(path.parent).st_mode) == 0o700


def test_oversized_snapshot_refuses_a_pin_and_keeps_unpinned_review_live(
    world, monkeypatch, caplog
):
    published = _clip_count(_project(world, "viewer"))
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(world.path)
        follow = ShareService(ws).create(
            review_version_id=_version_id(world),
            capabilities=capabilities_for_role("viewer"),
            follow_latest=True,
        )["token"]
    _cut(world)
    with monkeypatch.context() as patch, caplog.at_level(logging.WARNING):
        patch.setattr(
            "podcast_mcp.services.collaboration.review_versions._TIMELINE_SNAPSHOT_MAX_BYTES", 16
        )
        version_id = _publish(world, "huge")["id"]
    assert not _sidecar(world, version_id).exists()
    assert "over the" in caplog.text
    with write_grant(WriteGrantKind.DISPATCHER):
        pinned = ShareService(ProjectWorkspace.open(world.path)).create(
            review_version_id=version_id, capabilities=capabilities_for_role("viewer")
        )["token"]
    unavailable = world.client.get(f"/api/review/{pinned}/project")
    assert unavailable.status_code == 409
    assert _error_code(unavailable) == UNAVAILABLE
    res = world.client.get(f"/api/review/{follow}/daw/project?phase=clips")
    assert res.status_code == 200, res.text
    assert _clip_count(res.json()) > published


# 10. The frozen render status is fresh even when the live premix is stale.


def test_frozen_render_status_is_not_stale_when_live_is(world):
    track = load_project(world.path).tracks[0].id
    moved = world.host("SetTrackFader", {"track_id": track, "fader_db": -6.0})
    assert moved.status_code == 200, moved.text
    live = _project(world, "editor", "clips")["render_status"]["premix"]
    assert live["is_stale"] is True
    frozen = _project(world, "viewer", "clips")["render_status"]["premix"]
    assert frozen["is_stale"] is False
    full = _project(world, "commenter", "full")["render_status"]["premix"]
    assert full["is_stale"] is False


# The reader never raises to guests.


def test_reader_returns_none_for_unknown_or_damaged_snapshots(world):
    project = load_project(world.path)
    assert version_timeline_snapshot(project, _version_id(world)) is not None
    _sidecar(world).write_text("[]")
    assert version_timeline_snapshot(project, _version_id(world)) is None
    assert version_timeline_snapshot(project, "nope") is None


def test_simple_project_publishes_and_serves_a_snapshot(minimal_project, sample_wav, tmp_workspace):
    from test_share_follow_latest import _publish_second, _seed_premix

    with write_grant(WriteGrantKind.DISPATCHER):
        ws = _seed_premix(minimal_project, sample_wav)
        first = ReviewService(ws).publish(label="Rough cut")
        second = _publish_second(ws, "Intro fix")
    project = load_project(minimal_project)
    for ver in (first, second):
        snap = version_timeline_snapshot(project, ver["id"])
        assert snap is not None and snap["view"]["tracks"] == []


# 11. Audio version key (?v=) and frozen WS live-presence isolation (#3605).


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize("endpoint", ["audio", "daw/audio"])
def test_review_audio_refuses_to_pin_a_repointed_workspace(world, tmp_path, monkeypatch, endpoint):
    from podcast_mcp.gui.pinned_file_response import PinnedFileResponse
    from podcast_mcp.gui.routes import review_share
    from podcast_mcp.services.collaboration import share_access, share_playback
    from podcast_mcp.util.workspace_admission import WorkspaceBusyError

    old = ProjectWorkspace.open(world.path)
    source = old.project.workspace_ref
    assert source is not None
    version = _version_id(world)
    audio = share_playback.share_audio_path(world.tokens["viewer"]).read_bytes()
    moved = tmp_path / "moved"
    acquire = share_access.operation
    pinned = []
    pin = review_share._audio_file_response

    @contextmanager
    def move_before_admission(workspace, **kwargs):
        if workspace == source.path and not moved.exists():
            with exclusive_relocation(source, moved) as owner:
                source.path.rename(moved)
                with owner.episode_at(moved):
                    share_access.get_share_registry().rebase_workspace(str(source.path), str(moved))
            with write_grant(WriteGrantKind.DISPATCHER):
                ProjectWorkspace.create_new(source.path, name="Replacement")
        with acquire(workspace, **kwargs) as admitted:
            yield admitted

    def capture_pin(token, path, workspace, **kwargs):
        pinned.append((path, workspace))
        return pin(token, path, workspace, **kwargs)

    patch_share(monkeypatch, "operation", move_before_admission)
    monkeypatch.setattr(review_share, "operation", move_before_admission)
    monkeypatch.setattr(review_share, "_audio_file_response", capture_pin)
    url = _api(world, "viewer", endpoint)
    params = {"v": version} if endpoint == "daw/audio" else None
    headers = {"Range": "bytes=44-107"}
    stale = world.client.get(url, params=params, headers=headers)
    assert stale.status_code == 404, stale.text
    assert _error_code(stale) == "project_not_found"
    assert not pinned

    stream = PinnedFileResponse.__call__
    next_destination = tmp_path / "next"

    async def stream_with_lease_check(response, scope, receive, send):
        [(media_path, workspace)] = pinned
        assert workspace.path == moved
        assert media_path.is_relative_to(moved)
        with (
            pytest.raises(WorkspaceBusyError),
            exclusive_relocation(workspace, next_destination, timeout=0),
        ):
            pytest.fail("the response did not hold admission while streaming")
        await stream(response, scope, receive, send)

    monkeypatch.setattr(PinnedFileResponse, "__call__", stream_with_lease_check)
    fresh = world.client.get(url, params=params, headers=headers)
    assert fresh.status_code == 206, fresh.text
    assert fresh.content == audio[44:108]
    [(_, workspace)] = pinned
    with exclusive_relocation(workspace, next_destination, timeout=0):
        pass


def test_a_version_without_an_mp3_plays_its_wav(world):
    version = load_project(world.path).review.versions[0]
    mp3 = version_mp3_path(load_project(world.path), version.id)
    assert mp3 is not None
    mp3.unlink()
    for kind in ("premix", "review"):
        res = world.client.get(_api(world, "viewer", f"daw/audio?kind={kind}"))
        assert res.status_code == 200, res.text
        assert res.headers["content-type"] == "audio/wav"
        assert _sha256(res.content) == version.sha256


def test_a_review_mp3_outside_the_project_is_refused_not_replaced(world, tmp_path):
    outside = tmp_path / "outside.mp3"
    outside.write_bytes(b"not yours")
    mp3 = version_mp3_path(load_project(world.path), _version_id(world))
    assert mp3 is not None
    mp3.unlink()
    mp3.symlink_to(outside)
    for kind in ("premix", "review"):
        res = world.client.get(_api(world, "viewer", f"daw/audio?kind={kind}"))
        assert res.status_code == 400, res.text


def test_unpinned_audio_is_live_and_review_kind_honors_v_version_key(world, tmp_path):
    render_stems(world)
    _publish(world, "first mix")
    v1 = load_project(world.path).review.versions[-1]
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(world.path)
        follow = ShareService(ws).create(
            review_version_id=v1.id,
            capabilities=capabilities_for_role("viewer"),
            follow_latest=True,
        )["token"]
    v2_info = _publish(world, "second mix")
    assert v2_info["id"] != v1.id
    assert v2_info["sha256"] != v1.sha256

    for query, expected_sha in (
        (f"daw/audio?kind=premix&v={v1.id}", v2_info["sha256"]),
        (f"daw/audio?kind=premix&v={v2_info['id']}", v2_info["sha256"]),
        ("daw/audio?kind=premix", v2_info["sha256"]),
        (f"daw/audio?kind=review&v={v1.id}", _sha256(_published_mp3(world, v1.id))),
    ):
        res = world.client.get(f"/api/review/{follow}/{query}")
        assert res.status_code == 200, (query, res.text)
        assert _sha256(res.content) == expected_sha

    older = _published_mp3(world, v1.id)
    ranged = world.client.get(
        f"/api/review/{follow}/daw/audio",
        params={"kind": "review", "v": v1.id},
        headers={"Range": "bytes=44-107"},
    )
    assert ranged.status_code == 206
    assert ranged.content == older[44:108]

    for bad_v in ("../other", "a/b", "v1.wav", "", "x\\y"):
        res = world.client.get(
            f"/api/review/{follow}/daw/audio", params={"kind": "premix", "v": bad_v}
        )
        assert res.status_code == 404, (bad_v, res.status_code, res.text)
    unknown = world.client.get(f"/api/review/{follow}/daw/audio?kind=review&v=unknown-version")
    assert unknown.status_code == 404, unknown.text

    # Another project's version id must 404 (never cross-project).
    other = tmp_path / "other" / "episode.sharecut"
    other.parent.mkdir(parents=True)
    assert (
        world.client.get(f"/api/review/{follow}/daw/audio?kind=review&v=other-proj-v1").status_code
        == 404
    )

    # If v1's audio or record is removed, requesting ?v=<v1> must 404 — never silently serve v2.
    shutil.rmtree(version_audio_path(load_project(world.path), v1.id).parent)
    missing_file = world.client.get(f"/api/review/{follow}/daw/audio?kind=review&v={v1.id}")
    assert missing_file.status_code == 404, missing_file.text

    with write_grant(WriteGrantKind.DISPATCHER):
        proj = load_project(world.path)
        proj.review.versions = [ver for ver in proj.review.versions if ver.id != v1.id]
        save_project(proj, world.path)
    deleted_ver = world.client.get(f"/api/review/{follow}/daw/audio?kind=review&v={v1.id}")
    assert deleted_ver.status_code == 404, deleted_ver.text


def test_pinned_audio_rejects_mismatched_v_and_allows_matching_v(world):
    v1 = load_project(world.path).review.versions[0]
    v2 = _publish(world, "second mix")

    ok = world.client.get(_api(world, "viewer", f"daw/audio?kind=premix&v={v1.id}"))
    assert ok.status_code == 200, ok.text
    assert ok.content == _published_mp3(world, v1.id)

    for kind in ("premix", "review"):
        mismatch = world.client.get(_api(world, "viewer", f"daw/audio?kind={kind}&v={v2['id']}"))
        assert mismatch.status_code == 404, (kind, mismatch.status_code, mismatch.text)
        traversal = world.client.get(_api(world, "viewer", f"daw/audio?kind={kind}&v=../{v1.id}"))
        assert traversal.status_code == 404, (kind, traversal.status_code, traversal.text)


def test_live_editor_audio_preserves_live_premix_and_stem_cache_keys(world):
    render_stems(world)
    v1 = load_project(world.path).review.versions[0]
    premix = load_project(world.path).artifacts_dir() / "premix.wav"
    premix.write_bytes(premix.read_bytes() + b"\2\2" * 32)
    live_sha = _sha256(premix.read_bytes())
    assert live_sha != v1.sha256

    plain = world.client.get(_api(world, "editor", "daw/audio?kind=premix"))
    assert plain.status_code == 200
    assert _sha256(plain.content) == live_sha

    with_cache = world.client.get(_api(world, "editor", f"daw/audio?kind=premix&v={v1.id}"))
    assert with_cache.status_code == 200
    assert _sha256(with_cache.content) == live_sha

    bad = world.client.get(_api(world, "editor", "daw/audio?kind=premix&v=../escape"))
    assert bad.status_code == 404

    track = load_project(world.path).tracks[0].id
    # Live Editor stem requests send cache keys like "f-<hash>-loudnorm:0,eq:1"; must not 404 on v format.
    stem = world.client.get(
        _api(world, "editor", f"daw/audio?kind=stem&track_id={track}&v=f-abc123-loudnorm:0,eq:1")
    )
    assert (
        stem.status_code != 404
        or stem.headers.get("x-sharecut-error-code") != "review_version_not_found"
    )


def _seed_host_session(world: AlignedShareWorld) -> None:
    from podcast_mcp.services.session_sync import SessionSyncService, SyncCommand

    ws = ProjectWorkspace.open(world.path)
    svc = SessionSyncService(ws.project)
    svc.submit(
        SyncCommand(
            type="SetPlayhead",
            payload={"playhead_sec": 12.5, "selection": {"kind": "track", "track_id": "reference"}},
            client_id="host-browser-1",
            role="viewer",
            client_seq=1,
        )
    )
    svc.submit(
        SyncCommand(
            type="PresenceHeartbeat",
            payload={
                "label": "Host",
                "playhead_sec": 12.5,
                "meta": {
                    "display_name": "Host",
                    "selection": {"kind": "track", "track_id": "reference"},
                    "transport": {"playing": True, "playhead_sec": 12.5, "rate": 1.0},
                },
            },
            client_id="host-browser-1",
            role="viewer",
            client_seq=2,
        )
    )


def _session_snapshot(frames: list[dict[str, Any]]) -> dict[str, Any]:
    for frame in frames:
        if frame.get("plane") == "session" and frame.get("type") == "Snapshot":
            return frame["snapshot"]
    raise AssertionError("missing session Snapshot frame")


def _assert_host_client_stripped(client_row: dict[str, Any]) -> None:
    assert client_row.get("playhead_sec") is None, client_row
    meta = client_row.get("meta") or {}
    assert "selection" not in meta, meta
    assert "transport" not in meta, meta


def _host_playhead_arrived(playhead: float):
    def check(frame: dict[str, Any]) -> bool:
        if frame.get("plane") != "session":
            return False
        if (
            frame.get("type") == "PresenceDelta"
            and frame.get("author_client_id") == "host-browser-1"
        ):
            return (frame.get("changes") or {}).get("playhead_sec") == playhead
        if frame.get("type") == "Presence":
            return any(
                row.get("client_id") == "host-browser-1" and row.get("playhead_sec") == playhead
                for row in (frame.get("clients") or [])
            )
        return False

    return check


def test_frozen_ws_strips_host_live_presence_while_editor_receives_it(world):
    from podcast_mcp.services.session_sync import SessionSyncService, SyncCommand
    from test_share_tokens_on_the_wire import Tap

    _seed_host_session(world)
    with (
        world.client.websocket_connect(
            _api(world, "viewer", "daw/ws?client_id=vtab&name=Viewer")
        ) as v_ws,
        world.client.websocket_connect(
            _api(world, "editor", "daw/ws?client_id=etab&name=Editor")
        ) as e_ws,
    ):
        v_tap = Tap(v_ws)
        e_tap = Tap(e_ws)
        v_tap.until(
            "viewer document hello", lambda f: _is_document(f) and f.get("type") == "Snapshot"
        )
        e_tap.until(
            "editor document hello", lambda f: _is_document(f) and f.get("type") == "Snapshot"
        )

        v_snap = _session_snapshot(v_tap.seen)
        assert v_snap.get("playhead_sec") is None
        assert v_snap.get("selection") is None
        assert v_snap.get("agent_selection_seq") == 0
        v_host = next(c for c in v_snap["clients"] if c["client_id"] == "host-browser-1")
        _assert_host_client_stripped(v_host)
        assert (v_host.get("meta") or {}).get("display_name") == "Host"

        e_snap = _session_snapshot(e_tap.seen)
        assert e_snap["playhead_sec"] == 12.5
        assert e_snap["selection"] == {"kind": "track", "track_id": "reference"}
        e_host = next(c for c in e_snap["clients"] if c["client_id"] == "host-browser-1")
        assert e_host["playhead_sec"] == 12.5
        assert (e_host.get("meta") or {}).get("selection") == {
            "kind": "track",
            "track_id": "reference",
        }
        assert ((e_host.get("meta") or {}).get("transport") or {}).get("playhead_sec") == 12.5

        # Wait for the initial join roster fan-out so subsequent heartbeats emit PresenceDelta.
        e_tap.until(
            "editor initial roster",
            lambda f: f.get("plane") == "session" and f.get("type") == "Presence",
        )
        v_tap.until(
            "viewer initial roster",
            lambda f: f.get("plane") == "session" and f.get("type") == "Presence",
        )

        # Frozen guest sends its own presence, and host sends live playhead/selection updates.
        v_ws.send_json({"type": "Presence", "client_seq": 2, "playhead_sec": 5.5})
        svc = SessionSyncService(ProjectWorkspace.open(world.path).project)
        svc.submit(
            SyncCommand(
                type="SetPlayhead",
                payload={"playhead_sec": 33.0, "selection": {"kind": "track", "track_id": "guest"}},
                client_id="host-browser-1",
                role="viewer",
                client_seq=3,
            )
        )
        svc.submit(
            SyncCommand(
                type="PresenceHeartbeat",
                payload={
                    "label": "Host",
                    "playhead_sec": 25.0,
                    "meta": {
                        "display_name": "Host",
                        "selection": {"kind": "track", "track_id": "guest"},
                        "transport": {"playing": False, "playhead_sec": 25.0, "rate": 1.0},
                    },
                },
                client_id="host-browser-1",
                role="viewer",
                client_seq=4,
            )
        )

        e_applied = e_tap.until(
            "editor Applied 33.0",
            lambda f: (
                f.get("plane") == "session"
                and f.get("type") == "Applied"
                and (f.get("snapshot") or {}).get("playhead_sec") == 33.0
            ),
        )
        assert e_applied["snapshot"]["selection"] == {"kind": "track", "track_id": "guest"}
        e_tap.until("editor host presence 25.0", _host_playhead_arrived(25.0))

        # Viewer receives the same Applied sequence without host playhead_sec/selection.
        v_applied = v_tap.until(
            "viewer Applied",
            lambda f: (
                f.get("plane") == "session"
                and f.get("type") == "Applied"
                and f.get("server_seq") == e_applied["server_seq"]
            ),
        )
        assert v_applied["snapshot"].get("playhead_sec") is None
        assert v_applied["snapshot"].get("selection") is None
        assert "playhead_sec" not in ((v_applied.get("command") or {}).get("payload") or {})
        assert "selection" not in ((v_applied.get("command") or {}).get("payload") or {})

        # Wait until the editor peer sees the viewer's own playhead committed, then send RosterRequest.
        e_tap.until(
            "viewer own presence committed on peer",
            lambda f: (
                f.get("plane") == "session"
                and (
                    (
                        f.get("type") == "PresenceDelta"
                        and str(f.get("author_client_id") or "").endswith("-vtab")
                        and (f.get("changes") or {}).get("playhead_sec") == 5.5
                    )
                    or (
                        f.get("type") == "Presence"
                        and any(
                            str(c.get("client_id") or "").endswith("-vtab")
                            and c.get("playhead_sec") == 5.5
                            for c in (f.get("clients") or [])
                        )
                    )
                )
            ),
        )
        v_ws.send_json({"type": "RosterRequest"})
        v_tap.until(
            "viewer RosterRequest reply",
            lambda f: (
                f.get("plane") == "session"
                and f.get("type") == "Presence"
                and any(
                    str(c.get("client_id") or "").endswith("-vtab") and c.get("playhead_sec") == 5.5
                    for c in (f.get("clients") or [])
                )
            ),
        )
        for frame in v_tap.seen:
            if frame.get("plane") != "session":
                continue
            if (
                frame.get("type") == "PresenceDelta"
                and frame.get("author_client_id") == "host-browser-1"
            ):
                changes = frame.get("changes") or {}
                assert "playhead_sec" not in changes
                assert "selection" not in (changes.get("meta") or {})
                assert "transport" not in (changes.get("meta") or {})
            elif frame.get("type") == "Presence":
                for row in frame.get("clients") or []:
                    if row.get("client_id") == "host-browser-1":
                        _assert_host_client_stripped(row)


def test_frozen_workspace_refresh_refuses_a_reused_path(world, tmp_path):
    old = ProjectWorkspace.open(world.path)
    source = old.project.workspace_ref
    assert source is not None
    row = {
        "capabilities": capabilities_for_role("viewer"),
        "review_version_id": _version_id(world),
        "follow_latest": False,
    }
    state = ShareFrozenState(row, old)
    assert state.is_frozen()

    dest = tmp_path / "relocated"
    with exclusive_relocation(source, dest) as relocation:
        source.path.rename(dest)
        with relocation.episode_at(dest):
            pass
    with write_grant(WriteGrantKind.DISPATCHER):
        replacement = ProjectWorkspace.create_new(source.path, name="Replacement")
    assert state.is_frozen()
    retired = replacement.path.with_name(RETIRED_PROJECT_FILENAME)
    original = replacement.path.read_bytes()
    replacement.path.rename(retired)

    assert state.is_frozen()
    with pytest.raises(StaleWorkspaceError):
        frozen_snapshot_for(row, old)
    assert retired.read_bytes() == original
    assert not replacement.path.exists()


def test_follow_latest_ws_stays_live_across_publish_without_reconnect(world):
    from podcast_mcp.services.session_sync import SessionSyncService, SyncCommand
    from test_share_tokens_on_the_wire import Tap, _playhead_of

    _seed_host_session(world)
    v1 = _version_id(world)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(world.path)
        follow = ShareService(ws).create(
            review_version_id=v1,
            capabilities=capabilities_for_role("viewer"),
            follow_latest=True,
        )["token"]

    with world.client.websocket_connect(
        f"/api/review/{follow}/daw/ws?client_id=dyn&name=Guest"
    ) as sock:
        tap = Tap(sock)
        tap.until("live document hello", lambda f: _is_document(f) and f.get("type") == "Snapshot")
        initial_snap = _session_snapshot(tap.seen)
        assert initial_snap["playhead_sec"] == 12.5

        _cut(world, UNCLE)
        tap.until(
            "live document Applied delta/patch",
            lambda f: (
                _is_document(f)
                and f.get("type") == "Applied"
                and any(k in (f.get("snapshot") or {}) for k in ("patch", "delta", "project"))
            ),
        )

        # Publishing v2 (with timeline.json) keeps an unpinned follow-latest link live.
        _publish(world, "published v2")
        seen_after_publish = len(tap.seen)

        _cut(world, MOODY)
        tap.until(
            "live document Applied after publish",
            lambda f: (
                f in tap.seen[seen_after_publish:]
                and _is_document(f)
                and f.get("type") == "Applied"
                and any(k in (f.get("snapshot") or {}) for k in ("patch", "delta", "project"))
            ),
        )

        svc = SessionSyncService(ProjectWorkspace.open(world.path).project)
        applied_res = svc.submit(
            SyncCommand(
                type="SetPlayhead",
                payload={
                    "playhead_sec": 44.0,
                    "selection": {"kind": "track", "track_id": "reference"},
                },
                client_id="host-browser-1",
                role="viewer",
                client_seq=3,
            )
        )
        applied_frame = tap.until(
            "live Applied 44.0",
            lambda f: (
                f.get("plane") == "session"
                and f.get("type") == "Applied"
                and f.get("server_seq") == applied_res["server_seq"]
            ),
        )
        assert applied_frame["snapshot"].get("playhead_sec") == 44.0
        assert applied_frame["snapshot"].get("selection") == {
            "kind": "track",
            "track_id": "reference",
        }

        sock.send_json({"type": "RosterRequest"})
        host_at_44 = _playhead_of("host-browser-1", 44.0)
        roster_frame = tap.until(
            "live RosterRequest reply",
            lambda f: f.get("plane") == "session" and f.get("type") == "Presence" and host_at_44(f),
        )
        host_row = next(c for c in roster_frame["clients"] if c["client_id"] == "host-browser-1")
        assert host_row.get("playhead_sec") == 44.0


def test_editor_guest_receives_rebuilding_flag_over_http_and_ws_while_frozen_guests_stay_unchanged(
    world, monkeypatch
):
    import threading
    import time

    from podcast_mcp.services.jobs import shared_job_manager

    entered = threading.Event()
    release = threading.Event()

    def fake_preview(
        self, *, rerender=True, progress=None, cancel_check=None, defer_reconcile=False
    ):
        entered.set()
        release.wait(timeout=5)
        return {"ok": True}

    monkeypatch.setattr(
        "podcast_mcp.services.pipeline.PipelineService.render_preview", fake_preview
    )

    def _premix_of(frame: dict[str, Any]) -> dict[str, Any] | None:
        if not _is_document(frame):
            return None
        snap = frame.get("snapshot") or {}
        proj = snap.get("project")
        if isinstance(proj, dict):
            premix = (proj.get("render_status") or {}).get("premix")
            return premix if isinstance(premix, dict) else None
        delta = snap.get("delta")
        if isinstance(delta, dict):
            for op in delta.get("operations") or ():
                if op.get("section") == "render_status" and isinstance(op.get("value"), dict):
                    premix = op["value"].get("premix")
                    if isinstance(premix, dict):
                        return premix
        return None

    def _rebuilding_is(frame: dict[str, Any], value: bool) -> bool:
        premix = _premix_of(frame)
        return premix is not None and premix.get("rebuilding") is value

    with world.client.websocket_connect(_api(world, "editor", "daw/ws")) as socket:
        _frames_until(socket, lambda f: _is_document(f) and "snapshot" in f)
        job = shared_job_manager().start_render_preview(world.path)
        try:
            assert entered.wait(timeout=5)
            started_frames = _frames_until(socket, lambda f: _rebuilding_is(f, True))
            pushed = _premix_of(started_frames[-1])
            assert pushed is not None
            assert pushed["rebuilding"] is True
            assert pushed["rebuilding_until"] > time.time()

            for phase in ("clips", "full"):
                editor_premix = _project(world, "editor", phase)["render_status"]["premix"]
                assert editor_premix["rebuilding"] is True
                assert editor_premix["rebuilding_until"] > time.time()

            for role in ("viewer", "commenter"):
                frozen_premix = _project(world, role, "clips")["render_status"]["premix"]
                assert frozen_premix["rebuilding"] is False
                assert "rebuilding_until" not in frozen_premix
        finally:
            release.set()

        shared_job_manager().wait(job, timeout=5)
        ended_frames = _frames_until(socket, lambda f: _rebuilding_is(f, False))
        ended = _premix_of(ended_frames[-1])
        assert ended is not None
        assert ended["rebuilding"] is False
        assert "rebuilding_until" not in ended
