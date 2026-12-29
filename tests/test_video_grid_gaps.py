"""A grid closes up while one of its cameras has no picture, in every place alike (#6038)."""

from __future__ import annotations

import hashlib
import random
import subprocess
import wave
from collections.abc import Callable
from fractions import Fraction
from itertools import pairwise
from pathlib import Path

import pytest

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe, probe_video_encoder_tier
from podcast_mcp.engines.video_export_presets import FrameRate
from podcast_mcp.engines.video_handoff import HandoffMediaAsset, render_fcpxml, render_otio
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    Clip,
    EpisodeProject,
    FrameBox,
    MediaStorage,
    Shot,
    SourceRecording,
    Track,
    VideoStreamInfo,
    save_project,
)
from podcast_mcp.models.timeline import MediaAsset
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import _video_render_sources, _video_shown_camera
from podcast_mcp.services.media import video_render as svc
from podcast_mcp.services.media._video_export_handoff import _clamp_source_start, build_handoff_spec
from podcast_mcp.services.media._video_export_notes import black_parts
from podcast_mcp.services.media._video_render_sources import (
    ResolvedSlice,
    chunk_sync_cache_key,
    resolve_camera_sources,
    resolve_chunk_shot_slices,
    resolve_social_shot_slices,
)
from podcast_mcp.services.media._video_shown_camera import find_camera_files
from podcast_mcp.services.media.camera_timeline import (
    camera_timelines,
    picture_rows,
    stand_in_rows,
)
from podcast_mcp.services.media.review_picture_plan import plan_review_picture
from podcast_mcp.services.media.video_export import (
    plan_project_social_clip,
    plan_project_video_export,
)
from podcast_mcp.services.media.video_program import apply_pin_shot, apply_set_shot_angle
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedValueError

_PROBE = VideoEncoderProbe("hw", "h264_videotoolbox", "ok", ("h264_videotoolbox",), (), "a" * 64)
_LENGTH = 6.0
_RED, _GREEN, _BLUE, _YELLOW = "red", "lime", "blue", "yellow"
_RGB = {_RED: (255, 0, 0), _GREEN: (0, 255, 0), _BLUE: (0, 0, 255), _YELLOW: (255, 255, 0)}

# By camera, its files: from when to when in the show, and their color.
Files = dict[str, list[tuple[float, float, str]]]
#: "b" is away for 0.3 s, then "c" for two seconds, and in the second of them "a" too.
_FILES: Files = {
    "a": [(0.0, 3.0, _RED), (4.0, _LENGTH, _RED)],
    "b": [(0.0, 1.0, _GREEN), (1.3, _LENGTH, _YELLOW)],
    "c": [(0.0, 2.0, _BLUE), (4.0, _LENGTH, _BLUE)],
    "d": [(0.0, _LENGTH, _BLUE)],
}
_WHOLE: Files = {**_FILES, "a": [(0.0, _LENGTH, _RED)], "c": [(0.0, _LENGTH, _BLUE)]}
_GRID = Shot(id="s1", start=0.0, end=_LENGTH, cam="a", also=["b", "c"])


