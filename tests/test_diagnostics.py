from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from tests.polling import wait_for
from typer.testing import CliRunner

from podcast_mcp.cli.setup_cmd import setup_app
from podcast_mcp.config.runtime import SECRET_ENV_NAMES
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.support import diagnostics as diagnostics_mod
from podcast_mcp.services.support.diagnostics import (
    MAX_BUNDLE_BYTES,
    DiagnosticsService,
    bundle_filename,
    collect_env_flags,
    is_allowed_bundle_name,
    resolve_bundle_file,
    sidecar_log_candidates,
)
from podcast_mcp.services.support.doctor import (
    DoctorCheck,
    DoctorReport,
    ffmpeg_probe_info,
    python_runtime_info,
    run_doctor_checks,
)


def _stub_health(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.run_doctor_checks",
        lambda _p=None: DoctorReport(),
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.component_status",
        lambda: {"ready": True, "models": [], "tools": {}},
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.ffmpeg_probe_info",
        lambda: {
            "ffmpeg": {
                "ok": True,
                "version": "ffmpeg",
                "path": "ffmpeg",
                "source": "system",
            },
            "ffprobe": {"ok": True, "version": "ffprobe", "path": "ffprobe"},
        },
    )


def _zip_names(path: Path) -> set[str]:
    with zipfile.ZipFile(path) as zf:
        return set(zf.namelist())


def _report(path: Path) -> dict:
    with zipfile.ZipFile(path) as zf:
        return json.loads(zf.read("report.json"))


def test_is_allowed_bundle_name_rejects_traversal() -> None:
    assert is_allowed_bundle_name("sharecut-diagnostics-20260919T120000Z-a1b2c3.zip")
    assert not is_allowed_bundle_name("sharecut-diagnostics-20260919T120000Z.zip")
    assert not is_allowed_bundle_name("../etc/passwd")
    assert not is_allowed_bundle_name("sharecut-diagnostics-../../x.zip")
    assert not is_allowed_bundle_name("sharecut-diagnostics-20260919T120000Z.zip/../x")
    assert not is_allowed_bundle_name("foo.zip")


def test_bundle_filename_is_unique_within_a_second() -> None:
    from datetime import UTC, datetime

    when = datetime(2026, 9, 19, 12, 0, 0, tzinfo=UTC)
    first = bundle_filename(when=when)
    second = bundle_filename(when=when)
    assert first != second
    assert is_allowed_bundle_name(first)
    assert is_allowed_bundle_name(second)


def test_resolve_bundle_file_stays_in_dir(tmp_path: Path) -> None:
    name = "sharecut-diagnostics-20260919T120000Z-a1b2c3.zip"
    (tmp_path / name).write_bytes(b"PK")
    found = resolve_bundle_file(name, extra_dirs=[tmp_path])
    assert found == (tmp_path / name).resolve()
    assert resolve_bundle_file("../etc/passwd", extra_dirs=[tmp_path]) is None


def test_build_bundle_contents_and_doctor_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    (tmp_path / "home").mkdir()
    out = tmp_path / "out"
    spy = MagicMock(
        return_value=DoctorReport(checks=[DoctorCheck("ok", "ffmpeg (system): ffmpeg 7")])
    )
    monkeypatch.setattr("podcast_mcp.services.support.diagnostics.run_doctor_checks", spy)
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.component_status",
        lambda: {"ready": True, "models": [], "tools": {}},
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.ffmpeg_probe_info",
        lambda: {
            "ffmpeg": {
                "ok": True,
                "version": "ffmpeg",
                "path": "ffmpeg",
                "source": "system",
            },
            "ffprobe": {"ok": True, "version": "ffprobe", "path": "ffprobe"},
        },
    )
    logs = tmp_path / "home" / "Library" / "Logs" / "ShareCut Studio"
    logs.mkdir(parents=True)
    (logs / "sidecar.log").write_text(
        "hit /r/fantastic-acoustic-whale and secret=hunter2\n",
        encoding="utf-8",
    )
    (logs / "sidecar.old.log").write_text("before it was set aside\n", encoding="utf-8")
    project = EpisodeProject.create("ep", str(tmp_path / "ws"))
    report = DiagnosticsService().build_bundle(project, out_dir=out, include_logs=True)
    spy.assert_called_once()
    assert report.size_bytes <= MAX_BUNDLE_BYTES
    names = _zip_names(report.path)
    assert "report.json" in names
    assert "README.txt" in names
    assert {"sidecar.log", "sidecar.old.log"} <= set(names)
    assert "shares.json" not in names
    assert "sync.db" not in names
    assert "relay.yaml" not in names
    body = _report(report.path)
    assert body["app_version"]
    assert "python" in body
    assert "os" in body
    assert body["ffmpeg"]["ffmpeg"]["path"] == "ffmpeg"
    assert body["project"]["schema_version"] == "2.45"
    assert body["project"]["tracks"] == 0
    assert "doctor" in body
    log_text = zipfile.ZipFile(report.path).read("sidecar.log").decode()
    assert "fantastic-acoustic-whale" not in log_text
    assert "/r/<share-token>" in log_text
    assert "secret=<redacted>" in log_text


def test_build_bundle_masks_link_tokens_in_the_report_and_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    (tmp_path / "home").mkdir()
    token = "velvet-quokka-umbra"
    monkeypatch.setattr(
        diagnostics_mod,
        "get_share_registry",
        lambda: SimpleNamespace(known_tokens=lambda: frozenset({token})),
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.run_doctor_checks",
        lambda _p=None: DoctorReport(checks=[DoctorCheck("warn", f"relay refused {token}")]),
    )

    log = tmp_path / "sidecar.log"
    log.write_text("velve! velvet!\n")
    monkeypatch.setattr(diagnostics_mod, "sidecar_log_candidates", lambda: [log])
    report = DiagnosticsService().build_bundle(None, out_dir=tmp_path / "out")

    with zipfile.ZipFile(report.path) as zf:
        text = zf.read("report.json").decode()
        assert zf.read("sidecar.log").decode() == "velve! <redacted>!"
    assert "relay refused <redacted>" in text
    assert "quokka" not in text


def _fake(*parts: str) -> str:
    """A planted credential built at runtime, so no source line is a scannable literal."""
    return "-".join((*parts, "Zq81xLmP"))


RELAY_TOKEN = _fake("relay", "host")
STORE_SECRET = _fake("s3", "store")
STORE_KEY_ID = _fake("s3", "keyid")
ADMIN_SECRET = _fake("admin", "store")


def _bundle_text(path: Path) -> str:
    with zipfile.ZipFile(path) as zf:
        return "\n".join(zf.read(name).decode() for name in zf.namelist())


def _plant_in_log_and_doctor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, secrets: list[str]
) -> Path:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    (tmp_path / "home").mkdir(exist_ok=True)
    monkeypatch.setattr(
        diagnostics_mod,
        "get_share_registry",
        lambda: SimpleNamespace(known_tokens=lambda: frozenset()),
    )
    joined = " and ".join(secrets)
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.run_doctor_checks",
        lambda _p=None: DoctorReport(checks=[DoctorCheck("warn", f"relay refused {joined}")]),
    )
    log = tmp_path / "sidecar.log"
    log.write_text(f"connecting with {joined} ok\nplain line\n")
    monkeypatch.setattr(diagnostics_mod, "sidecar_log_candidates", lambda: [log])
    return log


