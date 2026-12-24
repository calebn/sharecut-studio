"""Tests for reviewable pending chapter, ducking, and envelope operations."""

from __future__ import annotations

import json
import math
import wave
from array import array
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.comment_remap import (
    shift_pending_decisions_for_insert,
    shift_pending_decisions_for_replace,
)
from podcast_mcp.edits.cut_application import approve_edits, assess_source_offer
from podcast_mcp.edits.decisions import (
    HeldEdit,
    edit_impact_report,
    reject_edits,
    unplayed_pending_ids,
)
from podcast_mcp.edits.edit_reasons import (
    NL_CHAPTER_REASON,
    NL_DUCKING_REASON,
    NL_ENVELOPE_REASON,
)
from podcast_mcp.edits.envelope_ripple import open_levels
from podcast_mcp.edits.pending_ops import (
    PENDING_OP_TYPES,
    apply_pending_op,
    is_pending_op,
    propose_chapter,
    propose_ducking,
    propose_envelope,
)
from podcast_mcp.edits.pending_preview import (
    SUGGEST_REASON_CHAPTER,
    _timeline_shift,
    apply_for_suggested,
    resolve_pending_preview,
)
from podcast_mcp.edits.source_removals import cut_label
from podcast_mcp.edits.tighten_hits import why_line
from podcast_mcp.engines.envelope_fades import fade_point_id
from podcast_mcp.gui.mapper import map_pending_edits_to_timeline
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    Clip,
    CutIntent,
    EditDecision,
    EditDecisionType,
    EditTimebase,
    EnvelopePoint,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    save_project,
)
from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME
from podcast_mcp.project.store import ProjectStore, WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EditService, HistoryService
from podcast_mcp.util.coded_error import CodedValueError