def _write_color(ffmpeg: str, path: Path, color: str, seconds: float) -> None:
    canvas = f"color=c={color}:s=320x180:r=30:d={seconds}"
    argv = [ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", canvas, "-c:v", "mpeg4"]
    subprocess.run([*argv, "-g", "300", "-pix_fmt", "yuv420p", str(path)], check=True, timeout=60)


def _episode(
    root: Path, files: Files, shots: list[Shot], ffmpeg: str | None = None
) -> ProjectWorkspace:
    (root / "raw").mkdir(parents=True)
    with wave.open(str(root / "raw" / "lead.wav"), "wb") as lead_file:
        lead_file.setparams((1, 2, 48000, 0, "NONE", ""))
        lead_file.writeframes(b"\x00\x08\x00\xf8" * round(24000 * _LENGTH))
    project = EpisodeProject.create("Grid", str(root))
    project.sources = [SourceRecording(id="lead", path="raw/lead.wav", duration_sec=_LENGTH)]
    for cam_id, parts in files.items():
        camera = Camera(id=cam_id, label=cam_id, follows_track_id="host", media=[])
        for n, (start, end, color) in enumerate(parts):
            name = f"{cam_id}{n}"
            path = root / "raw" / f"{name}.mp4"
            if ffmpeg is None:
                path.write_bytes(b"camera")
            else:
                _write_color(ffmpeg, path, color, end - start)
            video = VideoStreamInfo(
                codec="mpeg4",
                width=320,
                height=180,
                fps_num=30,
                fps_den=1,
                duration_sec=end - start,
            )
            project.sources.append(
                SourceRecording(
                    id=name,
                    path=f"raw/{name}.mp4",
                    duration_sec=end - start,
                    video=video,
                    storage=MediaStorage(
                        mode="copy", quick_fp=hashlib.sha256(name.encode()).hexdigest()[:16]
                    ),
                )
            )
            sync = CameraSync(
                id=f"sync-{name}",
                lead_source_id="lead",
                offset_sec=-start,
                method="manual",
                confidence=9.0,
            )
            camera.media.append(CameraMedia(id=f"m-{name}", source_id=name, sync=[sync]))
        project.timeline.cameras.append(camera)
    lead = MediaAsset(path="raw/lead.wav", duration_sec=_LENGTH)
    project.timeline.tracks = [Track(id="host", label="Host", media=lead)]
    project.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_id="lead",
            source_start=0.0,
            source_end=_LENGTH,
            timeline_start=0.0,
        )
    ]
    project.timeline.duration_sec = _LENGTH
    project.timeline.program.shots = shots
    return ProjectWorkspace.open(save_project(project))


def _slices(ws: ProjectWorkspace) -> tuple[ResolvedSlice, ...]:
    return _piece(ws)[1]


def _piece(ws: ProjectWorkspace) -> tuple[str, tuple[ResolvedSlice, ...]]:
    """The key and the slices of the only piece the show is rendered in."""
    plan = plan_project_video_export(ws, preset_id="youtube_1080p", probe=_PROBE)
    (spec,), (entry,) = plan.chunks, plan.render_plan.entries
    sources = resolve_camera_sources(ws, ws.path.parent.resolve())
    timeline = SessionTimeline(ws.project, frozen=True)
    slices = resolve_chunk_shot_slices(ws.project, sources, timeline, spec, entry)
    return chunk_sync_cache_key(entry.chunk_hash, slices), slices


def _files_of(piece: ResolvedSlice) -> str:
    return " ".join([tile.source_id for tile in piece.tiles] or [piece.source_id])


def _shown(slices: tuple[ResolvedSlice, ...]) -> list[tuple[float, str, str]]:
    return [
        (
            round(piece.chunk.start_sec, 3),
            _files_of(piece),
            " ".join([tile.source_mode for tile in piece.tiles] or [piece.source_mode]),
        )
        for piece in slices
    ]


def test_an_export_and_a_clip_close_the_grid_up(tmp_path: Path) -> None:
    ws = _episode(tmp_path / "ep", _FILES, [_GRID])
    assert _shown(_slices(ws)) == [
        (0.0, "a0 b0 c0", "play play play"),
        (1.0, "a0 b0 c0", "play hold play"),
        (1.3, "a0 b1 c0", "play play play"),
        (2.0, "a0 b1", "play play"),
        (3.0, "b1", "play"),
        (4.0, "a1 b1 c1", "play play play"),
    ]
    clip = plan_project_social_clip(ws, clip_id="c", start_sec=2.5, end_sec=4.5, probe=_PROBE)
    sources = resolve_camera_sources(ws, ws.path.parent.resolve())
    timeline = SessionTimeline(ws.project, frozen=True)
    slices = resolve_social_shot_slices(ws.project, sources, timeline, clip, FrameRate(30, 1))
    assert [(at, files) for at, files, _ in _shown(slices)] == [
        (2.5, "a0 b1"),
        (3.0, "b1"),
        (4.0, "a1 b1 c1"),
    ]


