"""Unit tests for pure chunked video export orchestrator (VID-11 / #6111)."""

from __future__ import annotations

import json
import math
from fractions import Fraction
from typing import Any

import pytest

from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.engines.video_export_orchestrator import (
    IOS_MIN_MEMORY_4K_BYTES,
    IOS_MIN_MEMORY_720P_BYTES,
    IOS_MIN_MEMORY_1080P_BYTES,
    ChunkOverlaySpec,
    ChunkShotSpan,
    DeliverReadinessRow,
    EncoderCandidate,
    ExportChunkSpec,
    ExportProgressSnapshot,
    IncrementalChunkEntry,
    IncrementalRenderPlan,
    IosChunkExportPolicy,
    SocialClipExportPlan,
    TierFailureRecord,
    VideoExportJobState,
    advance_chunk_complete,
    apply_timeline_cut_to_chunks,
    build_legal_encoder_ladder,
    cancel_export_job,
    compute_chunk_subplan_hash,
    create_export_job,
    evaluate_ios_chunk_export_policy,
    evaluate_video_deliver_readiness,
    export_job_progress,
    mark_mux_complete,
    plan_incremental_chunk_render,
    plan_social_clip_export,
    record_chunk_failure_and_fallback,
    resume_export_job,
)
from podcast_mcp.engines.video_export_presets import (
    OPENH264_MAX_PIXELS,
    FrameRate,
    PresetId,
)
from podcast_mcp.util.coded_error import CodedValueError

_SHA_A = "a" * 64
_SHA_B = "b" * 64
_FPS_30 = FrameRate(30, 1)
_HW_H264 = EncoderCandidate("hw", "h264", "h264_videotoolbox")
_HW_HEVC = EncoderCandidate("hw", "hevc", "hevc_videotoolbox")
_OPENH264 = EncoderCandidate("openh264", "h264", "libopenh264", OPENH264_MAX_PIXELS)


def _probe(
    tier: Any,
    encoder: str | None,
    candidates_listed: tuple[str, ...] = (),
) -> VideoEncoderProbe:
    return VideoEncoderProbe(
        tier=tier,
        encoder=encoder,
        hw_status="ok" if tier == "hw" else "unavailable",
        candidates_listed=candidates_listed,
        failed_candidates=(),
        ffmpeg_sha256=_SHA_A,
    )


def _chunk(
    index: int = 0,
    start_sec: float = 0.0,
    end_sec: float = 60.0,
    *,
    frame_count: int = 1800,
    shot_spans: tuple[ChunkShotSpan, ...] | None = None,
    overlays: tuple[ChunkOverlaySpec, ...] = (),
    captions_digest: str = "",
    preset_id: PresetId = "youtube_1080p",
    width: int = 1920,
    height: int = 1080,
    fps: Any = _FPS_30,
) -> ExportChunkSpec:
    spans = shot_spans or (
        ChunkShotSpan(
            source_id=f"cam_{index % 2}",
            source_start_sec=start_sec,
            source_end_sec=end_sec,
            camera_id=f"angle_{index % 2}",
            layout="single",
            crop_key=f"crop_{index % 2}",
        ),
    )
    return ExportChunkSpec(
        index=index,
        start_sec=start_sec,
        end_sec=end_sec,
        frame_count=frame_count,
        shot_spans=spans,
        overlays=overlays,
        captions_digest=captions_digest or f"cap-{index}",
        preset_id=preset_id,
        width=width,
        height=height,
        fps=fps,
    )


def _episode_chunks(
    count: int = 10,
    chunk_sec: float = 60.0,
    *,
    preset_id: PresetId = "youtube_1080p",
    width: int = 1920,
    height: int = 1080,
    fps: FrameRate = _FPS_30,
) -> tuple[ExportChunkSpec, ...]:
    frames = round(Fraction(str(chunk_sec)) * fps.fraction)
    return tuple(
        _chunk(
            index=i,
            start_sec=i * chunk_sec,
            end_sec=(i + 1) * chunk_sec,
            frame_count=frames,
            preset_id=preset_id,
            width=width,
            height=height,
            fps=fps,
        )
        for i in range(count)
    )


# ---------------------------------------------------------------------------
# Section 1: Data models, sub-plan hashing, incremental planning, timeline cut
# ---------------------------------------------------------------------------


def test_chunk_models_fps_coercion_and_to_dict() -> None:
    span = ChunkShotSpan("src_1", 10.0, 25.0, "cam_a", "split", "left")
    ov = ChunkOverlaySpec("ov_1", "lower_third", 1.0, 4.0, "digest_1")
    for raw_fps, expected in (
        (FrameRate(24, 1), FrameRate(24, 1)),
        (Fraction(30000, 1001), FrameRate(30000, 1001)),
        ((60, 1), FrameRate(60, 1)),
        (30, FrameRate(30, 1)),
        (29.97, FrameRate(30000, 1001)),
    ):
        c = _chunk(shot_spans=(span,), overlays=(ov,), fps=raw_fps)
        assert c.fps == expected
    serialized = _chunk(shot_spans=(span,), overlays=(ov,)).to_dict()
    assert json.loads(json.dumps(serialized))["shot_spans"][0]["layout"] == "split"
    assert serialized["overlays"][0]["overlay_id"] == "ov_1"

    trimmed = EncoderCandidate("hw", "h264", "  h264_nvenc  ", max_pixels=3840 * 2160)
    assert trimmed.encoder_name == "h264_nvenc"
    assert trimmed.to_dict()["max_pixels"] == 3840 * 2160

    entry = IncrementalChunkEntry(0, 0.0, 60.0, 1800, _SHA_A, True, "cache/video_chunks/a.mp4")
    assert entry.to_dict()["cache_hit"] is True


@pytest.mark.parametrize(
    "bad_fps",
    [
        True,
        False,
        (True, 1),
        (30, False),
        (30, 1, 2),
        ("bad", 1),
        FrameRate(True, 1),
        0,
        -30,
        "30",
        float("nan"),
        float("inf"),
    ],
)
def test_export_chunk_spec_rejects_bad_fps(bad_fps: Any) -> None:
    with pytest.raises(CodedValueError) as exc:
        _chunk(fps=bad_fps)
    assert exc.value.code == "invalid_arguments"