@pytest.fixture(autouse=True)
def _dispatcher_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _write_silence_wav(path: Path, duration_sec: float = 30.0, rate: int = 16_000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(duration_sec * rate)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(array("h", [0] * n).tobytes())


def _seed_workspace(tmp_path: Path, *, refine_done: bool = False) -> ProjectWorkspace:
    ws_dir = tmp_path / "episode"
    ws = ProjectWorkspace.create(ws_dir, "pending-ops")
    host_wav = ws_dir / "raw" / "host.wav"
    music_wav = ws_dir / "raw" / "music.wav"
    _write_silence_wav(host_wav, 30.0)
    _write_silence_wav(music_wav, 30.0)

    def seed(p: EpisodeProject) -> None:
        p.timeline.tracks = [
            Track(
                id="host",
                label="Host",
                speaker="Host",
                role=TrackRole.DIALOGUE,
                media=MediaAsset(
                    path="raw/host.wav", duration_sec=30.0, sample_rate=16_000, channels=1
                ),
            ),
            Track(
                id="music",
                label="Music",
                role=TrackRole.MUSIC,
                media=MediaAsset(
                    path="raw/music.wav", duration_sec=30.0, sample_rate=16_000, channels=1
                ),
            ),
        ]
        p.timeline.clips = [
            Clip(
                id="c_host",
                track_id="host",
                source_start=0.0,
                source_end=30.0,
                timeline_start=0.0,
            ),
            Clip(
                id="c_music",
                track_id="music",
                source_start=0.0,
                source_end=30.0,
                timeline_start=0.0,
            ),
        ]
        p.timeline.duration_sec = 30.0
        p.transcripts = [
            Transcript(
                track_id="host",
                language="en",
                words=[
                    TranscriptWord(text="hello", start=2.0, end=2.5, confidence=0.98),
                    TranscriptWord(text="there", start=2.6, end=3.2, confidence=0.98),
                    TranscriptWord(text="um", start=10.0, end=10.4, confidence=0.99),
                    TranscriptWord(text="friends", start=12.0, end=13.0, confidence=0.98),
                ],
                user_edited=refine_done,
            )
        ]

    ws.mutate("before seed", "after seed", seed)
    return ws


def test_propose_chapter_ducking_envelope_leave_targets_unchanged(tmp_path: Path) -> None:
    ws = _seed_workspace(tmp_path)
    defaults = load_defaults()
    project = ws.project

    chapter_dec = propose_chapter(
        project,
        time=12.5,
        title="  Topic One  ",
        end=25.0,
        url="https://example.com/1",
    )
    duck_dec = propose_ducking(
        project,
        music_track_id="music",
        depth_db=-15.0,
        defaults=defaults,
    )
    env_dec = propose_envelope(
        project,
        track_id="music",
        points=[{"id": "p1", "time": 0.0, "value": 1.0}, {"id": "p2", "time": 10.0, "value": 0.25}],
        expected_points=[],
    )

    assert project.chapters == []
    assert project.mix.automation_envelopes == []
    assert [d.id for d in project.edit_decisions] == [chapter_dec.id, duck_dec.id, env_dec.id]
    for dec in (chapter_dec, duck_dec, env_dec):
        assert is_pending_op(dec)
        assert dec.type in PENDING_OP_TYPES
        assert dec.applied is False
        assert dec.review_required is True
        assert dec.timebase == EditTimebase.TIMELINE

    assert chapter_dec.track_id is None
    assert chapter_dec.reason == NL_CHAPTER_REASON
    assert chapter_dec.start == 12.5
    assert chapter_dec.end == 25.0
    assert chapter_dec.chapter_proposal is not None
    assert chapter_dec.chapter_proposal.title == "Topic One"
    assert chapter_dec.chapter_proposal.url == "https://example.com/1"

    assert duck_dec.track_id == "music"
    assert duck_dec.track_ids == ["music"]
    assert duck_dec.reason == NL_DUCKING_REASON
    assert duck_dec.ducking_proposal is not None
    assert duck_dec.ducking_proposal.target_track_ids == ["music"]
    assert duck_dec.ducking_proposal.resolved_depth_db == -15.0
    assert (duck_dec.ducking_proposal.point_count or 0) > 0
    assert (duck_dec.ducking_proposal.region_count or 0) > 0

    assert env_dec.track_id == "music"
    assert env_dec.reason == NL_ENVELOPE_REASON
    assert env_dec.envelope_proposal is not None
    assert len(env_dec.envelope_proposal.points) == 2
    assert env_dec.envelope_proposal.expected_points == []

    # Never falsely flagged as unplayed source cuts
    assert unplayed_pending_ids(project) == []


def test_labels_why_lines_and_gui_mapper_handle_pending_ops(tmp_path: Path) -> None:
    ws = _seed_workspace(tmp_path)
    defaults = load_defaults()
    project = ws.project

    c = propose_chapter(project, time=65.0, title="Deep Dive")
    d = propose_ducking(project, track_ids=["music"], depth_db=-12.0, defaults=defaults)
    e = propose_envelope(
        project,
        track_id="music",
        points=[EnvelopePoint(id="a", time=0.0, value=0.8)],
    )

    assert "Deep Dive" in cut_label(project, c)
    assert "Duck" in cut_label(project, d)
    assert "volume envelope" in cut_label(project, e)

    assert why_line(c, speaker_name=None) == "Chapter “Deep Dive”"
    assert why_line(d, speaker_name=None) == "Duck music (-12 dB)"
    assert why_line(e, speaker_name="Music") == "Set Music volume envelope"

    mapped = map_pending_edits_to_timeline(project, [c, d, e])
    assert [row["type"] for row in mapped] == ["add_chapter", "apply_ducking", "set_envelope"]
    assert mapped[0]["track_id"] == ""
    assert mapped[0]["mappable"] is True
    assert mapped[0]["timeline_start"] == 65.0
    assert mapped[1]["track_id"] == "music"
    assert mapped[2]["track_id"] == "music"


def test_apply_pending_op_direct_updates_state_and_edit_log(tmp_path: Path) -> None:
    ws = _seed_workspace(tmp_path)
    defaults = load_defaults()
    project = ws.project

    c = propose_chapter(project, time=5.0, title="Intro", url="https://example.com")
    apply_pending_op(project, c, defaults=defaults)

    assert c.applied is True
    assert [(ch.time, ch.title, ch.image_url) for ch in project.chapters] == [
        (5.0, "Intro", "https://example.com")
    ]
    assert project.editorial.edit_log[-1].operation == "add_chapter"
    assert project.editorial.edit_log[-1].decision_ids == [c.id]


def test_service_approve_and_history_undo_redo_for_each_op(tmp_path: Path) -> None:
    ws = _seed_workspace(tmp_path, refine_done=False)
    edits = EditService(ws)
    history = HistoryService(ws)

    # Note: refine_done=False! Pending-op-only approve bypasses the audio-cut refine gate.
    ch_dec = edits.propose_chapter(time=4.0, title="Chapter 1")
    duck_dec = edits.propose_ducking(track_ids=["music"], depth_db=-18.0)
    assert ws.project.chapters == []
    assert ws.project.mix.automation_envelopes == []

    # Approve chapter
    assert edits.approve([ch_dec.id]) == 1
    assert [(ch.time, ch.title) for ch in ws.project.chapters] == [(4.0, "Chapter 1")]
    assert [d.id for d in ws.project.edit_decisions] == [duck_dec.id]
    assert ws.project.editorial.edit_log[-1].operation == "add_chapter"

    # Approve ducking
    assert edits.approve([duck_dec.id]) == 1
    assert ws.project.edit_decisions == []
    env = ws.project.volume_envelope_for("music")
    assert env is not None
    assert len(env.points) > 0
    assert min(p.value for p in env.points) < 0.2
    assert ws.project.editorial.edit_log[-1].operation == "apply_ducking"

    # Propose & approve envelope replacement using current baseline
    baseline = [{"id": p.id, "time": p.time, "value": p.value} for p in env.points]
    env_dec = edits.propose_envelope(
        track_id="music",
        points=[{"id": "k1", "time": 0.0, "value": 0.5}, {"id": "k2", "time": 20.0, "value": 0.5}],
        expected_points=baseline,
    )
    assert edits.approve([env_dec.id]) == 1
    updated_env = ws.project.volume_envelope_for("music")
    assert updated_env is not None
    assert [(p.id, p.time, p.value) for p in updated_env.points] == [
        ("k1", 0.0, 0.5),
        ("k2", 20.0, 0.5),
    ]
    assert ws.project.editorial.edit_log[-1].operation == "set_envelope"

    # Impact report should not count pending ops as removed audio
    impact = edit_impact_report(ws.project)
    assert impact["total_removed_sec"] == 0.0
    assert impact["applied_count"] == 0

    # History undo/redo works cleanly across envelope -> ducking -> chapter
    history.undo()
    reverted_env = ws.project.volume_envelope_for("music")
    assert reverted_env is not None
    assert len(reverted_env.points) == len(baseline)
    assert [d.id for d in ws.project.edit_decisions] == [env_dec.id]

    history.redo()
    redone_env = ws.project.volume_envelope_for("music")
    assert redone_env is not None
    assert [(p.id, p.time, p.value) for p in redone_env.points] == [
        ("k1", 0.0, 0.5),
        ("k2", 20.0, 0.5),
    ]

    # Undo back past ducking and chapter
    history.undo()  # undo envelope approve
    history.undo()  # undo envelope propose
    history.undo()  # undo ducking approve
    assert ws.project.volume_envelope_for("music") is None
    history.undo()  # undo chapter approve
    assert ws.project.chapters == []


def test_reject_removes_pending_ops_without_mutating_targets(tmp_path: Path) -> None:
    ws = _seed_workspace(tmp_path)
    edits = EditService(ws)

    ch_dec = edits.propose_chapter(time=1.0, title="Skip me")
    duck_dec = edits.propose_ducking(track_ids=["music"])
    env_dec = edits.propose_envelope(
        track_id="music",
        points=[{"id": "p1", "time": 0.0, "value": 0.4}],
    )

    removed = edits.reject([ch_dec.id, duck_dec.id, env_dec.id])
    assert removed == 3
    assert ws.project.edit_decisions == []
    assert ws.project.chapters == []
    assert ws.project.mix.automation_envelopes == []
    assert ws.project.editorial.edit_log == []

    # Direct domain reject_edits works identically
    d2 = propose_chapter(ws.project, time=2.0, title="Also skip")
    assert reject_edits(ws.project, [d2.id]) == 1
    assert ws.project.chapters == []


def test_mixed_batch_approval_applies_atomically_and_rolls_back_on_error(tmp_path: Path) -> None:
    ws = _seed_workspace(tmp_path, refine_done=True)
    edits = EditService(ws)
    defaults = load_defaults()

    # Stage an ordinary source cut (around "um" at 10.0-10.4) + chapter + ducking
    cut_dec = EditDecision(
        id="cut_um",
        track_id="host",
        type=EditDecisionType.REMOVE,
        start=10.0,
        end=10.4,
        reason="filler:um",
        review_required=True,
        applied=False,
    )
    ws.mutate("add cut", "added cut", lambda p: p.edit_decisions.append(cut_dec))
    ch_dec = edits.propose_chapter(time=15.0, title="After Um")
    duck_dec = edits.propose_ducking(track_ids=["music"], depth_db=-12.0)

    # Atomic mixed batch approval succeeds
    applied = edits.approve(
        [cut_dec.id, ch_dec.id, duck_dec.id],
        application_intent=CutIntent.HUMAN_BOUNDARIES,
    )
    assert applied == 3
    assert ws.project.edit_decisions == []
    assert [(c.time, c.title) for c in ws.project.chapters] == [(15.0, "After Um")]
    assert ws.project.volume_envelope_for("music") is not None
    assert len(ws.project.editorial.edit_log) >= 3

    # Now test rollback atomicity: propose valid envelope, change envelope underneath, then
    # approve [chapter, stale_envelope] in one batch and verify both roll back atomically.
    current_env = ws.project.volume_envelope_for("music")
    assert current_env is not None
    current_baseline = [{"id": p.id, "time": p.time, "value": p.value} for p in current_env.points]
    bad_env = edits.propose_envelope(
        track_id="music",
        points=[{"id": "x1", "time": 1.0, "value": 0.9}],
        expected_points=current_baseline,
    )
    ch2 = edits.propose_chapter(time=20.0, title="Should Roll Back")
    # Mutate the underlying envelope so bad_env's baseline becomes stale at approve time
    ws.mutate(
        "drift",
        "drifted",
        lambda p: p.automation_envelopes.__setitem__(
            0,
            AutomationEnvelope(
                track_id="music",
                points=[AutomationPoint(id="drift", time=0.0, value=0.7)],
            ),
        ),
    )
    before_chapters = list(ws.project.chapters)
    before_env = ws.project.volume_envelope_for("music")

    with pytest.raises(CodedValueError, match="changed since"):
        approve_edits(
            ws.project,
            [ch2.id, bad_env.id],
            defaults=defaults,
            application_intent=CutIntent.HUMAN_BOUNDARIES,
        )

    assert ws.project.chapters == before_chapters
    assert ws.project.volume_envelope_for("music") == before_env
    assert {d.id for d in ws.project.edit_decisions} == {ch2.id, bad_env.id}


def test_validation_refuses_invalid_inputs_without_mutating_project(tmp_path: Path) -> None:
    ws = _seed_workspace(tmp_path)
    defaults = load_defaults()
    project = ws.project

    # Chapter validation
    with pytest.raises(CodedValueError, match="A chapter needs a title"):
        propose_chapter(project, time=1.0, title="   ")
    with pytest.raises(CodedValueError, match=">= 0"):
        propose_chapter(project, time=-1.0, title="Bad")
    with pytest.raises(CodedValueError, match="finite"):
        propose_chapter(project, time=math.nan, title="Bad")
    with pytest.raises(CodedValueError, match=">= time"):
        propose_chapter(project, time=10.0, title="Bad", end=5.0)

    # Ducking validation
    with pytest.raises(CodedValueError) as missing_track:
        propose_ducking(project, track_ids=["nope"], defaults=defaults)
    assert missing_track.value.code == "ducking_unknown_track"

    with pytest.raises(CodedValueError) as dialogue_target:
        propose_ducking(project, track_ids=["host"], defaults=defaults)
    assert dialogue_target.value.code == "ducking_dialogue_target"

    with pytest.raises(CodedValueError) as bad_param:
        propose_ducking(project, track_ids=["music"], depth_db=6.0, defaults=defaults)
    assert bad_param.value.code == "ducking_bad_param"

    # Envelope validation
    with pytest.raises(CodedValueError) as env_missing:
        propose_envelope(project, track_id="missing", points=[])
    assert env_missing.value.code == "envelope_track_missing"

    with pytest.raises(CodedValueError) as out_of_range:
        propose_envelope(
            project,
            track_id="music",
            points=[{"id": "p1", "time": 999.0, "value": 0.5}],
        )
    assert out_of_range.value.code == "out_of_range"

    with pytest.raises(CodedValueError) as dup_ids:
        propose_envelope(
            project,
            track_id="music",
            points=[
                {"id": "dup", "time": 1.0, "value": 0.5},
                {"id": "dup", "time": 2.0, "value": 0.5},
            ],
        )
    assert dup_ids.value.code == "invalid_envelope_proposal"

    with pytest.raises(CodedValueError) as conflict:
        propose_envelope(
            project,
            track_id="music",
            points=[{"id": "p1", "time": 1.0, "value": 0.5}],
            expected_points=[{"id": "stale", "time": 0.0, "value": 1.0}],
        )
    assert conflict.value.code == "document_conflict"

    assert project.edit_decisions == []
    assert project.chapters == []
    assert project.mix.automation_envelopes == []


def test_backward_compat_project_store_loads_legacy_decisions_without_proposal_fields(
    tmp_path: Path,
) -> None:
    ws_dir = tmp_path / "legacy"
    project = EpisodeProject.create("legacy", ws_dir)
    project.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE))
    project.edit_decisions.append(
        EditDecision(
            id="old_cut",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=1.0,
            end=2.0,
            applied=False,
            review_required=True,
        )
    )
    project_path = ws_dir / EPISODE_PROJECT_FILENAME
    save_project(project, project_path)

    raw = json.loads(project_path.read_text(encoding="utf-8"))
    raw["version"] = "2.7"
    for key in ("chapter_proposal", "ducking_proposal", "envelope_proposal"):
        raw["editorial"]["edit_decisions"][0].pop(key, None)
    project_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")

    loaded = ProjectStore(project_path).load()
    assert loaded.version == "2.32"
    (dec,) = loaded.edit_decisions
    assert dec.id == "old_cut"
    assert dec.chapter_proposal is None
    assert dec.ducking_proposal is None
    assert dec.envelope_proposal is None


