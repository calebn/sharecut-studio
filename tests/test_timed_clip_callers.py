from __future__ import annotations

import wave
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.edit_log import apply_restores, plan_restores, restore_state
from podcast_mcp.edits.range_edits import edit_selected_range
from podcast_mcp.edits.range_target import build_range_target
from podcast_mcp.edits.source_removals import ScopeChangedAtApproval
from podcast_mcp.engines.asr_silence import placement_digest
from podcast_mcp.engines.clips_ops import RangeEdgeFade, extract_clips_in_timeline_range
from podcast_mcp.engines.lane_window import lane_clip_placements, lane_placements
from podcast_mcp.engines.timeline_render import render_track_segment
from podcast_mcp.models import (
    MUTE_FADE_MS,
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
)
from podcast_mcp.models.clip_timing import ClipTiming, QuietSpan, TimingStep
from podcast_mcp.models.episode import RangeInterval, UnmuteSource

# Source 0-10 s at timeline 5 s: a 2 s hole at source 4 s and a skip of source 8-9 s.
# It plays as source [0,4) at 5, [4,8) at 11 and [9,10) at 15; it ends at 16.
PIECES = [(0.0, 4.0, 5.0), (4.0, 8.0, 11.0), (9.0, 10.0, 15.0)]


def _timing(*, hole: float = 2.0) -> ClipTiming:
    return ClipTiming(
        steps=[
            TimingStep(at=4.0, delta_sec=hole),
            TimingStep(at=8.0, delta_sec=-1.0, quiet=QuietSpan(start_s=7.9, end_s=9.1)),
        ]
    )


def _clip(timing: ClipTiming | None, *, clip_id: str = "c") -> Clip:
    return Clip(
        id=clip_id,
        track_id="host",
        source_id="take",
        source_start=0.0,
        source_end=10.0,
        timeline_start=5.0,
        timing=timing,
    )


def _project(tmp_path: Path, clip: Clip) -> EpisodeProject:
    project = EpisodeProject.create("ep", str(tmp_path))
    project.timeline.tracks = [Track(id="host", label="host", role=TrackRole.DIALOGUE)]
    project.clips = [clip]
    return project


def test_the_fixture_clip_plays_as_three_pieces() -> None:
    clip = _clip(_timing())

    assert clip.virtual_pieces() == PIECES
    assert clip.timeline_end == 16.0


def test_exact_range_mute_across_a_timing_skip_leaves_project_unchanged(tmp_path: Path) -> None:
    project = _project(tmp_path, _clip(_timing()))
    # Timeline [14, 16) plays source [7, 8) and [9, 10), skipping [8, 9).
    target = build_range_target(project, [RangeInterval(start=14, end=16)], ["host"])
    assert [clip.id for clip in target.clips] == ["c"]
    before = project.model_dump(mode="json")

    with pytest.raises(ScopeChangedAtApproval, match="one complete, continuous placement"):
        edit_selected_range(
            project,
            [target],
            "mute",
            propose=False,
            reason="host:range",
            action_id="timed_mute",
            defaults=load_defaults(),
        )

    assert project.model_dump(mode="json") == before


def test_the_placement_digest_follows_the_timing_steps(tmp_path: Path) -> None:
    untimed = placement_digest(_project(tmp_path, _clip(None)))
    timed = placement_digest(_project(tmp_path, _clip(_timing())))
    retimed = placement_digest(_project(tmp_path, _clip(_timing(hole=3.0))))

    assert len({untimed, timed, retimed}) == 3


def test_an_untimed_placement_digest_is_the_old_row_digest(tmp_path: Path) -> None:
    from podcast_mcp.util.hashing import short_digest

    project = _project(tmp_path, _clip(None))

    assert placement_digest(project) == short_digest(repr([("host", "take", 0.0, 10.0, 5.0)]))


def test_extract_carries_the_timing_inside_the_extracted_source() -> None:
    clip = _clip(_timing())

    (whole,) = extract_clips_in_timeline_range(
        [clip], 0.0, 100.0, edge_fade=RangeEdgeFade.keep_clip_fades()
    )
    assert whole.timing == clip.timing
    assert whole.timeline_end == pytest.approx(16.0)

    (head,) = extract_clips_in_timeline_range(
        [clip], 5.0, 11.0, edge_fade=RangeEdgeFade.keep_clip_fades()
    )
    assert (head.source_start, head.source_end) == (0.0, 4.0)
    assert head.timing is None


