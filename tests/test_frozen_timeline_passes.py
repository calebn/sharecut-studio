"""A pass over many suggested cuts, comments or words looks the clips up once, not once per item."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.comment_anchor_points import anchor_interval_to_sources
from podcast_mcp.edits.comment_anchors import comments_with_resolved_anchors
from podcast_mcp.edits.decisions import unplayed_pending_ids
from podcast_mcp.edits.pending_preview import SUGGEST_REASON_UNMAPPED
from podcast_mcp.engines import audio_audit, session_timeline
from podcast_mcp.engines.audio_audit import recommend_boundary_fades
from podcast_mcp.engines.lane_words import project_lane_transcripts, word_timeline_window
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.timemap import TimelineMapError, lane_to_source, timeline_to_source
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    TimelineComment,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
)
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.services.document.pending_mapper import map_pending_edits_to_timeline

CLIPS = 40
_AT = "2026-01-01T00:00:00Z"


def _said(ask: Callable[..., object], sec: float, *, end: bool) -> object:
    try:
        return ask(sec, end=end)
    except TimelineMapError as exc:
        return str(exc)


def _suggestion(n: int, clip: Clip, kind: str) -> EditDecision:
    """A cut inside ``clip``; ``placed`` names its recording and where it plays, ``moved`` wrongly."""
    start = clip.source_start + 0.2
    at = clip.timeline_start + 0.2 + (5.0 if kind == "moved" else 0.0)
    return EditDecision(
        id=f"{kind}-{n}",
        type=EditDecisionType.REMOVE,
        track_id=clip.track_id,
        start=start,
        end=start + 0.3,
        applied=False,
        timebase="source",
        source_id=None if kind == "lane" else clip.source_id,
        source_timeline_span=None if kind == "lane" else RangeInterval(start=at, end=at + 0.3),
    )


@pytest.fixture
def project(minimal_project: Path) -> EpisodeProject:
    """Two lanes of 1 s clips, the guest's from a second source, each with suggestions in it."""
    project = load_project(minimal_project)
    raw = project.workspace_path() / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    for name in ("host", "guest", "take"):
        (raw / f"{name}.wav").write_bytes(name.encode())
    project.tracks = [
        Track(
            id=name,
            label=name,
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path=f"raw/{name}.wav", duration_sec=500.0),
        )
        for name in ("host", "guest")
    ]
    project.sources = [SourceRecording(id="take", path="raw/take.wav")]
    project.clips = [
        Clip(
            id=f"{track_id}-{n}",
            track_id=track_id,
            source_id="take" if track_id == "guest" else None,
            source_start=2.0 * n,
            source_end=2.0 * n + 1.0,
            timeline_start=float(n),
        )
        for track_id in ("host", "guest")
        for n in range(CLIPS)
    ]
    project.transcripts = [
        Transcript(
            track_id=track_id,
            source_id=source_id,
            words=[
                TranscriptWord(text=str(n), start=2.0 * n + 0.1, end=2.0 * n + 0.4)
                for n in range(CLIPS)
            ],
        )
        for track_id, source_id in (("host", None), ("guest", "take"))
    ]
    project.edit_decisions = [
        _suggestion(n, clip, kind)
        for kind in ("lane", "placed", "moved")
        for n, clip in enumerate(project.clips)
        if kind != "lane" or clip.track_id == "host"
    ]
    project.review.comments = [
        TimelineComment(
            id=f"c{n}",
            body="here",
            author="host",
            created_at=_AT,
            updated_at=_AT,
            timeline_start=n + 0.25,
            timeline_end=n + 0.5,
            source_anchors=anchor_interval_to_sources(project, n + 0.25, n + 0.5),
        )
        for n in range(CLIPS)
    ]
    return project