def test_pending_preview_zero_shift_for_ducking_and_envelope_and_unavailable_for_chapter(
    tmp_path: Path,
) -> None:
    ws = _seed_workspace(tmp_path)
    defaults = load_defaults()
    project = ws.project

    ch_dec = propose_chapter(project, time=0.0, title="Whole Show", end=30.0)
    env_dec = propose_envelope(
        project,
        track_id="music",
        points=[{"id": "p1", "time": 0.0, "value": 1.0}, {"id": "p2", "time": 30.0, "value": 0.3}],
        expected_points=[],
    )
    duck_dec = propose_ducking(project, track_ids=["music"], depth_db=-12.0, defaults=defaults)
    duck_dec.start = 0.0
    duck_dec.end = 30.0

    ch_win = resolve_pending_preview(project, ch_dec.id)
    assert ch_win.suggest_reason == SUGGEST_REASON_CHAPTER

    env_win = resolve_pending_preview(project, env_dec.id)
    assert env_win.suggest_reason is None
    env_copy = project.model_copy(deep=True)
    env_play_end = apply_for_suggested(env_copy, env_win, defaults=defaults)
    assert _timeline_shift(env_copy.editorial.edit_log[-1]) == 0.0
    assert env_play_end == pytest.approx(env_win.play_end)

    duck_win = resolve_pending_preview(project, duck_dec.id)
    assert duck_win.suggest_reason is None
    duck_copy = project.model_copy(deep=True)
    duck_play_end = apply_for_suggested(duck_copy, duck_win, defaults=defaults)
    assert _timeline_shift(duck_copy.editorial.edit_log[-1]) == 0.0
    assert duck_play_end == pytest.approx(duck_win.play_end)

    ch_copy = project.model_copy(deep=True)
    apply_pending_op(ch_copy, ch_copy.edit_decisions[0], defaults=defaults)
    assert _timeline_shift(ch_copy.editorial.edit_log[-1]) == 0.0