def test_extract_keeps_only_the_steps_inside_the_sliced_range() -> None:
    clip = _clip(_timing())

    (tail,) = extract_clips_in_timeline_range(
        [clip], 11.0, 100.0, edge_fade=RangeEdgeFade.keep_clip_fades()
    )

    assert (tail.source_start, tail.source_end) == (4.0, 10.0)
    assert tail.timing is not None
    assert [(s.at, s.delta_sec) for s in tail.timing.steps] == [(8.0, -1.0)]
    assert tail.timeline_end == pytest.approx(5.0)


def test_extracting_an_untimed_clip_leaves_timing_unset() -> None:
    (got,) = extract_clips_in_timeline_range(
        [_clip(None)], 6.0, 9.0, edge_fade=RangeEdgeFade.keep_clip_fades()
    )

    assert got.timing is None
    assert (got.source_start, got.source_end, got.timeline_start) == (1.0, 4.0, 0.0)


def test_a_timed_clip_is_one_placement_per_piece(tmp_path: Path) -> None:
    project = _project(tmp_path, _clip(_timing()))
    track = project.track_by_id("host")

    pairs = lane_clip_placements(project, track)

    assert [(p.src_start, p.src_end, p.tl_start, p.tl_end) for _, p in pairs] == [
        (0.0, 4.0, 5.0, 9.0),
        (4.0, 8.0, 11.0, 15.0),
        (9.0, 10.0, 15.0, 16.0),
    ]
    assert {c.id for c, _ in pairs} == {"c"}
    assert [p.to_session(s) for (_, p), s in zip(pairs, (3.0, 5.0, 9.5), strict=True)] == [
        8.0,
        12.0,
        15.5,
    ]


def test_a_hole_or_a_skip_between_pieces_keeps_them_separate_stretches(tmp_path: Path) -> None:
    project = _project(tmp_path, _clip(_timing()))

    got = lane_placements(project, project.track_by_id("host"))

    assert [(p.src_start, p.tl_start, p.tl_end) for p in got] == [
        (0.0, 5.0, 9.0),
        (4.0, 11.0, 15.0),
        (9.0, 15.0, 16.0),
    ]


def test_an_untimed_clip_keeps_its_single_placement(tmp_path: Path) -> None:
    project = _project(tmp_path, _clip(None))

    (pair,) = lane_clip_placements(project, project.track_by_id("host"))

    placement = pair[1]
    assert (placement.src_start, placement.src_end, placement.tl_start, placement.tl_end) == (
        0.0,
        10.0,
        5.0,
        15.0,
    )
    assert placement.excluded_word_spans == ()


@pytest.mark.parametrize(
    ("window", "first_source", "first_timeline"),
    [
        ((9.0, 12.0), 4.0, 2.0),
        ((9.5, 100.0), 4.0, 1.5),
        ((7.0, 100.0), 2.0, 0.0),
        ((11.0, 100.0), 4.0, 0.0),
        ((9.0, 100.0), 4.0, 2.0),
    ],
)
def test_extract_places_a_window_opening_in_a_hole_at_the_next_piece(
    window: tuple[float, float], first_source: float, first_timeline: float
) -> None:
    clip = _clip(_timing())

    got = extract_clips_in_timeline_range(
        [clip], *window, edge_fade=RangeEdgeFade.keep_clip_fades()
    )

    assert (got[0].source_start, got[0].timeline_start) == pytest.approx(
        (first_source, first_timeline)
    )


