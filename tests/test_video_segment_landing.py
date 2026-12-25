"""Tests for pure video segment landing and multi-rung continuity (#6108)."""

from __future__ import annotations

import json
import math
from typing import Any

import pytest

from podcast_mcp.engines.video_segment_landing import (
    CONTINUITY_GAP_EPSILON_SEC,
    DEFAULT_SEGMENT_DURATION_SEC,
    CameraMediaDescriptor,
    CameraSyncRow,
    ContinuitySpan,
    SegmentLandingInput,
    SegmentLandingPlan,
    SegmentLedgerAnchor,
    SegmentReconcileResult,
    TakeContinuityPlan,
    build_take_continuity_plan,
    derive_segment_media_id,
    plan_segment_landing,
    reconcile_landed_segments,
)
from podcast_mcp.util.coded_error import CodedValueError

_SHA_A = "a" * 64
_SHA_B = "b" * 64
_SHA_C = "c" * 64
_SHA_D = "d" * 64


def _make_input(
    *,
    take_id: str = "take-001",
    participant_id: str = "guest-alice",
    camera_id: str = "cam-main",
    segment_index: int = 0,
    rung_id: str = "4k30",
    width: int = 3840,
    height: int = 2160,
    fps: float = 30.0,
    start_session_sec: float = 0.0,
    duration_sec: float = DEFAULT_SEGMENT_DURATION_SEC,
    durable_bytes: int = 500_000_000,
    sha256: str = _SHA_A,
    quick_fp: str = "qfp-0001",
    lead_source_id: str = "lead_audio",
    ledger_anchors: tuple[SegmentLedgerAnchor, ...] = (),
) -> SegmentLandingInput:
    return SegmentLandingInput(
        take_id=take_id,
        participant_id=participant_id,
        camera_id=camera_id,
        segment_index=segment_index,
        rung_id=rung_id,
        width=width,
        height=height,
        fps=fps,
        start_session_sec=start_session_sec,
        duration_sec=duration_sec,
        durable_bytes=durable_bytes,
        sha256=sha256,
        quick_fp=quick_fp,
        lead_source_id=lead_source_id,
        ledger_anchors=ledger_anchors,
    )


class TestConstantsAndMediaId:
    def test_constants(self) -> None:
        assert DEFAULT_SEGMENT_DURATION_SEC == 300.0
        assert CONTINUITY_GAP_EPSILON_SEC == 1e-3

    def test_derive_segment_media_id_deterministic_and_normalized(self) -> None:
        id_lower = derive_segment_media_id("take-1", "cam-1", 0, _SHA_A)
        id_upper = derive_segment_media_id(" take-1 ", " cam-1 ", 0, _SHA_A.upper())
        id_other_idx = derive_segment_media_id("take-1", "cam-1", 1, _SHA_A)
        id_other_cam = derive_segment_media_id("take-1", "cam-2", 0, _SHA_A)
        assert id_lower == id_upper
        assert id_lower.startswith("camseg-")
        assert len(id_lower) == len("camseg-") + 16
        assert id_lower != id_other_idx
        assert id_lower != id_other_cam

    @pytest.mark.parametrize(
        ("take_id", "camera_id", "segment_index", "sha256"),
        [
            ("", "cam-1", 0, _SHA_A),
            ("   ", "cam-1", 0, _SHA_A),
            ("take\x001", "cam-1", 0, _SHA_A),
            ("take\x7f1", "cam-1", 0, _SHA_A),
            ("take\x851", "cam-1", 0, _SHA_A),
            (123, "cam-1", 0, _SHA_A),
            ("take-1", "", 0, _SHA_A),
            ("take-1", "cam-1", -1, _SHA_A),
            ("take-1", "cam-1", True, _SHA_A),
            ("take-1", "cam-1", 0, "a" * 63),
            ("take-1", "cam-1", 0, "g" * 64),
            ("take-1", "cam-1", 0, f"{_SHA_A}\n"),
            ("take-1", "cam-1", 0, 42),
        ],
    )
    def test_derive_segment_media_id_rejects_bad_inputs(
        self, take_id: Any, camera_id: Any, segment_index: Any, sha256: Any
    ) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            derive_segment_media_id(take_id, camera_id, segment_index, sha256)
        assert exc_info.value.code == "invalid_arguments"


