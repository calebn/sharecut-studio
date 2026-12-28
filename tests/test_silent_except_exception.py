"""Shrink-only AST ratchet for #3123 item 10b: silent broad ``except`` handlers under ``src/podcast_mcp``.

Broad exception handlers (bare ``except:``, ``except Exception:``, ``except BaseException:``, or
tuples containing ``Exception`` / ``BaseException``) that neither re-raise nor log hide failures
from operators, tests, and support diagnostics.

The scanner is AST-only and flags any ``ast.ExceptHandler`` whose type is ``None`` or includes
``Exception`` / ``BaseException`` and whose body contains no ``ast.Raise`` and no logging call
(``debug`` / ``info`` / ``warning`` / ``warn`` / ``error`` / ``exception`` / ``critical`` / ``log``
on a logger/attribute, excluding math/numpy ``log``).

``SILENT_BROAD_EXCEPTS`` caps the remaining count per file. A file absent from it allows 0. A
count above its cap fails, so no new silent broad handler can be added. A count below its cap does
not fail, so parallel PRs converting handlers in different files stay independent; lower the cap in
the conversion PR. A separate check fails any entry with cap <= 0 or 0 remaining handlers so cleaned
files cannot linger.
"""

from __future__ import annotations

import ast
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from share_patches import patch_share

SRC = Path(__file__).resolve().parents[1] / "src" / "podcast_mcp"

# Baseline: 79 -> Slice 1: 46 -> Slice 2: 28 (Permanent Keep only).
SILENT_BROAD_EXCEPTS: dict[str, int] = {
    # Permanent Keep (4 pinned EVIDENCE_MODULES — do not modify without bumping EVIDENCE_RECORD_REV)
    "engines/ffmpeg/__init__.py": 1,  # pinned evidence module: captures failure for subprocess guard
    "engines/track_evidence.py": 3,  # pinned evidence module: captures worker exceptions/returns None
    # Permanent Keep (9 helper-logged via guest_http_error / guest_ws_error / _log_recovery_failure)
    "gui/middleware_share_identity.py": 1,  # helper-logged by guest_http_error(..., logger=log)
    "gui/routes/record_share.py": 1,  # helper-logged by guest_ws_error(..., logger=log)
    "gui/routes/record_ws_guest.py": 1,  # helper-logged by guest_ws_error(..., logger=log)
    "services/record/guest_turns.py": 1,  # helper-logged by the route's classify(exc)
    "gui/routes/review_share.py": 2,  # helper-logged by guest_ws_error(..., logger=log)
    "project/history/rollback.py": 3,  # helper-logged by _log_recovery_failure(...)
    # Permanent Keep (3 logging-recursion guards inside logging.Filter)
    "gui/log_redaction.py": 3,  # inside logging.Filter.filter(); logging here would recurse
    # Permanent Keep (11 intentional capture / re-raise / IPC / status boundaries)
    "engines/audio_audit.py": 1,  # L336: returns exc from parallel worker to caller
    "engines/play_audit.py": 1,  # captures duration_error for stem staleness decision
    "gui/embedded_boot.py": 1,  # pre-logging boot diagnostics printed directly to stderr
    "gui/routes/diagnostics.py": 1,  # intentionally drops unopenable project error to fixed code
    "services/collaboration/tunnel.py": 1,  # captures exc into classify_failure(exc)
    "services/jobs/manager.py": 1,  # records job failure status under job._lock
    "services/remote_mcp/progress.py": 1,  # captures err = exc to re-raise after sink cleanup
    "services/remote_mcp/protocol.py": 1,  # converts tool exception into JSON-RPC _tool_failure
    "util/hf_fetch_child.py": 1,  # child IPC: serializes describe(exc) to stdout JSON
    "util/model_manifest.py": 1,  # stores BaseException into Future outcome.set_exception(exc)
    "util/registry_cleanup.py": 1,  # attaches note or preserves first BaseException to re-raise
}

_BROAD_NAMES = frozenset({"Exception", "BaseException"})
_LOG_METHODS = frozenset(
    {"debug", "info", "warning", "warn", "error", "exception", "critical", "log"}
)
_NON_LOGGER_BASES = frozenset({"math", "np", "numpy", "cmath"})


def _is_broad_type(node: ast.expr | None) -> bool:
    if node is None:
        return True
    if isinstance(node, ast.Name):
        return node.id in _BROAD_NAMES
    if isinstance(node, ast.Tuple):
        return any(_is_broad_type(elt) for elt in node.elts)
    return False


