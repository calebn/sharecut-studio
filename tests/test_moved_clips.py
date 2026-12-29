"""What was made from a clip, or written past the end, after clips were dragged, cut or split."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from late_view import Show
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.range_edits import edit_selected_range
from podcast_mcp.edits.range_target import range_geometry, range_media_seal
from podcast_mcp.engines.clips_ops import split_clip_at
from podcast_mcp.export.chapters import chapters_in_show, render_chapters_json
from podcast_mcp.models import Clip, EditDecision, EpisodeProject, Track
from podcast_mcp.models.clip_timing import ClipTiming
from podcast_mcp.models.editorial import (
    CutIntent,
    EditDecisionType,
    ExactRangeTarget,
    RangeInterval,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document.feed import FeedService
from podcast_mcp.services.media._video_clip_range import AskedRange


def _change(show: Show, change) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        show.sync.ws.mutate("before", "after", change)


@pytest.fixture
def show(minimal_project: Path) -> Show:
    made = Show(minimal_project)

    def no_music(project: EpisodeProject) -> None:
        project.timeline.clips = [c for c in project.timeline.clips if c.track_id != "music"]
        project.timeline.tracks = [t for t in project.timeline.tracks if t.id != "music"]

    _change(made, no_music)
    return made


def _chapters(show: Show) -> list[str]:
    text = render_chapters_json(chapters_in_show(show.sync.ws.project))
    return [chapter["title"] for chapter in json.loads(text)["chapters"]]


def _soundbites(show: Show) -> list[tuple[float, float]]:
    xml = FeedService(show.sync.ws).present("item_xml")
    return [
        (float(a), float(b))
        for a, b in re.findall(r'soundbite startTime="([\d.]+)" duration="([\d.]+)"', xml)
    ]


def _late_warnings(show: Show) -> list[str]:
    findings = FeedService(show.sync.ws).read().findings
    return [f.message for f in findings if "after the show ends" in f.message]


def _social_clip(show: Show, start: float, end: float) -> str:
    show.send("AddSocialClip", {"track_id": "host", "start": start, "end": end, "title": "Clip"})
    made = show.sync.ws.project.social_clip_candidates[-1].id
    show.send("UpdateSocialClipDetails", {"id": made, "approved": True})
    return made


def _drag(show: Show, clip: str, at: float, track: str = "host") -> None:
    move = {"clip_id": clip, "track_id": track, "timeline_start": at}
    show.send("MoveClips", {"clips": [move]})


def test_a_chapter_that_a_cut_left_at_the_end_is_in_no_export(show: Show) -> None:
    show.send("AddChapter", {"time": 0, "title": "Intro"})
    show.send("AddChapter", {"time": 103, "title": "Outro"})
    assert _chapters(show) == ["Intro", "Outro"]
    show.cut(103, 105)
    assert _chapters(show) == ["Intro"]
    assert _late_warnings(show) == [
        "The chapter at 1:43 starts after the show ends, so exports leave it out."
    ]


def test_nothing_past_the_end_is_published_after_the_last_clip_is_deleted(show: Show) -> None:
    show.send("AddChapter", {"time": 100, "title": "Outro"})
    show.send("AddChapter", {"time": 102, "title": "Thanks"})
    _social_clip(show, 100.0, 105.0)
    show.send("DeleteClip", {"clip_id": "e", "mode": "gap", "override_audio_checks": True})
    assert (_chapters(show), _soundbites(show)) == ([], [])
    assert _late_warnings(show) == [
        "2 chapters start after the show ends, so exports leave them out."
    ]


def test_a_social_clip_goes_with_the_clip_it_was_made_from(show: Show) -> None:
    made = _social_clip(show, 60.0, 65.0)
    _drag(show, "c", 70.0)
    assert _soundbites(show) == [(70.0, 5.0)]
    _drag(show, "c", 70.0, "guest")
    [candidate] = show.sync.ws.project.social_clip_candidates
    assert (candidate.id, candidate.track_id, candidate.start) == (made, "guest", 70.0)


def test_a_social_clip_goes_with_all_of_its_clips_and_the_pause_between(show: Show) -> None:
    host = [c for c in show.sync.ws.project.clips if c.track_id == "host"]
    first, second = sorted(host, key=lambda c: c.timeline_start)[:2]
    start, end = first.timeline_end - 1.0, second.timeline_start + 1.0
    _social_clip(show, start, end)
    moves = [
        {"clip_id": c.id, "track_id": "host", "timeline_start": c.timeline_start + 300.0}
        for c in (first, second)
    ]
    show.send("MoveClips", {"clips": moves})
    assert _soundbites(show) == [(start + 300.0, end - start)]


def test_a_social_clip_over_a_clip_that_stays_does_not_move(show: Show) -> None:
    clips = sorted(
        (c for c in show.sync.ws.project.clips if c.track_id == "host"),
        key=lambda c: c.timeline_start,
    )
    first, middle, last = clips[:3]
    _social_clip(show, first.timeline_end - 1.0, last.timeline_start + 1.0)
    before = _soundbites(show)
    moves = [
        {"clip_id": c.id, "track_id": "host", "timeline_start": c.timeline_start + 300.0}
        for c in (first, last)
    ]
    show.send("MoveClips", {"clips": moves})
    assert middle.id not in {move["clip_id"] for move in moves}
    assert _soundbites(show) == before


def _mute(show: Show, name: str, track: str, start: float, end: float) -> str:
    mute = EditDecision(
        id=name, type=EditDecisionType.MUTE, track_id=track, start=start, end=end, applied=False
    )
    _change(show, lambda p: setattr(p.editorial, "edit_decisions", [mute]))
    show.send("ApproveEdits", {"ids": [name], "override_audio_checks": True})
    return show.sync.ws.project.editorial.edit_log[-1].id


def _mute_range(show: Show, track: str, start: float, end: float, *others: str) -> str:
    tracks = [track, *others]
    project, spans = show.sync.ws.project, [RangeInterval(start=start, end=end)]
    target = ExactRangeTarget(
        intervals=spans,
        track_ids=tracks,
        clips=range_geometry(project, spans, tracks),
        media_seals={t: range_media_seal(project, t) for t in tracks},
    )
    _change(
        show,
        lambda p: edit_selected_range(
            p,
            [target],
            "mute",
            propose=False,
            reason="host:range",
            action_id=f"range_{start}",
            boundary_intent=CutIntent.HUMAN_BOUNDARIES,
            defaults=load_defaults(),
        ),
    )
    return show.sync.ws.project.editorial.edit_log[-1].id


def _restore(show: Show, record: str) -> dict:
    return show.send("RestoreAppliedEdit", {"ids": [record]})["command"]["payload"]["result"]


def _muted(show: Show, clip_id: str) -> bool:
    return bool(next(c for c in show.sync.ws.project.clips if c.id == clip_id).mute_regions)


def test_a_mute_is_restored_on_the_track_its_clip_went_to(show: Show) -> None:
    record = _mute(show, "s1", "host", 61.2, 61.8)
    _drag(show, "c", 60.0, "guest")
    assert _muted(show, "c")
    result = _restore(show, record)
    assert result["status"] == "restored", result["conflicts"]
    assert not _muted(show, "c")


def test_a_mute_over_a_split_is_restored_on_both_tracks(show: Show) -> None:
    [whole] = [c for c in show.sync.ws.project.clips if c.id == "c"]
    halves = split_clip_at(whole, 61.5, defaults=load_defaults())
    _change(
        show,
        lambda p: setattr(p.timeline, "clips", [*(c for c in p.clips if c.id != "c"), *halves]),
    )
    record = _mute(show, "s1", "host", 61.2, 61.8)
    ids = [half.id for half in halves]
    assert [_muted(show, i) for i in ids] == [True, True]
    _drag(show, ids[1], halves[1].timeline_start, "guest")
    assert _restore(show, record)["status"] == "restored"
    assert [_muted(show, i) for i in ids] == [False, False]


def test_a_mute_is_restored_on_both_halves_of_a_clip_split_after_it_was_dragged(show: Show) -> None:
    record = _mute(show, "s1", "host", 61.2, 61.8)
    _drag(show, "c", 60.0, "guest")
    show.send("SplitAtTime", {"at_time": 61.5, "track_ids": ["guest"]})
    halves = [c.id for c in show.sync.ws.project.clips if c.mute_regions]
    assert len(halves) == 2
    assert _restore(show, record)["status"] == "restored"
    assert [_muted(show, half) for half in halves] == [False, False]


def test_a_mute_made_before_on_another_track_stays(show: Show) -> None:
    again = Clip(id="y", track_id="host", source_start=60, source_end=65, timeline_start=200)
    _change(show, lambda p: p.timeline.clips.append(again))
    _drag(show, "y", 200.0, "guest")
    _mute_range(show, "guest", 201.0, 202.0)
    record = _mute_range(show, "host", 61.0, 62.0)
    _drag(show, "y", 200.0, "host")
    _drag(show, "y", 200.0, "guest")
    _restore(show, record)
    assert _muted(show, "y")
    assert not _muted(show, "c")


@pytest.mark.parametrize("dragged_on", [False, True])
def test_a_mute_made_on_the_new_track_keeps_what_it_muted(show: Show, dragged_on: bool) -> None:
    record = _mute(show, "s1", "host", 61.2, 61.8)
    _drag(show, "c", 60.0, "guest")
    _mute_range(show, "guest", 61.0, 62.0)
    if dragged_on:
        _change(show, lambda p: p.timeline.tracks.append(Track(id="third", label="Third")))
        _drag(show, "c", 60.0, "third")
    before = next(c for c in show.sync.ws.project.clips if c.id == "c").mute_regions
    assert [(round(m.start_s), round(m.end_s)) for m in before] == [(61, 62)]
    assert _restore(show, record)["status"] == "conflict"
    assert next(c for c in show.sync.ws.project.clips if c.id == "c").mute_regions == before


@pytest.mark.parametrize("ppm", [0.0, 500.0])
def test_a_split_leaves_a_waiting_video_range_as_it_was(show: Show, ppm: float) -> None:
    project = show.sync.ws.project.model_copy(deep=True)
    whole = Clip(
        id="d",
        track_id="host",
        source_start=0,
        source_end=3600,
        timeline_start=0,
        timing=ClipTiming(steps=[], drift_ppm=ppm) if ppm else None,
    )
    project.timeline.clips = [whole]
    asked = AskedRange.of(project, "typed", 990, 1010)
    first, second = split_clip_at(whole, 1000.0, defaults=load_defaults())
    project.timeline.clips = [first, second]
    assert asked.now(project) == (990, 1010)
    late = second.model_copy(update={"source_start": second.source_start + 0.5})
    project.timeline.clips = [first, late]
    assert AskedRange.of(project, "typed", 990, 1010).playing != asked.playing