def test_build_bundle_masks_configured_secrets_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config" / "relay.yaml"
    monkeypatch.setenv("PODCAST_RELAY_CONFIG", str(config))
    monkeypatch.setenv("PODCAST_RELAY_HOST_TOKEN", RELAY_TOKEN)
    monkeypatch.setenv("PODCAST_OBJECT_STORE_SECRET_ACCESS_KEY", STORE_SECRET)
    monkeypatch.setenv("PODCAST_OBJECT_STORE_ACCESS_KEY_ID", STORE_KEY_ID)
    monkeypatch.setenv("PODCAST_OBJECT_STORE_ADMIN_SECRET_ACCESS_KEY", ADMIN_SECRET)
    secrets = [RELAY_TOKEN, STORE_SECRET, STORE_KEY_ID, ADMIN_SECRET]
    _plant_in_log_and_doctor(tmp_path, monkeypatch, secrets)

    report = DiagnosticsService().build_bundle(None, out_dir=tmp_path / "out")

    text = _bundle_text(report.path)
    for secret in secrets:
        assert secret not in text
    assert "relay refused <redacted>" in text
    assert "plain line" in text
    assert not config.parent.exists()


def test_build_bundle_masks_configured_secrets_from_relay_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "relay.yaml"
    config.write_text(
        f"host_token: {RELAY_TOKEN}\n"
        "object_store:\n"
        "  endpoint_url: https://s3.example.test\n"
        "  region: region-1\n"
        "  bucket: media\n"
        f"  access_key_id: {STORE_KEY_ID}\n"
        f"  secret_access_key: {STORE_SECRET}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PODCAST_RELAY_CONFIG", str(config))
    for name in ("PODCAST_RELAY_HOST_TOKEN", "PODCAST_OBJECT_STORE_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(name, raising=False)
    secrets = [RELAY_TOKEN, STORE_SECRET, STORE_KEY_ID]
    _plant_in_log_and_doctor(tmp_path, monkeypatch, secrets)

    report = DiagnosticsService().build_bundle(None, out_dir=tmp_path / "out")

    text = _bundle_text(report.path)
    for secret in secrets:
        assert secret not in text
    assert "plain line" in text
    assert not (tmp_path / "relay_host_id").exists()


@pytest.mark.parametrize("name", SECRET_ENV_NAMES)
def test_build_bundle_masks_every_listed_secret_env_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv("PODCAST_RELAY_CONFIG", str(tmp_path / "relay.yaml"))
    for other in SECRET_ENV_NAMES:
        monkeypatch.delenv(other, raising=False)
    secret = _fake("env", name.lower())
    pair = name == "PODCAST_RELAY_HOST_TOKENS"
    monkeypatch.setenv(name, f"host-a:{secret}" if pair else secret)
    _plant_in_log_and_doctor(tmp_path, monkeypatch, [secret])

    report = DiagnosticsService().build_bundle(None, out_dir=tmp_path / "out")

    text = _bundle_text(report.path)
    assert secret not in text
    assert "relay refused <redacted>" in text


def test_build_bundle_masks_configured_secrets_by_exact_value_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "changeme" + "123"
    monkeypatch.setenv("PODCAST_RELAY_CONFIG", str(tmp_path / "relay.yaml"))
    monkeypatch.setenv("PODCAST_RELAY_HOST_TOKEN", secret)
    ordinary = "change me; podcast doctor: change management, podcasting, changeme"
    log = _plant_in_log_and_doctor(tmp_path, monkeypatch, [secret])
    log.write_text(f"{ordinary}\nlogin with {secret} ok\n")

    report = DiagnosticsService().build_bundle(None, out_dir=tmp_path / "out")

    text = _bundle_text(report.path)
    assert secret not in text
    assert f"{ordinary}\nlogin with <redacted> ok" in text


def test_build_bundle_masks_a_percent_encoded_configured_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "pa/ss+wo=rd" + "-Zq81xLmP"
    monkeypatch.setenv("PODCAST_RELAY_CONFIG", str(tmp_path / "relay.yaml"))
    monkeypatch.setenv("PODCAST_RELAY_HOST_TOKEN", secret)
    log = _plant_in_log_and_doctor(tmp_path, monkeypatch, [])
    log.write_text("GET /x?v=pa%2Fss%2Bwo%3Drd-Zq81xLmP ok\n")

    report = DiagnosticsService().build_bundle(None, out_dir=tmp_path / "out")

    text = _bundle_text(report.path)
    assert "Zq81xLmP" not in text
    assert "<redacted>" in text


def test_build_bundle_masks_secrets_from_a_partly_invalid_relay_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "relay.yaml"
    config.write_text(f"host_token: {RELAY_TOKEN}\nobject_store: [unclosed\n", encoding="utf-8")
    monkeypatch.setenv("PODCAST_RELAY_CONFIG", str(config))
    monkeypatch.delenv("PODCAST_RELAY_HOST_TOKEN", raising=False)
    _plant_in_log_and_doctor(tmp_path, monkeypatch, [RELAY_TOKEN])

    report = DiagnosticsService().build_bundle(None, out_dir=tmp_path / "out")

    assert RELAY_TOKEN not in _bundle_text(report.path)


@pytest.mark.parametrize("content", [None, b"host_token: [unclosed\n", b"\xff\xfe\x00bad"])
def test_build_bundle_survives_an_unreadable_relay_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: bytes | None
) -> None:
    config = tmp_path / "relay.yaml"
    if content is not None:
        config.write_bytes(content)
    monkeypatch.setenv("PODCAST_RELAY_CONFIG", str(config))
    monkeypatch.setenv("PODCAST_RELAY_HOST_TOKEN", RELAY_TOKEN)
    _plant_in_log_and_doctor(tmp_path, monkeypatch, [RELAY_TOKEN])

    report = DiagnosticsService().build_bundle(None, out_dir=tmp_path / "out")

    assert RELAY_TOKEN not in _bundle_text(report.path)
    assert not (tmp_path / "relay_host_id").exists()


def test_build_bundle_size_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.run_doctor_checks",
        lambda _p=None: DoctorReport(),
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.component_status",
        lambda: {"ready": True, "models": [], "tools": {}},
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.ffmpeg_probe_info",
        lambda: {
            "ffmpeg": {
                "ok": True,
                "version": "ffmpeg",
                "path": "ffmpeg",
                "source": "system",
            },
            "ffprobe": {"ok": True, "version": "ffprobe", "path": "ffprobe"},
        },
    )
    huge = "x" * (MAX_BUNDLE_BYTES + 2_000_000)
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics._collect_logs",
        lambda **_k: {"sidecar.log": huge},
    )
    report = DiagnosticsService().build_bundle(None, out_dir=tmp_path)
    assert report.size_bytes <= MAX_BUNDLE_BYTES
    with zipfile.ZipFile(report.path) as zf:
        assert len(zf.read("sidecar.log")) < MAX_BUNDLE_BYTES


def test_doctor_cli_bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.run_doctor_checks",
        lambda _p=None: DoctorReport(),
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.component_status",
        lambda: {"ready": True, "models": [], "tools": {}},
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.ffmpeg_probe_info",
        lambda: {
            "ffmpeg": {
                "ok": True,
                "version": "ffmpeg",
                "path": "ffmpeg",
                "source": "system",
            },
            "ffprobe": {"ok": True, "version": "ffprobe", "path": "ffprobe"},
        },
    )
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url) or True)
    result = CliRunner().invoke(
        setup_app,
        ["doctor", "--bundle", "--out", str(tmp_path), "--open"],
    )
    assert result.exit_code == 0, result.output
    assert "sharecut-diagnostics-" in result.stdout
    assert "https://github.com/calebn/sharecut-studio/issues" in result.stdout
    assert opened == [result.stdout.strip().splitlines()[-1]]


