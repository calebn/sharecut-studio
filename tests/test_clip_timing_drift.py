"""Per-clip clock drift on a timing map (#5589): model, mapping, edits and the 2.15 format."""

from __future__ import annotations

import json
import math
from itertools import pairwise
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from pause_policy_public_helpers import RATE, room, voice, write_wav
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.edit_log import apply_restores, plan_restores
from podcast_mcp.edits.ripple import apply_trim_geometry, plan_trim
from podcast_mcp.edits.transcript_cuts import cut_words
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.engines.clips_ops import split_clip_at
from podcast_mcp.engines.sample_grid import Piece, cell_samples, lay_out, stretch
from podcast_mcp.engines.session_timeline import (
    SessionTimeline,
    clip_source_at_timeline,
    shift_at,
)
from podcast_mcp.engines.timed_pieces import expand_timed_pieces
from podcast_mcp.models import (
    Clip,
    CutIntent,
    EditMode,
    EpisodeProject,
    MediaAsset,
    Track,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.clip_timing import ClipTiming
from podcast_mcp.models.episode import load_project, save_project
from podcast_mcp.services.media.ingest import _window_pieces
from podcast_mcp.util.timebase import SourceSec as S
from podcast_mcp.util.timebase import TimelineSec as T

DEFAULTS = load_defaults()
PPM = 80.0
SCALE = 1 + PPM * 1e-6


def _clip(timing: dict | None = None, **kw: float) -> Clip:
    base = {"id": "a", "track_id": "host", "source_start": 0, "source_end": 600}
    base |= {"timeline_start": 10.0, **kw}
    return Clip.model_validate({**base, "timing": timing or {"steps": [], "drift_ppm": PPM}})


def _project(clips: list[Clip]) -> EpisodeProject:
    project = EpisodeProject.create("drift_test", "/tmp/ws-drift")
    project.timeline.tracks = [
        Track(id="host", label="Host", media=MediaAsset(path="raw/host.wav", duration_sec=900.0))
    ]
    project.timeline.clips = clips
    return project


def test_80_ppm_over_600_s_stretches_the_clip_by_48_ms() -> None:
    clip = _clip()
    assert clip.time_scale == SCALE
    assert clip.timeline_end == pytest.approx(610.048)
    assert clip.source_to_timeline(300) == pytest.approx(310.024)
    assert clip.timeline_to_source(310.024) == pytest.approx(300)
    assert clip.source_to_timeline(600) == pytest.approx(clip.timeline_end)
    assert shift_at(clip, 0) == pytest.approx(10)
    assert shift_at(clip, 600) == pytest.approx(10.048)
    assert clip.timing is not None and clip.timing.summary() == "clock drift +80 ppm"


def test_steps_and_drift_combine_and_skips_play_scaled() -> None:
    skip = {"at": 200, "delta_sec": -1, "quiet": {"start_s": 199, "end_s": 202}}
    steps = [{"at": 100, "delta_sec": 2}, skip]
    clip = _clip({"steps": steps, "drift_ppm": PPM}, source_end=300)
    pieces = clip.virtual_pieces()
    assert pieces == [
        (0, 100, 10),
        (100, 200, pytest.approx(10 + 100 * SCALE + 2)),
        (201, 300, pytest.approx(10 + 200 * SCALE + 2)),
    ]
    # The skipped second is source time, so it removes SCALE seconds of timeline.
    assert clip.timeline_end == pytest.approx(10 + 300 * SCALE + 2 - SCALE)
    assert clip.source_to_timeline(250) == pytest.approx(10 + 249 * SCALE + 2)
    assert clip.timing is not None
    assert clip.timing.summary() == "2 corrections, largest 2000 ms, clock drift +80 ppm"


def test_zero_drift_saves_exactly_as_before_and_drift_round_trips() -> None:
    stepped = _clip({"steps": [{"at": 100, "delta_sec": 2}]})
    assert "drift_ppm" not in json.loads(stepped.model_dump_json())["timing"]
    drifting = _clip()
    dumped = json.loads(drifting.model_dump_json())["timing"]
    assert dumped["drift_ppm"] == PPM and dumped["steps"] == []
    assert Clip.model_validate_json(drifting.model_dump_json()) == drifting
    assert drifting.timing is not None
    assert drifting.timing.row_payload(4)["drift_ppm"] == PPM
    assert "drift_ppm" not in (stepped.timing.row_payload(4) if stepped.timing else {})


@pytest.mark.parametrize(
    ("timing", "match"),
    [
        ({"steps": []}, "needs a step or a drift rate"),
        ({"steps": [], "drift_ppm": 0}, "needs a step or a drift rate"),
        ({"steps": [], "drift_ppm": 1500}, "less than or equal"),
        ({"steps": [], "drift_ppm": float("nan")}, "finite"),
    ],
)
def test_a_map_needs_a_step_or_an_in_range_rate(timing: dict, match: str) -> None:
    with pytest.raises(ValidationError, match=match):
        ClipTiming.model_validate(timing)


def test_session_timeline_maps_points_spans_and_pieces_with_drift() -> None:
    clip = _clip()
    st = SessionTimeline(_project([clip]))
    assert st.source_to_timeline("host", S(300)) == pytest.approx(310.024)
    assert st.timeline_to_source("host", T(310.024)) == pytest.approx(300)
    [(a, b)] = st.map_source_span("host", S(100), S(200))
    assert (a, b) == (pytest.approx(10 + 100 * SCALE), pytest.approx(10 + 200 * SCALE))
    [span] = st.lane_clip_spans("host")
    assert span.timeline_end == pytest.approx(clip.timeline_end)


def test_a_step_map_without_drift_ends_exactly_where_it_did() -> None:
    steps = [{"at": 100.1, "delta_sec": 0.3}, {"at": 200.7, "delta_sec": 0.17}]
    clip = _clip({"steps": steps}, timeline_start=10.3, source_end=300.9)
    old = (10.3 + (300.9 - 0)) + math.fsum([0.3, 0.17])
    assert clip.timeline_end == old  # bit for bit, not approx


def test_a_clip_point_reads_through_the_drift_and_a_hole_reads_its_nearer_edge() -> None:
    clip = _clip({"steps": [{"at": 100, "delta_sec": 2}], "drift_ppm": PPM}, source_end=300)
    assert clip_source_at_timeline(clip, 10 + 50 * SCALE) == pytest.approx(50)
    hole_start = 10 + 100 * SCALE
    assert clip_source_at_timeline(clip, hole_start + 0.5) == pytest.approx(100)
    assert clip_source_at_timeline(clip, hole_start + 1.5) == pytest.approx(100)
    assert clip_source_at_timeline(clip, hole_start + 2 + 50 * SCALE) == pytest.approx(150)


def test_vad_windows_map_back_through_the_drift() -> None:
    clip = _clip({"steps": [{"at": 100, "delta_sec": 2}], "drift_ppm": PPM}, source_end=300)
    pieces = list(_window_pieces(clip, 50.0, 250.0))
    assert len(pieces) == 2
    for src_a, src_b, shift, drift in pieces:
        for s in (src_a, (src_a + src_b) / 2, src_b - 0.001):
            assert s + shift + s * drift == pytest.approx(clip.source_to_timeline(s), abs=1e-9)
    assert pieces[0][0] + pieces[0][2] + pieces[0][0] * pieces[0][3] == pytest.approx(50.0)


def test_a_split_keeps_every_point_where_it_played() -> None:
    clip = _clip()
    left, right = split_clip_at(clip, 310.0, defaults=DEFAULTS)
    assert left.timeline_end == pytest.approx(right.timeline_start)
    assert right.timeline_end == pytest.approx(clip.timeline_end)
    for source_s in (50.0, 250.0, 450.0, 590.0):
        half = left if source_s < left.source_end else right
        assert half.source_to_timeline(source_s) == pytest.approx(clip.source_to_timeline(source_s))


def test_a_gap_trim_of_the_in_edge_keeps_the_rest_of_the_clip_in_place() -> None:
    project = _project([_clip()])
    before = project.clips[0].source_to_timeline(400)
    plan = plan_trim(project, "a", "in", 100.0, EditMode.GAP)
    apply_trim_geometry(project, plan, defaults=DEFAULTS)
    trimmed = project.clips[0]
    assert trimmed.source_start == 100
    assert trimmed.source_to_timeline(400) == pytest.approx(before)


def test_a_ripple_trim_moves_what_follows_by_timeline_seconds() -> None:
    later = Clip(id="b", track_id="host", source_start=700, source_end=800, timeline_start=700)
    project = _project([_clip(), later])
    plan = plan_trim(project, "a", "out", 500.0, EditMode.RIPPLE)
    assert plan.delta == pytest.approx(-100 * SCALE)
    apply_trim_geometry(project, plan, defaults=DEFAULTS)
    assert project.clips[1].timeline_start == pytest.approx(700 - 100 * SCALE)


def test_render_shells_keep_the_drift_and_drop_the_steps() -> None:
    clip = _clip({"steps": [{"at": 100, "delta_sec": 2}], "drift_ppm": PPM})
    shells, _holes, _ordinals = expand_timed_pieces([clip])
    assert [s.timing for s in shells] == [ClipTiming(steps=[], drift_ppm=PPM)] * 2
    assert shells[-1].timeline_end == pytest.approx(clip.timeline_end)
    assert (
        expand_timed_pieces([_clip({"steps": [{"at": 100, "delta_sec": 2}]})])[0][0].timing is None
    )


def test_sample_cells_play_the_source_stretched_to_the_timeline() -> None:
    rate = 1000
    [cell] = lay_out([Piece(0.0, 10.0, 1.0, 1.0 + 10 * 1.001, 1.001)], rate)
    assert (cell.dest, cell.first, cell.count, cell.source_count) == (1000, 0, 10010, 10000)
    assert cell.source_of(cell.dest + 10010) == 10000
    assert cell.timeline_of(5000) == 1000 + 5005
    source = np.arange(10000, dtype=np.float32)
    played = cell_samples(source, cell)
    assert played.shape == (10010,)
    assert played[0] == 0 and played[-1] == 9999
    assert np.all(np.diff(played) > 0)


def test_stretch_keeps_channels_and_is_a_no_op_at_the_same_length() -> None:
    stereo = np.stack([np.arange(100.0), -np.arange(100.0)], axis=1)
    assert stretch(stereo, 100) is stereo
    longer = stretch(stereo, 101)
    assert longer.shape == (101, 2)
    assert np.allclose(longer[:, 0], -longer[:, 1])


def test_a_2_14_project_upgrades_and_a_drifting_one_saves_as_2_15(tmp_path: Path) -> None:
    project = _project([_clip()])
    path = save_project(project, tmp_path / "episode.sharecut")
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["version"] == "2.45"
    reloaded = load_project(path)
    assert reloaded.clips[0].timing == project.clips[0].timing

    written["version"] = "2.14"
    for clip in written["timeline"]["clips"]:
        clip.pop("timing")
    path.write_text(json.dumps(written), encoding="utf-8")
    old = load_project(path)
    assert old.version == "2.45"
    assert old.clips[0].timing is None


@pytest.mark.parametrize("split", [False, True], ids=["one clip", "split in the word"])
@pytest.mark.parametrize("ppm", [60.0, -900.0])
def test_words_of_a_corrected_recording_can_be_cut_and_restored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ppm: float, split: bool
) -> None:
    monkeypatch.setattr("podcast_mcp.engines.vad_silero.get_shared_vad", lambda: None)
    words = [("alpha", 3.0, 3.6), ("bravo", 8.0, 8.6), ("charlie", 14.0, 14.6)]
    samples = room(20.0, 1)
    for _, start, end in words:
        voice(samples, start, end)
    write_wav(tmp_path / "raw" / "guest.wav", samples)
    project = EpisodeProject.create("drift_cut", str(tmp_path))
    media = MediaAsset(path="raw/guest.wav", duration_sec=20.0, sample_rate=RATE, channels=1)
    project.tracks = [Track(id="guest", label="Guest", media=media)]
    timing = ClipTiming(steps=[], drift_ppm=ppm)
    whole = Clip(
        id="g", track_id="guest", source_start=0, source_end=20, timeline_start=0, timing=timing
    )
    project.clips = [*split_clip_at(whole, 8.3, defaults=DEFAULTS)] if split else [whole]
    project.transcripts = [
        Transcript(
            track_id="guest", words=[TranscriptWord(text=t, start=a, end=b) for t, a, b in words]
        )
    ]
    REFINE_GATE.mark_done(project, notes="synthetic")

    edit = cut_words(project, "guest", 1, 1, defaults=DEFAULTS)
    # The split's own declick fades lie in the voice, so only a person's approval takes that cut.
    intent = CutIntent.HUMAN_BOUNDARIES if split else CutIntent.PROGRAMMATIC
    approved = approve_edits(project, [edit.id], defaults=DEFAULTS, application_intent=intent)
    assert approved == 1

    def plays(at: float) -> bool:
        return bool(SessionTimeline(project).map_source_span("guest", S(at), S(at + 0.1)))

    assert [plays(3.2), plays(8.2), plays(14.2)] == [True, False, True]

    plans, conflicts = plan_restores(
        project, [record.id for record in project.editorial.edit_log], defaults=DEFAULTS
    )
    assert conflicts == []
    apply_restores(project, plans, defaults=DEFAULTS)
    pieces = sorted(project.clips, key=lambda c: c.timeline_start)
    assert (pieces[0].source_start, pieces[-1].source_end) == (0, 20)
    for left, right in pairwise(pieces):
        assert right.source_start == pytest.approx(left.source_end)
        assert right.timeline_start == pytest.approx(left.timeline_end)
    assert pieces[-1].timeline_end == pytest.approx(20 * (1 + ppm * 1e-6))
