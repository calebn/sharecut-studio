"""Tests for 60s source-time piece partitioning and ripple-invariant cache keys (#6486)."""

from __future__ import annotations

import itertools
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from tests.video_master_fixtures import trust_planted_master

from podcast_mcp.engines import video_export_orchestrator as _veo
from podcast_mcp.engines import video_export_presets as _vp
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    Clip,
    EpisodeProject,
    FrameBox,
    Overlay,
    Shot,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    VideoStreamInfo,
    save_project,
)
from podcast_mcp.models.video import VideoColors
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_export_pieces import partition_export_pieces
from podcast_mcp.services.media._video_render_captions import (
    chunk_lower_third_cache_key,
    lower_thirds_for_slices,
    resolve_project_lower_thirds,
)
from podcast_mcp.services.media._video_render_overlays import (
    chunk_overlay_cache_key,
    overlays_for_slices,
    resolve_project_render_overlays,
)
from podcast_mcp.services.media._video_render_sources import (
    chunk_sync_cache_key,
    resolve_camera_sources,
    resolve_chunk_shot_slices,
)
from podcast_mcp.services.media.video_export import plan_project_video_export
from podcast_mcp.services.media.video_render import VideoRenderOptions, VideoRenderService


@pytest.fixture(autouse=True)
def _planted_master(monkeypatch: pytest.MonkeyPatch) -> None:
    trust_planted_master(monkeypatch)


_SW_PROBE = VideoEncoderProbe(
    tier="openh264",
    encoder="libopenh264",
    hw_status="hw: none",
    candidates_listed=("libopenh264",),
    failed_candidates=(),
    ffmpeg_sha256="b" * 64,
)

# 1x1 valid binary PNG header+IHDR+IEND is unnecessary when dimension probe reads PngInfo; minimal valid PNG:
_MIN_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x10\x00\x00\x00\x10"
    b"\x08\x02\x00\x00\x00\x90\x91h6\x00\x00\x00\x0cIDATx\x9cc```\x00\x00\x00\x04\x00\x01"
    b"\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _setup_240s_ws(
    workspace: Path,
    *,
    captions_enabled: bool = True,
    with_still_and_lower_third: bool = False,
) -> ProjectWorkspace:
    workspace.mkdir(parents=True, exist_ok=True)
    raw_dir = workspace / "raw"
    raw_dir.mkdir(exist_ok=True)
    (raw_dir / "cam_a.mp4").write_bytes(b"synthetic-camera-bytes")
    if with_still_and_lower_third:
        (raw_dir / "still.png").write_bytes(_MIN_PNG)
    artifacts = workspace / "artifacts"
    artifacts.mkdir(exist_ok=True)
    (artifacts / "mastered.wav").write_bytes(b"RIFF-synthetic-wav")

    dur = 240.0
    proj = EpisodeProject.create("Source Piece Ep", str(workspace))
    proj.sources.append(
        SourceRecording(
            id="audio_host",
            path="raw/host.wav",
            speaker="Alice",
            duration_sec=dur,
            sample_rate=48_000,
            channels=1,
        )
    )
    proj.sources.append(
        SourceRecording(
            id="src_cam_a",
            label="Cam A",
            path="raw/cam_a.mp4",
            duration_sec=dur,
            channels=2,
            sample_rate=48_000,
            video=VideoStreamInfo(
                codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=dur
            ),
        )
    )
    if with_still_and_lower_third:
        proj.sources.append(
            SourceRecording(id="still_1", label="Card", path="raw/still.png", duration_sec=5.0)
        )
    sync_ref = CameraSync(
        id="sync_1",
        lead_source_id="audio_host",
        offset_sec=0.0,
        method="timecode",
        confidence=5.0,
        confirmed=True,
    )
    proj.timeline.tracks.append(
        Track(id="t1", label="Alice", role=TrackRole.DIALOGUE, speaker="Alice")
    )
    proj.timeline.cameras.append(
        Camera(
            id="cam_a",
            label="Cam A",
            follows_track_id="t1",
            media=[CameraMedia(id="cam_a_m1", source_id="src_cam_a", sync=[sync_ref])],
        )
    )
    proj.timeline.clips.append(
        Clip(
            id="c0",
            source_id="audio_host",
            track_id="t1",
            source_start=0.0,
            source_end=dur,
            timeline_start=0.0,
        )
    )
    proj.timeline.duration_sec = dur
    proj.timeline.program.shots = [Shot(id="sh_all", start=0.0, end=dur, cam="cam_a")]
    proj.timeline.program.captions.enabled = captions_enabled
    if with_still_and_lower_third:
        proj.timeline.program.overlays = [
            Overlay(id="ov_card", kind="still", ref="still_1", start=130.0, end=135.0, z=1),
            Overlay(id="lt_alice", kind="lower_third", ref="Alice", start=190.0, end=195.0, z=2),
        ]
    proj.transcript_data.per_track.append(
        Transcript(
            track_id="t1",
            source_id="audio_host",
            words=[
                TranscriptWord(text="Opening", start=5.0, end=5.4),
                TranscriptWord(text="Um", start=15.2, end=16.2),
                TranscriptWord(text="ChunkOne", start=80.0, end=80.5),
                TranscriptWord(text="ChunkTwo", start=140.0, end=140.5),
                TranscriptWord(text="ChunkThree", start=200.0, end=200.5),
            ],
        )
    )
    proj_path = workspace / "podcast.json"
    save_project(proj, proj_path)
    return ProjectWorkspace.open(proj_path)