@pytest.mark.parametrize(
    "bad_name",
    [
        "",
        "   ",
        "libx264",
        "LIBX264RGB",
        "libx265",
        "wrapper_libx264_v2",
        "h264 videotoolbox",
        "h264\x00vt",
        "h264\x7fvt",
        "h264\x85vt",
    ],
)
def test_encoder_candidate_refuses_gpl_and_invalid_names(bad_name: str) -> None:
    with pytest.raises(CodedValueError) as exc:
        EncoderCandidate("hw", "h264", bad_name)
    assert exc.value.code == "invalid_arguments"


def test_model_validation_hygiene() -> None:
    bad_calls: list[Any] = [
        lambda: ChunkShotSpan("", 0.0, 1.0, "cam"),
        lambda: ChunkShotSpan("s", 0.0, 1.0, "cam", crop_key="bad\x00key"),
        lambda: ChunkShotSpan("s", -1.0, 1.0, "cam"),
        lambda: ChunkShotSpan("s", 5.0, 5.0, "cam"),
        lambda: ChunkShotSpan("s", float("nan"), 5.0, "cam"),
        lambda: ChunkShotSpan("s", 0.0, float("inf"), "cam"),
        lambda: ChunkShotSpan("s", 0.0, 10**400, "cam"),
        lambda: ChunkOverlaySpec("o", "k", 2.0, 1.0, "d"),
        lambda: ChunkOverlaySpec("o", "k", 0.0, 1.0, ""),
        lambda: EncoderCandidate("openh264", "hevc", "libopenh264"),
        lambda: EncoderCandidate("hw", "h264", "h264_vt", max_pixels=0),
        lambda: EncoderCandidate("hw", "h264", "h264_vt", max_pixels=True),
        lambda: IncrementalChunkEntry(0, 0.0, 1.0, 30, "not-a-sha", True, "a/b.mp4"),
        lambda: IncrementalChunkEntry(0, 0.0, 1.0, 30, _SHA_A, True, "../escape.mp4"),
        lambda: ExportChunkSpec(
            index=-1,
            start_sec=0.0,
            end_sec=1.0,
            frame_count=30,
            shot_spans=(ChunkShotSpan("s", 0.0, 1.0, "c"),),
        ),
        lambda: ExportChunkSpec(
            index=0,
            start_sec=0.0,
            end_sec=1.0,
            frame_count=30,
            shot_spans=(),
        ),
    ]
    for call in bad_calls:
        with pytest.raises(CodedValueError) as exc:
            call()
        assert exc.value.code == "invalid_arguments"

    # Dynamic type-confusion calls (via Any) to exercise Carbon-grade runtime guards
    dyn_bool: Any = True
    dyn_str: Any = "not_a_seq"
    dyn_bytes: Any = b"bytes"
    dyn_bad_tier: Any = "none"
    dyn_bad_codec: Any = "vp9"
    dyn_bad_preset: Any = "unknown_preset"
    for call in (
        lambda: ChunkShotSpan("s", dyn_bool, 1.0, "c"),
        lambda: EncoderCandidate(dyn_bad_tier, "h264", "h264_vt"),
        lambda: EncoderCandidate("hw", dyn_bad_codec, "h264_vt"),
        lambda: IncrementalChunkEntry(0, 0.0, 1.0, 30, _SHA_A, dyn_str, "a/b.mp4"),
        lambda: ExportChunkSpec(0, 0.0, 1.0, 30, dyn_str),
        lambda: ExportChunkSpec(0, 0.0, 1.0, 30, dyn_bytes),
        lambda: _chunk(preset_id=dyn_bad_preset),
        lambda: compute_chunk_subplan_hash(dyn_str, _HW_H264),
        lambda: compute_chunk_subplan_hash(_chunk(), dyn_str),
    ):
        with pytest.raises(CodedValueError) as exc:
            call()
        assert exc.value.code == "invalid_arguments"


def test_subplan_hash_determinism_and_position_invariance() -> None:
    span = ChunkShotSpan("src_0", 0.0, 60.0, "cam_0")
    ov = ChunkOverlaySpec("ov", "title", 2.0, 5.0, "d1")
    c0 = _chunk(
        index=0,
        start_sec=0.0,
        end_sec=60.0,
        shot_spans=(span,),
        overlays=(ov,),
        captions_digest="cap-same",
    )
    c_moved = _chunk(
        index=7,
        start_sec=420.0,
        end_sec=480.0,
        shot_spans=(span,),
        overlays=(ov,),
        captions_digest="cap-same",
    )
    h0 = compute_chunk_subplan_hash(c0, _HW_H264)
    assert len(h0) == 64
    assert h0 == compute_chunk_subplan_hash(c0, _HW_H264)
    assert h0 == compute_chunk_subplan_hash(c_moved, _HW_H264)

    # Sensitive to content, timing frame_count, overlays, captions, resolution, fps, and encoder
    variants = [
        (
            _chunk(
                frame_count=1799, shot_spans=(span,), overlays=(ov,), captions_digest="cap-same"
            ),
            _HW_H264,
        ),
        (
            _chunk(captions_digest="cap-changed", shot_spans=(span,), overlays=(ov,)),
            _HW_H264,
        ),
        (
            _chunk(
                shot_spans=(ChunkShotSpan("src_0", 0.5, 60.0, "cam_0"),),
                overlays=(ov,),
                captions_digest="cap-same",
            ),
            _HW_H264,
        ),
        (_chunk(shot_spans=(span,), overlays=(), captions_digest="cap-same"), _HW_H264),
        (
            _chunk(
                width=1280,
                height=720,
                shot_spans=(span,),
                overlays=(ov,),
                captions_digest="cap-same",
            ),
            _HW_H264,
        ),
        (
            _chunk(
                fps=FrameRate(60, 1), shot_spans=(span,), overlays=(ov,), captions_digest="cap-same"
            ),
            _HW_H264,
        ),
        (c0, _HW_HEVC),
        (c0, _OPENH264),
    ]
    for chunk_v, enc_v in variants:
        assert compute_chunk_subplan_hash(chunk_v, enc_v) != h0


