"""Service, durable store, feed, and clip-export integration tests for #4459."""

from __future__ import annotations

import json
import math
import wave
from pathlib import Path

import pytest

from podcast_mcp.feed.grounded_copy_store import (
    grounded_copy_path,
    mutate_grounded_copy,
    read_accepted_show_note_entries,
    read_grounded_copy,
)
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    SocialClipCandidate,
    Track,
    Transcript,
    TranscriptWord,
    save_project,
)
from podcast_mcp.project.transcript_context import (
    LearnedReplacement,
    learned_id,
    write_learned_replacements,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    ClipService,
    FeedService,
    GroundedCopyService,
    PublishedFeedService,
)
from podcast_mcp.services.document_sync import submit_host_document_command
from podcast_mcp.util.coded_error import CodedValueError


def _write_silence_wav(path: Path, seconds: float = 2.0, sr: int = 16000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00" * int(seconds * sr))


def _words(text: str, start: float, step: float = 0.4) -> list[TranscriptWord]:
    out: list[TranscriptWord] = []
    t = start
    for tok in text.split():
        out.append(
            TranscriptWord(
                text=tok, start=round(t, 3), end=round(t + step * 0.85, 3), confidence=0.98
            )
        )
        t += step
    return out


def _make_episode(tmp_path: Path) -> ProjectWorkspace:
    ws_dir = tmp_path / "ep_grounded"
    ws_dir.mkdir(parents=True)
    project = EpisodeProject.create("Studio Craft", str(ws_dir))
    project.tracks.append(Track(id="t_maya", label="Maya", speaker="Maya"))
    project.clips.append(
        Clip(
            id="c_main",
            track_id="t_maya",
            source_start=0.0,
            source_end=180.0,
            timeline_start=0.0,
        )
    )
    w1 = _words(
        "Today we tested three studio microphones and cut background noise by 40 percent.",
        start=4.0,
    )
    w2 = _words(
        "I will put a link in the show notes to the acoustic checklist at sharecut.studio/guide.",
        start=60.0,
    )
    project.transcripts.append(
        Transcript(
            track_id="t_maya",
            language="en",
            words=[*w1, *w2],
        )
    )
    project.social_clip_candidates.extend(
        [
            SocialClipCandidate(
                id="clip_approved",
                track_id="t_maya",
                start=4.0,
                end=12.0,
                score=0.92,
                title_suggestion="Old raw title",
                caption_suggestion="Old raw caption",
                transcript_excerpt="Today we tested three studio microphones and cut background noise by 40 percent.",
                speaker="Maya",
                review_required=False,
                approved=True,
            ),
            SocialClipCandidate(
                id="clip_pending",
                track_id="t_maya",
                start=60.0,
                end=68.0,
                score=0.71,
                title_suggestion="Unapproved clip",
                transcript_excerpt="link in the show notes",
                speaker="Maya",
                review_required=True,
                approved=False,
            ),
        ]
    )
    save_project(project)
    return ProjectWorkspace.open(ws_dir)


def test_pending_proposals_feed_show_notes_only_after_accept_and_preserve_pins(
    tmp_path: Path,
) -> None:
    ws = _make_episode(tmp_path)
    svc = GroundedCopyService(ws)
    feed = FeedService(ws)

    # Pin an intro first: accepting show-note bullets must keep it intact.
    feed.set("item.intro", "Maya shares her microphone noise test.", "person")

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
        include_detected_callouts=True,
    )
    assert proposed["ungrounded_count"] == 1
    assert len(proposed["proposed_show_notes"]) == 3  # 2 supplied + 1 auto-detected link callout

    good_bullet = proposed["proposed_show_notes"][0]
    bad_bullet = proposed["proposed_show_notes"][1]
    link_bullet = proposed["proposed_show_notes"][2]
    assert good_bullet["grounded"] is True
    assert bad_bullet["grounded"] is False
    assert link_bullet["kind"] == "link_callout"
    assert link_bullet["grounded"] is True

    # Pending proposals must NOT leak into feed show notes before acceptance.
    notes_before = feed.present("notes_html")
    assert isinstance(notes_before, str)
    assert "Highlights" not in notes_before
    assert "Links mentioned" not in notes_before

    # Accepting an ungrounded proposal is refused by default.
    with pytest.raises(CodedValueError) as exc_info:
        svc.decide(accept_ids=[bad_bullet["id"]])
    assert exc_info.value.code == "ungrounded_proposal"

    # Accept the grounded bullet + link callout and reject the ungrounded one.
    decided = svc.decide(
        accept_ids=[good_bullet["id"], link_bullet["id"]],
        reject_ids=[bad_bullet["id"]],
    )
    assert set(decided["accepted_ids"]) == {good_bullet["id"], link_bullet["id"]}
    assert decided["rejected_ids"] == [bad_bullet["id"]]
    assert decided["intro_pinned"] is True
    assert decided["notes_pinned"] is False

    html = decided["feed_notes_html"]
    assert "<p>Maya shares her microphone noise test.</p>" in html
    assert "<p>Highlights</p><ul><li>0:04 Tested 3 studio microphones" in html
    assert "<p>Links mentioned</p><ul><li>1:00 " in html
    assert "FakeCorp" not in html

    # Pinning item.notes protects pinned text: accepting another bullet never overwrites it.
    feed.set("item.notes", "Host hand-written show notes.", "person")
    second = svc.propose(
        show_notes=[
            {
                "at_sec": 60.0,
                "text": "Acoustic checklist available at sharecut.studio/guide.",
            }
        ],
        include_detected_callouts=False,
    )
    second_id = second["proposed_show_notes"][0]["id"]
    after_pin = svc.decide(accept_ids=[second_id])
    assert after_pin["notes_pinned"] is True
    assert after_pin["feed_notes_html"] == "<p>Host hand-written show notes.</p>"
    view = feed.read()
    assert view.item["item.notes"].source.kind == "pinned"
    assert view.item["item.notes"].source.drifted is True