def test_diagnostics_routes_host_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("fastapi")
    from podcast_mcp.gui.server import create_app

    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.run_doctor_checks",
        lambda _p=None: DoctorReport(),
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.component_status",
        lambda: {"ready": True, "models": [], "tools": {}},
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.ffmpeg_probe_info",
        lambda: {
            "ffmpeg": {
                "ok": True,
                "version": "ffmpeg",
                "path": "ffmpeg",
                "source": "system",
            },
            "ffprobe": {"ok": True, "version": "ffprobe", "path": "ffprobe"},
        },
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics_host.default_bundle_dir",
        lambda: tmp_path,
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.default_bundle_dir",
        lambda: tmp_path,
    )
    client = TestClient(create_app())
    created = client.post("/api/diagnostics/bundle", json={"out_dir": str(tmp_path)})
    assert created.status_code == 200
    body = created.json()
    name = body["filename"]
    assert is_allowed_bundle_name(name)
    downloaded = client.get(f"/api/diagnostics/bundle/{name}")
    assert downloaded.status_code == 200
    assert downloaded.headers["content-type"].startswith("application/zip")

    bad = client.get("/api/diagnostics/bundle/..%2Fetc%2Fpasswd")
    assert bad.status_code in (400, 404)
    slash = client.get("/api/diagnostics/bundle/foo/bar.zip")
    assert slash.status_code in (400, 404)

    guest = client.post(
        "/api/diagnostics/bundle",
        json={},
        headers={"Host": "127.0.0.1:8765", "Origin": "https://evil.example"},
    )
    assert guest.status_code == 403

    monkeypatch.setenv("PODCAST_SESSION_AUTHZ", "strict")
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.deps.peer_host",
        lambda _request: "10.0.0.5",
    )
    remote = TestClient(create_app()).post("/api/diagnostics/bundle", json={})
    assert remote.status_code == 403


def test_bundle_route_reports_the_cause_of_a_failed_model_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fastapi")
    import ssl
    import urllib.error

    from podcast_mcp.engines.models import registry
    from podcast_mcp.engines.models.word_aligner import WordAlignerMissingError
    from podcast_mcp.gui.server import create_app
    from podcast_mcp.services.jobs import shared_job_manager

    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.run_doctor_checks",
        lambda _p=None: DoctorReport(),
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.component_status",
        lambda: {"ready": True, "models": [], "tools": {}},
    )
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.bootstrap.component_status",
        lambda whisper_model=None: {"ready": False, "models": [], "tools": {}},
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.ffmpeg_probe_info",
        lambda: {
            "ffmpeg": {"ok": True, "version": "ffmpeg", "path": "ffmpeg", "source": "system"},
            "ffprobe": {"ok": True, "version": "ffprobe", "path": "ffprobe"},
        },
    )
    monkeypatch.setattr(
        registry, "word_aligner_problem", lambda *a, **k: WordAlignerMissingError("onnx-base")
    )

    def refuse(*a, force=False, on_progress=None):
        raise urllib.error.URLError(ssl.SSLCertVerificationError("certificate verify failed"))

    monkeypatch.setattr(registry, "bootstrap_word_aligner", refuse)
    for module in ("services.support.diagnostics_host", "services.support.diagnostics"):
        monkeypatch.setattr(f"podcast_mcp.{module}.default_bundle_dir", lambda: tmp_path)
    shared_job_manager(reset=True)
    client = TestClient(create_app())

    started = client.post("/api/bootstrap/run", json={"components": ["word-aligner"]})
    job_id = started.json()["job"]["id"]
    wait_for(
        lambda: (
            client.get(f"/api/bootstrap/status-job?job_id={job_id}").json()["job"]["status"]
            == "error"
        )
    )

    created = client.post("/api/diagnostics/bundle", json={"out_dir": str(tmp_path)})
    assert created.status_code == 200
    jobs = _report(tmp_path / created.json()["filename"])["jobs"]
    assert [j["kind"] for j in jobs] == ["bootstrap"]
    assert jobs[0]["status"] == "error"
    assert jobs[0]["cause"] == "tls_verify"
    assert set(jobs[0]) == {"kind", "status", "phase", "elapsed_sec", "message", "cause"}


def test_run_doctor_checks_is_the_cli_implementation() -> None:
    report = run_doctor_checks()
    assert report.checks
    assert any("ffmpeg" in c.message for c in report.checks)
    video_checks = [c for c in report.checks if c.message.startswith("video encoder:")]
    assert video_checks and video_checks[0].status == "ok"


def test_resolve_bundle_file_missing_and_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = "sharecut-diagnostics-20260919T120000Z-a1b2c3.zip"
    assert resolve_bundle_file(name, extra_dirs=[tmp_path]) is None
    orig = Path.resolve

    def boom(self: Path) -> Path:
        raise OSError("unreadable")

    monkeypatch.setattr(Path, "resolve", boom)
    assert resolve_bundle_file(name, extra_dirs=[tmp_path]) is None
    monkeypatch.setattr(Path, "resolve", orig)


def test_sidecar_candidates_env_and_dedupe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    xdg = home / ".local" / "state"
    xdg.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "la"))
    monkeypatch.setenv("XDG_STATE_HOME", str(xdg))
    paths = sidecar_log_candidates()
    assert any(p.parts[-2:] == ("SharecutStudio", "sidecar.log") for p in paths)
    orig = Path.resolve

    def boom(self: Path) -> Path:
        if "ShareCut Studio" in str(self):
            raise OSError("x")
        return orig(self)

    monkeypatch.setattr(Path, "resolve", boom)
    again = sidecar_log_candidates()
    assert again


