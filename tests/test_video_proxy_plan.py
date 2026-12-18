"""Tests for pure proxy, sprite, full-res still & audience-scoped manifest planner (VID-07, #6097)."""

from __future__ import annotations

import math
from typing import Any

import pytest

from podcast_mcp.engines.video_proxy_plan import (
    PROXY_TIER_SPECS,
    RELAY_MAX_SEGMENT_BYTES,
    ManifestSegment,
    ManifestSpriteEntry,
    ManifestStillEntry,
    ProxyTier,
    build_video_manifest,
    compute_proxy_dimensions,
    estimate_max_segment_bytes,
    plan_full_res_still,
    plan_proxy_build_queue,
    plan_sprite_sheets,
    validate_relative_asset_key,
)
from podcast_mcp.util.coded_error import CodedValueError

_FP = "ab12cd34ef56"
_SHA_A = "a" * 64
_SHA_B = "b" * 64
_SHA_C = "c" * 64


class TestProxyTiersAndDimensions:
    def test_540p_and_360p_worst_case_budgets_hold(self) -> None:
        s540 = PROXY_TIER_SPECS["proxy_540p"]
        s360 = PROXY_TIER_SPECS["proxy_360p"]
        s1080 = PROXY_TIER_SPECS["proxy_1080p_local"]

        assert s540.max_height == 540
        assert s540.target_bitrate_bps == 2_000_000
        assert s540.maxrate_bps == 2_400_000
        assert s540.max_segment_bytes == RELAY_MAX_SEGMENT_BYTES
        assert estimate_max_segment_bytes(s540) <= RELAY_MAX_SEGMENT_BYTES

        assert s360.max_height == 360
        assert s360.target_bitrate_bps <= 900_000
        assert s360.maxrate_bps <= 1_050_000
        ten_min_bytes = estimate_max_segment_bytes(s360, segment_duration_sec=600.0)
        assert ten_min_bytes < 80 * 1024 * 1024

        assert s1080.local_only is True
        assert s1080.on_demand is True

    @pytest.mark.parametrize(
        ("src_w", "src_h", "tier", "expected"),
        [
            (3840, 2160, "proxy_540p", (960, 540)),
            (3840, 2160, "proxy_360p", (640, 360)),
            (3840, 2160, "proxy_1080p_local", (1920, 1080)),
            (640, 360, "proxy_540p", (640, 360)),  # never upscale
            (1080, 1920, "proxy_540p", (304, 540)),
            (1921, 1081, "proxy_1080p_local", (1920, 1080)),  # even alignment
        ],
    )
    def test_compute_proxy_dimensions_even_and_never_upscales(
        self, src_w: int, src_h: int, tier: Any, expected: tuple[int, int]
    ) -> None:
        w, h = compute_proxy_dimensions(src_w, src_h, tier)
        assert (w, h) == expected
        assert w % 2 == 0 and h % 2 == 0
        assert w <= src_w and h <= src_h


class TestSpriteSheetsAndBuildQueue:
    def test_sprite_sheet_grid_matches_filmstrip_tile_coordinates(self) -> None:
        grid = plan_sprite_sheets(
            _FP, 15.0, interval_sec=2.0, tile_width=160, tile_height=90, cols=3, rows=2
        )
        assert grid.total_tiles == 8
        assert len(grid.sheets) == 2
        s0, s1 = grid.sheets
        assert s0.asset_key == "sprites/sheet_0000.jpg"
        assert (s0.width, s0.height) == (480, 180)
        assert len(s0.tiles) == 6
        assert s0.tiles[5].col == 2 and s0.tiles[5].row == 1
        assert (s0.tiles[5].src_x, s0.tiles[5].src_y) == (320, 90)
        assert s0.tiles[5].source_sec == pytest.approx(10.0)

        assert s1.asset_key == "sprites/sheet_0001.jpg"
        assert len(s1.tiles) == 2
        assert s1.tiles[0].sprite_index == 6
        assert (s1.tiles[0].col, s1.tiles[0].row) == (0, 0)
        assert (s1.tiles[0].src_x, s1.tiles[0].src_y) == (0, 0)
        assert s1.tiles[1].source_sec == pytest.approx(14.0)

    def test_build_queue_schedules_sprites_first_then_outward_proxies_and_skips_cached(
        self,
    ) -> None:
        jobs = plan_proxy_build_queue(
            _FP,
            50.0,
            playhead_sec=22.0,  # segment index 2 of 0..4
            tiers=("proxy_540p",),
            include_1080p_local=True,
            sprite_interval_sec=5.0,
            sprite_cols=2,
            sprite_rows=2,
            cached_keys=(k for k in ("proxies/540p/seg_00002.mp4",)),  # generator-safe
        )
        priorities = [j.priority for j in jobs]
        assert priorities == sorted(priorities)
        assert jobs[0].kind == "sprite_sheet" and jobs[0].priority == 0

        p540 = [j for j in jobs if j.tier == "proxy_540p"]
        assert [j.index for j in p540] == [3, 1, 4, 0]  # 2 skipped, outward from 2
        assert all(j.priority == 1 for j in p540)

        p1080 = [j for j in jobs if j.tier == "proxy_1080p_local"]
        assert [j.index for j in p1080] == [2, 3, 1, 4, 0]
        assert all(j.priority == 2 for j in p1080)


