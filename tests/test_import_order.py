from __future__ import annotations

import subprocess
import sys

import pytest

# Modules that have previously broken when imported as the very first thing in a
# fresh process (before anything else has "warmed" the module graph in a safe
# order). Regular pytest runs never catch this: by the time these tests import
# anything, other test files have usually already imported the package in some
# safe order, hiding the cycle. Each check below runs in a genuinely fresh
# subprocess so it reproduces the real failure mode.
#
# Root cause (fixed): engines/timeline_render.py used to import clip_timeline_end
# from engines/clips_ops.py, which (via the edits package __init__) transitively
# imports edits/cut_quality.py and edits/audio_cache.py, both of which import
# back from engines/audio_audit.py -- a real cycle if audio_audit.py (or anything
# that imports engines/timemap.py, which imports engines/timeline_render.py) is
# the first module touched. Fixed by moving the trivial clip_timeline_end
# calculation onto Clip.timeline_end (models/timeline.py), which has no
# dependency on edits/ at all -- see models/timeline.py::Clip.timeline_end.
COLD_IMPORT_TARGETS = [
    "podcast_mcp.services.support",
    "podcast_mcp.services.pipeline",
    "podcast_mcp.services.app",
    "podcast_mcp.services.session_sync",
    "podcast_mcp.cli.setup_cmd",
    "podcast_mcp.cli.config_cmd",
    "podcast_mcp.gui.routes.diagnostics",
    "podcast_mcp.engines.audio_audit",
    "podcast_mcp.engines.pcm_cache",
    "podcast_mcp.engines.analysis_policy",
    "podcast_mcp.engines.timeline_render",
    "podcast_mcp.engines.timemap",
    "podcast_mcp.edits.cut_quality",
    "podcast_mcp.edits.program_remap",
    "podcast_mcp.edits.comment_remap",
    "podcast_mcp.engines.camera_frame",
    "podcast_mcp.edits.audio_cache",
    "podcast_mcp.edits.inaudible_cuts",
    "podcast_mcp.edits.breath_detect",
    "podcast_mcp.edits.tighten.apply",
    "podcast_mcp.edits.tighten.prepare",
    "podcast_mcp.edits.tighten",
    "podcast_mcp.edits",
    "podcast_mcp.mcp.server",
    "podcast_mcp.cli.main",
]


@pytest.mark.parametrize("module", COLD_IMPORT_TARGETS)
def test_module_imports_cleanly_as_first_import_in_fresh_process(module: str):
    result = subprocess.run(
        [sys.executable, "-c", f"import {module}"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, (
        f"cold import of {module!r} failed (likely a circular import "
        f"reintroduced):\n{result.stderr}"
    )


def test_local_config_cli_does_not_require_gui_http_client() -> None:
    script = """
import sys
sys.modules['httpx'] = None
from typer.testing import CliRunner
from podcast_mcp.cli.main import app
result = CliRunner().invoke(app, ['config', 'check', '--mode', 'local'])
print(result.stdout, end='')
assert 'podcast_mcp.services.support.diagnostics' not in sys.modules
assert 'podcast_mcp.services.support.report_submission' not in sys.modules
raise SystemExit(result.exit_code)
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        "[ok] local mode needs no relay, object store, account, or CDN\n"
        "[ok] distribution profile: not required for local mode\n"
        "Configuration is valid for local mode.\n"
    )


def test_pipeline_facade_resolves_cached_real_objects() -> None:
    import pytest

    import podcast_mcp.services.pipeline as pipeline
    from podcast_mcp.services.pipeline.config import merge_pipeline_config
    from podcast_mcp.services.pipeline.service import PipelineService

    assert pipeline.PipelineService is PipelineService
    assert pipeline.PipelineService is pipeline.PipelineService
    assert pipeline.merge_pipeline_config is merge_pipeline_config
    missing = "missing"
    with pytest.raises(AttributeError, match="has no attribute 'missing'"):
        getattr(pipeline, missing)


def test_pipeline_config_cli_does_not_require_http_client() -> None:
    script = """
import sys
sys.modules['httpx'] = None
from typer.testing import CliRunner
from podcast_mcp.cli.main import app
result = CliRunner().invoke(app, ['pipeline', 'config', '--json'])
assert result.exit_code == 0, result.exception
assert 'podcast_mcp.services.support.report_submission' not in sys.modules
assert 'podcast_mcp.services.support.diagnostics' not in sys.modules
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stderr


def test_app_and_session_sync_facades_resolve_cached_objects() -> None:
    import podcast_mcp.services.app as app_services
    import podcast_mcp.services.session_sync as session_sync
    from podcast_mcp.services.app.fanout_hub import FanoutHub
    from podcast_mcp.services.app.gui_launch import GuiLaunchResult
    from podcast_mcp.services.app.workspace import ProjectWorkspace
    from podcast_mcp.services.session_sync.authz import ensure_non_loopback_session_auth

    assert app_services.ProjectWorkspace is ProjectWorkspace
    assert app_services.ProjectWorkspace is app_services.ProjectWorkspace
    assert app_services.FanoutHub is FanoutHub
    assert app_services.GuiLaunchResult is GuiLaunchResult
    assert session_sync.ensure_non_loopback_session_auth is ensure_non_loopback_session_auth
    missing = "missing"
    with pytest.raises(AttributeError, match="has no attribute 'missing'"):
        getattr(app_services, missing)
    with pytest.raises(AttributeError, match="has no attribute 'missing'"):
        getattr(session_sync, missing)


def test_cli_help_does_not_require_gui_http_client() -> None:
    script = """
import sys
sys.modules['httpx'] = None
from typer.testing import CliRunner
from podcast_mcp.cli.main import app
result = CliRunner().invoke(app, ['--help'])
assert result.exit_code == 0, result.exception
assert 'Usage:' in result.stdout
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stderr