def test_collect_env_flags_and_gpu(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PODCAST_BATCH", "TRUE")
    monkeypatch.setenv("PODCAST_GUI_MAX_BODY_BYTES", "4096")
    monkeypatch.setenv("PODCAST_SESSION_TOKEN", "hunter2")
    flags = collect_env_flags()
    assert flags["PODCAST_BATCH"] == "true"
    assert flags["PODCAST_GUI_MAX_BODY_BYTES"] == "4096"
    assert flags["PODCAST_SESSION_TOKEN"] == "<redacted>"

    real_import = __import__

    def fake_import(name: str, *args: object, **kwargs: object):
        if name == "onnxruntime":
            raise ImportError("no onnxruntime")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", fake_import)
    assert diagnostics_mod._gpu_flags() == {"cuda": False, "coreml": False}


@pytest.mark.parametrize(
    ("providers", "expected"),
    [
        (["CPUExecutionProvider"], {"cuda": False, "coreml": False}),
        (
            ["CUDAExecutionProvider", "CPUExecutionProvider"],
            {"cuda": True, "coreml": False},
        ),
        (
            ["CoreMLExecutionProvider", "CPUExecutionProvider"],
            {"cuda": False, "coreml": True},
        ),
    ],
)
def test_gpu_flags_read_onnxruntime_providers(
    monkeypatch: pytest.MonkeyPatch, providers: list[str], expected: dict[str, bool]
) -> None:
    fake = SimpleNamespace(get_available_providers=lambda: providers)
    monkeypatch.setitem(sys.modules, "onnxruntime", fake)
    assert diagnostics_mod._gpu_flags() == expected


def test_build_bundle_logs_jobs_and_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_health(monkeypatch)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    macos = home / "Library" / "Logs" / "ShareCut Studio"
    linux = home / ".local" / "state" / "SharecutStudio"
    macos.mkdir(parents=True)
    linux.mkdir(parents=True)
    (macos / "sidecar.log").write_text("ok\n", encoding="utf-8")
    (macos / "dir.log").mkdir()
    (macos / "extra.log").write_text("one\n", encoding="utf-8")
    (linux / "extra.log").write_text("two\n", encoding="utf-8")
    (macos / "bad.log").write_text("nope\n", encoding="utf-8")
    orig_open = Path.open

    def maybe_fail(self: Path, *args: object, **kwargs: object):
        if self.name == "bad.log":
            raise OSError("unreadable")
        return orig_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", maybe_fail)
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    monkeypatch.setenv("PODCAST_GUI_DIST", str(dist))
    monkeypatch.setenv("PODCAST_BATCH", "1")
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.shutil.disk_usage",
        MagicMock(side_effect=OSError("disk")),
    )
    out = tmp_path / "out"
    report = DiagnosticsService().build_bundle(
        None,
        out_dir=out,
        include_logs=True,
        job_snapshots=[
            {
                "kind": "pipeline",
                "status": "running",
                "elapsed_sec": 1.5,
                "message": str(home / "secret"),
                "steps": [{"name": "transcribe"}],
            },
            {
                "kind": "bounce",
                "status": "done",
                "message": None,
                "steps": [],
            },
            {"kind": "agent", "status": "queued", "steps": ["x"]},
            {
                "kind": "bootstrap",
                "status": "error",
                "message": "Couldn't reach the download server.",
                "failure": {"kind": "network", "cause": "tls_verify", "chain": ["URLError"]},
            },
            {"kind": "bootstrap", "status": "error", "failure": {"cause": "https://h/secret"}},
        ],
    )
    body = _report(report.path)
    assert body["jobs"][3]["cause"] == "tls_verify"
    assert set(body["jobs"][3]) == {"kind", "status", "phase", "elapsed_sec", "message", "cause"}
    assert "cause" not in body["jobs"][4] and "cause" not in body["jobs"][0]
    assert "https://h/secret" not in json.dumps(body)
    assert body["gui_dist_present"] is True
    assert body["disk_free_bytes"] is None
    assert body["env"]["PODCAST_BATCH"] == "1"
    assert body["jobs"][0]["phase"] == "transcribe"
    assert "~/secret" in (body["jobs"][0]["message"] or "")
    names = _zip_names(report.path)
    assert "sidecar.log" in names
    assert "extra.log" in names
    assert any(n.endswith("-extra.log") or n == "SharecutStudio-extra.log" for n in names)
    skipped = DiagnosticsService().build_bundle(None, out_dir=out, include_logs=False)
    assert "sidecar.log" not in _zip_names(skipped.path)


def test_collect_logs_skips_forbidden_and_glob_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wav = tmp_path / "clip.wav"
    wav.write_bytes(b"RIFF")
    forbidden = tmp_path / "shares.json"
    forbidden.write_text("nope", encoding="utf-8")
    ok = tmp_path / "app.log"
    ok.write_text("hello", encoding="utf-8")

    class BoomDir:
        def is_dir(self) -> bool:
            return True

        def glob(self, _pattern: str) -> list[Path]:
            raise OSError("nope")

    class FakeDir:
        def is_dir(self) -> bool:
            return True

        def glob(self, _pattern: str) -> list[Path]:
            return [wav, forbidden, ok]

    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.state_log_dirs",
        lambda: [BoomDir(), FakeDir()],
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.sidecar_log_candidates",
        lambda: [],
    )
    logs = diagnostics_mod._collect_logs(
        include_logs=True,
        home=tmp_path,
        workspace=None,
    )
    assert logs == {"app.log": "hello"}


def test_collect_logs_resolve_oserror_and_duplicate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sidecar = tmp_path / "sidecar.log"
    extra = tmp_path / "other.log"
    sidecar.write_text("side", encoding="utf-8")
    extra.write_text("more", encoding="utf-8")
    orig = Path.resolve

    def boom(self: Path) -> Path:
        raise OSError("x")

    monkeypatch.setattr(Path, "resolve", boom)
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.sidecar_log_candidates",
        lambda: [sidecar, sidecar],
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.state_log_dirs",
        lambda: [tmp_path],
    )
    logs = diagnostics_mod._collect_logs(
        include_logs=True,
        home=tmp_path,
        workspace=None,
    )
    assert "sidecar.log" in logs
    assert "other.log" in logs
    monkeypatch.setattr(Path, "resolve", orig)


def test_truncate_logs_drops_from_largest() -> None:
    logs = {
        "a.log": "aaaa",
        "b.log": "bbbbbbbb",
        "c.log": "cc",
    }
    out = diagnostics_mod._truncate_logs(logs, budget=8)
    assert sum(len(v.encode()) for v in out.values()) <= 8


def test_build_bundle_skips_unsafe_zip_names_and_size_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_health(monkeypatch)
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics._collect_logs",
        lambda **_k: {"../escape.log": "nope", "ok.log": "yes"},
    )
    report = DiagnosticsService().build_bundle(None, out_dir=tmp_path, include_logs=True)
    names = _zip_names(report.path)
    assert "ok.log" in names
    assert "../escape.log" not in names

    orig_stat = Path.stat

    def fat(self: Path, *args: object, **kwargs: object):
        if self.suffix == ".zip" and self.parent == overflow:
            return SimpleNamespace(st_size=MAX_BUNDLE_BYTES + 10)
        return orig_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", fat)
    overflow = tmp_path / "overflow"
    overflow.mkdir()
    with pytest.raises(RuntimeError, match="5 MB"):
        DiagnosticsService().build_bundle(None, out_dir=overflow)
    assert not list(overflow.glob("*.zip"))


def test_produced_hidden_and_unicode_logs_pass_shared_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.util.diagnostics_bundle_contract import validate_diagnostics_bundle

    _stub_health(monkeypatch)
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "épisode.log").write_text("unicode log", encoding="utf-8")
    (logs / ".debug.log").write_text("hidden log", encoding="utf-8")
    monkeypatch.setattr(diagnostics_mod, "state_log_dirs", lambda: [logs])
    monkeypatch.setattr(diagnostics_mod, "sidecar_log_candidates", lambda: [])
    report = DiagnosticsService().build_bundle(None, out_dir=tmp_path)
    preview = validate_diagnostics_bundle(report.path.read_bytes())
    assert "épisode.log" in preview.files
    assert ".debug.log" in preview.files


def test_long_duplicate_and_control_log_names_survive_producer_preview_and_relay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import base64

    from podcast_mcp.util.diagnostics_bundle_contract import validate_diagnostics_bundle
    from podcast_relay import reports

    _stub_health(monkeypatch)
    directories = [tmp_path / "first", tmp_path / "second"]
    long_name = "x" * 248 + ".log"
    for directory in directories:
        directory.mkdir()
        (directory / long_name).write_text("diagnostic", encoding="utf-8")
    (directories[0] / "bad\nname.log").write_text("control", encoding="utf-8")
    monkeypatch.setattr(diagnostics_mod, "state_log_dirs", lambda: directories)
    monkeypatch.setattr(diagnostics_mod, "sidecar_log_candidates", lambda: [])
    report = DiagnosticsService().build_bundle(None, out_dir=tmp_path)
    data = report.path.read_bytes()
    preview = validate_diagnostics_bundle(data)
    names = preview.files[2:]
    assert len(names) == len(set(names)) == 3
    assert all(len(name) <= 255 and name.isprintable() for name in names)
    queued = reports._store_report(
        tmp_path / "relay",
        "https://relay.example.test",
        json.dumps(
            {
                "description": "An episode fails to open",
                "bundle": base64.b64encode(data).decode(),
                "consent": True,
            }
        ).encode(),
        "ip",
    )
    assert queued["status"] == "queued"