def test_plan_incremental_chunk_render_and_validation() -> None:
    chunks = _episode_chunks(3)
    h0 = compute_chunk_subplan_hash(chunks[0], _HW_H264)
    h2 = compute_chunk_subplan_hash(chunks[2], _HW_H264)
    cached = {h0: "cache/custom/chunk0.mp4", h2: "cache/custom/chunk2.mp4"}
    plan = plan_incremental_chunk_render(chunks, _HW_H264, cached, cache_dir_rel="cache/v2")
    assert isinstance(plan, IncrementalRenderPlan)
    assert [e.index for e in plan.cache_hits] == [0, 2]
    assert [e.index for e in plan.chunks_to_render] == [1]
    assert plan.entries[0].artifact_relpath == "cache/custom/chunk0.mp4"
    assert plan.entries[1].artifact_relpath == f"cache/v2/{plan.entries[1].chunk_hash}.mp4"
    assert len(plan.to_dict()["entries"]) == 3

    # Rejects 4K on OpenH264 and custom max_pixels
    chunks_4k = _episode_chunks(2, preset_id="youtube_4k", width=3840, height=2160)
    with pytest.raises(CodedValueError) as exc:
        plan_incremental_chunk_render(chunks_4k, _OPENH264)
    assert exc.value.code == "invalid_arguments"

    capped_hw = EncoderCandidate("hw", "h264", "h264_vt", max_pixels=1280 * 720)
    with pytest.raises(CodedValueError):
        plan_incremental_chunk_render(chunks, capped_hw)

    # Non-monotonic index, non-contiguous gap, mismatched preset/dimensions
    bad_lists: list[Any] = [
        [],
        [_chunk(index=1, start_sec=0.0, end_sec=60.0)],
        [
            _chunk(index=0, start_sec=0.0, end_sec=60.0),
            _chunk(index=1, start_sec=61.0, end_sec=121.0),
        ],
        [
            _chunk(index=0, start_sec=0.0, end_sec=60.0, width=1920),
            _chunk(index=1, start_sec=60.0, end_sec=120.0, width=1280),
        ],
    ]
    for bad in bad_lists:
        with pytest.raises(CodedValueError) as exc:
            plan_incremental_chunk_render(bad, _HW_H264)
        assert exc.value.code == "invalid_arguments"

    # Bad cache mapping & unsafe relative paths
    not_mapping: Any = [("k", "v")]
    with pytest.raises(CodedValueError):
        plan_incremental_chunk_render(chunks, _HW_H264, not_mapping)
    for bad_path in (
        "/abs/path.mp4",
        "../escape.mp4",
        "a/../b.mp4",
        "a/./b.mp4",
        ".",
        "..",
        "a\\b.mp4",
        "C:drive.mp4",
        "a/b:c.mp4",
        "a//b.mp4",
        "trailing/",
        " leading.mp4",
        "ctrl\x00.mp4",
    ):
        with pytest.raises(CodedValueError) as exc:
            plan_incremental_chunk_render(chunks, _HW_H264, {h0: bad_path})
        assert exc.value.code == "invalid_arguments"
        with pytest.raises(CodedValueError) as exc2:
            plan_incremental_chunk_render(chunks, _HW_H264, cache_dir_rel=bad_path)
        assert exc2.value.code == "invalid_arguments"


def test_apply_timeline_cut_10_chunk_one_word_cut_minimal_invalidation() -> None:
    chunks = _episode_chunks(10, chunk_sec=60.0)
    cached = {
        compute_chunk_subplan_hash(c, _HW_H264): f"cache/video_chunks/c{c.index}.mp4"
        for c in chunks
    }

    # Case 1: Interior 0.5s 1-word cut inside chunk 2 ([140.0, 140.5])
    after_interior = apply_timeline_cut_to_chunks(chunks, 140.0, 140.5)
    assert len(after_interior) == 10
    assert math.isclose(after_interior[-1].end_sec, 599.5, abs_tol=1e-6)
    plan_interior = plan_incremental_chunk_render(after_interior, _HW_H264, cached)
    assert len(plan_interior.chunks_to_render) == 1
    assert len(plan_interior.chunks_to_render) <= 3
    assert [e.index for e in plan_interior.chunks_to_render] == [2]
    assert len(plan_interior.cache_hits) == 9
    assert len(after_interior[2].shot_spans) == 2
    assert after_interior[2].shot_spans[0].source_end_sec == 140.0
    assert after_interior[2].shot_spans[1].source_start_sec == 140.5
    assert after_interior[2].frame_count == 1785

    # Case 2: Boundary-straddling 0.5s cut across chunks 2 & 3 ([179.75, 180.25])
    after_boundary = apply_timeline_cut_to_chunks(chunks, 179.75, 180.25)
    assert len(after_boundary) == 10
    assert math.isclose(after_boundary[-1].end_sec, 599.5, abs_tol=1e-6)
    plan_boundary = plan_incremental_chunk_render(after_boundary, _HW_H264, cached)
    assert len(plan_boundary.chunks_to_render) == 2
    assert len(plan_boundary.chunks_to_render) <= 3
    assert [e.index for e in plan_boundary.chunks_to_render] == [2, 3]
    assert len(plan_boundary.cache_hits) == 8


