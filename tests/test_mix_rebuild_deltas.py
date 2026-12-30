"""End-to-end delta tests for mix rebuild announcements and SystemMutation writes (#6503)."""

from __future__ import annotations

import copy
import json
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from actors import HOST_AGENT
from aligned_share_world import AlignedShareWorld
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.reconciliation_state import mark_reconciliation_stale
from podcast_mcp.engines.transcript_sync import rebuild_combined
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    TimelineComment,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.review_shares import create_share
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document_sync import (
    DocumentSyncService,
    SystemHistorySpec,
    submit_system_mutation,
)
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.page_views import PageView, page_views
from podcast_mcp.services.document_sync.projection_delta import join, split
from podcast_mcp.services.document_sync.snapshot_cache import snapshot_cache
from podcast_mcp.services.document_sync.word_views import word_views
from podcast_mcp.services.jobs import shared_job_manager
from podcast_mcp.services.jobs.job import Job
from podcast_mcp.services.jobs.mix_rebuild import MixRebuild
from podcast_mcp.services.pipeline import reconcile_background as rb
from podcast_mcp.services.pipeline import service as pipeline_svc_module
from podcast_mcp.services.pipeline.service import PipelineService
from test_document_host_delta import _silence, cut

ROLES = ("viewer", "commenter", "editor")
LINKS = (*ROLES, "pinned")


def _large_words(prefix: str, turns: int, *, turn_offset: int) -> list[TranscriptWord]:
    words: list[TranscriptWord] = []
    for turn in range(turns):
        base = (turn * 2 + turn_offset) * 3.0 + 0.1
        for idx in range(6):
            start = round(base + idx * 0.4, 3)
            words.append(
                TranscriptWord(
                    text=f"{prefix}_t{turn:02d}_w{idx}{'.' if idx == 5 else ''}",
                    start=start,
                    end=round(start + 0.3, 3),
                    confidence=0.92,
                )
            )
    return words


def _build_multi_utterance_world(
    workspace: Path, *, turns_per_track: int = 50
) -> AlignedShareWorld:
    snapshot_cache.__init__()
    word_views.clear()
    page_views.clear()
    project = EpisodeProject.create("mix_deltas", str(workspace))
    project.ensure_dirs()
    duration = turns_per_track * 6.0 + 5.0
    for name in ("host", "guest"):
        _silence(workspace / "raw" / f"{name}.wav")
    project.tracks = [
        Track(
            id=ident,
            label=ident,
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path=f"raw/{ident}.wav", duration_sec=duration),
        )
        for ident in ("host", "guest")
    ]
    project.clips = [
        Clip(id="h", track_id="host", source_start=0.0, source_end=duration, timeline_start=0.0),
        Clip(id="g", track_id="guest", source_start=0.0, source_end=duration, timeline_start=0.0),
    ]
    project.transcripts = [
        Transcript(track_id="host", words=_large_words("host", turns_per_track, turn_offset=0)),
        Transcript(track_id="guest", words=_large_words("guest", turns_per_track, turn_offset=1)),
    ]
    rebuild_combined(project, defaults=load_defaults())
    path = save_project(project)
    premix = workspace / "artifacts" / "premix.wav"
    premix.parent.mkdir(exist_ok=True)
    _silence(premix)
    version = ReviewService(ProjectWorkspace.open(path)).publish(label="v1")
    tokens = {
        link: create_share(
            load_project(path),
            review_version_id=version["id"],
            capabilities=capabilities_for_role(link if link in ROLES else "viewer"),
            follow_latest=link != "pinned",
        )["token"]
        for link in LINKS
    }
    return AlignedShareWorld(TestClient(create_app()), path, tokens)


def _host_ws_url(path: Path) -> str:
    return "/api/host/ws?" + urlencode(
        {"path": str(path), "client_id": "mix-host", "document_client_id": "mix-host-doc"}
    )


