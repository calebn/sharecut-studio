from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.edits.silence_islands import SilenceIsland
from podcast_mcp.engines.waveform_pyramid import wait_pyramid_jobs
from podcast_mcp.gui.server import create_app
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import AnalysisService


def test_waveform_snap_window_returns_ticks(minimal_project, sample_wav):
    from podcast_mcp.services.document import EpisodeService

    ws = ProjectWorkspace.open(minimal_project)
    EpisodeService(ws).add_track("host", str(sample_wav), speaker="Host")
    wait_pyramid_jobs()
    with patch.object(
        AnalysisService,
        "preview_inaudible_cut",
        return_value={"start": 1.01, "end": 1.2, "mode": "word"},
    ):
        out = AnalysisService(ws).waveform_snap_window(
            track_id="host",
            start=1.0,
            end=1.3,
            timeline=False,
        )
    assert out["ticks"]
    assert out["end"] - out["start"] <= 2.0 + 1e-9
    focused = AnalysisService(ws).waveform_snap_window(
        track_id="host",
        start=0.0,
        end=10.0,
        timeline=False,
        focus=8.0,
    )
    assert focused["start"] == pytest.approx(7.0)
    assert focused["end"] == pytest.approx(9.0)
    # Ticks round to 1 µs: 20 µs apart stays two ticks (at 48,000 px/s that
    # is about a pixel); sub-µs noise still merges.
    with patch.object(
        AnalysisService,
        "preview_inaudible_cut",
        return_value={"start": 1.01002, "end": 1.0100204, "mode": "word"},
    ):
        fine = AnalysisService(ws).waveform_snap_window(
            track_id="host", start=1.0, end=1.3, timeline=False
        )
    assert fine["ticks"] == [1.01002]
    with patch.object(
        AnalysisService,
        "preview_inaudible_cut",
        return_value={"start": 1.01, "end": 1.01002, "mode": "word"},
    ):
        apart = AnalysisService(ws).waveform_snap_window(
            track_id="host", start=1.0, end=1.3, timeline=False
        )
    assert apart["ticks"] == [1.01, 1.01002]


def test_waveform_snap_window_island_ticks_keep_microseconds(minimal_project, sample_wav):
    from podcast_mcp.services.document import EpisodeService

    ws = ProjectWorkspace.open(minimal_project)
    EpisodeService(ws).add_track("host", str(sample_wav), speaker="Host")
    wait_pyramid_jobs()
    # Midpoint 1.050007: to_dict() serializes 1.05, but the tick keeps 1 µs.
    island = SilenceIsland(start=1.000002, end=1.100012)
    with (
        patch.object(
            AnalysisService,
            "preview_inaudible_cut",
            return_value={"start": 1.2, "end": 1.25, "mode": "word"},
        ),
        patch("podcast_mcp.services.document.analysis.timeline_floor_hops", return_value=[]),
        patch(
            "podcast_mcp.services.document.analysis.silence_islands_from_hops",
            return_value=[island],
        ),
    ):
        out = AnalysisService(ws).waveform_snap_window(
            track_id="host", start=1.0, end=1.3, timeline=True
        )
    assert out["islands"][0]["midpoint"] == 1.05
    assert 1.05 not in out["ticks"]
    assert any(t == pytest.approx(1.050007, abs=1e-9) for t in out["ticks"])


