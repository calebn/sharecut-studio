"""Tests for pure video overlays, lower thirds, brand template & ripple engine (VID-18, #6092)."""

from __future__ import annotations

import math
from typing import Any

import pytest

from podcast_mcp.engines.video_overlays import (
    BrandTemplate,
    LowerThirdContent,
    MediaOverlayContent,
    TimelineCut,
    TimelineInsert,
    VideoOverlay,
    add_overlay,
    build_speaker_lower_third,
    compute_overlay_alpha,
    enforce_phone_single_row,
    move_overlay,
    overlays_digest,
    plan_overlay_frame,
    remove_overlay,
    resolve_overlay_rect,
    ripple_overlays,
    trim_overlay,
)
from podcast_mcp.engines.video_reframe import ASPECT_RATIO_VALUES, AspectRatio
from podcast_mcp.util.coded_error import CodedValueError


def _broll(
    oid: str,
    start: float,
    end: float,
    *,
    row: int = 0,
    src_start: float = 0.0,
    asset: str = "broll-1",
    opacity: float = 1.0,
) -> VideoOverlay:
    return VideoOverlay(
        overlay_id=oid,
        kind="broll",
        row=row,
        start_sec=start,
        end_sec=end,
        content=MediaOverlayContent(
            asset_id=asset, source_start_sec=src_start, opacity=opacity, mute_audio=True
        ),
    )


def _still(
    oid: str, start: float, end: float, *, row: int = 0, asset: str = "slide-1"
) -> VideoOverlay:
    return VideoOverlay(
        overlay_id=oid,
        kind="still",
        row=row,
        start_sec=start,
        end_sec=end,
        content=MediaOverlayContent(asset_id=asset, source_start_sec=0.0, fit_mode="contain"),
    )


class TestModelsAndBrandTemplate:
    def test_build_speaker_lower_third_uses_template_and_sanitizes_id(self) -> None:
        tpl = BrandTemplate(
            name="Morning Show",
            font_family="Plus Jakarta Sans",
            primary_color="#ff5500",
            lower_third_duration_sec=5.0,
        )
        assert tpl.primary_color == "#FF5500"
        lt = build_speaker_lower_third(
            "host/alice",
            "Alice Rivera",
            "Host",
            start_sec=12.5,
            template=tpl,
        )
        assert lt.kind == "lower_third"
        assert lt.overlay_id == "lt-host-alice-12500"
        assert lt.start_sec == pytest.approx(12.5)
        assert lt.end_sec == pytest.approx(17.5)
        assert isinstance(lt.content, LowerThirdContent)
        assert lt.content.display_name == "Alice Rivera"

    def test_broll_defaults_to_mute_audio_and_enforces_kind_content_contracts(self) -> None:
        media = MediaOverlayContent(asset_id="clip-1")
        assert media.mute_audio is True
        with pytest.raises(CodedValueError) as exc:
            VideoOverlay("bad-1", "lower_third", 0, 0.0, 2.0, media)
        assert exc.value.code == "invalid_arguments"
        with pytest.raises(CodedValueError) as exc:
            VideoOverlay(
                "bad-2",
                "still",
                0,
                0.0,
                2.0,
                MediaOverlayContent(asset_id="img", source_start_sec=1.5),
            )
        assert exc.value.code == "invalid_arguments"

    @pytest.mark.parametrize(
        "factory",
        [
            lambda: BrandTemplate(primary_color="red"),
            lambda: BrandTemplate(font_family="Inter\nEvil"),
            lambda: BrandTemplate(name="Title\x00Null"),
            lambda: BrandTemplate(background_opacity=1.2),
            lambda: LowerThirdContent("sp", "Name\r\nBad"),
            lambda: MediaOverlayContent("a", opacity=0.0),
            lambda: MediaOverlayContent("a", opacity=math.nan),
            lambda: VideoOverlay(
                "v", "broll", True, 0.0, 1.0, MediaOverlayContent("a")
            ),  # bool row
            lambda: VideoOverlay("v", "broll", 0, 2.0, 1.0, MediaOverlayContent("a")),
        ],
    )
    def test_invalid_inputs_raise_coded_value_error(self, factory: Any) -> None:
        with pytest.raises(CodedValueError) as exc:
            factory()
        assert exc.value.code == "invalid_arguments"