@contextmanager
def _live_sockets(world: AlignedShareWorld) -> Iterator[dict[str, Any]]:
    @contextmanager
    def _open_guests(names: tuple[str, ...]) -> Iterator[dict[str, Any]]:
        if not names:
            yield {}
            return
        first, *rest = names
        with world.client.websocket_connect(f"/api/review/{world.tokens[first]}/daw/ws") as sock:
            sock.receive_json()
            sock.receive_json()
            with _open_guests(tuple(rest)) as others:
                yield {first: sock, **others}

    with world.client.websocket_connect(_host_ws_url(world.path)) as host_sock:
        host_sock.receive_json()
        host_sock.receive_json()
        with _open_guests(LINKS) as guests:
            yield {"host": host_sock, **guests}


def _next_applied(sock: Any) -> dict[str, Any]:
    for _ in range(60):
        frame = sock.receive_json()
        if frame.get("plane") == "document" and frame.get("type") == "Applied":
            return frame
    pytest.fail("no Applied document frame received")


def _read_shell(world: AlignedShareWorld, target: str) -> dict[str, Any]:
    if target == "host":
        res = world.client.get(
            "/api/document/state", params={"path": str(world.path), "phase": "shell"}
        )
    else:
        res = world.client.get(
            f"/api/review/{world.tokens[target]}/daw/document/state", params={"phase": "shell"}
        )
    assert res.status_code == 200, res.text
    return res.json()


def _apply_list_delta(rows: list[dict[str, Any]], op: Mapping[str, Any]) -> list[dict[str, Any]]:
    out = copy.deepcopy(rows)
    for splice in reversed(op["splices"]):
        idx = splice["index"]
        out[idx : idx + splice["delete"]] = copy.deepcopy(splice["insert"])
    for upd in op["updates"]:
        row = out[upd["index"]]
        for key in upd.get("unset", ()):
            row.pop(key, None)
        for key, value in upd.get("set", {}).items():
            row[key] = copy.deepcopy(value)
    return out


def _apply_non_transcript_delta(
    basis_snap: Mapping[str, Any], delta_snap: Mapping[str, Any], *, is_host: bool
) -> dict[str, Any]:
    """Apply a host or guest delta whose ops do not touch transcript words to a shell view."""
    view = copy.deepcopy(basis_snap["project"])
    if "history" in basis_snap:
        view["history"] = copy.deepcopy(basis_snap["history"])
    if "comments" in basis_snap:
        view["comments"] = copy.deepcopy(basis_snap["comments"])
    sections = dict(split(view))
    for op in delta_snap["delta"]["operations"]:
        key = (op["section"], op.get("parent"))
        if op["type"] == "replace":
            sections[key] = copy.deepcopy(op["value"])
        elif op["type"] == "remove":
            sections.pop(key, None)
        elif op["type"] == "rows":
            sections[key] = _apply_list_delta(sections[key], op)
        else:
            raise AssertionError(f"unexpected op type for non-transcript delta: {op['type']}")
    merged = dict(join(sections))
    if not is_host:
        merged["history"] = {
            **merged.get("history", {}),
            **{
                k: delta_snap["history"][k]
                for k in ("can_undo", "can_redo")
                if k in delta_snap.get("history", {})
            },
        }
    return merged


def _comparable_view(view: Mapping[str, Any], *, is_host: bool) -> dict[str, Any]:
    out = copy.deepcopy(dict(view))
    if is_host and isinstance(out.get("history"), dict):
        # Shell reads omit history groups/entries inside project.history (carried at snap.history).
        out["history"] = {
            k: v for k, v in out["history"].items() if k not in ("entries", "groups", "snapshots")
        }
    return out


def _assert_small_delta(
    frame: Mapping[str, Any],
    *,
    audience: str,
    expected_projection: str | None = None,
    max_bytes: int = 4096,
) -> int:
    snap = frame["snapshot"]
    assert "delta" in snap, f"expected delta, got keys={list(snap.keys())}"
    assert "project" not in snap
    assert "patch" not in snap
    assert "resync" not in snap
    assert snap["delta"]["audience"] == audience
    if expected_projection is not None:
        assert snap["delta"]["projection"] == expected_projection
    op_sections = {op["section"] for op in snap["delta"]["operations"]}
    assert not (op_sections & {"utterances", "words", "clip_rows", "clips"}), op_sections
    encoded = json.dumps(frame, separators=(",", ":")).encode("utf-8")
    assert len(encoded) < max_bytes, f"delta frame too large: {len(encoded)} bytes"
    return len(encoded)