def test_apply_timeline_cut_full_drop_overlays_and_edge_cases() -> None:
    chunks = _episode_chunks(4, chunk_sec=60.0)
    cached = {compute_chunk_subplan_hash(c, _HW_H264): f"cache/c{c.index}.mp4" for c in chunks}

    # Drop entire chunk 1 ([60.0, 120.0]): upstream & downstream hashes stay valid
    dropped = apply_timeline_cut_to_chunks(chunks, 60.0, 120.0)
    assert len(dropped) == 3
    assert [c.index for c in dropped] == [0, 1, 2]
    assert [(c.start_sec, c.end_sec) for c in dropped] == [
        (0.0, 60.0),
        (60.0, 120.0),
        (120.0, 180.0),
    ]
    plan_dropped = plan_incremental_chunk_render(dropped, _HW_H264, cached)
    assert len(plan_dropped.cache_hits) == 3
    assert plan_dropped.chunks_to_render == ()

    # Cut spanning partial chunk 0, full chunk 1, partial chunk 2 ([50.0, 130.0])
    spanning = apply_timeline_cut_to_chunks(chunks, 50.0, 130.0)
    assert [(c.start_sec, c.end_sec) for c in spanning] == [
        (0.0, 50.0),
        (50.0, 100.0),
        (100.0, 160.0),
    ]

    # Cut deleting entire timeline -> empty tuple
    assert apply_timeline_cut_to_chunks(chunks, 0.0, 240.0) == ()

    # Multi-span + all overlay intersection cases inside one chunk
    multi_spans = (
        ChunkShotSpan("s0", 0.0, 10.0, "c0"),  # before cut
        ChunkShotSpan("s1", 10.0, 25.0, "c0"),  # split by cut [20, 30] -> [10, 20]
        ChunkShotSpan("s2", 25.0, 28.0, "c1"),  # fully inside cut -> dropped
        ChunkShotSpan("s3", 28.0, 45.0, "c1"),  # straddles cut end -> [30, 45]
        ChunkShotSpan("s4", 45.0, 60.0, "c0"),  # after cut
    )
    overlays = (
        ChunkOverlaySpec("ov_before", "k", 2.0, 8.0, "d0"),
        ChunkOverlaySpec("ov_after", "k", 40.0, 50.0, "d1"),
        ChunkOverlaySpec("ov_span", "k", 15.0, 35.0, "d2"),
        ChunkOverlaySpec("ov_inside", "k", 22.0, 28.0, "d3"),
        ChunkOverlaySpec("ov_head", "k", 18.0, 25.0, "d4"),
        ChunkOverlaySpec("ov_tail", "k", 25.0, 34.0, "d5"),
    )
    rich = (_chunk(0, 0.0, 60.0, shot_spans=multi_spans, overlays=overlays),)
    trimmed = apply_timeline_cut_to_chunks(rich, 20.0, 30.0)
    assert len(trimmed) == 1
    assert [(s.source_id, s.source_start_sec, s.source_end_sec) for s in trimmed[0].shot_spans] == [
        ("s0", 0.0, 10.0),
        ("s1", 10.0, 20.0),
        ("s3", 30.0, 45.0),
        ("s4", 45.0, 60.0),
    ]
    assert [(o.overlay_id, o.rel_start_sec, o.rel_end_sec) for o in trimmed[0].overlays] == [
        ("ov_before", 2.0, 8.0),
        ("ov_after", 30.0, 40.0),
        ("ov_span", 15.0, 25.0),
        ("ov_head", 18.0, 20.0),
        ("ov_tail", 20.0, 24.0),
    ]

    # Defensive guard: chunk whose shot_spans are completely removed even though rem > 0
    short_span_chunk = (_chunk(0, 0.0, 60.0, shot_spans=(ChunkShotSpan("s", 0.0, 5.0, "c"),)),)
    assert apply_timeline_cut_to_chunks(short_span_chunk, 0.0, 10.0) == ()

    # Out-of-bounds or invalid cuts
    for cs, ce in ((-1.0, 10.0), (10.0, 10.0), (10.0, 241.0), (0.0, 300.0)):
        with pytest.raises(CodedValueError) as exc:
            apply_timeline_cut_to_chunks(chunks, cs, ce)
        assert exc.value.code == "invalid_arguments"


# ---------------------------------------------------------------------------
# Section 2: Legal encoder ladder & chunked export job state machine
# ---------------------------------------------------------------------------


def test_build_legal_encoder_ladder_rules_and_gpl_refusal() -> None:
    hw_probe = _probe("hw", "h264_videotoolbox", ("h264_videotoolbox", "libopenh264"))

    # Default H.264 1080p: hw h264 -> openh264
    lad_1080 = build_legal_encoder_ladder(hw_probe)
    assert lad_1080 == (_HW_H264, _OPENH264)

    # 4K drops OpenH264
    assert build_legal_encoder_ladder(hw_probe, width=3840, height=2160) == (_HW_H264,)

    # HEVC requires BOTH allow_hevc_hardware and hevc_legal_cleared
    assert build_legal_encoder_ladder(
        hw_probe, preferred_codec="hevc", allow_hevc_hardware=True, hevc_legal_cleared=False
    ) == (_HW_H264, _OPENH264)
    assert build_legal_encoder_ladder(
        hw_probe, preferred_codec="hevc", allow_hevc_hardware=False, hevc_legal_cleared=True
    ) == (_HW_H264, _OPENH264)
    assert build_legal_encoder_ladder(
        hw_probe, preferred_codec="hevc", allow_hevc_hardware=True, hevc_legal_cleared=True
    ) == (_HW_HEVC, _HW_H264, _OPENH264)

    # Explicit hevc_encoder for non-h264_* hw encoder name
    custom_hw = _probe("hw", "vt_custom", ("vt_custom",))
    lad_custom = build_legal_encoder_ladder(
        custom_hw,
        preferred_codec="hevc",
        allow_hevc_hardware=True,
        hevc_legal_cleared=True,
        hevc_encoder="hevc_videotoolbox",
    )
    assert lad_custom == (_HW_HEVC, EncoderCandidate("hw", "h264", "vt_custom"))
    with pytest.raises(CodedValueError):
        build_legal_encoder_ladder(
            custom_hw, preferred_codec="hevc", allow_hevc_hardware=True, hevc_legal_cleared=True
        )

    # Software-only OpenH264 probe (with explicit name or None)
    sw_probe = _probe("openh264", "libopenh264", ("libopenh264",))
    assert build_legal_encoder_ladder(sw_probe) == (_OPENH264,)
    assert build_legal_encoder_ladder(sw_probe, width=3840, height=2160) == ()
    assert build_legal_encoder_ladder(_probe("openh264", None, ())) == (_OPENH264,)

    # tier=="none" always returns empty ladder even if candidates_listed has entries
    assert build_legal_encoder_ladder(_probe("none", None, ())) == ()
    assert build_legal_encoder_ladder(_probe("none", None, ("libopenh264",))) == ()

    # Validation & GPL refusals
    bad_calls: list[Any] = [
        lambda: build_legal_encoder_ladder(_probe("hw", None, ())),
        lambda: build_legal_encoder_ladder(_probe("hw", "libx264", ("libx264",))),
        lambda: build_legal_encoder_ladder(_probe("hw", "h264_vt", ("libx265",))),
        lambda: build_legal_encoder_ladder(
            hw_probe,
            preferred_codec="hevc",
            allow_hevc_hardware=True,
            hevc_legal_cleared=True,
            hevc_encoder="libx265",
        ),
        lambda: build_legal_encoder_ladder(hw_probe, width=0),
    ]
    for call in bad_calls:
        with pytest.raises(CodedValueError) as exc:
            call()
        assert exc.value.code == "invalid_arguments"


