from __future__ import annotations

import json
import sys
import typing
import zipfile
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import TypeAdapter

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services import support as support_facade
from podcast_mcp.services.support import (
    DiagnosticsService,
    DoctorCheck,
    DoctorCheckJson,
    DoctorReport,
    DoctorReportJson,
    EpisodeOpenCode,
    FFmpegProbeInfo,
    FFmpegToolInfo,
    PythonRuntimeInfo,
    ReportStatusResult,
    SubmitBundleResult,
    UnopenedEpisode,
    get_report_status,
    submit_bundle,
)
from podcast_mcp.services.support import diagnostics as diagnostics_mod
from podcast_mcp.services.support import doctor as doctor_mod
from podcast_mcp.services.support import report_submission as report_sub_mod
from podcast_mcp.services.support.results import (
    DiagnosticsOsInfo,
    DiagnosticsReportPayload,
    DiagnosticsWhisperInfo,
    DoctorStatus,
    EpisodeNotOpenedPayload,
    GpuFlags,
    ProjectCounts,
    RedactKwargs,
)
from podcast_mcp.util.binaries import (
    IN_PROCESS_FFMPEG,
    IN_PROCESS_FFPROBE,
    IN_PROCESS_LABEL,
    IN_PROCESS_SOURCE,
    FFmpegPair,
    FFmpegPairResolutionError,
)
from podcast_mcp.util.diagnostics_bundle_contract import (
    MAX_BUNDLE_BYTES,
    generate_support_reference,
)


def _strict_validate(tp: Any, value: Any) -> Any:
    if hasattr(tp, "__required_keys__"):
        keys = set(value)
        assert tp.__required_keys__ <= keys <= (tp.__required_keys__ | tp.__optional_keys__)
    return TypeAdapter(tp).validate_python(value, strict=True, extra="forbid")


def test_public_result_types_exported_from_support_facade() -> None:
    assert support_facade.DoctorCheckJson is DoctorCheckJson
    assert support_facade.DoctorReportJson is DoctorReportJson
    assert support_facade.FFmpegToolInfo is FFmpegToolInfo
    assert support_facade.FFmpegProbeInfo is FFmpegProbeInfo
    assert support_facade.PythonRuntimeInfo is PythonRuntimeInfo
    assert support_facade.SubmitBundleResult is SubmitBundleResult
    assert support_facade.ReportStatusResult is ReportStatusResult


def test_typeddict_required_and_optional_keys() -> None:
    assert DoctorCheckJson.__required_keys__ == frozenset({"status", "message", "extra"})
    assert DoctorCheckJson.__optional_keys__ == frozenset()

    assert DoctorReportJson.__required_keys__ == frozenset({"passed", "error_count", "checks"})
    assert DoctorReportJson.__optional_keys__ == frozenset()

    assert FFmpegToolInfo.__required_keys__ == frozenset({"ok", "version", "path"})
    assert FFmpegToolInfo.__optional_keys__ == frozenset({"source", "build_id"})

    assert FFmpegProbeInfo.__required_keys__ == frozenset({"ffmpeg", "ffprobe"})
    assert FFmpegProbeInfo.__optional_keys__ == frozenset({"video_encoder"})

    assert PythonRuntimeInfo.__required_keys__ == frozenset({"version", "implementation"})
    assert PythonRuntimeInfo.__optional_keys__ == frozenset()

    assert SubmitBundleResult.__required_keys__ == frozenset(
        {"status", "status_url", "support_reference", "issue_url"}
    )
    assert SubmitBundleResult.__optional_keys__ == frozenset()

    assert ReportStatusResult.__required_keys__ == frozenset(
        {"status", "issue_url", "support_reference"}
    )
    assert ReportStatusResult.__optional_keys__ == frozenset()

    assert GpuFlags.__required_keys__ == frozenset({"cuda", "coreml"})
    assert GpuFlags.__optional_keys__ == frozenset()

    assert ProjectCounts.__required_keys__ == frozenset(
        {"schema_version", "tracks", "clips", "decisions", "comments"}
    )
    assert ProjectCounts.__optional_keys__ == frozenset()

    assert RedactKwargs.__required_keys__ == frozenset(
        {"home", "workspace", "extra", "field_names"}
    )
    assert RedactKwargs.__optional_keys__ == frozenset()

    assert EpisodeNotOpenedPayload.__required_keys__ == frozenset({"code", "statement"})
    assert EpisodeNotOpenedPayload.__optional_keys__ == frozenset()

    assert DiagnosticsOsInfo.__required_keys__ == frozenset({"system", "release", "machine"})
    assert DiagnosticsWhisperInfo.__required_keys__ == frozenset({"model", "cached"})

    assert DiagnosticsReportPayload.__required_keys__ == frozenset(
        {
            "app_version",
            "python",
            "os",
            "ffmpeg",
            "whisper",
            "gpu",
            "hardware",
            "gui_dist_present",
            "doctor",
            "bootstrap",
            "disk_free_bytes",
            "project",
            "jobs",
            "env",
            "created_at",
        }
    )
    assert DiagnosticsReportPayload.__optional_keys__ == frozenset({"episode_not_opened"})