def test_held_by_checks_and_partial_approve_hold_stale_or_missing_track_pending_ops(
    tmp_path: Path,
) -> None:
    ws = _seed_workspace(tmp_path)
    edits = EditService(ws)
    defaults = load_defaults()

    healthy_ch = edits.propose_chapter(time=5.0, title="Healthy Chapter")
    stale_env = edits.propose_envelope(
        track_id="music",
        points=[{"id": "e1", "time": 1.0, "value": 0.5}],
        expected_points=[],
    )
    stale_duck_token = edits.propose_ducking(
        track_ids=["music"],
        depth_db=-12.0,
    )
    stale_duck_points = edits.propose_ducking(
        track_ids=["music"],
        depth_db=-15.0,
        expected_points=[],
    )
    missing_track_env = edits.propose_envelope(
        track_id="music",
        points=[{"id": "e2", "time": 2.0, "value": 0.4}],
    )

    def drift(p: EpisodeProject) -> None:
        p.automation_envelopes = [
            AutomationEnvelope(
                track_id="music",
                points=[AutomationPoint(id="drifted", time=0.0, value=0.7)],
            )
        ]
        for dec in p.edit_decisions:
            if dec.id == stale_duck_token.id and dec.ducking_proposal is not None:
                dec.ducking_proposal = dec.ducking_proposal.model_copy(
                    update={"expected_plan_token": "stale-token"}
                )
            if dec.id == missing_track_env.id and dec.envelope_proposal is not None:
                dec.track_id = "deleted_music"
                dec.envelope_proposal = dec.envelope_proposal.model_copy(
                    update={"track_id": "deleted_music"}
                )

    ws.mutate("drift", "drifted", drift)

    held, asked = edits.held_by_checks()
    assert asked == []
    held_by_id = {item.edit_id: item for item in held}
    assert set(held_by_id) == {
        stale_env.id,
        stale_duck_token.id,
        stale_duck_points.id,
        missing_track_env.id,
    }
    assert held_by_id[stale_env.id].code == "document_conflict"
    assert held_by_id[stale_duck_token.id].code == "document_conflict"
    assert held_by_id[stale_duck_points.id].code == "document_conflict"
    assert held_by_id[missing_track_env.id].code == "envelope_track_missing"
    # held_by_checks must not mutate the saved project
    assert ws.project.chapters == []
    assert len(ws.project.edit_decisions) == 5

    # Partial batch approve_edits holds stale ops while applying healthy siblings
    partial_held: list[HeldEdit] = []
    applied_count = approve_edits(
        ws.project,
        [
            healthy_ch.id,
            stale_env.id,
            stale_duck_token.id,
            stale_duck_points.id,
            missing_track_env.id,
        ],
        defaults=defaults,
        held_out=partial_held,
    )
    assert applied_count == 1
    assert [(c.time, c.title) for c in ws.project.chapters] == [(5.0, "Healthy Chapter")]
    assert {item.edit_id for item in partial_held} == {
        stale_env.id,
        stale_duck_token.id,
        stale_duck_points.id,
        missing_track_env.id,
    }
    assert {d.id for d in ws.project.edit_decisions} == {
        stale_env.id,
        stale_duck_token.id,
        stale_duck_points.id,
        missing_track_env.id,
    }
    assert all(not d.applied for d in ws.project.edit_decisions)