def test_a_timed_peer_clip_is_laid_out_once_per_piece_in_a_removal(tmp_path: Path) -> None:
    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.edits.speech_energy_guard import _removal_cells
    from podcast_mcp.models import MediaAsset

    timing = ClipTiming(steps=[TimingStep(at=4.0, delta_sec=2.0)])
    project = _project(tmp_path, _clip(timing))
    track = project.track_by_id("host")
    track.media = MediaAsset(path="raw/h.wav", duration_sec=60, sample_rate=16_000, channels=1)

    got = _removal_cells(
        project, "host", 0.0, 60.0, None, removal_span=(12.0, 13.0), defaults=load_defaults()
    )

    assert got.sole == [(round(12.0 * got.rate), round(13.0 * got.rate))]
    assert got.shared == []
    assert [(run.dest, run.length) for run in got.runs] == [(got.sole[0][0], got.rate)]
    assert got.runs[0].first == round(5.0 * got.rate)


def test_an_untimed_peer_clip_removal_is_one_stretch(tmp_path: Path) -> None:
    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.edits.speech_energy_guard import _removal_cells
    from podcast_mcp.models import MediaAsset

    project = _project(tmp_path, _clip(None))
    project.track_by_id("host").media = MediaAsset(
        path="raw/h.wav", duration_sec=60, sample_rate=16_000, channels=1
    )

    got = _removal_cells(
        project, "host", 0.0, 60.0, None, removal_span=(7.0, 8.0), defaults=load_defaults()
    )

    assert got.sole == [(7 * got.rate, 8 * got.rate)]
    assert [(r.dest, r.first, r.length) for r in got.runs] == [
        (7 * got.rate, 2 * got.rate, got.rate)
    ]


def test_a_mute_region_across_a_step_is_excluded_in_each_piece_it_touches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from podcast_mcp.engines import lane_window
    from podcast_mcp.models import ClipMuteRegion

    media = tmp_path / "raw" / "h.wav"
    monkeypatch.setattr(lane_window, "resolve_clip_audio_path", lambda *_: media)
    monkeypatch.setattr(lane_window, "probe_media", lambda _: SimpleNamespace(sample_rate=1000))
    clip = _clip(_timing())
    clip.mute_regions = [ClipMuteRegion(start_s=3.0, end_s=5.0, fade_out_ms=0, fade_in_ms=0)]
    project = _project(tmp_path, clip)

    pairs = lane_clip_placements(project, project.track_by_id("host"))

    spans = [p.excluded_word_spans for _, p in pairs]
    assert [len(piece) for piece in spans] == [1, 1, 0]
    assert spans[0][0] == pytest.approx((3.0, 4.0), abs=2e-3)
    assert spans[1][0] == pytest.approx((4.0, 5.0), abs=2e-3)


def test_a_removal_across_a_hole_covers_only_the_source_that_plays(tmp_path: Path) -> None:
    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.edits.speech_energy_guard import _removal_cells
    from podcast_mcp.models import MediaAsset

    timing = ClipTiming(steps=[TimingStep(at=4.0, delta_sec=2.0)])
    project = _project(tmp_path, _clip(timing))
    project.track_by_id("host").media = MediaAsset(
        path="raw/h.wav", duration_sec=60, sample_rate=16_000, channels=1
    )

    got = _removal_cells(
        project, "host", 0.0, 60.0, None, removal_span=(8.0, 12.0), defaults=load_defaults()
    )

    rate = got.rate
    assert got.sole == [(8 * rate, 9 * rate), (11 * rate, 12 * rate)]
    assert got.shared == []
    assert [(r.dest, r.first, r.length) for r in got.runs] == [
        (8 * rate, 3 * rate, rate),
        (11 * rate, 4 * rate, rate),
    ]