def test_approved_clip_copy_syncs_title_and_enriches_exported_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _make_episode(tmp_path)
    svc = GroundedCopyService(ws)

    # Unapproved clip is refused.
    with pytest.raises(CodedValueError) as exc_info:
        svc.propose(
            clip_copy=[
                {
                    "clip_id": "clip_pending",
                    "title": "Link in the show notes",
                    "post": "Check the acoustic checklist link in the show notes.",
                }
            ],
            include_detected_callouts=False,
        )
    assert exc_info.value.code == "clip_not_approved"

    # Unknown clip is refused.
    with pytest.raises(CodedValueError) as missing_exc:
        svc.propose(
            clip_copy=[{"clip_id": "no_such_clip", "title": "T", "post": "P"}],
            include_detected_callouts=False,
        )
    assert missing_exc.value.code == "social_clip_not_found"

    # Grounded copy for approved clip succeeds and updates clip title + export sidecar on accept.
    proposed = svc.propose(
        clip_copy=[
            {
                "clip_id": "clip_approved",
                "title": "How 3 studio microphones cut noise by 40%",
                "post": "Maya tested 3 studio microphones and cut background noise by 40%.",
            }
        ],
        include_detected_callouts=False,
    )
    cc = proposed["proposed_clip_copy"][0]
    assert cc["grounded"] is True
    svc.decide(accept_ids=[cc["id"]])

    ws.reload()
    updated_clip = next(c for c in ws.project.social_clip_candidates if c.id == "clip_approved")
    assert updated_clip.title_suggestion == "How 3 studio microphones cut noise by 40%"

    # Export clips and verify sidecar JSON carries the accepted post.
    mix = tmp_path / "mix.wav"
    _write_silence_wav(mix, seconds=15.0)
    monkeypatch.setattr(
        "podcast_mcp.services.pipeline.refresh_master", lambda _ws, take, **_: take(mix)
    )
    exported = ClipService(ws).export(ids=["clip_approved"])
    assert len(exported) == 1
    sidecar = json.loads(Path(exported[0]["json"]).read_text(encoding="utf-8"))
    assert sidecar["title_suggestion"] == "How 3 studio microphones cut noise by 40%"
    assert (
        sidecar["caption_suggestion"]
        == "Maya tested 3 studio microphones and cut background noise by 40%."
    )
    assert sidecar["accepted_copy"]["id"] == cc["id"]
    assert sidecar["accepted_copy"]["grounded"] is True

    submit_host_document_command(
        ws.path,
        "UpdateSocialClipDetails",
        {"id": "clip_approved", "title": "Three mics, less noise"},
    )
    ws.reload()
    exported = ClipService(ws).export(ids=["clip_approved"])
    sidecar = json.loads(Path(exported[0]["json"]).read_text(encoding="utf-8"))
    assert sidecar["title_suggestion"] == "Three mics, less noise"

    # Once the words change, the post is no caption any more, and the file says why.
    words = ws.project.transcripts[0].words
    three = next(n for n, word in enumerate(words) if word.text in ("3", "three"))
    submit_host_document_command(
        ws.path,
        "CorrectTranscriptWord",
        {"track_id": ws.project.transcripts[0].track_id, "word_index": three, "text": "four"},
    )
    ws.reload()
    assert svc.check()["ungrounded_count"] == 1
    exported = ClipService(ws).export(ids=["clip_approved"])
    sidecar = json.loads(Path(exported[0]["json"]).read_text(encoding="utf-8"))
    assert "3 studio" not in (sidecar["caption_suggestion"] or "")
    assert sidecar["accepted_copy"]["grounded"] is False
    assert sidecar["accepted_copy"]["issues"]
    ws.project.transcripts = []
    kept = svc.accepted_clip_copy()["clip_approved"]
    assert kept.copy.post.startswith("Maya tested 3") and not kept.outdated