def _apply_interior_cut(ws: ProjectWorkspace, cut_start: float, cut_end: float) -> ProjectWorkspace:
    cut_dur = cut_end - cut_start
    orig_dur = ws.project.timeline.duration_sec
    assert orig_dur is not None
    new_dur = orig_dur - cut_dur
    ws.project.timeline.clips = [
        Clip(
            id="c_pre",
            source_id="audio_host",
            track_id="t1",
            source_start=0.0,
            source_end=cut_start,
            timeline_start=0.0,
        ),
        Clip(
            id="c_post",
            source_id="audio_host",
            track_id="t1",
            source_start=cut_end,
            source_end=orig_dur,
            timeline_start=cut_start,
        ),
    ]
    ws.project.timeline.duration_sec = new_dur
    ws.project.timeline.program.shots = [Shot(id="sh_all", start=0.0, end=new_dur, cam="cam_a")]
    for w in ws.project.transcript_data.per_track[0].words:
        if w.end > cut_start and w.start < cut_end:
            w.suppressed = True
    for ov in ws.project.timeline.program.overlays:
        if ov.start >= cut_end:
            ov.start -= cut_dur
            ov.end -= cut_dur
    save_project(ws.project, ws.path)
    return ProjectWorkspace.open(ws.path)


def _fake_runner(calls: list[list[str]]) -> Callable[[Sequence[str]], None]:
    def _run(argv: Sequence[str]) -> None:
        args = list(argv)
        calls.append(args)
        dest = Path(args[-1])
        dest.parent.mkdir(parents=True, exist_ok=True)
        enc = args[args.index("-c:v") + 1] if "-c:v" in args else "mux"
        dest.write_bytes(f"fake-{enc}".encode())

    return _run


