from __future__ import annotations

import pytest

from podcast_mcp.edits import edit_impact_report
from podcast_mcp.edits.edit_impact import ImpactKind, record_impact
from podcast_mcp.models import AppliedEditRecord, EpisodeProject, ProjectMeta
from podcast_mcp.services.collaboration.guest_insight_ops import _frozen_edit_impact_report


def _record(
    *,
    tracks=("host",),
    start=1.0,
    end=3.0,
    operation="approve_edits",
    **params,
) -> AppliedEditRecord:
    return AppliedEditRecord(
        id="alog_x",
        applied_at="2026-01-01T00:00:00Z",
        operation=operation,
        track_ids=list(tracks),
        timeline_start=start,
        timeline_end=end,
        params=params,
    )


def _impact(record: AppliedEditRecord):
    impact = record_impact(record)
    assert impact is not None
    return impact


def test_padded_cut_net_is_span_minus_pad():
    impact = _impact(_record(replace_gap_sec=0.4, loss_sec=1.6))
    assert impact.kind is ImpactKind.CUT
    assert impact.span_sec == pytest.approx(2.0)
    assert impact.pad_sec == pytest.approx(0.4)
    assert impact.net_sec == pytest.approx(1.6)
    assert impact.net_track_sec("host") == pytest.approx(1.6)


@pytest.mark.parametrize("params", [{"replace_gap_sec": None}, {}])
def test_unpadded_cut_net_equals_span(params):
    impact = _impact(_record(**params))
    assert impact.pad_sec == 0.0
    assert impact.net_sec == pytest.approx(2.0)


def test_pad_larger_than_span_clamps_net_at_zero():
    impact = _impact(_record(replace_gap_sec=2.5))
    assert impact.net_sec == 0.0
    assert impact.net_track_sec("host") == 0.0


def test_two_track_cut_subtracts_pad_once_per_track_and_once_for_union():
    impact = _impact(
        _record(
            tracks=("host", "guest"),
            replace_gap_sec=0.4,
            cut_spans={"host": [(1.0, 3.0)], "guest": [(1.0, 3.0)]},
        )
    )
    assert impact.span_sec == pytest.approx(2.0)
    assert impact.net_sec == pytest.approx(1.6)
    assert impact.net_track_sec("host") == pytest.approx(1.6)
    assert impact.net_track_sec("guest") == pytest.approx(1.6)


def test_multi_span_cut_subtracts_pad_once_per_record():
    impact = _impact(_record(replace_gap_sec=0.4, cut_spans={"host": [(1.0, 2.0), (5.0, 6.0)]}))
    assert impact.span_sec == pytest.approx(2.0)
    assert impact.net_sec == pytest.approx(1.6)
    assert impact.net_track_sec("host") == pytest.approx(1.6)


def test_mute_has_no_pad_and_no_net_shortening():
    impact = _impact(_record(mute=True, replace_gap_sec=0.4))
    assert impact.kind is ImpactKind.MUTE
    assert impact.pad_sec == 0.0
    assert impact.net_sec == 0.0


def test_a_cut_that_leaves_a_gap_saves_no_time():
    exact = _impact(
        _record(
            replace_gap_sec=0.4,
            exact_range={"track_ids": ["host"], "intervals": [{"start": 1.0, "end": 3.0}]},
        )
    )
    track = _impact(_record(replace_gap_sec=0.4, scope="track"))
    punch = _impact(_record(operation="punch_delete", scope="track"))
    clips = _impact(_record(operation="delete_clips"))
    for impact in (exact, track, punch, clips):
        assert impact.kind is ImpactKind.CUT
        assert impact.pad_sec == 0.0
        assert impact.net_sec == impact.net_track_sec("host") == 0.0
        assert impact.shown_sec == pytest.approx(2.0)


@pytest.mark.parametrize(("line", "saved"), [(1.5, 0.5), (2.0, 0.0), (2.5, 0.0)])
def test_an_accepted_line_saves_what_it_is_shorter_by(line, saved):
    impact = _impact(_record(operation="ripple_delete", replace={"inserted_s": line}))
    assert impact.net_sec == impact.net_track_sec("host") == pytest.approx(saved)


def _padded(record_id: str, start: float, end: float, track: str = "host") -> AppliedEditRecord:
    return AppliedEditRecord(
        id=record_id,
        applied_at="2026-01-01T00:00:00Z",
        operation="approve_edits",
        decision_ids=["d1"],
        track_ids=[track],
        timeline_start=start,
        timeline_end=end,
        reason="r",
        params={"replace_gap_sec": 0.5},
    )


def test_edit_log_pad_counts_once_per_decision_group_in_host_and_guest_reports():
    records = [
        _padded("a", 1.0, 3.0),
        _padded("b", 5.0, 6.0, track="guest"),
        _record(mute=True, tracks=("guest",), start=8.0, end=9.0),
    ]
    project = EpisodeProject(meta=ProjectMeta(name="t", workspace_dir="w"))
    project.editorial.edit_log = records
    host = edit_impact_report(project)
    guest = _frozen_edit_impact_report(
        {"applied_edits": {"records": [r.model_dump(exclude={"applied_at"}) for r in records]}}
    )

    for report in (host, guest):
        assert report["applied_count"] == 3
        assert report["total_removed_sec"] == pytest.approx(1.5 + 1.0)
        assert report["by_track_sec"] == pytest.approx({"host": 1.5, "guest": 1.0})
        assert [
            (s["id"], s["track_id"], s["start"], s["end"], s["duration_sec"])
            for s in report["segments"]
        ] == [
            ("a", "host", 1.0, 3.0, pytest.approx(1.5)),
            ("b", "guest", 5.0, 6.0, pytest.approx(1.0)),
            ("alog_x", "guest", 8.0, 9.0, pytest.approx(1.0)),
        ]
        assert all(s["applied"] and not s["review_required"] for s in report["segments"])
