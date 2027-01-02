"""Tests for map_edit_boundaries projection."""

from __future__ import annotations

from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import (
    Clip,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.document_sync.projection_mapper import map_edit_boundaries
from ripple_helpers import ripple_cut, trim


def test_map_edit_boundaries_includes_cutaway_words(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=40.0),
        )
    ]
    ws.project.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=5.0,
            timeline_start=0.0,
        ),
        Clip(
            id="c2",
            track_id="host",
            source_start=15.0,
            source_end=25.0,
            timeline_start=5.0,
        ),
    ]
    ws.project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="keep", start=1.0, end=1.5),
                TranscriptWord(text="gone", start=8.0, end=8.5),
                TranscriptWord(text="later", start=16.0, end=16.5),
            ],
        )
    ]
    boundaries = map_edit_boundaries(ws.project)
    assert len(boundaries) == 1
    assert all(b["right_clip_id"] is not None for b in boundaries)
    assert not any(b["id"].endswith(":end") for b in boundaries)
    join = next(b for b in boundaries if b["left_clip_id"] == "c1")
    assert join["has_cutaway"] is True
    assert join["cutaway_source_start"] == 5.0
    assert join["cutaway_source_end"] == 15.0
    assert join["timeline_join_sec"] == 5.0
    assert any(w["text"] == "gone" for w in join["cutaway_word_ids"])
    assert all(w["word_index"] < 0 for w in join["cutaway_word_ids"])
    assert not any(w["text"] == "keep" for w in join["cutaway_word_ids"])


def test_boundary_keeps_source_gap_without_transcript(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.clips = [
        Clip(id="left", track_id="host", source_start=0, source_end=5, timeline_start=0),
        Clip(id="right", track_id="host", source_start=15, source_end=20, timeline_start=5),
    ]
    ws.project.transcripts = []
    (join,) = map_edit_boundaries(ws.project)
    assert join["has_cutaway"] is True
    assert join["cutaway_source_start"] == 5
    assert join["cutaway_source_end"] == 15
    assert join["cutaway_word_ids"] == []


def test_boundary_does_not_invent_gap_between_untranscribed_recordings(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.sources = [
        SourceRecording(id="a", path="raw/a.wav", duration_sec=20),
        SourceRecording(id="b", path="raw/b.wav", duration_sec=20),
    ]
    ws.project.clips = [
        Clip(
            id="left",
            track_id="host",
            source_id="a",
            source_start=0,
            source_end=5,
            timeline_start=0,
        ),
        Clip(
            id="right",
            track_id="host",
            source_id="b",
            source_start=15,
            source_end=20,
            timeline_start=5,
        ),
    ]
    ws.project.transcripts = []
    (join,) = map_edit_boundaries(ws.project)
    assert join["has_cutaway"] is False
    assert join["cutaway_word_ids"] == []


def test_ripple_cut_boundary_previews_removed_word_and_trim_restores_it(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    project = ws.project
    project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=30.0),
        )
    ]
    project.timeline.clips = [
        Clip(id="full", track_id="host", source_start=0.0, source_end=30.0, timeline_start=0.0)
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="before", start=2.0, end=3.0),
                TranscriptWord(text="removed", start=8.0, end=9.0),
                TranscriptWord(text="after", start=18.0, end=19.0),
            ],
        )
    ]

    ripple_cut(project, 5.0, 15.0, use_inaudible_opt=False)
    assert [w.text for w in project.transcripts[0].words] == ["before", "after"]
    (join,) = map_edit_boundaries(project)
    assert [w["text"] for w in join["cutaway_word_ids"]] == ["removed"]

    trim(project, join["right_clip_id"], "in", 5.0)
    assert [w.text for w in project.transcripts[0].words] == [
        "before",
        "removed",
        "after",
    ]


def test_repeated_overlapping_cuts_preview_words_in_source_order(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    project = ws.project
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=30),
        )
    ]
    project.clips = [
        Clip(id="full", track_id="host", source_start=0, source_end=30, timeline_start=0)
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="nine", start=9, end=9.5),
                TranscriptWord(text="eleven", start=11, end=11.5),
                TranscriptWord(text="thirteen", start=13, end=13.5),
            ],
        )
    ]

    ripple_cut(project, 10, 12, use_inaudible_opt=False)
    ripple_cut(project, 8, 12, use_inaudible_opt=False)
    (join,) = map_edit_boundaries(project)
    refs = join["cutaway_word_ids"]
    assert [ref["text"] for ref in refs] == ["nine", "eleven", "thirteen"]
    assert len({ref["word_index"] for ref in refs}) == 3
    assert all(ref["word_index"] < 0 and ref["source_id"] is None for ref in refs)


def test_map_edit_boundaries_keeps_zero_length_word_at_left_clip_end(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=40.0),
        )
    ]
    ws.project.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=5.0, timeline_start=0.0),
        Clip(id="c2", track_id="host", source_start=15.0, source_end=25.0, timeline_start=5.0),
    ]
    ws.project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="edge", start=5.0, end=5.0),  # maps onto c1's end
                TranscriptWord(text="gone", start=8.0, end=8.0),
            ],
        )
    ]
    (join,) = map_edit_boundaries(ws.project)
    assert [w["text"] for w in join["cutaway_word_ids"]] == ["gone"]


