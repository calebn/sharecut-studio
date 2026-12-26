"""Transcript exports of a long, heavily cut episode look each recording's clips up once."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import session_timeline
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.export.caption_neighbours import OtherTracks
from podcast_mcp.export.transcript import (
    readable_transcript_entries,
    timeline_utterances,
    utterances_to_srt,
)
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
)
from podcast_mcp.services.media.video_reframe import _timeline_caption_words

CUTS = 60


@pytest.fixture
def project(minimal_project: Path) -> EpisodeProject:
    """One word every 2 s, each in its own clip with the second after it cut away.

    ``guest``'s words come from a second source of its own file, and one of its clips was moved
    to ``host``'s lane.
    """
    project = load_project(minimal_project)
    raw = project.workspace_path() / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    ids = ("host", "guest")
    for track_id in ids:
        (raw / f"{track_id}.wav").write_bytes(track_id.encode())
    project.tracks = [
        Track(
            id=track_id,
            label=track_id,
            role=TrackRole.DIALOGUE,
            speaker=track_id.title(),
            media=MediaAsset(path=f"raw/{track_id}.wav"),
        )
        for track_id in ids
    ]
    project.sources = [SourceRecording(id="take", path="raw/guest.wav")]
    project.clips = [
        Clip(
            id=f"{track_id}-{n}",
            track_id="host" if (track_id, n) == ("guest", 7) else track_id,
            source_id="take" if track_id == "guest" and n % 2 else None,
            source_start=2.0 * n,
            source_end=2.0 * n + 1.0,
            timeline_start=float(n),
        )
        for track_id in ids
        for n in range(CUTS)
    ]
    project.transcripts = [
        Transcript(
            track_id=track_id,
            words=[
                TranscriptWord(text=f"{track_id}{n}", start=2.0 * n + 0.25, end=2.0 * n + 0.75)
                for n in range(CUTS)
            ],
        )
        for track_id in ids
    ]
    return project


def test_each_format_places_every_word_after_its_cuts(project: EpisodeProject) -> None:
    expected = sorted(
        (n + 0.25, track.speaker, f"{track.id}{n}") for track in project.tracks for n in range(CUTS)
    )
    utterances = timeline_utterances(project, load_defaults())
    assert sorted((u.start, u.speaker, u.text) for u in utterances) == expected
    entries = readable_transcript_entries(project)
    assert sorted((e.start, e.speaker, e.text) for e in entries) == expected
    captions = _timeline_caption_words(project)
    assert sorted((w.start_sec, w.speaker_id, w.text) for w in captions) == [
        (at, speaker.lower(), text) for at, speaker, text in expected
    ]
    srt = utterances_to_srt(project)
    assert "00:00:00,250 --> 00:00:06,750\nhost0 host1 host2 host3 host4 host5 host6\n" in srt


def test_a_word_with_no_length_where_a_clip_ends_stays_in_the_reading_copy(
    project: EpisodeProject,
) -> None:
    project.transcripts[0].words[0] = TranscriptWord(text="edge", start=1.0, end=1.0)
    assert "edge" in [e.text for e in readable_transcript_entries(project)]


@pytest.mark.parametrize("outside_first", [False, True])
def test_a_recording_outside_the_workspace_is_refused_and_not_left_out(
    project: EpisodeProject, tmp_path_factory: pytest.TempPathFactory, outside_first: bool
) -> None:
    outside = tmp_path_factory.mktemp("elsewhere") / "take2.wav"
    outside.write_bytes(b"take2")
    (project.workspace_path() / "raw" / "take2.wav").symlink_to(outside)
    project.sources.append(SourceRecording(id="take2", path="raw/take2.wav"))
    clip = Clip(
        id="far",
        track_id="host",
        source_id="take2",
        source_start=0,
        source_end=1,
        timeline_start=99,
    )
    project.clips.insert(0 if outside_first else len(project.clips), clip)
    for render in (
        lambda: timeline_utterances(project, load_defaults()),
        lambda: utterances_to_srt(project),
        lambda: _timeline_caption_words(project),
        lambda: readable_transcript_entries(project),
    ):
        with pytest.raises(ValueError, match="under workspace"):
            render()


def test_short_captions_keep_joining_the_one_before_them(project: EpisodeProject) -> None:
    project.clips = [
        Clip(id="all", track_id="host", source_start=0, source_end=9, timeline_start=0.0)
    ]
    spans = [("a", 0.0, 0.05), ("b", 0.9, 0.95), ("c", 1.8, 3.5)]
    words = [TranscriptWord(text=t, start=s, end=e) for t, s, e in spans]
    project.transcripts = [Transcript(track_id="host", words=words)]
    assert "00:00:00,000 --> 00:00:03,500\na b c" in utterances_to_srt(project)


def test_other_tracks_answer_for_a_gap_as_reading_every_word_does() -> None:
    spans = [("a", 0.0, 9.0), ("b", 1.0, 6.0), ("c", 2.0, 2.5), ("b", 7.0, 7.0), ("c", 8.0, 9.0)]
    others = OtherTracks.beside("a", spans)
    edges = [n / 2 for n in range(20)]
    for start in edges:
        for end in edges:
            spoken = any(t != "a" and s < end and e > start for t, s, e in spans)
            assert others.speak_in(start, end) == spoken, (start, end)
        after = [s for t, s, _ in spans if t != "a" and s >= start]
        assert others.next_start(start) == min(after, default=float("inf"))


def test_the_clips_of_a_recording_are_looked_up_once(
    project: EpisodeProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    looked: Counter[str] = Counter()

    def counted(name: str, original):  # type: ignore[no-untyped-def]
        def call(*args, **kwargs):  # type: ignore[no-untyped-def]
            looked[name] += 1
            return original(*args, **kwargs)

        return call

    player = session_timeline.lane_player
    monkeypatch.setattr(
        session_timeline, "lane_player", lambda *args: counted("lane", player(*args))
    )
    for name in ("_placements_index", "map_clip_word_spans"):
        monkeypatch.setattr(SessionTimeline, name, counted(name, getattr(SessionTimeline, name)))

    recordings = len(project.transcripts)
    clips = len(project.clips)
    for render in (
        lambda: timeline_utterances(project, load_defaults()),
        lambda: utterances_to_srt(project),
        lambda: _timeline_caption_words(project),
    ):
        looked.clear()
        render()
        assert looked["_placements_index"] == recordings
        # Once each for whether there are any, their order, where they are and what is muted.
        assert looked["lane"] <= 4 * recordings * clips

    looked.clear()
    readable_transcript_entries(project)
    assert looked["lane"] == recordings * clips
    # One clip lies under each word, so a run never visits the rest.
    assert looked["map_clip_word_spans"] == recordings * CUTS