def test_update_pending_and_assess_source_offer_guard_pending_ops(tmp_path: Path) -> None:
    ws = _seed_workspace(tmp_path)
    edits = EditService(ws)
    defaults = load_defaults()

    ch_dec = edits.propose_chapter(time=4.0, title="Intro", end=8.0)
    duck_dec = edits.propose_ducking(track_ids=["music"], depth_db=-12.0)
    env_dec = edits.propose_envelope(
        track_id="music",
        points=[{"id": "k1", "time": 2.0, "value": 0.8}, {"id": "k2", "time": 12.0, "value": 0.4}],
    )

    for dec in (ch_dec, duck_dec, env_dec):
        for intent in (CutIntent.PROGRAMMATIC, CutIntent.HUMAN_BOUNDARIES):
            with pytest.raises(CodedValueError) as exc_info:
                edits.update_pending(
                    dec.id,
                    start=5.0,
                    end=10.0,
                    snap=True,
                    boundary_intent=intent,
                )
            assert exc_info.value.code == "pending_op_not_retimed"

        # assess_source_offer skips pending ops cleanly without mutating reason
        saved_reason = dec.reason
        assess_source_offer(ws.project, dec, defaults=defaults)
        assert dec.reason == saved_reason

    saved_by_id = {d.id: d for d in ws.project.edit_decisions}
    assert saved_by_id[ch_dec.id].start == 4.0
    assert saved_by_id[ch_dec.id].end == 8.0
    assert saved_by_id[duck_dec.id].start == duck_dec.start
    assert saved_by_id[duck_dec.id].end == duck_dec.end
    assert saved_by_id[env_dec.id].start == 2.0
    assert saved_by_id[env_dec.id].end == 12.0


