"""Cutting a segment out of a project's timeline, with real audio."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from edit_wire_helpers import write_wav
from podcast_mcp.engines.ducking import MIX_DUCK_GENERATED_PREFIX
from podcast_mcp.engines.envelope_ids import content_hash
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    Clip,
    EpisodeProject,
    FadeCurve,
    GateFill,
    GateFillSource,
    Track,
    save_project,
)
from podcast_mcp.models.timeline import ClipJoinMode, MediaAsset, TrackRole
from podcast_mcp.segments.store import SegmentStore
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.segment_capture import (
    capture_segment,
    guess_kind,
    parse_range,
    save_segment,
)
from podcast_mcp.util.coded_error import CodedValueError


@pytest.fixture
def workspace(tmp_workspace: Path, sample_wav: Path) -> ProjectWorkspace:
    raw = tmp_workspace / "raw"
    raw.mkdir()
    (raw / "host.wav").write_bytes(sample_wav.read_bytes())
    project = EpisodeProject.create("episode", str(tmp_workspace))
    project.ensure_dirs()
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.MUSIC,
            media=MediaAsset(path="raw/host.wav"),
            fader_db=-4.0,
        )
    ]
    project.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=1.0,
            timeline_start=10.0,
            fade_in_ms=20,
            fade_out_ms=30,
            join_in_mode=ClipJoinMode.CROSSFADE,
        ),
        Clip(id="c2", track_id="host", source_start=1.0, source_end=1.5, timeline_start=13.0),
        Clip(id="late", track_id="host", source_start=0.0, source_end=1.0, timeline_start=500.0),
    ]
    return ProjectWorkspace.open(save_project(project))


def _duration(path: Path) -> float:
    return FFmpegEngine().probe(path).duration_sec


def _rms(path: Path, start: float, end: float) -> float:
    rate, _channels, chunks = FFmpegEngine().stream_pcm_f32(path)
    samples = np.concatenate(list(chunks))
    return float(np.sqrt(np.mean(samples[round(start * rate) : round(end * rate)] ** 2)))


def test_two_clips_become_a_segment_with_relative_offsets(
    workspace: ProjectWorkspace, tmp_path: Path
) -> None:
    out = tmp_path / "cut"
    segment = capture_segment(
        workspace, name="Warm Intro", directory=out, clip_ids=["c2", "c1"], kind="sting"
    )

    assert segment.kind == "sting"
    assert segment.role is TrackRole.MUSIC
    assert segment.fader_db == -4.0
    assert [(c.offset_sec, c.duration_sec) for c in segment.clips] == [(0.0, 1.0), (3.0, 0.5)]
    first = segment.clips[0]
    assert (first.fade_in_ms, first.fade_out_ms, first.join_in_mode) == (
        20,
        30,
        ClipJoinMode.CROSSFADE,
    )
    assert {c.lane for c in segment.clips} == {0}
    assert segment.duration_sec == 3.5
    assert (out / "segment.json").is_file()
    for clip, expected in zip(segment.clips, (1.0, 0.5), strict=True):
        assert clip.audio.endswith(".flac")
        assert _duration(out / clip.audio) == pytest.approx(expected, abs=0.05)
        assert segment.media[clip.audio].bytes == (out / clip.audio).stat().st_size


def test_a_range_trims_the_clips_it_overlaps(workspace: ProjectWorkspace, tmp_path: Path) -> None:
    segment = capture_segment(
        workspace, name="Opening", directory=tmp_path / "cut", time_range=(10.5, 13.25)
    )

    assert [(c.offset_sec, c.duration_sec) for c in segment.clips] == [(0.0, 0.5), (2.5, 0.25)]
    assert _duration(tmp_path / "cut" / segment.clips[0].audio) == pytest.approx(0.5, abs=0.05)


def test_the_role_can_be_overridden(workspace: ProjectWorkspace, tmp_path: Path) -> None:
    segment = capture_segment(
        workspace, name="Ad", directory=tmp_path / "cut", clip_ids=["c1"], role=TrackRole.SFX
    )
    assert segment.role is TrackRole.SFX


def test_the_kind_is_guessed_from_where_the_selection_sits(
    workspace: ProjectWorkspace, tmp_path: Path
) -> None:
    first = capture_segment(workspace, name="A", directory=tmp_path / "a", clip_ids=["c1"])
    last = capture_segment(workspace, name="B", directory=tmp_path / "b", clip_ids=["late"])
    assert first.kind == "intro"
    assert last.kind == "outro"
    assert guess_kind(300.0, 310.0, 3600.0) == "other"


@pytest.mark.parametrize(
    "arguments",
    [
        {"clip_ids": ["c1"], "time_range": (0.0, 5.0)},
        {},
        {"clip_ids": ["nope"]},
        {"time_range": (100.0, 200.0)},
        {"time_range": (5.0, 5.0)},
    ],
)
def test_a_bad_selection_is_refused(
    workspace: ProjectWorkspace, tmp_path: Path, arguments: dict
) -> None:
    with pytest.raises(CodedValueError) as raised:
        capture_segment(workspace, name="X", directory=tmp_path / "cut", **arguments)
    assert raised.value.code.startswith("segment_")


def test_saving_captures_into_the_library_once(workspace: ProjectWorkspace, tmp_path: Path) -> None:
    store = SegmentStore(tmp_path / "lib")
    first = save_segment(workspace, store, name="Warm Intro", clip_ids=["c1"])
    again = save_segment(workspace, store, name="Warm Intro", clip_ids=["c1"])

    assert first.status == "added"
    assert again.status == "unchanged"
    assert store.get(first.id).clips[0].duration_sec == 1.0


@pytest.mark.parametrize(
    ("text", "expected"),
    [("0:00-0:22", (0.0, 22.0)), ("90-1:30:00", (90.0, 5400.0)), ("1:02.5-2:00", (62.5, 120.0))],
)
def test_ranges_parse(text: str, expected: tuple[float, float]) -> None:
    assert parse_range(text) == expected


@pytest.mark.parametrize("text", ["0:22", "a-b", "1:2:3:4-5", "-"])
def test_bad_ranges_are_refused(text: str) -> None:
    with pytest.raises(CodedValueError) as raised:
        parse_range(text)
    assert raised.value.code == "segment_range_invalid"


def test_a_range_cut_mid_clip_carries_no_fade_at_the_cut(
    workspace: ProjectWorkspace, tmp_path: Path
) -> None:
    segment = capture_segment(
        workspace, name="Opening", directory=tmp_path / "cut", time_range=(10.5, 13.25)
    )
    first, second = segment.clips
    assert (first.fade_in_ms, first.join_in_mode) == (0, ClipJoinMode.FADE)
    assert first.fade_out_ms == 30  # the clip's own end is inside the range
    assert second.fade_in_ms == 0 and second.fade_out_ms == 0  # cut at its end


def test_a_range_covering_whole_clips_keeps_their_fades(
    workspace: ProjectWorkspace, tmp_path: Path
) -> None:
    segment = capture_segment(
        workspace, name="Opening", directory=tmp_path / "cut", time_range=(9.0, 14.0)
    )
    assert (segment.clips[0].fade_in_ms, segment.clips[0].fade_out_ms) == (20, 30)
    assert segment.clips[0].join_in_mode is ClipJoinMode.CROSSFADE


def test_a_clip_too_short_to_cut_is_refused(workspace: ProjectWorkspace, tmp_path: Path) -> None:
    with pytest.raises(CodedValueError) as raised:
        capture_segment(
            workspace, name="Sliver", directory=tmp_path / "cut", time_range=(10.0, 10.000001)
        )
    assert raised.value.code == "segment_clip_too_short"


def test_a_bad_name_is_refused_before_any_audio_is_cut(
    workspace: ProjectWorkspace, tmp_path: Path
) -> None:
    out = tmp_path / "cut"
    with pytest.raises(CodedValueError) as raised:
        capture_segment(workspace, name="!!!", directory=out, clip_ids=["c1"])
    assert raised.value.code == "segment_name_invalid"
    assert not out.exists()


def test_a_japanese_name_is_saved_under_a_fallback_id(
    workspace: ProjectWorkspace, tmp_path: Path
) -> None:
    out = tmp_path / "cut"
    segment = capture_segment(
        workspace, name="\u30a4\u30f3\u30c8\u30ed", directory=out, clip_ids=["c1"]
    )
    assert (segment.name, segment.id) == ("\u30a4\u30f3\u30c8\u30ed", "segment-0b528ed0")
    saved = json.loads((out / "segment.json").read_text(encoding="utf-8"))
    assert (saved["name"], saved["id"]) == ("\u30a4\u30f3\u30c8\u30ed", "segment-0b528ed0")
    result = SegmentStore().add(out)
    assert result.id == "segment-0b528ed0"
    assert [s.name for s in SegmentStore().list()] == ["\u30a4\u30f3\u30c8\u30ed"]


def test_overlapping_clips_on_one_track_get_separate_lanes(
    workspace: ProjectWorkspace, tmp_path: Path
) -> None:
    workspace.project.clips.append(
        Clip(id="over", track_id="host", source_start=0.0, source_end=1.0, timeline_start=10.5)
    )
    segment = capture_segment(
        workspace, name="Overlap", directory=tmp_path / "cut", clip_ids=["c1", "over", "c2"]
    )
    lanes = {c.audio: c.lane for c in segment.clips}
    assert len(set(lanes.values())) == 2
    assert segment.clips[0].lane != segment.clips[1].lane
    assert segment.clips[2].lane == segment.clips[0].lane


@pytest.mark.parametrize(
    "update",
    [
        {"bleed_restore": {"source_sha256": "a" * 64, "regions": [{"start_s": 0.1, "end_s": 0.2}]}},
        {"mute_regions": [{"start_s": 0.1, "end_s": 0.2, "fill": {"start_s": 5.0, "end_s": 6.0}}]},
    ],
)
def test_clips_the_capture_cannot_render_faithfully_are_refused(
    workspace: ProjectWorkspace, tmp_path: Path, update: dict[str, object]
) -> None:
    clip = workspace.project.clips[0]
    workspace.project.clips[0] = Clip.model_validate({**clip.model_dump(mode="json"), **update})
    with pytest.raises(CodedValueError) as raised:
        capture_segment(workspace, name="Nope", directory=tmp_path / "cut", clip_ids=["c1"])
    assert raised.value.code == "segment_render_unsupported"


def test_ignored_words_are_muted_in_the_captured_audio(
    workspace: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.models.timeline import ClipMuteRegion

    monkeypatch.setattr(
        "podcast_mcp.engines.mute_regions.IgnoredWordRegions.for_clip",
        lambda self, clip: [ClipMuteRegion(start_s=0.2, end_s=0.3)],
    )
    out = tmp_path / "cut"
    segment = capture_segment(workspace, name="Ignored", directory=out, clip_ids=["c1"])
    path = out / segment.clips[0].audio
    assert _rms(path, 0.22, 0.28) < 1e-4 < _rms(path, 0.4, 0.6)


@pytest.mark.parametrize(
    "update",
    [
        {"bleed_restore": {"source_sha256": "a" * 64, "regions": [{"start_s": 0.8, "end_s": 0.9}]}},
    ],
)
def test_a_range_ignores_unrenderable_regions_outside_it(
    workspace: ProjectWorkspace, tmp_path: Path, update: dict[str, object]
) -> None:
    clip = workspace.project.clips[0]
    workspace.project.clips[0] = Clip.model_validate({**clip.model_dump(mode="json"), **update})
    # The region sits at source 0.8-0.9 (timeline 10.8-10.9); the range ends at 10.5.
    segment = capture_segment(
        workspace, name="Early", directory=tmp_path / "cut", time_range=(10.0, 10.5)
    )
    assert segment.duration_sec == pytest.approx(0.5)
    with pytest.raises(CodedValueError) as raised:
        capture_segment(
            workspace, name="Late", directory=tmp_path / "cut2", time_range=(10.0, 10.85)
        )
    assert raised.value.code == "segment_render_unsupported"


@pytest.mark.parametrize(
    "text",
    ["1:75-2:00", "0:00-0:60", "0:99:99-1:00", "60:00-61:00", "0-" + "9" * 400, "0-100000"],
)
def test_a_range_with_impossible_clock_fields_or_size_is_refused(text: str) -> None:
    with pytest.raises(CodedValueError) as raised:
        parse_range(text)
    assert raised.value.code == "segment_range_invalid"


def test_a_range_still_takes_ordinary_clocks() -> None:
    assert parse_range("0:59-1:15") == (59.0, 75.0)
    assert parse_range("1:02:03.5-1:03:00") == (3723.5, 3780.0)


def test_a_range_leaves_muted_tracks_out(workspace: ProjectWorkspace, tmp_path: Path) -> None:
    clip = workspace.project.clips[0]
    muted = Track(id="noise", label="Noise", role=TrackRole.DIALOGUE, muted=True)
    muted.media = workspace.project.track_by_id(clip.track_id).media
    workspace.project.tracks.insert(0, muted)
    workspace.project.clips.append(
        clip.model_copy(update={"id": "noise1", "track_id": "noise", "timeline_start": 10.0})
    )
    whole = (10.0, 13.25)
    segment = capture_segment(
        workspace, name="Opening", directory=tmp_path / "cut", time_range=whole
    )
    assert "noise" not in {clip.lane for clip in segment.clips}

    for track in workspace.project.tracks:
        track.muted = True
    with pytest.raises(CodedValueError, match="aren't muted") as error:
        capture_segment(workspace, name="Quiet", directory=tmp_path / "cut2", time_range=whole)
    assert error.value.code == "segment_selection_empty"


def _voice_over_music(workspace: ProjectWorkspace) -> EpisodeProject:
    """A voice at -2 dB from 10 s, over music at -20 dB from 9 s that dips under it."""
    project = workspace.project
    music = project.tracks[0]
    music.gain_db, music.fader_db = -14.0, -6.0
    voice = Track(id="voice", label="Voice", role=TrackRole.DIALOGUE, media=music.media)
    voice.gain_db, voice.fader_db = 3.0, -5.0
    project.tracks.append(voice)
    project.clips = [
        Clip(id="m", track_id="host", source_start=0.0, source_end=2.0, timeline_start=9.0),
        Clip(id="v", track_id="voice", source_start=0.0, source_end=1.0, timeline_start=10.0),
    ]
    points = [(9.0, 1.0), (9.9, 1.0), (10.0, 0.5), (11.0, 0.5)]
    dips = [
        AutomationPoint(
            id=f"{MIX_DUCK_GENERATED_PREFIX}{content_hash(time, value)}", time=time, value=value
        )
        for time, value in points
    ]
    project.automation_envelopes.append(AutomationEnvelope(track_id="host", points=dips))
    return project


def test_a_voice_over_music_keeps_the_levels_of_the_episode(
    workspace: ProjectWorkspace, tmp_path: Path
) -> None:
    _voice_over_music(workspace)
    out = tmp_path / "cut"
    segment = capture_segment(workspace, name="Intro", directory=out, time_range=(9.0, 11.0))

    assert (segment.role, segment.fader_db) == (TrackRole.DIALOGUE, -2.0)
    music, voice = (out / clip.audio for clip in segment.clips)
    # 18 dB below the voice, as in the episode, and half of that where the mix dips it.
    raw = _rms(voice, 0.2, 0.8)
    assert _rms(music, 0.2, 0.8) == pytest.approx(raw * 10 ** (-18 / 20), rel=0.03)
    assert _rms(music, 1.2, 1.8) == pytest.approx(raw * 10 ** (-18 / 20) / 2, rel=0.03)


def test_music_saved_without_the_voice_leaves_the_dips_for_it_out(
    workspace: ProjectWorkspace, tmp_path: Path
) -> None:
    _voice_over_music(workspace)
    out = tmp_path / "cut"
    segment = capture_segment(workspace, name="Bed", directory=out, clip_ids=["m"])

    assert (segment.role, segment.fader_db) == (TrackRole.MUSIC, -20.0)
    bed = out / segment.clips[0].audio
    assert _rms(bed, 1.2, 1.8) == pytest.approx(_rms(bed, 0.2, 0.8), rel=0.03)


def test_a_crossfade_inside_a_segment_blends_as_in_the_episode(
    workspace: ProjectWorkspace, tmp_path: Path
) -> None:
    project = workspace.project
    media = project.tracks[0].media
    assert media is not None
    media.duration_sec = _duration(workspace.path.parent / media.path)
    blend = {"join_in_mode": ClipJoinMode.CROSSFADE, "fade_in_ms": 200}
    a = Clip(id="a", track_id="host", source_start=0.0, source_end=0.8, timeline_start=0.0)
    b = Clip(id="b", track_id="host", source_start=1.0, source_end=1.8, timeline_start=0.8)
    c = Clip(id="c", track_id="host", source_start=0.0, source_end=0.5, timeline_start=1.6)
    project.clips = [
        a.model_copy(update={"fade_out_ms": 200, "fade_in_ms": 30}),
        b.model_copy(update=blend),
        c,
    ]
    out = tmp_path / "cut"
    segment = capture_segment(workspace, name="Blend", directory=out, time_range=(0.0, 2.1))

    assert [(k.offset_sec, k.duration_sec) for k in segment.clips] == [(0.0, 1.6), (1.6, 0.5)]
    first = segment.clips[0]
    assert (first.fade_in_ms, first.fade_out_ms, first.join_in_mode) == (30, 0, ClipJoinMode.FADE)
    path = out / first.audio
    assert _duration(path) == pytest.approx(1.6, abs=0.001)
    assert _rms(path, 0.79, 0.81) > 0.6 * _rms(path, 0.2, 0.6)


def test_a_curved_fade_is_saved_in_the_audio(workspace: ProjectWorkspace, tmp_path: Path) -> None:
    clip = workspace.project.clips[0]
    workspace.project.clips[0] = clip.model_copy(
        update={"fade_out_ms": 400, "fade_out_curve": FadeCurve.EQUAL_POWER}
    )
    out = tmp_path / "cut"
    segment = capture_segment(workspace, name="Curve", directory=out, clip_ids=["c1"])
    saved = segment.clips[0]
    assert (saved.fade_in_ms, saved.fade_out_ms) == (20, 0)
    path = out / saved.audio
    assert _rms(path, 0.98, 1.0) < 0.2 * _rms(path, 0.2, 0.5)


@pytest.mark.parametrize("by_range", [False, True], ids=["clips", "range"])
def test_a_fade_left_at_a_cut_is_not_saved(
    workspace: ProjectWorkspace, tmp_path: Path, by_range: bool
) -> None:
    def saved(name: str, ids: list[str], until: float) -> list[Path]:
        chosen: dict[str, Any] = {"time_range": (0.0, until)} if by_range else {"clip_ids": ids}
        out = tmp_path / name
        segment = capture_segment(workspace, name=name, directory=out, **chosen)
        return [out / clip.audio for clip in segment.clips]

    fades = {"fade_out_ms": 300, "fade_out_curve": FadeCurve.S}
    start = {"fade_in_ms": 300, "fade_in_curve": FadeCurve.S, "join_in_mode": ClipJoinMode.CUT}
    a = Clip(id="a", track_id="host", source_start=0.0, source_end=0.8, timeline_start=0.0)
    b = Clip(id="b", track_id="host", source_start=1.0, source_end=1.8, timeline_start=0.8)
    a, b = a.model_copy(update=fades), b.model_copy(update=start)
    workspace.project.clips = [a, b]
    left, right = saved("Cut", ["a", "b"], 1.6)
    assert _rms(left, 0.7, 0.8) > 0.7 * _rms(left, 0.2, 0.5)
    assert _rms(right, 0.0, 0.1) > 0.7 * _rms(right, 0.3, 0.6)

    # Beside a short gap the episode plays both fades.
    workspace.project.clips = [a, b.model_copy(update={"timeline_start": 0.82})]
    left, right = saved("Gap", ["a", "b"], 1.62)
    assert _rms(left, 0.75, 0.8) < 0.2 * _rms(left, 0.2, 0.45)
    assert _rms(right, 0.0, 0.05) < 0.2 * _rms(right, 0.35, 0.6)

    # The first clip of a lane has no join, so its fade plays too.
    workspace.project.clips = [b.model_copy(update={"timeline_start": 0.0})]
    [alone] = saved("Lead", ["b"], 0.8)
    assert _rms(alone, 0.0, 0.05) < 0.2 * _rms(alone, 0.35, 0.6)


def test_overlapping_clips_that_crossfade_are_saved_as_one(
    workspace: ProjectWorkspace, tmp_path: Path
) -> None:
    project = workspace.project
    media = project.tracks[0].media
    assert media is not None
    media.duration_sec = _duration(workspace.path.parent / media.path)
    a = Clip(id="a", track_id="host", source_start=0.0, source_end=0.8, timeline_start=0.0)
    b = Clip(id="b", track_id="host", source_start=1.0, source_end=1.8, timeline_start=0.7)
    blend = {"join_in_mode": ClipJoinMode.CROSSFADE, "fade_in_ms": 300}
    project.clips = [a.model_copy(update={"fade_out_ms": 300}), b.model_copy(update=blend)]
    out = tmp_path / "cut"
    segment = capture_segment(workspace, name="Over", directory=out, clip_ids=["a", "b"])
    [saved] = segment.clips
    assert saved.duration_sec == pytest.approx(1.5)
    path = out / saved.audio
    assert _duration(path) == pytest.approx(1.5, abs=0.001)
    assert _rms(path, 0.74, 0.76) > 0.6 * _rms(path, 0.2, 0.5)


def test_a_gated_voice_is_saved_with_the_room_tone_in_its_holes(
    workspace: ProjectWorkspace, tmp_path: Path
) -> None:
    project = workspace.project
    host = project.tracks[0]
    assert host.media is not None
    tone = workspace.path.parent / host.media.path
    gated = tone.with_name("gated.wav")
    write_wav(gated, _duration(tone))
    host.media = MediaAsset(path="raw/gated.wav", duration_sec=_duration(tone))
    size = gated.stat()
    host.gate_fill = GateFill(
        source=GateFillSource.ROOM_TONE_BED,
        path=str(tone.relative_to(workspace.path.parent)),
        media_size=size.st_size,
        media_mtime_ns=size.st_mtime_ns,
        holes=1,
        filled_sec=1.0,
        level_db=-20.0,
        fade_ms=10.0,
    )
    out = tmp_path / "cut"
    segment = capture_segment(workspace, name="Read", directory=out, clip_ids=["c1"])
    assert _rms(out / segment.clips[0].audio, 0.2, 0.8) == pytest.approx(
        _rms(tone, 0.2, 0.8), rel=0.05
    )
