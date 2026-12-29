"""A timed clip's step hole at a crossfade seam keeps the lane on the clock (#4899).

A borrowed body that follows a hole row must blend into the clip before the hole
(with or without a room-tone fill), so the lane is as long as the timeline and
every sample outside the blend window equals the cut-join render of the same layout.
"""

from __future__ import annotations

import hashlib
import json
import wave
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import play_audit, room_tone, room_tone_floor, room_tone_pool
from podcast_mcp.engines.clips_ops import MuteIndex
from podcast_mcp.engines.timeline_render import render_track_from_timeline, render_track_segment
from podcast_mcp.models import Clip, ClipJoinMode, EpisodeProject, MediaAsset, Track, TrackRole
from podcast_mcp.models.clip_timing import ClipTiming, TimingStep
from podcast_mcp.util.coded_error import CodedValueError

RATE = 48_000
SOURCE_SEC = 16
POOL = (13.0, 15.0)  # quiet source region used as room tone
_XF = ClipJoinMode.CROSSFADE
_STEP = ((5.5, 0.03),)
_SEAM = (10.47, 10.53)


@contextmanager
def _patched_pool(value: object) -> Iterator[None]:
    with (
        patch.object(room_tone, "read_room_tone_pool", return_value=value),
        patch.object(room_tone_pool, "read_room_tone_pool", return_value=value),
    ):
        yield


def _write_source(path: Path, rate: int) -> None:
    rng = np.random.default_rng(11)
    signal = 0.3 * rng.uniform(-1, 1, SOURCE_SEC * rate)
    signal[int(POOL[0] * rate) :] *= 0.05
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes((signal * 32767).astype("<i2").tobytes())


def _a(*steps: tuple[float, float]) -> Clip:
    timing = (
        ClipTiming(steps=[TimingStep(at=at, delta_sec=d) for at, d in steps]) if steps else None
    )
    return Clip(
        id="a",
        track_id="host",
        source_start=0.0,
        source_end=6.0,
        timeline_start=5.0,
        fade_out_ms=100,
        timing=timing,
    )


def _b(
    start: float = 10.5,
    *,
    src: tuple[float, float] = (6.0, 8.0),
    join: ClipJoinMode = _XF,
) -> Clip:
    return Clip(
        id="b",
        track_id="host",
        source_start=src[0],
        source_end=src[1],
        timeline_start=start,
        fade_in_ms=100,
        join_in_mode=join,
    )


def _x(start: float, join: ClipJoinMode = ClipJoinMode.CUT) -> Clip:
    return Clip(
        id="x",
        track_id="host",
        source_start=8.0,
        source_end=9.0,
        timeline_start=start,
        fade_in_ms=0 if join == ClipJoinMode.CUT else 100,
        join_in_mode=join,
    )


def _project(tmp_path: Path, clips: list[Clip], rate: int = RATE) -> EpisodeProject:
    _write_source(tmp_path / "raw" / "host.wav", rate)
    project = EpisodeProject.create("seam", str(tmp_path))
    project.timeline.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=float(SOURCE_SEC)),
        )
    )
    project.timeline.clips = clips
    return project


@contextmanager
def _room(pool: bool) -> Iterator[None]:
    value = (room_tone_floor.Sample(POOL[0], POOL[1], -40.0, None),) if pool else None
    with _patched_pool(value):
        yield


