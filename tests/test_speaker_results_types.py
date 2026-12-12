"""The speaker service result TypedDicts describe the real wire dicts exactly."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, get_type_hints
from unittest.mock import patch

import pytest

from podcast_mcp.engines.speaker_id import MockSpeakerBackend, WindowScore, speaker_doctor
from podcast_mcp.engines.speaker_split import SpeakerAttribution, SpeakerTurn
from podcast_mcp.project.transcript_context import TranscriptContext
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.speaker import SpeakerService, _attribution_summary
from podcast_mcp.services.media.speaker_results import (
    AttributionSummary,
    CompareError,
    PairComparison,
    SpeakerCountSaved,
    SpeakerDoctor,
    SpeakerEnrollment,
)
from test_speaker_extended import _speaker_project

pytestmark = pytest.mark.unscoped_ok

_MOD = "podcast_mcp.services.media.speaker"


def _keys(typed: type) -> list[str]:
    return list(get_type_hints(typed))


def _service(tmp_path, sample_wav) -> SpeakerService:
    path, _ = _speaker_project(tmp_path, sample_wav)
    return SpeakerService(ProjectWorkspace.open(path))


def _score(track_id: str = "host") -> WindowScore:
    return WindowScore(
        track_id=track_id,
        start_sec=0.0,
        end_sec=1.0,
        scores={"host": 0.9},
        best_track_id="host",
        margin=0.5,
    )


def test_typed_dicts_are_total():
    for typed in (
        AttributionSummary,
        SpeakerDoctor,
        SpeakerCountSaved,
        SpeakerEnrollment,
        PairComparison,
        CompareError,
    ):
        assert typed.__optional_keys__ == frozenset()
        assert typed.__required_keys__ == frozenset(_keys(typed))


@pytest.mark.parametrize("backends", [[], ["ecapa-onnx"], ["ecapa-onnx", "mock"]])
def test_doctor_matches_the_engine_output_and_keys(tmp_path, sample_wav, backends):
    svc = _service(tmp_path, sample_wav)
    engine = {"available_backends": backends, "recommended": backends[0] if backends else None}
    with patch(f"{_MOD}.speaker_doctor", return_value=engine):
        static = SpeakerService.doctor_static()
        instance = svc.doctor()
    for result in (static, instance):
        assert type(result) is dict
        assert list(result) == _keys(SpeakerDoctor)
        assert list(result) == list(engine)
        assert result == engine
        assert json.loads(json.dumps(result)) == result


def test_doctor_matches_the_real_engine(tmp_path, sample_wav):
    svc = _service(tmp_path, sample_wav)
    engine = speaker_doctor()
    assert list(engine) == _keys(SpeakerDoctor)
    for result in (SpeakerService.doctor_static(), svc.doctor()):
        assert list(result) == list(engine)
        assert result == engine


def test_set_expected_speaker_count_keys_and_types(tmp_path, sample_wav):
    svc = _service(tmp_path, sample_wav)
    result = svc.set_expected_speaker_count(3, source="test")
    assert list(result) == _keys(SpeakerCountSaved)
    assert result["expected_speaker_count"] == 3
    assert type(result["expected_speaker_count"]) is int
    assert result["speaker_count_source"] == "test"
    assert type(result["saved_to"]) is str and result["saved_to"]
    assert json.loads(json.dumps(result)) == result
    assert svc.set_expected_speaker_count(2)["speaker_count_source"] == "user"


def _enroll_patches(backend: MockSpeakerBackend):
    return (
        patch(f"{_MOD}.load_transcript_context", return_value=TranscriptContext()),
        patch(f"{_MOD}.resolve_speaker_backend", return_value=backend),
    )


def test_enroll_track_keys(tmp_path, sample_wav):
    svc = _service(tmp_path, sample_wav)
    backend = MockSpeakerBackend()
    ctx_patch, backend_patch = _enroll_patches(backend)
    with (
        ctx_patch,
        backend_patch,
        patch(f"{_MOD}.enroll_track", return_value=SimpleNamespace(speaker_id="host")),
    ):
        result = svc.enroll(track_id="host")
    assert list(result) == _keys(SpeakerEnrollment)
    assert result == {"enrolled": ["host"], "backend": backend.name()}
    assert json.loads(json.dumps(result)) == result


def test_enroll_returns_profile_speaker_id_in_both_branches(tmp_path, sample_wav):
    svc = _service(tmp_path, sample_wav)
    backend = MockSpeakerBackend()
    ctx_patch, backend_patch = _enroll_patches(backend)
    with (
        ctx_patch,
        backend_patch,
        patch(f"{_MOD}.enroll_track", return_value=SimpleNamespace(speaker_id="HostSpeaker")),
    ):
        track_result = svc.enroll(track_id="host")
    assert track_result == {"enrolled": ["HostSpeaker"], "backend": backend.name()}

    ctx_patch2, backend_patch2 = _enroll_patches(backend)
    with (
        ctx_patch2,
        backend_patch2,
        patch(f"{_MOD}.enroll_segment", return_value=SimpleNamespace(speaker_id="SegmentSpeaker")),
    ):
        segment_result = svc.enroll(speaker_id="Ann", track_id="host", start_sec=0.0, end_sec=1.0)
    assert segment_result == {"enrolled": ["SegmentSpeaker"], "backend": backend.name()}


def test_enroll_segment_keys(tmp_path, sample_wav):
    svc = _service(tmp_path, sample_wav)
    backend = MockSpeakerBackend()
    ctx_patch, backend_patch = _enroll_patches(backend)
    with (
        ctx_patch,
        backend_patch,
        patch(f"{_MOD}.enroll_segment", return_value=SimpleNamespace(speaker_id="Ann")),
    ):
        result = svc.enroll(speaker_id="Ann", track_id="host", start_sec=0.0, end_sec=1.0)
    assert list(result) == _keys(SpeakerEnrollment)
    assert result == {"enrolled": ["Ann"], "backend": backend.name()}
    with (
        ctx_patch,
        backend_patch,
        patch(f"{_MOD}.enroll_segment", return_value=None),
    ):
        none = svc.enroll(speaker_id="Ann", track_id="host", start_sec=0.0, end_sec=1.0)
    assert list(none) == _keys(SpeakerEnrollment)
    assert none["enrolled"] == []


def test_compare_pair_success_keys(tmp_path, sample_wav):
    svc = _service(tmp_path, sample_wav)
    ctx_patch, backend_patch = _enroll_patches(MockSpeakerBackend())
    with ctx_patch, backend_patch, patch(f"{_MOD}.score_window", return_value=_score()):
        result: dict[str, Any] = dict(svc.compare_pair("host", 0.0, 1.0, "host", 1.0, 2.0))
    assert list(result) == _keys(PairComparison)
    assert result["same_speaker_likely"] is True
    assert result["window_a"] == _score().to_dict()
    assert result["window_b"] == _score().to_dict()
    assert json.loads(json.dumps(result)) == result


@pytest.mark.parametrize("scores", [[None, _score()], [_score(), None], [None, None]])
def test_compare_pair_error_shape(tmp_path, sample_wav, scores):
    svc = _service(tmp_path, sample_wav)
    ctx_patch, backend_patch = _enroll_patches(MockSpeakerBackend())
    with ctx_patch, backend_patch, patch(f"{_MOD}.score_window", side_effect=scores):
        result = svc.compare_pair("host", 0.0, 1.0, "host", 1.0, 2.0)
    assert list(result) == _keys(CompareError)
    assert set(result) != set(_keys(PairComparison))
    assert type(result["error"]) is str and result["error"]


def test_attribution_summary_matches_the_typed_dict():
    attribution = SpeakerAttribution(
        speaker_count=2,
        duration=10.0,
        turns=(
            SpeakerTurn(0.0, 4.0, (0,), 0.9),
            SpeakerTurn(4.0, 6.5, (1, 0), 0.3),
        ),
        backend="mock",
        method="cluster",
    )
    result = _attribution_summary(attribution, ["Ann", "Ben"])
    assert type(result) is dict
    assert list(result) == _keys(AttributionSummary)
    assert result == {
        "dry_run": True,
        "speakers": ["Ann", "Ben"],
        "method": "cluster",
        "backend": "mock",
        "turns": 2,
        "seconds_by_speaker": {"Ann": 4.0, "Ben": 2.5},
        "crosstalk_sec": 2.5,
        "low_confidence_sec": 2.5,
        "preview": [{"start_sec": 0.0, "end_sec": 5.0, "speakers": ["Ann"]}],
        "turn_details": [
            {
                "start_sec": 0.0,
                "end_sec": 4.0,
                "speakers": ["Ann"],
                "confidence": 0.9,
                "unsure": False,
                "overlapping": False,
                "timeline_spans": [{"start_s": 0.0, "end_s": 4.0}],
            },
            {
                "start_sec": 4.0,
                "end_sec": 6.5,
                "speakers": ["Ben", "Ann"],
                "confidence": 0.3,
                "unsure": True,
                "overlapping": True,
                "timeline_spans": [{"start_s": 4.0, "end_s": 6.5}],
            },
        ],
        "voice_clips": [
            {
                "speaker": "Ann",
                "start_sec": 0.0,
                "end_sec": 4.0,
                "confidence": 0.9,
                "timeline_spans": [{"start_s": 0.0, "end_s": 4.0}],
            },
            {
                "speaker": "Ben",
                "start_sec": 4.0,
                "end_sec": 6.5,
                "confidence": 0.3,
                "timeline_spans": [{"start_s": 4.0, "end_s": 6.5}],
            },
        ],
    }
    assert json.loads(json.dumps(result)) == result


@pytest.mark.parametrize(
    ("turns", "expected_counts"),
    [
        pytest.param(
            (
                SpeakerTurn(0.0, 3.0, (0,), 0.9),
                SpeakerTurn(3.0, 5.5, (1, 0), 0.8),
            ),
            {
                "turns": 2,
                "seconds_by_speaker": {"Ann": 3.0, "Ben": 2.5},
                "crosstalk_sec": 2.5,
                "preview": [{"start_sec": 0.0, "end_sec": 5.0, "speakers": ["Ann"]}],
                "turn_details": [
                    {
                        "start_sec": 0.0,
                        "end_sec": 3.0,
                        "speakers": ["Ann"],
                        "confidence": 0.9,
                        "unsure": False,
                        "overlapping": False,
                        "timeline_spans": [{"start_s": 0.0, "end_s": 3.0}],
                    },
                    {
                        "start_sec": 3.0,
                        "end_sec": 5.5,
                        "speakers": ["Ben", "Ann"],
                        "confidence": 0.8,
                        "unsure": False,
                        "overlapping": True,
                        "timeline_spans": [{"start_s": 3.0, "end_s": 5.5}],
                    },
                ],
                "voice_clips": [
                    {
                        "speaker": "Ann",
                        "start_sec": 0.0,
                        "end_sec": 3.0,
                        "confidence": 0.9,
                        "timeline_spans": [{"start_s": 0.0, "end_s": 3.0}],
                    },
                    {
                        "speaker": "Ben",
                        "start_sec": 3.0,
                        "end_sec": 5.5,
                        "confidence": 0.8,
                        "timeline_spans": [{"start_s": 3.0, "end_s": 5.5}],
                    },
                ],
            },
            id="turns-none-low-confidence",
        ),
        pytest.param(
            (),
            {
                "turns": 0,
                "seconds_by_speaker": {"Ann": 0.0, "Ben": 0.0},
                "crosstalk_sec": 0.0,
                "preview": [],
                "turn_details": [],
                "voice_clips": [],
            },
            id="zero-turns",
        ),
    ],
)
def test_attribution_summary_without_low_confidence_turns(turns, expected_counts):
    attribution = SpeakerAttribution(
        speaker_count=2,
        duration=10.0,
        turns=turns,
        backend="mock",
        method="enroll",
    )
    result = _attribution_summary(attribution, ["Ann", "Ben"])
    expected: dict[str, Any] = {
        "dry_run": True,
        "speakers": ["Ann", "Ben"],
        "method": "enroll",
        "backend": "mock",
        "turns": expected_counts["turns"],
        "seconds_by_speaker": expected_counts["seconds_by_speaker"],
        "crosstalk_sec": expected_counts["crosstalk_sec"],
        "low_confidence_sec": 0,
        "preview": expected_counts["preview"],
        "turn_details": expected_counts["turn_details"],
        "voice_clips": expected_counts["voice_clips"],
    }
    assert type(result) is dict
    assert list(result) == _keys(AttributionSummary)
    assert result == expected
    assert result["low_confidence_sec"] == 0
    # The runtime zero's int/float type is not pinned here; only the values and key order.
    expected["low_confidence_sec"] = result["low_confidence_sec"]
    assert json.dumps(result) == json.dumps(expected)
