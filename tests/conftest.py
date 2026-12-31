from __future__ import annotations

import atexit
import contextlib
import faulthandler
import functools
import json
import logging
import multiprocessing as mp
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from actors import HOST_PERSON
from podcast_mcp.cli.actor_boundary import AGENT_MARKERS
from podcast_mcp.config.defaults import repo_root
from podcast_mcp.config.runtime import forget_non_enrolling_relays
from podcast_mcp.engines import timeline_render
from podcast_mcp.models import EpisodeProject, Track, load_project, save_project
from podcast_mcp.models.actor import ACTOR_ENV_VAR, acting_as
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.review_shares import create_share
from podcast_mcp.services.collaboration.share_capabilities import ALL_CAPABILITIES
from podcast_mcp.services.collaboration.share_registry import reset_share_registry_for_tests
from podcast_mcp.services.remote_mcp.limits import reset_host_limiters_for_tests
from podcast_mcp.util import object_store as object_store_util
from podcast_mcp.util import pinned_media
from podcast_mcp.util.binaries import resolve_ffmpeg
from podcast_mcp.util.host_platform import WINDOWS, HostPlatform, using
from podcast_relay.limits import reset_relay_limiters_for_tests
from process_caches import reset_isolated_caches
from script_loader import load_script
from sentinel_home import TOOLCHAIN_CACHES, artifact_files, passthrough_env, stray_files

_REPO_PIPELINE_DEFAULTS = repo_root() / ".agents" / "defaults" / "pipeline.yaml"

_OBJECT_STORE_ENV_KEYS = (
    "PODCAST_OBJECT_STORE_ENDPOINT_URL",
    "PODCAST_OBJECT_STORE_REGION",
    "PODCAST_OBJECT_STORE_BUCKET",
    "PODCAST_OBJECT_STORE_ACCESS_KEY_ID",
    "PODCAST_OBJECT_STORE_SECRET_ACCESS_KEY",
    "PODCAST_OBJECT_STORE_CDN_ENDPOINT",
)

_LIVE_MEDIA_ENV_KEYS = (
    "PODCAST_LIVE_MEDIA_PROVIDER",
    "PODCAST_CLOUDFLARE_SFU_APP_ID",
    "PODCAST_CLOUDFLARE_SFU_APP_SECRET",
)

_SESSION_AUTHZ_ENV_KEYS = (
    "PODCAST_SESSION_AUTHZ",
    "PODCAST_SESSION_TOKEN",
)


def automatic_xdist_workers(cpu_count: int | None) -> int:
    """Return a conservative worker count for pytest-xdist's auto mode."""
    return min(4, max(1, cpu_count or 1))


def pytest_xdist_auto_num_workers(config: pytest.Config) -> int:
    """Cap only ``-n auto``; explicit ``-n N`` values remain untouched."""
    del config
    return automatic_xdist_workers(os.cpu_count())


@functools.cache
def shard_plan(count: int) -> tuple[ModuleType, dict[str, int]]:
    shards = load_script("pytest_shards")
    return shards, shards.balance(shards.load_durations(), count)


def shard_of_item(nodeid: str, count: int) -> int:
    shards, assignment = shard_plan(count)
    return int(shards.shard_of_item(nodeid, count, assignment))


def shard_env() -> tuple[int, int] | None:
    raw_index = os.environ.get("PYTEST_SHARD_INDEX")
    raw_count = os.environ.get("PYTEST_SHARD_COUNT")
    if raw_index is None and raw_count is None:
        return None
    try:
        index, count = int(raw_index or ""), int(raw_count or "")
    except ValueError:
        index = count = 0
    if not 1 <= index <= count:
        raise pytest.UsageError(
            f"PYTEST_SHARD_INDEX={raw_index!r} and PYTEST_SHARD_COUNT={raw_count!r} "
            "must be integers with 1 <= index <= count"
        )
    return index, count


def pytest_report_header(config: pytest.Config) -> str | None:
    del config
    env = shard_env()
    if env is None:
        return None
    return str(shard_plan(env[1])[0].describe(*env))


_UNSCOPED_OK_MODULES = Path(__file__).with_name("unscoped_ok_modules.txt")


def unscoped_ok_modules() -> frozenset[str]:
    lines = _UNSCOPED_OK_MODULES.read_text(encoding="utf-8").splitlines()
    return frozenset(line.strip() for line in lines if line.strip() and not line.startswith("#"))


def pytest_itemcollected(item: pytest.Item) -> None:
    tests_dir = Path(__file__).parent
    if tests_dir in item.path.parents and (
        item.path.relative_to(tests_dir).as_posix() in unscoped_ok_modules()
    ):
        item.add_marker(pytest.mark.unscoped_ok)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    env = shard_env()
    if env is None:
        return
    index, count = env
    kept: list[pytest.Item] = []
    dropped: list[pytest.Item] = []
    for item in items:
        (kept if shard_of_item(item.nodeid, count) == index else dropped).append(item)
    config.hook.pytest_deselected(items=dropped)
    items[:] = kept


def _arm_shutdown_faulthandler(timeout_sec: float = 30.0) -> None:
    """Re-arm faulthandler immediately at teardown so threading/atexit hangs leave stacks."""
    with contextlib.suppress(AttributeError, OSError, RuntimeError, ValueError):
        stream = sys.__stderr__
        if stream is None or stream.closed:
            return
        fd = stream.fileno()
        if fd < 0:
            return
        if not faulthandler.is_enabled():
            faulthandler.enable(file=fd)
        faulthandler.dump_traceback_later(timeout_sec, repeat=True, file=fd, exit=False)


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config: pytest.Config) -> None:
    """Arm shutdown faulthandler after pytest disables its per-item timer."""
    if float(config.getini("faulthandler_timeout") or 0.0) > 0:
        _arm_shutdown_faulthandler()