def test_bundle_registry_uses_one_locked_initializer(tmp_path: Path) -> None:
    from fastapi import FastAPI

    from podcast_mcp.services.support.diagnostics_host import (
        bundle_registry,
        register_bundle,
    )

    app = FastAPI()
    app.state.diagnostics_bundles = None
    register_bundle(app.state, "first.zip", tmp_path)
    registry = bundle_registry(app.state)
    assert registry is app.state.diagnostics_bundles
    assert registry == {"first.zip": str(tmp_path)}


def test_report_status_accepts_actionable_publication_states(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from podcast_mcp.services.support import report_submission

    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", "https://relay.example.test")

    class Response:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict[str, str | None]:
            return {"status": "publish_uncertain", "issue_url": None}

    class Client:
        def __init__(self, **kwargs: object) -> None:
            pass

        def __enter__(self) -> Client:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def get(self, url: str) -> Response:
            return Response()

    monkeypatch.setattr(report_submission.httpx, "Client", Client)
    assert report_submission.get_report_status("https://relay.example.test/api/reports/abc") == {
        "status": "publish_uncertain",
        "issue_url": None,
        "support_reference": None,
    }


def test_doctor_probe_and_timebase_edges(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info = ffmpeg_probe_info()
    assert "ffmpeg" in info and "ffprobe" in info and "video_encoder" in info
    assert info["video_encoder"]["tier"] in {"hw", "openh264", "none"}
    assert python_runtime_info()["implementation"]

    monkeypatch.setattr(
        "podcast_mcp.util.process.run",
        lambda *_a, **_k: SimpleNamespace(returncode=1, stdout="", stderr="fail"),
    )
    failed = ffmpeg_probe_info()
    assert failed["ffprobe"]["ok"] is False

    def missing(*_a: object, **_k: object):
        raise FileNotFoundError("ffprobe")

    monkeypatch.setattr("podcast_mcp.util.process.run", missing)
    missing_info = ffmpeg_probe_info()
    assert missing_info["ffprobe"]["version"] == "ffprobe not found"

    from podcast_mcp.util.process import TimeoutExpired

    def timed(*_a: object, **_k: object):
        raise TimeoutExpired(cmd="ffprobe", timeout=10)

    monkeypatch.setattr("podcast_mcp.util.process.run", timed)
    timed_info = ffmpeg_probe_info()
    assert timed_info["ffprobe"]["ok"] is False

    monkeypatch.setattr(
        "podcast_mcp.engines.vad_silero.is_available",
        lambda: False,
    )
    ep = EpisodeProject.create("ep", str(tmp_path / "ws"))
    monkeypatch.setattr(
        "podcast_mcp.engines.timebase_qc.timebase_qc_report",
        lambda _ep: {
            "tracks": {
                "host": {
                    "max_drift_sec": 0.2,
                    "unmapped_words": 4,
                    "zero_length_words": 3,
                    "inverted_words": 2,
                }
            },
            "issues": ["gap"],
        },
    )
    report = run_doctor_checks(ep)
    assert any("unmapped_words=4" in c.message for c in report.checks)
    assert any("zero_length_words=3" in c.message for c in report.checks)
    assert any("inverted_words=2" in c.message for c in report.checks)
    assert any(c.message == "timebase: gap" for c in report.checks)
    assert any("silero-vad: not available" in c.message for c in report.checks)


def test_diagnostics_routes_meta_errors_and_served_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minimal_project: Path
) -> None:
    pytest.importorskip("fastapi")
    from podcast_mcp.gui.server import create_app

    _stub_health(monkeypatch)
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics_host.default_bundle_dir",
        lambda: tmp_path,
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.default_bundle_dir",
        lambda: tmp_path,
    )
    app = create_app(served_project=Path(minimal_project))
    app.state.jobs = None
    client = TestClient(app)
    monkeypatch.setenv("PODCAST_DISTRIBUTION_SUPPORT_URL", "https://support.example.test/help")
    monkeypatch.setenv("PODCAST_DISTRIBUTION_PRIVACY_URL", "https://privacy.example.test/policy")
    monkeypatch.setenv("PODCAST_DISTRIBUTION_REPOSITORY_URL", "https://code.example.test/sharecut")
    monkeypatch.setenv(
        "PODCAST_DISTRIBUTION_RELEASE_MANIFEST_URL",
        "https://downloads.example.test/latest.json",
    )
    meta = client.get("/api/diagnostics")
    assert meta.status_code == 200
    assert meta.json() == {
        "report_available": False,
        "pending_reports_count": 0,
        "support_url": "https://support.example.test/help",
        "privacy_url": "https://privacy.example.test/policy",
        "repository_url": "https://code.example.test/sharecut",
        "release_manifest_url": "https://downloads.example.test/latest.json",
    }

    created = client.post(
        "/api/diagnostics/bundle",
        json={"path": str(tmp_path / "missing.json"), "out_dir": str(tmp_path)},
    )
    assert created.status_code == 404
    served = client.post("/api/diagnostics/bundle", json={"out_dir": str(tmp_path)})
    assert served.status_code == 200
    assert served.json()["support_url"] == "https://support.example.test/help"

    other = tmp_path / "other.project.json"
    other.write_text(Path(minimal_project).read_text(encoding="utf-8"), encoding="utf-8")
    pinned = client.post(
        "/api/diagnostics/bundle",
        json={"path": str(other), "out_dir": str(tmp_path)},
    )
    assert pinned.status_code == 403

    invalid = client.get("/api/diagnostics/bundle/not-a-bundle.zip")
    assert invalid.status_code == 400
    missing = client.get("/api/diagnostics/bundle/sharecut-diagnostics-20200101T000000Z-deadbe.zip")
    assert missing.status_code == 404

    leaked = tmp_path / "sharecut-diagnostics-20200101T000000Z-deadbe.zip"
    leaked.write_bytes(b"PK")
    assert (
        client.get(
            "/api/diagnostics/bundle/sharecut-diagnostics-20200101T000000Z-deadbe.zip"
        ).status_code
        == 404
    )

    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.DiagnosticsService.build_bundle",
        MagicMock(side_effect=OSError("disk full at /secret/path")),
    )
    failed = client.post("/api/diagnostics/bundle", json={"out_dir": str(tmp_path)})
    assert failed.status_code == 400
    assert failed.json()["detail"] == "could not write diagnostics bundle"
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.DiagnosticsService.build_bundle",
        MagicMock(side_effect=RuntimeError("too big")),
    )
    assert (
        client.post("/api/diagnostics/bundle", json={"out_dir": str(tmp_path)}).status_code == 500
    )


def test_read_log_tail_keeps_last_lines(tmp_path: Path) -> None:
    path = tmp_path / "big.log"
    path.write_text("".join(f"line-{i}\n" for i in range(600)), encoding="utf-8")
    tail = diagnostics_mod._read_log_tail(path, lines=500)
    lines = tail.splitlines()
    assert lines[0] == "line-100"
    assert lines[-1] == "line-599"
    assert len(lines) == 500