def test_the_preview_and_the_review_link_show_what_the_export_shows(tmp_path: Path) -> None:
    ws = _episode(tmp_path / "ep", _FILES, [_GRID])
    rows = [(round(lo, 3), lead, also) for lo, _, lead, also in picture_rows(ws.project)]
    assert rows == [
        (0.0, "a", ("b", "c")),
        (2.0, "a", ("b",)),
        (3.0, "b", ()),
        (4.0, "a", ("b", "c")),
    ]
    frames = plan_review_picture(ws.project).frames
    assert frames is not None
    review = [(round(f.start, 3), *(tile.camera_id for tile in f.tiles)) for f in frames]
    assert review == [(lo, lead, *also) for lo, lead, also in rows]


def _live(project: EpisodeProject) -> Callable[[list[str], float], tuple[str, ...]]:
    """What a live switch to some cameras shows, as the window works it out (shownPicture.ts).

    It has the cameras of the switch, where each has a picture, and the stand-ins.
    """
    spans = {row.camera_id: row.spans for row in camera_timelines(project)}
    stand_ins = stand_in_rows(project)

    def shown(picked: list[str], at: float) -> tuple[str, ...]:
        there = tuple(c for c in picked if any(lo <= at < hi for lo, hi, *_ in spans[c]))
        return there or tuple(c for lo, hi, c in stand_ins if lo <= at < hi and c is not None)

    return shown


@pytest.mark.parametrize("auto", [False, True])
@pytest.mark.parametrize("seed", range(12))
def test_what_a_live_switch_shows_is_what_its_shot_shows_once_it_is_saved(
    tmp_path: Path, seed: int, auto: bool
) -> None:
    """Also where some of its cameras, or all of them, have no picture, and over other shots."""
    rng = random.Random(seed)
    files: Files = {}
    for camera in "abcd":
        at, files[camera] = rng.choice([0.0, rng.uniform(0.0, 2.0)]), []
        while at < 5.0:
            end = min(_LENGTH, at + rng.uniform(0.5, 4.0))
            files[camera].append((round(at, 3), round(end, 3), _RED))
            at = end + rng.choice([rng.uniform(0.1, 0.4), rng.uniform(0.6, 2.5)])
    cuts = [0.0, *sorted(rng.uniform(0.5, 5.5) for _ in range(3)), _LENGTH]
    shots = [
        Shot(id=f"s{n}", start=start, end=end, cam=rng.choice("abcd"))
        for n, (start, end) in enumerate(pairwise(cuts))
    ]
    saved = 0
    for take in range(6):
        ws = _episode(tmp_path / str(take), files, [shot.model_copy() for shot in shots])
        project = ws.project
        project.timeline.program.director.enabled = auto
        project.timeline.cameras[rng.randrange(4)].wide = rng.random() < 0.5
        live = _live(project)
        picked = rng.sample("abcd", rng.randint(1, 3))
        start = rng.uniform(0.0, 4.5)
        end = rng.uniform(start + 0.5, _LENGTH)
        if not any(lo < end and hi > start for c in picked for lo, hi, _ in files[c]):
            continue
        apply_pin_shot(project, picked[0], start, end, picked[1:])
        saved += 1
        for lo, hi, lead, beside in picture_rows(project):
            if (inside := min(hi, end) - max(lo, start)) > 1e-3:
                at = max(lo, start) + inside / 2
                assert live(picked, at) == ((lead, *beside) if lead else ()), (picked, at)
        for piece in _slices(ProjectWorkspace.open(save_project(project))):
            at = (piece.chunk.start_sec + piece.chunk.end_sec) / 2
            if start < at < end and piece.source_mode != "black":
                exported = tuple(name[0] for name in _files_of(piece).split())
                assert exported == live(picked, at), (picked, at)
    assert saved


