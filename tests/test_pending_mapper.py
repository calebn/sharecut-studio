"""Unit tests for ``podcast_mcp.services.document.pending_mapper``."""

from __future__ import annotations

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.pending_ops import (
    PENDING_OP_TYPES,
    propose_chapter,
    propose_ducking,
    propose_envelope,
)
from podcast_mcp.gui import map_pending_edits_to_timeline as gui_map_pending
from podcast_mcp.gui.mapper import map_pending_edits_to_timeline as mapper_map_pending
from podcast_mcp.models import (
    Clip,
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
)
from podcast_mcp.services.document.pending_mapper import (
    _PENDING_OP_TYPES,
    map_pending_edits_to_timeline,
)


def _sample_project() -> EpisodeProject:
    project = EpisodeProject.create("pending-mapper-test", "/tmp/pending-mapper-test")
    project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            speaker="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=30.0),
        ),
        Track(
            id="music",
            label="Music",
            role=TrackRole.MUSIC,
            media=MediaAsset(path="raw/music.wav", duration_sec=30.0),
        ),
    ]
    project.timeline.clips = [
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
    project.timeline.duration_sec = 30.0
    project.transcripts = [
        Transcript(
            track_id="host",
            language="en",
            words=[
                TranscriptWord(text="hello", start=2.0, end=2.5, confidence=0.98),
                TranscriptWord(text="world", start=12.0, end=13.0, confidence=0.98),
            ],
            user_edited=True,
        )
    ]
    return project


def test_reexports_and_pending_op_type_set_match() -> None:
    assert gui_map_pending is map_pending_edits_to_timeline
    assert mapper_map_pending is map_pending_edits_to_timeline
    assert _PENDING_OP_TYPES == PENDING_OP_TYPES


def test_map_pending_ops_emit_timeline_clock_and_proposal_metadata() -> None:
    project = _sample_project()
    defaults = load_defaults()

    chapter = propose_chapter(
        project,
        time=65.0,
        title="Deep Dive",
        url="https://example.com/deep",
    )
    ducking = propose_ducking(
        project,
        track_ids=["music"],
        depth_db=-12.0,
        defaults=defaults,
    )
    envelope = propose_envelope(
        project,
        track_id="music",
        points=[
            EnvelopePoint(id="p1", time=0.0, value=0.8),
            EnvelopePoint(id="p2", time=10.0, value=0.3),
        ],
    )

    rows = map_pending_edits_to_timeline(project, [chapter, ducking, envelope])
    assert len(rows) == 3

    ch_row, duck_row, env_row = rows

    assert ch_row["type"] == "add_chapter"
    assert ch_row["kind"] == "proposal"
    assert ch_row["label"] == "Chapter"
    assert ch_row["sound_kind"] is None
    assert ch_row["suggested_action"] is None
    assert ch_row["timebase"] == "timeline"
    assert ch_row["mappable"] is True
    assert ch_row["track_id"] == ""
    assert ch_row["track_ids"] == []
    assert ch_row["source_start"] is None
    assert ch_row["source_end"] is None
    assert ch_row["source_start_timeline"] is None
    assert ch_row["source_end_timeline"] is None
    assert ch_row["timeline_start"] == 65.0
    assert ch_row["timeline_end"] == 65.0
    assert ch_row["timeline_spans"] == [{"start": 65.0, "end": 65.0}]
    assert ch_row["chapter_title"] == "Deep Dive"
    assert ch_row["chapter_url"] == "https://example.com/deep"
    assert ch_row["why"] == "Chapter “Deep Dive”"

    assert duck_row["type"] == "apply_ducking"
    assert duck_row["kind"] == "proposal"
    assert duck_row["label"] == "Music ducking"
    assert duck_row["sound_kind"] is None
    assert duck_row["suggested_action"] is None
    assert duck_row["timebase"] == "timeline"
    assert duck_row["mappable"] is True
    assert duck_row["track_id"] == "music"
    assert duck_row["track_ids"] == ["music"]
    assert duck_row["source_start"] is None
    assert duck_row["source_end"] is None
    assert duck_row["source_start_timeline"] is None
    assert duck_row["source_end_timeline"] is None
    assert duck_row["ducking_depth_db"] == -12.0
    assert (duck_row["ducking_region_count"] or 0) > 0
    assert (duck_row["point_count"] or 0) > 0
    assert duck_row["why"] == "Duck music (-12 dB)"

    assert env_row["type"] == "set_envelope"
    assert env_row["kind"] == "proposal"
    assert env_row["label"] == "Volume envelope"
    assert env_row["sound_kind"] is None
    assert env_row["suggested_action"] is None
    assert env_row["timebase"] == "timeline"
    assert env_row["mappable"] is True
    assert env_row["track_id"] == "music"
    assert env_row["track_ids"] == ["music"]
    assert env_row["source_start"] is None
    assert env_row["source_end"] is None
    assert env_row["source_start_timeline"] is None
    assert env_row["source_end_timeline"] is None
    assert env_row["timeline_start"] == 0.0
    assert env_row["timeline_end"] == 10.0
    assert env_row["timeline_spans"] == [{"start": 0.0, "end": 10.0}]
    assert env_row["point_count"] == 2
    assert env_row["why"] == "Set volume envelope"


def test_map_pending_chapter_with_range_forces_timeline_clock() -> None:
    project = _sample_project()
    chapter = propose_chapter(project, time=10.0, end=25.0, title="Segment")
    # Even if a caller passed source timebase on a pending op, mapper keeps it timeline-only.
    chapter.timebase = EditTimebase.SOURCE
    row = map_pending_edits_to_timeline(project, [chapter])[0]
    assert row["timebase"] == "timeline"
    assert row["source_start"] is None
    assert row["source_end"] is None
    assert row["timeline_start"] == 10.0
    assert row["timeline_end"] == 25.0
    assert row["timeline_spans"] == [{"start": 10.0, "end": 25.0}]


def test_map_pending_split_keeps_source_clock_fields() -> None:
    project = _sample_project()
    split = EditDecision(
        id="sp1",
        track_id="host",
        type=EditDecisionType.SPLIT,
        start=4.0,
        end=4.0,
        timebase=EditTimebase.TIMELINE,
        reason="guest:suggest_split",
    )
    row = map_pending_edits_to_timeline(project, [split])[0]
    assert row["source_start"] == 4.0
    assert row["source_end"] == 4.0
    assert row["timeline_start"] == 4.0
    assert row["timeline_end"] == 4.0
    assert row["kind"] == "other"


def test_map_spanless_held_commands_as_unplaced_while_preserving_spanning_commands() -> None:
    from podcast_mcp.edits.command_proposals import propose_command
    from podcast_mcp.services.document_sync import COMMANDS, validate_payload

    project = _sample_project()
    spanless_cases: list[tuple[str, dict[str, object]]] = [
        ("StampReviewGate", {"gate": "refine", "status": "done", "expected_fingerprint": "fp-1"}),
        ("SetExpectedSpeakerCount", {"count": 2}),
        ("RunPipeline", {"steps": ["transcribe_tracks"], "settings": {}}),
        ("WriteFeed", {"show_id": "show1", "show_title": "Test Show"}),
        ("ExportTranscript", {"formats": ["md"], "files": ["ep.md"]}),
        ("ExportSocialClips", {"ids": ["clip_1"], "files": ["clip_1.wav"]}),
    ]
    held_decisions: list[EditDecision] = []
    for idx, (cmd_type, raw_payload) in enumerate(spanless_cases):
        payload = dict(validate_payload(cmd_type, raw_payload))
        spec = COMMANDS[cmd_type]
        summary = spec.describe(payload)
        assert summary.span is None
        held_decisions.append(
            propose_command(
                project,
                command_type=cmd_type,
                payload=payload,
                proposed_command_id=f"p_spanless_{idx}",
                summary=summary.text,
                overrides_audio_checks=False,
                span=summary.span,
                track_ids=summary.track_ids,
                author="agent:claude-code",
            )
        )

    move_payload = dict(
        validate_payload(
            "MoveLaneSpan",
            {
                "from_lane": "host",
                "to_lane": "music",
                "source_start": 5.0,
                "source_end": 9.0,
            },
        )
    )
    move_summary = COMMANDS["MoveLaneSpan"].describe(move_payload)
    assert move_summary.span == (5.0, 9.0)
    move_decision = propose_command(
        project,
        command_type="MoveLaneSpan",
        payload=move_payload,
        proposed_command_id="p_move",
        summary=move_summary.text,
        overrides_audio_checks=False,
        span=move_summary.span,
        track_ids=move_summary.track_ids,
        author="agent:claude-code",
    )

    zero_cut_payload = dict(
        validate_payload("CutRange", {"start": 0.0, "end": 2.5, "mode": "ripple"})
    )
    zero_summary = COMMANDS["CutRange"].describe(zero_cut_payload)
    assert zero_summary.span == (0.0, 2.5)
    zero_cut = propose_command(
        project,
        command_type="CutRange",
        payload=zero_cut_payload,
        proposed_command_id="p_zero_cut",
        summary=zero_summary.text,
        overrides_audio_checks=False,
        span=zero_summary.span,
        track_ids=zero_summary.track_ids,
        author="agent:claude-code",
    )

    rows = map_pending_edits_to_timeline(project, [*held_decisions, move_decision, zero_cut])
    spanless_rows = rows[: len(spanless_cases)]
    move_row, zero_cut_row = rows[-2], rows[-1]

    for row in spanless_rows:
        assert row["type"] == "command"
        assert row["kind"] == "proposal"
        assert row["mappable"] is False
        assert row["timeline_spans"] == []
        assert row["timeline_start"] is None
        assert row["timeline_end"] is None
        assert row["source_start"] is None
        assert row["source_end"] is None

    assert move_row["mappable"] is True
    assert move_row["timeline_start"] == 5.0
    assert move_row["timeline_end"] == 9.0
    assert move_row["timeline_spans"] == [{"start": 5.0, "end": 9.0}]

    # A 0:00 timeline-placed command still carries a real span and remains placed.
    assert zero_cut_row["mappable"] is True
    assert zero_cut_row["timeline_start"] == 0.0
    assert zero_cut_row["timeline_end"] == 2.5
    assert zero_cut_row["timeline_spans"] == [{"start": 0.0, "end": 2.5}]