class TestLayoutGeometryAndFramePlanning:
    @pytest.mark.parametrize("aspect", tuple(ASPECT_RATIO_VALUES))
    def test_all_four_aspects_produce_even_in_bounds_rects(self, aspect: AspectRatio) -> None:
        dims = {
            "16:9": (1920, 1080),
            "9:16": (1080, 1920),
            "1:1": (1080, 1080),
            "4:5": (1080, 1350),
        }
        cw, ch = dims[aspect]
        for align in ("left", "center", "right"):
            lt_rect = resolve_overlay_rect(
                "lower_third", aspect=aspect, canvas_width=cw, canvas_height=ch, alignment=align
            )
            assert lt_rect.x % 2 == 0 and lt_rect.y % 2 == 0
            assert lt_rect.width % 2 == 0 and lt_rect.height % 2 == 0
            assert lt_rect.x >= 0 and lt_rect.y >= 0
            assert lt_rect.x + lt_rect.width <= cw
            assert lt_rect.y + lt_rect.height <= ch

        contain = resolve_overlay_rect(
            "still",
            aspect=aspect,
            canvas_width=cw,
            canvas_height=ch,
            fit_mode="contain",
            source_width=3840,
            source_height=2160,
        )
        cover = resolve_overlay_rect(
            "broll", aspect=aspect, canvas_width=cw, canvas_height=ch, fit_mode="cover"
        )
        assert cover.width == cw and cover.height == ch
        assert contain.width <= cw and contain.height <= ch
        assert contain.width % 2 == 0 and contain.height % 2 == 0

    def test_vertical_9_16_lower_third_clears_social_chrome_and_4k_scales(self) -> None:
        r_hd = resolve_overlay_rect(
            "lower_third", aspect="9:16", canvas_width=1080, canvas_height=1920
        )
        bottom_clearance = 1920 - (r_hd.y + r_hd.height)
        assert bottom_clearance / 1920 >= 0.28

        r_4k = resolve_overlay_rect(
            "lower_third", aspect="9:16", canvas_width=2160, canvas_height=3840
        )
        assert r_4k.width == pytest.approx(r_hd.width * 2, abs=4)
        assert r_4k.height == pytest.approx(r_hd.height * 2, abs=4)

    def test_plan_overlay_frame_z_order_and_fade_alpha(self) -> None:
        b = _broll("b1", 1.0, 5.0, row=0, opacity=0.8)
        lt = build_speaker_lower_third(
            "alice", "Alice", start_sec=1.0, duration_sec=4.0, overlay_id="lt1", row=1
        )
        s = _still("s1", 5.0, 8.0, row=0)

        frame_mid = plan_overlay_frame(
            (lt, b, s), 2.5, aspect="16:9", canvas_width=1920, canvas_height=1080
        )
        assert [r.overlay.overlay_id for r in frame_mid] == ["b1", "lt1"]
        assert [r.z_index for r in frame_mid] == [0, 1]
        assert frame_mid[0].alpha == pytest.approx(0.8)
        assert frame_mid[1].alpha == pytest.approx(1.0)

        # Fade-in midpoint & short trimmed fade clamping
        assert compute_overlay_alpha(lt, 1.125) == pytest.approx(0.5)
        assert compute_overlay_alpha(lt, 4.875) == pytest.approx(0.5)
        assert compute_overlay_alpha(lt, 5.0) == 0.0  # half-open end boundary

        short_lt = build_speaker_lower_third(
            "bob", "Bob", start_sec=0.0, duration_sec=0.2, fade_sec=0.25
        )
        assert 0.0 < compute_overlay_alpha(short_lt, 0.1) <= 1.0


class TestCrudAndPhoneSingleRow:
    def test_add_move_trim_remove_and_overlap_guard(self) -> None:
        o1 = _broll("o1", 0.0, 4.0, row=0, src_start=10.0)
        o2 = _still("o2", 6.0, 9.0, row=0)
        items = add_overlay((), o1)
        items = add_overlay(items, o2)
        assert [o.overlay_id for o in items] == ["o1", "o2"]

        # Reject overlap on same row
        with pytest.raises(CodedValueError):
            add_overlay(items, _still("o3", 3.5, 5.0, row=0))

        # Move preserves duration
        moved = move_overlay(items, "o2", new_start_sec=4.0)
        assert next(o for o in moved if o.overlay_id == "o2").end_sec == pytest.approx(7.0)

        # Leading-edge trim advances b-roll source_start_sec
        trimmed = trim_overlay(moved, "o1", new_start_sec=1.5, new_end_sec=3.5)
        o1_trimmed = next(o for o in trimmed if o.overlay_id == "o1")
        assert isinstance(o1_trimmed.content, MediaOverlayContent)
        assert o1_trimmed.content.source_start_sec == pytest.approx(11.5)

        # Remove works and rejects missing ID
        after_rm = remove_overlay(trimmed, "o1")
        assert [o.overlay_id for o in after_rm] == ["o2"]
        with pytest.raises(CodedValueError):
            remove_overlay(after_rm, "missing-id")

    def test_enforce_phone_single_row_projects_or_rejects_conflicts(self) -> None:
        r0 = _broll("r0", 0.0, 4.0, row=0)
        r1_ok = _still("r1_ok", 5.0, 8.0, row=1)
        r1_conflict = _still("r1_conflict", 2.0, 5.0, row=1)

        projected = enforce_phone_single_row((r0, r1_ok))
        assert all(o.row == 0 for o in projected)
        assert [o.overlay_id for o in projected] == ["r0", "r1_ok"]

        with pytest.raises(CodedValueError):
            enforce_phone_single_row((r0, r1_conflict))
        dropped = enforce_phone_single_row((r0, r1_conflict), drop_conflicts=True)
        assert [o.overlay_id for o in dropped] == ["r0"]

        with pytest.raises(CodedValueError):
            add_overlay((), r1_ok, max_rows=1)


