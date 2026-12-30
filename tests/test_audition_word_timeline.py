"""Tests for the interleaved timed word_timeline in audition_context (Part of #5604)."""

from __future__ import annotations

from pydantic import TypeAdapter

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.audition_context import AuditionOptions, build_audition_context
from podcast_mcp.edits.audition_timeline import MAX_WORD_TIMELINE_ENTRIES
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import PlayService
from podcast_mcp.services.document.play_compose_results import AuditionContextReport

_REPORT_ADAPTER = TypeAdapter(AuditionContextReport)


def _seed_two_speaker_project(minimal_project, sample_wav, tmp_workspace) -> EpisodeProject:
    project = load_project(minimal_project)
    raw = tmp_workspace / "raw"
    raw.mkdir(exist_ok=True)
    for name in ("host.wav", "guest.wav"):
        (raw / name).write_bytes(sample_wav.read_bytes())
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=6.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=6.0),
        ),
    ]
    project.clips = [
        Clip(id="c-host", track_id="host", source_start=0.0, source_end=6.0, timeline_start=0.0),
        Clip(id="c-guest", track_id="guest", source_start=0.0, source_end=6.0, timeline_start=0.0),
    ]
    return project


def test_word_timeline_two_speaker_overlap_bleed_and_uncertainty(
    minimal_project, sample_wav, tmp_workspace
) -> None:
    project = _seed_two_speaker_project(minimal_project, sample_wav, tmp_workspace)
    project.transcripts = [
        Transcript(
            track_id="host",
            word_aligner="forced",
            words=[
                TranscriptWord(text="hello", start=0.5, end=1.0, confidence=0.96),
                TranscriptWord(text="skipped", start=1.1, end=1.3, ignored=True),
                TranscriptWord(
                    text="maybe",
                    start=1.45,
                    end=2.25,
                    confidence=0.28,
                    segment_avg_logprob=-1.15,
                    segment_no_speech_prob=0.68,
                    suspect_hallucination=True,
                    overlong=True,
                ),
            ],
        ),
        Transcript(
            track_id="guest",
            word_aligner="forced",
            words=[
                TranscriptWord(
                    text="hello",
                    start=0.52,
                    end=1.02,
                    confidence=0.41,
                    suppressed=True,
                    audibility_status="bleed",
                    dominant_track="host",
                ),
                TranscriptWord(text="yeah", start=2.0, end=2.4, confidence=0.91),
                TranscriptWord(text="sure", start=2.9, end=3.3),
            ],
        ),
    ]

    report = build_audition_context(
        project,
        0.0,
        4.0,
        detail="summary",
        options=AuditionOptions(include_dsp=False),
        defaults=load_defaults(),
    )
    _REPORT_ADAPTER.validate_python(report)

    timeline = report["word_timeline"]
    assert timeline["clock"] == "timeline"
    assert timeline["unit"] == "sec"
    assert timeline["truncated"] is False
    entries = timeline["entries"]
    assert [(e["track_id"], e["text"]) for e in entries] == [
        ("host", "hello"),
        ("guest", "hello"),
        ("host", "maybe"),
        ("guest", "yeah"),
        ("guest", "sure"),
    ]

    # First audible word has no gap_before_sec and omits False/None fields.
    assert entries[0] == {
        "track_id": "host",
        "text": "hello",
        "start": 0.5,
        "end": 1.0,
        "confidence": 0.96,
    }

    # Suppressed bleed token carries reason + dominant owning track and no audible gap.
    assert entries[1] == {
        "track_id": "guest",
        "text": "hello",
        "start": 0.52,
        "end": 1.02,
        "confidence": 0.41,
        "suppressed": True,
        "suppressed_reason": "bleed",
        "dominant_track": "host",
    }

    # Gap before "maybe" is measured from host "hello" (1.0), not guest bleed (1.02).
    assert entries[2] == {
        "track_id": "host",
        "text": "maybe",
        "start": 1.45,
        "end": 2.25,
        "gap_before_sec": 0.45,
        "confidence": 0.28,
        "segment_avg_logprob": -1.15,
        "segment_no_speech_prob": 0.68,
        "suspect_hallucination": True,
        "overlong": True,
    }

    # Overlapping "yeah" (2.0 < 2.25) omits gap_before_sec.
    assert entries[3] == {
        "track_id": "guest",
        "text": "yeah",
        "start": 2.0,
        "end": 2.4,
        "confidence": 0.91,
    }

    # Clean word omits optional uncertainty/bleed fields and reports positive gap (2.9 - 2.4).
    assert entries[4] == {
        "track_id": "guest",
        "text": "sure",
        "start": 2.9,
        "end": 3.3,
        "gap_before_sec": 0.5,
    }


def test_word_timeline_suppressed_reason_defaults_when_status_missing(
    minimal_project, sample_wav, tmp_workspace
) -> None:
    project = _seed_two_speaker_project(minimal_project, sample_wav, tmp_workspace)
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="echo", start=0.5, end=0.9, suppressed=True)],
        ),
        Transcript(track_id="guest", words=[]),
    ]
    report = build_audition_context(
        project,
        0.0,
        2.0,
        detail="summary",
        options=AuditionOptions(include_dsp=False, include_prosody=False),
        defaults=load_defaults(),
    )
    assert report["word_timeline"]["entries"] == [
        {
            "track_id": "host",
            "text": "echo",
            "start": 0.5,
            "end": 0.9,
            "suppressed": True,
            "suppressed_reason": "suppressed",
        }
    ]


