"""HTTP route and Deliver status tests for grounded show notes & approved-clip copy (#4459)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from tests.test_grounded_copy_service import _make_episode

from podcast_mcp.gui.server import create_app
from podcast_mcp.services.document import DeliverService, FeedService, GroundedCopyService
from podcast_mcp.services.document.deliver import deliver_outputs_empty


def test_grounded_copy_http_routes_list_check_decide_and_preserve_pins(tmp_path: Path) -> None:
    ws = _make_episode(tmp_path)
    proj = str(ws.path)
    svc = GroundedCopyService(ws)
    FeedService(ws).set("item.intro", "Pinned intro line.", "person")

    proposed = svc.propose(
        show_notes=[
            {
                "at_sec": 4.0,
                "text": "Tested 3 studio microphones and cut background noise by 40%.",
                "source_quote": "tested three studio microphones and cut background noise by 40 percent",
            },
            {
                "at_sec": 4.0,
                "text": "Sponsored by FakeCorp with 99% off.",
            },
        ],
        clip_copy=[
            {
                "clip_id": "clip_approved",
                "title": "3 studio microphones cut noise 40%",
                "post": "Maya tested 3 studio microphones and cut background noise by 40%.",
            }
        ],
        include_detected_callouts=True,
    )
    good_id = proposed["proposed_show_notes"][0]["id"]
    bad_id = proposed["proposed_show_notes"][1]["id"]
    callout_id = proposed["proposed_show_notes"][2]["id"]
    clip_prop_id = proposed["proposed_clip_copy"][0]["id"]

    app = create_app(served_project=ws.path)
    client = TestClient(app, client=("127.0.0.1", 50000))

    # 1. GET /api/feed/grounded-copy lists pending proposals, callouts, and approved clips.
    listed = client.get("/api/feed/grounded-copy", params={"path": proj})
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert len(body["show_notes"]) == 3
    assert len(body["clip_copy"]) == 1
    assert len(body["link_callouts_detected"]) == 1
    assert body["intro_pinned"] is True
    assert body["notes_pinned"] is False

    # 2. POST /api/feed/grounded-copy/check re-verifies grounding.
    checked = client.post("/api/feed/grounded-copy/check", json={"path": proj})
    assert checked.status_code == 200, checked.text
    assert checked.json()["checked"]["ungrounded_count"] == 1

    # 3. Accepting an ungrounded proposal is refused with HTTP 400 + coded error.
    refused = client.post(
        "/api/feed/grounded-copy/decide",
        json={"path": proj, "accept_ids": [bad_id]},
    )
    assert refused.status_code == 400
    assert refused.headers["X-Sharecut-Error-Code"] == "ungrounded_proposal"

    # 4. Unknown proposal id returns HTTP 404.
    missing = client.post(
        "/api/feed/grounded-copy/decide",
        json={"path": proj, "accept_ids": ["sn_missing_id"]},
    )
    assert missing.status_code == 404
    assert missing.headers["X-Sharecut-Error-Code"] == "proposal_not_found"

    # 5. Accepting grounded bullets + clip copy and rejecting bad bullet updates feed & clip title.
    decided = client.post(
        "/api/feed/grounded-copy/decide",
        json={
            "path": proj,
            "accept_ids": [good_id, callout_id, clip_prop_id],
            "reject_ids": [bad_id],
        },
    )
    assert decided.status_code == 200, decided.text
    payload = decided.json()
    assert set(payload["decision"]["accepted_ids"]) == {good_id, callout_id, clip_prop_id}
    assert payload["decision"]["rejected_ids"] == [bad_id]
    notes_html = payload["feed"]["view"]["notesHtml"]
    assert "<p>Pinned intro line.</p>" in notes_html
    assert "Highlights" in notes_html
    assert "Links mentioned" in notes_html
    assert "FakeCorp" not in notes_html

    ws.reload()
    approved_clip = next(c for c in ws.project.social_clip_candidates if c.id == "clip_approved")
    assert approved_clip.title_suggestion == "3 studio microphones cut noise 40%"


def test_deliver_outputs_empty_and_feed_row_reflect_grounded_show_notes(tmp_path: Path) -> None:
    ws = _make_episode(tmp_path)
    # Initially no feed file, no pins, no show, no grounded show notes -> feed holds nothing.
    assert deliver_outputs_empty(ws)["feed"] is True
    row_empty = next(r for r in DeliverService(ws).status(role="host").rows if r.id == "feed")
    assert row_empty.state == "queued"
    assert row_empty.holds_nothing is True

    # Proposing pending show notes makes feed non-empty and surfaces review prompt.
    svc = GroundedCopyService(ws)
    proposed = svc.propose(
        show_notes=[
            {
                "at_sec": 4.0,
                "text": "Tested 3 studio microphones and cut background noise by 40%.",
            }
        ],
        include_detected_callouts=False,
    )
    pid = proposed["proposed_show_notes"][0]["id"]
    assert deliver_outputs_empty(ws)["feed"] is False
    row_pending = next(r for r in DeliverService(ws).status(role="host").rows if r.id == "feed")
    assert row_pending.state == "needs-you"
    assert "1 note proposal to review" in row_pending.status
    assert row_pending.holds_nothing is False

    # Guest editors must never see host-only pending grounded-copy review prompts.
    assert deliver_outputs_empty(ws, include_host_only=False)["feed"] is True
    editor_status = DeliverService(ws).status(role="editor")
    editor_feed = next(r for r in editor_status.rows if r.id == "feed")
    assert editor_feed.state == "queued"
    assert "proposal" not in editor_feed.status
    assert editor_feed.holds_nothing is True
    assert editor_status.next != "feed"

    # Accepting the proposal keeps feed non-empty for both host and editor and clears pending state.
    svc.decide(accept_ids=[pid])
    assert deliver_outputs_empty(ws)["feed"] is False
    assert deliver_outputs_empty(ws, include_host_only=False)["feed"] is False
    row_accepted = next(r for r in DeliverService(ws).status(role="host").rows if r.id == "feed")
    assert row_accepted.state == "queued"
    assert "proposal" not in row_accepted.status

    # Rejecting the only proposal (with no pins/show/feed file) returns feed to holds_nothing=True.
    svc.decide(reject_ids=[pid])
    assert deliver_outputs_empty(ws)["feed"] is True