def test_source_time_60s_partition_preserves_unedited_and_rippled_grid(tmp_path: Path) -> None:
    ws = _setup_240s_ws(tmp_path / "ep_grid")
    fps = _vp.FrameRate(30, 1)
    before_180 = partition_export_pieces(ws.project, 180.0, fps)
    assert before_180 == (
        (0, 0.0, 60.0, 1800),
        (1, 60.0, 120.0, 1800),
        (2, 120.0, 180.0, 1800),
    )
    before = partition_export_pieces(ws.project, 240.0, fps)
    assert before == (
        (0, 0.0, 60.0, 1800),
        (1, 60.0, 120.0, 1800),
        (2, 120.0, 180.0, 1800),
        (3, 180.0, 240.0, 1800),
    )

    plan_before = plan_project_video_export(ws, preset_id="youtube_1080p", probe=_SW_PROBE)
    ws_cut = _apply_interior_cut(ws, 15.0, 16.5)
    after = partition_export_pieces(ws_cut.project, 238.5, fps)
    assert after == (
        (0, 0.0, 58.5, 1755),
        (1, 58.5, 118.5, 1800),
        (2, 118.5, 178.5, 1800),
        (3, 178.5, 238.5, 1800),
    )
    plan_after = plan_project_video_export(ws_cut, preset_id="youtube_1080p", probe=_SW_PROBE)
    assert (
        plan_after.render_plan.entries[0].chunk_hash
        != plan_before.render_plan.entries[0].chunk_hash
    )
    for idx in (1, 2, 3):
        assert (
            plan_after.render_plan.entries[idx].chunk_hash
            == plan_before.render_plan.entries[idx].chunk_hash
        )

    # Cut straddling 60s boundary [59.0, 60.5) cleanly splits at seam t=59.0 and preserves 2 & 3.
    ws_cross = _setup_240s_ws(tmp_path / "ep_cross")
    ws_cross = _apply_interior_cut(ws_cross, 59.0, 60.5)
    cross = partition_export_pieces(ws_cross.project, 238.5, fps)
    assert cross == (
        (0, 0.0, 59.0, 1770),
        (1, 59.0, 118.5, 1785),
        (2, 118.5, 178.5, 1800),
        (3, 178.5, 238.5, 1800),
    )


def test_240s_interior_1_word_cut_reuses_all_downstream_pieces(tmp_path: Path) -> None:
    ws = _setup_240s_ws(tmp_path / "ep_240_e2e")

    cold_calls: list[list[str]] = []
    res1 = VideoRenderService(
        ffmpeg_bin="ffmpeg", probe=_SW_PROBE, runner=_fake_runner(cold_calls)
    ).render_project_video(ws, options=VideoRenderOptions(preset_id="youtube_1080p"))
    assert (res1.total_chunks, res1.cache_hits, res1.chunks_rendered) == (4, 0, 4)

    ws_cut = _apply_interior_cut(ws, 15.0, 16.5)
    cut_calls: list[list[str]] = []
    res2 = VideoRenderService(
        ffmpeg_bin="ffmpeg", probe=_SW_PROBE, runner=_fake_runner(cut_calls)
    ).render_project_video(ws_cut, options=VideoRenderOptions(preset_id="youtube_1080p"))
    assert (res2.total_chunks, res2.cache_hits, res2.chunks_rendered) == (4, 3, 1)
    # Piece 0 splits internally across the two sub-slices flanking the cut (<= 2 slice encodes).
    enc_calls = [c for c in cut_calls if "-c:v" in c and c[c.index("-c:v") + 1] == "libopenh264"]
    assert len(enc_calls) == 2
    assert len(cut_calls) == 4  # 2 sub-slices + 1 piece concat + 1 master mux

    # Cut straddling 60s seam [59.0, 60.5) re-renders at most 2 pieces (either side) and reuses 2 & 3.
    ws_b = _setup_240s_ws(tmp_path / "ep_240_seam")
    VideoRenderService(
        ffmpeg_bin="ffmpeg", probe=_SW_PROBE, runner=_fake_runner([])
    ).render_project_video(ws_b, options=VideoRenderOptions(preset_id="youtube_1080p"))
    ws_b_cut = _apply_interior_cut(ws_b, 59.0, 60.5)
    seam_calls: list[list[str]] = []
    res3 = VideoRenderService(
        ffmpeg_bin="ffmpeg", probe=_SW_PROBE, runner=_fake_runner(seam_calls)
    ).render_project_video(ws_b_cut, options=VideoRenderOptions(preset_id="youtube_1080p"))
    assert (res3.total_chunks, res3.cache_hits, res3.chunks_rendered) == (4, 2, 2)


