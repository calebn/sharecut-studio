from __future__ import annotations

from typing import Any, get_type_hints

import pytest

from podcast_mcp.services.pipeline import bootstrap as boot
from podcast_mcp.services.pipeline.bootstrap_results import (
    BootstrapHost,
    BootstrapRunResult,
    BootstrapTools,
    ComponentStatus,
    FfmpegToolStatus,
    UninstallModelResult,
    VersionProblemFound,
    VersionProblemStatus,
)
from podcast_mcp.util.binaries import FFmpegVersionProblem
from podcast_mcp.util.host_platform import MACOS


class _Pair:
    source = "bundled"
    is_in_process = False

    def is_available(self) -> bool:
        return True


def _keys(typed: type) -> set[str]:
    return set(get_type_hints(typed))


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch: pytest.MonkeyPatch, host) -> None:
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(tmp_path / "cache"))
    monkeypatch.delenv("PODCAST_WHISPER_MODEL", raising=False)
    monkeypatch.delenv("PODCAST_BOOTSTRAP_CDN_BASE", raising=False)
    host(MACOS)
    monkeypatch.setattr(boot, "resolve_ffmpeg_pair", lambda **_kw: _Pair())
    monkeypatch.setattr(
        boot,
        "model_status",
        lambda model_id, variant=None: {"id": model_id, "tier": "required", "state": "installed"},
    )


def test_component_status_keys_are_exactly_the_typed_dict() -> None:
    status = boot.component_status()
    assert set(status) == _keys(ComponentStatus)
    assert set(status["host"]) == _keys(BootstrapHost)
    assert set(status["tools"]) == _keys(BootstrapTools)
    assert set(status["tools"]["ffmpeg"]) == _keys(FfmpegToolStatus)
    assert [row["id"] for row in status["models"]] == [m.id for m in boot.MODELS]
    assert status["tools"]["ffmpeg"] == {
        "state": "installed",
        "source": "bundled",
        "hint": None,
        "version_problem": None,
    }
    assert isinstance(status["ready"], bool)
    assert isinstance(status["cdn_base"], bool)
    assert isinstance(status["whisper_model"], str)
    assert isinstance(status["whisper_models"], list)


def test_component_status_reports_a_version_problem_with_its_typed_shape(monkeypatch) -> None:
    def refuse(**_kw: Any) -> None:
        raise FFmpegVersionProblem("old", "unsupported", {"ffmpeg": (7, 1, 0), "ffprobe": None})

    monkeypatch.setattr(boot, "resolve_ffmpeg_pair", refuse)
    ffmpeg = boot.component_status()["tools"]["ffmpeg"]
    problem = ffmpeg["version_problem"]
    assert problem is not None
    assert set(problem) == _keys(VersionProblemStatus)
    assert set(problem["found"]) == _keys(VersionProblemFound)
    assert problem["kind"] == "unsupported"
    assert problem["found"] == {"ffmpeg": "7.1.0", "ffprobe": None}
    assert isinstance(problem["needed"], str)
    assert ffmpeg["hint"] == "old"
    assert ffmpeg["state"] == "missing"


def test_run_bootstrap_keys_are_exactly_the_typed_dict(monkeypatch) -> None:
    monkeypatch.setattr(
        boot,
        "install_model",
        lambda spec, *, whisper_model, force, cancel_check: {"ok": True, "path": "/x"},
    )
    out = boot.run_bootstrap(["rnnoise"])
    assert set(out) == _keys(BootstrapRunResult)
    assert set(out) == _keys(ComponentStatus) | {"ok", "results"}
    assert out["ok"] is True
    assert out["results"] == {"rnnoise": {"ok": True, "path": "/x"}}


def test_a_mismatched_pair_reports_both_versions_with_its_typed_shape(monkeypatch) -> None:
    def refuse(**_kw: Any) -> None:
        raise FFmpegVersionProblem(
            "mismatch", "mismatch", {"ffmpeg": (9, 0, 2), "ffprobe": (9, 1, 0)}
        )

    monkeypatch.setattr(boot, "resolve_ffmpeg_pair", refuse)
    problem = boot.component_status()["tools"]["ffmpeg"]["version_problem"]
    assert problem is not None
    assert set(problem) == set(VersionProblemStatus.__annotations__)
    assert set(problem["found"]) == set(VersionProblemFound.__annotations__)
    assert problem["kind"] == "mismatch"
    assert problem["found"] == {"ffmpeg": "9.0.2", "ffprobe": "9.1.0"}
    assert isinstance(problem["found"]["ffmpeg"], str)
    assert isinstance(problem["found"]["ffprobe"], str)
    assert isinstance(problem["needed"], str)


def test_uninstall_model_keys_are_exactly_the_typed_dict(monkeypatch) -> None:
    record = {"id": "rnnoise", "tier": "required", "state": "missing"}
    monkeypatch.setattr(boot, "remove_model", lambda model_id, variant=None: 1234)
    monkeypatch.setattr(boot, "model_status", lambda model_id, variant=None, **_kw: record)
    out = boot.uninstall_model("rnnoise")
    assert set(out) == set(UninstallModelResult.__annotations__)
    assert out == {"ok": True, "freed_bytes": 1234, "model": record}