def test_mix_rebuild_lifecycle_and_second_cut_emit_small_deltas_for_host_and_guests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _build_multi_utterance_world(tmp_path / "episode")
    jobs = shared_job_manager(reset=True)
    rb._running.clear()
    rb._again.clear()
    monkeypatch.setattr(pipeline_svc_module, "start_reserved_reconcile", lambda _path, _fp: None)

    def fake_rerender(project: EpisodeProject, **_kwargs: Any) -> dict[str, Any]:
        mark_reconciliation_stale(project)
        return {
            "ok": True,
            "path": str(project.artifacts_dir() / "premix.wav"),
            "edit_count": len(project.editorial.edit_log),
            "reconciliation_deferred": True,
            "reconcile_fingerprint": "fp-after-cut",
        }

    monkeypatch.setattr(pipeline_svc_module, "rerender_preview", fake_rerender)

    shell_sizes = {
        target: len(json.dumps(_read_shell(world, target), separators=(",", ":")).encode("utf-8"))
        for target in ("host", *ROLES)
    }
    assert all(size > 12_000 for size in shell_sizes.values()), shell_sizes

    try:
        with _live_sockets(world) as sockets:
            # 1. First Cut
            first_cut = cut(world.path, [(1.0, 2.0)], ["host", "guest"], 1)
            res = world.host(first_cut.type, first_cut.payload)
            assert res.status_code == 200, res.text
            for target in ("host", *LINKS):
                frame = _next_applied(sockets[target])
                if target == "pinned":
                    assert not ({"delta", "project", "patch"} & frame["snapshot"].keys())
                else:
                    assert "delta" in frame["snapshot"], target

            held_before = {target: _read_shell(world, target) for target in ("host", *ROLES)}

            # 2. MixRebuild start announcement (ExternalMutate projection="mix")
            job = Job(
                id="job-mix-1",
                project_path=str(world.path.resolve()),
                kind="render_preview",
                status="running",
                started_wall_at=time.time(),
            )
            jobs._catalog._job = job
            MixRebuild._announce_mix_rebuild(job)
            for target in ("host", *LINKS):
                frame = _next_applied(sockets[target])
                if target == "pinned":
                    assert not ({"delta", "project", "patch"} & frame["snapshot"].keys())
                    continue
                _assert_small_delta(
                    frame,
                    audience="host" if target == "host" else "guest",
                    expected_projection="mix",
                )
                applied = _apply_non_transcript_delta(
                    held_before[target], frame["snapshot"], is_host=target == "host"
                )
                fresh = _read_shell(world, target)
                assert applied["render_status"]["premix"]["rebuilding"] is True
                assert _comparable_view(applied, is_host=target == "host") == _comparable_view(
                    fresh["project"], is_host=target == "host"
                ), target
                held_before[target] = fresh

            # 3. render_preview(defer_reconcile=True) via SystemMutation
            info = PipelineService(ProjectWorkspace.open(world.path)).render_preview(
                rerender=True, defer_reconcile=True
            )
            assert info["ok"] is True
            for target in ("host", *LINKS):
                frame = _next_applied(sockets[target])
                if target == "pinned":
                    assert not ({"delta", "project", "patch"} & frame["snapshot"].keys())
                    continue
                _assert_small_delta(
                    frame,
                    audience="host" if target == "host" else "guest",
                    expected_projection="shell",
                )
                assert frame["snapshot"].get("file_before") is not None
                applied = _apply_non_transcript_delta(
                    held_before[target], frame["snapshot"], is_host=target == "host"
                )
                fresh = _read_shell(world, target)
                assert applied["render_status"]["reconciliation"]["pending"] is True
                assert _comparable_view(applied, is_host=target == "host") == _comparable_view(
                    fresh["project"], is_host=target == "host"
                ), target
                held_before[target] = fresh

            # 4. MixRebuild end announcement (ExternalMutate projection="mix")
            job.status = "ok"
            MixRebuild._announce_mix_rebuild(job)
            for target in ("host", *LINKS):
                frame = _next_applied(sockets[target])
                if target == "pinned":
                    assert not ({"delta", "project", "patch"} & frame["snapshot"].keys())
                    continue
                _assert_small_delta(
                    frame,
                    audience="host" if target == "host" else "guest",
                    expected_projection="mix",
                )
                applied = _apply_non_transcript_delta(
                    held_before[target], frame["snapshot"], is_host=target == "host"
                )
                fresh = _read_shell(world, target)
                assert applied["render_status"]["premix"]["rebuilding"] is False
                assert _comparable_view(applied, is_host=target == "host") == _comparable_view(
                    fresh["project"], is_host=target == "host"
                ), target
                held_before[target] = fresh

            # 5. Background reconcile completion push (reconcile_pending True -> False)
            with rb._lock:
                rb._running.discard(rb._key(world.path))
            rb._push(world.path)
            for target in ("host", *LINKS):
                frame = _next_applied(sockets[target])
                if target == "pinned":
                    assert not ({"delta", "project", "patch"} & frame["snapshot"].keys())
                    continue
                _assert_small_delta(
                    frame,
                    audience="host" if target == "host" else "guest",
                    expected_projection="mix",
                )
                applied = _apply_non_transcript_delta(
                    held_before[target], frame["snapshot"], is_host=target == "host"
                )
                fresh = _read_shell(world, target)
                assert applied["render_status"]["reconciliation"]["pending"] is False
                assert _comparable_view(applied, is_host=target == "host") == _comparable_view(
                    fresh["project"], is_host=target == "host"
                ), target
                held_before[target] = fresh

            # 6. Passive cache-metadata save (system:proxy)
            submit_system_mutation(
                ProjectWorkspace.open(world.path),
                "save proxy manifest",
                lambda _p: None,
                mode="save",
                client_id="system:proxy",
                projection="shell",
            )
            for target in ("host", *LINKS):
                frame = _next_applied(sockets[target])
                if target == "pinned":
                    assert not ({"delta", "project", "patch"} & frame["snapshot"].keys())
                    continue
                _assert_small_delta(
                    frame,
                    audience="host" if target == "host" else "guest",
                    expected_projection="shell",
                )
                assert frame["snapshot"].get("file_before") is not None
                applied = _apply_non_transcript_delta(
                    held_before[target], frame["snapshot"], is_host=target == "host"
                )
                fresh = _read_shell(world, target)
                assert _comparable_view(applied, is_host=target == "host") == _comparable_view(
                    fresh["project"], is_host=target == "host"
                ), target
                held_before[target] = fresh

            # 7. Second Cut right after mix rebuild + passive save STILL emits a delta!
            second_cut = cut(world.path, [(5.0, 6.0)], ["host", "guest"], 2)
            res2 = world.host(second_cut.type, second_cut.payload)
            assert res2.status_code == 200, res2.text
            for target in ("host", *LINKS):
                frame = _next_applied(sockets[target])
                if target == "pinned":
                    assert not ({"delta", "project", "patch"} & frame["snapshot"].keys())
                else:
                    assert "delta" in frame["snapshot"], target
                    assert "project" not in frame["snapshot"], target
                    assert "resync" not in frame["snapshot"], target
    finally:
        shared_job_manager(reset=True)
        rb._running.clear()
        rb._again.clear()