def _is_log_call(node: ast.Call) -> bool:
    func = node.func
    if not isinstance(func, ast.Attribute) or func.attr not in _LOG_METHODS:
        return False
    return not (
        func.attr == "log"
        and isinstance(func.value, ast.Name)
        and func.value.id in _NON_LOGGER_BASES
    )


def _has_raise_or_log(body: list[ast.stmt]) -> bool:
    stack: list[ast.AST] = list(body)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Raise):
            return True
        if isinstance(node, ast.Call) and _is_log_call(node):
            return True
        if not isinstance(
            node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.ExceptHandler
        ):
            stack.extend(ast.iter_child_nodes(node))
    return False


def scan_source(source: str, filename: str = "<string>") -> list[int]:
    """Line numbers of silent broad ``except`` handlers in ``source``."""
    tree = ast.parse(source, filename=filename)
    lines = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.ExceptHandler)
        and _is_broad_type(node.type)
        and not _has_raise_or_log(node.body)
    ]
    return sorted(lines)


_SCAN_CACHE: dict[Path, dict[str, list[int]]] = {}


def _silent_broad_lines() -> dict[str, list[int]]:
    """Silent broad ``except`` line numbers per file; scanned once per SRC root."""
    if SRC not in _SCAN_CACHE:
        found: dict[str, list[int]] = {}
        for path in sorted(SRC.rglob("*.py")):
            rel = path.relative_to(SRC).as_posix()
            try:
                source = path.read_text(encoding="utf-8-sig")
            except UnicodeDecodeError as exc:
                raise ValueError(f"{rel}: source is not valid UTF-8") from exc
            lines = scan_source(source, filename=rel)
            if lines:
                found[rel] = lines
        _SCAN_CACHE[SRC] = found
    return _SCAN_CACHE[SRC]


def _silent_broad_counts() -> dict[str, int]:
    return {name: len(lines) for name, lines in _silent_broad_lines().items()}


def _violations(
    counts: dict[str, int],
    caps: dict[str, int],
    lines: dict[str, list[int]] | None = None,
) -> list[str]:
    """Files above their cap. A file absent from ``caps`` allows 0."""
    return [
        f"{name}: {counts[name]} silent broad except(s), allowed {caps.get(name, 0)}"
        f"{f' (lines {lines[name]})' if lines and name in lines else ''}. "
        "Narrow to concrete exceptions or log with exc_info=True."
        for name in sorted(counts)
        if counts[name] > caps.get(name, 0)
    ]


def _stale(counts: dict[str, int], caps: dict[str, int]) -> list[str]:
    """Entries with cap <= 0 or no remaining silent broad excepts."""
    return [
        f"{name}: SILENT_BROAD_EXCEPTS entry is stale "
        f"({'cap <= 0' if caps[name] <= 0 else 'none left'}); delete it."
        for name in sorted(caps)
        if caps[name] <= 0 or name not in counts
    ]


def test_silent_broad_excepts_stay_within_allowlist() -> None:
    problems = _violations(_silent_broad_counts(), SILENT_BROAD_EXCEPTS, _silent_broad_lines())
    assert not problems, "\n".join(problems)


def test_silent_broad_except_allowlist_has_no_stale_entries() -> None:
    stale = _stale(_silent_broad_counts(), SILENT_BROAD_EXCEPTS)
    assert not stale, "\n".join(stale)


def test_the_violation_check_fails_only_above_a_cap() -> None:
    assert _violations({"a.py": 2}, {"a.py": 2}) == []
    assert _violations({"a.py": 1}, {"a.py": 2}) == []
    over = _violations({"a.py": 3}, {"a.py": 2})
    assert len(over) == 1
    assert "3 silent broad except(s), allowed 2" in over[0]
    assert "allowed 0" in _violations({"new.py": 1}, {})[0]
    assert "(lines [4, 9])" in _violations({"a.py": 2}, {}, {"a.py": [4, 9]})[0]
    assert "allowed 0" in _violations({"new.py": 1}, {"new.py": 0})[0]


def test_the_stale_check_flags_non_positive_cap_and_cleaned_file() -> None:
    assert _stale({"a.py": 1}, {"a.py": 2}) == []
    assert len(_stale({"a.py": 1}, {"a.py": 0})) == 1
    assert len(_stale({}, {"gone.py": 2})) == 1
    assert len(_stale({"a.py": 1}, {"a.py": 0, "gone.py": 2})) == 2