def test_shift_pending_decisions_for_insert_and_replace_keep_proposals_in_lockstep(
    tmp_path: Path,
) -> None:
    ws = _seed_workspace(tmp_path)
    defaults = load_defaults()
    project = ws.project

    def live() -> list[tuple[str, float, float]]:
        env = project.volume_envelope_for("music")
        assert env is not None
        return [(p.id, p.time, p.value) for p in env.points]

    # Seed an existing music envelope including a fade-addressed point id
    fade_id = fade_point_id("out1", 20.0, 0.0)
    project.mix.automation_envelopes = [
        AutomationEnvelope(
            track_id="music",
            points=[
                AutomationPoint(id="base_0", time=2.0, value=1.0),
                AutomationPoint(id=fade_id, time=20.0, value=0.0),
            ],
        )
    ]
    baseline = [
        {"id": "base_0", "time": 2.0, "value": 1.0},
        {"id": fade_id, "time": 20.0, "value": 0.0},
    ]

    ch_dec = propose_chapter(project, time=20.0, title="Segment Two", end=25.0)
    env_dec = propose_envelope(
        project,
        track_id="music",
        points=[
            {"id": "u0", "time": 2.0, "value": 0.9},
            {"id": "u1", "time": 18.0, "value": 0.3},
        ],
        expected_points=baseline,
    )
    duck_dec = propose_ducking(
        project,
        track_ids=["music"],
        depth_db=-12.0,
        expected_points=baseline,
        defaults=defaults,
    )

    # Single-track insert on "music" at 10.0 (+5.0s):
    # - ADD_CHAPTER must NOT shift because "host" did not move
    # - SET_ENVELOPE points + expected_points move with the saved curve (open_levels)
    # - APPLY_DUCKING expected_points moves with it too
    project.timeline.duration_sec = 35.0
    project.timeline.clips[1] = project.timeline.clips[1].model_copy(update={"timeline_start": 5.0})
    open_levels(project, 10.0, 5.0, {"music"})
    shift_pending_decisions_for_insert(project, 10.0, 5.0, {"music"})

    by_id = {d.id: d for d in project.edit_decisions}
    ch_after_single = by_id[ch_dec.id]
    assert ch_after_single.start == 20.0
    assert ch_after_single.end == 25.0
    assert ch_after_single.chapter_proposal is not None
    assert ch_after_single.chapter_proposal.time == 20.0
    assert ch_after_single.chapter_proposal.end == 25.0

    env_after_single = by_id[env_dec.id]
    assert env_after_single.start == 2.0
    assert env_after_single.end == 23.0
    assert env_after_single.envelope_proposal is not None
    # The ramp keeps its level on both sides of the opened time.
    assert [
        (p.id, p.time, pytest.approx(p.value)) for p in env_after_single.envelope_proposal.points
    ] == [
        ("u0", 2.0, 0.9),
        ("seam:0", 10.0, 0.6),
        ("seam:1", 15.0, 0.6),
        ("u1", 23.0, 0.3),
    ]
    shifted_fade_id = fade_point_id("out1", 25.0, 0.0)
    assert [(i, t) for i, t, _ in live()] == [
        ("base_0", 2.0),
        ("seam:0", 10.0),
        ("seam:1", 15.0),
        (shifted_fade_id, 25.0),
    ]
    assert env_after_single.envelope_proposal.expected_points is not None
    assert [
        (p.id, p.time, p.value) for p in env_after_single.envelope_proposal.expected_points
    ] == live()
    duck_after_single = by_id[duck_dec.id]
    assert duck_after_single.ducking_proposal is not None
    assert duck_after_single.ducking_proposal.expected_points is not None
    assert [
        (p.id, p.time, p.value) for p in duck_after_single.ducking_proposal.expected_points
    ] == live()

    # All-track insert at 10.0 (+10.0s) shifts ADD_CHAPTER AND chapter_proposal in lockstep
    project.timeline.duration_sec = 45.0
    open_levels(project, 10.0, 10.0, {"host", "music"})
    shift_pending_decisions_for_insert(project, 10.0, 10.0, {"host", "music"})

    by_id = {d.id: d for d in project.edit_decisions}
    ch_after_all = by_id[ch_dec.id]
    assert ch_after_all.start == 30.0
    assert ch_after_all.end == 35.0
    assert ch_after_all.chapter_proposal is not None
    assert ch_after_all.chapter_proposal.time == 30.0
    assert ch_after_all.chapter_proposal.end == 35.0

    # Replace shift: single-track replace does not move ADD_CHAPTER; all-track replace does
    shift_pending_decisions_for_replace(project, to_sec=15.0, delta=4.0, track_ids={"host"})
    by_id = {d.id: d for d in project.edit_decisions}
    assert by_id[ch_dec.id].start == 30.0
    assert by_id[ch_dec.id].chapter_proposal is not None
    assert by_id[ch_dec.id].chapter_proposal.time == 30.0
    assert by_id[env_dec.id].end == 33.0  # untouched by host-only replace

    open_levels(project, 15.0, 4.0, {"host", "music"})
    shift_pending_decisions_for_replace(
        project, to_sec=15.0, delta=4.0, track_ids={"host", "music"}
    )
    by_id = {d.id: d for d in project.edit_decisions}
    assert by_id[ch_dec.id].start == 34.0
    assert by_id[ch_dec.id].end == 39.0
    assert by_id[ch_dec.id].chapter_proposal is not None
    assert by_id[ch_dec.id].chapter_proposal.time == 34.0
    assert by_id[ch_dec.id].chapter_proposal.end == 39.0
    assert by_id[env_dec.id].envelope_proposal is not None
    assert [p.time for p in by_id[env_dec.id].envelope_proposal.points if p.id.startswith("u")] == [
        2.0,
        37.0,
    ]

    # Both still match the curve they were made against, so both approve
    project.timeline.duration_sec = 49.0
    project.timeline.clips[1] = project.timeline.clips[1].model_copy(
        update={"timeline_start": 19.0}
    )
    assert approve_edits(project, [ch_dec.id, env_dec.id], defaults=defaults) == 2
    assert [(c.time, c.title) for c in project.chapters] == [(34.0, "Segment Two")]
    ch_log = next(r for r in project.editorial.edit_log if r.operation == "add_chapter")
    assert ch_log.timeline_start == 34.0
    assert ch_log.timeline_end == 39.0
    assert [point for point in live() if point[0].startswith("u")] == [
        ("u0", 2.0, 0.9),
        ("u1", 37.0, 0.3),
    ]


