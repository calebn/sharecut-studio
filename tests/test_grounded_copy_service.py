"""Service, durable store, feed, and clip-export integration tests for #4459."""

from __future__ import annotations

import json
import wave
from pathlib import Path

import pytest

from podcast_mcp.feed.grounded_copy_store import grounded_copy_path, read_grounded_copy
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    SocialClipCandidate,
    Track,
    Transcript,
    TranscriptWord,
    save_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import ClipService, FeedService, GroundedCopyService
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


def test_approved_clip_copy_syncs_title_and_enriches_exported_sidecar(tmp_path: Path) -> None:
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
    _write_silence_wav(ws.project.workspace_path() / "artifacts" / "premix.wav", seconds=15.0)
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