def test_export_job_lifecycle_progress_and_all_cached() -> None:
    chunks = _episode_chunks(3)
    h0 = compute_chunk_subplan_hash(chunks[0], _HW_H264)
    h1 = compute_chunk_subplan_hash(chunks[1], _HW_H264)
    h2 = compute_chunk_subplan_hash(chunks[2], _HW_H264)

    job = create_export_job("job-1", chunks, (_HW_H264, _OPENH264), {h0: "cache/c0.mp4"})
    assert job.phase == "rendering_chunks"
    assert job.cached_chunk_indices == (0,)
    assert job.pending_chunk_indices == (1, 2)
    p0 = export_job_progress(job)
    assert isinstance(p0, ExportProgressSnapshot)
    assert math.isclose(p0.fraction, 0.95 / 3.0)
    assert p0.to_dict()["active_encoder"] == "h264_videotoolbox"

    job = advance_chunk_complete(job, 1, "cache/c1.mp4")
    assert job.phase == "rendering_chunks"
    assert job.rendered_chunk_indices == (1,)
    assert job.pending_chunk_indices == (2,)
    assert math.isclose(export_job_progress(job).fraction, 0.95 * 2 / 3)

    job = advance_chunk_complete(job, 2, "cache/c2.mp4")
    assert job.phase == "muxing_master"
    assert job.pending_chunk_indices == ()
    assert export_job_progress(job).fraction == 0.95

    done = mark_mux_complete(job)
    assert done.phase == "completed"
    assert export_job_progress(done).fraction == 1.0
    as_dict = done.to_dict()
    assert as_dict["chunk_artifacts"]["2"] == "cache/c2.mp4"
    assert as_dict["completed_artifacts"][h2] == "cache/c2.mp4"

    # 100% cached transitions directly to muxing_master
    all_cached = create_export_job(
        "job-cached",
        chunks,
        (_HW_H264,),
        {h0: "cache/c0.mp4", h1: "cache/c1.mp4", h2: "cache/c2.mp4"},
    )
    assert all_cached.phase == "muxing_master"
    assert all_cached.cached_chunk_indices == (0, 1, 2)

    # First tier incompatible with 4K raises invalid_arguments
    chunks_4k = _episode_chunks(2, preset_id="youtube_4k", width=3840, height=2160)
    with pytest.raises(CodedValueError) as exc:
        create_export_job("job-4k-sw", chunks_4k, (_OPENH264,))
    assert exc.value.code == "invalid_arguments"


def test_fallback_same_codec_uniform_codec_change_and_exhaustion() -> None:
    chunks = _episode_chunks(3)
    job = create_export_job("job-fb", chunks, (_HW_H264, _OPENH264))
    job = advance_chunk_complete(job, 0, "cache/hw_c0.mp4")

    # 1. Same-codec fallback preserves chunk 0 and picks up cache hit for chunk 1 on tier 1
    h1_sw = compute_chunk_subplan_hash(chunks[1], _OPENH264)
    fb_same = record_chunk_failure_and_fallback(
        job,
        1,
        "VideoToolbox transient error",
        cached_artifacts={h1_sw: "cache/sw_c1.mp4"},
    )
    assert fb_same.active_tier_index == 1
    assert fb_same.phase == "rendering_chunks"
    assert fb_same.invalidated_for_codec_change is False
    assert fb_same.rendered_chunk_indices == (0,)
    assert fb_same.cached_chunk_indices == (1,)
    assert fb_same.pending_chunk_indices == (2,)
    assert dict(fb_same.chunk_artifacts)[0] == "cache/hw_c0.mp4"
    assert len(fb_same.tier_failures) == 1
    assert isinstance(fb_same.tier_failures[0], TierFailureRecord)
    assert fb_same.tier_failures[0].to_dict()["chunk_index"] == 1

    # Same-codec fallback where ALL remaining pending chunks are cached -> muxing_master
    h2_sw = compute_chunk_subplan_hash(chunks[2], _OPENH264)
    fb_all_hit = record_chunk_failure_and_fallback(
        job,
        1,
        "VT busy",
        cached_artifacts={h1_sw: "cache/sw_c1.mp4", h2_sw: "cache/sw_c2.mp4"},
    )
    assert fb_all_hit.phase == "muxing_master"
    assert fb_all_hit.pending_chunk_indices == ()

    # 2. Uniform-encoder concat requirement invalidates tier-0 chunk assignment without codec flag
    fb_uniform = record_chunk_failure_and_fallback(
        job, 1, "VT reset", require_uniform_encoder_for_concat=True
    )
    assert fb_uniform.active_tier_index == 1
    assert fb_uniform.invalidated_for_codec_change is False
    assert fb_uniform.rendered_chunk_indices == ()
    assert fb_uniform.pending_chunk_indices == (0, 1, 2)
    assert len(fb_uniform.completed_artifacts) == 1

    # 3. Codec-family change (HEVC -> H.264) invalidates prior HEVC assignments & sets flag
    hevc_job = create_export_job("job-hevc", chunks, (_HW_HEVC, _HW_H264, _OPENH264))
    hevc_job = advance_chunk_complete(hevc_job, 0, "cache/hevc_c0.mp4")
    h0_h264 = compute_chunk_subplan_hash(chunks[0], _HW_H264)
    fb_codec = record_chunk_failure_and_fallback(
        hevc_job, 1, "HEVC hardware failure", cached_artifacts={h0_h264: "cache/h264_c0.mp4"}
    )
    assert fb_codec.active_tier_index == 1
    assert fb_codec.invalidated_for_codec_change is True
    assert fb_codec.rendered_chunk_indices == ()
    assert fb_codec.cached_chunk_indices == (0,)
    assert fb_codec.pending_chunk_indices == (1, 2)
    assert len(fb_codec.completed_artifacts) == 2

    # 4. 4K ladder skips pixel-incompatible OpenH264 tier and fails cleanly preserving artifacts
    chunks_4k = _episode_chunks(2, preset_id="youtube_4k", width=3840, height=2160)
    j4k = create_export_job("job-4k", chunks_4k, (_HW_HEVC, _HW_H264, _OPENH264))
    j4k = advance_chunk_complete(j4k, 0, "cache/4k_hevc_0.mp4")
    j4k = record_chunk_failure_and_fallback(j4k, 1, "HEVC 4K OOM")
    assert j4k.active_tier_index == 1
    j4k_failed = record_chunk_failure_and_fallback(j4k, 0, "H264 4K encoder crashed")
    assert j4k_failed.phase == "failed"
    assert j4k_failed.error_message is not None
    assert "chunk 0" in j4k_failed.error_message
    assert len(j4k_failed.tier_failures) == 2
    assert len(j4k_failed.completed_artifacts) == 1


