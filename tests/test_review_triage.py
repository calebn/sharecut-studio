"""Acceptance tests for #5590: single-call review triage, bounded AudioContent clips, and auditable agent pre-resolution."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import math
import shutil
import wave
from pathlib import Path

import numpy as np
import pytest
from mcp.types import AudioContent, TextContent

from host_review import approve_edits_tool
from podcast_mcp.edits.decision_updates import update_pending_edit
from podcast_mcp.edits.decisions import HeldEdit
from podcast_mcp.edits.unsure_words import hold_unsure_cuts
from podcast_mcp.mcp.server import (
    audition_context_tool,
    history_redo,
    history_undo,
    mcp,
    resolve_triage_item_tool,
    triage_review_queue_tool,
)
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.models.editorial import ExactRangeTarget, RangeInterval
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import MAX_AUDIO_CLIP_BYTES, EditService
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError

ROOT = Path(__file__).resolve().parents[1]
ALIGNED_FIXTURE = ROOT / "tests" / "fixtures" / "aligned_dialogue"


@pytest.fixture(autouse=True)
def _dispatcher_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _write_wav(path: Path, samples: np.ndarray, sr: int = 16_000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.rint(np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def _decode_wav_audio_content(block: AudioContent) -> tuple[np.ndarray, int, float, int]:
    assert block.type == "audio"
    assert block.mime_type == "audio/wav"
    raw = base64.b64decode(block.data)
    assert len(raw) <= MAX_AUDIO_CLIP_BYTES
    with wave.open(io.BytesIO(raw), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        sr = wf.getframerate()
        frames = wf.getnframes()
        pcm = np.frombuffer(wf.readframes(frames), dtype="<i2")
    return pcm, sr, frames / sr, len(raw)


def _rms_db(pcm: np.ndarray) -> float:
    arr = pcm.astype(np.float64) / 32767.0
    rms = float(np.sqrt(np.mean(arr**2)))
    return 20.0 * math.log10(max(rms, 1e-12))


def _speech_burst(sr: int, dur: float, amp: float, freq: float = 220.0) -> np.ndarray:
    t = np.arange(int(sr * dur), dtype=np.float64) / sr
    sig = amp * (0.6 * np.sin(2 * math.pi * freq * t) + 0.4 * np.sin(2 * math.pi * (2 * freq) * t))
    return sig.astype(np.float32)


def _make_triage_workspace(tmp_path: Path) -> Path:
    """Create a 2-track 12s episode with speech bursts, quiet room tone, and bleed."""
    sr = 16_000
    n = sr * 12
    rng = np.random.default_rng(42)
    host = (rng.normal(0.0, 0.001, n)).astype(np.float32)
    guest = (rng.normal(0.0, 0.001, n)).astype(np.float32)

    # 1.0 - 2.0s: Host loud own speech (possible_word candidate at 1.2-1.6s)
    host[int(1.0 * sr) : int(2.0 * sr)] += _speech_burst(sr, 1.0, 0.25, 190.0)
    # 4.08 - 4.42s: Host quiet filler "um" inside quiet room tone [3.95, 4.55] (guest silent)
    host[int(4.08 * sr) : int(4.42 * sr)] += _speech_burst(sr, 0.34, 0.04, 210.0)
    # 6.0 - 7.0s: Guest loud speech, quiet bleed onto host
    guest_seg = _speech_burst(sr, 1.0, 0.30, 260.0)
    guest[int(6.0 * sr) : int(7.0 * sr)] += guest_seg
    host[int(6.0 * sr) : int(7.0 * sr)] += 0.08 * guest_seg
    # 9.0 - 10.5s: Host + Guest overlapping speech (for speech_crosses_cut test)
    host[int(9.0 * sr) : int(10.5 * sr)] += _speech_burst(sr, 1.5, 0.18, 200.0)
    guest[int(9.0 * sr) : int(10.5 * sr)] += _speech_burst(sr, 1.5, 0.28, 280.0)

    ws_dir = tmp_path / "ep"
    _write_wav(ws_dir / "raw" / "host.wav", host, sr)
    _write_wav(ws_dir / "raw" / "guest.wav", guest, sr)

    project = EpisodeProject.create("triage-test", str(ws_dir))
    project.tracks.extend(
        [
            Track(
                id="host",
                label="Host",
                speaker="Host",
                role=TrackRole.DIALOGUE,
                media=MediaAsset(
                    path="raw/host.wav", duration_sec=12.0, sample_rate=sr, channels=1
                ),
            ),
            Track(
                id="guest",
                label="Guest",
                speaker="Guest",
                role=TrackRole.DIALOGUE,
                media=MediaAsset(
                    path="raw/guest.wav", duration_sec=12.0, sample_rate=sr, channels=1
                ),
            ),
        ]
    )
    project.clips.extend(
        [
            Clip(
                id="c_host", track_id="host", source_start=0.0, source_end=12.0, timeline_start=0.0
            ),
            Clip(
                id="c_guest",
                track_id="guest",
                source_start=0.0,
                source_end=12.0,
                timeline_start=0.0,
            ),
        ]
    )
    project.transcripts.extend(
        [
            Transcript(
                track_id="host",
                language="en",
                words=[
                    TranscriptWord(text="hello", start=0.2, end=0.7, confidence=0.95),
                    TranscriptWord(
                        text="um",
                        start=4.0,
                        end=4.5,
                        confidence=0.45,
                        alignment_score=0.42,
                        segment_avg_logprob=-1.25,
                        segment_no_speech_prob=0.14,
                        segment_compression_ratio=1.1,
                    ),
                    TranscriptWord(
                        text="bleedword",
                        start=5.5,
                        end=5.9,
                        confidence=0.82,
                        suppressed=True,
                        audibility_status="bleed",
                        dominant_track="guest",
                    ),
                    TranscriptWord(
                        text="echoed",
                        start=6.1,
                        end=6.8,
                        confidence=0.52,
                        suppressed=False,
                        audibility_status="bleed",
                        dominant_track="guest",
                        speaker_match_track="guest",
                        speaker_match_score=0.91,
                        alignment_score=0.31,
                        segment_avg_logprob=-1.4,
                        segment_no_speech_prob=0.22,
                    ),
                    TranscriptWord(text="overlapping", start=9.2, end=9.9, confidence=0.92),
                ],
            ),
            Transcript(
                track_id="guest",
                language="en",
                words=[
                    TranscriptWord(text="actually", start=6.05, end=6.85, confidence=0.96),
                    TranscriptWord(text="important", start=9.1, end=10.2, confidence=0.97),
                ],
            ),
        ]
    )
    # Mark transcript refine gate done so approve_edits_tool runs cleanly
    project.artifacts_dir().mkdir(parents=True, exist_ok=True)
    from podcast_mcp.edits.transcript_refine_status import REFINE_GATE

    REFINE_GATE.mark_done(project, notes="test fixture")

    # Write a precorrect report with a deferred_queue entry
    (project.artifacts_dir() / "transcript_precorrect_report.json").write_text(
        json.dumps(
            {
                "deferred_queue": [
                    {
                        "kind": "low_similarity",
                        "track_a": "host",
                        "track_b": "guest",
                        "text_a": "maybe",
                        "text_b": "daily",
                        "start_a": 7.5,
                        "similarity": 0.32,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    project.edit_decisions.extend(
        [
            EditDecision(
                id="e_possible",
                track_id="host",
                type=EditDecisionType.REMOVE,
                start=1.2,
                end=1.6,
                applied=False,
                review_required=True,
                reason="filler:acoustic:possible_word",
            ),
            EditDecision(
                id="e_unsure",
                track_id="host",
                type=EditDecisionType.REMOVE,
                start=3.95,
                end=4.55,
                applied=False,
                review_required=True,
                reason="filler:um",
            ),
        ]
    )
    return save_project(project)


def test_ac1_single_call_triage_bundle_evidence_and_bucket_ranking(tmp_path: Path) -> None:
    project_path = _make_triage_workspace(tmp_path)

    raw = triage_review_queue_tool(str(project_path))
    assert isinstance(raw, str)
    bundle = json.loads(raw)

    assert bundle["schema_version"] == "review_triage.v1"
    items = bundle["items"]
    assert len(items) >= 4

    # Strict deterministic risk-bucket ordering: human_recommended (0) -> agent_triage (1) -> auto_clearable (2)
    ranks = [item["priority_rank"] for item in items]
    assert ranks == sorted(ranks)
    buckets_present = {item["bucket"] for item in items}
    assert {"human_recommended", "agent_triage", "auto_clearable"} <= buckets_present
    assert sum(bundle["bucket_counts"].values()) == bundle["summary"]["total_items"]

    by_id = {item["item_id"]: item for item in items}

    # possible_word over audible own host voice -> human_recommended
    possible = by_id["edit:e_possible"]
    assert possible["bucket"] == "human_recommended"
    assert possible["acoustic"]["own_rms_db"] is not None
    assert possible["acoustic"]["floor_db"] is not None
    assert possible["acoustic"]["floor_margin_db"] is not None
    assert possible["acoustic"]["floor_margin_db"] > 6.0
    assert "host" in possible["acoustic"]["track_rms_db"]
    assert possible["recommendation"]

    # unsure_word edit -> carries Whisper segment uncertainty, alignment_score, and cross-track suppressed bleed captions
    unsure = by_id["edit:e_unsure"]
    assert "unsure_word" in unsure["flags"]
    assert unsure["model"]["confidence"] == pytest.approx(0.45, abs=1e-3)
    assert unsure["model"]["segment_avg_logprob"] == pytest.approx(-1.25, abs=1e-3)
    assert unsure["model"]["segment_no_speech_prob"] == pytest.approx(0.14, abs=1e-3)
    assert unsure["model"]["alignment_score"] == pytest.approx(0.42, abs=1e-3)
    # Cross-track captions must include BOTH dialogue tracks and suppressed bleed text in the ±3.5s window!
    captions = unsure["cross_track_captions"]
    assert set(captions) == {"host", "guest"}
    assert "bleedword" in captions["host"]["suppressed_text"]
    assert any(
        w["text"] == "bleedword" and w["dominant_track"] == "guest"
        for w in captions["host"]["suppressed_words"]
    )
    assert "actually" in captions["guest"]["audible_text"]

    # Corroborated cross_track_bleed word -> auto_clearable with speaker_match_score & dominant_track
    bleed_item = by_id["word:host:3"]
    assert bleed_item["bucket"] == "auto_clearable"
    assert bleed_item["acoustic"]["dominant_track"] == "guest"
    assert bleed_item["acoustic"]["audibility_reason"] == "cross_track_bleed"
    assert bleed_item["model"]["speaker_match_track"] == "guest"
    assert bleed_item["model"]["speaker_match_score"] == pytest.approx(0.91, abs=1e-3)

    # Deferred queue item from precorrect report is aggregated in the same call
    assert "deferred:0" in by_id
    assert by_id["deferred:0"]["bucket"] == "agent_triage"

    # Bucket filtering works cleanly and invalid bucket fails closed
    only_human_raw = triage_review_queue_tool(str(project_path), buckets=["human_recommended"])
    assert isinstance(only_human_raw, str)
    only_human = json.loads(only_human_raw)
    assert all(row["bucket"] == "human_recommended" for row in only_human["items"])
    with pytest.raises(CodedValueError) as bad_bucket:
        triage_review_queue_tool(str(project_path), buckets=["not_a_bucket"])
    assert bad_bucket.value.code == "invalid_arguments"


def test_triage_keeps_an_unsure_filler_out_of_bulk_clearance(tmp_path: Path) -> None:
    path = _make_triage_workspace(tmp_path)
    project = load_project(path)
    project.meta.agent_review = "required"
    word = next(w for w in project.transcripts[0].words if w.text == "um")
    word.alignment_score = 0.82
    save_project(project)

    bundle = json.loads(str(triage_review_queue_tool(str(path))))
    row = next(item for item in bundle["items"] if item["item_id"] == "edit:e_unsure")
    approved = json.loads(approve_edits_tool(str(path), all_pending=True))

    assert any(h["id"] == "e_unsure" and h["reason"] == "unsure_word" for h in approved["held"])
    assert row["bucket"] == "agent_triage"
    assert "unsure_word" in row["recommendation"]


def test_the_audio_checks_run_on_the_returned_edits_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_path = _make_triage_workspace(tmp_path)
    asked: list[list[str]] = []

    def held_by_checks(
        _self: EditService, ids: list[str], **_: object
    ) -> tuple[list[HeldEdit], list[object]]:
        asked.append(ids)
        return [HeldEdit(i, i, "This cut crosses speech.", "speech_crosses_cut") for i in ids], []

    monkeypatch.setattr(EditService, "held_by_checks", held_by_checks)

    first = json.loads(str(triage_review_queue_tool(str(project_path), limit=1)))
    assert asked == [["e_possible"]]
    assert [row["item_id"] for row in first["items"]] == ["edit:e_possible"]
    assert first["summary"]["unchecked_edits"] == 1
    assert first["bucket_counts"] is first["summary"]["bucket_counts"] is None
    assert "1 of 2 pending edits" in first["summary"]["note"]

    # A hold moves the edit out of the bucket that was asked for, so it is not returned there.
    clear = json.loads(
        str(triage_review_queue_tool(str(project_path), buckets=["agent_triage"], limit=9))
    )
    assert sorted(asked[1]) == ["e_possible", "e_unsure"]
    assert "edit:e_unsure" not in {row["item_id"] for row in clear["items"]}
    assert clear["summary"]["unchecked_edits"] == 0
    assert clear["bucket_counts"]["human_recommended"] == 2


def test_ac2_bounded_audio_content_clips_and_boost_on_audition_and_triage(tmp_path: Path) -> None:
    sr = 16_000
    ws_dir = tmp_path / "clip_ep"
    # Quiet -28 dBFS tone so +12 dB boost stays well below ceiling and measures ~+12 dB accurately
    quiet = _speech_burst(sr, 10.0, 0.04, 240.0)
    # Loud -3 dBFS segment at 7.0-9.5s to verify peak-safe soft ceiling protection
    quiet[int(7.0 * sr) : int(9.5 * sr)] = _speech_burst(sr, 2.5, 0.72, 240.0)
    _write_wav(ws_dir / "raw" / "host.wav", quiet, sr)

    project = EpisodeProject.create("clip-test", str(ws_dir))
    project.tracks.append(
        Track(
            id="host",
            label="Host",
            speaker="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0, sample_rate=sr, channels=1),
        )
    )
    project.clips.append(
        Clip(id="c1", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0)
    )
    project.transcripts.append(
        Transcript(
            track_id="host",
            language="en",
            words=[TranscriptWord(text="whisper", start=2.0, end=2.5, confidence=0.40)],
        )
    )
    project_path = save_project(project)

    # Default include_audio=False preserves exact JSON string return
    plain = audition_context_tool(str(project_path), start_sec=1.0, end_sec=3.0)
    assert isinstance(plain, str)
    assert "audio_clip" not in json.loads(plain)

    # include_audio=True normal vs boost_db=12.0
    normal_blocks = audition_context_tool(
        str(project_path), start_sec=1.0, end_sec=3.0, include_audio=True, boost_db=0.0
    )
    boosted_blocks = audition_context_tool(
        str(project_path), start_sec=1.0, end_sec=3.0, include_audio=True, boost_db=12.0
    )
    assert isinstance(normal_blocks, list) and len(normal_blocks) == 2
    assert isinstance(boosted_blocks, list) and len(boosted_blocks) == 2
    assert isinstance(normal_blocks[0], TextContent) and isinstance(normal_blocks[1], AudioContent)
    assert isinstance(boosted_blocks[0], TextContent) and isinstance(
        boosted_blocks[1], AudioContent
    )

    pcm_norm, sr_norm, dur_norm, _ = _decode_wav_audio_content(normal_blocks[1])
    pcm_boost, sr_boost, dur_boost, _ = _decode_wav_audio_content(boosted_blocks[1])
    assert sr_norm == 16_000 and sr_boost == 16_000
    assert dur_norm == pytest.approx(2.0, abs=0.05)
    assert dur_boost == pytest.approx(2.0, abs=0.05)

    gain_delta = _rms_db(pcm_boost) - _rms_db(pcm_norm)
    assert gain_delta == pytest.approx(12.0, abs=1.0)
    assert int(np.max(np.abs(pcm_boost))) < 32767

    boost_meta = json.loads(boosted_blocks[0].text)["audio_clip"]
    assert boost_meta["boost_db"] == pytest.approx(12.0)
    assert boost_meta["peak_limited"] is False

    # Loud window with +12 dB engages peak-safe ceiling protection with zero int16 clipping overflow
    loud_blocks = audition_context_tool(
        str(project_path), start_sec=7.5, end_sec=9.0, include_audio=True, boost_db=12.0
    )
    assert isinstance(loud_blocks, list)
    assert isinstance(loud_blocks[0], TextContent) and isinstance(loud_blocks[1], AudioContent)
    pcm_loud, _, _, _ = _decode_wav_audio_content(loud_blocks[1])
    assert int(np.max(np.abs(pcm_loud))) < 32767
    assert json.loads(loud_blocks[0].text)["audio_clip"]["peak_limited"] is True

    # Fail closed on duration > 6.0s or out-of-range boost_db
    with pytest.raises(CodedValueError) as over_dur:
        audition_context_tool(str(project_path), start_sec=0.0, end_sec=7.5, include_audio=True)
    assert over_dur.value.code == "invalid_arguments"

    with pytest.raises(CodedValueError) as over_boost:
        audition_context_tool(
            str(project_path), start_sec=1.0, end_sec=2.0, include_audio=True, boost_db=30.0
        )
    assert over_boost.value.code == "invalid_arguments"

    # triage_review_queue_tool with include_audio=True attaches bounded AudioContent clips
    triage_blocks = triage_review_queue_tool(
        str(project_path), include_audio=True, boost_db=12.0, max_audio_clips=2
    )
    assert isinstance(triage_blocks, list) and len(triage_blocks) == 2
    assert isinstance(triage_blocks[0], TextContent) and isinstance(triage_blocks[1], AudioContent)
    triage_payload = json.loads(triage_blocks[0].text)
    assert len(triage_payload["audio_clips"]) == 1
    assert triage_payload["audio_clips"][0]["item_id"] == "word:host:0"
    _, _, triage_dur, _ = _decode_wav_audio_content(triage_blocks[1])
    assert triage_dur <= 6.0

    # End-to-end through MCPServer.call_tool verifies native MCP AudioContent serialization
    call_res = asyncio.run(
        mcp.call_tool(
            "audition_context_tool",
            {
                "project_path": str(project_path),
                "start_sec": 1.0,
                "end_sec": 2.5,
                "include_audio": True,
                "boost_db": 6.0,
            },
        )
    )
    assert not call_res.is_error
    assert any(getattr(block, "type", None) == "audio" for block in call_res.content)

    # Host-only guard: guest MCP tools must NOT expose include_audio
    guest_dir = ROOT / "src" / "podcast_mcp" / "mcp" / "tools" / "guest"
    if guest_dir.is_dir():
        for py in guest_dir.rglob("*.py"):
            assert "include_audio" not in py.read_text(encoding="utf-8")


def test_ac3_auditable_pre_resolution_persistence_undo_and_safety_gate_preservation(
    tmp_path: Path,
) -> None:
    project_path = _make_triage_workspace(tmp_path)
    project = load_project(project_path)
    # Add a clean second filler cut (so bulk approve runs with skip_unsure=True)
    # and a peer-speech-crossing cut at 9.2-10.0s (guest speaks loudly 9.1-10.2s)
    project.edit_decisions.extend(
        [
            EditDecision(
                id="e_clean",
                track_id="host",
                type=EditDecisionType.REMOVE,
                start=2.5,
                end=3.0,
                applied=False,
                review_required=True,
                reason="pause:0.50s",
            ),
            EditDecision(
                id="e_speech_cross",
                track_id="host",
                type=EditDecisionType.REMOVE,
                start=9.2,
                end=10.0,
                applied=False,
                review_required=True,
                reason="nl:cut_range",
            ),
        ]
    )
    save_project(project)

    # Before agent pre-resolution, hold_unsure_cuts holds e_unsure
    held_before: list = []
    remaining_before = hold_unsure_cuts(
        load_project(project_path), ["e_unsure", "e_clean"], 0.7, held_before
    )
    assert remaining_before == ["e_clean"]
    assert [h.edit_id for h in held_before] == ["e_unsure"]

    # Agent pre-resolves e_unsure with auditable rationale
    rationale = "Corroborated isolated filler 'um' on host; guest silent in ±3.5s window"
    res = json.loads(
        resolve_triage_item_tool(
            str(project_path),
            item_id="edit:e_unsure",
            action="clear_unsure",
            rationale=rationale,
        )
    )
    assert res["triage_source"] == "agent"
    assert res["triage_rationale"] == rationale
    assert res["review_required"] is True

    # Survives save/load
    reloaded = load_project(project_path)
    e_unsure = next(e for e in reloaded.edit_decisions if e.id == "e_unsure")
    assert e_unsure.triage_source == "agent"
    assert e_unsure.triage_rationale == rationale

    # Undo/Redo safe via ProjectWorkspace.mutate()
    history_undo(str(project_path))
    undone = load_project(project_path)
    e_undone = next(e for e in undone.edit_decisions if e.id == "e_unsure")
    assert e_undone.triage_source is None
    assert e_undone.triage_rationale is None
    assert e_undone.review_required is True

    history_redo(str(project_path))
    redone = load_project(project_path)
    e_redone = next(e for e in redone.edit_decisions if e.id == "e_unsure")
    assert e_redone.triage_source == "agent"
    assert e_redone.triage_rationale == rationale

    # Bulk approve (skip_unsure=True) lets pre-resolved e_unsure pass unsure_word hold
    # and stamps triage_rationale + triage_source onto AppliedEditRecord in edit_log
    approved = json.loads(approve_edits_tool(str(project_path), ids=["e_unsure", "e_clean"]))
    assert "e_unsure" in approved["ids"]
    assert all(h.get("id") != "e_unsure" for h in approved["held"])
    after_approve = load_project(project_path)
    rec = next(r for r in after_approve.editorial.edit_log if "e_unsure" in r.decision_ids)
    assert rec.triage_source == "agent"
    assert rec.triage_rationale == rationale

    # CRITICAL SAFETY INVARIANT: speech_crosses_cut / cuts_other_speech is NEVER bypassed by triage_source="agent"
    with pytest.raises(CodedValueError) as refused_resolve:
        resolve_triage_item_tool(
            str(project_path),
            item_id="edit:e_speech_cross",
            action="clear_unsure",
            rationale="Attempting to clear peer speech cut",
        )
    assert refused_resolve.value.code == "speech_crosses_cut_requires_override"

    # Even if stamped directly on the model, approve_edits_tool STILL refuses / holds without override_audio_checks=True
    p_stamped = load_project(project_path)
    e_cross = next(e for e in p_stamped.edit_decisions if e.id == "e_speech_cross")
    e_cross.triage_source = "agent"
    e_cross.triage_rationale = "Direct model stamp attempt"
    save_project(p_stamped)

    blocked = json.loads(
        approve_edits_tool(str(project_path), ids=["e_speech_cross"], override_audio_checks=False)
    )
    assert blocked.get("approved_count", 0) == 0
    assert (
        blocked.get("unchanged") is True or "needs_confirmation" in blocked or blocked.get("held")
    )
    assert any(
        e.id == "e_speech_cross" and not e.applied
        for e in load_project(project_path).edit_decisions
    )

    # Word resolution actions (suppress_word / keep_word / correct_word) + dismiss edit
    host_tr = load_project(project_path).transcript_for_track("host")
    assert host_tr is not None
    echo_idx = next(i for i, w in enumerate(host_tr.words) if w.text == "echoed")
    w_sup = json.loads(
        resolve_triage_item_tool(
            str(project_path),
            item_id=f"word:host:{echo_idx}",
            action="suppress_word",
            rationale="Confirmed guest bleed",
        )
    )
    assert w_sup["suppressed"] is True
    assert w_sup["audibility_status"] == "bleed"

    w_kept = json.loads(
        resolve_triage_item_tool(
            str(project_path),
            item_id=f"word:host:{echo_idx}",
            action="keep_word",
            rationale="Auditioned: own voice",
        )
    )
    assert w_kept["suppressed"] is False
    assert w_kept["audibility_status"] == "audible"
    kept_tr = load_project(project_path).transcript_for_track("host")
    assert kept_tr is not None
    assert kept_tr.words[echo_idx].text_source == "agent"

    w_corr = json.loads(
        resolve_triage_item_tool(
            str(project_path),
            item_id=f"word:host:{echo_idx}",
            action="correct_word",
            rationale="Confirmed actual word",
            replacement_text="actually",
        )
    )
    assert w_corr["text"] == "actually"
    assert w_corr["suppressed"] is False
    reloaded_after_corr = load_project(project_path).transcript_for_track("host")
    assert reloaded_after_corr is not None
    assert reloaded_after_corr.words[echo_idx].alignment_score is None
    assert reloaded_after_corr.words[echo_idx].text_source == "agent"

    dismissed = json.loads(
        resolve_triage_item_tool(
            str(project_path),
            item_id="edit:e_possible",
            action="dismiss",
            rationale="False positive acoustic hit",
        )
    )
    assert dismissed["rejected_count"] == 1
    assert all(e.id != "e_possible" for e in load_project(project_path).edit_decisions)


def test_real_human_speech_fixture_triage_and_audio_clip(tmp_path: Path) -> None:
    """Exercise triage_review_queue_tool + audition_context_tool on committed aligned_dialogue human speech."""
    dest = tmp_path / "aligned"
    shutil.copytree(ALIGNED_FIXTURE, dest)
    project_path = dest / "episode.sharecut"
    project = load_project(project_path)
    first_tr = next(tr for tr in project.transcripts if tr.words)
    first_word = first_tr.words[0]
    first_tr.words[0] = first_word.model_copy(update={"confidence": 0.42})
    project.edit_decisions.append(
        EditDecision(
            id="e_real_pw",
            track_id=first_tr.track_id,
            type=EditDecisionType.REMOVE,
            start=first_word.start,
            end=max(first_word.end, first_word.start + 0.25),
            applied=False,
            review_required=True,
            reason="filler:acoustic:possible_word",
        )
    )
    save_project(project)

    blocks = triage_review_queue_tool(
        str(project_path), include_audio=True, boost_db=6.0, max_audio_clips=1
    )
    assert isinstance(blocks, list) and len(blocks) == 2
    assert isinstance(blocks[0], TextContent) and isinstance(blocks[1], AudioContent)
    payload = json.loads(blocks[0].text)
    assert payload["items"]
    top = payload["items"][0]
    assert top["acoustic"]["floor_db"] is not None
    assert top["cross_track_captions"]
    pcm, sr, dur, _ = _decode_wav_audio_content(blocks[1])
    assert sr == 16_000
    assert 0.1 < dur <= 6.0
    assert int(np.max(np.abs(pcm))) > 0

    aud_blocks = audition_context_tool(
        str(project_path),
        start_sec=max(0.0, top["timeline_start_sec"] - 0.5),
        end_sec=top["timeline_end_sec"] + 0.5,
        include_audio=True,
        boost_db=6.0,
    )
    assert isinstance(aud_blocks, list) and len(aud_blocks) == 2
    assert isinstance(aud_blocks[1], AudioContent)
    pcm_aud, sr_aud, dur_aud, _ = _decode_wav_audio_content(aud_blocks[1])
    assert sr_aud == 16_000
    assert 0.1 < dur_aud <= 6.0
    assert int(np.max(np.abs(pcm_aud))) > 0


def test_clear_unsure_preserves_review_required_for_all_pending_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B7: clear_unsure keeps review_required=True so approve_edits_tool(all_pending=True) applies it."""
    project_path = _make_triage_workspace(tmp_path)
    project = load_project(project_path)
    project.edit_decisions = [e for e in project.edit_decisions if e.id == "e_unsure"]
    save_project(project)

    rationale = "Corroborated isolated filler 'um' on host; safe for bulk approval"
    res = json.loads(
        resolve_triage_item_tool(
            str(project_path),
            item_id="edit:e_unsure",
            action="clear_unsure",
            rationale=rationale,
        )
    )
    assert res["review_required"] is True
    assert res["triage_source"] == "agent"

    # Remains visible as auto_clearable in triage while unapplied
    bundle = json.loads(str(triage_review_queue_tool(str(project_path))))
    by_id = {row["item_id"]: row for row in bundle["items"]}
    assert by_id["edit:e_unsure"]["bucket"] == "auto_clearable"

    def unreadable(*args: object, **kwargs: object) -> None:
        raise OSError("audio unreadable")

    with monkeypatch.context() as patch:
        patch.setattr(EditService, "held_by_checks", unreadable)
        unchecked = json.loads(str(triage_review_queue_tool(str(project_path))))
        row = next(item for item in unchecked["items"] if item["item_id"] == "edit:e_unsure")
        assert row["bucket"] == "agent_triage"
        assert "Not checked" in row["recommendation"]

    # approve_edits_tool(all_pending=True) picks it up and applies it with edit_log provenance
    approved = json.loads(approve_edits_tool(str(project_path), all_pending=True))
    assert approved["approved_count"] == 1
    assert approved["ids"] == ["e_unsure"]
    assert not approved["held"]
    after = load_project(project_path)
    rec = next(r for r in after.editorial.edit_log if "e_unsure" in r.decision_ids)
    assert rec.triage_source == "agent"
    assert rec.triage_rationale == rationale