def test_zero_length_boundary_ignores_unrelated_source_placement(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.sources = [
        SourceRecording(id="a", path="raw/a.wav", duration_sec=20),
        SourceRecording(id="b", path="raw/b.wav", duration_sec=20),
    ]
    ws.project.clips = [
        Clip(
            id="left",
            track_id="host",
            source_id="a",
            source_start=0,
            source_end=5,
            timeline_start=0,
        ),
        Clip(
            id="right",
            track_id="host",
            source_id="a",
            source_start=15,
            source_end=20,
            timeline_start=5,
        ),
        Clip(
            id="other",
            track_id="host",
            source_id="b",
            source_start=5,
            source_end=6,
            timeline_start=10,
        ),
    ]
    ws.project.transcripts = [
        Transcript(
            track_id="host",
            source_id="a",
            words=[
                TranscriptWord(text="edge", start=5, end=5),
                TranscriptWord(text="gone", start=8, end=8),
            ],
        )
    ]
    join = next(row for row in map_edit_boundaries(ws.project) if row["left_clip_id"] == "left")
    assert [word["text"] for word in join["cutaway_word_ids"]] == ["gone"]


def test_map_edit_boundaries_asks_the_timeline_for_zero_length_words(minimal_project, monkeypatch):
    """Cutaway membership follows the selected word mapper, not a local copy."""
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=40.0),
        )
    ]
    ws.project.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=5.0, timeline_start=0.0),
        Clip(id="c2", track_id="host", source_start=15.0, source_end=25.0, timeline_start=5.0),
    ]
    ws.project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="edge", start=5.0, end=5.0),
                TranscriptWord(text="gone", start=8.0, end=8.0),
            ],
        )
    ]

    def fake_map_word_spans(self, track_id, source_id, words):
        # Pretend the timeline rule changed: "gone" now lands on c1, "edge" does not.
        return [[] if start == 5.0 else [(4.999, 5.0)] for start, _end in words]

    monkeypatch.setattr(SessionTimeline, "map_selected_word_spans", fake_map_word_spans)
    (join,) = map_edit_boundaries(ws.project)
    assert [w["text"] for w in join["cutaway_word_ids"]] == ["edge"]


def test_map_edit_boundaries_skips_track_end_without_neighbor(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=40.0),
        )
    ]
    ws.project.timeline.clips = [
        Clip(
            id="only",
            track_id="host",
            source_start=0.0,
            source_end=5.0,
            timeline_start=0.0,
        ),
    ]
    assert map_edit_boundaries(ws.project) == []


def test_map_edit_boundaries_maps_only_the_words_that_reach_each_cutaway(
    minimal_project, monkeypatch
):
    """Mapping a whole transcript per edit point made Undo on a long episode quadratic (#1535)."""
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=400.0),
        )
    ]
    ws.project.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0),
        Clip(id="c2", track_id="host", source_start=20.0, source_end=30.0, timeline_start=10.0),
        Clip(id="c3", track_id="host", source_start=50.0, source_end=60.0, timeline_start=20.0),
    ]
    ws.project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text=f"w{i}", start=float(i), end=float(i) + 0.5) for i in range(100)
            ],
        )
    ]
    asked: list[list[tuple[float, float]]] = []
    real = SessionTimeline.map_selected_word_spans

    def spy(self, track_id, source_id, words):
        asked.append(list(words))
        return real(self, track_id, source_id, words)

    monkeypatch.setattr(SessionTimeline, "map_selected_word_spans", spy)
    joins = map_edit_boundaries(ws.project)

    assert [[w["text"] for w in j["cutaway_word_ids"]] for j in joins] == [
        [f"w{i}" for i in range(10, 20)],
        [f"w{i}" for i in range(30, 50)],
    ]
    # Non-zero-duration cutaway words never need timeline span mapping (#4461).
    assert asked == []


def test_map_edit_boundaries_maps_zero_duration_words_lazily(minimal_project, monkeypatch):
    """Cutaway joins skip word mapping when no zero-duration words exist and map only zero-duration hits (#4461)."""
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=500.0),
        )
    ]
    gap = 10.0
    clips: list[Clip] = []
    for index in range(12):
        src_start = index * gap
        clips.append(
            Clip(
                id=f"c{index}",
                track_id="host",
                source_start=src_start,
                source_end=src_start + 5.0,
                timeline_start=index * 5.0,
            )
        )
    ws.project.timeline.clips = clips
    ws.project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text=f"w{i}", start=i * 0.5, end=i * 0.5 + 0.2) for i in range(40)
            ],
        )
    ]
    asked: list[list[tuple[float, float]]] = []
    original = SessionTimeline.map_selected_word_spans

    def counted(self, track_id, source_id, words):
        asked.append(list(words))
        return original(self, track_id, source_id, words)

    monkeypatch.setattr(SessionTimeline, "map_selected_word_spans", counted)
    rows = map_edit_boundaries(ws.project)
    assert len(rows) == len(clips) - 1
    assert asked == []

    # Add zero-duration words: one at c0's end (excluded), one inside c0..c1 cutaway (included),
    # and one outside any cutaway (never mapped).
    ws.project.transcripts[0].words.extend(
        [
            TranscriptWord(text="z-on-edge", start=5.0, end=5.0),
            TranscriptWord(text="z-in-cut", start=7.5, end=7.5),
            TranscriptWord(text="z-outside", start=1.0, end=1.0),
        ]
    )
    rows_with_zero = map_edit_boundaries(ws.project)
    first_texts = [w["text"] for w in rows_with_zero[0]["cutaway_word_ids"]]
    assert "z-on-edge" not in first_texts
    assert "z-in-cut" in first_texts
    assert "z-outside" not in first_texts
    assert asked == [[(5.0, 5.0)], [(7.5, 7.5)]]
