"""A muted range is silent in the sessions Sharecut exports for other audio editors (#1449)."""

from __future__ import annotations

import random
from pathlib import Path

import pytest
from tests.daw_export_fixture import _pcm_wav

from podcast_mcp.export.audition_project import audition_project
from podcast_mcp.export.daw_timeline import DawItem, build_daw_timeline
from podcast_mcp.export.reaper_project import reaper_project
from podcast_mcp.models import (
    Clip,
    ClipMuteRegion,
    EpisodeProject,
    FadeCurve,
    Track,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.clip_timing import ClipTiming

RATE = 48_000


def _project(root: Path, *clips: Clip) -> EpisodeProject:
    root.mkdir(exist_ok=True)
    project = EpisodeProject.create("episode", str(root))
    media = _pcm_wav(root / "room.wav", RATE, 1, 10 * RATE, 1)
    project.timeline.tracks = [
        Track(id=track_id, label=track_id.title(), media=media)
        for track_id in dict.fromkeys(clip.track_id for clip in clips)
    ]
    project.timeline.clips = list(clips)
    return project


def _clip(start: float, end: float, at: float, *mutes: ClipMuteRegion, **fields: object) -> Clip:
    return Clip.model_validate(
        {
            "id": "a",
            "track_id": "host",
            "source_start": start,
            "source_end": end,
            "timeline_start": at,
            "mute_regions": list(mutes),
            **fields,
        }
    )


def _shape(item: DawItem) -> tuple[float, float, float, int, int]:
    return (
        round(item.position_sec, 6),
        item.start_frame / RATE,
        item.end_frame / RATE,
        item.fade_in_ms,
        item.fade_out_ms,
    )


def test_a_muted_range_splits_the_item_and_keeps_its_ramps(tmp_path: Path) -> None:
    mute = ClipMuteRegion(start_s=3, end_s=4, fade_out_ms=20, fade_in_ms=10)
    clip = _clip(
        2,
        6,
        10,
        mute,
        fade_in_ms=30,
        fade_out_ms=40,
        fade_in_curve=FadeCurve.S,
        fade_out_curve=FadeCurve.EQUAL_POWER,
        gain_db=-3,
    )
    timeline = build_daw_timeline(_project(tmp_path, clip))
    left, right = timeline.tracks[0].items

    # The mute falls silent over its first 20 ms and comes back over its last 10 ms.
    assert _shape(left) == (10, 2, 3.02, 30, 20)
    assert _shape(right) == (11.99, 3.99, 6, 10, 40)
    assert (left.fade_in_curve, left.fade_out_curve) == (FadeCurve.S, FadeCurve.LINEAR)
    assert (right.fade_in_curve, right.fade_out_curve) == (FadeCurve.LINEAR, FadeCurve.EQUAL_POWER)
    assert (left.gain_db, right.gain_db) == (-3, -3)
    assert reaper_project(timeline).count("<ITEM") == 2


def test_each_track_of_a_speaker_split_keeps_only_its_own_turns(tmp_path: Path) -> None:
    turns = [(0, 3, "host"), (3, 7, "guest"), (7, 10, "host")]
    clips = [
        _clip(
            0,
            10,
            0,
            *(ClipMuteRegion(start_s=a, end_s=b) for a, b, who in turns if who != speaker),
            id=speaker,
            track_id=speaker,
        )
        for speaker in ("host", "guest")
    ]
    timeline = build_daw_timeline(_project(tmp_path, *clips))

    heard = {
        track.label: [(item.start_frame / RATE, item.end_frame / RATE) for item in track.items]
        for track in timeline.tracks
    }
    assert heard == {"Host": [(0, 3.005), (6.995, 10)], "Guest": [(2.995, 7.005)]}
    assert len(timeline.media) == 1


def test_mutes_at_and_past_the_clip_edges_leave_no_scraps(tmp_path: Path) -> None:
    clip = _clip(
        2,
        6,
        0,
        ClipMuteRegion(start_s=1, end_s=2.5),
        ClipMuteRegion(start_s=5.5, end_s=8),
        fade_in_ms=30,
        fade_out_ms=30,
    )
    (item,) = build_daw_timeline(_project(tmp_path, clip)).tracks[0].items
    assert _shape(item) == (0.495, 2.495, 5.505, 5, 5)

    muted = _clip(2, 6, 0, ClipMuteRegion(start_s=0, end_s=8))
    timeline = build_daw_timeline(_project(tmp_path, muted))
    assert timeline.tracks[0].items == ()
    assert len(timeline.media) == 1, "the recording still travels with the session"


def test_a_mute_too_short_for_its_fades_is_silent_throughout(tmp_path: Path) -> None:
    clip = _clip(0, 6, 0, ClipMuteRegion(start_s=3.52, end_s=3.62, fade_in_ms=120))
    left, right = build_daw_timeline(_project(tmp_path, clip)).tracks[0].items
    assert (_shape(left)[2], _shape(right)[1]) == (3.52, 3.62)


def test_a_word_left_out_inside_a_mute_does_not_end_it(tmp_path: Path) -> None:
    clip = _clip(
        0,
        8,
        0,
        ClipMuteRegion(start_s=3, end_s=4),
        ClipMuteRegion(start_s=3.5, end_s=6, gain_db=-6),
    )
    project = _project(tmp_path, clip)
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="um", start=3.6, end=3.7, ignored=True)],
        )
    ]
    left, right = build_daw_timeline(project).tracks[0].items
    assert (_shape(left)[2], _shape(right)[1]) == (3.005, 3.995)


