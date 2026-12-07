"""Tests for overlap_duplicate_report suppressed/bleed inclusion rules."""

from __future__ import annotations

from pathlib import Path

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.overlap_report import overlap_duplicate_report
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)


def _two_track_overlap_project(
    tmp_path: Path, host_words: list[TranscriptWord], guest_words: list[TranscriptWord]
) -> EpisodeProject:
    project = EpisodeProject.create("ep", str(tmp_path))
    project.timeline.tracks = [
        Track(id="host", label="host", role=TrackRole.DIALOGUE, speaker="host"),
        Track(id="guest", label="guest", role=TrackRole.DIALOGUE, speaker="guest"),
    ]
    project.timeline.clips = [
        Clip(id="ch", track_id="host", source_start=0.0, source_end=20.0, timeline_start=0.0),
        Clip(id="cg", track_id="guest", source_start=0.0, source_end=20.0, timeline_start=0.0),
    ]
    project.transcripts = [
        Transcript(track_id="host", words=host_words),
        Transcript(track_id="guest", words=guest_words),
    ]
    return project


def test_overlap_report_respects_include_suppressed_bleed_and_non_bleed_exclusions(
    tmp_path: Path,
) -> None:
    host_words = [
        # Reconciled bleed (suppressed=True, audibility_status="bleed") -> hidden by default,
        # shown when include_suppressed_bleed=True.
        TranscriptWord(
            text="bleedword",
            start=1.0,
            end=1.5,
            suppressed=True,
            audibility_status="bleed",
        ),
        # Inaudible suppressed -> always hidden.
        TranscriptWord(
            text="inaudibleword",
            start=2.0,
            end=2.5,
            suppressed=True,
            audibility_status="inaudible",
        ),
        # Manual/untagged suppressed -> always hidden.
        TranscriptWord(
            text="manualsuppressed",
            start=3.0,
            end=3.5,
            suppressed=True,
            audibility_status=None,
        ),
        # Ignored bleed -> always hidden.
        TranscriptWord(
            text="ignoredbleed",
            start=4.0,
            end=4.5,
            ignored=True,
            suppressed=True,
            audibility_status="bleed",
        ),
        # Locked suppressed bleed -> always hidden.
        TranscriptWord(
            text="lockedbleed",
            start=5.0,
            end=5.5,
            audibility_locked=True,
            suppressed=True,
            audibility_status="bleed",
        ),
    ]
    guest_words = [
        TranscriptWord(text="bleedword", start=1.0, end=1.5, audibility_status="audible"),
        TranscriptWord(text="inaudibleword", start=2.0, end=2.5, audibility_status="audible"),
        TranscriptWord(text="manualsuppressed", start=3.0, end=3.5, audibility_status="audible"),
        TranscriptWord(text="ignoredbleed", start=4.0, end=4.5, audibility_status="audible"),
        TranscriptWord(text="lockedbleed", start=5.0, end=5.5, audibility_status="audible"),
    ]
    project = _two_track_overlap_project(tmp_path, host_words, guest_words)
    defaults = load_defaults()

    default_report = overlap_duplicate_report(project, audibility=[], defaults=defaults)
    assert default_report["pair_count"] == 0

    bleed_report = overlap_duplicate_report(
        project,
        audibility=[],
        include_suppressed_bleed=True,
        defaults=defaults,
    )
    assert [p["text_b"] for p in bleed_report["pairs"]] == ["bleedword"]
    assert bleed_report["text_match_count"] == 1