@pytest.mark.parametrize("case", ["cold", "evicted_sections", "multi_token"])
def test_external_mutate_mix_falls_back_to_shell_when_page_views_unavailable(
    tmp_path: Path, case: str
) -> None:
    world = _build_multi_utterance_world(tmp_path / case, turns_per_track=6)
    svc = DocumentSyncService.open(world.path)
    resolved = str(world.path.resolve())
    initial = svc.document_snapshot(projection="shell")
    base_seq = initial["server_seq"]
    token = initial["state_token"]

    if case == "cold":
        page_views.clear()
    elif case == "evicted_sections":
        page_views._put(resolved, PageView(base_seq, frozenset({token}), None))
    else:
        held = page_views.at(resolved, base_seq)
        assert held is not None and held.sections is not None
        page_views._put(
            resolved, PageView(base_seq, frozenset({token, "second-token"}), held.sections)
        )

    event = svc.publish_document_changed(projection="mix")
    snap = event["snapshot"]
    assert snap["server_seq"] == base_seq + 1
    assert "project" in snap, "must fall back to shell replacement, never a bare mix patch"
    assert "patch" not in snap
    assert "delta" not in snap

    # The fallback replacement re-warmed page_views, so the next mix announce emits a delta.
    next_event = svc.publish_document_changed(projection="mix")
    assert "delta" in next_event["snapshot"]
    assert next_event["snapshot"]["delta"]["projection"] == "mix"