def test_ducking_expected_points_baseline_check_on_propose_and_apply(tmp_path: Path) -> None:
    ws = _seed_workspace(tmp_path)
    defaults = load_defaults()
    project = ws.project

    # Stale expected_points refused at propose_ducking
    with pytest.raises(CodedValueError) as propose_err:
        propose_ducking(
            project,
            track_ids=["music"],
            depth_db=-12.0,
            expected_points=[{"id": "stale", "time": 0.0, "value": 1.0}],
            defaults=defaults,
        )
    assert propose_err.value.code == "document_conflict"
    assert project.edit_decisions == []

    # Matching empty baseline succeeds at propose_ducking
    duck_dec = propose_ducking(
        project,
        track_ids=["music"],
        depth_db=-12.0,
        expected_points=[],
        defaults=defaults,
    )
    assert duck_dec.ducking_proposal is not None
    assert duck_dec.ducking_proposal.expected_points == []

    # Mutate music envelope so expected_points is now stale at apply time
    project.mix.automation_envelopes = [
        AutomationEnvelope(
            track_id="music",
            points=[AutomationPoint(id="other", time=1.0, value=0.6)],
        )
    ]
    with pytest.raises(CodedValueError) as apply_err:
        apply_pending_op(project, duck_dec, defaults=defaults)
    assert apply_err.value.code == "document_conflict"
    assert duck_dec.applied is False
    assert project.editorial.edit_log == []


def test_edit_impact_report_counts_pending_ops_without_removed_seconds(tmp_path: Path) -> None:
    ws = _seed_workspace(tmp_path)
    defaults = load_defaults()
    project = ws.project

    propose_chapter(project, time=2.0, title="Intro", end=10.0)
    propose_ducking(project, track_ids=["music"], depth_db=-12.0, defaults=defaults)
    propose_envelope(
        project,
        track_id="music",
        points=[{"id": "p1", "time": 0.0, "value": 1.0}, {"id": "p2", "time": 20.0, "value": 0.5}],
    )

    report = edit_impact_report(project)
    assert report["pending_review_count"] == 3
    assert report["total_removed_sec"] == 0.0
    assert report["by_track_sec"] == {}
    assert report["applied_count"] == 0