def test_a_show_whose_cameras_are_never_away_needs_no_stand_in(tmp_path: Path) -> None:
    whole = {cam: [(0.0, _LENGTH, _RED)] for cam in "ab"}
    ws = _episode(tmp_path / "ep", whole, [Shot(id="s1", start=0.0, end=_LENGTH, cam="a")])
    assert stand_in_rows(ws.project) == ()


def test_a_shot_of_one_camera_closes_a_short_gap_between_its_files(tmp_path: Path) -> None:
    ws = _episode(tmp_path / "ep", _FILES, [Shot(id="s1", start=0.0, end=_LENGTH, cam="b")])
    assert _shown(_slices(ws)) == [(0.0, "b0", "play"), (1.0, "b0", "hold"), (1.3, "b1", "play")]
    assert [lead for _, _, lead, _ in picture_rows(ws.project)] == ["b"]


def _handed(ws: ProjectWorkspace) -> list[list[tuple[str, float, float, float]]]:
    """By track, each clip: its file, its start and length in the show, and its start in the file."""
    spec = build_handoff_spec(ws.project, ws.path.parent.resolve(), None)
    assert render_otio(spec) and render_fcpxml(spec)
    return [
        [
            (
                clip.asset_id,
                round(clip.timeline_start_sec, 3),
                round(clip.duration_sec, 3),
                round(clip.source_start_sec, 3),
            )
            for clip in clips
        ]
        for clips in (spec.video_clips, *(track.clips for track in spec.extra_video_tracks))
    ]


def test_a_hand_off_plays_no_picture_twice_where_the_export_holds_one(tmp_path: Path) -> None:
    alone = _episode(tmp_path / "b", _FILES, [Shot(id="s1", start=0.0, end=_LENGTH, cam="b")])
    assert _handed(alone) == [[("b0", 0.0, 1.0, 0.0), ("b1", 1.3, 4.7, 0.0)]]
    pair = _episode(
        tmp_path / "db", _FILES, [Shot(id="s1", start=0.0, end=_LENGTH, cam="d", also=["b"])]
    )
    assert _handed(pair)[1] == [("b0", 0.0, 1.0, 0.0), ("b1", 1.3, 4.7, 0.0)]


@pytest.mark.parametrize(
    ("next_at", "next_from", "over_the_hole"),
    [
        pytest.param(3.4, 3.42, [("a0", 3.0, 0.4, 3.0)], id="the file rolls on"),
        pytest.param(3.033, 4.0, [("a0", 3.0, 0.033, 3.0)], id="a frame"),
        pytest.param(3.5, 3.0, [], id="silence was put in"),
        pytest.param(3.4, 4.0, [], id="something was cut"),
    ],
)
def test_a_hand_off_plays_on_over_a_held_frame_only_where_nothing_repeats(
    tmp_path: Path,
    next_at: float,
    next_from: float,
    over_the_hole: list[tuple[str, float, float, float]],
) -> None:
    ws = _episode(
        tmp_path / "ep", {"a": [(0.0, _LENGTH, _RED)]}, [Shot(id="s1", start=0.0, end=5.0, cam="a")]
    )
    (clip,) = ws.project.timeline.clips
    clip.source_end = 3.0
    later = {"id": "c2", "timeline_start": next_at, "source_start": next_from}
    ws.project.timeline.clips.append(clip.model_copy(update={**later, "source_end": _LENGTH}))
    clips = [clip for clip in _handed(ws)[0] if clip[1] < 5.0]
    after = ("a0", next_at, pytest.approx(5.0 - next_at), next_from)
    assert clips == [("a0", 0.0, 3.0, 0.0), *over_the_hole, after]