def test_rippled_overlay_and_lower_third_cache_reuse_and_invalidation(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ep_ov_lt"
    ws = _setup_240s_ws(ws_dir, captions_enabled=True, with_still_and_lower_third=True)
    res1 = VideoRenderService(
        ffmpeg_bin="ffmpeg", probe=_SW_PROBE, runner=_fake_runner([])
    ).render_project_video(ws, options=VideoRenderOptions(preset_id="youtube_1080p"))
    assert (res1.total_chunks, res1.cache_hits, res1.chunks_rendered) == (4, 0, 4)

    # Ripple cut [15.0, 16.5) shifts downstream overlay [130..135) & lower third [190..195) by -1.5s.
    ws_cut = _apply_interior_cut(ws, 15.0, 16.5)
    res_rip = VideoRenderService(
        ffmpeg_bin="ffmpeg", probe=_SW_PROBE, runner=_fake_runner([])
    ).render_project_video(ws_cut, options=VideoRenderOptions(preset_id="youtube_1080p"))
    assert (res_rip.total_chunks, res_rip.cache_hits, res_rip.chunks_rendered) == (4, 3, 1)

    # Shifting the overlay independently within Piece 2 (not moving with ripple) invalidates Piece 2.
    ws_cut.project.timeline.program.overlays[0].start += 0.5
    ws_cut.project.timeline.program.overlays[0].end += 0.5
    save_project(ws_cut.project, ws_cut.path)
    ws_ov = ProjectWorkspace.open(ws_cut.path)
    res_ov = VideoRenderService(
        ffmpeg_bin="ffmpeg", probe=_SW_PROBE, runner=_fake_runner([])
    ).render_project_video(ws_ov, options=VideoRenderOptions(preset_id="youtube_1080p"))
    assert (res_ov.total_chunks, res_ov.cache_hits, res_ov.chunks_rendered) == (4, 3, 1)

    # Mutating lower-third speaker text or downstream caption invalidates Piece 3 only.
    ws_ov.project.transcript_data.per_track[0].words[-1].text = "UpdatedClosing"
    save_project(ws_ov.project, ws_ov.path)
    ws_cap = ProjectWorkspace.open(ws_ov.path)
    res_cap = VideoRenderService(
        ffmpeg_bin="ffmpeg", probe=_SW_PROBE, runner=_fake_runner([])
    ).render_project_video(ws_cap, options=VideoRenderOptions(preset_id="youtube_1080p"))
    assert (res_cap.total_chunks, res_cap.cache_hits, res_cap.chunks_rendered) == (4, 3, 1)

    # Mutating lower-third ref on Piece 3 invalidates Piece 3 only.
    ws_cap.project.timeline.program.overlays[1].ref = "Alice Guest"
    save_project(ws_cap.project, ws_cap.path)
    ws_lt = ProjectWorkspace.open(ws_cap.path)
    res_lt = VideoRenderService(
        ffmpeg_bin="ffmpeg", probe=_SW_PROBE, runner=_fake_runner([])
    ).render_project_video(ws_lt, options=VideoRenderOptions(preset_id="youtube_1080p"))
    assert (res_lt.total_chunks, res_lt.cache_hits, res_lt.chunks_rendered) == (4, 3, 1)


def test_piece_relative_sync_overlay_and_lower_third_key_helpers(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ep_key_helpers"
    ws = _setup_240s_ws(ws_dir, captions_enabled=True, with_still_and_lower_third=True)
    preset = _vp.get_export_preset("youtube_1080p")
    avail = _vp.resolve_preset_availability(preset, _SW_PROBE, fps=_vp.FrameRate(30, 1))
    srcs = resolve_camera_sources(ws, ws_dir)

    plan_pre = plan_project_video_export(ws, preset_id="youtube_1080p", probe=_SW_PROBE)
    tl_pre = SessionTimeline(ws.project)
    ov_pre = resolve_project_render_overlays(ws, ws_dir, preset=preset, availability=avail)
    lt_pre = resolve_project_lower_thirds(ws, preset=preset, availability=avail)
    sl2_pre = resolve_chunk_shot_slices(
        ws.project, srcs, tl_pre, plan_pre.chunks[2], plan_pre.render_plan.entries[2]
    )
    sl3_pre = resolve_chunk_shot_slices(
        ws.project, srcs, tl_pre, plan_pre.chunks[3], plan_pre.render_plan.entries[3]
    )

    ws_cut = _apply_interior_cut(ws, 15.0, 16.5)
    plan_post = plan_project_video_export(ws_cut, preset_id="youtube_1080p", probe=_SW_PROBE)
    tl_post = SessionTimeline(ws_cut.project)
    ov_post = resolve_project_render_overlays(ws_cut, ws_dir, preset=preset, availability=avail)
    lt_post = resolve_project_lower_thirds(ws_cut, preset=preset, availability=avail)
    sl2_post = resolve_chunk_shot_slices(
        ws_cut.project, srcs, tl_post, plan_post.chunks[2], plan_post.render_plan.entries[2]
    )
    sl3_post = resolve_chunk_shot_slices(
        ws_cut.project, srcs, tl_post, plan_post.chunks[3], plan_post.render_plan.entries[3]
    )

    h2 = _veo.compute_chunk_subplan_hash(plan_pre.chunks[2], plan_pre.active_encoder)
    k2_pre = chunk_overlay_cache_key(
        chunk_sync_cache_key(h2, sl2_pre),
        overlays_for_slices(ov_pre, sl2_pre),
        piece_start_sec=plan_pre.chunks[2].start_sec,
    )
    k2_post = chunk_overlay_cache_key(
        chunk_sync_cache_key(h2, sl2_post),
        overlays_for_slices(ov_post, sl2_post),
        piece_start_sec=plan_post.chunks[2].start_sec,
    )
    assert k2_pre == k2_post

    h3 = _veo.compute_chunk_subplan_hash(plan_pre.chunks[3], plan_pre.active_encoder)
    k3_pre = chunk_lower_third_cache_key(
        chunk_sync_cache_key(h3, sl3_pre),
        lower_thirds_for_slices(lt_pre, sl3_pre),
        VideoColors(),
        piece_start_sec=plan_pre.chunks[3].start_sec,
    )
    k3_post = chunk_lower_third_cache_key(
        chunk_sync_cache_key(h3, sl3_post),
        lower_thirds_for_slices(lt_post, sl3_post),
        VideoColors(),
        piece_start_sec=plan_post.chunks[3].start_sec,
    )
    assert k3_pre == k3_post
    k3_recolored = chunk_lower_third_cache_key(
        chunk_sync_cache_key(h3, sl3_post),
        lower_thirds_for_slices(lt_post, sl3_post),
        VideoColors(box="#EF4444"),
        piece_start_sec=plan_post.chunks[3].start_sec,
    )
    assert k3_recolored != k3_post


def test_track_local_gap_and_backward_jump_preserve_60s_cap_and_shots(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ep_gap"
    ws = _setup_240s_ws(ws_dir, captions_enabled=False)
    (ws_dir / "raw" / "cam_b.mp4").write_bytes(b"synthetic-cam-b-bytes")
    proj = ws.project
    proj.sources.extend(
        [
            SourceRecording(
                id="audio_guest",
                path="raw/guest.wav",
                speaker="Bob",
                duration_sec=240.0,
                sample_rate=48_000,
                channels=1,
            ),
            SourceRecording(
                id="src_cam_b",
                label="Cam B",
                path="raw/cam_b.mp4",
                duration_sec=240.0,
                channels=2,
                sample_rate=48_000,
                video=VideoStreamInfo(
                    codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=240.0
                ),
            ),
        ]
    )
    proj.timeline.tracks.append(Track(id="t2", label="Bob", role=TrackRole.DIALOGUE, speaker="Bob"))
    proj.timeline.cameras.append(
        Camera(
            id="cam_b",
            label="Cam B",
            follows_track_id="t2",
            media=[
                CameraMedia(
                    id="cam_b_m1",
                    source_id="src_cam_b",
                    sync=[
                        CameraSync(
                            id="sync_2",
                            lead_source_id="audio_guest",
                            offset_sec=0.0,
                            method="timecode",
                            confidence=5.0,
                            confirmed=True,
                        )
                    ],
                )
            ],
        )
    )
    # Track t1 has an oversized track-local gap [50..190) while t2 runs cleanly across [0..240).
    proj.timeline.clips = [
        Clip(
            id="c0",
            source_id="audio_host",
            track_id="t1",
            source_start=0.0,
            source_end=50.0,
            timeline_start=0.0,
        ),
        Clip(
            id="c1",
            source_id="audio_host",
            track_id="t1",
            source_start=190.0,
            source_end=240.0,
            timeline_start=190.0,
        ),
        Clip(
            id="c2",
            source_id="audio_guest",
            track_id="t2",
            source_start=0.0,
            source_end=240.0,
            timeline_start=0.0,
        ),
    ]
    proj.timeline.program.shots = [
        Shot(id="sh_a1", start=0.0, end=110.0, cam="cam_a"),
        Shot(id="sh_gap", start=110.0, end=170.0, cam="cam_a", also=["cam_b"]),
        Shot(id="sh_a2", start=170.0, end=240.0, cam="cam_a"),
    ]
    save_project(proj, ws.path)
    ws_gap = ProjectWorkspace.open(ws.path)

    fps = _vp.FrameRate(30, 1)
    pieces = partition_export_pieces(ws_gap.project, 240.0, fps)
    assert pieces
    assert all(0.0 < end - start <= 60.0 + 1e-9 for _, start, end, _ in pieces)

    plan = plan_project_video_export(ws_gap, preset_id="youtube_1080p", probe=_SW_PROBE)
    gap_chunks = [c for c in plan.chunks if c.start_sec < 170.0 and c.end_sec > 110.0]
    assert gap_chunks
    assert any(
        sp.camera_id == "cam_a" and sp.crop_key.endswith("|gap")
        for c in gap_chunks
        for sp in c.shot_spans
    )
    assert any(sp.layout == "split:cam_b" for c in gap_chunks for sp in c.shot_spans)

    cam_sources = resolve_camera_sources(ws_gap, ws_dir)
    gap_spec = next(c for c in gap_chunks if any(sp.layout == "split:cam_b" for sp in c.shot_spans))
    slices = resolve_chunk_shot_slices(
        ws_gap.project,
        cam_sources,
        SessionTimeline(ws_gap.project),
        gap_spec,
        plan.render_plan.entries[gap_spec.index],
    )
    assert slices
    assert any(len(sl.tiles) == 2 for sl in slices)

    h_before = _veo.compute_chunk_subplan_hash(gap_spec, plan.active_encoder)
    ws_gap.project.timeline.program.shots[1].framing = {"16:9": FrameBox(aspect="16:9", zoom=1.4)}
    plan_reframed = plan_project_video_export(ws_gap, preset_id="youtube_1080p", probe=_SW_PROBE)
    gap_spec_reframed = next(c for c in plan_reframed.chunks if c.index == gap_spec.index)
    assert (
        _veo.compute_chunk_subplan_hash(gap_spec_reframed, plan_reframed.active_encoder) != h_before
    )

    # Backward source jump within block 0 ([0..40) + [0..40)) still splits cleanly <= 60s.
    ws_jump = _setup_240s_ws(tmp_path / "ep_jump", captions_enabled=False)
    ws_jump.project.timeline.clips = [
        Clip(
            id="cj0",
            source_id="audio_host",
            track_id="t1",
            source_start=0.0,
            source_end=40.0,
            timeline_start=0.0,
        ),
        Clip(
            id="cj1",
            source_id="audio_host",
            track_id="t1",
            source_start=0.0,
            source_end=40.0,
            timeline_start=40.0,
        ),
    ]
    ws_jump.project.timeline.duration_sec = 80.0
    ws_jump.project.timeline.program.shots = [Shot(id="sh_j", start=0.0, end=80.0, cam="cam_a")]
    jump_pieces = partition_export_pieces(ws_jump.project, 80.0, fps)
    assert len(jump_pieces) == 2
    assert all(0.0 < end - start <= 60.0 + 1e-9 for _, start, end, _ in jump_pieces)


@pytest.mark.parametrize("rate", [(30, 1), (30_000, 1001), (24, 1)])
def test_a_cut_keeps_the_other_pieces_cached(tmp_path: Path, rate: tuple[int, int]) -> None:
    ws = _setup_240s_ws(tmp_path / "ep_rate")
    fps = _vp.FrameRate(*rate)
    before = partition_export_pieces(ws.project, 240.0, fps)
    after = partition_export_pieces(_apply_interior_cut(ws, 15.0, 16.5).project, 238.5, fps)
    assert [frames for *_, frames in after[1:-1]] == [frames for *_, frames in before[1:-1]]


@pytest.mark.parametrize(
    "kept",
    [
        [(0.0, 60.01), (120.0, 240.0)],
        [(0.0, 120.005), (30.0, 100.0)],
        [(59.99, 120.0)],
        [(0.0, 0.01)],
    ],
)
def test_a_piece_too_short_to_show_joins_its_neighbour(
    tmp_path: Path, kept: list[tuple[float, float]]
) -> None:
    ws = _setup_240s_ws(tmp_path / "ep_tiny")
    lead = ws.project.timeline.clips[0]
    clips: list[Clip] = []
    at = 0.0
    for n, (start, end) in enumerate(kept):
        clips.append(
            Clip(
                id=f"c{n}",
                track_id=lead.track_id,
                source_id=lead.source_id,
                source_start=start,
                source_end=end,
                timeline_start=at,
            )
        )
        at = round(at + end - start, 6)
    ws.project.timeline.clips = clips
    pieces = partition_export_pieces(ws.project, at, _vp.FrameRate(30, 1))

    assert pieces[0][1] == 0.0
    assert pieces[-1][2] == pytest.approx(at)
    assert all(a[2] == b[1] for a, b in itertools.pairwise(pieces))
    assert all(frames >= 1 for *_, frames in pieces)
    assert sum(frames for *_, frames in pieces) == max(1, round(at * 30))


@pytest.mark.parametrize("rate", [(30, 1), (30_000, 1001), (24, 1)])
def test_many_cuts_do_not_add_up_to_lost_frames(tmp_path: Path, rate: tuple[int, int]) -> None:
    project = _setup_240s_ws(tmp_path / "ep_many").project
    clips: list[Clip] = []
    at = 0.0
    for n in range(60):
        # Each clip replays earlier audio, so every join is also a piece boundary.
        start = 100.0 - n * 1.5
        clips.append(
            Clip(
                id=f"c{n}",
                track_id=project.timeline.clips[0].track_id,
                source_id=project.timeline.clips[0].source_id,
                source_start=start,
                source_end=start + 1.217,
                timeline_start=at,
            )
        )
        at = round(at + 1.217, 6)
    project.timeline.clips = clips
    fps = _vp.FrameRate(*rate)

    pieces = partition_export_pieces(project, at, fps)

    assert len(pieces) >= 60
    shown = 0
    for _index, start, _end, frames in pieces:
        assert abs(shown / fps.fps - start) <= 0.5 / fps.fps + 1e-6
        shown += frames
    assert shown == round(at * fps.fps)


def test_changing_one_shot_renders_only_the_pieces_it_is_in(tmp_path: Path) -> None:
    ws = _setup_240s_ws(tmp_path / "ep_recut")
    project = ws.project
    (ws.path.parent / "raw" / "cam_b.mp4").write_bytes(b"other-camera-bytes")
    first = project.timeline.cameras[0]
    project.sources.append(
        project.sources[1].model_copy(update={"id": "src_cam_b", "path": "raw/cam_b.mp4"})
    )
    sync = first.media[0].sync[0].model_copy(update={"id": "sync_b", "offset_sec": 7.3})
    media = CameraMedia(id="cam_b_m1", source_id="src_cam_b", sync=[sync])
    project.timeline.cameras.append(
        first.model_copy(update={"id": "cam_b", "label": "Cam B", "media": [media]})
    )
    project.timeline.program.shots = [
        Shot(id=f"s{n}", start=n * 12.0, end=(n + 1) * 12.0, cam="cam_b" if n % 2 else "cam_a")
        for n in range(20)
    ]
    save_project(project, ws.path)

    def export() -> tuple[int, int, int]:
        done = VideoRenderService(
            ffmpeg_bin="ffmpeg", probe=_SW_PROBE, runner=_fake_runner([])
        ).render_project_video(
            ProjectWorkspace.open(ws.path), options=VideoRenderOptions(preset_id="youtube_1080p")
        )
        return done.total_chunks, done.cache_hits, done.chunks_rendered

    assert export() == (4, 0, 4)
    for shot in (0, 7, 19):
        edit = ProjectWorkspace.open(ws.path)
        changed = edit.project.timeline.program.shots[shot]
        changed.cam = "cam_a" if changed.cam == "cam_b" else "cam_b"
        save_project(edit.project, edit.path)
        assert export() == (4, 3, 1), changed.id