class TestFullResStillAndManifest:
    def test_plan_full_res_still_aligns_to_frame_grid_and_checks_budget(self) -> None:
        plan = plan_full_res_still(
            _FP,
            10.017,
            duration_sec=60.0,
            fps=30.0,
            source_width=3840,
            source_height=2160,
            max_budget_ms=250.0,
            estimated_decode_ms=140.0,
        )
        assert plan.width == 3840 and plan.height == 2160
        assert plan.pts_ms == 10033  # round(10.017 * 30)=301 -> 301/30=10.0333s
        assert plan.asset_key == "stills/still_0000010033.jpg"
        assert plan.within_budget is True

        slow = plan_full_res_still(
            _FP,
            5.0,
            duration_sec=60.0,
            fps=24.0,
            source_width=3840,
            source_height=2160,
            max_budget_ms=100.0,
            estimated_decode_ms=180.0,
        )
        assert slow.within_budget is False

    def test_audience_scoped_manifest_strips_1080p_and_host_hints_on_share_and_bucket(
        self,
    ) -> None:
        seg_540 = ManifestSegment(0, 0.0, 10.0, _SHA_A, 2_500_000, "proxies/540p/seg_00000.mp4")
        seg_360 = ManifestSegment(0, 0.0, 10.0, _SHA_B, 900_000, "proxies/360p/seg_00000.mp4")
        seg_1080 = ManifestSegment(0, 0.0, 10.0, _SHA_C, 7_500_000, "proxies/1080p/seg_00000.mp4")
        sp = ManifestSpriteEntry(0, _SHA_A, 48_000, "sprites/sheet_0000.jpg")
        st = ManifestStillEntry(1000, _SHA_B, 220_000, "stills/still_0000001000.jpg")

        tiers: dict[ProxyTier, tuple[ManifestSegment, ...]] = {
            "proxy_540p": (seg_540,),
            "proxy_360p": (seg_360,),
            "proxy_1080p_local": (seg_1080,),
        }
        host_m = build_video_manifest(
            "host",
            _FP,
            10.0,
            segments_by_tier=tiers,
            sprites=(sp,),
            stills=(st,),
            host_media_hint="camera-a-card-01",
        )
        share_m = build_video_manifest(
            "share",
            _FP,
            10.0,
            segments_by_tier=tiers,
            sprites=(sp,),
            stills=(st,),
            host_media_hint="camera-a-card-01",
        )
        bucket_m = build_video_manifest(
            "bucket",
            _FP,
            10.0,
            segments_by_tier=tiers,
            sprites=(sp,),
            stills=(st,),
            host_media_hint="camera-a-card-01",
        )

        assert "proxy_1080p_local" in host_m.tiers
        assert host_m.to_dict()["host_media_hint"] == "camera-a-card-01"

        for non_host in (share_m, bucket_m):
            assert "proxy_1080p_local" not in non_host.tiers
            assert set(non_host.tiers) == {"proxy_540p", "proxy_360p"}
            assert "host_media_hint" not in non_host.to_dict()
            assert len(non_host.manifest_version) == 64

        assert host_m.manifest_version != share_m.manifest_version
        assert share_m.manifest_version != bucket_m.manifest_version
        share_repeat = build_video_manifest(
            "share", _FP, 10.0, segments_by_tier=tiers, sprites=(sp,), stills=(st,)
        )
        assert share_m.manifest_version == share_repeat.manifest_version

    def test_manifest_rejects_oversized_540p_segment_and_unsafe_asset_keys(self) -> None:
        too_big = ManifestSegment(
            0, 0.0, 10.0, _SHA_A, RELAY_MAX_SEGMENT_BYTES + 1, "proxies/540p/seg_00000.mp4"
        )
        with pytest.raises(CodedValueError) as exc:
            build_video_manifest("share", _FP, 10.0, segments_by_tier={"proxy_540p": (too_big,)})
        assert exc.value.code == "invalid_arguments"

    @pytest.mark.parametrize(
        "bad_key",
        [
            "",
            "/etc/passwd",
            "../raw/cam.mov",
            "proxies/../raw/cam.mov",
            "proxies/%2e%2e/raw/cam.mov",
            "proxies/540p\\seg.mp4",
            "file:///media/cam.mov",
            "http://example.com/a.mp4",
            "proxies/540p/seg_00000.mp4\n",
            "proxies/540p/\x00seg.mp4",
        ],
    )
    def test_validate_relative_asset_key_rejects_traversal_and_schemes(self, bad_key: str) -> None:
        with pytest.raises(CodedValueError) as exc:
            validate_relative_asset_key(bad_key)
        assert exc.value.code == "invalid_arguments"

    @pytest.mark.parametrize(
        "factory",
        [
            lambda: plan_sprite_sheets("bad\nfp123456", 10.0),
            lambda: plan_sprite_sheets(_FP, math.nan),
            lambda: compute_proxy_dimensions(True, 1080, "proxy_540p"),
            lambda: ManifestSegment(0, 0.0, 10.0, _SHA_A + "\n", 100, "proxies/540p/seg.mp4"),
            lambda: plan_full_res_still(
                _FP, 70.0, duration_sec=60.0, fps=30.0, source_width=1920, source_height=1080
            ),
        ],
    )
    def test_invalid_inputs_and_trailing_newlines_raise_coded_error(self, factory: Any) -> None:
        with pytest.raises(CodedValueError) as exc:
            factory()
        assert exc.value.code == "invalid_arguments"