@pytest.mark.parametrize("mode", ["mutate", "save_merged"])
def test_system_mutation_changing_transcript_words_sends_full_replacement(
    tmp_path: Path, mode: str
) -> None:
    world = _build_multi_utterance_world(tmp_path / mode, turns_per_track=6)
    # Warm page_views with full/shell reads and open live sockets.
    _read_shell(world, "host")
    for role in ROLES:
        _read_shell(world, role)

    with _live_sockets(world) as sockets:
        # First Cut warms words in page_views.
        first_cut = cut(world.path, [(1.0, 1.5)], ["host"], 1)
        assert world.host(first_cut.type, first_cut.payload).status_code == 200
        for target in ("host", *LINKS):
            _next_applied(sockets[target])

        ws = ProjectWorkspace.open(world.path)
        if mode == "save_merged":
            ws.checkpoint()
            ws.project.transcripts[0].words[5].text = "updated_word_token"
            rebuild_combined(ws.project, defaults=ws.effective_config())
            submit_system_mutation(
                ws,
                "reconcile word change merged",
                lambda _p: None,
                mode="save_merged",
                client_id="system:pipeline",
                projection="full",
                history=SystemHistorySpec(after="after word change"),
            )
        else:

            def change_word(project: EpisodeProject) -> None:
                project.transcripts[0].words[5].text = "updated_word_token"
                rebuild_combined(project, defaults=load_defaults())

            submit_system_mutation(
                ws,
                "reconcile word change",
                change_word,
                mode="mutate",
                client_id="system:pipeline",
                projection="full",
            )

        host_frame = _next_applied(sockets["host"])
        assert "project" in host_frame["snapshot"]
        assert "delta" not in host_frame["snapshot"]
        assert host_frame["snapshot"]["project"]["meta"]["hydration"]["transcript_words"] is True
        assert "updated_word_token" in json.dumps(host_frame["snapshot"]["project"]["transcript"])

        for role in ROLES:
            guest_frame = _next_applied(sockets[role])
            assert "project" in guest_frame["snapshot"], role
            assert "delta" not in guest_frame["snapshot"], role
            assert "updated_word_token" in json.dumps(guest_frame["snapshot"]["project"]), role

        pinned_frame = _next_applied(sockets["pinned"])
        assert not ({"delta", "project", "patch"} & pinned_frame["snapshot"].keys())

        # Subsequent Cut still gets a delta because the FULL replacement kept page_views warm.
        second_cut = cut(world.path, [(4.0, 4.5)], ["host"], 2)
        assert world.host(second_cut.type, second_cut.payload).status_code == 200
        for target in ("host", *ROLES):
            frame = _next_applied(sockets[target])
            assert "delta" in frame["snapshot"], target