def test_read_log_tail_caps_bytes(tmp_path: Path) -> None:
    path = tmp_path / "huge.log"
    path.write_bytes(b"keep\n" + (b"x" * 8000) + b"\nlast\n")
    tail = diagnostics_mod._read_log_tail(path, lines=50, max_bytes=20)
    assert "last" in tail
    assert "keep" not in tail


def test_report_json_scrubs_non_home_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = tmp_path / "opt" / "podcast-cache"
    cache.mkdir(parents=True)
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(cache))
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.run_doctor_checks",
        lambda _p=None: DoctorReport(checks=[DoctorCheck("ok", f"cache writable: {cache}")]),
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.component_status",
        lambda: {
            "ready": True,
            "models": [
                {"id": "whisper", "cache": str(cache / "whisper")},
                {"id": "rnnoise", "path": str(cache / "models" / "std.rnnn")},
            ],
        },
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.ffmpeg_probe_info",
        lambda: {
            "ffmpeg": {"ok": True, "version": "ffmpeg", "path": "ffmpeg", "source": "system"},
            "ffprobe": {"ok": True, "version": "ffprobe", "path": "ffprobe"},
        },
    )
    report = DiagnosticsService().build_bundle(None, out_dir=tmp_path, include_logs=False)
    text = zipfile.ZipFile(report.path).read("report.json").decode()
    assert str(cache) not in text
    assert "<cache>" in text


def test_bundle_reports_the_model_status_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(tmp_path / "cache"))
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.run_doctor_checks",
        lambda _p=None: DoctorReport(),
    )
    report = DiagnosticsService().build_bundle(None, out_dir=tmp_path, include_logs=False)
    bootstrap = json.loads(zipfile.ZipFile(report.path).read("report.json"))["bootstrap"]
    assert [row["id"] for row in bootstrap["models"]] == [
        "whisper",
        "rnnoise",
        "word-aligner",
        "speaker-ecapa",
    ]
    assert {row["state"] for row in bootstrap["models"]} <= {
        "installed",
        "missing",
        "update_needed",
    }
    assert "components" not in bootstrap
    assert set(bootstrap["tools"]) == {"ffmpeg"}


def test_build_bundle_prefers_parent_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import contextmanager

    _stub_health(monkeypatch)
    seen: dict[str, object] = {}

    @contextmanager
    def fake_resolve(*_args: object, **kwargs: object):
        seen.update(kwargs)

        class Task:
            def set_phase(self, *_a: object, **_k: object) -> None:
                return None

            def advance(self, *_a: object, **_k: object) -> None:
                return None

        yield Task()

    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.resolve_progress_task", fake_resolve
    )
    DiagnosticsService().build_bundle(None, out_dir=tmp_path, include_logs=False)
    assert seen.get("prefer_parent") is True


def test_build_bundle_cleans_temp_zip_on_write_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stub_health(monkeypatch)

    def boom(*_a: object, **_k: object):
        raise OSError("disk")

    monkeypatch.setattr("podcast_mcp.services.support.diagnostics.zipfile.ZipFile", boom)
    with pytest.raises(OSError, match="disk"):
        DiagnosticsService().build_bundle(None, out_dir=tmp_path, include_logs=False)
    assert not list(tmp_path.glob("*.zip"))


def test_collect_logs_skips_symlink_to_forbidden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    secret = tmp_path / "episode.sharecut"
    secret.write_text('{"token": "fantastic-acoustic-whale"}', encoding="utf-8")
    leak = logs / "leak.log"
    leak.symlink_to(secret)
    ok = logs / "app.log"
    ok.write_text("ok\n", encoding="utf-8")
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.state_log_dirs",
        lambda: [logs],
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.sidecar_log_candidates",
        lambda: [],
    )
    collected = diagnostics_mod._collect_logs(
        include_logs=True,
        home=tmp_path,
        workspace=None,
    )
    assert collected == {"app.log": "ok"}


def test_http_bundle_ignores_client_out_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fastapi")
    from podcast_mcp.gui.server import create_app

    _stub_health(monkeypatch)
    dest = tmp_path / "downloads"
    dest.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics_host.default_bundle_dir",
        lambda: dest,
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics.default_bundle_dir",
        lambda: dest,
    )
    client = TestClient(create_app())
    created = client.post("/api/diagnostics/bundle", json={"out_dir": str(other)})
    assert created.status_code == 200
    name = created.json()["filename"]
    assert (dest / name).is_file()
    assert not (other / name).exists()


def test_submit_registered_bundle_requires_host_and_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.gui.server import create_app
    from podcast_mcp.services.support.diagnostics import bundle_filename

    client = TestClient(create_app())
    name = bundle_filename()
    unregistered = client.post(
        "/api/diagnostics/submit",
        json={"filename": name, "description": "A sufficiently long description", "consent": True},
    )
    assert unregistered.status_code == 404
    denied = client.post(
        "/api/diagnostics/submit",
        json={"filename": name, "description": "A sufficiently long description", "consent": False},
    )
    assert denied.status_code == 400
    guest = client.post(
        "/api/diagnostics/submit",
        json={"filename": name, "description": "A sufficiently long description", "consent": True},
        headers={"Host": "127.0.0.1:8765", "Origin": "https://evil.example"},
    )
    assert guest.status_code == 403


def test_submit_registered_bundle_and_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    import zipfile

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.services.support.diagnostics import bundle_filename

    app = create_app()
    client = TestClient(app)
    name = bundle_filename()
    with zipfile.ZipFile(tmp_path / name, "w") as archive:
        archive.writestr("report.json", json.dumps({"app_version": "1", "created_at": "now"}))
        archive.writestr("README.txt", "help")
    app.state.diagnostics_bundles = {name: str(tmp_path)}
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics_host.submit_bundle",
        lambda path, *, description: {
            "status": "queued",
            "status_url": "https://relay.example.test/api/reports/abc",
            "support_reference": "R-2345-6789",
            "issue_url": None,
        },
    )
    monkeypatch.setattr(
        "podcast_mcp.services.support.diagnostics_host.get_report_status",
        lambda url: {
            "status": "published",
            "issue_url": "https://github.com/calebn/sharecut-studio/issues/123",
            "support_reference": "R-2345-6789",
        },
    )
    sent = client.post(
        "/api/diagnostics/submit",
        json={"filename": name, "description": "Episode fails to open", "consent": True},
    )
    assert sent.status_code == 200
    assert sent.json()["support_reference"] == "R-2345-6789"
    status = client.get(
        "/api/diagnostics/report-status",
        params={"url": "https://relay.example.test/api/reports/abc"},
    )
    assert status.json()["issue_url"].endswith("/123")
    assert status.json()["support_reference"] == "R-2345-6789"
    unknown = client.get(
        "/api/diagnostics/report-status",
        params={"url": "https://other.example.test/api/reports/abc"},
    )
    assert unknown.status_code == 404


def _make_valid_bundle(path: Path) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("report.json", json.dumps({"app_version": "1.2", "created_at": "now"}))
        archive.writestr("README.txt", "help")
    return path


