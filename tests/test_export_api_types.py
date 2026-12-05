"""Tests for scripts/export_api_types.py (OpenAPI -> TypeScript exporter)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from script_loader import load_script


@pytest.fixture
def gen():
    return load_script("export_api_types", register=True)


def test_generated_api_types_matches_disk_and_includes_typed_routes(gen) -> None:
    text = gen.generate()
    assert gen.OUT.read_text(encoding="utf-8") == text
    assert gen.main(["--check"]) == 0
    assert "export interface TunnelStatusResponse" in text
    assert "export interface BoundaryContext" in text
    assert "export interface BoundaryAudition" in text
    assert "export interface SpeakerDoctorResponse" in text
    assert "export interface SpeakerSplitResponse" in text
    assert "export interface SpeakerMoveLaneSpanResponse" in text
    assert 'readonly "GET /api/tunnel/status": TunnelStatusResponse;' in text
    assert 'readonly "GET /api/speaker/doctor": SpeakerDoctorResponse;' in text
    assert 'readonly "POST /api/speaker/split": SpeakerSplitResponse;' in text
    assert 'readonly "POST /api/speaker/move-lane-span": SpeakerMoveLaneSpanResponse;' in text
    assert 'readonly "POST /api/boundary/context": BoundaryContext;' in text
    assert 'readonly "POST /api/boundary/audition": BoundaryAudition;' in text
    assert "HTTPValidationError" not in text
    assert "ValidationError" not in text


def test_generation_is_deterministic_and_names_no_path_or_time(gen) -> None:
    text = gen.generate()
    assert text == gen.generate()
    assert "scripts/export_api_types.py" in text
    assert "/home/" not in text and not re.search(r"\d{4}-\d{2}-\d{2}", text)


def test_generation_is_stable_across_hash_seeds(gen) -> None:
    code = (
        "import sys; sys.path.insert(0, 'scripts'); "
        "import export_api_types; sys.stdout.write(export_api_types.generate())"
    )
    outputs = {
        subprocess.run(
            [sys.executable, "-c", code],
            cwd=gen.ROOT,
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in ("0", "1", "4242")
    }
    assert outputs == {gen.generate()}


def test_unhandled_json_schema_shape_raises_value_error(gen) -> None:
    with pytest.raises(ValueError, match="unhandled JSON-schema shape"):
        gen._declaration("UnsupportedModel", {"not": {"type": "string"}})


def test_check_fails_when_stale_and_write_recovers(gen, tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "api.generated.ts"
    target.write_text("// stale\n", encoding="utf-8")
    monkeypatch.setattr(gen, "OUT", target)
    assert gen.main(["--check"]) == 1
    assert gen.main([]) == 0
    assert gen.main(["--check"]) == 0
