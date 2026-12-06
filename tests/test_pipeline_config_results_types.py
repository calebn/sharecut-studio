from __future__ import annotations

from pathlib import Path
from types import MappingProxyType
from typing import Any, get_type_hints

import pytest

from podcast_mcp.services.jobs import JobManager
from podcast_mcp.services.pipeline import config as pc
from podcast_mcp.services.pipeline.config_results import (
    AnalyzeWorkingSetResult,
    ComponentStatuses,
    ConfigPayload,
    FfmpegStatus,
    PipelineTuning,
    Reason,
    ReportSummary,
    TrackRow,
)
from podcast_mcp.util import binaries


class _Pair:
    ffmpeg = "ffmpeg"
    ffprobe = "ffprobe"

    def __init__(self, *, in_process: bool, available: bool = True) -> None:
        self.is_in_process = in_process
        self._available = available

    def is_available(self) -> bool:
        return self._available


def _use_pair(monkeypatch: pytest.MonkeyPatch, pair: _Pair, problem: str | None = None) -> None:
    monkeypatch.setattr(binaries, "resolve_ffmpeg_pair", lambda **_kw: pair)
    monkeypatch.setattr(binaries, "in_process_problem", lambda: problem)


def _ffmpeg(monkeypatch: pytest.MonkeyPatch, pair: _Pair, problem: str | None = None):
    _use_pair(monkeypatch, pair, problem)
    return pc.component_status()["ffmpeg"]


def _project(tmp_path: Path) -> Path:
    proj = tmp_path / "ep.project.json"
    proj.write_text("{}", encoding="utf-8")
    return proj


def test_build_config_payload_key_order_matches_the_typed_dict(tmp_path) -> None:
    payload = pc.build_config_payload(_project(tmp_path))
    expected = [
        "defaults",
        "config",
        "enabled_steps",
        "unattended",
        "steps",
        "params",
        "components",
        "forced_alignment",
        "whisper_models",
        "step_names",
        "export_presets",
    ]
    assert list(payload) == expected
    assert set(get_type_hints(ConfigPayload)) == set(expected)
    assert ConfigPayload.__required_keys__ == set(expected)


def test_component_status_key_order_and_typed_keys() -> None:
    status = pc.component_status()
    assert list(status) == ["ffmpeg", "whisper", "rnnoise", "word-aligner"]
    assert set(get_type_hints(ComponentStatuses)) == set(status)
    assert FfmpegStatus.__required_keys__ == {"state"}
    assert FfmpegStatus.__optional_keys__ == {"path", "source", "hint"}


def test_ffmpeg_in_process_ok_has_state_then_source(monkeypatch) -> None:
    ffmpeg = _ffmpeg(monkeypatch, _Pair(in_process=True))
    assert list(ffmpeg) == ["state", "source"]
    assert ffmpeg["state"] == "installed"


def test_ffmpeg_in_process_problem_appends_hint(monkeypatch) -> None:
    ffmpeg = _ffmpeg(monkeypatch, _Pair(in_process=True, available=False), "not linked")
    assert list(ffmpeg) == ["state", "source", "hint"]
    assert ffmpeg["state"] == "missing"
    assert ffmpeg["hint"] == "not linked"


def test_ffmpeg_path_ok_has_state_then_path(monkeypatch) -> None:
    ffmpeg = _ffmpeg(monkeypatch, _Pair(in_process=False))
    assert list(ffmpeg) == ["state", "path"]
    assert ffmpeg["state"] == "installed"


def test_ffmpeg_path_missing_appends_hint(monkeypatch) -> None:
    ffmpeg = _ffmpeg(monkeypatch, _Pair(in_process=False, available=False))
    assert list(ffmpeg) == ["state", "path", "hint"]
    assert ffmpeg["state"] == "missing"
    assert "docs/setup.md" in ffmpeg["hint"]


def test_ffmpeg_resolution_error_has_state_then_hint(monkeypatch) -> None:
    def refuse(**_kw: Any) -> None:
        raise binaries.FFmpegPairResolutionError("no pair")

    monkeypatch.setattr(binaries, "resolve_ffmpeg_pair", refuse)
    ffmpeg = pc.component_status()["ffmpeg"]
    assert list(ffmpeg) == ["state", "hint"]
    assert ffmpeg == {"state": "missing", "hint": "no pair"}


def test_reason_key_order_with_and_without_a_track() -> None:
    bare = pc._reason("code", "message", {"a": 1})
    assert list(bare) == ["code", "message", "evidence"]
    tracked = pc._reason("code", "message", {"a": 1}, track_id="host")
    assert list(tracked) == ["code", "message", "evidence", "track_id"]
    assert tracked["track_id"] == "host"
    assert Reason.__required_keys__ == {"code", "message", "evidence"}
    assert Reason.__optional_keys__ == {"track_id", "suggested_skip_steps"}


def test_pre_aligned_reason_appends_suggested_skip_steps() -> None:
    reason = pc._reason("pre_aligned", "m", {}, suggested_skip_steps=["align_tracks"])
    assert list(reason) == ["code", "message", "evidence", "suggested_skip_steps"]
    assert reason["suggested_skip_steps"] == ["align_tracks"]
    both = pc._reason("x", "m", {}, track_id="t", suggested_skip_steps=["s"])
    assert list(both) == ["code", "message", "evidence", "track_id", "suggested_skip_steps"]