def test_cancel_resume_and_invalid_state_guards() -> None:
    chunks = _episode_chunks(2)
    job = create_export_job("job-cr", chunks, (_HW_H264,))
    h1 = compute_chunk_subplan_hash(chunks[1], _HW_H264)

    # Cancel from rendering_chunks and resume with new cache hit
    cancelled = cancel_export_job(job)
    assert cancelled.phase == "cancelled"
    resumed = resume_export_job(cancelled, cached_artifacts={h1: "cache/c1.mp4"})
    assert resumed.phase == "rendering_chunks"
    assert resumed.cached_chunk_indices == (1,)
    assert resumed.pending_chunk_indices == (0,)

    # Cancel from planning & muxing_master
    planning = VideoExportJobState(
        "job-p", "youtube_1080p", chunks, (_HW_H264,), 0, "planning", (), (), (), (), (0, 1)
    )
    assert cancel_export_job(planning).phase == "cancelled"
    muxing = advance_chunk_complete(resumed, 0, "cache/c0.mp4")
    assert muxing.phase == "muxing_master"
    mux_cancelled = cancel_export_job(muxing)
    assert resume_export_job(mux_cancelled).phase == "muxing_master"

    # Invalid state transitions
    completed = mark_mux_complete(muxing)
    failed = record_chunk_failure_and_fallback(job, 0, "boom")
    queued = VideoExportJobState(
        "job-q", "youtube_1080p", chunks, (_HW_H264,), 0, "queued_to_host", (), (), (), (), (0, 1)
    )
    for terminal in (completed, cancelled, failed, queued):
        with pytest.raises(CodedValueError) as exc:
            cancel_export_job(terminal)
        assert exc.value.code == "invalid_state"

    for non_cancelled in (job, muxing, completed, failed):
        with pytest.raises(CodedValueError) as exc:
            resume_export_job(non_cancelled)
        assert exc.value.code == "invalid_state"

    for bad_mux in (job, completed, cancelled):
        with pytest.raises(CodedValueError) as exc:
            mark_mux_complete(bad_mux)
        assert exc.value.code == "invalid_state"

    # Pending chunk & argument guards
    with pytest.raises(CodedValueError) as exc:
        advance_chunk_complete(muxing, 0, "cache/c0.mp4")
    assert exc.value.code == "invalid_state"
    with pytest.raises(CodedValueError) as exc:
        advance_chunk_complete(job, 9, "cache/c9.mp4")
    assert exc.value.code == "invalid_arguments"
    with pytest.raises(CodedValueError) as exc:
        advance_chunk_complete(resumed, 1, "cache/c1.mp4")
    assert exc.value.code == "invalid_state"
    with pytest.raises(CodedValueError) as exc:
        VideoExportJobState(
            "j", "youtube_1080p", chunks, (_HW_H264,), 2, "planning", (), (), (), (), ()
        )
    assert exc.value.code == "invalid_arguments"
    with pytest.raises(CodedValueError) as exc:
        VideoExportJobState(
            "j",
            "youtube_1080p",
            chunks,
            (_HW_H264,),
            0,
            "failed",
            (),
            (),
            (),
            (),
            (0, 1),
            error_message="bad\x00msg",
        )
    assert exc.value.code == "invalid_arguments"

    # Forged VideoExportJobState invariants (partition, artifacts, preset mismatch, mux pending)
    for bad_state in (
        lambda: VideoExportJobState(
            "j", "youtube_4k", chunks, (_HW_H264,), 0, "planning", (), (), (), (), ()
        ),
        lambda: VideoExportJobState(
            "j",
            "youtube_1080p",
            chunks,
            (_HW_H264,),
            0,
            "rendering_chunks",
            (),
            (),
            (0,),
            (0,),
            (1,),
        ),
        lambda: VideoExportJobState(
            "j", "youtube_1080p", chunks, (_HW_H264,), 0, "rendering_chunks", (), (), (), (), (0,)
        ),
        lambda: VideoExportJobState(
            "j", "youtube_1080p", chunks, (_HW_H264,), 0, "muxing_master", (), (), (), (), (0, 1)
        ),
        lambda: VideoExportJobState(
            "j",
            "youtube_1080p",
            chunks,
            (_HW_H264,),
            0,
            "rendering_chunks",
            ((_SHA_A, "cache/a.mp4"), (_SHA_A, "cache/b.mp4")),
            (),
            (),
            (),
            (0, 1),
        ),
        lambda: VideoExportJobState(
            "j",
            "youtube_1080p",
            chunks,
            (_HW_H264,),
            0,
            "rendering_chunks",
            (),
            ((9, "cache/a.mp4"),),
            (),
            (),
            (0, 1),
        ),
    ):
        with pytest.raises(CodedValueError) as exc:
            bad_state()
        assert exc.value.code == "invalid_arguments"