def test_retiming_agent_cleared_edit_invalidates_triage_and_reengages_unsure_hold(
    tmp_path: Path,
) -> None:
    """B8: moving bounds of an agent-cleared edit clears triage provenance and re-engages unsure_word."""
    project_path = _make_triage_workspace(tmp_path)
    project = load_project(project_path)
    host_tr = project.transcript_for_track("host")
    assert host_tr is not None
    # Add a second untriaged low-confidence word at 2.4-2.8s
    host_tr.words.append(TranscriptWord(text="mumble", start=2.4, end=2.8, confidence=0.35))
    save_project(project)

    resolve_triage_item_tool(
        str(project_path),
        item_id="edit:e_unsure",
        action="clear_unsure",
        rationale="Verified filler at 4.0-4.5s",
    )

    ws = ProjectWorkspace.open(project_path)
    updated = update_pending_edit(
        ws.project,
        "e_unsure",
        start=2.35,
        end=2.85,
        snap=False,
        defaults=ws.effective_config(),
    )
    assert updated.triage_source is None
    assert updated.triage_rationale is None

    held_after: list = []
    remaining = hold_unsure_cuts(ws.project, ["e_unsure"], 0.7, held_after)
    assert remaining == []
    assert [h.edit_id for h in held_after] == ["e_unsure"]


def test_resolve_triage_item_refuses_exact_range_edits(tmp_path: Path) -> None:
    """B9: resolve_triage_item_tool preserves exact_range_needs_editor for exact_range edits."""
    project_path = _make_triage_workspace(tmp_path)
    project = load_project(project_path)
    project.edit_decisions.append(
        EditDecision(
            id="e_exact",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=4.0,
            end=4.5,
            applied=False,
            review_required=True,
            reason="range:remove",
            exact_range=ExactRangeTarget(
                intervals=[RangeInterval(start=4.0, end=4.5)],
                track_ids=["host"],
                clips=list(project.clips),
                media_seals={},
            ),
        )
    )
    save_project(project)

    for action in ("clear_unsure", "dismiss"):
        with pytest.raises(CodedPermissionError) as exc_info:
            resolve_triage_item_tool(
                str(project_path),
                item_id="edit:e_exact",
                action=action,
                rationale="Trying to resolve exact range proposal",
            )
        assert exc_info.value.code == "exact_range_needs_editor"