def pytest_terminal_summary(terminalreporter: Any, config: pytest.Config) -> None:
    del config
    unscoped = terminalreporter.stats.get("passed", []) + terminalreporter.stats.get("failed", [])
    count = sum(1 for report in unscoped if "unscoped_ok" in report.keywords)
    if count:
        terminalreporter.write_line(
            f"unscoped_ok: {count} tests ran with the write guard in warn mode"
        )


def _make_windows_test_directory_private(path: Path) -> None:
    if os.name != "nt":
        return
    from podcast_mcp.util.registry_backup_windows import _WindowsAPI

    api = _WindowsAPI()
    subprocess.run(
        [
            str(Path(os.environ["SYSTEMROOT"]) / "System32" / "icacls.exe"),
            str(path),
            "/inheritance:r",
            "/grant:r",
            f"*{api.user_sid}:(OI)(CI)F",
            "*S-1-5-18:(OI)(CI)F",
            "*S-1-5-32-544:(OI)(CI)F",
        ],
        check=True,
        capture_output=True,
    )


@pytest.fixture(autouse=True)
def _private_windows_test_directory(tmp_path: Path) -> None:
    _make_windows_test_directory_private(tmp_path)


@pytest.fixture(autouse=True)
def _ambient_host_person() -> Iterator[None]:
    with acting_as(HOST_PERSON):
        yield


@pytest.fixture(autouse=True, scope="module")
def _agent_review_required(request: pytest.FixtureRequest) -> Iterator[None]:
    """In a module marked ``agent_review_required``, a new episode holds an assistant's edits.

    Module scope, so that a module's cached episode template gets the setting too.
    """
    if request.node.get_closest_marker("agent_review_required") is None:
        yield
        return
    create = EpisodeProject.create

    def create_required(name: str, workspace_dir: str) -> EpisodeProject:
        project = create(name, workspace_dir)
        project.meta.agent_review = "required"
        return project

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(EpisodeProject, "create", create_required)
        yield