# ---------------------------------------------------------------------------
# Section 3: iOS memory gate policy
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("w", "h", "threshold"),
    [
        (1280, 720, IOS_MIN_MEMORY_720P_BYTES),
        (720, 1280, IOS_MIN_MEMORY_720P_BYTES),
        (1920, 1080, IOS_MIN_MEMORY_1080P_BYTES),
        (1080, 1920, IOS_MIN_MEMORY_1080P_BYTES),
        (3840, 2160, IOS_MIN_MEMORY_4K_BYTES),
    ],
)
def test_evaluate_ios_chunk_export_policy_thresholds(w: int, h: int, threshold: int) -> None:
    ok = evaluate_ios_chunk_export_policy(
        available_memory_bytes=threshold,
        width=w,
        height=h,
        has_videotoolbox=True,
        ios_26_continued_processing_available=True,
    )
    assert isinstance(ok, IosChunkExportPolicy)
    assert ok.mode == "in_process_single_chunk"
    assert ok.max_concurrent_chunks == 1
    assert ok.use_bg_continued_processing is True
    assert ok.required_memory_bytes == threshold
    assert ok.reason == "ok"
    assert ok.to_dict()["mode"] == "in_process_single_chunk"

    low = evaluate_ios_chunk_export_policy(
        available_memory_bytes=threshold - 1,
        width=w,
        height=h,
        has_videotoolbox=True,
        ios_26_continued_processing_available=True,
    )
    assert low.mode == "queue_to_host"
    assert low.max_concurrent_chunks == 0
    assert low.use_bg_continued_processing is False
    assert low.reason == "insufficient_ios_memory"


def test_evaluate_ios_chunk_export_policy_no_vt_and_validation() -> None:
    no_vt = evaluate_ios_chunk_export_policy(
        available_memory_bytes=IOS_MIN_MEMORY_4K_BYTES * 2,
        width=1280,
        height=720,
        has_videotoolbox=False,
        ios_26_continued_processing_available=True,
    )
    assert no_vt.mode == "queue_to_host"
    assert no_vt.max_concurrent_chunks == 0
    assert no_vt.use_bg_continued_processing is False
    assert no_vt.reason == "no_videotoolbox"

    dyn_int: Any = 1
    for call in (
        lambda: evaluate_ios_chunk_export_policy(
            available_memory_bytes=-1, width=1280, height=720, has_videotoolbox=True
        ),
        lambda: evaluate_ios_chunk_export_policy(
            available_memory_bytes=True, width=1280, height=720, has_videotoolbox=True
        ),
        lambda: evaluate_ios_chunk_export_policy(
            available_memory_bytes=IOS_MIN_MEMORY_720P_BYTES,
            width=0,
            height=720,
            has_videotoolbox=True,
        ),
        lambda: evaluate_ios_chunk_export_policy(
            available_memory_bytes=IOS_MIN_MEMORY_720P_BYTES,
            width=1280,
            height=720,
            has_videotoolbox=dyn_int,
        ),
    ):
        with pytest.raises(CodedValueError) as exc:
            call()
        assert exc.value.code == "invalid_arguments"


# ---------------------------------------------------------------------------
# Section 4: Social clip export & sidecar metadata
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("captions_format", ["none", "burned_in", "srt", "vtt"])
def test_plan_social_clip_export_valid_and_deep_copy(captions_format: Any) -> None:
    long_id = "A" + "b_1-" * 19 + "xyz"
    assert len(long_id) == 80
    plan = plan_social_clip_export(
        clip_id=long_id,
        preset_id="social_vertical",
        duration_sec=32.5,
        master_audio_sha256=_SHA_A,
        subplan_hash=_SHA_B,
        encoder=_OPENH264,
        captions_format=captions_format,
    )
    assert isinstance(plan, SocialClipExportPlan)
    assert plan.video_relpath == f"export/clips/{long_id}.mp4"
    assert plan.sidecar_relpath == f"export/clips/{long_id}.json"
    assert plan.sidecar["schema_version"] == 1
    assert plan.sidecar["aspect"] == "9:16"
    assert plan.sidecar["width"] == 1080
    assert plan.sidecar["height"] == 1920
    assert plan.sidecar["captions_format"] == captions_format

    d = plan.to_dict()
    d["sidecar"]["encoder"]["codec"] = "mutated"
    assert plan.sidecar["encoder"]["codec"] == "h264"

    single_char = plan_social_clip_export(
        clip_id="x",
        preset_id="youtube_4k",
        duration_sec=10.0,
        master_audio_sha256=_SHA_A,
        subplan_hash=_SHA_B,
        encoder=_HW_H264,
    )
    assert single_char.video_relpath == "export/clips/x.mp4"


@pytest.mark.parametrize(
    "bad_clip_id",
    ["", "-lead", "_lead", "../x", "a/b", "a\\b", "a b", "a\x00b", "a" * 81],
)
def test_plan_social_clip_export_rejects_bad_clip_id(bad_clip_id: str) -> None:
    with pytest.raises(CodedValueError) as exc:
        plan_social_clip_export(
            clip_id=bad_clip_id,
            preset_id="social_square",
            duration_sec=15.0,
            master_audio_sha256=_SHA_A,
            subplan_hash=_SHA_B,
            encoder=_HW_H264,
        )
    assert exc.value.code == "invalid_arguments"


