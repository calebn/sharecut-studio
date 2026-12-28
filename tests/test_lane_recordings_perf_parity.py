"""Exact parity tests for LaneRecordings and SessionTimeline span optimizations (#4461, #6995)."""

from __future__ import annotations

from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import (
    Clip,
    ClipMuteRegion,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.services.document.lane_recordings import LaneRecording, LaneRecordings
from podcast_mcp.util.timebase import SourceSec


def _project_with_mutes_and_takes() -> EpisodeProject:
    project = EpisodeProject.create("parity", "/tmp/ws-lane-parity")
    project.sources = [
        SourceRecording(id="take-a", track_id="host", path="a.wav"),
        SourceRecording(id="take-b", track_id="host", path="b.wav"),
    ]
    project.tracks = [
        Track(id="host", label="Host", role=TrackRole.DIALOGUE, media=MediaAsset(path="a.wav")),
        Track(id="muted", label="Muted", role=TrackRole.DIALOGUE, muted=True),
        Track(id="empty", label="Empty", role=TrackRole.DIALOGUE, timeline_empty=True),
        Track(id="drift", label="Drift", role=TrackRole.DIALOGUE, media=MediaAsset(path="d.wav")),
    ]
    project.clips = [
        Clip(
            id="h1",
            track_id="host",
            source_id="take-a",
            source_start=0.0,
            source_end=10.0,
            timeline_start=0.0,
            mute_regions=[ClipMuteRegion(start_s=3.0, end_s=5.0)],
        ),
        Clip(
            id="h2",
            track_id="host",
            source_id="take-b",
            source_start=1.0,
            source_end=4.0,
            timeline_start=12.0,
        ),
        Clip.model_validate(
            {
                "id": "d1",
                "track_id": "drift",
                "source_start": 1.0,
                "source_end": 5.0,
                "timeline_start": 2.0,
                "timing": {"steps": [], "drift_ppm": 500.0},
            }
        ),
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            source_id="take-a",
            words=[
                TranscriptWord(text="hello", start=1.0, end=1.5),
                TranscriptWord(text="ignored", start=2.0, end=2.5, ignored=True),
                TranscriptWord(text="muted", start=3.2, end=4.5),
                TranscriptWord(text="after", start=6.0, end=6.5),
                TranscriptWord(text="zero", start=1.2, end=1.2),
            ],
        ),
        Transcript(
            track_id="host",
            source_id="take-b",
            words=[TranscriptWord(text="takeb", start=2.0, end=2.5)],
        ),
    ]
    return project


def test_lane_recordings_hears_for_row_and_words_key_across_edge_cases() -> None:
    project = _project_with_mutes_and_takes()
    lr = LaneRecordings(project)

    rec_a = lr.for_row({"track_id": "host", "source_id": "take-a"})
    rec_a_again = lr.for_row({"track_id": "host", "source_id": "take-a"})
    assert rec_a is rec_a_again
    assert rec_a.words_key == ("host", "take-a")

    rec_b = lr.for_source("host", "take-b")
    assert rec_b.words_key == ("host", "take-b")
    assert lr.for_row({"track_id": None}).words_key == ("", None)

    assert lr.hears(rec_a, 1.0, 1.5) is True
    assert lr.hears(rec_a, 1.0, 1.5, whole=True) is True
    # Inside mute region [3.0, 5.0)
    assert lr.hears(rec_a, 3.2, 4.5) is False
    # Zero-length padded word inside audible span [1.2, 1.201)
    assert lr.hears(rec_a, 1.2, 1.2) is True
    # Sub-1e-6 edge outside heard spans matches covered >= high - low - 1e-6
    assert lr.hears(rec_a, 20.0, 20.0 + 1e-7, whole=True) is True
    assert lr.hears(rec_a, 20.0, 20.0 + 1e-4, whole=True) is False
    # Partial edge crossing mute boundary
    assert lr.hears(rec_a, 2.7, 3.1) is True
    assert lr.hears(rec_a, 2.7, 3.1, whole=True) is False

    # Independent LaneRecording instance with same key hits _heard fallback cleanly.
    fresh_rec_a = LaneRecording("host", rec_a.transcript, rec_a.placements, rec_a.clip_sources)
    assert lr.hears(fresh_rec_a, 6.0, 6.5) is True
    assert lr.hears(fresh_rec_a, 3.2, 4.5) is False

    # Muted and empty lanes hear nothing.
    muted_rec = lr.for_source("muted", None)
    empty_rec = lr.for_source("empty", None)
    assert lr.hears(muted_rec, 0.0, 1.0) is False
    assert lr.hears(empty_rec, 0.0, 1.0) is False

    # Unplaced lane falls back to unedited (all heard).
    plain_rec = lr.for_source("untracked", None)
    assert plain_rec.words_key == ("untracked", None)
    assert lr.hears(plain_rec, 0.0, 1.0) is True


def test_session_timeline_map_source_span_monotonic_drift_and_repeated() -> None:
    project = _project_with_mutes_and_takes()
    st = SessionTimeline(project)

    # Monotonic drifting track [1, 5) at 500 ppm -> timeline [2, 2 + 4 * 1.0005)
    assert st.map_source_span("drift", SourceSec(0.0), SourceSec(0.5)) == []
    assert st.map_source_span("drift", SourceSec(6.0), SourceSec(7.0)) == []
    assert st.map_source_span("drift", SourceSec(3.0), SourceSec(3.0)) == []
    [(tl_a, tl_b)] = st.map_source_span("drift", SourceSec(1.0), SourceSec(3.0))
    assert (tl_a, tl_b) == (2.0, 2.0 + 2.0 * 1.0005)

    # Repeated overlapping clips (non-monotonic source axis)
    project.clips.append(
        Clip(id="d2", track_id="drift", source_start=1.5, source_end=2.5, timeline_start=10.0)
    )
    st2 = SessionTimeline(project)
    mapped = st2.map_source_span("drift", SourceSec(1.8), SourceSec(2.0))
    assert len(mapped) == 2
    assert mapped[0][0] == 2.0 + 0.8 * 1.0005
    assert mapped[1] == (10.3, 10.5)