@pytest.mark.parametrize(
    "handler",
    [
        "except:\n        return None",
        "except Exception:\n        pass",
        "except BaseException as exc:\n        x = str(exc)",
        "except (ValueError, Exception):\n        return 0",
        "except (OSError, BaseException):\n        return False",
    ],
)
def test_scanner_flags_silent_broad_handlers(handler: str) -> None:
    source = f"def f():\n    try:\n        work()\n    {handler}\n"
    assert scan_source(source) == [4]


@pytest.mark.parametrize(
    "handler",
    [
        "except OSError:\n        return None",
        "except (ValueError, KeyError):\n        pass",
        "except Exception:\n        log.debug('failed', exc_info=True)\n        return None",
        "except Exception as exc:\n        logger.warning('failed: %s', exc)",
        "except Exception as exc:\n        log.log(logging.DEBUG, 'failed: %s', exc)",
        "except Exception:\n        raise",
        "except BaseException:\n        cleanup()\n        raise",
    ],
)
def test_scanner_allows_narrow_logged_and_reraised_handlers(handler: str) -> None:
    source = f"def f():\n    try:\n        work()\n    {handler}\n"
    assert scan_source(source) == []


def test_scanner_does_not_credit_nested_function_logging_or_math_log() -> None:
    source = (
        "import math\n"
        "def f():\n"
        "    try:\n"
        "        work()\n"
        "    except Exception:\n"
        "        def inner():\n"
        "            log.debug('nested')\n"
        "        return math.log(2)\n"
    )
    assert scan_source(source) == [5]


def test_scanner_does_not_credit_nested_except_or_class_logging() -> None:
    source = (
        "def f():\n"
        "    try:\n"
        "        work()\n"
        "    except Exception:\n"
        "        try:\n"
        "            cleanup()\n"
        "        except OSError:\n"
        "            log.debug('inner failed')\n"
        "        class Local:\n"
        "            def m(self):\n"
        "                raise RuntimeError('nested')\n"
        "        return None\n"
    )
    assert scan_source(source) == [4]


def test_a_bad_source_file_is_named_and_a_bom_is_tolerated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "bom.py").write_bytes(b"\xef\xbb\xbfx = 1\n")
    monkeypatch.setattr(f"{__name__}.SRC", tmp_path)
    assert _silent_broad_counts() == {}
    with pytest.raises(SyntaxError, match=r"bad\.py"):
        scan_source("def f(:\n", filename="bad.py")
    (tmp_path / "latin.py").write_bytes(b"x = '\xe9'\n")
    _SCAN_CACHE.pop(tmp_path, None)
    with pytest.raises(ValueError, match=r"latin\.py"):
        _silent_broad_lines()