class TestPlanSegmentLanding:
    def test_plan_with_ledger_anchors_computes_median_and_sorts(self) -> None:
        anchors = (
            SegmentLedgerAnchor(media_pts_sec=20.0, lead_sec=25.5),  # offset +5.5
            SegmentLedgerAnchor(media_pts_sec=0.0, lead_sec=5.0),  # offset +5.0
            SegmentLedgerAnchor(media_pts_sec=10.0, lead_sec=15.2),  # offset +5.2
        )
        item = _make_input(
            sha256=_SHA_A.upper(),
            start_session_sec=5.0,
            ledger_anchors=anchors,
        )
        plan = plan_segment_landing(item)
        assert isinstance(plan, SegmentLandingPlan)
        assert plan.remux_required is False
        assert plan.media.remux_required is False
        assert plan.media.sha256 == _SHA_A
        assert plan.media.media_id == derive_segment_media_id("take-001", "cam-main", 0, _SHA_A)
        assert plan.sync.media_id == plan.media.media_id
        assert plan.sync.method == "ledger"
        assert plan.sync.confidence == 10.0
        assert plan.sync.status == "synced"
        assert plan.sync.offset_sec == pytest.approx(5.2)
        assert [a.media_pts_sec for a in plan.sync.anchors] == [0.0, 10.0, 20.0]

        payload = json.dumps({"input": item.to_dict(), "plan": plan.to_dict()})
        assert "camseg-" in payload

    def test_plan_with_even_ledger_anchors_and_negative_lead(self) -> None:
        anchors = (
            SegmentLedgerAnchor(media_pts_sec=1.0, lead_sec=-1.0),  # offset -2.0
            SegmentLedgerAnchor(media_pts_sec=2.0, lead_sec=4.0),  # offset +2.0 -> median 0.0
        )
        plan = plan_segment_landing(_make_input(start_session_sec=-0.0, ledger_anchors=anchors))
        assert plan.sync.offset_sec == 0.0
        assert math.copysign(1.0, plan.sync.offset_sec) == 1.0
        assert math.copysign(1.0, plan.media.start_session_sec) == 1.0

    def test_plan_without_ledger_anchors_uses_session_clock_fallback(self) -> None:
        plan = plan_segment_landing(_make_input(segment_index=2, start_session_sec=600.0))
        assert plan.remux_required is False
        assert plan.sync.method == "session_clock"
        assert plan.sync.confidence == 3.0
        assert plan.sync.status == "synced"
        assert plan.sync.offset_sec == 600.0
        assert plan.sync.anchors == (SegmentLedgerAnchor(media_pts_sec=0.0, lead_sec=600.0),)

    def test_plan_rejects_non_input(self) -> None:
        bad: Any = {"take_id": "t"}
        with pytest.raises(CodedValueError) as exc_info:
            plan_segment_landing(bad)
        assert exc_info.value.code == "invalid_arguments"

    @pytest.mark.parametrize(
        "overrides",
        [
            {"take_id": ""},
            {"participant_id": "bad\x1fname"},
            {"camera_id": "bad\x9fname"},
            {"segment_index": -1},
            {"segment_index": False},
            {"rung_id": "   "},
            {"width": 0},
            {"width": True},
            {"height": -1080},
            {"fps": 0.0},
            {"fps": -30.0},
            {"fps": float("nan")},
            {"fps": float("inf")},
            {"fps": True},
            {"fps": 10**400},
            {"fps": "30"},
            {"start_session_sec": -0.1},
            {"start_session_sec": float("nan")},
            {"duration_sec": 0.0},
            {"duration_sec": float("-inf")},
            {"durable_bytes": 0},
            {"durable_bytes": True},
            {"sha256": "deadbeef"},
            {"quick_fp": ""},
            {"quick_fp": "bad fp"},
            {"quick_fp": "../escape"},
            {"quick_fp": "qfp\n"},
            {"quick_fp": "a" * 129},
            {"quick_fp": 999},
            {"lead_source_id": ""},
            {"ledger_anchors": "not-a-seq"},
            {"ledger_anchors": b"bytes"},
            {"ledger_anchors": ("not-an-anchor",)},
            {"ledger_anchors": (SegmentLedgerAnchor(media_pts_sec=-0.1, lead_sec=0.0),)},
            {"ledger_anchors": (SegmentLedgerAnchor(media_pts_sec=0.0, lead_sec=float("inf")),)},
            {"ledger_anchors": (SegmentLedgerAnchor(media_pts_sec=1e308, lead_sec=-1e308),)},
        ],
    )
    def test_plan_rejects_invalid_fields(self, overrides: dict[str, Any]) -> None:
        item = _make_input(**overrides)
        with pytest.raises(CodedValueError) as exc_info:
            plan_segment_landing(item)
        assert exc_info.value.code == "invalid_arguments"