def _read(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as audio:
        return np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")


def _render(
    tmp_path: Path, clips: list[Clip], *, rate: int = RATE, pool: bool = False, name: str = "r"
) -> tuple[np.ndarray, EpisodeProject]:
    project = _project(tmp_path / name, clips, rate)
    out = tmp_path / name / "lane.wav"
    with _room(pool):
        render_track_from_timeline(project, project.tracks[0], out, {})
    return _read(out), project


def _clock(clips: list[Clip]) -> float:
    return max(c.timeline_end for c in clips)


def _cut(clips: list[Clip]) -> list[Clip]:
    return [
        c.model_copy(update={"join_in_mode": ClipJoinMode.CUT}) if c.join_in_mode == _XF else c
        for c in clips
    ]


def _assert_on_clock_and_matches_cut(
    tmp_path: Path,
    clips: list[Clip],
    window: tuple[float, float] = _SEAM,
    *,
    rate: int = RATE,
    pool: bool = False,
) -> None:
    """Lane length is the clock; outside the blend window it equals the cut-join render."""
    lane, _ = _render(tmp_path, clips, rate=rate, pool=pool, name="xf")
    ref, _ = _render(tmp_path, _cut(clips), rate=rate, pool=pool, name="cut")
    assert ref.shape[0] == round(_clock(clips) * rate)
    assert lane.shape[0] == ref.shape[0]
    first, last = round(window[0] * rate), round(window[1] * rate)
    outside = np.ones(lane.shape, dtype=bool)
    outside[first:last] = False
    assert np.array_equal(lane[outside], ref[outside])
    assert lane[first:last].any()


# (1) the reproduction


@pytest.mark.parametrize("rate", [48_000, 44_100])
def test_hole_then_crossfade_keeps_the_lane_on_the_clock(tmp_path: Path, rate: int) -> None:
    _assert_on_clock_and_matches_cut(tmp_path, [_a(*_STEP), _b()], rate=rate)


# (2) a room-tone fill in the hole


@pytest.mark.parametrize("rate", [48_000, 44_100])
def test_hole_with_room_tone_then_crossfade_keeps_the_lane_on_the_clock(
    tmp_path: Path, rate: int
) -> None:
    _assert_on_clock_and_matches_cut(tmp_path, [_a(*_STEP), _b()], rate=rate, pool=True)


# (3) overlap before the hole, and the overlapped layout


@pytest.mark.parametrize("rate", [48_000, 44_100])
@pytest.mark.parametrize("start", [10.49, 10.4])
def test_overlapped_blend_after_a_hole_keeps_the_lane_on_the_clock(
    tmp_path: Path, rate: int, start: float
) -> None:
    window = (round(start - 0.03, 3), 10.53)
    _assert_on_clock_and_matches_cut(tmp_path, [_a(*_STEP), _b(start)], window, rate=rate)


# (4) other layouts the same rule covers


def test_source_cut_at_the_seam(tmp_path: Path) -> None:
    _assert_on_clock_and_matches_cut(tmp_path, [_a(*_STEP), _b(src=(6.5, 8.5))])


def test_two_holes_in_the_left_clip(tmp_path: Path) -> None:
    _assert_on_clock_and_matches_cut(tmp_path, [_a((5.5, 0.03), (5.8, 0.03)), _b()])


def test_25_ms_hole_chain_with_a_clip_at_the_hole_end(tmp_path: Path) -> None:
    _assert_on_clock_and_matches_cut(tmp_path, [_a((5.5, 0.025)), _b(), _x(10.525)])


def test_chain_after_a_blend_matches_the_cut_render(tmp_path: Path) -> None:
    _assert_on_clock_and_matches_cut(tmp_path, [_a(*_STEP), _b(), _x(12.5)])


def _in_hole_chain() -> list[Clip]:
    return [
        _a((5.5, 0.2)),
        _b(src=(6.0, 6.1)).model_copy(update={"fade_out_ms": 100}),
        Clip(
            id="c",
            track_id="host",
            source_start=8.0,
            source_end=8.09,
            timeline_start=10.6,
            fade_in_ms=100,
            fade_out_ms=0,
            join_in_mode=_XF,
        ),
    ]


@pytest.mark.parametrize("pool", [False, True])
def test_second_blend_inside_the_hole_chains_onto_the_first(tmp_path: Path, pool: bool) -> None:
    clips = _in_hole_chain()
    lane, _ = _render(tmp_path, clips, pool=pool, name="xf")
    ref, _ = _render(tmp_path, _cut(clips), pool=pool, name="cut")
    assert lane.shape == ref.shape
    outside = np.ones(lane.shape, dtype=bool)
    for lo, hi in ((10.475, 10.525), (10.575, 10.625)):
        outside[round(lo * RATE) : round(hi * RATE)] = False
        assert not np.array_equal(
            lane[round(lo * RATE) : round(hi * RATE)], ref[round(lo * RATE) : round(hi * RATE)]
        )
    assert np.array_equal(lane[outside], ref[outside])


# (5) guards: layouts the fix must not touch stay byte-identical to develop


def _pcm_sha(samples: np.ndarray) -> str:
    return hashlib.sha256(samples.tobytes()).hexdigest()


_GUARD_LAYOUTS = {
    "hole_then_cut": lambda: [_a(*_STEP), _b(join=ClipJoinMode.CUT)],
    "hole_then_fade": lambda: [_a(*_STEP), _b(join=ClipJoinMode.FADE)],
    "hole_then_far_crossfade": lambda: [_a(*_STEP), _b(10.8)],
    "hole_then_gap_clip": lambda: [_a(*_STEP), _b(11.2, join=ClipJoinMode.CUT)],
    "hole_with_nothing_after": lambda: [_a(*_STEP)],
    "lane_without_holes": lambda: [_a(), _b()],
    "touching_blends": lambda: [_a(), _b(), _x(12.5, _XF)],
}
# sha256 of the lane PCM rendered on develop 873c2d753 (48 kHz), keyed (layout, room-tone pool).
_PINNED: dict[tuple[str, bool], str] = {
    ("hole_then_cut", False): "88e9d19506cd9569b882025972ef709eb67cea9d77b1b2378092cbcf86ba8ef5",
    ("hole_then_fade", False): "ef22b6f47aed913c250d508629995a7ec9bc917c0156b3b9f8f06b24e2d048b1",
    (
        "hole_then_far_crossfade",
        False,
    ): "1f396a0a1d9b2ecc15ba6089fa221721fdb69a8cb2657c479c21407e7c5559e5",
    (
        "hole_then_gap_clip",
        False,
    ): "490d5f01cb340a4870edd5c8520f7654a1b50e42710930bb5a9f642cac43427b",
    (
        "hole_with_nothing_after",
        False,
    ): "4c7759f4dbe83024a58e1efce35f998160ecda582487a83e03ba00e790f9fbc6",
    (
        "lane_without_holes",
        False,
    ): "9e8e96606cdef3bde444f559e8c4ef0bb11aea28b98d7767375d0a25939e9192",
    ("touching_blends", False): "b8f2213272818fdfee9829aef22942cfef2ceac3bad6f550fff3836817bdc932",
    ("hole_then_cut", True): "736692927b122b3e0bf8e6350f19370079c216af8025c053d45654e88de73b8c",
    ("hole_then_fade", True): "e7ee08773123b8d9a0c2dae32371aee760fb930335ce6be9a246c98c24664548",
    (
        "hole_then_far_crossfade",
        True,
    ): "69223cae03ea4d02c9685bc6997abb5c7cfb240dd822f4d7e9cf33acfc25ed0b",
    (
        "hole_then_gap_clip",
        True,
    ): "73ed86944142d2e2ae7aada7400c0b70c009b763fd5f29d9688658c3b760c8c7",
    (
        "hole_with_nothing_after",
        True,
    ): "0ef263bb79cd024673a3b0d90117eef29bd0719cb74a07f681cf55ee9a008655",
    (
        "lane_without_holes",
        True,
    ): "9e8e96606cdef3bde444f559e8c4ef0bb11aea28b98d7767375d0a25939e9192",
    ("touching_blends", True): "b8f2213272818fdfee9829aef22942cfef2ceac3bad6f550fff3836817bdc932",
}


@pytest.mark.parametrize("pool", [False, True])
@pytest.mark.parametrize("name", list(_GUARD_LAYOUTS))
def test_layouts_without_a_hole_blend_are_byte_identical_to_develop(
    tmp_path: Path, name: str, pool: bool
) -> None:
    lane, _ = _render(tmp_path, _GUARD_LAYOUTS[name](), pool=pool)
    assert _pcm_sha(lane) == _PINNED[(name, pool)]


# (6) a windowed render over the seam equals the stem window


@pytest.mark.parametrize("window", [(10.0, 10.9), (10.3, 12.0), (10.4, 12.5), (10.6, 12.5)])
@pytest.mark.parametrize("pool", [False, True])
def test_windowed_render_over_the_seam_equals_the_stem_window(
    tmp_path: Path, window: tuple[float, float], pool: bool
) -> None:
    clips = [_a(*_STEP), _b()]
    lane, project = _render(tmp_path, clips, pool=pool, name="stem")
    assert lane.shape[0] == round(_clock(clips) * RATE)
    segment = _segment(tmp_path, project, window, pool, "segment")
    first, last = round(window[0] * RATE), round(window[1] * RATE)
    assert segment.shape == lane[first:last].shape
    assert np.abs(segment.astype(int) - lane[first:last].astype(int)).max() <= 1
    # Outside the blend window the segment is also the cut-join segment.
    cut_project = _project(tmp_path / "cut", _cut(clips))
    reference = _segment(tmp_path, cut_project, window, pool, "cut_segment")
    outside = np.ones(segment.shape, dtype=bool)
    outside[max(0, round(_SEAM[0] * RATE) - first) : max(0, round(_SEAM[1] * RATE) - first)] = False
    assert np.abs(segment.astype(int) - reference.astype(int))[outside].max() <= 1


def _segment(
    tmp_path: Path, project: EpisodeProject, window: tuple[float, float], pool: bool, name: str
) -> np.ndarray:
    out = tmp_path / f"{name}.wav"
    with _room(pool):
        render_track_segment(project, "host", window[0], window[1], out, {})
    return _read(out)


# (7) render hash


def _hash_payload(project: EpisodeProject) -> dict:
    seen: list[str] = []
    real = play_audit.short_digest

    def capture(text: str, length: int = 16) -> str:
        seen.append(text)
        return real(text, length)

    with patch.object(play_audit, "short_digest", capture):
        play_audit._track_render_hash(project, "host", defaults=load_defaults())
    payload = json.loads(seen[-1])
    for clip in payload["clips"]:
        clip["media"] = "-"  # file path and mtime differ per run
    payload["media"] = "-"
    return payload


def _payload_sha(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def test_hash_marks_a_hole_directly_followed_by_a_borrowing_blend(tmp_path: Path) -> None:
    marked = _hash_payload(_project(tmp_path / "xf", [_a(*_STEP), _b()]))
    fade = _hash_payload(_project(tmp_path / "fade", [_a(*_STEP), _b(join=ClipJoinMode.FADE)]))
    assert [c.get("join_after_hole") for c in marked["clips"]] == [1, None]
    assert all("join_after_hole" not in c for c in fade["clips"])
    assert marked["render_rev"] == fade["render_rev"]


def test_stem_hash_marks_only_timing_holes_with_room_tone(tmp_path: Path) -> None:
    hole = _project(tmp_path / "hole", [_a(*_STEP)])
    untimed = _project(tmp_path / "untimed", [_a()])
    assert "hole_room_tone_clock" not in _hash_payload(hole)
    with patch.object(play_audit, "_hole_room_tone_identity", return_value={"pool": "sample"}):
        assert _hash_payload(hole)["hole_room_tone_clock"] == 1
        assert "hole_room_tone_clock" not in _hash_payload(untimed)


def test_hash_marks_the_overlap_before_the_hole_layout(tmp_path: Path) -> None:
    marked = _hash_payload(_project(tmp_path, [_a(*_STEP), _b(10.49)]))
    assert marked["clips"][0].get("join_after_hole") == 1


_HASH_LAYOUTS = {
    "hole_fade": lambda: [_a(*_STEP), _b(join=ClipJoinMode.FADE)],
    "hole_cut": lambda: [_a(*_STEP), _b(join=ClipJoinMode.CUT)],
    "hole_far_crossfade": lambda: [_a(*_STEP), _b(10.8)],
    "hole_alone": lambda: [_a(*_STEP)],
    "no_hole_blend": lambda: [_a(), _b()],
    "untimed_blends": lambda: [_a(), _b(), _x(12.5, _XF)],
}
# sha256 of the hash payload, with media identities blanked, at render revision 30.
_GOLDEN_HASH: dict[str, str] = {
    "hole_fade": "f1a907db301454d9b28b304f98d7241275262050502f33eb1bcf57a369065779",
    "hole_cut": "9fc5b432e2d7cf7feaae8dc3a9682497c20931fded9c56c6f507f072ecaf52e1",
    "hole_far_crossfade": "86901f4d07f39b48fe9d144d7245f59de4650ce02128dcd1bae341857891e64b",
    "hole_alone": "45868f5e2213c0ff19e9fba5fb0fe47ce1b79d7b62043beebc42623ec0d9b3e4",
    "no_hole_blend": "23651f7941c844dbab88dd41eacdc39616d7d542ec107aa6f7a8e62e43be070f",
    "untimed_blends": "79c642264ed2887e96c0bc1e26b7e7e5fb87ab6e75a4269f8b9957740114cd88",
}


@pytest.mark.parametrize("name", list(_HASH_LAYOUTS))
def test_hash_of_a_lane_without_that_layout_is_unchanged(
    tmp_path: Path, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A later revision renders every lane again, whatever its layout.
    monkeypatch.setattr(play_audit, "RENDER_SEMANTICS_REV", 30)
    payload = _hash_payload(_project(tmp_path, _HASH_LAYOUTS[name]()))
    assert all("join_after_hole" not in c for c in payload["clips"])
    assert _payload_sha(payload) == _GOLDEN_HASH[name]


def test_hash_of_a_clip_with_too_many_timing_steps_is_still_returned(tmp_path: Path) -> None:
    steps = [(0.1 + 0.02 * i, 0.001) for i in range(201)]
    project = _project(tmp_path, [_a(*steps)])
    with pytest.raises(CodedValueError):
        render_track_from_timeline(project, project.tracks[0], tmp_path / "lane.wav", {})
    payload = _hash_payload(project)
    assert len(payload["clips"]) == 1
    assert "join_after_hole" not in payload["clips"][0]


def test_hole_blend_flag_follows_the_configured_micro_fade(tmp_path: Path) -> None:
    clips = [_a(*_STEP), _b()]
    defaults = load_defaults()
    project = _project(tmp_path, clips)
    flagged = play_audit._clips_with_hole_blend(project, clips, MuteIndex(project), defaults)
    assert flagged == {"a"}
    off = {**defaults, "inaudible_cuts": {**defaults.get("inaudible_cuts", {}), "micro_fade_ms": 0}}
    assert play_audit._clips_with_hole_blend(project, clips, MuteIndex(project), off) == set()