def test_converted_edits_fallbacks_preserve_behavior_and_log_debug(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.edits import acoustic_word, join_cost_spectral
    from podcast_mcp.models import EditDecision

    caplog.set_level(logging.DEBUG)

    decision = EditDecision(id="e1", track_id="t1", start=0.0, end=0.5, reason="filler:acoustic")
    skips: dict[str, int] = {}

    def _boom_transcribe(_samples: np.ndarray, _lang: str | None) -> str:
        raise RuntimeError("boom-transcribe")

    flagged = acoustic_word.flag_possible_words(
        [decision],
        lambda _tid, _s, _e: np.ones(1600, dtype=np.float32),
        _boom_transcribe,
        {"t1": "en"},
        skip_counts=skips,
    )
    assert flagged == 0
    assert skips["word_probe:failed"] == 1
    assert any(
        "Word probe failed" in rec.message and rec.exc_info is not None
        for rec in caplog.records
        if rec.levelno == logging.DEBUG
    )

    caplog.clear()

    def _boom_lpc(_frame: np.ndarray, _order: int) -> np.ndarray:
        raise ValueError("singular")

    monkeypatch.setattr(join_cost_spectral, "lpc_burg", _boom_lpc)
    side = join_cost_spectral.measure_spectral_side(
        np.ones(2000, dtype=np.float32), sample_rate=16_000, from_end=True
    )
    assert side.lsf is None
    assert any(
        "LSF estimation failed" in rec.message and rec.exc_info is not None
        for rec in caplog.records
        if rec.levelno == logging.DEBUG
    )


def test_converted_engines_mcp_and_hardware_fallbacks_log_debug(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.engines import vad_silero, whisper_device
    from podcast_mcp.services.document_sync import edit_commands
    from podcast_mcp.util import hardware

    caplog.set_level(logging.DEBUG)

    monkeypatch.setattr(
        vad_silero, "model_path", lambda: (_ for _ in ()).throw(RuntimeError("bad"))
    )
    import importlib.util

    monkeypatch.setattr(importlib.util, "find_spec", lambda _name: object())
    assert vad_silero.is_available() is False
    assert any(
        "Silero VAD model unavailable" in rec.message and rec.exc_info is not None
        for rec in caplog.records
        if rec.levelno == logging.DEBUG
    )

    caplog.clear()
    profile = hardware.HardwareProfile(
        system="Linux",
        machine="x86_64",
        apple_silicon=False,
        cuda=None,
        directml=False,
        onnx_providers=(),
        ctranslate2_cuda_devices=1,
        physical_cores=4,
        logical_cores=8,
        effective_cores=4,
        ram_bytes=8 << 30,
    )
    placement = whisper_device.choose_placement(
        "tiny",
        profile=profile,
        preference="auto",
        compute_types=lambda: (_ for _ in ()).throw(RuntimeError("cuda query failed")),
    )
    assert placement.device == "cpu"
    assert "could not be queried" in (placement.reason or "")
    assert any(
        "CUDA compute type probe failed" in rec.message and rec.exc_info is not None
        for rec in caplog.records
        if rec.levelno == logging.DEBUG
    )

    caplog.clear()
    monkeypatch.setattr(
        edit_commands.ProjectWorkspace,
        "open",
        lambda _p: (_ for _ in ()).throw(RuntimeError("broken")),
    )
    assert edit_commands._audit_proposed_edits("/nonexistent", ["e1"]) == ({}, False)
    assert any(
        "Advisory edit audit failed" in rec.message and rec.exc_info is not None
        for rec in caplog.records
        if rec.levelno == logging.DEBUG
    )

    caplog.clear()
    fake_ct2 = SimpleNamespace(
        get_cuda_device_count=lambda: (_ for _ in ()).throw(RuntimeError("no driver"))
    )
    monkeypatch.setitem(sys.modules, "ctranslate2", fake_ct2)
    assert hardware._ctranslate2_cuda_devices() == 0
    assert any(
        "CTranslate2 CUDA device probe failed" in rec.message and rec.exc_info is not None
        for rec in caplog.records
        if rec.levelno == logging.DEBUG
    )


def test_converted_gui_and_services_fallbacks_preserve_behavior_and_log_debug(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import io
    import json
    import zipfile

    import httpx

    from podcast_mcp.gui import server as gui_server
    from podcast_mcp.services.collaboration import review_shares, share_page
    from podcast_mcp.services.document import play_stems
    from podcast_mcp.services.pipeline import config as pipeline_config
    from podcast_mcp.services.pipeline import export_config
    from podcast_mcp.services.support import diagnostics_outbox
    from podcast_mcp.services.support.report_submission import RelayCapabilities, ReportReceipt

    caplog.set_level(logging.DEBUG)

    # 1. services/pipeline/export_config.py -> read_export_settings fallback
    monkeypatch.setattr(
        pipeline_config,
        "run_defaults_for",
        lambda _p: (_ for _ in ()).throw(RuntimeError("bad defaults")),
    )
    assert export_config.read_export_settings(tmp_path / "ep.podcast.json") == {
        "status": "unavailable",
        "code": "export_settings_unavailable",
    }
    assert any(
        "Failed to read export settings" in rec.message and rec.exc_info is not None
        for rec in caplog.records
        if rec.levelno == logging.DEBUG
    )

    # 2. services/document/play_stems.py -> _wav_peak_abs fallback
    caplog.clear()
    bad_wav = tmp_path / "broken.wav"
    bad_wav.write_bytes(b"not-a-wav")
    assert play_stems._wav_peak_abs(bad_wav) is None
    assert any(
        "Could not measure WAV peak" in rec.message and rec.exc_info is not None
        for rec in caplog.records
        if rec.levelno == logging.DEBUG
    )

    # 3. services/collaboration/review_shares.py -> resolve_share fallback without leaking token
    caplog.clear()
    secret_token = "secret-share-token-never-log"
    monkeypatch.setattr(
        review_shares,
        "get_share_registry",
        lambda _p=None: (_ for _ in ()).throw(RuntimeError("registry locked")),
    )
    assert review_shares.resolve_share(secret_token, registry_path=tmp_path / "reg.sqlite") is None
    assert any(
        "Share registry lookup failed" in rec.message and rec.exc_info is not None
        for rec in caplog.records
        if rec.levelno == logging.DEBUG
    )
    assert secret_token not in caplog.text

    # 4. services/collaboration/share_page.py -> render_share_spa_html version label fallback
    caplog.clear()
    patch_share(
        monkeypatch,
        "open_share_workspace",
        lambda _t: (
            {"review_version_id": "v1"},
            SimpleNamespace(project=SimpleNamespace(meta=SimpleNamespace(name="Ep Title"))),
        ),
    )
    monkeypatch.setattr("podcast_mcp.services.share_auth.access_required", lambda _r: False)
    monkeypatch.setattr(
        share_page,
        "get_version",
        lambda _p, _v: (_ for _ in ()).throw(RuntimeError("missing version")),
    )
    monkeypatch.setattr(share_page, "share_audio_url_for_preview", lambda *a, **kw: None)
    rendered = share_page.render_share_spa_html(
        secret_token,
        index_html='<html><head><title>ShareCut</title></head><body><div id="root"></div></body></html>',
        public_origin="https://share.example",
    )
    assert "Review of Ep Title" in rendered
    assert any(
        "Share SPA review version label lookup failed" in rec.message and rec.exc_info is not None
        for rec in caplog.records
        if rec.levelno == logging.DEBUG
    )
    assert secret_token not in caplog.text

    # 5. services/support/diagnostics_outbox.py -> refresh_received_statuses fallback without leaking status_url
    caplog.clear()
    monkeypatch.setenv("PODCAST_REPORT_RELAY_URL", "https://relay.example")
    bundle = tmp_path / "bundle.zip"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "report.json",
            json.dumps({"app_version": "1.0.0", "created_at": "2026-12-04T00:00:00Z"}),
        )
        zf.writestr("README.txt", "Diagnostics bundle for test.\n")
    bundle.write_bytes(buf.getvalue())
    secret_status_url = "https://relay.example/api/reports/status?token=secret-status-tok"
    svc = diagnostics_outbox.DiagnosticsOutboxService(
        root=tmp_path / "outbox",
        clock=lambda: 1_760_000_000.0,
        probe_capabilities=lambda _u: RelayCapabilities(
            intake_version=1,
            idempotent_intake=True,
            support_reference=True,
            retention_days=30,
            idempotency_tombstone_days=7,
        ),
        send_attempt=lambda **_kw: ReportReceipt(
            status="received",
            status_url=secret_status_url,
            support_reference="R-1",
            issue_url=None,
        ),
        fetch_status=lambda *_a, **_kw: httpx.Response(
            503, request=httpx.Request("GET", secret_status_url)
        ).raise_for_status(),
    )
    svc.enqueue(
        bundle,
        description="Something broke",
        consent=True,
        deferred_consent=True,
        probe_relay=False,
    )
    assert svc.process_once() is True
    caplog.clear()
    assert svc.refresh_received_statuses() == 0
    assert any(
        "Diagnostics status poll failed for entry" in rec.message
        and "HTTPStatusError" in rec.message
        and rec.exc_info is None
        for rec in caplog.records
        if rec.levelno == logging.DEBUG
    )
    assert secret_status_url not in caplog.text
    assert "secret-status-tok" not in caplog.text

    # 6. gui/server.py -> _project_mismatch_page fallback
    caplog.clear()
    index_path = tmp_path / "index.html"
    index_path.write_text(
        "<html><head><title>App</title></head><body></body></html>", encoding="utf-8"
    )
    served = tmp_path / "my-episode"
    monkeypatch.setattr(
        "podcast_mcp.models.load_project",
        lambda _p: (_ for _ in ()).throw(RuntimeError("unreadable")),
    )
    monkeypatch.setattr(gui_server, "page_credential_query", lambda _req: {})
    resp = gui_server._project_mismatch_page(SimpleNamespace(query_params={}), served, index_path)
    assert resp.status_code == 403
    assert b'"name": "my-episode"' in resp.body
    assert any(
        "Failed to read project name for mismatch page" in rec.message and rec.exc_info is not None
        for rec in caplog.records
        if rec.levelno == logging.DEBUG
    )