def test_store_rejects_symlinks_and_check_revalidates(tmp_path: Path) -> None:
    ws = _make_episode(tmp_path)
    svc = GroundedCopyService(ws)
    res = svc.propose(
        show_notes=[{"at_sec": 4.0, "text": "Maya tested 3 studio microphones."}],
        include_detected_callouts=False,
    )
    pid = res["proposed_show_notes"][0]["id"]
    checked = svc.check(ids=[pid])
    assert checked["ungrounded_count"] == 0
    assert len(checked["show_notes"]) == 1

    # Symlink store fails closed.
    store_file = grounded_copy_path(ws.project.workspace_path())
    target = tmp_path / "elsewhere.json"
    target.write_text("{}", encoding="utf-8")
    store_file.unlink()
    store_file.symlink_to(target)
    with pytest.raises(CodedValueError) as sym_exc:
        read_grounded_copy(ws.project.workspace_path())
    assert sym_exc.value.code == "grounded_copy_unsafe_path"


def test_subsequent_propose_preserves_decided_bullets_and_link_callouts(tmp_path: Path) -> None:
    ws = _make_episode(tmp_path)
    svc = GroundedCopyService(ws)
    feed = FeedService(ws)

    first = svc.propose(
        show_notes=[
            {
                "at_sec": 4.0,
                "text": "Tested 3 studio microphones and cut background noise by 40%.",
            }
        ],
        include_detected_callouts=True,
    )
    bullet_id = first["proposed_show_notes"][0]["id"]
    callout_id = first["proposed_show_notes"][1]["id"]
    svc.decide(accept_ids=[callout_id], reject_ids=[bullet_id])

    # A second propose() with include_detected_callouts=True AND re-submitting the same bullet
    # must NOT reset already-accepted or already-rejected items back to pending.
    svc.propose(
        show_notes=[
            {
                "at_sec": 4.0,
                "text": "Tested 3 studio microphones and cut background noise by 40%.",
            },
            {
                "at_sec": 60.0,
                "text": "Acoustic checklist available at sharecut.studio/guide.",
            },
        ],
        include_detected_callouts=True,
    )
    doc = read_grounded_copy(ws.project.workspace_path())
    status_by_id = {n.id: n.status for n in doc.show_notes}
    assert status_by_id[callout_id] == "accepted"
    assert status_by_id[bullet_id] == "rejected"
    notes_html = feed.present("notes_html")
    assert isinstance(notes_html, str)
    assert "Links mentioned" in notes_html


def test_replace_pending_drops_only_the_callers_own_pending_rows(tmp_path: Path) -> None:
    ws = _make_episode(tmp_path)
    svc = GroundedCopyService(ws)
    mine = svc.propose(
        show_notes=[{"at_sec": 4.0, "text": "Tested 3 studio microphones."}],
        include_detected_callouts=False,
        author="person",
    )["proposed_show_notes"][0]["id"]
    theirs = svc.propose(
        show_notes=[{"at_sec": 8.0, "text": "Cut background noise by 40%."}],
        include_detected_callouts=False,
        author="agent",
    )["proposed_show_notes"][0]["id"]
    again = svc.propose(
        show_notes=[{"at_sec": 12.0, "text": "A newer agent bullet."}],
        include_detected_callouts=False,
        replace_pending=True,
        author="agent",
    )["proposed_show_notes"][0]["id"]
    rows = {n.id: n.author for n in read_grounded_copy(ws.project.workspace_path()).show_notes}
    assert rows == {mine: "person", again: "agent"}
    assert theirs not in rows