def test_a_word_left_out_of_the_mix_is_silent_and_a_lowered_range_stays(tmp_path: Path) -> None:
    clip = _clip(0, 6, 0, ClipMuteRegion(start_s=1, end_s=2, gain_db=-12))
    project = _project(tmp_path, clip)
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="um", start=3, end=3.5, ignored=True)],
        )
    ]
    assert [
        (item.start_frame / RATE, item.end_frame / RATE)
        for item in build_daw_timeline(project).tracks[0].items
    ] == [(0, 3.005), (3.495, 6)]


def test_a_muted_range_of_a_drifting_clip_lands_at_its_rate(tmp_path: Path) -> None:
    clip = _clip(
        0,
        8,
        1,
        ClipMuteRegion(start_s=2, end_s=4, fade_out_ms=0, fade_in_ms=0),
        timing=ClipTiming(steps=(), drift_ppm=1000),
    )
    left, right = build_daw_timeline(_project(tmp_path, clip)).tracks[0].items
    assert left.position_sec == 1
    assert right.position_sec == pytest.approx(1 + 4 * 1.001)
    assert left.playrate == right.playrate == pytest.approx(1 / 1.001)


def test_any_mix_of_mutes_and_fades_still_exports(tmp_path: Path) -> None:
    """The Audition writer refuses fades that overlap or outgrow their clip."""
    rng = random.Random(1449)
    project = _project(tmp_path, _clip(1, 9, 0.1))
    for _ in range(60):
        mutes = []
        for _ in range(rng.randint(1, 12)):
            start = rng.uniform(0, 9.5)
            mutes.append(
                ClipMuteRegion(
                    start_s=start,
                    end_s=start + rng.choice([0.0005, 0.004, 0.02, 0.5]) * rng.uniform(0.5, 1.5),
                    fade_out_ms=rng.choice([0, 1, 5, 80]),
                    fade_in_ms=rng.choice([0, 1, 5, 80]),
                )
            )
        clip = _clip(1, 9, 0.1, *mutes, fade_in_ms=200, fade_out_ms=200)
        project.timeline.clips = [clip]
        timeline = build_daw_timeline(project)
        session = audition_project(timeline)
        assert len(session.tracks) == 1, "two parts of one clip overlap"