def test_word_timeline_follows_multi_recording_clips_and_clamps_to_window(
    minimal_project, sample_wav, tmp_workspace
) -> None:
    project = _seed_two_speaker_project(minimal_project, sample_wav, tmp_workspace)
    raw = tmp_workspace / "raw"
    (raw / "host-take2.wav").write_bytes(sample_wav.read_bytes())
    project.sources = [SourceRecording(id="take-2", path="raw/host-take2.wav", duration_sec=6.0)]
    project.clips = [
        Clip(id="c-1", track_id="host", source_start=10.0, source_end=12.0, timeline_start=0.0),
        Clip(
            id="c-2",
            track_id="host",
            source_id="take-2",
            source_start=5.0,
            source_end=7.0,
            timeline_start=2.0,
        ),
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="first", start=10.2, end=11.0)],
        ),
        Transcript(
            track_id="host",
            source_id="take-2",
            words=[TranscriptWord(text="second", start=5.5, end=6.5)],
        ),
    ]
    report = build_audition_context(
        project,
        0.5,
        3.0,
        detail="summary",
        options=AuditionOptions(include_dsp=False, include_prosody=False),
        defaults=load_defaults(),
    )
    entries = report["word_timeline"]["entries"]
    assert entries == [
        {"track_id": "host", "text": "first", "start": 0.5, "end": 1.0},
        {
            "track_id": "host",
            "text": "second",
            "start": 2.5,
            "end": 3.0,
            "gap_before_sec": 1.5,
        },
    ]


def test_word_timeline_truncates_dense_windows_at_cap(
    minimal_project, sample_wav, tmp_workspace
) -> None:
    project = _seed_two_speaker_project(minimal_project, sample_wav, tmp_workspace)
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text=f"h{i}", start=0.01 * i, end=0.01 * i + 0.005)
                for i in range(150)
            ],
        ),
        Transcript(
            track_id="guest",
            words=[
                TranscriptWord(text=f"g{i}", start=0.01 * i + 0.002, end=0.01 * i + 0.007)
                for i in range(150)
            ],
        ),
    ]
    report = build_audition_context(
        project,
        0.0,
        2.0,
        detail="summary",
        options=AuditionOptions(include_dsp=False, include_prosody=False),
        defaults=load_defaults(),
    )
    timeline = report["word_timeline"]
    assert timeline["truncated"] is True
    assert len(timeline["entries"]) == MAX_WORD_TIMELINE_ENTRIES
    starts = [entry["start"] for entry in timeline["entries"]]
    assert starts == sorted(starts)


def test_word_timeline_included_in_fresh_compare_suggested_side(
    minimal_project, sample_wav, tmp_workspace
) -> None:
    project = _seed_two_speaker_project(minimal_project, sample_wav, tmp_workspace)
    # Match fixture WAV length (2.0s) so fresh window render covers [0.0, 2.0].
    for track in project.tracks:
        assert track.media is not None
        track.media.duration_sec = 2.0
    for clip in project.clips:
        clip.source_end = 2.0
    project.transcripts = [
        Transcript(
            track_id="host",
            word_aligner="forced",
            words=[
                TranscriptWord(text="keep", start=0.1, end=0.4),
                TranscriptWord(text="um", start=0.6, end=0.9),
                TranscriptWord(text="next", start=1.2, end=1.6),
            ],
        ),
        Transcript(track_id="guest", word_aligner="forced", words=[]),
    ]
    project.edit_decisions = [
        EditDecision(
            id="cut-um",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=0.55,
            end=0.95,
            applied=False,
            reason="filler",
        )
    ]
    save_project(project, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)

    report = PlayService(ws).audition_context(0.0, 2.0, fresh=True, compare_edit_id="cut-um")
    _REPORT_ADAPTER.validate_python(report)

    current_texts = [e["text"] for e in report["word_timeline"]["entries"]]
    suggested_texts = [
        e["text"] for e in report["comparison"]["suggested"]["word_timeline"]["entries"]
    ]
    assert current_texts == ["keep", "um", "next"]
    assert suggested_texts == ["keep", "next"]


def test_word_timeline_omits_sub_50us_gap_and_stale_dominant_track_on_kept_word(
    minimal_project, sample_wav, tmp_workspace
) -> None:
    project = _seed_two_speaker_project(minimal_project, sample_wav, tmp_workspace)
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="one", start=0.5, end=1.0),
                # Sub-50 us gap rounds to 0.0 at 4 decimals -> must omit gap_before_sec.
                TranscriptWord(text="two", start=1.00001, end=1.4),
                # Manually kept word with stale dominant_track -> must omit dominant_track.
                TranscriptWord(
                    text="kept",
                    start=1.6,
                    end=1.9,
                    suppressed=False,
                    audibility_status="audible",
                    audibility_locked=True,
                    dominant_track="guest",
                ),
                # Unsuppressed bleed-tagged word keeps dominant_track for visibility.
                TranscriptWord(
                    text="flagged",
                    start=2.1,
                    end=2.4,
                    suppressed=False,
                    audibility_status="bleed",
                    dominant_track="guest",
                ),
            ],
        ),
        Transcript(track_id="guest", words=[]),
    ]
    report = build_audition_context(
        project,
        0.0,
        3.0,
        detail="summary",
        options=AuditionOptions(include_dsp=False),
        defaults=load_defaults(),
    )
    entries = report["word_timeline"]["entries"]
    assert "gap_before_sec" not in entries[1]
    assert "dominant_track" not in entries[2]
    assert entries[3]["dominant_track"] == "guest"