def test_plan_social_clip_export_validation() -> None:
    dyn_cap: Any = "ass"
    for call in (
        lambda: plan_social_clip_export(
            clip_id="clip1",
            preset_id="youtube_4k",
            duration_sec=10.0,
            master_audio_sha256=_SHA_A,
            subplan_hash=_SHA_B,
            encoder=_OPENH264,
        ),
        lambda: plan_social_clip_export(
            clip_id="clip1",
            preset_id="social_portrait",
            duration_sec=0.0,
            master_audio_sha256=_SHA_A,
            subplan_hash=_SHA_B,
            encoder=_HW_H264,
        ),
        lambda: plan_social_clip_export(
            clip_id="clip1",
            preset_id="social_portrait",
            duration_sec=10.0,
            master_audio_sha256="short",
            subplan_hash=_SHA_B,
            encoder=_HW_H264,
        ),
        lambda: plan_social_clip_export(
            clip_id="clip1",
            preset_id="social_portrait",
            duration_sec=10.0,
            master_audio_sha256=_SHA_A,
            subplan_hash=_SHA_B,
            encoder=_HW_H264,
            captions_format=dyn_cap,
        ),
    ):
        with pytest.raises(CodedValueError) as exc:
            call()
        assert exc.value.code == "invalid_arguments"


# ---------------------------------------------------------------------------
# Section 5: Deliver readiness gate
# ---------------------------------------------------------------------------


def test_evaluate_video_deliver_readiness_states_and_validation() -> None:
    hw_probe = _probe("hw", "h264_videotoolbox", ("h264_videotoolbox",))
    sw_probe = _probe("openh264", "libopenh264", ("libopenh264",))
    none_probe = _probe("none", None, ())

    ready = evaluate_video_deliver_readiness(
        master_audio_present=True,
        encoder_probe=hw_probe,
        unsynced_cameras=0,
        missing_media_count=0,
        available_disk_bytes=1200,
        estimated_output_bytes=800,
        estimated_cache_bytes=200,
        disk_headroom_multiplier=1.2,
    )
    assert isinstance(ready, DeliverReadinessRow)
    assert ready.status == "ready"
    assert ready.blockers == ()
    assert ready.warnings == ()
    assert ready.required_disk_bytes == 1200
    assert ready.encoder_tier == "hw"
    assert ready.to_dict()["status"] == "ready"

    warn = evaluate_video_deliver_readiness(
        master_audio_present=True,
        encoder_probe=sw_probe,
        unsynced_cameras=0,
        missing_media_count=0,
        available_disk_bytes=1_100,
        estimated_output_bytes=1_000,
        disk_headroom_multiplier=1.2,
    )
    assert warn.status == "warning"
    assert len(warn.warnings) == 2
    assert warn.blockers == ()

    # Exact integer arithmetic for large byte sizes (no float precision loss at 2**60 + 1)
    huge = (1 << 60) + 1
    exact = evaluate_video_deliver_readiness(
        master_audio_present=True,
        encoder_probe=hw_probe,
        unsynced_cameras=0,
        missing_media_count=0,
        available_disk_bytes=huge,
        estimated_output_bytes=huge,
        disk_headroom_multiplier=1.0,
    )
    assert exact.status == "ready"
    assert exact.required_disk_bytes == huge

    # Blockers override warnings and accumulate all failing conditions
    blocked = evaluate_video_deliver_readiness(
        master_audio_present=False,
        encoder_probe=none_probe,
        unsynced_cameras=1,
        missing_media_count=3,
        available_disk_bytes=500,
        estimated_output_bytes=1_000,
        estimated_cache_bytes=100,
        disk_headroom_multiplier=1.0,
    )
    assert blocked.status == "blocked"
    assert len(blocked.blockers) == 5
    assert blocked.warnings == ()
    assert blocked.required_disk_bytes == 1100

    # Validation & GPL refusal & forged probe.tier
    dyn_str: Any = "yes"
    bad_tier: Any = "bogus"
    for call in (
        lambda: evaluate_video_deliver_readiness(
            master_audio_present=dyn_str,
            encoder_probe=hw_probe,
            unsynced_cameras=0,
            missing_media_count=0,
            available_disk_bytes=1000,
            estimated_output_bytes=100,
        ),
        lambda: evaluate_video_deliver_readiness(
            master_audio_present=True,
            encoder_probe=_probe(bad_tier, "h264_videotoolbox", ("h264_videotoolbox",)),
            unsynced_cameras=0,
            missing_media_count=0,
            available_disk_bytes=1000,
            estimated_output_bytes=100,
        ),
        lambda: evaluate_video_deliver_readiness(
            master_audio_present=True,
            encoder_probe=_probe("hw", "libx264", ("libx264",)),
            unsynced_cameras=0,
            missing_media_count=0,
            available_disk_bytes=1000,
            estimated_output_bytes=100,
        ),
        lambda: evaluate_video_deliver_readiness(
            master_audio_present=True,
            encoder_probe=hw_probe,
            unsynced_cameras=-1,
            missing_media_count=0,
            available_disk_bytes=1000,
            estimated_output_bytes=100,
        ),
        lambda: evaluate_video_deliver_readiness(
            master_audio_present=True,
            encoder_probe=hw_probe,
            unsynced_cameras=0,
            missing_media_count=0,
            available_disk_bytes=1000,
            estimated_output_bytes=100,
            disk_headroom_multiplier=0.9,
        ),
        lambda: evaluate_video_deliver_readiness(
            master_audio_present=True,
            encoder_probe=hw_probe,
            unsynced_cameras=0,
            missing_media_count=0,
            available_disk_bytes=1000,
            estimated_output_bytes=100,
            disk_headroom_multiplier=float("inf"),
        ),
    ):
        with pytest.raises(CodedValueError) as exc:
            call()
        assert exc.value.code == "invalid_arguments"