class TestRippleRemapAndDigest:
    def test_ripple_single_cut_handles_before_after_inside_and_partial_overlaps(self) -> None:
        before = _broll("before", 0.0, 4.0, row=0)
        inside = _still("inside", 5.5, 8.0, row=0)
        after = _broll("after", 12.0, 16.0, row=0, src_start=2.0)
        tail_overlap = _still("tail", 3.0, 7.0, row=1)
        head_overlap = _broll("head", 8.0, 14.0, row=2, src_start=5.0)
        spanning = _still("span", 2.0, 15.0, row=3)
        tiny_remnant = _still("tiny", 4.98, 7.0, row=4)

        res = ripple_overlays(
            (before, inside, after, tail_overlap, head_overlap, spanning, tiny_remnant),
            (TimelineCut(5.0, 10.0),),
            min_duration_sec=0.05,
        )
        assert set(res.removed_ids) == {"inside", "tiny"}
        by_id = {o.overlay_id: o for o in res.overlays}
        assert (by_id["before"].start_sec, by_id["before"].end_sec) == (0.0, 4.0)
        assert (by_id["after"].start_sec, by_id["after"].end_sec) == (7.0, 11.0)
        assert (by_id["tail"].start_sec, by_id["tail"].end_sec) == (3.0, 5.0)
        assert (by_id["head"].start_sec, by_id["head"].end_sec) == (5.0, 9.0)
        assert isinstance(by_id["head"].content, MediaOverlayContent)
        assert by_id["head"].content.source_start_sec == pytest.approx(7.0)  # +2.0s leading cut
        assert (by_id["span"].start_sec, by_id["span"].end_sec) == (2.0, 10.0)

    def test_ripple_batch_original_cuts_and_insertions(self) -> None:
        o1 = _broll("o1", 0.0, 3.0, row=0)
        o2 = _broll("o2", 6.0, 10.0, row=0)
        o3 = _broll("o3", 15.0, 20.0, row=0)

        batch = ripple_overlays(
            (o1, o2, o3),
            (TimelineCut(3.0, 5.0), TimelineCut(10.0, 13.0)),
            coordinate_space="original",
        )
        by_id = {o.overlay_id: o for o in batch.overlays}
        assert (by_id["o1"].start_sec, by_id["o1"].end_sec) == (0.0, 3.0)
        assert (by_id["o2"].start_sec, by_id["o2"].end_sec) == (4.0, 8.0)
        assert (by_id["o3"].start_sec, by_id["o3"].end_sec) == (10.0, 15.0)

        inserted = ripple_overlays(
            (o1, o2),
            (TimelineInsert(at_sec=7.0, delta_sec=2.0),),
        )
        ins_by_id = {o.overlay_id: o for o in inserted.overlays}
        assert (ins_by_id["o1"].start_sec, ins_by_id["o1"].end_sec) == (0.0, 3.0)
        assert (ins_by_id["o2"].start_sec, ins_by_id["o2"].end_sec) == (6.0, 12.0)

        with pytest.raises(CodedValueError):
            ripple_overlays(
                (o1,),
                (TimelineCut(2.0, 5.0), TimelineCut(4.0, 6.0)),
                coordinate_space="original",
            )

    def test_overlays_digest_is_deterministic_and_sensitive(self) -> None:
        tpl1 = BrandTemplate(primary_color="#1D4ED8")
        tpl2 = BrandTemplate(primary_color="#10B981")
        o1 = _broll("o1", 1.0, 4.0)
        o2 = build_speaker_lower_third("alice", "Alice", start_sec=5.0, template=tpl1)

        d1 = overlays_digest((o1, o2), tpl1, "16:9", 1920, 1080)
        d2 = overlays_digest((o2, o1), tpl1, "16:9", 1920, 1080)  # order-independent
        assert d1 == d2
        assert len(d1) == 64
        assert d1 != overlays_digest((o1, o2), tpl2, "16:9", 1920, 1080)
        assert d1 != overlays_digest((o1, o2), tpl1, "9:16", 1080, 1920)
        assert d1 != overlays_digest((o1,), tpl1, "16:9", 1920, 1080)
