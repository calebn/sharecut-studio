"""The speaker service result TypedDicts describe the real wire dicts exactly."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, get_type_hints
from unittest.mock import patch

import pytest

from podcast_mcp.engines.speaker_id import MockSpeakerBackend, WindowScore, speaker_doctor
from podcast_mcp.project.transcript_context import TranscriptContext
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.speaker import SpeakerService
from podcast_mcp.services.media.speaker_results import (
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
