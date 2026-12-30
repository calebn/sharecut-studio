"""Tests for #2827 final editor-link parity refinements."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from guest_helpers import (
    mcp_ok,
    mcp_refusal,
    seed_transcript_project,
)
from podcast_mcp.edits.edit_reasons import GUEST_HOST_EDIT_REASON, guest_edit_reason
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp.tools import transcript as host_transcript_mcp
from podcast_mcp.models import (
    AppliedEditRecord,
    EditDecision,
    EditDecisionType,
    SocialClipCandidate,
    load_project,
    save_project,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.frozen_view import UNAVAILABLE_CODE
from podcast_mcp.services.collaboration.guest_insight_ops import (
    guest_edit_impact_view,
    guest_social_clip_view,
)
from podcast_mcp.services.collaboration.guest_project_ops import guest_move_lane_span
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.review_versions import review_artifacts_dir
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_access import lookup_share
from podcast_mcp.services.collaboration.share_capabilities import (
    GuestWords,
    capabilities_for_role,
)
from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_project_view
from podcast_mcp.services.document import EditService, ExportBusyError, TranscriptService
from podcast_mcp.services.document.transcript import TranscriptExport
from podcast_mcp.services.document_sync.capabilities import authorize_document_command
from podcast_mcp.services.media.speaker import SpeakerService
from podcast_mcp.services.remote_mcp.protocol import handle_mcp_jsonrpc
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError

CODE = "x-sharecut-error-code"


def call_guest_mcp(token: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return handle_mcp_jsonrpc(
        token,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )


def _seed(minimal_project: Path, sample_wav: Path) -> ProjectWorkspace:
    with write_grant(WriteGrantKind.DISPATCHER):
        return seed_transcript_project(minimal_project, sample_wav, with_take=False)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("", ""),
        ("nl:match:secret query", GUEST_HOST_EDIT_REASON),
        ("nl:range", GUEST_HOST_EDIT_REASON),
        ("nl:manual", GUEST_HOST_EDIT_REASON),
        ("nl:words", GUEST_HOST_EDIT_REASON),
        ("nl:utterance:private line", GUEST_HOST_EDIT_REASON),
        ("agent:plan", GUEST_HOST_EDIT_REASON),
        ("agent:range", GUEST_HOST_EDIT_REASON),
        ("host:range", GUEST_HOST_EDIT_REASON),
        ("focus:repeat overlap=0.75", GUEST_HOST_EDIT_REASON),
        ("pipeline:tighten", GUEST_HOST_EDIT_REASON),
        ("guest:suggest", "guest:suggest"),
        ("guest:range", "guest:range"),
        ("filler:um", "filler:um"),
        ("pause:2.90s", "pause:2.90s"),
        ("repetition:word:the", "repetition:word:the"),
        ("restart:partial:w", "restart:partial:w"),
        ("false-start:phrase", "false-start:phrase"),
        ("sound:uh", "sound:uh"),
        ("Trim breath", "Trim breath"),
    ],
)
def test_guest_edit_reason_maps_host_internals_and_preserves_safe_reasons(
    raw: str | None, expected: str | None
) -> None:
    assert guest_edit_reason(raw) == expected


@pytest.mark.parametrize("words_mode", [GuestWords.NONE, GuestWords.READING, GuestWords.SELECTABLE])
def test_sanitize_guest_project_view_maps_reasons_across_all_word_modes(
    words_mode: GuestWords,
) -> None:
    raw_view: dict[str, Any] = {
        "project_path": "/secret/host/episode.json",
        "meta": {"name": "Episode", "workspace_dir": "/secret/host"},
        "applied_edits": {
            "count": 3,
            "records": [
                {"id": "alog_1", "reason": "nl:match:confidential topic", "inverse": {"kind": "x"}},
                {"id": "alog_2", "reason": "agent:plan", "inverse": {"kind": "y"}},
                {"id": "alog_3", "reason": "filler:um"},
            ],
        },
        "pending_edits": [
            {"id": "ed_1", "reason": "nl:match:secret query", "unsure_words": ["secret"]},
            {"id": "ed_2", "reason": "agent:plan", "unsure_words": ["plan"]},
            {"id": "ed_3", "reason": "focus:long_drift 120s"},
            {"id": "ed_4", "reason": "guest:suggest"},
            {"id": "ed_5", "reason": "pause:2.50s"},
            {"id": "ed_6", "reason": None},
        ],
    }

    sanitized = sanitize_guest_project_view(raw_view, words=words_mode)

    assert [r["reason"] for r in sanitized["applied_edits"]["records"]] == [
        GUEST_HOST_EDIT_REASON,
        GUEST_HOST_EDIT_REASON,
        "filler:um",
    ]
    assert all("inverse" not in r for r in sanitized["applied_edits"]["records"])
    assert [p["reason"] for p in sanitized["pending_edits"]] == [
        GUEST_HOST_EDIT_REASON,
        GUEST_HOST_EDIT_REASON,
        GUEST_HOST_EDIT_REASON,
        "guest:suggest",
        "pause:2.50s",
        None,
    ]
    if words_mode is GuestWords.SELECTABLE:
        assert sanitized["pending_edits"][0]["unsure_words"] == ["secret"]
    else:
        assert "unsure_words" not in sanitized["pending_edits"][0]
    # Input dict must not be mutated (host view stays untouched).
    assert raw_view["applied_edits"]["records"][0]["reason"] == "nl:match:confidential topic"
    assert raw_view["pending_edits"][0]["reason"] == "nl:match:secret query"


def test_guest_edit_impact_maps_host_reasons_and_keeps_host_report_untouched(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path
) -> None:
    ws = _seed(minimal_project, sample_wav)
    project = load_project(ws.path)
    project.edit_decisions.extend(
        [
            EditDecision(
                id="ed_nl",
                track_id="host",
                type=EditDecisionType.REMOVE,
                start=0.1,
                end=0.3,
                reason="nl:match:secret query",
                review_required=True,
                applied=False,
            ),
            EditDecision(
                id="ed_guest",
                track_id="host",
                type=EditDecisionType.REMOVE,
                start=0.4,
                end=0.6,
                reason="guest:suggest",
                review_required=True,
                applied=False,
            ),
            EditDecision(
                id="ed_path",
                track_id="host",
                type=EditDecisionType.REMOVE,
                start=0.7,
                end=0.9,
                reason="Cut /opt/host/secret.wav",
                review_required=True,
                applied=False,
            ),
        ]
    )
    project.editorial.edit_log.append(
        AppliedEditRecord(
            id="alog_agent",
            applied_at="2026-12-05T00:00:00Z",
            operation="approve_edits",
            decision_ids=["ed_done"],
            track_ids=["host"],
            timeline_start=0.0,
            timeline_end=0.2,
            reason="agent:plan",
        )
    )
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project, ws.path)
    ws.reload()

    guest_json = guest_edit_impact_view(ws, markdown=False)
    assert [seg["reason"] for seg in guest_json["segments"]] == [
        GUEST_HOST_EDIT_REASON,
        "guest:suggest",
        None,
        GUEST_HOST_EDIT_REASON,
    ]
    guest_md = guest_edit_impact_view(ws, markdown=True)["markdown"]
    assert "secret query" not in guest_md
    assert "agent:plan" not in guest_md
    assert "/opt/host" not in guest_md
    assert GUEST_HOST_EDIT_REASON in guest_md
    assert "(withheld)" in guest_md

    host_report = EditService(ws).impact_report(markdown=False)
    assert [seg["reason"] for seg in host_report["segments"]] == [
        "nl:match:secret query",
        "guest:suggest",
        "Cut /opt/host/secret.wav",
        "agent:plan",
    ]


def _seed_export_world(minimal_project: Path, sample_wav: Path) -> SimpleNamespace:
    ws = _seed(minimal_project, sample_wav)
    version = ReviewService(ws).publish(label="v1")["id"]
    token = ShareService(ws).create(
        review_version_id=version,
        capabilities=capabilities_for_role("editor", with_mcp=True),
    )["token"]
    app = create_app()
    return SimpleNamespace(client=TestClient(app), ws=ws, token=token)


def test_guest_export_caps_at_one_slot_reserving_second_slot_for_host(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _seed_export_world(minimal_project, sample_wav)
    started, gate = threading.Event(), threading.Event()
    answer = TranscriptExport("en", 1, 1.0, [], None, [], None)
    active_calls = 0
    active_lock = threading.Lock()
    max_active = 0

    def slow_export(self, formats, *, dry_run=False, **_kwargs):
        nonlocal active_calls, max_active
        if dry_run:
            return answer
        with active_lock:
            active_calls += 1
            max_active = max(max_active, active_calls)
        started.set()
        assert gate.wait(5)
        with active_lock:
            active_calls -= 1
        return answer

    monkeypatch.setattr(TranscriptService, "export", slow_export)

    guest_res: list[Any] = []
    worker = threading.Thread(
        target=lambda: guest_res.append(
            world.client.post(f"/api/review/{world.token}/daw/transcript/export", json={})
        )
    )
    worker.start()
    try:
        assert started.wait(5)
        # 2nd concurrent guest export (HTTP & MCP) is refused (guest cap = 1).
        second_guest = world.client.post(
            f"/api/review/{world.token}/daw/transcript/export", json={}
        )
        assert (second_guest.status_code, second_guest.headers[CODE]) == (503, "export_busy")
        mcp_code, _ = mcp_refusal(call_guest_mcp(world.token, "guest_transcript_export", {}))
        assert mcp_code == "export_busy"

        # Host export STILL succeeds while 1 guest export holds slot 1 of 2!
        gate.set()
        worker.join(5)
    finally:
        gate.set()
        if worker.is_alive():
            worker.join(5)

    assert guest_res[0].status_code == 200

    # Re-test true simultaneous overlap: 1 guest holding slot 1 + 1 host taking slot 2.
    guest_started, guest_gate = threading.Event(), threading.Event()
    host_started, host_gate = threading.Event(), threading.Event()
    call_n = 0

    def coordinated_export(self, formats, *, dry_run=False, **_kwargs):
        nonlocal call_n
        if dry_run:
            return answer
        with active_lock:
            call_n += 1
            idx = call_n
        if idx == 1:
            guest_started.set()
            assert guest_gate.wait(5)
        else:
            host_started.set()
            assert host_gate.wait(5)
        return answer

    monkeypatch.setattr(TranscriptService, "export", coordinated_export)
    g_out: list[Any] = []
    h_out: list[Any] = []
    g_thread = threading.Thread(
        target=lambda: g_out.append(
            world.client.post(f"/api/review/{world.token}/daw/transcript/export", json={})
        )
    )
    g_thread.start()
    try:
        assert guest_started.wait(5)
        h_thread = threading.Thread(
            target=lambda: h_out.append(
                world.client.post(
                    "/api/transcript/export", json={"path": str(world.ws.path), "formats": ["md"]}
                )
            )
        )
        h_thread.start()
        try:
            assert host_started.wait(5)
            # Both global slots are now occupied (1 guest + 1 host): a 2nd host export gets 503.
            third_host = world.client.post(
                "/api/transcript/export", json={"path": str(world.ws.path), "formats": ["md"]}
            )
            assert (third_host.status_code, third_host.headers[CODE]) == (503, "export_busy")
            with pytest.raises(ExportBusyError):
                host_transcript_mcp.export_transcript(str(world.ws.path), formats=["md"])
            # dry_run still works even when both slots are busy.
            dry = world.client.post(
                "/api/transcript/export",
                json={"path": str(world.ws.path), "formats": ["md"], "dry_run": True},
            )
            assert dry.status_code == 200
        finally:
            host_gate.set()
            h_thread.join(5)
    finally:
        guest_gate.set()
        g_thread.join(5)

    assert g_out[0].status_code == 200
    assert h_out[0].status_code == 200


def test_an_export_file_that_is_held_open_is_named_to_the_host_only(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _seed_export_world(minimal_project, sample_wav)

    def held(*_args: object, **_kwargs: object) -> TranscriptExport:
        raise CodedPermissionError("'Pilot.md' could not be replaced.", code="export_file_held")

    monkeypatch.setattr(TranscriptService, "export", held)
    body = {"path": str(world.ws.path), "formats": ["md"]}
    host = world.client.post("/api/transcript/export", json=body)
    guest = world.client.post(f"/api/review/{world.token}/daw/transcript/export", json={})
    assert [(r.status_code, r.headers[CODE]) for r in (host, guest)] == [
        (409, "export_file_held")
    ] * 2
    assert "Pilot.md" in host.text
    assert "Pilot.md" not in guest.text
    assert "Ask the host to close it" in guest.text


def test_two_host_exports_block_guest_and_errors_release_slots(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _seed_export_world(minimal_project, sample_wav)
    s1, s2, gate = threading.Event(), threading.Event(), threading.Event()
    answer = TranscriptExport("en", 1, 1.0, [], None, [], None)
    idx_lock = threading.Lock()
    count = 0

    def blocked_hosts(self, formats, *, dry_run=False, **_kwargs):
        nonlocal count
        with idx_lock:
            count += 1
            n = count
        if n == 1:
            s1.set()
        else:
            s2.set()
        assert gate.wait(5)
        return answer

    monkeypatch.setattr(TranscriptService, "export", blocked_hosts)
    r1: list[Any] = []
    r2: list[Any] = []
    t1 = threading.Thread(
        target=lambda: r1.append(
            world.client.post("/api/transcript/export", json={"path": str(world.ws.path)})
        )
    )
    t2 = threading.Thread(
        target=lambda: r2.append(
            world.client.post("/api/transcript/export", json={"path": str(world.ws.path)})
        )
    )
    t1.start()
    t2.start()
    try:
        assert s1.wait(5) and s2.wait(5)
        guest_busy = world.client.post(f"/api/review/{world.token}/daw/transcript/export", json={})
        assert (guest_busy.status_code, guest_busy.headers[CODE]) == (503, "export_busy")
    finally:
        gate.set()
        t1.join(5)
        t2.join(5)

    assert r1[0].status_code == 200 and r2[0].status_code == 200

    def boom(*_a, **_k):
        raise RuntimeError("boom")

    monkeypatch.setattr(TranscriptService, "export", boom)
    err_guest = world.client.post(f"/api/review/{world.token}/daw/transcript/export", json={})
    assert err_guest.status_code == 500
    with pytest.raises(RuntimeError, match="boom"):
        host_transcript_mcp.export_transcript(str(world.ws.path), formats=["md"])

    monkeypatch.setattr(TranscriptService, "export", lambda *_a, **_k: answer)
    assert (
        world.client.post(f"/api/review/{world.token}/daw/transcript/export", json={}).status_code
        == 200
    )


def test_insight_ops_honor_frozen_snapshot_for_pinned_roles_and_live_for_editor(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path
) -> None:
    ws = _seed(minimal_project, sample_wav)
    published = ReviewService(ws).publish(label="v1")
    vid = published["id"]

    pinned_viewer_token = ShareService(ws).create(
        review_version_id=vid,
        capabilities=capabilities_for_role("viewer"),
        follow_latest=False,
    )["token"]
    pinned_commenter_token = ShareService(ws).create(
        review_version_id=vid,
        capabilities=capabilities_for_role("commenter"),
        follow_latest=False,
    )["token"]
    unpinned_viewer_token = ShareService(ws).create(
        review_version_id=vid,
        capabilities=capabilities_for_role("viewer"),
        follow_latest=True,
    )["token"]
    editor_token = ShareService(ws).create(
        review_version_id=vid,
        capabilities=capabilities_for_role("editor", with_mcp=True),
        follow_latest=False,
    )["token"]

    # Mutate live project AFTER publish.
    project = load_project(ws.path)
    project.edit_decisions.append(
        EditDecision(
            id="ed_after_publish",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=0.2,
            end=0.5,
            reason="nl:match:later query",
            review_required=True,
            applied=False,
        )
    )
    project.social.clip_candidates.append(
        SocialClipCandidate(
            id="sc_live",
            track_id="host",
            start=0.1,
            end=0.8,
            score=0.9,
            reasons=["hook"],
            title_suggestion="Live clip",
            approved=False,
            review_required=True,
        )
    )
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project, ws.path)
    ws.reload()

    for tok in (pinned_viewer_token, pinned_commenter_token):
        row = lookup_share(tok)
        frozen_impact = guest_edit_impact_view(ws, markdown=False, row=row)
        assert frozen_impact["pending_review_count"] == 0
        assert frozen_impact["segments_total"] == 0
        frozen_clips = guest_social_clip_view(ws, approved=None, review_required=None, row=row)
        assert frozen_clips == {"clips": [], "total": 0}

    # Unpinned Viewer & Editor read live project.
    for tok in (unpinned_viewer_token, editor_token):
        row = lookup_share(tok)
        live_impact = guest_edit_impact_view(ws, markdown=False, row=row)
        assert live_impact["pending_review_count"] == 1
        assert live_impact["segments"][0]["reason"] == GUEST_HOST_EDIT_REASON
        live_clips = guest_social_clip_view(ws, approved=None, review_required=None, row=row)
        assert live_clips["total"] == 1
        assert live_clips["clips"][0]["id"] == "sc_live"

    # Editor HTTP & remote MCP twins pass row cleanly and read live project.
    app = create_app()
    client = TestClient(app)
    http_impact = client.get(f"/api/review/{editor_token}/daw/edit-impact")
    assert http_impact.status_code == 200
    assert http_impact.json()["segments"][0]["reason"] == GUEST_HOST_EDIT_REASON
    http_clips = client.get(f"/api/review/{editor_token}/daw/social-clips")
    assert http_clips.status_code == 200
    assert http_clips.json()["total"] == 1

    mcp_impact = mcp_ok(call_guest_mcp(editor_token, "guest_edit_impact", {}))
    assert mcp_impact["segments"][0]["reason"] == GUEST_HOST_EDIT_REASON
    mcp_clips = mcp_ok(call_guest_mcp(editor_token, "guest_social_clips", {}))
    assert mcp_clips["total"] == 1

    # Also verify non-empty frozen snapshot data (edits frozen before publish)
    # is computed strictly from timeline.json without seeing post-publish live clears.
    v2 = ReviewService(ws).publish(label="v2")["id"]
    pinned_v2_row = lookup_share(
        ShareService(ws).create(
            review_version_id=v2,
            capabilities=capabilities_for_role("viewer"),
            follow_latest=False,
        )["token"]
    )
    project2 = load_project(ws.path)
    project2.edit_decisions.clear()
    project2.social.clip_candidates.clear()
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project2, ws.path)
    ws.reload()
    v2_impact = guest_edit_impact_view(ws, markdown=False, row=pinned_v2_row)
    assert v2_impact["pending_review_count"] == 1
    assert v2_impact["segments"][0]["reason"] == GUEST_HOST_EDIT_REASON
    v2_md = guest_edit_impact_view(ws, markdown=True, row=pinned_v2_row)["markdown"]
    assert GUEST_HOST_EDIT_REASON in v2_md
    assert "later query" not in v2_md

    # Missing frozen snapshot raises frozen_review_view_unavailable.
    snap_path = review_artifacts_dir(ws.project) / vid / "timeline.json"
    snap_path.unlink()
    pinned_row = lookup_share(pinned_viewer_token)
    with pytest.raises(CodedValueError) as impact_err:
        guest_edit_impact_view(ws, markdown=False, row=pinned_row)
    assert impact_err.value.code == UNAVAILABLE_CODE
    with pytest.raises(CodedValueError) as clips_err:
        guest_social_clip_view(ws, approved=None, review_required=None, row=pinned_row)
    assert clips_err.value.code == UNAVAILABLE_CODE


def test_social_clip_gates_and_move_lane_span_history_head_id(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    editor_caps = capabilities_for_role("editor")
    authorize_document_command(editor_caps, "RejectSocialClips")
    with pytest.raises(PermissionError):
        authorize_document_command(editor_caps, "ApproveSocialClips")

    ws = _seed(minimal_project, sample_wav)
    vid = ReviewService(ws).publish(label="v1")["id"]
    token = ShareService(ws).create(
        review_version_id=vid,
        capabilities=capabilities_for_role("editor", with_mcp=True),
    )["token"]

    expected_head = "abc123def456"
    monkeypatch.setattr(
        SpeakerService,
        "move_lane_span",
        lambda self, from_lane, to_lane, *, timeline_start, timeline_end: {
            "from_lane": from_lane,
            "to_lane": to_lane,
            "source_start": 0.1,
            "source_end": 0.4,
            "mute_region": {"start_s": 0.1, "end_s": 0.4, "fade_out_ms": 10, "fade_in_ms": 10},
            "words_moved": 2,
            "history_head_id": expected_head,
        },
    )

    direct = guest_move_lane_span(
        ws,
        "share:test",
        from_lane="host_a",
        to_lane="host_b",
        timeline_start=0.1,
        timeline_end=0.4,
    )
    assert direct["history_head_id"] == expected_head

    client = TestClient(create_app())
    http_res = client.post(
        f"/api/review/{token}/daw/speaker/move-lane-span",
        json={
            "from_lane": "host_a",
            "to_lane": "host_b",
            "timeline_start": 0.1,
            "timeline_end": 0.4,
        },
    )
    assert http_res.status_code == 200
    assert http_res.json()["history_head_id"] == expected_head

    mcp_res = mcp_ok(
        call_guest_mcp(
            token,
            "guest_speaker_move_lane_span",
            {
                "from_lane": "host_a",
                "to_lane": "host_b",
                "timeline_start": 0.1,
                "timeline_end": 0.4,
            },
        )
    )
    assert mcp_res["history_head_id"] == expected_head