@pytest.fixture
def mcp_acts_as_host(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from actors import HOST_AGENT
    from podcast_mcp.mcp import actor_boundary
    from podcast_mcp.models.actor import HostAgent
    from podcast_mcp.services.document_sync import policy

    real = policy.actor_class

    def as_host(actor):
        return "host_person" if isinstance(actor, HostAgent) else real(actor)

    monkeypatch.setattr(policy, "actor_class", as_host)
    monkeypatch.setattr(actor_boundary, "actor_class", as_host)
    with acting_as(HOST_AGENT):
        yield


@pytest.fixture(scope="session")
def _object_store_config_parent(tmp_path_factory: pytest.TempPathFactory) -> Path:
    parent = tmp_path_factory.mktemp("no_host_object_store")
    _make_windows_test_directory_private(parent)
    return parent


@pytest.fixture(autouse=True)
def _strict_project_write_guard(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    from podcast_mcp.project import store

    store.reset_write_counts_for_tests()
    if request.node.get_closest_marker("unscoped_ok") is None:
        monkeypatch.setattr(store, "_guard_mode", "strict")
    yield


@pytest.fixture
def live_review_view(monkeypatch: pytest.MonkeyPatch) -> None:
    """Serve Viewer and Commenter guests the live timeline, as links did before #3605.

    For tests that exercise a guest route which a frozen guest is refused (live
    suggestions, previews, proxies); ``test_share_frozen_timeline.py`` covers the
    frozen behavior.
    """
    from podcast_mcp.services.collaboration import frozen_view

    monkeypatch.setattr(frozen_view, "is_frozen_role", lambda _caps: False)


@pytest.fixture(autouse=True)
def _isolate_live_media(monkeypatch: pytest.MonkeyPatch):
    """A developer's media server settings never reach a test: rooms open browser to browser."""
    from podcast_mcp.config.runtime import reset_live_media_settings_for_tests

    for key in _LIVE_MEDIA_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    reset_live_media_settings_for_tests()
    yield
    reset_live_media_settings_for_tests()


@pytest.fixture(autouse=True)
def _isolate_host_limiters() -> None:
    """Prevent singleton rate-limit settings and leases from leaking between tests."""
    reset_host_limiters_for_tests()
    try:
        yield
    finally:
        reset_host_limiters_for_tests()


@pytest.fixture(autouse=True)
def _isolate_relay_limiters() -> None:
    reset_relay_limiters_for_tests()
    forget_non_enrolling_relays()


@pytest.fixture(autouse=True)
def _hub_downloads_in_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep pinned snapshot downloads in this process, where tests patch the hub library.

    ``tests/test_hf_fetch_child.py`` opts out to exercise the Xet child process (#1998).
    """
    monkeypatch.setenv("PODCAST_HF_IN_PROCESS", "1")


class _RanLeave:
    def cancel(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _record_leave_grace_inline(monkeypatch: pytest.MonkeyPatch) -> None:
    def run_now(_delay_s: float, fn: Callable[[], None]) -> _RanLeave:
        fn()
        return _RanLeave()

    monkeypatch.setattr("podcast_mcp.services.record.leave_grace._schedule_leave", run_now)


@pytest.fixture(autouse=True)
def _serial_transcription(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a host's core and RAM count from deciding whether a test's tracks run side by side."""
    monkeypatch.setattr("podcast_mcp.engines.transcribe.transcribe_worker_count", lambda *_: 1)


_ORIGINAL_ENV_KEY = "SHARECUT_TEST_ORIGINAL_ENV"
_MANAGED_ENV = (
    "HOME",
    "USERPROFILE",
    "PODCAST_SHARE_REGISTRY",
    "PODCAST_SHARE_IDENTITY",
    "PODCAST_RELAY_CONFIG",
    "PODCAST_CONFIG_DIR",
    "PODCAST_WORKSPACE_ROOT",
    "PODCAST_MCP_CACHE",
    *TOOLCHAIN_CACHES,
)


def _original_environment() -> dict[str, str]:
    """The environment before the session redirect.

    An xdist worker imports this module with the controller's redirected environment, so the
    first import leaves the real values of the variables it changes in one variable for the
    workers to read back.
    """
    environment = dict(os.environ)
    saved = os.environ.get(_ORIGINAL_ENV_KEY)
    if saved is not None:
        for name, value in json.loads(saved).items():
            if value is None:
                environment.pop(name, None)
            else:
                environment[name] = value
    return environment


_ORIGINAL_ENV = _original_environment()
REAL_HOME = Path(
    _ORIGINAL_ENV.get("USERPROFILE" if os.name == "nt" else "HOME") or Path.home()
).resolve()


def _outside_real_home(value: str | None) -> bool:
    if not value:
        return False
    return not Path(value).expanduser().resolve().is_relative_to(REAL_HOME)


_JOB_IDENTITY = _outside_real_home(_ORIGINAL_ENV.get("PODCAST_SHARE_IDENTITY"))


def _default_env(patch_env: pytest.MonkeyPatch, name: str, value: str) -> None:
    """Set ``name`` unless the job that runs the suite chose a value outside the real home."""
    if not _outside_real_home(_ORIGINAL_ENV.get(name)):
        patch_env.setenv(name, value)


def _isolate_workspace_authority(root: Path, patch_env: pytest.MonkeyPatch) -> None:
    from podcast_mcp.util import workspace_admission

    authority = root / "workspace-authority"
    authority.mkdir()
    # This fixture uses the real filesystem even when the test simulates app platform policy.
    kernel = workspace_admission._filesystem_kernel()
    patch_env.setattr(workspace_admission, "_authority_root", lambda: authority)
    patch_env.setattr(workspace_admission, "_filesystem_kernel", lambda: kernel)

    # Bare CLI subprocesses and multiprocessing spawn do not run pytest fixtures.
    bootstrap = root / "python-bootstrap"
    bootstrap.mkdir()
    (bootstrap / "sitecustomize.py").write_text(
        "from pathlib import Path\n"
        "from podcast_mcp.util import workspace_admission\n"
        f"workspace_admission._authority_root = lambda: Path({str(authority)!r})\n"
        f"workspace_admission._filesystem_kernel = lambda: {kernel!r}\n",
        encoding="utf-8",
    )
    previous = os.environ.get("PYTHONPATH")
    paths = [str(bootstrap), previous] if previous else [str(bootstrap)]
    patch_env.setenv("PYTHONPATH", os.pathsep.join(paths))


def _enter_session_home() -> tuple[Path, pytest.MonkeyPatch]:
    """Point HOME at an empty folder before any test module is imported.

    Test modules call ``load_defaults()`` at import, which reads and creates folders in the model
    cache, so the redirect has to be in place at collection and not only when the first test runs.
    """
    root = Path(tempfile.mkdtemp(prefix="sharecut-session-")).resolve()
    home = root / "home"
    state = root / "state"
    home.mkdir()
    state.mkdir()
    keep = passthrough_env(REAL_HOME, _ORIGINAL_ENV)
    patch_env = pytest.MonkeyPatch()
    for marker in (*AGENT_MARKERS, ACTOR_ENV_VAR):
        patch_env.delenv(marker, raising=False)
    if _ORIGINAL_ENV_KEY not in os.environ:
        original = {name: _ORIGINAL_ENV.get(name) for name in _MANAGED_ENV}
        patch_env.setenv(_ORIGINAL_ENV_KEY, json.dumps(original))
    # Defaults for fixtures wider than one test, which run before the per-test isolation.
    _default_env(patch_env, "PODCAST_SHARE_REGISTRY", str(state / "share_registry.sqlite"))
    _default_env(patch_env, "PODCAST_SHARE_IDENTITY", str(state / "share_identity.sqlite"))
    _default_env(patch_env, "PODCAST_RELAY_CONFIG", str(state / "relay.yaml"))
    _default_env(patch_env, "PODCAST_CONFIG_DIR", str(state / "config"))
    _default_env(patch_env, "PODCAST_WORKSPACE_ROOT", str(state / "workspaces"))
    _default_env(patch_env, "PODCAST_MCP_CACHE", str(state / "cache"))
    for name, value in keep.items():
        patch_env.setenv(name, value)
    if "HF_HOME" not in keep and "HF_HOME" not in _ORIGINAL_ENV:
        # huggingface_hub writes a harness record under its home on import.
        patch_env.setenv("HF_HOME", str(state / "huggingface"))
    patch_env.setenv("HOME", str(home))
    patch_env.setenv("USERPROFILE", str(home))
    _isolate_workspace_authority(root, patch_env)

    def _leave() -> None:
        patch_env.undo()
        shutil.rmtree(root, ignore_errors=True)

    atexit.register(_leave)
    return home, patch_env


_SESSION_HOME, _SESSION_ENV = _enter_session_home()


_WATCHED_ARTIFACTS = {repo_root() / "artifacts", Path.cwd() / "artifacts"}
_ARTIFACTS_AT_IMPORT = {path: artifact_files(path) for path in _WATCHED_ARTIFACTS}


@pytest.fixture(scope="session", autouse=True)
def _sentinel_home() -> Iterator[Path]:
    """Fail the session if a test leaves ShareCut files in the session home or the checkout."""
    yield _SESSION_HOME
    stray = stray_files(_SESSION_HOME)
    assert not stray, f"tests wrote outside their temp roots, under the session home: {stray}"
    created = sorted(
        str(path)
        for path, before in _ARTIFACTS_AT_IMPORT.items()
        if (now := artifact_files(path)) is not None and (before is None or now - before)
    )
    assert not created, (
        f"a test opened a project whose workspace is the working directory: {created}"
    )


@pytest.fixture(autouse=True)
def _no_leaked_child_processes() -> Iterator[None]:
    """Kill and fail immediately on teardown if a test leaves multiprocessing children alive."""
    before = {proc.pid for proc in mp.active_children() if proc.pid is not None}
    try:
        yield
    finally:
        leaked = [
            proc for proc in mp.active_children() if proc.pid is not None and proc.pid not in before
        ]
        if leaked:
            details = [f"{proc.name}(pid={proc.pid})" for proc in leaked]
            for proc in leaked:
                if proc.is_alive():
                    with contextlib.suppress(OSError, ValueError):
                        proc.kill()
                with contextlib.suppress(OSError, ValueError):
                    proc.join(5)
            raise AssertionError(
                f"test left live multiprocessing child process(es) at teardown: {details}"
            )


@pytest.fixture(autouse=True)
def _isolate_share_identity(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Pin the guest identity store to a per-test sqlite file and reset its singleton."""
    from podcast_mcp.services.share_auth.store import reset_identity_store_for_tests

    if not _JOB_IDENTITY:
        monkeypatch.setenv("PODCAST_SHARE_IDENTITY", str(tmp_path / "share_identity.sqlite"))
    reset_identity_store_for_tests()
    try:
        yield
    finally:
        reset_identity_store_for_tests()


@pytest.fixture(autouse=True)
def _no_sweep_timers(monkeypatch: pytest.MonkeyPatch) -> None:
    """A revoke with a restore window must not arm a real timer that fires in a later test."""
    from podcast_mcp.services.collaboration import share_pending

    monkeypatch.setattr(share_pending, "start_sweep_timer", lambda *_a: None)


@pytest.fixture(autouse=True)
def _isolate_share_registry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Pin the host share registry to a per-test sqlite file.

    Tests that need a specific path (verbatim-override / two-registry cases)
    still ``setenv`` explicitly; the singleton is reset around every test so a
    connection never outlives its ``tmp_path``.
    """
    monkeypatch.setenv("PODCAST_SHARE_REGISTRY", str(tmp_path / "share_registry.sqlite"))
    reset_share_registry_for_tests()
    try:
        yield
    finally:
        reset_share_registry_for_tests()


@pytest.fixture(autouse=True)
def _isolate_relay_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep relay.yaml, the relay host_id and tunnel status out of the developer's home."""
    from podcast_mcp.services.collaboration import tunnel_status

    monkeypatch.setenv("PODCAST_RELAY_CONFIG", str(tmp_path / "relay.yaml"))
    # The recent-episodes list and Home's default workspace never touch the developer's home.
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("PODCAST_WORKSPACE_ROOT", str(tmp_path / "workspaces"))
    monkeypatch.delenv("PODCAST_RELAY_HOST_ID", raising=False)
    for name in ("PODCAST_RELAY_URL", "PODCAST_RELAY_HOST_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(tunnel_status, "cache_dir", lambda: tmp_path / "machine-cache")


@pytest.fixture(autouse=True)
def _no_owner_cdn_base(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A test sees a source build (no owner CDN base) unless it sets one itself."""
    from podcast_mcp.util import owner_cdn

    monkeypatch.delenv("PODCAST_OWNER_CDN_BASE", raising=False)
    monkeypatch.setattr(owner_cdn, "contracts_dir", lambda: tmp_path / "no-contracts")


@pytest.fixture(autouse=True)
def _no_object_store_cors_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guest CORS probe never touches the network from a test; it answers "unknown"."""
    from podcast_mcp.services.media import object_store_cors

    monkeypatch.setattr(object_store_cors, "_fetch_headers", lambda url, origin: None)
    monkeypatch.setattr(
        object_store_cors, "_fetch_put_preflight_headers", lambda url, origin, **_kw: None
    )


@pytest.fixture(autouse=True)
def _speaker_mock_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit tests opt in to the development speaker mock (#1999).

    A bare ``resolve_speaker_backend()`` reports "unavailable" without a real backend, so
    tests that score with made-up embeddings ask for the mock the way a developer would.
    """
    monkeypatch.setenv("PODCAST_SPEAKER_BACKEND", "mock")


@pytest.fixture
def real_room_tone_scheduling() -> None:
    """Ask for the real background room-tone pool recording (see ``_room_tone_pool_threads``)."""


@contextmanager
def patched_room_tone_pool(pool: object) -> Iterator[None]:
    from podcast_mcp.engines import room_tone, room_tone_pool

    with (
        patch.object(room_tone, "read_room_tone_pool", return_value=pool),
        patch.object(room_tone_pool, "read_room_tone_pool", return_value=pool),
    ):
        yield


@pytest.fixture(autouse=True)
def _room_tone_pool_threads(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """Keep background room-tone pool recording out of tests that do not ask for it.

    The scheduler is a no-op unless the test requests ``real_room_tone_scheduling``, so no
    thread decodes a test's media or writes ``room_tone_pools`` after the test ends. Every
    ``room-tone-pool-*`` thread is joined at teardown and one that stays alive fails the test.
    """
    from podcast_mcp.engines import room_tone_pool

    if "real_room_tone_scheduling" not in request.fixturenames:
        monkeypatch.setattr(room_tone_pool, "schedule_room_tone_pools", lambda *_a, **_k: 0)
    yield
    alive = []
    for thread in threading.enumerate():
        if thread.name.startswith("room-tone-pool-"):
            thread.join(30)
            if thread.is_alive():
                alive.append(thread.name)
    with room_tone_pool._POOLS_LOCK:
        room_tone_pool._PENDING_POOLS.clear()
        room_tone_pool._UNRECORDED.clear()
    assert not alive, f"room-tone pool threads outlived the test: {alive}"


@pytest.fixture(autouse=True)
def _isolate_process_caches() -> Iterator[None]:
    """No cached answer (Silero unavailable, a mocked probe) outlives the test that made it."""
    reset_isolated_caches()
    yield
    reset_isolated_caches()


@pytest.fixture(autouse=True)
def _no_studio_host_between_tests() -> None:
    jobs = sys.modules.get("podcast_mcp.services.jobs.manager")
    if jobs is not None and jobs.studio_job_manager() is not None:
        jobs.studio_job_manager().hosts_held_runs = False


# PODCAST_VERDICT_VERIFY=1 (lab and local runs) checks every cut a second time against a cached
# check, so a test that counts checks, reads, or patches code between two approvals of the same
# project sees that second check. These tests assert exactly that; they run without it (#1958).
_VERDICT_VERIFY_COUNTS_CHECKS = (
    "test_approve_read_ledger.py::test_approving_a_cut_never_reads_the_bleed_path",
    "test_cut_copy_write_scope.py::test_a_forced_re_pass_leaves_the_mute_base_it_restarts_from_unchanged",
    "test_cut_scope_publication_contract.py::test_saved_session_approval_unavailable_hold_preserves_saved_bytes",
    "test_held_recheck_window.py::test_a_hold_outside_every_window_reruns_nothing",
    "test_held_recheck_window.py::test_a_hold_inside_a_window_reruns_the_cut_that_read_it",
    "test_held_recheck_window.py::test_the_propose_check_lists_every_hold_in_one_pass",
    "test_held_recheck_window.py::test_a_resumed_pass_leaves_what_a_replayed_pass_leaves",
    "test_pause_policy_measurement_red.py::test_nonpause_selected_bed_is_consumed_once_and_tiles_with_literal_outer_fades",
    "test_source_identity_consumers.py::test_partial_approval_drops_held_source_from_next_batch",
    "test_source_remove_geometry.py::test_new_id_cannot_remove_a_source_span_consumed_by_an_earlier_cut",
    "test_source_remove_geometry.py::test_completed_structural_policy_is_the_only_veto",
    "test_source_remove_geometry.py::test_apply_reassesses_real_sabotage_after_offer",
)


@pytest.fixture(autouse=True)
def _verdict_cache_off_except_its_own_tests(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cache is on by default; only its own tests exercise it, the rest count real checks (#1958)."""
    if request.node.path.name != "test_verdict_cache.py":
        monkeypatch.setenv("PODCAST_VERDICT_CACHE", "0")


@pytest.fixture(autouse=True)
def _verdict_verify_off_for_check_counting_tests(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if any(name in request.node.nodeid for name in _VERDICT_VERIFY_COUNTS_CHECKS):
        monkeypatch.delenv("PODCAST_VERDICT_VERIFY", raising=False)


@pytest.fixture(autouse=True)
def _repo_pipeline_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate unit tests from PODCAST_MCP_PIPELINE_DEFAULTS in the shell."""
    monkeypatch.setenv("PODCAST_MCP_PIPELINE_DEFAULTS", str(_REPO_PIPELINE_DEFAULTS))


@pytest.fixture(autouse=True)
def _hide_host_word_aligner(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Unit tests never see the developer's downloaded word aligner (#780).

    Forced alignment is on whenever the snapshot is installed, so a test that transcribes
    with default options would otherwise load the real model on a machine that has it.
    Tests plant a fake snapshot (``model_pin_helpers.plant_pinned_word_aligner``) or stub
    ``WordAligner.load``; ``e2e_real`` tests keep the host cache.
    """
    if request.node.get_closest_marker("e2e_real"):
        return
    monkeypatch.delenv("PODCAST_MCP_WORD_ALIGNER_MODEL", raising=False)
    monkeypatch.delenv("PODCAST_MCP_SPEAKER_ECAPA_MODEL", raising=False)
    monkeypatch.setattr(
        "podcast_mcp.config.defaults.word_aligner_cache_dir", lambda: tmp_path / "word-aligner"
    )


@pytest.fixture(autouse=True)
def _span_whisper_hears_nothing(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tighten proposals never load the developer's Whisper to hear an acoustic span (#1062).

    Tests that exercise the word probe plant their own transcriber;
    ``e2e_real`` tests keep the real model.
    """
    if request.node.get_closest_marker("e2e_real"):
        return
    monkeypatch.setattr(
        "podcast_mcp.edits.tighten.propose.whisper_span_transcriber",
        lambda defaults: lambda samples, language: "",
    )


@pytest.fixture(autouse=True)
def _transcript_refine_gate_off_by_default(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep existing edit/pipeline unit tests green; opt in with @pytest.mark.refine_gate."""
    if request.node.get_closest_marker("refine_gate"):
        return
    from podcast_mcp.edits.transcript_refine_status import REFINE_GATE

    monkeypatch.setattr(REFINE_GATE, "mode", lambda defaults=None: "off")


@pytest.fixture(autouse=True)
def _isolate_session_authz_env() -> None:
    """Clear session authz env leaked by SUTs that write os.environ directly.

    ``monkeypatch.delenv`` does not register undo when the key was already
    unset, so ``ensure_non_loopback_session_auth`` can leave strict mode on for
    the rest of an xdist worker (TestClient peer is ``testclient``, not loopback).
    """
    saved = {key: os.environ.pop(key, None) for key in _SESSION_AUTHZ_ENV_KEYS}
    try:
        yield
    finally:
        for key in _SESSION_AUTHZ_ENV_KEYS:
            os.environ.pop(key, None)
        for key, value in saved.items():
            if value is not None:
                os.environ[key] = value


@pytest.fixture(autouse=True)
def _isolate_host_object_store(
    monkeypatch: pytest.MonkeyPatch, _object_store_config_parent: Path
) -> None:
    """Do not use host object-store credentials or environment in unit tests.

    Review-share audio otherwise redirects to configured storage and TestClient
    follows to a missing object (404). Explicit ``config_path`` and per-test
    monkeypatches still work.
    """
    for key in _OBJECT_STORE_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    child = Path(tempfile.mkdtemp(prefix="test-", dir=_object_store_config_parent))
    empty = child / "relay.yaml"
    empty.write_text("{}\n", encoding="utf-8")
    real_load = object_store_util.load_object_store_config

    def _load(config_path: Path | None = None):
        return real_load(config_path if config_path is not None else empty)

    monkeypatch.setattr(object_store_util, "load_object_store_config", _load)
    monkeypatch.setattr(
        "podcast_mcp.services.media.review_media.load_object_store_config",
        _load,
    )


@pytest.fixture
def one_phrase_copy_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the bleed gate trust a copy path from one short foreign phrase.

    The gate needs 20 to 30 s of the peer's speech before it trusts a copy path, which
    ``test_bleed_attenuation`` pins, and half a second of frames at the copy's level
    plus other peer speech within 10 s to confirm the copy's timbre against, which
    ``test_copy_timbre`` pins. Fixtures with one phrase test other behaviour, so there
    any frame confirms and a peer silent at every null counts as a null of 0.
    """
    import numpy as np

    from podcast_mcp.engines import copy_timbre, envelope_lag

    monkeypatch.setattr(envelope_lag, "MIN_COPY_SEC", 0.5)
    monkeypatch.setattr(envelope_lag, "FULL_COPY_SEC", 0.5)
    monkeypatch.setattr(copy_timbre, "MIN_CONFIRM_FRAMES", 1)
    nulls = copy_timbre._null_similarities
    monkeypatch.setattr(
        copy_timbre,
        "_null_similarities",
        lambda *args, **kwargs: nulls(*args, **kwargs) or [np.zeros(1)],
    )


@pytest.fixture
def tmp_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "episode_ws"
    ws.mkdir()
    return ws


def _lavfi_wav(out: Path, source: str) -> Path:
    cmd = [resolve_ffmpeg(), "-y", "-f", "lavfi", "-i", source, "-ar", "48000", "-ac", "1"]
    try:
        subprocess.run([*cmd, str(out)], check=True, capture_output=True)
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        pytest.skip(f"ffmpeg required for audio fixtures: {exc}")
    return out


@pytest.fixture(scope="session")
def sample_wav(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _lavfi_wav(
        tmp_path_factory.mktemp("audio") / "tone.wav", "sine=frequency=440:duration=2"
    )


@pytest.fixture(scope="session")
def ten_second_silence_wav(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _lavfi_wav(
        tmp_path_factory.mktemp("audio") / "silence-10s.wav",
        "anullsrc=channel_layout=mono:sample_rate=48000:duration=10",
    )


@pytest.fixture(scope="session")
def sixty_second_silence_wav(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _lavfi_wav(
        tmp_path_factory.mktemp("audio") / "silence-60s.wav",
        "anullsrc=channel_layout=mono:sample_rate=48000:duration=60",
    )


@pytest.fixture(scope="session")
def peaky_wav(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """-22 LUFS with -0.5 dBTP clicks: +6 dB to -16 LUFS would put peaks at +5.5 dBTP."""
    return _lavfi_wav(
        tmp_path_factory.mktemp("audio") / "peaky.wav",
        "aevalsrc='0.1*sin(2*PI*220*t)"
        "+if(lt(mod(t,0.5),0.003),0.85*sin(2*PI*1000*t),0)':s=48000:d=6",
    )


@pytest.fixture(scope="session")
def dense_clicks_wav(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Clicks every 10 ms: every re-drive just limits harder, so the limiter never reaches -16 LUFS."""
    return _lavfi_wav(
        tmp_path_factory.mktemp("audio") / "dense_clicks.wav",
        "aevalsrc='0.01*sin(2*PI*220*t)"
        "+if(lt(mod(t,0.01),0.0005),0.9*sin(2*PI*1000*t),0)':s=48000:d=6",
    )


@pytest.fixture(scope="session")
def short_peaky_wav(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Shorter than the 400 ms loudness gate, so ebur128 reports no integrated loudness."""
    return _lavfi_wav(
        tmp_path_factory.mktemp("audio") / "short_peaky.wav",
        "aevalsrc='0.02*sin(2*PI*220*t)+if(lt(mod(t,0.1),0.003),0.85*sin(2*PI*1000*t),0)'"
        ":s=48000:d=0.3",
    )


@pytest.fixture(scope="session")
def gentle_wav(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """-26 LUFS, -20 dBTP, 1.8 LU range: linear loudnorm reaches -16 LUFS."""
    return _lavfi_wav(
        tmp_path_factory.mktemp("audio") / "gentle.wav",
        "aevalsrc='(0.05+0.05*gte(mod(t,4),2))*sin(2*PI*220*t)':s=48000:d=8",
    )


@pytest.fixture
def minimal_project(tmp_workspace: Path, sample_wav: Path) -> Path:
    raw = tmp_workspace / "raw"
    raw.mkdir()
    dest = raw / "host.wav"
    dest.write_bytes(sample_wav.read_bytes())
    project = EpisodeProject.create("test_episode", str(tmp_workspace))
    project.ensure_dirs()
    return save_project(project)


@dataclass(frozen=True)
class SlowExport:
    """A project whose export encodes a 15 min master, over an earlier export to protect."""

    project: Path
    export_dir: Path
    previous: dict[str, bytes]
    master: Path

    def wait_until_encoding(self, *, alive: Callable[[], bool] = lambda: True) -> None:
        """Block until ffmpeg is writing its temp file, or ``alive()`` turns false."""
        deadline = time.monotonic() + 30
        while not any(p.name.endswith(".partial.mp3") for p in self.export_dir.iterdir()):
            assert alive() and time.monotonic() < deadline, "export never started encoding"
            time.sleep(0.02)

    def files(self) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in self.export_dir.iterdir()}


@pytest.fixture
def slow_export(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> SlowExport:
    """Real ffmpeg export that runs long enough to cancel mid-encode (mastering is stubbed)."""
    from podcast_mcp.engines.ffmpeg import FFmpegEngine

    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    master = eng.generate_tone(tmp_path / "mastered.wav", duration_sec=900)
    monkeypatch.setattr(
        "podcast_mcp.services.pipeline.service.pipeline_steps.ensure_current_master",
        lambda project, defaults: master,
    )
    export_dir = Path(minimal_project).parent / "export"
    export_dir.mkdir(exist_ok=True)
    previous = {"test_episode.wav": b"OLD-WAV", "test_episode.mp3": b"OLD-MP3"}
    for name, data in previous.items():
        (export_dir / name).write_bytes(data)
    return SlowExport(minimal_project, export_dir, previous, master)


@pytest.fixture
def envelope_project(minimal_project: Path) -> Path:
    project = load_project(minimal_project)
    project.timeline.tracks = [Track(id=track_id, label=track_id) for track_id in ("host", "guest")]
    project.timeline.duration_sec = 60.0
    save_project(project)
    return minimal_project


@pytest.fixture
def published_share(
    minimal_project: Path, sample_wav: Path
) -> Callable[..., tuple[ProjectWorkspace, dict[str, Any], dict[str, Any]]]:
    """Publish a review version, then mint a share from the saved project."""

    def make_share(
        *, capabilities: list[str] | None = None, label: str = "test"
    ) -> tuple[ProjectWorkspace, dict[str, Any], dict[str, Any]]:
        project = load_project(minimal_project)
        premix = Path(project.workspace_dir) / "artifacts" / "premix.wav"
        premix.parent.mkdir(parents=True, exist_ok=True)
        premix.write_bytes(sample_wav.read_bytes())
        save_project(project, minimal_project)
        ws = ProjectWorkspace.open(minimal_project)
        version = ReviewService(ws).publish(label=label)
        persisted_project = load_project(minimal_project)
        share = create_share(
            persisted_project,
            review_version_id=version["id"],
            capabilities=list(ALL_CAPABILITIES) if capabilities is None else capabilities,
        )
        return ws, version, share

    return make_share


@pytest.fixture
def host() -> Iterator[Callable[..., None]]:
    """Select a ``HostPlatform`` row for the rest of the test: ``host(WINDOWS)``.

    ``host(row, real_syscalls=False)`` is for a test that replaces the syscall layer, so a row of
    another kernel may reach ``host_platform.syscall_kernel()``.
    """
    with ExitStack() as stack:

        def select(row: HostPlatform, *, real_syscalls: bool = True) -> None:
            stack.enter_context(using(row, real_syscalls=real_syscalls))

        yield select


@pytest.fixture
def pinned_media_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise Windows path verification without changing the workspace platform."""
    monkeypatch.setattr(pinned_media, "descriptor_walk_supported", lambda: False)
    monkeypatch.setattr(pinned_media, "host_platform", SimpleNamespace(current=lambda: WINDOWS))


@pytest.fixture
def raising_stop_tasks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make ``GuestWsConnection.stop_tasks`` run its real teardown, then raise.

    Guest WebSocket cleanup tests use this to prove that the concurrency slot and
    session presence are still released when task teardown fails.
    """
    from podcast_mcp.gui.routes.guest_ws_common import GuestWsConnection

    real_stop = GuestWsConnection.stop_tasks

    async def _stop_then_raise(self: GuestWsConnection) -> None:
        await real_stop(self)
        raise RuntimeError("stop_tasks boom")

    monkeypatch.setattr(GuestWsConnection, "stop_tasks", _stop_then_raise)


@pytest.fixture
def removed_session_clients(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Spy on ``SessionSyncService.remove_client`` and return the removed client ids in call order."""
    from podcast_mcp.services.session_sync.service import SessionSyncService

    removed: list[str] = []
    real_remove = SessionSyncService.remove_client

    def _spy_remove(
        self: SessionSyncService, client_id: str, *, generation: int | None = None
    ) -> None:
        removed.append(client_id)
        real_remove(self, client_id, generation=generation)

    monkeypatch.setattr(SessionSyncService, "remove_client", _spy_remove)
    return removed


class FakeRichProgress:
    """No-op fake for ``rich.progress.Progress``: records add_task/update/remove_task calls.

    A real ``Progress`` spins a background auto-refresh thread against real stderr;
    ``Progress.stop()`` does not guarantee that thread has exited before returning, so
    under CI's heavier scheduling a late write can land inside a *different* test's
    ``capsys`` capture (see #645). Every test that builds a ``CliProgressReporter`` with
    ``sys.stderr.isatty`` mocked True must go through this fixture instead of the real
    ``rich.progress`` module.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.ctor_kwargs = kwargs
        self.add_task_calls: list[dict[str, Any]] = []
        self.update_calls: list[tuple[Any, dict[str, Any]]] = []
        self.removed_tasks: list[Any] = []
        self._next_bar = 0

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def add_task(self, label: str, total: int | float | None = 0) -> int:
        self._next_bar += 1
        self.add_task_calls.append({"label": label, "total": total})
        return self._next_bar

    def update(self, bar: Any, **kwargs: Any) -> None:
        self.update_calls.append((bar, kwargs))

    def remove_task(self, bar: Any) -> None:
        self.removed_tasks.append(bar)


@pytest.fixture
def fake_rich_progress() -> Iterator[type[FakeRichProgress]]:
    """Patch ``sys.modules["rich.progress"]`` so ``CliProgressReporter`` never starts a
    real background-thread Progress. Yields the fake class for call assertions."""
    module = MagicMock(
        BarColumn=MagicMock(),
        Progress=FakeRichProgress,
        SpinnerColumn=MagicMock(),
        TaskProgressColumn=MagicMock(),
        TextColumn=MagicMock(),
        TimeElapsedColumn=MagicMock(),
    )
    with patch.dict("sys.modules", {"rich.progress": module}):
        yield FakeRichProgress


@pytest.fixture
def render_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    real = timeline_render.render_track_from_timeline

    def counting(project, track, output_path, defaults, **kwargs):
        calls.append(track.id)
        return real(project, track, output_path, defaults, **kwargs)

    monkeypatch.setattr(timeline_render, "render_track_from_timeline", counting)
    return calls


@pytest.fixture
def skip_run_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    """No model check before a pipeline run starts: the owner route's and the guest core's."""
    for check in ("ensure_whisper_cached_for_run", "ensure_word_aligner_for_run"):
        for module in ("gui.routes.pipeline_jobs", "services.collaboration.guest_project_ops"):
            monkeypatch.setattr(f"podcast_mcp.{module}.{check}", lambda *_a, **_k: None)


@pytest.fixture
def bare_uvicorn_loggers() -> Iterator[None]:
    from podcast_mcp.gui.log_redaction import UVICORN_LOGGERS, ShareTokenFilter

    def strip() -> list[tuple[logging.Logger, logging.Filter]]:
        removed: list[tuple[logging.Logger, logging.Filter]] = []
        for name in UVICORN_LOGGERS:
            target = logging.getLogger(name)
            for found in [f for f in target.filters if isinstance(f, ShareTokenFilter)]:
                target.removeFilter(found)
                removed.append((target, found))
        return removed

    removed = strip()
    yield
    strip()
    for target, found in removed:
        target.addFilter(found)


@pytest.fixture
def save_comment() -> Callable[[Path], None]:
    """Save a comment the way the guest share path does (``AddComment`` as guest)."""
    from podcast_mcp.services.document_sync import DocumentCommand, DocumentSyncService

    def save(project_path: Path) -> None:
        DocumentSyncService.open(project_path).submit(
            DocumentCommand(
                type="AddComment",
                payload={"body": "note", "author": "guest", "timeline_start": 1.0},
                client_id="guest:share",
                role="guest",
                client_seq=None,
            ),
            include_snapshot=False,
            actor=HOST_PERSON,
        )

    return save


@pytest.fixture
def save_web_comment() -> Callable[[Path], None]:
    """Save a comment the way the host GUI does: an ``AddComment`` through ``DocumentSyncService``.

    That path also writes ``project.document_sync.last_command``.
    """
    from podcast_mcp.services.document_sync import DocumentSyncService
    from podcast_mcp.services.document_sync.commands import DocumentCommand

    def save(project_path: Path) -> None:
        DocumentSyncService.open(project_path).submit(
            DocumentCommand(
                type="AddComment",
                payload={"body": "note", "author": "guest", "timeline_start": 1.0},
                client_id="guest",
                role="viewer",
                client_seq=1,
            ),
            actor=HOST_PERSON,
        )

    return save


@pytest.fixture
def save_audible_edit() -> Callable[[Path, str], None]:
    def save(project_path: Path, edit: str) -> None:
        external = ProjectWorkspace.open(project_path)
        with write_grant(WriteGrantKind.DISPATCHER), external.transaction():
            project = external.project
            if edit == "clip_move":
                project.clips[0].timeline_start += 2
            elif edit == "mute":
                project.tracks[0].muted = True
            elif edit == "gain":
                project.tracks[0].gain_db = -9
            elif edit == "source_change":
                source = project.workspace_path() / "raw/host.wav"
                stat = source.stat()
                data = bytearray(source.read_bytes())
                data[-1] ^= 1
                source.write_bytes(data)
                os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            elif edit == "clip_source_unset":
                project.clips[0].source_id = None
            else:
                raise ValueError(edit)
            external.save()

    return save


@pytest.fixture
def s3() -> Iterator[Any]:
    from tests.fake_s3_server import FakeS3Server

    with FakeS3Server("s3") as server:
        yield server