def test_an_identical_agent_proposal_keeps_the_host_row(tmp_path: Path) -> None:
    ws = _make_episode(tmp_path)
    svc = GroundedCopyService(ws)
    note = {"at_sec": 4.0, "text": "Tested 3 studio microphones."}
    clip = {
        "clip_id": "clip_approved",
        "title": "How 3 studio microphones cut noise by 40%",
        "post": "Maya tested 3 studio microphones and cut background noise by 40%.",
    }
    host = svc.propose(
        show_notes=[note], clip_copy=[clip], include_detected_callouts=False, author="person"
    )
    note_id = host["proposed_show_notes"][0]["id"]
    clip_id = host["proposed_clip_copy"][0]["id"]
    svc.propose(
        show_notes=[note], clip_copy=[clip], include_detected_callouts=False, author="agent"
    )
    svc.propose(
        show_notes=[{"at_sec": 8.0, "text": "Cut background noise by 40%."}],
        include_detected_callouts=False,
        replace_pending=True,
        author="agent",
    )
    svc.propose(clip_copy=[], include_detected_callouts=False, replace_pending=True, author="agent")
    doc = read_grounded_copy(ws.project.workspace_path())
    assert {n.id: n.author for n in doc.show_notes}[note_id] == "person"
    assert {c.id: c.author for c in doc.clip_copy}[clip_id] == "person"


def test_the_host_replace_pending_drops_agent_rows(tmp_path: Path) -> None:
    ws = _make_episode(tmp_path)
    svc = GroundedCopyService(ws)
    agent_id = svc.propose(
        show_notes=[{"at_sec": 4.0, "text": "Tested 3 studio microphones."}],
        include_detected_callouts=False,
        author="agent",
    )["proposed_show_notes"][0]["id"]
    host_id = svc.propose(
        show_notes=[{"at_sec": 8.0, "text": "Cut background noise by 40%."}],
        include_detected_callouts=False,
        replace_pending=True,
        author="person",
    )["proposed_show_notes"][0]["id"]
    rows = {n.id for n in read_grounded_copy(ws.project.workspace_path()).show_notes}
    assert rows == {host_id}
    assert agent_id not in rows


@pytest.mark.parametrize("bad_ts", [math.inf, -math.inf, math.nan, -5.0, True, False, "nope"])
def test_propose_rejects_invalid_timestamps(tmp_path: Path, bad_ts: object) -> None:
    ws = _make_episode(tmp_path)
    svc = GroundedCopyService(ws)
    with pytest.raises(CodedValueError) as exc_info:
        svc.propose(
            show_notes=[{"at_sec": bad_ts, "text": "Maya tested 3 studio microphones."}],
            include_detected_callouts=False,
        )
    assert exc_info.value.code == "invalid_timestamp"


def test_parent_symlink_traversal_fails_closed_before_lock_creation(tmp_path: Path) -> None:
    ws = _make_episode(tmp_path)
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    root = ws.project.workspace_path()
    artifacts = root / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    deliver = artifacts / "deliver"
    deliver.symlink_to(outside)

    with pytest.raises(CodedValueError) as read_exc:
        read_grounded_copy(root)
    assert read_exc.value.code == "grounded_copy_unsafe_path"
    assert read_accepted_show_note_entries(ws.project) == ()

    with pytest.raises(CodedValueError) as mut_exc:
        mutate_grounded_copy(root, lambda doc: doc)
    assert mut_exc.value.code == "grounded_copy_unsafe_path"
    assert not (outside / ".grounded_copy.lock").exists()
    assert not (outside / "grounded_copy.json").exists()

    # Also fail closed when artifacts/ itself is a symlink outside the workspace.
    deliver.unlink()
    artifacts.rmdir()
    artifacts.symlink_to(outside)
    with pytest.raises(CodedValueError) as art_exc:
        mutate_grounded_copy(root, lambda doc: doc)
    assert art_exc.value.code == "grounded_copy_unsafe_path"
    assert not (outside / "deliver").exists()


def test_published_feed_service_does_not_leak_live_grounded_notes(tmp_path: Path) -> None:
    ws = _make_episode(tmp_path)
    svc = GroundedCopyService(ws)
    proposed = svc.propose(
        show_notes=[
            {
                "at_sec": 4.0,
                "text": "Tested 3 studio microphones and cut background noise by 40%.",
            }
        ],
        include_detected_callouts=True,
    )
    svc.decide(accept_ids=[n["id"] for n in proposed["proposed_show_notes"]])

    live_html = FeedService(ws).present("notes_html")
    assert isinstance(live_html, str)
    assert "Highlights" in live_html
    assert "Links mentioned" in live_html

    frozen_html = PublishedFeedService(ws, chapters=[]).present("notes_html")
    assert isinstance(frozen_html, str)
    assert "Highlights" not in frozen_html
    assert "Links mentioned" not in frozen_html