_ROW: dict[str, Any] = {
    "track_id": "host",
    "health": {
        "noise_floor_db": -60.0,
        "peak_level_db": -3.0,
        "rms_level_db": -20.0,
        "flat_factor": 0.0,
        "dynamic_range_db": 30.0,
        "hum": {"hum_detected": True},
    },
    "gate_analysis": {"risk": "low", "issues": []},
    "bleed_ratio": 0.1,
}


def test_track_row_requires_only_track_id() -> None:
    assert TrackRow.__required_keys__ == {"track_id"}
    assert "digital_silence_fraction" in TrackRow.__optional_keys__
    assert "digital_silence_skipped" in TrackRow.__optional_keys__


def test_track_evidence_key_order_and_annotation_coverage() -> None:
    row = pc._track_evidence(_ROW)
    assert list(row) == [
        "track_id",
        "noise_floor_db",
        "peak_level_db",
        "rms_level_db",
        "flat_factor",
        "dynamic_range_db",
        "hum_detected",
        "gate_risk",
        "gate_issue_count",
        "bleed_ratio",
    ]
    assert set(row) <= set(TrackRow.__annotations__)
    assert set(row) <= set(get_type_hints(TrackRow))


@pytest.fixture
def tuning_inputs(monkeypatch: pytest.MonkeyPatch) -> None:
    from podcast_mcp.edits import conversation_align

    monkeypatch.setattr(conversation_align, "equal_duration_dialogue", lambda _project: None)
    monkeypatch.setattr(
        pc,
        "_measure_analyze_inputs",
        lambda *_a, **_kw: (
            {"tracks": [_ROW]},
            {"host": (Path("host.wav"), 0.5)},
            {"guest": "missing_audio"},
        ),
    )


@pytest.mark.usefixtures("tuning_inputs")
def test_suggest_pipeline_tuning_shape_and_digital_silence_keys() -> None:
    result = pc.suggest_pipeline_tuning(object())
    assert list(result) == ["proposed_config", "patches", "reasons", "report_summary"]
    assert set(get_type_hints(PipelineTuning)) == set(result)
    summary = result["report_summary"]
    assert list(summary) == ["track_count", "reason_count", "tracks"]
    assert set(get_type_hints(ReportSummary)) == set(summary)
    host, guest = summary["tracks"]
    assert list(host)[-1] == "digital_silence_fraction"
    assert host["digital_silence_fraction"] == 0.5
    assert list(guest) == ["track_id", "digital_silence_fraction", "digital_silence_skipped"]
    hints = get_type_hints(TrackRow)
    for track in summary["tracks"]:
        assert set(track) <= set(hints)
    assert [r["code"] for r in result["reasons"]] == ["hum", "digital_silence"]


@pytest.fixture
def staged(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        pc,
        "suggest_pipeline_tuning",
        lambda project, *, base_config=None, cancel_check=None: {
            "proposed_config": {},
            "patches": {},
            "reasons": [],
            "report_summary": {"track_count": 0, "reason_count": 0, "tracks": []},
        },
    )
    return _project(tmp_path)


def test_analyze_working_set_without_apply_ends_at_applied(staged) -> None:
    result = pc.analyze_working_set(staged, object(), apply=False)
    assert list(result) == ["proposed_config", "patches", "reasons", "report_summary", "applied"]
    assert result["applied"] is False
    assert set(get_type_hints(AnalyzeWorkingSetResult)) == set(result) | {"config"}
    assert AnalyzeWorkingSetResult.__optional_keys__ == {"config"}


def test_analyze_working_set_with_apply_appends_config_last(staged) -> None:
    result = pc.analyze_working_set(staged, object(), apply=True)
    assert list(result) == [
        "proposed_config",
        "patches",
        "reasons",
        "report_summary",
        "applied",
        "config",
    ]
    assert result["applied"] is True
    assert list(result["config"]) == list(get_type_hints(ConfigPayload))


def test_analyze_job_result_is_a_plain_dict(staged, monkeypatch, minimal_project) -> None:
    frozen = MappingProxyType(
        {"proposed_config": {}, "patches": {}, "reasons": [], "report_summary": {}, "applied": True}
    )
    monkeypatch.setattr(
        "podcast_mcp.services.pipeline.analyze_working_set",
        lambda project_path, project, *, apply, cancel_check=None: frozen,
    )
    mgr = JobManager()
    job = mgr.start_analyze(Path(minimal_project), apply=True)
    mgr.wait(job, timeout=5)
    assert job.status == "ok"
    assert type(job.result) is dict
    assert list(job.result) == list(frozen)


def test_config_supplies_one_catalogue_for_deliver_and_range_export(tmp_path) -> None:
    payload = pc.build_config_payload(_project(tmp_path))
    catalogue = payload["export_presets"]
    assert {row["key"] for row in catalogue["deliver"]} == {"wav", "mp3", "m4a", "flac"}
    assert {row["key"] for row in catalogue["bounce"]} == {"wav", "mp3", "m4a"}
    deliver = {row["key"]: row for row in catalogue["deliver"]}
    bounce = {row["key"]: row for row in catalogue["bounce"]}
    assert deliver["mp3"]["spec"]["bitrate_kbps"] == 128
    assert bounce["mp3"]["spec"]["bitrate_kbps"] == 192
    assert deliver["m4a"]["spec"] == bounce["m4a"]["spec"]