def test_host_pre_post_ledger_persistence_and_no_secret_leaks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import stat

    import httpx

    from podcast_mcp.services.support import report_submission

    cfg = tmp_path / "cfg"
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", "https://relay.example.test")
    bundle_path = _make_valid_bundle(tmp_path / "bundle.zip")
    secret_desc = "Sensitive local problem description should not stay in ledger"
    seen_posts: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/reports/capabilities":
            return httpx.Response(
                200,
                json={
                    "intake_version": 2,
                    "idempotent_intake": True,
                    "support_reference": True,
                    "retention_days": 30,
                    "idempotency_tombstone_days": 7,
                },
            )
        assert request.url.path == "/api/reports"
        seen_posts.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "status": "queued",
                "status_url": "https://relay.example.test/api/reports/opaque-1",
                "support_reference": "R-7K9M-2P4Q",
                "issue_url": None,
            },
        )

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client

    def patched_client(**kwargs: object) -> httpx.Client:
        return real_client(transport=transport)

    monkeypatch.setattr(report_submission.httpx, "Client", patched_client)
    with caplog.at_level("DEBUG"):
        receipt = report_submission.submit_bundle(bundle_path, description=secret_desc)

    assert receipt == {
        "status": "queued",
        "status_url": "https://relay.example.test/api/reports/opaque-1",
        "support_reference": "R-7K9M-2P4Q",
        "issue_url": None,
    }
    sent_key = str(seen_posts[0]["idempotency_key"])
    assert len(sent_key) >= 32
    assert sent_key not in json.dumps(receipt)
    assert sent_key not in caplog.text

    ledger_path = cfg / "diagnostics_submissions.json"
    assert ledger_path.is_file()
    mode = stat.S_IMODE(ledger_path.stat().st_mode)
    assert mode == 0o600
    ledger_text = ledger_path.read_text(encoding="utf-8")
    assert secret_desc not in ledger_text
    ledger_data = json.loads(ledger_text)
    assert ledger_data["entries"][0]["state"] == "accepted"
    assert ledger_data["entries"][0]["support_reference"] == "R-7K9M-2P4Q"

    # Submitting the exact same (bundle, description) again returns cached receipt with zero new POSTs.
    again = report_submission.submit_bundle(bundle_path, description=secret_desc)
    assert again == receipt
    assert len(seen_posts) == 1


def test_host_lost_response_recovery_and_restart_against_real_relay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx
    from fastapi import FastAPI

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.services.support import report_submission
    from podcast_mcp.services.support.diagnostics import bundle_filename
    from podcast_relay import reports

    cfg = tmp_path / "cfg"
    relay_store = tmp_path / "relay-store"
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", "https://relay.example.test")
    monkeypatch.setenv("PODCAST_REPORT_STORE", str(relay_store))
    monkeypatch.setenv("PODCAST_REPORT_PUBLIC_BASE_URL", "https://relay.example.test")
    monkeypatch.setenv("PODCAST_REPORT_GITHUB_TOKEN", "secret")

    relay_app = FastAPI()
    relay_app.include_router(reports.router)
    relay_client = TestClient(relay_app)

    # First POST hits the real relay (persists bundle + row) then drops the response!
    drop_first_reply = True
    post_count = 0

    def flaky_send(request: httpx.Request) -> httpx.Response:
        nonlocal drop_first_reply, post_count
        res = relay_client.request(
            request.method,
            request.url.raw_path.decode(),
            content=request.content,
            headers=dict(request.headers),
        )
        if request.method == "POST" and request.url.path == "/api/reports":
            post_count += 1
            if drop_first_reply:
                drop_first_reply = False
                raise httpx.ReadTimeout("response lost after relay accepted", request=request)
        return httpx.Response(res.status_code, content=res.content, headers=dict(res.headers))

    flaky_transport = httpx.MockTransport(flaky_send)
    real_client = httpx.Client

    def patched_client(**kwargs: object) -> httpx.Client:
        return real_client(transport=flaky_transport)

    monkeypatch.setattr(report_submission.httpx, "Client", patched_client)

    name = bundle_filename()
    bundle_dir = tmp_path / "bundles"
    bundle_dir.mkdir()
    _make_valid_bundle(bundle_dir / name)

    app1 = create_app()
    app1.state.diagnostics_bundles = {name: str(bundle_dir)}
    client1 = TestClient(app1)

    # Recovery retry inside submit_bundle recovers the original receipt without duplicating.
    res = client1.post(
        "/api/diagnostics/submit",
        json={"filename": name, "description": "Episode hangs on export", "consent": True},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "queued"
    assert body["support_reference"].startswith("R-")
    assert post_count == 2
    assert len(list((relay_store / "bundles").glob("*.zip"))) == 1

    # Simulate relay publishing to fake GitHub, then host restart (fresh FastAPI app).
    monkeypatch.setattr(
        reports,
        "_publish",
        lambda *_, **__: "https://github.com/calebn/sharecut-studio/issues/555",
    )
    reports.process_queue(relay_store, "https://relay.example.test", "secret")

    app2 = create_app()
    client2 = TestClient(app2)
    # Even though app2 has an empty in-memory diagnostics_report_statuses, ledger authorizes it.
    status = client2.get("/api/diagnostics/report-status", params={"url": body["status_url"]})
    assert status.status_code == 200
    assert status.json() == {
        "status": "published",
        "issue_url": "https://github.com/calebn/sharecut-studio/issues/555",
        "support_reference": body["support_reference"],
    }


def test_host_legacy_relay_refuses_unsafe_auto_retry_on_ambiguous_loss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.services.support import report_submission
    from podcast_mcp.services.support.diagnostics import bundle_filename

    cfg = tmp_path / "cfg"
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", "https://relay.example.test")

    post_attempts = 0

    def legacy_handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_attempts
        if request.url.path == "/api/reports/capabilities":
            return httpx.Response(404, json={"detail": "Not Found"})
        if request.url.path == "/api/reports":
            post_attempts += 1
            body = json.loads(request.content)
            assert "idempotency_key" not in body
            raise httpx.ReadTimeout("lost response on legacy relay", request=request)
        raise AssertionError(f"unexpected path: {request.url.path}")

    transport = httpx.MockTransport(legacy_handler)
    real_client = httpx.Client
    monkeypatch.setattr(
        report_submission.httpx, "Client", lambda **kwargs: real_client(transport=transport)
    )

    name = bundle_filename()
    bundle_dir = tmp_path / "bundles"
    bundle_dir.mkdir()
    _make_valid_bundle(bundle_dir / name)

    app = create_app()
    app.state.diagnostics_bundles = {name: str(bundle_dir)}
    client = TestClient(app)

    first = client.post(
        "/api/diagnostics/submit",
        json={"filename": name, "description": "Legacy relay drops reply", "consent": True},
    )
    assert first.status_code == 504
    assert first.headers["X-Sharecut-Error-Code"] == "report_submission_ambiguous"
    assert post_attempts == 1

    # Subsequent call with the same payload also refuses automatic POST retry.
    second = client.post(
        "/api/diagnostics/submit",
        json={"filename": name, "description": "Legacy relay drops reply", "consent": True},
    )
    assert second.status_code == 504
    assert second.headers["X-Sharecut-Error-Code"] == "report_submission_ambiguous"
    assert post_attempts == 1


@pytest.mark.parametrize(
    ("relay_status", "headers", "expected_http", "expected_code", "expected_outcome"),
    [
        (409, {}, 409, "report_idempotency_conflict", "terminal"),
        (410, {}, 410, "report_idempotency_expired", "terminal"),
        (400, {}, 400, "report_submit_rejected", "terminal"),
        (413, {}, 400, "report_submit_rejected", "terminal"),
        (429, {"Retry-After": "45"}, 429, "report_relay_rate_limited", "retryable"),
        (503, {}, 502, "report_relay_unavailable", "retryable"),
    ],
)
def test_host_error_classification_and_route_propagation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    relay_status: int,
    headers: dict[str, str],
    expected_http: int,
    expected_code: str,
    expected_outcome: str,
) -> None:
    import httpx

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.services.support import ReportSubmissionError, report_submission
    from podcast_mcp.services.support.diagnostics import bundle_filename

    cfg = tmp_path / "cfg"
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", "https://relay.example.test")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/reports/capabilities":
            return httpx.Response(200, json={"intake_version": 2, "idempotent_intake": True})
        return httpx.Response(relay_status, headers=headers, json={"detail": "err"})

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client
    monkeypatch.setattr(
        report_submission.httpx, "Client", lambda **kwargs: real_client(transport=transport)
    )

    bundle_path = _make_valid_bundle(tmp_path / "b.zip")
    with pytest.raises(ReportSubmissionError) as exc_info:
        report_submission.submit_bundle(bundle_path, description="Check error classification")
    assert exc_info.value.code == expected_code
    assert exc_info.value.outcome == expected_outcome

    # Also verify HTTP route propagation on a fresh bundle.
    name = bundle_filename()
    bundle_dir = tmp_path / "bundles"
    bundle_dir.mkdir()
    _make_valid_bundle(bundle_dir / name)
    app = create_app()
    app.state.diagnostics_bundles = {name: str(bundle_dir)}
    res = TestClient(app).post(
        "/api/diagnostics/submit",
        json={"filename": name, "description": "Route error propagation check", "consent": True},
    )
    assert res.status_code == expected_http
    assert res.headers["X-Sharecut-Error-Code"] == expected_code