def test_mix_rebuild_and_system_mutation_deltas_never_leak_hidden_edits_or_private_comments(
    tmp_path: Path,
) -> None:
    world = _build_multi_utterance_world(tmp_path / "privacy", turns_per_track=6)
    jobs = shared_job_manager(reset=True)
    secret_body = "SECRET_HOST_ONLY_COMMENT_BODY"
    private_comment_id = "private_host_note_1"

    # Seed an agent hidden edit, a comment linked to that hidden edit, and a host-only comment.
    hidden_cmd = DocumentCommand(
        type="SuggestPendingEdit",
        payload={"track_id": "host", "start": 2.0, "end": 2.5},
        client_id="agent",
        role="agent",
        client_seq=None,
    )
    DocumentSyncService.open(world.path).submit(hidden_cmd, actor=HOST_AGENT)
    (hidden_edit,) = load_project(world.path).editorial.edit_decisions
    hidden_id = hidden_edit.id
    assert (
        world.host(
            "AddComment",
            {
                "body": "public note on hidden edit",
                "author": "Host",
                "timeline_start": 2.0,
                "edit_decision_id": hidden_id,
            },
        ).status_code
        == 200
    )
    submit_system_mutation(
        ProjectWorkspace.open(world.path),
        "seed host-only comment",
        lambda p: p.review.comments.append(
            TimelineComment(
                id=private_comment_id,
                body=secret_body,
                author="Host",
                created_at="2026-01-01T00:00:00Z",
                timeline_start=3.0,
                visibility="hosts",
            )
        ),
        mode="save",
        client_id="system:record",
    )
    private_ids = [
        c.id for c in load_project(world.path).review.comments if c.visibility == "hosts"
    ]
    assert private_ids == [private_comment_id]
    secrets = (hidden_id, secret_body, private_comment_id)

    try:
        with _live_sockets(world) as sockets:
            # 1. MixRebuild start
            job = Job(
                id="job-priv",
                project_path=str(world.path.resolve()),
                kind="render_preview",
                status="running",
                started_wall_at=time.time(),
            )
            jobs._catalog._job = job
            MixRebuild._announce_mix_rebuild(job)
            for target in ("host", *LINKS):
                frame = _next_applied(sockets[target])
                if target in ROLES:
                    _assert_small_delta(frame, audience="guest", expected_projection="mix")
                    raw = json.dumps(frame)
                    for secret in secrets:
                        assert secret not in raw, (target, secret)
                elif target == "pinned":
                    raw = json.dumps(frame)
                    for secret in secrets:
                        assert secret not in raw, (target, secret)

            # 2. SystemMutation (render_preview style)
            submit_system_mutation(
                ProjectWorkspace.open(world.path),
                "render preview privacy check",
                lambda p: mark_reconciliation_stale(p),
                mode="mutate",
                client_id="system:pipeline",
                projection="full",
            )
            for target in ("host", *LINKS):
                frame = _next_applied(sockets[target])
                if target in ROLES:
                    _assert_small_delta(frame, audience="guest", expected_projection="shell")
                    raw = json.dumps(frame)
                    for secret in secrets:
                        assert secret not in raw, (target, secret)
                elif target == "pinned":
                    raw = json.dumps(frame)
                    for secret in secrets:
                        assert secret not in raw, (target, secret)

            # 3. MixRebuild end
            job.status = "ok"
            MixRebuild._announce_mix_rebuild(job)
            for target in ("host", *LINKS):
                frame = _next_applied(sockets[target])
                if target in ROLES:
                    _assert_small_delta(frame, audience="guest", expected_projection="mix")
                    raw = json.dumps(frame)
                    for secret in secrets:
                        assert secret not in raw, (target, secret)
                elif target == "pinned":
                    raw = json.dumps(frame)
                    for secret in secrets:
                        assert secret not in raw, (target, secret)

            # 4. SystemMutation adding a brand-new host-only comment leaks nothing to guests.
            new_secret_id = "private_host_note_2"
            new_secret_body = "SECOND_HOST_ONLY_SECRET"
            submit_system_mutation(
                ProjectWorkspace.open(world.path),
                "add host-only comment",
                lambda p: p.review.comments.append(
                    TimelineComment(
                        id=new_secret_id,
                        body=new_secret_body,
                        author="Host",
                        created_at="2026-01-01T00:00:00Z",
                        timeline_start=4.0,
                        visibility="hosts",
                    )
                ),
                mode="save",
                client_id="system:record",
            )
            for target in ("host", *LINKS):
                frame = _next_applied(sockets[target])
                if target in ROLES:
                    _assert_small_delta(frame, audience="guest", expected_projection="shell")
                    raw = json.dumps(frame)
                    for secret in (*secrets, new_secret_id, new_secret_body):
                        assert secret not in raw, (target, secret)
                elif target == "pinned":
                    raw = json.dumps(frame)
                    for secret in (*secrets, new_secret_id, new_secret_body):
                        assert secret not in raw, (target, secret)
    finally:
        shared_job_manager(reset=True)
