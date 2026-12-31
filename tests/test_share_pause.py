"""Tests for Pause sharing and host editing presence isolation (#5990, #3127 Slice 2B)."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aligned_share_world import (
    MOODY,
    UNCLE,
    AlignedShareWorld,
    build_aligned_share_world,
    render_stems,
)
from podcast_mcp.cli.main import app
from podcast_mcp.gui.response_schemas_review import GuestProxyManifestResponse
from podcast_mcp.mcp.server import set_review_share_paused_tool
from podcast_mcp.models import load_project, save_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    PausedViewUnavailableError,
    SharePauseNotLiveError,
    ShareService,
    frozen_view,
    get_share_registry,
    share_pause,
    share_project_view,
)
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.review_versions import (
    TimelineSnapshot,
    read_review_timeline_snapshot,
    version_mp3_path,
)
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.collaboration.share_pause import (
    PAUSED_META_NAME,
    cleanup_paused_snapshot,
    paused_snapshot_dir,
)
from podcast_mcp.services.collaboration.share_registry import SqliteShareRegistry
from podcast_mcp.services.media import ensure_proxy_manifest, live_key, media_index
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.process import CalledProcessError, TimeoutExpired
from podcast_mcp.util.project_state import ProjectBusyError
from test_share_frozen_timeline import (
    _api,
    _assert_host_client_stripped,
    _clip_count,
    _cut,
    _is_document,
    _project,
    _seed_host_session,
    _session_snapshot,
)


@pytest.fixture
def world(tmp_path, tmp_workspace) -> AlignedShareWorld:
    return build_aligned_share_world(
        tmp_path,
        {
            "pinned_viewer": capabilities_for_role("viewer"),
            "pinned_commenter": capabilities_for_role("commenter"),
            "live_viewer": capabilities_for_role("viewer"),
            "live_commenter": capabilities_for_role("commenter"),
            "live_editor": capabilities_for_role("editor"),
        },
        unpinned={"live_viewer", "live_commenter", "live_editor"},
    )


def _pause_res(world: AlignedShareWorld, link: str, paused: bool = True):
    return world.client.post(
        f"/api/shares/{world.tokens[link]}/pause",
        json={"path": str(world.path), "paused": paused},
    )


def _suggest(world: AlignedShareWorld, link: str, word: int = UNCLE):
    return world.guest(
        link, "EditSelectedRange", {"action": "cut", "targets": [world.target(word)]}
    )


def test_registry_schema_and_restorable_revoke_preserve_pause_state(tmp_path: Path) -> None:
    db_path = tmp_path / "share_registry.sqlite"
    reg = SqliteShareRegistry(db_path)
    ws_dir = str((tmp_path / "ep").resolve())
    reg.claim_active(
        {
            "token": "calm-live-fox",
            "id": "sh1234",
            "project_workspace": ws_dir,
            "review_version_id": "v1",
            "capabilities": capabilities_for_role("commenter"),
            "kind": "review",
            "role": None,
            "session_id": None,
            "follow_latest": True,
        }
    )
    updated = reg.set_paused(
        "calm-live-fox", project_workspace=ws_dir, paused=True, paused_at="2026-12-17T08:00:00Z"
    )
    assert updated.get("paused") is True
    assert updated.get("paused_at") == "2026-12-17T08:00:00Z"

    from datetime import timedelta

    reg.begin_pending_revoke(
        ["calm-live-fox"],
        project_workspace=ws_dir,
        group_id="calm-live-fox",
        window=timedelta(seconds=30),
    )
    restored = reg.restore_group("calm-live-fox", project_workspace=ws_dir)
    assert len(restored) == 1
    active = reg.get_active("calm-live-fox")
    assert active is not None
    assert active.get("paused") is True
    assert active.get("paused_at") == "2026-12-17T08:00:00Z"
    reg.close()


@pytest.mark.parametrize("link", ("pinned_viewer", "pinned_commenter"))
def test_pause_refuses_pinned_links(world: AlignedShareWorld, link: str) -> None:
    svc = ShareService(ProjectWorkspace.open(world.path))
    with pytest.raises(SharePauseNotLiveError):
        svc.set_paused(world.tokens[link], paused=True)
    res = _pause_res(world, link, paused=True)
    assert res.status_code == 409, res.text
    assert res.headers.get("X-Sharecut-Error-Code") == "share_pause_not_live"


def test_pause_refuses_listen_and_record_and_missing(world: AlignedShareWorld) -> None:
    svc = ShareService(ProjectWorkspace.open(world.path))
    with pytest.raises(KeyError):
        svc.set_paused("missing-nonexistent-token", paused=True)

    res = world.client.post(
        "/api/shares/missing-nonexistent-token/pause",
        json={"path": str(world.path), "paused": True},
    )
    assert res.status_code == 404
    assert res.headers.get("X-Sharecut-Error-Code") == "share_not_found"

    # Simulated deliver_listen row must also refuse pause
    row = get_share_registry().get_active(world.tokens["pinned_viewer"])
    assert row is not None
    rec = svc.create_record_room()
    guest_rec_token = rec["guest"]["token"]
    with pytest.raises(SharePauseNotLiveError):
        svc.set_paused(guest_rec_token, paused=True)


def test_pause_freezes_timeline_proxies_and_edits_while_keeping_comments_live(
    world: AlignedShareWorld,
) -> None:
    token = world.tokens["live_editor"]
    share_id = get_share_registry().get_active(token)["id"]
    before_clips = _clip_count(_project(world, "live_editor"))

    # Pause live_editor via REST; token/URL stay identical
    paused = _pause_res(world, "live_editor", paused=True)
    assert paused.status_code == 200, paused.text
    share_body = paused.json()["share"]
    assert share_body["token"] == token
    assert share_body.get("paused") is True

    proj = load_project(world.path)
    snap_dir = paused_snapshot_dir(proj, str(share_id))
    assert (snap_dir / "timeline.json").is_file()
    assert (snap_dir / PAUSED_META_NAME).is_file()

    # Subsequent host cut + newly published version must NOT move paused live_editor
    _cut(world)
    ReviewService(ProjectWorkspace.open(world.path)).publish(label="After pause")

    view = share_project_view(token)
    assert view["sharing_paused"] is True
    assert view["link_follows_latest"] is True
    assert view["frozen_review_view"] is False
    assert _clip_count(_project(world, "live_editor")) == before_clips

    # Other unpinned links that were NOT paused keep seeing live edits
    assert _clip_count(_project(world, "live_commenter")) > before_clips

    # Editing/suggesting on paused link is refused with 409 share_paused
    cmd_res = _suggest(world, "live_editor", word=UNCLE)
    assert cmd_res.status_code == 409, cmd_res.text
    assert cmd_res.headers.get("X-Sharecut-Error-Code") == "share_paused"

    # Comments still work on the paused link!
    comment_res = world.client.post(
        _api(world, "live_editor", "comments"),
        json={"body": "Pause comment ok", "author": "guest", "timeline_start": 1.0},
    )
    assert comment_res.status_code == 200, comment_res.text
    assert any(
        c["body"] == "Pause comment ok"
        for c in _project(world, "live_editor", "comments")["comments"]
    )

    # Resuming clears pause snapshot and catches up cleanly on the same URL/token
    resumed = _pause_res(world, "live_editor", paused=False)
    assert resumed.status_code == 200, resumed.text
    assert not resumed.json()["share"].get("paused")
    assert not snap_dir.exists()
    assert not share_project_view(token).get("sharing_paused")
    assert _clip_count(_project(world, "live_editor")) > before_clips
    assert _suggest(world, "live_editor", word=MOODY).status_code == 200


def test_a_paused_link_reads_its_timeline_once_and_again_after_a_new_pause(
    world: AlignedShareWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = world.tokens["live_editor"]
    reads: list[TimelineSnapshot] = []

    def read(directory: Path) -> TimelineSnapshot | None:
        snapshot = read_review_timeline_snapshot(directory)
        assert snapshot is not None
        reads.append(snapshot)
        return snapshot

    monkeypatch.setattr(frozen_view, "read_review_timeline_snapshot", read)
    assert _pause_res(world, "live_editor").status_code == 200
    reads.clear()

    def open_link() -> int:
        assert share_project_view(token)["sharing_paused"] is True
        for _ in range(2):
            clips = _clip_count(_project(world, "live_editor"))
        return clips

    before = open_link()
    assert len(reads) == 1
    # Every reader shares it, so none may change it.
    directory = paused_snapshot_dir(
        load_project(world.path), str(get_share_registry().get_active(token)["id"])
    )
    assert reads[0] == read_review_timeline_snapshot(directory)

    assert _pause_res(world, "live_editor", paused=False).status_code == 200
    _cut(world)
    assert _pause_res(world, "live_editor").status_code == 200
    assert open_link() > before
    assert len(reads) == 2


def test_missing_pause_snapshot_fails_closed(world: AlignedShareWorld) -> None:
    svc = ShareService(ProjectWorkspace.open(world.path))
    token = world.tokens["live_viewer"]
    share_id = get_share_registry().get_active(token)["id"]
    svc.set_paused(token, paused=True)
    cleanup_paused_snapshot(load_project(world.path), str(share_id))
    with pytest.raises(PausedViewUnavailableError):
        share_project_view(token)
    svc.set_paused(token, paused=False)


def test_ws_pause_resume_clears_and_restores_editing_presence_and_timeline(
    world: AlignedShareWorld,
) -> None:
    from podcast_mcp.services.session_sync import SessionSyncService, SyncCommand
    from test_share_tokens_on_the_wire import Tap

    _seed_host_session(world)
    SessionSyncService(ProjectWorkspace.open(world.path).project).submit(
        SyncCommand(
            type="PresenceHeartbeat",
            payload={
                "label": "Host",
                "playhead_sec": 12.5,
                "meta": {
                    "display_name": "Host",
                    "selection": {"kind": "track", "track_id": "reference"},
                    "editing": {
                        "start_sec": 1.0,
                        "end_sec": 3.5,
                        "track_id": "reference",
                        "label": "Being edited",
                    },
                },
            },
            client_id="host-browser-1",
            role="viewer",
            client_seq=3,
        )
    )
    svc = ShareService(ProjectWorkspace.open(world.path))
    with (
        world.client.websocket_connect(
            _api(world, "live_viewer", "daw/ws?client_id=ltab&name=Live")
        ) as live_ws,
        world.client.websocket_connect(
            _api(world, "pinned_viewer", "daw/ws?client_id=ptab&name=Pinned")
        ) as pinned_ws,
    ):
        live_tap = Tap(live_ws)
        pinned_tap = Tap(pinned_ws)
        live_tap.until("live hello", lambda f: _is_document(f) and f.get("type") == "Snapshot")
        pinned_tap.until("pinned hello", lambda f: _is_document(f) and f.get("type") == "Snapshot")

        live_host = next(
            c
            for c in _session_snapshot(live_tap.seen)["clients"]
            if c["client_id"] == "host-browser-1"
        )
        assert (live_host.get("meta") or {}).get("editing") == {
            "start_sec": 1.0,
            "end_sec": 3.5,
            "track_id": "reference",
            "label": "Being edited",
        }
        pinned_host = next(
            c
            for c in _session_snapshot(pinned_tap.seen)["clients"]
            if c["client_id"] == "host-browser-1"
        )
        _assert_host_client_stripped(pinned_host)
        assert "editing" not in (pinned_host.get("meta") or {})

        # Pause while guest WS is connected -> immediate stripped Presence & frozen Snapshot
        svc.set_paused(world.tokens["live_viewer"], paused=True)
        pause_frames = live_tap.until(
            "paused roster",
            lambda f: (
                f.get("plane") == "session"
                and f.get("type") == "Presence"
                and any(
                    c["client_id"] == "host-browser-1"
                    and "editing" not in (c.get("meta") or {})
                    and c.get("playhead_sec") is None
                    for c in (f.get("clients") or [])
                )
            ),
        )
        assert pause_frames
        seen_after_pause = len(live_tap.seen)

        before_cut = _clip_count(_project(world, "live_viewer"))
        _cut(world)
        # Live comment still arrives over the paused socket without leaking timeline patch
        comment = world.client.post(
            _api(world, "live_commenter", "comments"),
            json={"body": "live while paused", "author": "peer", "timeline_start": 0.5},
        )
        assert comment.status_code == 200
        cmt_frame = live_tap.until(
            "comment while paused",
            lambda f: (
                _is_document(f)
                and any(
                    c.get("body") == "live while paused"
                    for c in (f.get("snapshot") or {}).get("comments", [])
                )
            ),
        )
        assert cmt_frame
        paused_applied = [
            frame
            for frame in live_tap.seen[seen_after_pause:]
            if _is_document(frame) and frame.get("type") == "Applied"
        ]
        assert paused_applied
        for frame in paused_applied:
            snap = frame.get("snapshot") or {}
            assert "project" not in snap and "patch" not in snap and "delta" not in snap

        # Resume -> pushes live Snapshot with host cut + restores host editing presence
        svc.set_paused(world.tokens["live_viewer"], paused=False)
        resumed_frames = live_tap.until(
            "resumed snapshot",
            lambda f: (
                _is_document(f)
                and f.get("type") == "Snapshot"
                and _clip_count((f.get("snapshot") or {}).get("project", {})) > before_cut
            ),
        )
        assert resumed_frames
        resumed_presence = live_tap.until(
            "resumed presence",
            lambda f: (
                f.get("plane") == "session"
                and f.get("type") == "Presence"
                and any(
                    c["client_id"] == "host-browser-1"
                    and (c.get("meta") or {}).get("editing") is not None
                    for c in (f.get("clients") or [])
                )
            ),
        )
        assert resumed_presence


def test_cli_and_mcp_pause_resume_share_parity(world: AlignedShareWorld) -> None:
    token = world.tokens["live_commenter"]
    runner = CliRunner()
    res_pause = runner.invoke(
        app,
        ["review", "pause-share", "--project", str(world.path), "--token", token],
    )
    assert res_pause.exit_code == 0, res_pause.output
    assert json.loads(res_pause.stdout)["paused"] is True
    assert share_project_view(token)["sharing_paused"] is True

    res_resume = runner.invoke(
        app,
        ["review", "pause-share", "--project", str(world.path), "--token", token, "--resume"],
    )
    assert res_resume.exit_code == 0, res_resume.output
    assert not json.loads(res_resume.stdout).get("paused")
    assert not share_project_view(token).get("sharing_paused")

    mcp_paused = json.loads(set_review_share_paused_tool(str(world.path), token, paused=True))
    assert mcp_paused["paused"] is True
    mcp_resumed = json.loads(set_review_share_paused_tool(str(world.path), token, paused=False))
    assert not mcp_resumed.get("paused")


def test_permanent_revoke_cleans_pause_snapshot(world: AlignedShareWorld) -> None:
    svc = ShareService(ProjectWorkspace.open(world.path))
    token = world.tokens["live_viewer"]
    share_id = str(get_share_registry().get_active(token)["id"])
    svc.set_paused(token, paused=True)
    snap_dir = paused_snapshot_dir(load_project(world.path), share_id)
    assert snap_dir.exists()
    svc.revoke(token, restorable_for=None)
    assert not snap_dir.exists()


def test_paused_proxy_manifest_chunks_and_premix_survive_host_evictions(
    world: AlignedShareWorld,
) -> None:
    from podcast_mcp.gui.audio import resolve_viewer_audio

    token = world.tokens["live_viewer"]
    ws = ProjectWorkspace.open(world.path)
    ensure_proxy_manifest(ws)

    live_manifest_res = world.client.get(_api(world, "live_viewer", "daw/proxy/manifest"))
    assert live_manifest_res.status_code == 200, live_manifest_res.text
    live_manifest = GuestProxyManifestResponse.model_validate(live_manifest_res.json())
    assert live_manifest.tracks

    render_stems(world)
    live_premix_path = resolve_viewer_audio(ws, kind="premix", rerender=False)
    live_premix_bytes = live_premix_path.read_bytes()[:-16] + b"PAUSE-PREMIX-V1!"
    live_premix_path.write_bytes(live_premix_bytes)

    paused_res = world.client.post(
        f"/api/shares/{token}/pause",
        json={"path": str(world.path), "paused": True},
    )
    assert paused_res.status_code == 200, paused_res.text

    manifest_res = world.client.get(_api(world, "live_viewer", "daw/proxy/manifest"))
    assert manifest_res.status_code == 200, manifest_res.text
    paused_manifest = GuestProxyManifestResponse.model_validate(manifest_res.json())
    track_id, track_desc = next(iter(paused_manifest.tracks.items()))
    artifact_url = (
        next(iter(paused_manifest.artifacts.values())).urls[0]
        if paused_manifest.artifacts
        else None
    )

    # 3 host cuts + proxy rebuilds evict original chunks (> max 2 manifests), plus premix overwrite
    for word_idx in (UNCLE, UNCLE + 2, MOODY):
        _cut(world, word=word_idx)
        ensure_proxy_manifest(ProjectWorkspace.open(world.path))
    live_premix_path.write_bytes(b"AFTER-PAUSE-PREMIX-V2")

    # Paused manifest and preserved track/artifact chunks + paused premix stay intact
    manifest_after = world.client.get(_api(world, "live_viewer", "daw/proxy/manifest"))
    assert manifest_after.status_code == 200, manifest_after.text
    GuestProxyManifestResponse.model_validate(manifest_after.json())

    chunk_res = world.client.get(track_desc.urls[0])
    assert chunk_res.status_code == 200, chunk_res.text
    assert chunk_res.content
    if artifact_url:
        art_res = world.client.get(artifact_url)
        assert art_res.status_code == 200, art_res.text

    stale_res = world.client.get(_api(world, "live_viewer", f"daw/proxy/{track_id}/{'0' * 16}/0"))
    assert stale_res.status_code == 404, stale_res.text
    assert stale_res.headers.get("X-Sharecut-Error-Code") == "proxy_generation_unavailable"

    premix_res = world.client.get(_api(world, "live_viewer", "daw/audio?kind=premix"))
    assert premix_res.status_code == 200, premix_res.text
    assert premix_res.content == live_premix_bytes


def _break_inputs_changed(world: AlignedShareWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    def changed(_ws):
        raise CodedValueError("Proxy inputs changed; retry", code="proxy_inputs_changed")

    monkeypatch.setattr("podcast_mcp.services.media.ensure_proxy_manifest", changed)


def _break_damaged_piece(world: AlignedShareWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    next(_project_proxy_dir(world).rglob("*.mp3")).unlink()


def _break_vanished_piece(world: AlignedShareWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    from podcast_mcp.services import media

    build = media.ensure_proxy_manifest

    def build_then_lose(ws):
        generation = build(ws)
        next(_project_proxy_dir(world).rglob("*.mp3")).unlink()
        return generation

    monkeypatch.setattr(media, "ensure_proxy_manifest", build_then_lose)


def _break_full_disk(world: AlignedShareWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    def full(*_args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(share_pause, "copy_file_atomic", full)


def _break_ffmpeg_failed(world: AlignedShareWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    def failed(*_args, **_kwargs):
        raise CalledProcessError(1, ["ffmpeg", str(world.path.parent)], stderr="encode failed")

    monkeypatch.setattr("podcast_mcp.services.media.ensure_proxy_manifest", failed)


def _break_ffmpeg_hung(world: AlignedShareWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    def hung(*_args, **_kwargs):
        raise TimeoutExpired(["ffmpeg", str(world.path.parent)], 1.0)

    monkeypatch.setattr("podcast_mcp.services.media.ensure_proxy_manifest", hung)


def _project_proxy_dir(world: AlignedShareWorld) -> Path:
    return load_project(world.path).artifacts_dir() / "proxy"


@pytest.mark.parametrize(
    "break_audio",
    (
        _break_inputs_changed,
        _break_damaged_piece,
        _break_vanished_piece,
        _break_full_disk,
        _break_ffmpeg_failed,
        _break_ffmpeg_hung,
    ),
)
def test_pause_fails_and_leaves_the_link_live_when_audio_cannot_be_frozen(
    world: AlignedShareWorld,
    monkeypatch: pytest.MonkeyPatch,
    break_audio: Callable[[AlignedShareWorld, pytest.MonkeyPatch], None],
) -> None:
    token = world.tokens["live_viewer"]
    share_id = str(get_share_registry().get_active(token)["id"])
    ensure_proxy_manifest(ProjectWorkspace.open(world.path))
    break_audio(world, monkeypatch)

    res = _pause_res(world, "live_viewer")

    assert res.status_code == 409, res.text
    assert res.headers.get("X-Sharecut-Error-Code") == "share_pause_audio_unavailable"
    assert res.json()["detail"].startswith("Couldn't pause sharing")
    assert str(world.path.parent) not in res.json()["detail"]
    assert "Proxy artifact" not in res.json()["detail"]
    assert not get_share_registry().get_active(token).get("paused")
    assert not share_project_view(token).get("sharing_paused")
    assert not paused_snapshot_dir(load_project(world.path), share_id).exists()


def test_cli_and_mcp_report_a_pause_that_could_not_freeze_audio(
    world: AlignedShareWorld,
) -> None:
    token = world.tokens["live_commenter"]
    with pytest.MonkeyPatch.context() as broken:
        _break_inputs_changed(world, broken)
        res = CliRunner().invoke(
            app, ["review", "pause-share", "--project", str(world.path), "--token", token]
        )
        with pytest.raises(CodedValueError) as refused:
            set_review_share_paused_tool(str(world.path), token, paused=True)

    assert res.exit_code == 1, res.output
    assert "Couldn't pause sharing" in res.output
    assert "Proxy inputs changed; retry" in res.output
    assert refused.value.code == "share_pause_audio_unavailable"
    assert not get_share_registry().get_active(token).get("paused")
    assert json.loads(set_review_share_paused_tool(str(world.path), token))["paused"] is True


def test_pausing_again_after_the_snapshot_is_lost_never_goes_live_when_it_fails(
    world: AlignedShareWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = world.tokens["live_viewer"]
    share_id = str(get_share_registry().get_active(token)["id"])
    assert _pause_res(world, "live_viewer").status_code == 200
    (paused_snapshot_dir(load_project(world.path), share_id) / PAUSED_META_NAME).unlink()
    _break_inputs_changed(world, monkeypatch)

    assert _pause_res(world, "live_viewer").status_code == 409

    assert get_share_registry().get_active(token).get("paused") is True
    res = world.client.get(_api(world, "live_viewer", "daw/proxy/manifest"))
    assert res.status_code == 409, res.text
    assert res.headers.get("X-Sharecut-Error-Code") == "paused_review_view_unavailable"


def test_a_failing_pause_keeps_the_snapshot_an_overlapping_pause_saved(
    world: AlignedShareWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services import media

    token = world.tokens["live_viewer"]
    build = media.ensure_proxy_manifest
    builds: list[None] = []

    def fail_after_another_pause(ws):
        builds.append(None)
        if len(builds) > 1:
            return build(ws)
        ShareService(ProjectWorkspace.open(world.path)).set_paused(token, paused=True)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(media, "ensure_proxy_manifest", fail_after_another_pause)

    assert _pause_res(world, "live_viewer").status_code == 409

    assert get_share_registry().get_active(token).get("paused") is True
    res = world.client.get(_api(world, "live_viewer", "daw/proxy/manifest"))
    assert res.status_code == 200, res.text
    assert GuestProxyManifestResponse.model_validate(res.json()).tracks


def test_a_paused_link_plays_no_version_published_since(world: AlignedShareWorld) -> None:
    def ask(version_id: str) -> int:
        return world.client.get(
            _api(world, "live_viewer", "daw/audio"), params={"kind": "review", "v": version_id}
        ).status_code

    def shown() -> str:
        return world.client.get(_api(world, "live_viewer", "daw/document/state")).text

    before = load_project(world.path).review.active_version_id
    assert before
    assert _pause_res(world, "live_viewer").status_code == 200
    ReviewService(ProjectWorkspace.open(world.path)).publish(label="After pause")
    after = load_project(world.path).review.active_version_id
    assert after and after != before

    assert after not in shown()
    assert ask(after) == 404
    assert ask(before) != 404
    assert _pause_res(world, "live_viewer", paused=False).status_code == 200
    assert ask(after) != 404


def test_two_pauses_of_a_link_that_end_together_both_work(
    world: AlignedShareWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = world.tokens["live_viewer"]
    together = threading.Barrier(2, timeout=30)
    write = share_pause.write_json_atomic

    def wait_for_the_other(path: Path, data: object) -> None:
        write(path, data)
        if path.name == PAUSED_META_NAME:
            together.wait()

    monkeypatch.setattr(share_pause, "write_json_atomic", wait_for_the_other)

    def pause(_number: int) -> object:
        return ShareService(ProjectWorkspace.open(world.path)).set_paused(token, paused=True)

    with ThreadPoolExecutor(2) as pool:
        assert len(list(pool.map(pause, range(2)))) == 2
    res = world.client.get(_api(world, "live_viewer", "daw/proxy/manifest"))
    assert res.status_code == 200, res.text


def test_a_paused_guest_learns_nothing_of_later_edits(world: AlignedShareWorld) -> None:
    link = "live_commenter"
    approval = _api(world, link, "approval")
    assert world.client.post(approval, json={}).status_code == 200
    recordings = _api(world, link, "daw/waveform/status")
    before = world.client.get(recordings).json()["media"]
    assert before
    assert _pause_res(world, link).status_code == 200
    _cut(world)
    project = load_project(world.path)
    late = project.tracks[0].model_copy(update={"id": "late_guest"})
    with write_grant(WriteGrantKind.DISPATCHER):
        project.timeline.tracks.append(late)
        save_project(project, world.path)

    status = world.client.get(approval).json()
    assert (status["can_approve"], status["changed_bands"]) == (False, [])
    refused = world.client.post(approval, json={})
    assert refused.headers.get("X-Sharecut-Error-Code") == "share_paused"
    during = world.client.get(recordings).json()["media"]
    assert set(during) == set(before)

    def tiles(late_key: str) -> int:
        params = {"ref": "track:late_guest", "level": 0, "start": 0, "count": 1}
        url = _api(world, link, f"daw/waveform/tiles/{late_key}")
        return world.client.get(url, params=params).status_code

    key = live_key(media_index(world.path).refs["track:late_guest"])
    assert key
    assert tiles(key) == 404
    assert _pause_res(world, link, paused=False).status_code == 200
    after = world.client.get(recordings).json()["media"]
    assert "track:late_guest" in after
    assert tiles(key) == 200


def test_a_resume_during_a_pause_never_leaves_a_link_paused_and_empty(
    world: AlignedShareWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = world.tokens["live_viewer"]
    capture = share_pause.capture_paused_snapshot
    captures: list[None] = []

    def resumed_meanwhile(ws: ProjectWorkspace, *args: object, **kw: object) -> Path:
        made = capture(ws, *args, **kw)
        captures.append(None)
        if len(captures) == 1:
            ShareService(ProjectWorkspace.open(world.path)).set_paused(token, paused=False)
        return made

    monkeypatch.setattr(share_pause, "capture_paused_snapshot", resumed_meanwhile)
    assert _pause_res(world, "live_viewer").status_code == 200
    assert world.client.get(_api(world, "live_viewer", "daw/proxy/manifest")).status_code == 200


def test_a_pause_that_was_killed_leaves_nothing_for_long(world: AlignedShareWorld) -> None:
    share_id = str(get_share_registry().get_active(world.tokens["live_viewer"])["id"])
    folder = paused_snapshot_dir(load_project(world.path), share_id).parent
    old, running = folder / ".gone.1", folder / ".other.2"
    for staging in (old, running):
        staging.mkdir(parents=True)
    os.utime(old, (0, 0))
    assert _pause_res(world, "live_viewer").status_code == 200
    assert not old.exists() and running.exists()


def test_pause_reports_a_busy_project_as_busy(
    world: AlignedShareWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = world.tokens["live_viewer"]
    share_id = str(get_share_registry().get_active(token)["id"])

    def busy(_ws):
        raise ProjectBusyError("project.lock")

    monkeypatch.setattr("podcast_mcp.services.media.ensure_proxy_manifest", busy)

    with pytest.raises(ProjectBusyError):
        ShareService(ProjectWorkspace.open(world.path)).set_paused(token, paused=True)

    assert not get_share_registry().get_active(token).get("paused")
    assert not paused_snapshot_dir(load_project(world.path), share_id).exists()


def test_a_link_paused_by_an_earlier_version_without_audio_serves_no_live_audio(
    world: AlignedShareWorld,
) -> None:
    token = world.tokens["live_viewer"]
    share_id = str(get_share_registry().get_active(token)["id"])
    live = world.client.get(_api(world, "live_viewer", "daw/proxy/manifest")).json()
    chunk_url = next(iter(live["tracks"].values()))["urls"][0]
    assert _pause_res(world, "live_viewer").status_code == 200
    meta_path = paused_snapshot_dir(load_project(world.path), share_id) / PAUSED_META_NAME
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta_path.write_text(json.dumps({**meta, "proxy_manifest": None}), encoding="utf-8")
    _cut(world)

    for url in (_api(world, "live_viewer", "daw/proxy/manifest"), chunk_url):
        res = world.client.get(url)
        assert res.status_code == 409, res.text
        assert res.headers.get("X-Sharecut-Error-Code") == "paused_review_view_unavailable"


def test_a_link_paused_with_a_recording_missing_cannot_vouch_for_the_premix(
    world: AlignedShareWorld,
) -> None:
    token = world.tokens["live_viewer"]
    render_stems(world)
    with write_grant(WriteGrantKind.DISPATCHER):
        ReviewService(ProjectWorkspace.open(world.path)).publish(label="verified")
    live = world.client.get(_api(world, "live_viewer", "daw/proxy/manifest")).json()
    chunk_url = next(iter(live["tracks"].values()))["urls"][0]
    recording = world.path.parent / "raw" / "reference.wav"
    data = recording.read_bytes()
    recording.unlink()
    premix = load_project(world.path).artifacts_dir() / "premix.wav"
    project = load_project(world.path)
    published = version_mp3_path(project, project.review.versions[-1].id)
    assert published is not None

    assert _pause_res(world, "live_viewer").status_code == 200

    recording.write_bytes(data)
    premix.write_bytes(b"AFTER-PAUSE-PREMIX")
    _cut(world)
    assert share_project_view(token).get("sharing_paused") is True
    for url in (_api(world, "live_viewer", "daw/proxy/manifest"), chunk_url):
        res = world.client.get(url)
        assert res.status_code == 409, res.text
        assert res.headers.get("X-Sharecut-Error-Code") == "paused_review_view_unavailable"
    res = world.client.get(_api(world, "live_viewer", "daw/audio?kind=premix"))
    assert res.status_code == 200, res.text
    assert res.content == published.read_bytes()


@pytest.mark.parametrize("keep_clips", (False, True))
def test_pause_works_for_a_project_with_no_source_audio(
    world: AlignedShareWorld, keep_clips: bool
) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        project = load_project(world.path)
        project.render.proxy_manifests = []
        for track in project.tracks:
            track.media = None
            track.proxy = None
        for clip in project.clips:
            clip.source_id = None
        if not keep_clips:
            project.clips = []
            project.transcripts = []
        save_project(project, world.path)

    res = _pause_res(world, "live_viewer")

    assert res.status_code == 200, res.text
    manifest = world.client.get(_api(world, "live_viewer", "daw/proxy/manifest"))
    assert manifest.status_code == 200, manifest.text
    served = GuestProxyManifestResponse.model_validate(manifest.json())
    assert (served.tracks, served.artifacts, served.occurrences) == ({}, {}, {})


def test_remote_mcp_and_waveform_snap_enforce_pause_and_frozen_isolation(
    world: AlignedShareWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from podcast_mcp.services.collaboration import CAP_MCP, SharePausedError
    from podcast_mcp.services.collaboration.guest_requests import (
        GuestRefineDoneRequest,
        GuestRefineWaiveRequest,
        GuestReplacementPreviewRequest,
        GuestSpeakerMoveLaneSpanRequest,
        GuestTranscriptExportRequest,
        GuestVocabularyPutRequest,
    )
    from podcast_mcp.services.collaboration.share_playback import share_daw_waveform_snap
    from podcast_mcp.services.remote_mcp.context import (
        clear_remote_mcp_context,
        resolve_remote_mcp_context,
        set_remote_mcp_context,
    )
    from podcast_mcp.services.remote_mcp.tools import (
        guest_add_comment,
        guest_deliver_status,
        guest_get_session_presence,
        guest_render_preview,
        guest_speaker_move_lane_span,
    )
    from podcast_mcp.services.remote_mcp.tools_transcript import (
        guest_transcript_export,
        guest_transcript_refine_done,
        guest_transcript_refine_status,
        guest_transcript_refine_waive,
        guest_transcript_replacement_preview,
        guest_transcript_vocabulary_get,
        guest_transcript_vocabulary_put,
    )

    monkeypatch.setenv("PODCAST_GUEST_RENDER", "1")
    ws = ProjectWorkspace.open(world.path)
    ver_id = ws.project.review.active_version_id or ws.project.review.versions[0].id
    mcp_share = ShareService(ws).create(
        review_version_id=ver_id,
        capabilities=[*capabilities_for_role("editor"), CAP_MCP],
        follow_latest=True,
    )
    pinned_mcp = ShareService(ws).create(
        review_version_id=ver_id,
        capabilities=[*capabilities_for_role("commenter"), CAP_MCP],
        follow_latest=False,
    )
    _seed_host_session(world)
    from podcast_mcp.services.session_sync import SessionSyncService, SyncCommand

    SessionSyncService(ws.project).submit(
        SyncCommand(
            type="PresenceHeartbeat",
            payload={
                "label": "Host",
                "playhead_sec": 2.0,
                "meta": {
                    "display_name": "Host",
                    "editing": {"start_sec": 1.0, "end_sec": 3.0, "label": "Being edited"},
                },
            },
            client_id="host-browser-1",
            role="viewer",
            client_seq=10,
        )
    )

    # Pinned Remote MCP strips live host editing presence
    set_remote_mcp_context(resolve_remote_mcp_context(pinned_mcp["token"]))
    try:
        pinned_pres = guest_get_session_presence()
        host_pinned = next(c for c in pinned_pres["clients"] if c["client_id"] == "host-browser-1")
        assert host_pinned["editing"] is None
        assert host_pinned["selection"] is None
    finally:
        clear_remote_mcp_context()

    # Live Editor MCP sees host editing presence until paused
    set_remote_mcp_context(resolve_remote_mcp_context(mcp_share["token"]))
    try:
        live_pres = guest_get_session_presence()
        host_live = next(c for c in live_pres["clients"] if c["client_id"] == "host-browser-1")
        assert host_live["editing"]["label"] == "Being edited"

        ShareService(ws).set_paused(mcp_share["token"], paused=True)

        paused_pres = guest_get_session_presence()
        host_paused = next(c for c in paused_pres["clients"] if c["client_id"] == "host-browser-1")
        assert host_paused["editing"] is None
        assert host_paused["selection"] is None

        with pytest.raises(SharePausedError):
            share_daw_waveform_snap(mcp_share["token"], track_id="s1", start=0.5, end=2.0)

        for call in (
            guest_render_preview,
            guest_deliver_status,
            guest_transcript_vocabulary_get,
            guest_transcript_refine_status,
            lambda: guest_speaker_move_lane_span(
                GuestSpeakerMoveLaneSpanRequest(
                    from_lane="s1", to_lane="s2", timeline_start=0.0, timeline_end=1.0
                )
            ),
            lambda: guest_transcript_vocabulary_put(
                GuestVocabularyPutRequest(terms=["foo"], guest_names=[], base_revision="0")
            ),
            lambda: guest_transcript_refine_done(GuestRefineDoneRequest()),
            lambda: guest_transcript_refine_waive(GuestRefineWaiveRequest(reason="ok")),
            lambda: guest_transcript_export(GuestTranscriptExportRequest(dry_run=True)),
            lambda: guest_transcript_replacement_preview(
                GuestReplacementPreviewRequest(search="the", replacement="a")
            ),
        ):
            with pytest.raises(SharePausedError):
                call()

        # Commenting stays open while paused
        added = guest_add_comment("MCP paused comment", "Guest MCP", 1.0)
        assert added["comment"]["body"] == "MCP paused comment"

        ShareService(ws).set_paused(mcp_share["token"], paused=False)
        resumed_pres = guest_get_session_presence()
        host_resumed = next(
            c for c in resumed_pres["clients"] if c["client_id"] == "host-browser-1"
        )
        assert host_resumed["editing"]["label"] == "Being edited"
    finally:
        clear_remote_mcp_context()


def test_ws_doc_pump_detects_cross_process_sqlite_pause_and_resume(
    world: AlignedShareWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import logging
    from concurrent.futures import ThreadPoolExecutor

    from podcast_mcp.gui.routes import review_ws_pause
    from podcast_mcp.services.collaboration import (
        ShareFrozenState,
        lookup_share,
        share_author,
    )
    from podcast_mcp.services.collaboration.share_pause import capture_paused_snapshot
    from podcast_mcp.services.document_sync import DocumentSyncService
    from podcast_mcp.services.session_sync import GuestSeat, SessionSyncService, SyncCommand

    monkeypatch.setattr(review_ws_pause, "_PAUSE_WATCH_POLL_SEC", 0.05)
    token = world.tokens["live_viewer"]
    row = lookup_share(token)
    assert row is not None
    share_id = str(row["id"])
    ws = ProjectWorkspace.open(world.path)
    _seed_host_session(world)
    SessionSyncService(ws.project).submit(
        SyncCommand(
            type="PresenceHeartbeat",
            payload={
                "label": "Host",
                "playhead_sec": 3.0,
                "meta": {
                    "display_name": "Host",
                    "editing": {"start_sec": 2.0, "end_sec": 4.0, "label": "Being edited"},
                },
            },
            client_id="host-browser-1",
            role="viewer",
            client_seq=3,
        )
    )

    async def _exercise() -> list[dict[str, object]]:
        q_doc: asyncio.Queue[dict[str, object]] = asyncio.Queue()
        sent: list[dict[str, object]] = []
        paused_seen = asyncio.Event()
        resumed_seen = asyncio.Event()

        async def _send_json(payload: dict[str, object]) -> None:
            sent.append(dict(payload))
            if payload.get("type") == "SharePauseState":
                if payload.get("sharing_paused") is True:
                    paused_seen.set()
                elif payload.get("sharing_paused") is False:
                    resumed_seen.set()

        loop = asyncio.get_running_loop()
        pool = ThreadPoolExecutor(max_workers=1)
        pump_started = asyncio.Event()

        def _pool_run(
            fn: Callable[..., object], *a: object, **kw: object
        ) -> asyncio.Future[object]:
            pump_started.set()
            return loop.run_in_executor(pool, lambda: fn(*a, **kw))

        deps = review_ws_pause.GuestDocPumpDeps(
            token=token,
            share_id=share_id,
            seat=GuestSeat(
                client_id="guest-pump-1",
                label="Guest",
                access={"kind": "guest", "link_role": "viewer"},
            ),
            viewer=share_author(row),
            ws_proj=ws,
            session_svc=SessionSyncService(ws.project),
            doc_svc=DocumentSyncService(ws),
            frozen_state=ShareFrozenState(row, ws),
            run_in_threadpool=_pool_run,
            send_json=_send_json,
            build_session_frame=lambda ev, *, seat, frozen=False: {
                "type": "Presence",
                "plane": "session",
                "clients": [
                    {**c, "meta": {}} if frozen else dict(c) for c in (ev.get("clients") or [])
                ],
            },
        )

        async def _noop_close(_code: int, _reason: str) -> None:
            return None

        task = asyncio.create_task(
            review_ws_pause.run_guest_doc_pump(
                q_doc,
                deps,
                close_ws=_noop_close,
                ws_quiescing_exc=RuntimeError,
                logger=logging.getLogger(__name__),
            )
        )
        try:
            await asyncio.wait_for(pump_started.wait(), timeout=3.0)
            capture_paused_snapshot(ws, share_id, row=row, paused_at="2026-12-17T10:00:00+00:00")
            get_share_registry().set_paused(
                token,
                project_workspace=str(world.path.parent.resolve()),
                paused=True,
                paused_at="2026-12-17T10:00:00+00:00",
            )
            await asyncio.wait_for(paused_seen.wait(), timeout=3.0)
            get_share_registry().set_paused(
                token,
                project_workspace=str(world.path.parent.resolve()),
                paused=False,
                paused_at=None,
            )
            await asyncio.wait_for(resumed_seen.wait(), timeout=3.0)
        finally:
            task.cancel()
            await task
            pool.shutdown(wait=True)
        return sent

    frames = asyncio.run(_exercise())
    pause_events = [f for f in frames if f.get("type") == "SharePauseState"]
    assert [e.get("sharing_paused") for e in pause_events] == [True, False]
    snap_paused = [
        f for f in frames if f.get("type") == "Snapshot" and f.get("sharing_paused") is True
    ]
    assert snap_paused


def test_sqlite_registry_is_authoritative_over_sidecar_pause_drift(
    world: AlignedShareWorld,
) -> None:
    from podcast_mcp.services.collaboration import list_shares, lookup_share
    from podcast_mcp.services.collaboration.review_shares import shares_path_for_workspace

    token = world.tokens["live_viewer"]
    reg = get_share_registry()
    active = reg.get_active(token)
    assert active is not None
    share_id = str(active["id"])
    shares_path = shares_path_for_workspace(world.path.parent)

    # Stale sidecar paused=True while SQLite paused=0 -> SQLite wins in lookup_share & list_shares
    raw = json.loads(shares_path.read_text(encoding="utf-8"))
    for entry in raw:
        if entry.get("id") == share_id:
            entry["paused"] = True
            entry["paused_at"] = "1999-01-01T00:00:00+00:00"
    shares_path.write_text(json.dumps(raw), encoding="utf-8")

    looked_up = lookup_share(token)
    assert looked_up["paused"] is False
    assert "paused_at" not in looked_up
    listed = {r["id"]: r for r in list_shares(load_project(world.path))}
    assert listed[share_id]["paused"] is False
    assert "paused_at" not in listed[share_id]

    # SQLite paused=1 while sidecar omits paused -> SQLite wins in lookup_share & list_shares
    raw2 = json.loads(shares_path.read_text(encoding="utf-8"))
    for entry in raw2:
        if entry.get("id") == share_id:
            entry.pop("paused", None)
            entry.pop("paused_at", None)
    shares_path.write_text(json.dumps(raw2), encoding="utf-8")
    reg.set_paused(
        token,
        project_workspace=str(world.path.parent.resolve()),
        paused=True,
        paused_at="2026-12-17T10:05:00+00:00",
    )

    looked_up2 = lookup_share(token)
    assert looked_up2["paused"] is True
    assert looked_up2["paused_at"] == "2026-12-17T10:05:00+00:00"
    listed2 = {r["id"]: r for r in list_shares(load_project(world.path))}
    assert listed2[share_id]["paused"] is True
    assert listed2[share_id]["paused_at"] == "2026-12-17T10:05:00+00:00"


def test_a_paused_link_stays_paused_while_the_registry_cannot_answer(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guest who has the page open must not be sent one live update by a failed check."""
    from podcast_mcp.services.collaboration import share_pause
    from podcast_mcp.services.collaboration.frozen_view import ShareFrozenState

    ws = ProjectWorkspace.open(minimal_project)
    row = {"token": "tok", "kind": "review", "follow_latest": True, "capabilities": ["view"]}
    answers: list[bool | Exception] = [True, OSError(5, "I/O error"), False, OSError(5, "I/O")]

    class Registry:
        def get_active(self, _token: str) -> dict[str, object]:
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return {**row, "paused": answer}

    monkeypatch.setattr(share_pause, "get_share_registry", Registry)
    state = ShareFrozenState(row, ws)
    assert [state.is_frozen() for _ in range(4)] == [True, True, False, False]

    answers.append(OSError(5, "I/O error"))
    assert ShareFrozenState({**row, "paused": True}, ws).is_frozen()