def test_support_return_annotations_have_no_bare_dicts() -> None:
    ns = {
        "Mapping": Mapping,
        "DoctorStatus": DoctorStatus,
        "DoctorReportJson": DoctorReportJson,
        "FFmpegProbeInfo": FFmpegProbeInfo,
        "PythonRuntimeInfo": PythonRuntimeInfo,
        "SubmitBundleResult": SubmitBundleResult,
        "ReportStatusResult": ReportStatusResult,
        "GpuFlags": GpuFlags,
        "ProjectCounts": ProjectCounts,
        "RedactKwargs": RedactKwargs,
        "DiagnosticsReportPayload": DiagnosticsReportPayload,
    }
    assert typing.get_type_hints(DoctorReport.to_json, localns=ns)["return"] is DoctorReportJson
    assert (
        typing.get_type_hints(doctor_mod.ffmpeg_probe_info, localns=ns)["return"] is FFmpegProbeInfo
    )
    assert (
        typing.get_type_hints(doctor_mod.python_runtime_info, localns=ns)["return"]
        is PythonRuntimeInfo
    )
    assert typing.get_type_hints(submit_bundle, localns=ns)["return"] is SubmitBundleResult
    assert typing.get_type_hints(get_report_status, localns=ns)["return"] is ReportStatusResult
    assert (
        typing.get_type_hints(diagnostics_mod.collect_env_flags, localns=ns)["return"]
        == Mapping[str, str]
    )
    assert typing.get_type_hints(diagnostics_mod._gpu_flags, localns=ns)["return"] is GpuFlags
    assert (
        typing.get_type_hints(diagnostics_mod._project_counts, localns=ns)["return"]
        == ProjectCounts | None
    )
    assert (
        typing.get_type_hints(diagnostics_mod._redact_kwargs, localns=ns)["return"] is RedactKwargs
    )
    assert (
        typing.get_type_hints(diagnostics_mod._collect_logs, localns=ns)["return"]
        == Mapping[str, str]
    )
    assert (
        typing.get_type_hints(diagnostics_mod._truncate_logs, localns=ns)["return"]
        == Mapping[str, str]
    )
    assert (
        typing.get_type_hints(diagnostics_mod._build_report_json, localns=ns)["return"]
        is DiagnosticsReportPayload
    )


def test_doctor_report_to_json_and_python_runtime_info_wire_shape() -> None:
    report = DoctorReport(
        checks=[
            DoctorCheck("ok", "ffmpeg (system): 9.0.2"),
            DoctorCheck("fail", "cache not writable", err=True, extra="  Fix: chmod"),
        ]
    )
    payload = report.to_json()
    assert type(payload) is dict
    assert list(payload) == ["passed", "error_count", "checks"]
    assert payload == {
        "passed": False,
        "error_count": 1,
        "checks": [
            {"status": "ok", "message": "ffmpeg (system): 9.0.2", "extra": None},
            {"status": "fail", "message": "cache not writable", "extra": "  Fix: chmod"},
        ],
    }
    _strict_validate(DoctorReportJson, payload)

    py_info = doctor_mod.python_runtime_info()
    assert type(py_info) is dict
    assert list(py_info) == ["version", "implementation"]
    _strict_validate(PythonRuntimeInfo, py_info)