def test_a_shot_that_begins_in_a_held_frame_goes_on_where_the_file_is_by_then(
    tmp_path: Path,
) -> None:
    shots = [Shot(id="s1", start=0.0, end=3.2, cam="a"), Shot(id="s2", start=3.2, end=5.0, cam="a")]
    ws = _episode(tmp_path / "ep", {"a": [(0.0, _LENGTH, _RED)]}, shots)
    (clip,) = ws.project.timeline.clips
    clip.source_end = 3.0
    later = {"id": "c2", "timeline_start": 3.4, "source_start": 3.42, "source_end": _LENGTH}
    ws.project.timeline.clips.append(clip.model_copy(update=later))
    held = [clip for clip in _handed(ws)[0] if 3.0 <= clip[1] < 3.4]
    assert held == [("a0", 3.0, 0.2, 3.0), ("a0", 3.2, 0.2, 3.2)]


def test_a_whole_file_at_another_rate_starts_at_its_start() -> None:
    rate = Fraction(24000, 1001)
    asset = HandoffMediaAsset("a", "a", "a.mp4", 1050.415, Fraction(60), 64, 36, True, False, 0, 0)
    assert _clamp_source_start(0.0, asset, round(1050.415 * float(rate)), rate)[0] == 0.0


@pytest.mark.parametrize("order", ["ad", "da"])
def test_a_hand_off_has_the_unsynced_camera_of_a_grid_wherever_it_stands(
    tmp_path: Path, order: str
) -> None:
    files: Files = {"a": [(0.0, _LENGTH, _RED)], "d": [(0.0, _LENGTH, _BLUE)]}
    shot = Shot(id="s1", start=0.0, end=_LENGTH, cam=order[0], also=[order[1]])
    ws = _episode(tmp_path / "ep", files, [shot])
    ws.project.timeline.cameras[1].media[0].sync.clear()
    assert _handed(ws) == [[("a0", 0.0, _LENGTH, 0.0)], [("d0", 0.0, _LENGTH, 0.0)]]
    # A shot of that camera alone shows the other one, as the export does.
    shot.also = []
    ws.project.timeline.program.shots = [shot]
    assert _handed(ws) == [[("a0", 0.0, _LENGTH, 0.0)]]


def test_cameras_can_be_chosen_wherever_one_of_them_has_a_picture(tmp_path: Path) -> None:
    files: Files = {
        "a": [(0.0, 3.0, _RED), (5.0, _LENGTH, _RED)],
        "c": [(0.0, 2.0, _BLUE), (4.0, _LENGTH, _BLUE)],
        "d": [(0.0, _LENGTH, _BLUE)],
        "e": [(5.0, _LENGTH, _GREEN)],
    }
    ws = _episode(tmp_path / "ep", files, [Shot(id="s1", start=0.0, end=_LENGTH, cam="d")])
    project = ws.project

    def refused(cam: str, also: list[str], start: float, end: float) -> str:
        with pytest.raises(CodedValueError) as pin:
            apply_pin_shot(project, cam, start, end, also)
        assert pin.value.code == "camera_has_no_media_here"
        return str(pin.value)

    assert "e has no media from 0s to 4s." in refused("e", [], 0.0, 4.0)
    assert "a and c have no media from 3s to 4s." in refused("a", ["c"], 3.0, 4.0)

    assert apply_set_shot_angle(project, "s1", "c", []).changed
    assert [row[2] for row in picture_rows(project)] == ["c", "a", "d", "c"]
    # A camera that is away for all of it stays in the grid, and shows once it has a picture.
    assert apply_pin_shot(project, "e", 1.0, 4.0, ["a", "c"]).changed
    assert [(shot.start, shot.cam, shot.also) for shot in project.timeline.program.shots] == [
        (0.0, "c", []),
        (1.0, "e", ["a", "c"]),
        (4.0, "c", []),
    ]
    rows = [(start, lead, also) for start, _, lead, also in picture_rows(project)]
    assert rows == [
        (0.0, "c", ()),
        (1.0, "a", ("c",)),
        (2.0, "a", ()),
        (3.0, "d", ()),
        (4.0, "c", ()),
    ]
    camera = next(camera for camera in project.timeline.cameras if camera.id == "e")
    camera.media[0].sync[0].offset_sec = -1.5
    assert (1.5, "e", ("a", "c")) in [
        (at, lead, also) for at, _, lead, also in picture_rows(project)
    ]