class TestReconcileLandedSegments:
    def test_out_of_order_and_idempotent_dedup(self) -> None:
        existing_seg0 = plan_segment_landing(
            _make_input(segment_index=0, start_session_sec=0.0, sha256=_SHA_A)
        )
        incoming = [
            _make_input(segment_index=2, start_session_sec=600.0, sha256=_SHA_C),
            _make_input(segment_index=0, start_session_sec=0.0, sha256=_SHA_A.upper()),
            _make_input(segment_index=2, start_session_sec=600.0, sha256=_SHA_C),
        ]
        res = reconcile_landed_segments([existing_seg0], incoming, expected_segment_count=4)
        assert isinstance(res, SegmentReconcileResult)
        assert [p.media.segment_index for p in res.newly_landed] == [2]
        assert list(res.landed_by_segment.keys()) == [0, 2]
        assert res.deduplicated_media_ids == (
            existing_seg0.media.media_id,
            res.newly_landed[0].media.media_id,
        )
        assert res.missing_segment_indices == (1, 3)
        assert json.dumps(res.to_dict())

    def test_empty_reconcile_with_and_without_expected_count(self) -> None:
        empty = reconcile_landed_segments([], [])
        assert empty.newly_landed == ()
        assert empty.deduplicated_media_ids == ()
        assert empty.landed_by_segment == {}
        assert empty.missing_segment_indices == ()

        expected = reconcile_landed_segments([], [], expected_segment_count=3)
        assert expected.missing_segment_indices == (0, 1, 2)

    def test_duplicate_identical_existing_plan_is_tolerated(self) -> None:
        seg0 = plan_segment_landing(_make_input(segment_index=0, sha256=_SHA_A))
        res = reconcile_landed_segments([seg0, seg0], [])
        assert list(res.landed_by_segment.keys()) == [0]
        assert res.missing_segment_indices == ()

    def test_conflicting_sha256_in_incoming_raises_conflict(self) -> None:
        seg0 = plan_segment_landing(_make_input(segment_index=0, sha256=_SHA_A))
        with pytest.raises(CodedValueError) as exc_info:
            reconcile_landed_segments([seg0], [_make_input(segment_index=0, sha256=_SHA_B)])
        assert exc_info.value.code == "conflict"

    def test_conflicting_existing_duplicates_raise_conflict(self) -> None:
        seg0_a = plan_segment_landing(_make_input(segment_index=0, sha256=_SHA_A))
        seg0_b = plan_segment_landing(_make_input(segment_index=0, sha256=_SHA_B))
        with pytest.raises(CodedValueError) as exc_info:
            reconcile_landed_segments([seg0_a, seg0_b], [])
        assert exc_info.value.code == "conflict"

        # Same SHA-256 but mismatched media_id in existing also conflicts.
        alt_media = CameraMediaDescriptor(
            **{**seg0_a.media.to_dict(), "media_id": "camseg-custom01"}
        )
        alt_sync = CameraSyncRow(
            media_id="camseg-custom01",
            lead_source_id=seg0_a.sync.lead_source_id,
            offset_sec=seg0_a.sync.offset_sec,
            method=seg0_a.sync.method,
            confidence=seg0_a.sync.confidence,
            status=seg0_a.sync.status,
            anchors=seg0_a.sync.anchors,
        )
        alt_plan = SegmentLandingPlan(media=alt_media, sync=alt_sync, remux_required=False)
        with pytest.raises(CodedValueError) as exc_info2:
            reconcile_landed_segments([seg0_a, alt_plan], [])
        assert exc_info2.value.code == "conflict"

    def test_multi_camera_or_multi_take_scope_rejected(self) -> None:
        seg_cam1 = plan_segment_landing(_make_input(camera_id="cam-1", segment_index=0))
        with pytest.raises(CodedValueError) as exc_info:
            reconcile_landed_segments(
                [seg_cam1],
                [_make_input(camera_id="cam-2", segment_index=1, start_session_sec=300.0)],
            )
        assert exc_info.value.code == "invalid_arguments"

    def test_reconcile_validates_container_and_existing_plan_structure(self) -> None:
        seg0 = plan_segment_landing(_make_input(segment_index=0))
        bad_str: Any = "bad"
        bad_bytes: Any = b"bad"
        bad_list: Any = ["not-a-plan"]

        with pytest.raises(CodedValueError):
            reconcile_landed_segments(bad_str, [])
        with pytest.raises(CodedValueError):
            reconcile_landed_segments([], bad_bytes)
        with pytest.raises(CodedValueError):
            reconcile_landed_segments([], [], expected_segment_count=0)
        with pytest.raises(CodedValueError):
            reconcile_landed_segments(bad_list, [])
        with pytest.raises(CodedValueError):
            reconcile_landed_segments(
                [SegmentLandingPlan(media=seg0.media, sync=seg0.sync, remux_required=True)],
                [],
            )
        with pytest.raises(CodedValueError):
            reconcile_landed_segments(
                [SegmentLandingPlan(media=bad_str, sync=seg0.sync, remux_required=False)],
                [],
            )
        bad_media = CameraMediaDescriptor(**{**seg0.media.to_dict(), "remux_required": True})
        with pytest.raises(CodedValueError):
            reconcile_landed_segments(
                [SegmentLandingPlan(media=bad_media, sync=seg0.sync, remux_required=False)],
                [],
            )
        with pytest.raises(CodedValueError):
            reconcile_landed_segments(
                [SegmentLandingPlan(media=seg0.media, sync=bad_str, remux_required=False)],
                [],
            )
        mismatched_sync = CameraSyncRow(
            media_id="camseg-wrong",
            lead_source_id="lead_audio",
            offset_sec=0.0,
            method="ledger",
            confidence=10.0,
            status="synced",
            anchors=(),
        )
        with pytest.raises(CodedValueError):
            reconcile_landed_segments(
                [SegmentLandingPlan(media=seg0.media, sync=mismatched_sync, remux_required=False)],
                [],
            )
        bad_method: Any = "audio"
        bad_method_sync = CameraSyncRow(
            media_id=seg0.media.media_id,
            lead_source_id="lead_audio",
            offset_sec=0.0,
            method=bad_method,
            confidence=10.0,
            status="synced",
            anchors=(),
        )
        with pytest.raises(CodedValueError):
            reconcile_landed_segments(
                [SegmentLandingPlan(media=seg0.media, sync=bad_method_sync, remux_required=False)],
                [],
            )
        bad_status: Any = "pending"
        bad_status_sync = CameraSyncRow(
            media_id=seg0.media.media_id,
            lead_source_id="lead_audio",
            offset_sec=0.0,
            method="ledger",
            confidence=10.0,
            status=bad_status,
            anchors=(),
        )
        with pytest.raises(CodedValueError):
            reconcile_landed_segments(
                [SegmentLandingPlan(media=seg0.media, sync=bad_status_sync, remux_required=False)],
                [],
            )