def test_ffmpeg_probe_info_branches_and_omitted_optional_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeEngine:
        def __init__(self, ffmpeg: str, ffprobe: str) -> None:
            self.ffmpeg = ffmpeg
            self.ffprobe = ffprobe

        def check_available(self) -> tuple[bool, str]:
            return True, "ffmpeg version 9.0.2"

        def check_ffprobe_version(self) -> tuple[bool, str]:
            return True, "ffprobe version 9.0.2"

        def listed_encoders(self) -> set[str] | None:
            return None

    monkeypatch.setattr(
        doctor_mod,
        "resolve_ffmpeg_pair",
        lambda: FFmpegPair(
            ffmpeg="/usr/bin/ffmpeg",
            ffprobe="/usr/bin/ffprobe",
            version=(9, 0, 2),
            source="system",
        ),
    )
    monkeypatch.setattr(doctor_mod, "FFmpegEngine", FakeEngine)
    ext = doctor_mod.ffmpeg_probe_info()
    assert list(ext) == ["ffmpeg", "ffprobe", "video_encoder"]
    assert list(ext["ffmpeg"]) == ["ok", "version", "path", "source"]
    assert list(ext["ffprobe"]) == ["ok", "version", "path"]
    assert "source" not in ext["ffprobe"]
    assert "build_id" not in ext["ffprobe"]
    assert "build_id" not in ext["ffmpeg"]
    _strict_validate(FFmpegProbeInfo, ext)

    monkeypatch.setattr(
        doctor_mod,
        "resolve_ffmpeg_pair",
        lambda: FFmpegPair(
            ffmpeg=IN_PROCESS_FFMPEG,
            ffprobe=IN_PROCESS_FFPROBE,
            version=(9, 0, 2),
            source=IN_PROCESS_SOURCE,
        ),
    )
    monkeypatch.setattr(doctor_mod, "in_process_problem", lambda: None)
    monkeypatch.setattr(doctor_mod, "in_process_build_id", lambda: "9.0.2+test")
    in_proc = doctor_mod.ffmpeg_probe_info()
    assert in_proc["ffmpeg"] == {
        "ok": True,
        "version": IN_PROCESS_LABEL,
        "build_id": "9.0.2+test",
        "path": IN_PROCESS_FFMPEG,
        "source": IN_PROCESS_SOURCE,
    }
    assert in_proc["ffprobe"] == {
        "ok": True,
        "version": IN_PROCESS_LABEL,
        "build_id": "9.0.2+test",
        "path": IN_PROCESS_FFPROBE,
        "source": IN_PROCESS_SOURCE,
    }
    _strict_validate(FFmpegProbeInfo, in_proc)

    monkeypatch.setattr(doctor_mod, "in_process_problem", lambda: "bad build")
    broken_in_proc = doctor_mod.ffmpeg_probe_info()
    assert broken_in_proc["ffmpeg"]["ok"] is False
    assert broken_in_proc["ffmpeg"]["build_id"] is None
    assert broken_in_proc["ffprobe"]["build_id"] is None
    _strict_validate(FFmpegProbeInfo, broken_in_proc)

    def raise_pair_error() -> FFmpegPair:
        raise FFmpegPairResolutionError("missing pair")

    monkeypatch.setattr(doctor_mod, "resolve_ffmpeg_pair", raise_pair_error)
    unavail = doctor_mod.ffmpeg_probe_info()
    assert list(unavail) == ["ffmpeg", "ffprobe", "video_encoder"]
    assert unavail["ffmpeg"] == {
        "ok": False,
        "version": "missing pair",
        "path": "ffmpeg",
        "source": "unavailable",
    }
    assert unavail["ffprobe"] == {
        "ok": False,
        "version": "missing pair",
        "path": "ffprobe",
        "source": "unavailable",
    }
    assert "build_id" not in unavail["ffmpeg"]
    _strict_validate(FFmpegProbeInfo, unavail)