def test_planning_looks_at_the_shots_once_for_each_piece(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _episode(tmp_path / "ep", _WHOLE, [_GRID])
    asked: list[float] = []
    real = _video_shown_camera.active_shot

    def active_shot(project: EpisodeProject, start: float, end: float) -> Shot | None:
        asked.append(start)
        return real(project, start, end)

    for module in (_video_shown_camera, _video_render_sources):
        monkeypatch.setattr(module, "active_shot", active_shot, raising=False)
    (piece, *others) = _slices(ws)
    assert len(piece.tiles) == 3
    assert len(asked) == len(set(asked)) <= len(others) + 2


def test_a_camera_that_takes_over_has_its_own_crop(tmp_path: Path) -> None:
    of_shot = FrameBox(aspect="16:9", cx=0.2, cy=0.5, zoom=4.0)
    of_camera = FrameBox(aspect="16:9", cx=0.5, cy=0.5, zoom=2.0)
    shot = _GRID.model_copy(update={"framing": {"16:9": of_shot}})
    ws = _episode(tmp_path / "ep", _FILES, [shot])
    ws.project.timeline.cameras[1].framing = {"16:9": of_camera}
    slices = _slices(ProjectWorkspace.open(save_project(ws.project)))
    pair, alone = slices[3], slices[4]
    assert (_files_of(pair), _files_of(alone)) == ("a0 b1", "b1")
    # Half of the frame each, so a crop is half as wide as it would be alone.
    assert [(c.width, c.height) for c in (tile.crop for tile in pair.tiles) if c] == [
        (40, 44),
        (80, 90),
    ]
    assert alone.crop is not None
    assert (alone.crop.x, alone.crop.y, alone.crop.width, alone.crop.height) == (80, 44, 160, 90)


def test_the_cached_piece_is_made_again_only_for_another_picture(tmp_path: Path) -> None:
    ws = _episode(tmp_path / "ep", _FILES, [_GRID])
    before = _piece(ws)[0]
    a, _, c, d = ws.project.timeline.cameras
    kept = d.media.copy()
    d.media.clear()
    assert _piece(ws)[0] == before  # nobody saw that camera
    d.media.extend(kept)
    second = c.media.pop()
    assert _piece(ws)[0] != before
    c.media.append(second)
    assert _piece(ws)[0] == before
    a.media[0].sync[0].offset_sec += 0.5
    assert _piece(ws)[0] != before


def test_no_part_is_black_and_only_shown_files_are_needed(tmp_path: Path) -> None:
    ws = _episode(tmp_path / "ep", _FILES, [_GRID])
    root = ws.path.parent.resolve()
    assert black_parts(ws.project, 0.0, _LENGTH) == []
    (root / "raw" / "a0.mp4").unlink()
    assert find_camera_files(ws.project, root, 3.0, 4.0).missing == {}
    assert find_camera_files(ws.project, root, 2.0, 4.0).missing == {"a0": "a"}
    # Without another camera, and with every one of the grid away, it is black and said.
    away: Files = {name: [(0.0, 3.0, _RED), (4.0, _LENGTH, _RED)] for name in "abc"}
    dark = _episode(tmp_path / "dark", away, [_GRID])
    assert black_parts(dark.project, 0.0, _LENGTH) == [(3.0, 4.0)]
    assert _shown(_slices(dark))[1] == (3.0, "a0", "slate")


def test_a_hand_off_moves_the_cameras_up_as_the_grid_closes(tmp_path: Path) -> None:
    ws = _episode(tmp_path / "ep", _FILES, [_GRID])
    spec = build_handoff_spec(ws.project, ws.path.parent.resolve(), None)
    tracks = [spec.video_clips, *(track.clips for track in spec.extra_video_tracks)]
    listed = [
        [(clip.timeline_start_sec, clip.asset_id, clip.layout) for clip in clips]
        for clips in tracks
    ]
    three, two = "grid_3up", "split_2up"
    assert listed == [
        [(0.0, "a0", three), (2.0, "a0", two), (3.0, "b1", "single"), (4.0, "a1", three)],
        [
            (0.0, "b0", three),
            (1.3, "b1", three),
            (2.0, "b1", two),
            (4.0, "b1", three),
        ],
        [(0.0, "c0", three), (4.0, "c1", three)],
    ]
    ids = [clip.clip_id for clips in tracks for clip in clips]
    assert len(ids) == len(set(ids))


def test_a_hand_off_keeps_the_unsynced_camera_of_a_grid_to_line_up(tmp_path: Path) -> None:
    ws = _episode(tmp_path / "ep", _FILES, [_GRID.model_copy(update={"also": ["d"]})])
    ws.project.timeline.cameras[3].media[0].sync.clear()
    spec = build_handoff_spec(ws.project, ws.path.parent.resolve(), None)
    (track,) = spec.extra_video_tracks
    assert {clip.camera_id for clip in track.clips} == {"d"}
    assert all(clip.source_start_sec == clip.timeline_start_sec for clip in track.clips)
    assert sum(clip.duration_sec for clip in track.clips) == pytest.approx(_LENGTH)


@pytest.mark.parametrize("vertical", [False, True])
def test_the_exported_file_has_no_black_tile(tmp_path: Path, vertical: bool) -> None:
    try:
        engine = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary unavailable in this environment")
    if probe_video_encoder_tier(engine).tier == "none":
        pytest.skip("No compatible H.264 encoder available in this environment")
    ws = _episode(tmp_path / "ep", _FILES, [_GRID], engine.ffmpeg)
    out = ws.path.parent / "export" / "grid.mp4"
    preset = "social_vertical" if vertical else "youtube_1080p"
    options = svc.VideoRenderOptions(preset_id=preset, output_path=out, require_master_audio=False)
    svc.render_project_video(ws, options=options, ffmpeg_bin=engine.ffmpeg)

    def colors(at: float) -> list[str]:
        """The colors in the middle of the four quarters of the frame, row by row."""
        argv = [engine.ffmpeg, "-v", "error", "-ss", f"{at}", "-i", str(out), "-frames:v", "1"]
        tail = [
            "-vf",
            "scale=36:36:flags=neighbor",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ]
        raw = subprocess.check_output([*argv, *tail], timeout=60)
        middles = [(9, 9), (27, 9), (9, 27), (27, 27)]
        pixels = [tuple(raw[(y * 36 + x) * 3 :][:3]) for x, y in middles]
        for pixel in pixels:
            assert min(_distance(pixel, rgb) for rgb in _RGB.values()) < 60, (at, pixel)
        return [min(_RGB, key=lambda name: _distance(pixel, _RGB[name])) for pixel in pixels]

    def three(first: str, second: str, third: str) -> list[str]:
        return [first, first, second, third] if vertical else [first, second, first, third]

    pair = [_RED, _RED, _YELLOW, _YELLOW] if vertical else [_RED, _YELLOW, _RED, _YELLOW]
    assert colors(0.5) == three(_RED, _GREEN, _BLUE)
    assert colors(1.03) == colors(1.25) == three(_RED, _GREEN, _BLUE)
    assert colors(1.6) == three(_RED, _YELLOW, _BLUE)
    assert colors(2.03) == colors(2.9) == pair
    assert colors(3.03) == colors(3.9) == [_YELLOW] * 4
    assert colors(4.03) == colors(5.5) == three(_RED, _YELLOW, _BLUE)


def _distance(one: tuple[int, ...], other: tuple[int, ...]) -> int:
    return max(abs(a - b) for a, b in zip(one, other, strict=True))