def test_suggested_cuts_are_placed_where_their_clips_play(project: EpisodeProject) -> None:
    rows = map_pending_edits_to_timeline(project, project.edit_decisions)
    assert Counter(row["mappable"] for row in rows) == {True: 3 * CLIPS, False: 2 * CLIPS}
    for row in rows:
        kind, n = str(row["id"]).split("-")
        if kind == "moved":
            assert (row["mappable"], row["timeline_spans"]) == (False, [])
            assert row["suggest_reason"] == SUGGEST_REASON_UNMAPPED
            continue
        assert row["suggest_reason"] is None
        assert row["timeline_start"] == pytest.approx(int(n) % CLIPS + 0.2)
        assert row["timeline_end"] == pytest.approx(int(n) % CLIPS + 0.5)


def test_a_pass_looks_the_clips_up_once(
    project: EpisodeProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    looked_at: Counter[str] = Counter()
    keys, player = session_timeline._clip_keys, session_timeline.lane_player

    def counted_keys(clips: Iterable[Clip]) -> object:
        given = list(clips)
        looked_at["clips"] += len(given)
        return keys(given)

    def counted_player(*args: Any) -> Callable[[Clip, str], bool]:
        plays = player(*args)

        def counted(clip: Clip, track_id: str) -> bool:
            looked_at["clips"] += 1
            return plays(clip, track_id)

        return counted

    monkeypatch.setattr(session_timeline, "_clip_keys", counted_keys)
    monkeypatch.setattr(session_timeline, "lane_player", counted_player)
    monkeypatch.setattr(audio_audit, "measure_window_rms_db", lambda *_args, **_kwargs: -40.0)
    lanes = project_lane_transcripts(project)

    def words() -> None:
        timeline = SessionTimeline(project, frozen=True)
        for lane in lanes:
            for word in lane.transcript.words:
                assert word_timeline_window(timeline, lane, word.start, word.end) is not None

    def joins() -> None:
        for track in project.tracks:
            found = recommend_boundary_fades(project, track_id=track.id, defaults=load_defaults())
            assert len(found) == CLIPS - 1

    passes: tuple[Callable[[], object], ...] = (
        joins,
        lambda: map_pending_edits_to_timeline(project, project.edit_decisions),
        lambda: unplayed_pending_ids(project),
        lambda: comments_with_resolved_anchors(project),
        words,
    )
    for run in passes:
        looked_at.clear()
        run()
        # A few looks at every clip, and for a suggestion at those near it, never at all of
        # them for each suggestion, comment or word.
        assert looked_at["clips"] <= 8 * len(project.clips) + 4 * len(project.edit_decisions)


def test_a_lane_maps_every_second_as_a_single_lookup_does(project: EpisodeProject) -> None:
    del project.clips[3]
    host, guest = (track.id for track in project.tracks)
    for track_id in (host, guest):
        to_source = lane_to_source(project, track_id)
        for n in range(CLIPS + 1):
            for sec in (float(n), n + 1e-9, n - 2e-9, n + 0.5):
                for end in (False, True):
                    assert _said(to_source, sec, end=end) == _said(
                        partial(timeline_to_source, project, track_id), sec, end=end
                    )
    raw = project.workspace_path() / "raw"
    assert lane_to_source(project, guest)(5.0, end=True) == (raw / "take.wav", 9.0)
    assert lane_to_source(project, guest)(5.0) == (raw / "take.wav", 10.0)
    # The host's fourth clip is gone, so its second plays no recorded audio.
    assert lane_to_source(project, host)(3.0, end=True) == (raw / "host.wav", 5.0)
    with pytest.raises(TimelineMapError):
        lane_to_source(project, host)(3.5)


def test_only_a_frozen_timeline_keeps_an_answer_past_an_edit(project: EpisodeProject) -> None:
    frozen, live = SessionTimeline(project, frozen=True), SessionTimeline(project)
    both = (frozen, live)
    first = [t.lane_clips("host") for t in both]
    assert first[0] == first[1] and len(first[0]) == CLIPS
    assert [c.id for c in frozen.clips_near(3.0, 4.0)] == ["host-3", "guest-3"]
    assert live.clips_near(3.0, 4.0) == project.clips
    project.clips = project.clips[1:]
    assert len(frozen.lane_clips("host")) == CLIPS
    assert len(live.lane_clips("host")) == CLIPS - 1