def test_clip_copy_decide_and_check_enforce_live_clip_state_and_conflict_guard(
    tmp_path: Path,
) -> None:
    ws = _make_episode(tmp_path)
    svc = GroundedCopyService(ws)

    # Propose two distinct valid options for the same approved clip (one with a Cf char in title).
    proposed = svc.propose(
        clip_copy=[
            {
                "clip_id": "clip_approved",
                "title": "How 3 studio microphones\u200b cut noise by 40%",
                "post": "Maya tested 3 studio microphones and cut background noise by 40%.",
            },
            {
                "clip_id": "clip_approved",
                "title": "3 studio microphones cut noise 40%",
                "post": "Tested 3 studio microphones and cut noise by 40%.",
            },
        ],
        include_detected_callouts=False,
    )
    id1 = proposed["proposed_clip_copy"][0]["id"]
    id2 = proposed["proposed_clip_copy"][1]["id"]
    assert "\u200b" not in proposed["proposed_clip_copy"][0]["title"]

    # Accepting two copy proposals for the same clip in one batch is refused.
    with pytest.raises(CodedValueError) as conflict_exc:
        svc.decide(accept_ids=[id1, id2])
    assert conflict_exc.value.code == "conflicting_decision"

    # Retime clip_approved to 60-68s (different transcript span) -> check() flags stale copy.
    ws.reload()
    target_clip = next(c for c in ws.project.social_clip_candidates if c.id == "clip_approved")
    target_clip.start = 60.0
    target_clip.end = 68.0
    save_project(ws.project)

    checked = svc.check(ids=[id1])
    assert checked["ungrounded_count"] == 1
    assert checked["clip_copy"][0]["start_sec"] == 60.0
    with pytest.raises(CodedValueError) as stale_exc:
        svc.decide(accept_ids=[id1])
    assert stale_exc.value.code == "ungrounded_proposal"

    # Unapproving the clip makes decide() refuse with clip_not_approved and check() flag missing.
    ws.reload()
    target_clip = next(c for c in ws.project.social_clip_candidates if c.id == "clip_approved")
    target_clip.start = 4.0
    target_clip.end = 12.0
    target_clip.approved = False
    save_project(ws.project)
    with pytest.raises(CodedValueError) as unapproved_exc:
        svc.decide(accept_ids=[id1])
    assert unapproved_exc.value.code == "clip_not_approved"
    assert svc.check(ids=[id1])["clip_copy"][0]["grounding_issues"][0]["kind"] == (
        "missing_evidence"
    )

    # Deleting the clip makes decide() refuse with social_clip_not_found.
    ws.reload()
    ws.project.social_clip_candidates = [
        c for c in ws.project.social_clip_candidates if c.id != "clip_approved"
    ]
    save_project(ws.project)
    with pytest.raises(CodedValueError) as deleted_exc:
        svc.decide(accept_ids=[id1])
    assert deleted_exc.value.code == "social_clip_not_found"


def _propose_wazzu_bullet(ws: ProjectWorkspace) -> list[str]:
    proposed = GroundedCopyService(ws).propose(
        show_notes=[
            {
                "at_sec": 4.0,
                "text": "Tested studio microphones with Wazzu.",
                "source_quote": "tested three studio microphones",
            }
        ],
        include_detected_callouts=False,
    )
    bullet = proposed["proposed_show_notes"][0]
    return [i["kind"] for i in bullet["grounding_issues"]]


def _write_learned_wazzu(ws: ProjectWorkspace) -> None:
    write_learned_replacements(
        ws.project.workspace_path(),
        [
            LearnedReplacement(
                id=learned_id("wazoo", "Wazzu"),
                match="wazoo",
                replace="Wazzu",
                match_type="word",
                added_at="",
            )
        ],
    )


def test_learned_replacement_names_ground_only_while_active(tmp_path: Path) -> None:
    ws = _make_episode(tmp_path)
    assert "unsupported_name" in _propose_wazzu_bullet(ws)
    _write_learned_wazzu(ws)
    assert "unsupported_name" not in _propose_wazzu_bullet(ws)
    (ws.project.workspace_path() / "show_glossary.yaml").write_text(
        "replacements:\n  - match: wazzu\n    replace: Wazoo\n    match_type: word\n"
    )
    assert "unsupported_name" in _propose_wazzu_bullet(ws)