def test_waveform_snap_window_swaps_tiny_span_and_skips_errors(minimal_project, sample_wav):
    from podcast_mcp.services.document import EpisodeService

    ws = ProjectWorkspace.open(minimal_project)
    EpisodeService(ws).add_track("host", str(sample_wav), speaker="Host")
    wait_pyramid_jobs()
    swapped = AnalysisService(ws).waveform_snap_window(
        track_id="host",
        start=1.3,
        end=1.0,
        timeline=False,
    )
    assert swapped["start"] == pytest.approx(1.0)
    assert swapped["end"] == pytest.approx(1.3)
    tiny = AnalysisService(ws).waveform_snap_window(
        track_id="host",
        start=1.0,
        end=1.01,
        timeline=False,
    )
    assert tiny["start"] == pytest.approx(1.0)
    assert tiny["end"] == pytest.approx(1.05)
    with patch.object(AnalysisService, "preview_inaudible_cut", side_effect=RuntimeError("nope")):
        skipped = AnalysisService(ws).waveform_snap_window(
            track_id="host",
            start=1.0,
            end=1.3,
            timeline=False,
        )
    assert skipped["preview"] is None
    island = SilenceIsland(start=1.0, end=1.2)
    with (
        patch.object(
            AnalysisService,
            "preview_inaudible_cut",
            return_value={"start": 1.01, "end": 1.2, "mode": "word"},
        ),
        patch("podcast_mcp.services.document.analysis.timeline_floor_hops", return_value=[]),
        patch(
            "podcast_mcp.services.document.analysis.silence_islands_from_hops",
            return_value=[island],
        ),
    ):
        timed = AnalysisService(ws).waveform_snap_window(
            track_id="host",
            start=1.0,
            end=1.3,
            timeline=True,
        )
    assert timed["islands"] == [{"start": 1.0, "end": 1.2, "duration": 0.2, "midpoint": 1.1}]
    assert 1.1 in timed["ticks"]
    with patch(
        "podcast_mcp.services.document.analysis.timeline_floor_hops",
        side_effect=RuntimeError("hops"),
    ):
        hop_fail = AnalysisService(ws).waveform_snap_window(
            track_id="host",
            start=1.0,
            end=1.3,
            timeline=True,
        )
    assert hop_fail["islands"] == []


def test_api_audio_etag(minimal_project, sample_wav):
    pytest.importorskip("fastapi")
    from podcast_mcp.services.document import EpisodeService

    ws = ProjectWorkspace.open(minimal_project)
    EpisodeService(ws).add_track("guest", str(sample_wav), speaker="G")
    wait_pyramid_jobs()
    client = TestClient(create_app())
    res = client.get(
        "/api/audio",
        params={
            "path": str(minimal_project),
            "kind": "raw",
            "track_id": "guest",
        },
    )
    assert res.status_code == 200
    assert "etag" in {k.lower() for k in res.headers}
    assert "must-revalidate" in res.headers.get("cache-control", "").lower()
    etag = res.headers.get("etag")
    assert etag
    not_mod = client.get(
        "/api/audio",
        params={
            "path": str(minimal_project),
            "kind": "raw",
            "track_id": "guest",
        },
        headers={"If-None-Match": etag},
    )
    assert not_mod.status_code == 304
    stale = client.get(
        "/api/audio",
        params={
            "path": str(minimal_project),
            "kind": "raw",
            "track_id": "guest",
        },
        headers={"If-None-Match": '"nope"'},
    )
    assert stale.status_code == 200


def test_api_waveform_snap_route(minimal_project, sample_wav):
    pytest.importorskip("fastapi")
    from podcast_mcp.services.document import EpisodeService

    ws = ProjectWorkspace.open(minimal_project)
    EpisodeService(ws).add_track("host", str(sample_wav), speaker="Host")
    wait_pyramid_jobs()
    client = TestClient(create_app())
    with patch(
        "podcast_mcp.services.document.analysis.AnalysisService.preview_inaudible_cut",
        return_value={
            "track_id": "host",
            "timeline_mode": False,
            "start": 0.1,
            "end": 0.2,
            "mode": "waveform_only",
            "shifted_start_ms": 0.0,
            "shifted_end_ms": 0.0,
            "confidence": 0.5,
            "details": {"strategy": "waveform"},
        },
    ):
        res = client.get(
            "/api/waveform-snap",
            params={
                "path": str(minimal_project),
                "track_id": "host",
                "start": 0.0,
                "end": 0.4,
            },
        )
    assert res.status_code == 200
    body = res.json()
    assert "ticks" in body
