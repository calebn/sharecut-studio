from __future__ import annotations

from pathlib import Path

from podcast_mcp.engines.transcript_gated_play import (
    dialogue_tracks_for_play,
    source_word_intervals,
    transcript_gate_fingerprint,
    word_intervals,
)
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.timeline import SegmentRef


def _project_with_words(tmp_path: Path) -> EpisodeProject:
    project = EpisodeProject.create("ep", str(tmp_path))
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="a", start=1.0, end=1.5, confidence=0.9),
                TranscriptWord(
                    text="b",
                    start=1.55,
                    end=2.0,
                    confidence=0.9,
                    suppressed=True,
                ),
                TranscriptWord(text="c", start=2.2, end=2.8, confidence=0.9),
            ],
        ),
        Transcript(
            track_id="guest",
            words=[
                TranscriptWord(text="x", start=1.2, end=2.5, confidence=0.9),
            ],
        ),
    ]
    return project


def test_word_intervals_merges_and_skips_suppressed(tmp_path: Path) -> None:
    project = _project_with_words(tmp_path)
    iv = word_intervals(project, "host", 0.0, 5.0, merge_gap_sec=0.2)
    assert iv == [(1.0, 1.5), (2.2, 2.8)]


def test_transcript_gate_fingerprint_changes_with_suppression(tmp_path: Path) -> None:
    project = _project_with_words(tmp_path)
    a = transcript_gate_fingerprint(project, ["host", "guest"], 0.0, 5.0)
    tr = project.transcript_for_track("host")
    assert tr is not None
    tr.words[0] = tr.words[0].model_copy(update={"suppressed": True})
    b = transcript_gate_fingerprint(project, ["host", "guest"], 0.0, 5.0)
    assert a != b


def test_word_intervals_missing_track_and_clips(tmp_path: Path) -> None:
    project = _project_with_words(tmp_path)
    assert word_intervals(project, "missing", 0.0, 5.0) == []
    iv = word_intervals(project, "host", 1.2, 1.4)
    assert iv == [(1.2, 1.4)]


def test_word_intervals_merges_close_words(tmp_path: Path) -> None:
    project = EpisodeProject.create("ep", str(tmp_path))
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="a", start=1.0, end=1.2),
                TranscriptWord(text="b", start=1.25, end=1.5),
            ],
        )
    ]
    iv = word_intervals(project, "host", 0.0, 5.0, merge_gap_sec=0.1)
    assert iv == [(1.0, 1.5)]


def test_transcript_gate_fingerprint_skips_missing_track(tmp_path: Path) -> None:
    project = _project_with_words(tmp_path)
    fp = transcript_gate_fingerprint(project, ["missing"], 0.0, 5.0)
    assert len(fp) == 16
    clipped = transcript_gate_fingerprint(project, ["host"], 2.5, 5.0)
    assert clipped != transcript_gate_fingerprint(project, ["host"], 0.0, 5.0)


def test_dialogue_tracks_for_play(tmp_path: Path) -> None:
    project = EpisodeProject.create("ep", str(tmp_path))
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="host.wav"),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            muted=True,
            media=MediaAsset(path="guest.wav"),
        ),
        Track(id="seg_host", label="Segment Host", role=TrackRole.DIALOGUE),
        Track(id="empty_dlg", label="Empty", role=TrackRole.DIALOGUE),
        Track(id="bed", label="Bed", role=TrackRole.MUSIC),
    ]
    project.clips = [
        Clip(
            id="c_seg",
            track_id="seg_host",
            source_id="s_seg",
            source_start=0.0,
            source_end=1.0,
            timeline_start=0.0,
            segment_ref=SegmentRef(segment_id="intro", version=1, content_sha256="d" * 64),
        )
    ]
    assert dialogue_tracks_for_play(project) == ["host", "seg_host"]
    project.tracks = []
    project.clips = []
    assert dialogue_tracks_for_play(project) == []


def test_source_word_intervals_merge_and_window(tmp_path: Path) -> None:
    project = EpisodeProject.create("ep", str(tmp_path))
    assert source_word_intervals(project, "missing", 0.0, 10.0) == []

    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="a", start=1.0, end=1.4, confidence=0.9),
                TranscriptWord(
                    text="b",
                    start=1.45,
                    end=1.8,
                    confidence=0.9,
                    suppressed=True,
                ),
                TranscriptWord(text="c", start=1.9, end=2.2, confidence=0.9),
                TranscriptWord(text="d", start=5.0, end=5.5, confidence=0.9),
                TranscriptWord(text="early", start=0.0, end=0.2, confidence=0.9),
                TranscriptWord(text="late", start=9.0, end=9.5, confidence=0.9),
            ],
        )
    ]
    assert source_word_intervals(project, "host", 1.0, 3.0) == [(1.0, 1.4), (1.9, 2.2)]
    assert source_word_intervals(project, "host", 1.0, 3.0, merge_gap_sec=1.0) == [(1.0, 2.2)]
    assert source_word_intervals(project, "host", 10.0, 11.0) == []
    clipped = source_word_intervals(project, "host", 1.2, 2.0)
    assert clipped == [(1.2, 1.4), (1.9, 2.0)]