class TestTakeContinuityPlan:
    def test_multi_rung_ladder_seamless_and_out_of_order(self) -> None:
        seg0 = plan_segment_landing(
            _make_input(
                segment_index=0,
                rung_id="4k30",
                width=3840,
                height=2160,
                fps=30.0,
                start_session_sec=0.0,
                duration_sec=300.0,
                sha256=_SHA_A,
            )
        )
        seg1 = plan_segment_landing(
            _make_input(
                segment_index=1,
                rung_id="1080p30",
                width=1920,
                height=1080,
                fps=30.0,
                start_session_sec=300.0,
                duration_sec=300.0,
                sha256=_SHA_B,
            )
        )
        seg2 = plan_segment_landing(
            _make_input(
                segment_index=2,
                rung_id="720p30",
                width=1280,
                height=720,
                fps=30.0,
                start_session_sec=600.0,
                duration_sec=300.0,
                sha256=_SHA_C,
            )
        )
        seg3 = plan_segment_landing(
            _make_input(
                segment_index=3,
                rung_id="360p30",
                width=640,
                height=360,
                fps=30.0,
                start_session_sec=900.0,
                duration_sec=180.0,
                sha256=_SHA_D,
            )
        )
        # Pass out-of-order to confirm sorting by segment_index.
        plan = build_take_continuity_plan([seg3, seg1, seg0, seg2], expected_segment_count=4)
        assert isinstance(plan, TakeContinuityPlan)
        assert plan.take_id == "take-001"
        assert plan.camera_id == "cam-main"
        assert plan.remux_required is False
        assert plan.rung_sequence == ("4k30", "1080p30", "720p30", "360p30")
        assert plan.rung_transition_count == 3
        assert [s.is_rung_transition for s in plan.spans] == [False, True, True, True]
        assert [s.gap_before_sec for s in plan.spans] == [0.0, 0.0, 0.0, 0.0]
        assert plan.missing_segment_indices == ()
        assert plan.has_gaps is False
        assert plan.total_playable_duration_sec == pytest.approx(1080.0)
        assert isinstance(plan.spans[0], ContinuitySpan)
        assert json.dumps(plan.to_dict())

    def test_gap_tolerance_missing_segments_and_fps_transition(self) -> None:
        seg0 = plan_segment_landing(
            _make_input(
                segment_index=0,
                rung_id="1080p",
                width=1920,
                height=1080,
                fps=30.0,
                start_session_sec=0.0,
                duration_sec=300.0,
                sha256=_SHA_A,
            )
        )
        # 0.5 ms jitter within 1 ms epsilon -> contiguous, same rung, same fps.
        seg1 = plan_segment_landing(
            _make_input(
                segment_index=1,
                rung_id="1080p",
                width=1920,
                height=1080,
                fps=30.0,
                start_session_sec=300.0005,
                duration_sec=300.0,
                sha256=_SHA_B,
            )
        )
        # 2.5 s real gap + fps change (30 -> 24) with same rung_id/resolution.
        seg2 = plan_segment_landing(
            _make_input(
                segment_index=2,
                rung_id="1080p",
                width=1920,
                height=1080,
                fps=24.0,
                start_session_sec=602.5005,
                duration_sec=100.0,
                sha256=_SHA_C,
            )
        )
        plan = build_take_continuity_plan([seg0, seg1, seg2], expected_segment_count=4)
        assert plan.spans[1].gap_before_sec == 0.0
        assert plan.spans[1].is_rung_transition is False
        assert plan.spans[2].gap_before_sec == pytest.approx(2.5)
        assert plan.spans[2].is_rung_transition is True
        assert plan.missing_segment_indices == (3,)
        assert plan.has_gaps is True
        assert plan.rung_transition_count == 1

    def test_small_overlap_within_epsilon_allowed_large_overlap_rejected(self) -> None:
        seg0 = plan_segment_landing(
            _make_input(segment_index=0, start_session_sec=0.0, duration_sec=300.0, sha256=_SHA_A)
        )
        seg1_ok = plan_segment_landing(
            _make_input(
                segment_index=1, start_session_sec=299.9995, duration_sec=300.0, sha256=_SHA_B
            )
        )
        plan = build_take_continuity_plan([seg0, seg1_ok])
        assert plan.spans[1].gap_before_sec == 0.0
        assert plan.has_gaps is False

        seg1_overlap = plan_segment_landing(
            _make_input(segment_index=1, start_session_sec=299.5, duration_sec=300.0, sha256=_SHA_B)
        )
        with pytest.raises(CodedValueError) as exc_info:
            build_take_continuity_plan([seg0, seg1_overlap])
        assert exc_info.value.code == "conflict"

    @pytest.mark.parametrize("early", [0.0005, 0.01, 0.2])
    def test_a_segment_that_runs_a_little_into_the_next_ends_there(self, early: float) -> None:
        inputs = [
            _make_input(segment_index=0, start_session_sec=0.0, duration_sec=300.0, sha256=_SHA_A),
            _make_input(
                segment_index=1, start_session_sec=300.0 - early, duration_sec=10.0, sha256=_SHA_B
            ),
        ]
        plan = build_take_continuity_plan([plan_segment_landing(item) for item in inputs])
        ends = [(span.timeline_start_sec, span.timeline_end_sec) for span in plan.spans]
        assert ends == [(0.0, 300.0 - early), (300.0 - early, pytest.approx(310.0 - early))]
        assert plan.total_playable_duration_sec == pytest.approx(310.0 - early)
        assert not plan.has_gaps

    @pytest.mark.parametrize("start", [4.95, 5.0])
    def test_a_segment_starts_after_a_very_short_one(self, start: float) -> None:
        short = _make_input(segment_index=0, start_session_sec=5.0, duration_sec=0.1, sha256=_SHA_A)
        before = _make_input(segment_index=1, start_session_sec=start, sha256=_SHA_B)
        with pytest.raises(CodedValueError, match="overlaps"):
            build_take_continuity_plan([plan_segment_landing(item) for item in (short, before)])

    def test_continuity_error_cases(self) -> None:
        seg0 = plan_segment_landing(_make_input(segment_index=0, sha256=_SHA_A))
        with pytest.raises(CodedValueError) as exc_empty:
            build_take_continuity_plan([])
        assert exc_empty.value.code == "invalid_arguments"

        bad_seq: Any = "bad"
        with pytest.raises(CodedValueError):
            build_take_continuity_plan(bad_seq)

        with pytest.raises(CodedValueError) as exc_dup:
            build_take_continuity_plan([seg0, seg0])
        assert exc_dup.value.code == "conflict"

        seg_other_take = plan_segment_landing(
            _make_input(take_id="take-002", segment_index=1, start_session_sec=300.0)
        )
        with pytest.raises(CodedValueError) as exc_scope:
            build_take_continuity_plan([seg0, seg_other_take])
        assert exc_scope.value.code == "invalid_arguments"

        with pytest.raises(CodedValueError):
            build_take_continuity_plan([seg0], gap_epsilon_sec=-0.01)

        seg_inf_end = plan_segment_landing(
            _make_input(segment_index=0, start_session_sec=1e308, duration_sec=1e308)
        )
        with pytest.raises(CodedValueError) as exc_inf:
            build_take_continuity_plan([seg_inf_end])
        assert exc_inf.value.code == "invalid_arguments"


def test_extreme_float_median_overflow_rejected() -> None:
    huge = 1e308
    item_med = _make_input(
        segment_index=0,
        ledger_anchors=(SegmentLedgerAnchor(0.0, huge), SegmentLedgerAnchor(1.0, huge)),
    )
    with pytest.raises(CodedValueError) as exc_med:
        plan_segment_landing(item_med)
    assert exc_med.value.code == "invalid_arguments"