@pytest.mark.parametrize("propose", [False, True], ids=["direct", "staged"])
@pytest.mark.parametrize(
    ("skip", "start", "end", "expected"),
    [
        (1.0, 14.0, 16.0, [(7.0, 8.0, MUTE_FADE_MS, 0), (9.0, 10.0, 0, MUTE_FADE_MS)]),
        (1.0, 15.2, 15.8, [(9.2, 9.8, MUTE_FADE_MS, MUTE_FADE_MS)]),
        (1e-6, 14.0, 17.0 - 1e-6, [(7.0, 10.0, MUTE_FADE_MS, MUTE_FADE_MS)]),
    ],
    ids=["across-skip", "one-piece", "at-storage-tolerance"],
)
def test_ordinary_range_mute_preserves_playable_source_pieces(
    tmp_path: Path,
    propose: bool,
    skip: float,
    start: float,
    end: float,
    expected: list[tuple[float, float, int, int]],
) -> None:
    timing = _timing()
    timing.steps[1].delta_sec = -skip
    clip = _clip(timing)
    clip.source_id = None
    project = _project(tmp_path, clip)
    project.tracks[0].media = MediaAsset(path="raw/host.wav", duration_sec=10.0)
    project.ensure_dirs()
    with wave.open(str(project.raw_dir() / "host.wav"), "wb") as raw:
        raw.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        raw.writeframes((b"\x00\x10" * 10 + b"\x00\xf0" * 10) * 4000)
    target = build_range_target(project, [RangeInterval(start=start, end=end)], ["host"])
    defaults = load_defaults()
    edit_selected_range(
        project,
        [target],
        "mute",
        propose=propose,
        reason="host:range",
        action_id="timed_mute",
        defaults=defaults,
    )
    if propose:
        approve_edits(project, ["timed_mute"], defaults=defaults)
    (updated,) = project.clips
    assert [
        (round(region.start_s, 9), round(region.end_s, 9), region.fade_out_ms, region.fade_in_ms)
        for region in updated.mute_regions
    ] == expected
    assert updated.timing == clip.timing
    assert updated.off_speaker_mute_regions == []

    inverse = project.editorial.edit_log[-1].inverse
    assert isinstance(inverse, UnmuteSource)
    assert [(span.start, span.end) for span in inverse.spans] == [
        (region.start_s, region.end_s) for region in updated.mute_regions
    ]
    if skip == 1.0 and start == 14.0:
        exposed = project.model_copy(deep=True)
        exposed.clips[0].timing = ClipTiming(steps=timing.steps[:1])
        out = tmp_path / "exposed-source.wav"
        render_track_segment(exposed, "host", 15.2, 15.8, out, defaults)
        with wave.open(str(out), "rb") as audio:
            assert any(audio.readframes(audio.getnframes()))
    plans, conflicts = plan_restores(
        project, [project.editorial.edit_log[-1].id], defaults=defaults
    )
    assert not conflicts
    apply_restores(project, plans, defaults=defaults)
    assert project.clips[0].mute_regions == []


def test_restore_ignores_a_later_mute_that_did_not_write_the_skipped_source(
    tmp_path: Path,
) -> None:
    clip = _clip(None)
    clip.source_id = None
    project = _project(tmp_path, clip)
    project.tracks[0].media = MediaAsset(path="raw/host.wav", duration_sec=10.0)
    project.ensure_dirs()
    with wave.open(str(project.raw_dir() / "host.wav"), "wb") as raw:
        raw.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        raw.writeframes((b"\x00\x10" * 10 + b"\x00\xf0" * 10) * 4000)
    defaults = load_defaults()

    def mute(start: float, end: float, action_id: str) -> None:
        target = build_range_target(project, [RangeInterval(start=start, end=end)], ["host"])
        edit_selected_range(
            project,
            [target],
            "mute",
            propose=False,
            reason="host:range",
            action_id=action_id,
            defaults=defaults,
        )

    mute(13.25, 13.75, "prior-skip")
    mute(12.2, 12.6, "prior-left")
    project.clips[0].timing = _timing()
    mute(14.0, 16.0, "later-cross-skip")
    project = EpisodeProject.model_validate(project.model_dump(mode="json"))
    skipped, left, later = project.editorial.edit_log
    assert later.inverse is None
    assert restore_state(project, left).code == "overlapped_by_unrestorable_mute"
    assert restore_state(project, skipped).state == "ready"

    legacy = project.model_copy(deep=True)
    del legacy.editorial.edit_log[-1].params["range_mute_source_spans"]
    assert (
        restore_state(legacy, legacy.editorial.edit_log[0]).code
        == "overlapped_by_unrestorable_mute"
    )

    plans, conflicts = plan_restores(project, [skipped.id], defaults=defaults)
    assert not conflicts
    apply_restores(project, plans, defaults=defaults)
    assert [(r.start_s, r.end_s) for r in project.clips[0].mute_regions] == [
        (7.0, 8.0),
        (9.0, 10.0),
    ]