def test_diagnostics_helpers_and_report_payload_shapes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_BATCH", "true")
    flags = diagnostics_mod.collect_env_flags()
    assert isinstance(flags, Mapping)
    assert flags["PODCAST_BATCH"] == "true"

    monkeypatch.setitem(
        sys.modules,
        "onnxruntime",
        SimpleNamespace(get_available_providers=lambda: ["CPUExecutionProvider"]),
    )
    gpu = diagnostics_mod._gpu_flags()
    assert list(gpu) == ["cuda", "coreml"]
    _strict_validate(GpuFlags, gpu)

    assert diagnostics_mod._project_counts(None) is None
    project = EpisodeProject.create("ep", str(tmp_path / "ws"))
    counts = diagnostics_mod._project_counts(project)
    assert counts is not None
    assert list(counts) == ["schema_version", "tracks", "clips", "decisions", "comments"]
    _strict_validate(ProjectCounts, counts)

    redact = diagnostics_mod._redact_kwargs(home=tmp_path, workspace=tmp_path / "ws")
    assert list(redact) == ["home", "workspace", "extra", "field_names"]
    _strict_validate(RedactKwargs, redact)

    monkeypatch.setattr(diagnostics_mod, "run_doctor_checks", lambda _p=None: DoctorReport())
    monkeypatch.setattr(
        diagnostics_mod,
        "component_status",
        lambda: {"ready": True, "models": [], "tools": {}},
    )
    monkeypatch.setattr(
        diagnostics_mod,
        "ffmpeg_probe_info",
        lambda: {
            "ffmpeg": {"ok": True, "version": "9.0.2", "path": "ffmpeg", "source": "system"},
            "ffprobe": {"ok": True, "version": "9.0.2", "path": "ffprobe"},
        },
    )
    built = diagnostics_mod._build_report_json(
        project,
        workspace=tmp_path / "ws",
        job_snapshots=None,
    )
    assert "episode_not_opened" not in built
    _strict_validate(DiagnosticsReportPayload, built)

    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    (tmp_path / "home").mkdir()
    out_dir = tmp_path / "out"
    bundle = DiagnosticsService().build_bundle(
        None,
        out_dir=out_dir,
        include_logs=False,
        unopened=UnopenedEpisode(EpisodeOpenCode.UNREADABLE, tmp_path / "broken"),
    )
    with zipfile.ZipFile(bundle.path) as zf:
        wire = json.loads(zf.read("report.json"))
    assert "episode_not_opened" in wire
    assert wire["episode_not_opened"]["code"] == EpisodeOpenCode.UNREADABLE.value
    _strict_validate(EpisodeNotOpenedPayload, wire["episode_not_opened"])
    _strict_validate(DiagnosticsReportPayload, wire)


def test_submit_bundle_and_get_report_status_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", "https://relay.example.test")

    bundle_path = tmp_path / "sharecut-diagnostics-20261205T000000Z-abcdef.zip"
    with zipfile.ZipFile(bundle_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "report.json",
            json.dumps({"app_version": "0.1.0", "created_at": "2026-12-05T00:00:00Z"}),
        )
        zf.writestr("README.txt", "README")
    assert bundle_path.stat().st_size <= MAX_BUNDLE_BYTES
    support_ref = generate_support_reference()

    class FakeResponse:
        def __init__(self, status_code: int, body: dict[str, Any]) -> None:
            self.status_code = status_code
            self._body = body
            self.headers: dict[str, str] = {}

        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict[str, Any]:
            return self._body

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            pass

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def get(self, url: str) -> FakeResponse:
            if url.endswith("/capabilities"):
                return FakeResponse(
                    200,
                    {
                        "idempotent_intake": True,
                        "intake_version": 2,
                        "support_reference": True,
                    },
                )
            return FakeResponse(
                200,
                {
                    "status": "published",
                    "issue_url": "https://github.com/org/repo/issues/42",
                    "support_reference": support_ref,
                },
            )

        def post(self, url: str, json: dict[str, Any]) -> FakeResponse:
            return FakeResponse(
                200,
                {
                    "status": "queued",
                    "status_url": "https://relay.example.test/api/reports/rep-123",
                    "support_reference": support_ref,
                    "issue_url": None,
                },
            )

    monkeypatch.setattr(report_sub_mod.httpx, "Client", FakeClient)

    submitted = submit_bundle(bundle_path, description="Diagnostics test submission.")
    assert type(submitted) is dict
    assert list(submitted) == ["status", "status_url", "support_reference", "issue_url"]
    _strict_validate(SubmitBundleResult, submitted)

    status = get_report_status(submitted["status_url"])
    assert type(status) is dict
    assert list(status) == ["status", "issue_url", "support_reference"]
    _strict_validate(ReportStatusResult, status)