def test_host_rejects_malformed_or_leaked_support_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    from podcast_mcp.services.support import ReportSubmissionError, report_submission

    cfg = tmp_path / "cfg"
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", "https://relay.example.test")
    bundle_path = _make_valid_bundle(tmp_path / "b.zip")

    def bad_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/reports/capabilities":
            return httpx.Response(200, json={"intake_version": 2, "idempotent_intake": True})
        return httpx.Response(
            200,
            json={
                "status": "queued",
                "status_url": "https://relay.example.test/api/reports/R-2345-6789",
                "support_reference": "R-2345-6789",
                "issue_url": None,
            },
        )

    transport = httpx.MockTransport(bad_handler)
    real_client = httpx.Client
    monkeypatch.setattr(
        report_submission.httpx, "Client", lambda **kwargs: real_client(transport=transport)
    )
    with pytest.raises(ReportSubmissionError) as exc_info:
        report_submission.submit_bundle(bundle_path, description="Rejects matching report id")
    assert exc_info.value.code == "report_relay_response_invalid"


def test_ledger_reuses_pending_and_ambiguous_key_in_tombstone_window_30_to_37_days(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    from podcast_mcp.services.support import report_submission
    from podcast_mcp.util.diagnostics_bundle_contract import (
        canonical_report_payload_digest,
        generate_idempotency_key,
    )

    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", "https://relay.example.test")

    bundle_path = _make_valid_bundle(tmp_path / "tombstone.zip")
    description = "Retry aged 33 days should honor 37-day tombstone"
    digest = canonical_report_payload_digest(description, bundle_path.read_bytes())
    saved_key = generate_idempotency_key()
    now = 1_750_000_000.0
    age_33_days = now - (33 * 86400)

    # 1. Ambiguous/pending entry aged 33 days (inside 30d..37d tombstone window) MUST reuse saved_key.
    (cfg / "diagnostics_submissions.json").write_text(
        json.dumps(
            {
                "version": 1,
                "entries": [
                    {
                        "relay_url": "https://relay.example.test",
                        "payload_digest": digest,
                        "idempotency_key": saved_key,
                        "relay_supports_idempotency": True,
                        "state": "ambiguous",
                        "created_at": age_33_days,
                        "status_url": None,
                        "support_reference": None,
                        "status": None,
                        "issue_url": None,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(report_submission.time, "time", lambda: now)

    seen_keys: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/reports/capabilities":
            raise AssertionError("should not probe capabilities when reusing saved tombstone key")
        body = json.loads(request.content)
        seen_keys.append(str(body["idempotency_key"]))
        return httpx.Response(410, json={"detail": "idempotency key expired"})

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client
    monkeypatch.setattr(
        report_submission.httpx, "Client", lambda **kwargs: real_client(transport=transport)
    )

    with pytest.raises(report_submission.ReportSubmissionError) as exc_info:
        report_submission.submit_bundle(bundle_path, description=description)
    assert exc_info.value.code == "report_idempotency_expired"
    assert seen_keys == [saved_key]

    # 2. Accepted entry aged 33 days still expires at the 30-day retention boundary.
    decision = report_submission._evaluate_existing_entry(
        report_submission._LedgerEntry(
            relay_url="https://relay.example.test",
            payload_digest=digest,
            created_at=age_33_days,
            idempotency_key=saved_key,
            relay_supports_idempotency=True,
            state="accepted",
            status_url="https://relay.example.test/api/reports/old-1",
            support_reference="R-2345-6789",
            status="published",
            issue_url="https://github.com/calebn/sharecut-studio/issues/1",
            raw={},
        ),
        now=now,
    )
    assert decision.needs_probe is True
    assert decision.receipt is None


def test_run_doctor_checks_handles_ffmpeg_pair_error_and_timebase(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import MagicMock

    from podcast_mcp.models import EpisodeProject
    from podcast_mcp.services.support.doctor import run_doctor_checks
    from podcast_mcp.util.binaries import FFmpegPairResolutionError

    monkeypatch.setenv("PODCAST_MCP_CACHE", str(tmp_path / "cache"))
    (tmp_path / "cache").mkdir()
    monkeypatch.setattr(
        "podcast_mcp.services.support.doctor.FFmpegEngine",
        MagicMock(side_effect=FFmpegPairResolutionError("no matching pair")),
    )
    monkeypatch.setattr(
        "podcast_mcp.engines.timebase_qc.timebase_qc_report",
        MagicMock(
            return_value={
                "tracks": {
                    "host": {
                        "max_drift_sec": 0.25,
                        "unmapped_words": 2,
                        "zero_length_words": 1,
                        "inverted_words": 3,
                    }
                },
                "issues": ["clip gap exceeds tolerance"],
            }
        ),
    )

    ep = EpisodeProject.create("ep-tb", str(tmp_path / "ws"))
    report = run_doctor_checks(ep)

    ffmpeg_fail = [c for c in report.checks if c.message == "ffmpeg: no matching pair"]
    tb_ok = [c for c in report.checks if c.message.startswith("timebase host:")]
    tb_warn = [c for c in report.checks if c.message == "timebase: clip gap exceeds tolerance"]
    assert len(ffmpeg_fail) == 1
    assert ffmpeg_fail[0].status == "fail"
    assert ffmpeg_fail[0].err is True
    assert len(tb_ok) == 1
    assert tb_ok[0].status == "ok"
    assert (
        tb_ok[0].message
        == "timebase host: max_drift=0.2s, unmapped_words=2, zero_length_words=1, inverted_words=3"
    )
    assert len(tb_warn) == 1
    assert tb_warn[0].status == "warn"
    assert tb_warn[0].err is True
