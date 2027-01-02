"""The CLI hands project commands to the Studio serving the project (#1733).

A real Studio server (uvicorn on a loopback socket) serves a project; real ``podcast``
processes run against it, so the tests see what a user and an agent see: the command runs
inside Studio while Studio holds the project, its output and exit code come back, and a
project no Studio serves is written directly as before.
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import os
import socket
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import typer
import typer.main
import uvicorn

from fixtures.command_samples import build_fixture_project
from podcast_mcp.cli.handoff import (
    NOT_HANDED_OFF,
    is_group,
    is_option,
    plan_handoff,
    takes_path,
)
from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.gui.bind import exclusive_listen_socket
from podcast_mcp.gui.routes import handoff as handoff_route
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import EpisodeProject, load_project, save_project
from podcast_mcp.models.actor import AgentSlug, HostAgent, HostPerson
from podcast_mcp.services.app import (
    HANDOFF_PROTOCOL,
    HANDOFF_TOKEN_HEADER,
    HandoffRefused,
    StudioHost,
    announce_studio_host,
    ensure_local_tls_cert,
    hand_off,
    read_studio_host,
    studio_host_path,
)
from podcast_mcp.services.app import studio_host as studio_host_module
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.util.project_state import current_cancel_check, project_commit_lock
from studio_ping_helpers import ping_answering
from studio_tls_helpers import PrivateCa, studio_server, tls_impostor, tls_trickle

pytestmark = [pytest.mark.timeout(120), pytest.mark.agent_review_required]


def _wait_until(condition: Callable[[], bool], what: str, timeout: float = 20.0) -> None:
    """Poll ``condition`` until it holds; the poll interval is a retry cadence, not a delay."""
    deadline = time.monotonic() + timeout
    tick = threading.Event()
    while not condition():
        assert time.monotonic() < deadline, what
        tick.wait(0.02)


@dataclass
class StudioRun:
    app: Any
    project: Path
    port: int
    commands: list[list[str]] = field(default_factory=list)
    actors: list[Any] = field(default_factory=list)


def _start_studio(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    bind_host: str = "127.0.0.1",
    *,
    tls: bool = False,
    cert: Any = None,
) -> tuple[StudioRun, Callable[[], None]]:
    run_app = create_app(served_project=project, bind_host=bind_host)
    try:
        sock = exclusive_listen_socket(bind_host, 0)
    except OSError as exc:
        pytest.skip(f"cannot bind {bind_host}: {exc}")
    run_app.state.listen_port = sock.getsockname()[1]
    run_app.state.listen_host = sock.getsockname()[0]
    if tls:
        cert = cert or ensure_local_tls_cert(bind_host, cert_dir=project.parent / "tls")
        server = studio_server(run_app, sock, cert)
    else:
        server = uvicorn.Server(uvicorn.Config(run_app, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    _wait_until(lambda: server.started, "Studio did not start")
    studio = StudioRun(run_app, project, sock.getsockname()[1])
    real = handoff_route.execute_command

    def recording(argv: list[str], **kwargs: Any) -> int:
        studio.commands.append(list(argv))
        studio.actors.append(kwargs["actor"])
        return real(argv, **kwargs)

    monkeypatch.setattr(handoff_route, "execute_command", recording)

    def stop() -> None:
        server.should_exit = True
        thread.join(20)
        sock.close()

    return studio, stop


@pytest.fixture
def minimal_project(tmp_workspace: Path) -> Path:
    project = EpisodeProject.create("test_episode", str(tmp_workspace))
    project.ensure_dirs()
    return save_project(project)


@pytest.fixture
def studio(minimal_project: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[StudioRun]:
    run, stop = _start_studio(minimal_project, monkeypatch)
    try:
        yield run
    finally:
        stop()


@pytest.fixture
def alias_studio(minimal_project: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[StudioRun]:
    """A Studio bound to 127.0.0.2: loopback-range, but no address a client may ping."""
    run, stop = _start_studio(minimal_project, monkeypatch, "127.0.0.2")
    try:
        yield run
    finally:
        stop()


@contextlib.contextmanager
def _studio_holds_the_project(studio: StudioRun, *, seconds: float) -> Iterator[None]:
    """Hold the project's commit lock in Studio's process, as its own mix build does."""
    project = load_project(studio.project)
    holding, release = threading.Event(), threading.Event()

    def hold() -> None:
        with project_commit_lock(project):
            holding.set()
            release.wait(60)

    holder = threading.Thread(target=hold)
    holder.start()
    assert holding.wait(10)
    timer = threading.Timer(seconds, release.set)
    timer.start()
    try:
        yield
    finally:
        release.set()
        timer.cancel()
        holder.join(10)


def podcast(
    *args: str, env: dict[str, str] | None = None, cwd: Path | None = None, timeout: float = 90
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "podcast_mcp.cli.main", *args],
        capture_output=True,
        text=True,
        env={**os.environ, **(env or {})},
        cwd=cwd,
        timeout=timeout,
        check=False,
    )


def comment_add(
    project: Path, body: str = "hello", **kwargs: Any
) -> subprocess.CompletedProcess[str]:
    return podcast(
        "comment", "add", "--project", str(project), "--body", body, "--author", "agent",
        "--start", "1", **kwargs,
    )  # fmt: skip


def comment_bodies(project: Path) -> list[str]:
    return [c.body for c in load_project(project).comments]


@contextlib.contextmanager
def _accepted_command_with_lost_reply(
    project: Path, marker: str, *, reply_code: str | None
) -> Iterator[tuple[int, list[int], list[int]]]:
    authority_exits: list[int] = []
    authority_marker_counts: list[int] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            assert self.headers.get(HANDOFF_TOKEN_HEADER) == "tok"
            body = json.dumps(
                {"instance": "reply-lost", "protocol": HANDOFF_PROTOCOL, "serves": True}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            assert self.path == "/api/handoff/run"
            assert self.headers.get(HANDOFF_TOKEN_HEADER) == "tok"
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert payload["project"] == str(project)
            authority_exits.append(
                comment_add(project, marker, env={"PODCAST_NO_STUDIO_HANDOFF": "1"}).returncode
            )
            authority_marker_counts.append(comment_bodies(project).count(marker))
            if reply_code is None:
                self.connection.shutdown(socket.SHUT_RDWR)
                self.connection.close()
                return
            body = json.dumps({"code": reply_code, "detail": "synthetic reply loss"}).encode()
            self.send_response(503)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, authority_exits, authority_marker_counts
    finally:
        server.shutdown()
        server.server_close()
        thread.join(10)


@pytest.mark.parametrize(
    "reply_code",
    [None, "unreachable", "protocol"],
    ids=["closed-before-headers", "synthetic-unreachable", "synthetic-protocol"],
)
def test_an_accepted_command_with_a_lost_reply_is_not_replayed_locally(
    minimal_project: Path, reply_code: str | None
) -> None:
    marker = "accepted-before-reply-loss"
    with _accepted_command_with_lost_reply(minimal_project, marker, reply_code=reply_code) as (
        port,
        authority_exits,
        authority_marker_counts,
    ):
        announce_studio_host(
            minimal_project,
            StudioHost("reply-lost", os.getpid(), "127.0.0.1", port, "tok", "0"),
        )
        result = comment_add(minimal_project, marker)

    assert authority_exits == [0]
    assert authority_marker_counts == [1]
    assert comment_bodies(minimal_project) == [marker]
    assert result.returncode == 1
    assert "may have changed the project" in result.stderr


def test_studio_announces_itself_privately_and_withdraws_on_exit(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, stop = _start_studio(minimal_project, monkeypatch)
    try:
        host = read_studio_host(minimal_project)
        assert host is not None
        assert (host.host, host.port, host.pid) == ("127.0.0.1", run.port, os.getpid())
        if os.name != "nt":
            assert stat.S_IMODE(studio_host_path(minimal_project).stat().st_mode) == 0o600
    finally:
        stop()
    assert read_studio_host(minimal_project) is None


def test_a_studio_on_the_ipv6_wildcard_takes_the_command_on_ipv6_loopback(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--host ::`` announces ``::1``, which answers whether or not the socket is dual-stack (#2534)."""
    run, stop = _start_studio(minimal_project, monkeypatch, "::")
    try:
        host = read_studio_host(minimal_project)
        assert host is not None
        assert (host.host, host.port) == ("::1", run.port)
        result = comment_add(minimal_project, "over ipv6")
    finally:
        stop()

    assert result.returncode == 0, result.stderr
    assert comment_bodies(minimal_project) == ["over ipv6"]
    assert [argv[:2] for argv in run.commands] == [["comment", "add"]]


def test_a_command_runs_in_the_studio_serving_https(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, stop = _start_studio(minimal_project, monkeypatch, tls=True)
    try:
        result = comment_add(minimal_project, "over https")
    finally:
        stop()

    assert result.returncode == 0, result.stderr
    assert comment_bodies(minimal_project) == ["over https"]
    assert [argv[:2] for argv in run.commands] == [["comment", "add"]]


@pytest.mark.parametrize("case", ["another certificate", "no certificate named", "plain http"])
def test_nothing_is_sent_or_written_when_https_cannot_prove_it_is_studio(
    minimal_project: Path, tmp_path: Path, case: str
) -> None:
    studios = ensure_local_tls_cert("127.0.0.1", cert_dir=tmp_path / "studio-tls")
    certfile = "" if case == "no certificate named" else str(studios.certfile)
    with tls_impostor(tmp_path / "other-tls", tls=case != "plain http") as impostor:
        announce_studio_host(
            minimal_project,
            StudioHost(
                "gone",
                os.getpid(),
                "127.0.0.1",
                impostor.port,
                "tok",
                "0",
                tls=True,
                tls_certfile=certfile,
            ),
        )
        result = comment_add(minimal_project, "behind its back")

    assert impostor.requests == []
    assert result.returncode == 1
    assert "could not be verified" in result.stderr
    assert comment_bodies(minimal_project) == []


def _announce_https(project: Path, port: int, certfile: Path) -> None:
    host = StudioHost(
        instance="impostor",
        pid=os.getpid(),
        host="127.0.0.1",
        port=port,
        token="secret-token",
        version="0",
        tls=True,
        tls_certfile=str(certfile),
    )
    studio_host_module.announce_studio_host(project, host)


def test_the_ping_deadline_holds_against_an_https_studio_that_trickles_its_reply(
    minimal_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(studio_host_module, "PING_TIMEOUT_SEC", 1.0)
    cert = ensure_local_tls_cert("127.0.0.1", cert_dir=tmp_path / "tls")
    with tls_trickle(cert, every_sec=0.2, body_bytes=40) as port:
        _announce_https(minimal_project, port, cert.certfile)
        started = time.monotonic()
        with pytest.raises(studio_host_module.StudioUnresponsive):
            studio_host_module.locate_studio(minimal_project)
        elapsed = time.monotonic() - started
    # Two attempts of one second each; the whole reply would take eight seconds an attempt.
    assert elapsed < 5.0, elapsed


def test_a_studio_given_a_relative_certificate_path_is_found_from_another_folder(
    minimal_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cert = ensure_local_tls_cert("127.0.0.1", cert_dir=tmp_path / "tls")
    monkeypatch.chdir(tmp_path / "tls")
    relative = dataclasses.replace(
        cert, certfile=Path(cert.certfile.name), keyfile=Path(cert.keyfile.name)
    )
    run, stop = _start_studio(minimal_project, monkeypatch, tls=True, cert=relative)
    try:
        monkeypatch.chdir(tmp_path)
        assert studio_host_module.locate_studio(run.project) is not None
    finally:
        stop()


@pytest.mark.parametrize("chain", [False, True], ids=["leaf alone", "leaf with its authority"])
def test_a_studio_certificate_signed_by_a_private_authority_is_accepted(
    minimal_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chain: bool
) -> None:
    cert = PrivateCa(tmp_path / "ca").issue("studio", chain=chain)
    run, stop = _start_studio(minimal_project, monkeypatch, tls=True, cert=cert)
    try:
        assert comment_add(run.project, "private authority").returncode == 0
        assert run.commands, "the command ran in the caller, not in Studio"
    finally:
        stop()


@pytest.mark.parametrize(
    ("chain", "address", "served"),
    [
        (False, "127.0.0.1", "another"),
        (True, "127.0.0.1", "another"),
        (False, "192.0.2.1", "announced"),
    ],
    ids=["sibling certificate", "sibling, chain announced", "announced names another address"],
)
def test_a_private_authority_does_not_widen_what_is_trusted(
    minimal_project: Path, tmp_path: Path, chain: bool, address: str, served: str
) -> None:
    ca = PrivateCa(tmp_path / "ca")
    announced = ca.issue("studio", address, chain=chain)
    cert = announced if served == "announced" else ca.issue("another")
    with tls_impostor(tmp_path / "unused", cert=cert) as impostor:
        _announce_https(minimal_project, impostor.port, announced.certfile)
        with pytest.raises(studio_host_module.StudioUnverified):
            studio_host_module.locate_studio(minimal_project)
    assert impostor.requests == []


def test_command_runs_in_studio_and_waits_for_studio_to_release_the_project(
    studio: StudioRun,
) -> None:
    started = time.monotonic()
    with _studio_holds_the_project(studio, seconds=1.5):
        result = comment_add(studio.project, "from the cli")

    assert result.returncode == 0, result.stderr
    assert time.monotonic() - started >= 1.0
    assert json.loads(result.stdout)["body"] == "from the cli"
    assert comment_bodies(studio.project) == ["from the cli"]
    assert [argv[:2] for argv in studio.commands] == [["comment", "add"]]


def test_a_handed_off_command_runs_as_the_callers_actor(studio: StudioRun) -> None:
    person = comment_add(studio.project, "as a person")
    lowered = comment_add(studio.project, "as an agent", env={"PODCAST_ACTOR": "agent:claude-code"})

    assert (person.returncode, lowered.returncode) == (0, 0), (person.stderr, lowered.stderr)
    assert studio.actors == [HostPerson("cli", "cli"), HostAgent(AgentSlug("claude-code"), "cli")]
    rows = DocumentSyncService.open(studio.project).store.commands_after(0)
    assert [row["audit"]["actor_kind"] for row in rows] == ["host_person", "host_agent"]


def test_failure_message_and_exit_code_come_back_unchanged(studio: StudioRun) -> None:
    direct = podcast(
        "comment", "add", "--project", str(studio.project), "--body", "x", "--author", "a",
        "--start", "5", "--end", "1",
        env={"PODCAST_NO_STUDIO_HANDOFF": "1"},
    )  # fmt: skip
    handed = podcast(
        "comment", "add", "--project", str(studio.project), "--body", "x", "--author", "a",
        "--start", "5", "--end", "1",
    )  # fmt: skip
    assert direct.returncode == handed.returncode == 1, (direct.stderr, handed.stderr)
    # A handed-off call that Studio never saw ran directly: the stderr names why.
    assert handed.stderr == direct.stderr != "", handed.stderr
    assert len(studio.commands) == 1, f"the CLI did not reach Studio: {handed.stderr!r}"


def test_relative_paths_resolve_against_the_callers_directory(
    studio: StudioRun, tmp_path: Path
) -> None:
    caller = tmp_path / "elsewhere"
    caller.mkdir()
    relative = os.path.relpath(studio.project, caller)
    result = podcast(
        "comment", "list", "--project", relative, cwd=caller
    )  # fmt: skip
    assert result.returncode == 0, result.stderr
    assert studio.commands[0][3] == str(studio.project)


def test_a_text_file_is_read_from_the_callers_directory(studio: StudioRun, tmp_path: Path) -> None:
    (tmp_path / "title.txt").write_text("From the file", encoding="utf-8")
    result = podcast(
        "feed", "set", "item.title", "@title.txt", "--project", str(studio.project), cwd=tmp_path
    )  # fmt: skip
    assert result.returncode == 0, result.stderr
    assert "From the file" in result.stdout
    assert studio.commands[0][3] == f"@{tmp_path.resolve() / 'title.txt'}"


def test_two_commands_at_once_both_land(studio: StudioRun) -> None:
    first = threading.Thread(target=comment_add, args=(studio.project, "one"))
    second = threading.Thread(target=comment_add, args=(studio.project, "two"))
    first.start()
    second.start()
    first.join(90)
    second.join(90)
    assert sorted(comment_bodies(studio.project)) == ["one", "two"]
    assert len(studio.commands) == 2


def test_a_waiting_command_says_what_studio_is_busy_with(
    studio: StudioRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    def status(_project: str) -> dict[str, Any]:
        return {
            "running": True,
            "jobs": [
                {"kind": "agent", "status": "running", "label": "pipeline run", "elapsed_sec": 1},
                {
                    "kind": "render_preview",
                    "status": "running",
                    "label": "Building the mix",
                    "elapsed_sec": 42.0,
                },
            ],
        }

    monkeypatch.setattr(handoff_route, "BUSY_NOTICE_AFTER_SEC", 0.05)
    monkeypatch.setattr(studio.app.state, "jobs", SimpleNamespace(status=status))
    with _studio_holds_the_project(studio, seconds=1.0):
        result = comment_add(studio.project, "after the mix")
    assert result.returncode == 0, result.stderr
    assert "Studio is busy with Building the mix (42s so far)" in result.stderr
    assert "pipeline run" not in result.stderr
    assert comment_bodies(studio.project) == ["after the mix"]


def test_cancelling_a_command_that_waits_for_the_project_stops_it_before_it_runs(
    studio: StudioRun,
) -> None:
    host = read_studio_host(studio.project)
    assert host is not None
    headers = {HANDOFF_TOKEN_HEADER: host.token, "Content-Type": "application/json"}
    body = json.dumps(
        {
            "protocol": HANDOFF_PROTOCOL,
            "argv": [
                "comment", "add", "--project", str(studio.project),
                "--body", "never", "--author", "a", "--start", "1",
            ],
            "project": str(studio.project),
            "cwd": str(studio.project.parent),
            "actor": "host",
        }
    ).encode()  # fmt: skip
    with _studio_holds_the_project(studio, seconds=4.0):
        request = urllib.request.Request(
            f"http://127.0.0.1:{studio.port}/api/handoff/run", data=body, headers=headers
        )
        with urllib.request.urlopen(request, timeout=30) as stream:
            run_id = json.loads(stream.readline())["run"]
            _wait_until(lambda: len(studio.commands) == 1, "the command never started")
            cancel = urllib.request.Request(
                f"http://127.0.0.1:{studio.port}/api/handoff/cancel?run={run_id}",
                method="POST",
                headers=headers,
            )
            urllib.request.urlopen(cancel, timeout=5).close()
            events = [json.loads(line) for line in stream]
    assert events[-1]["t"] == "exit"
    assert events[-1]["code"] != 0
    assert comment_bodies(studio.project) == []


def test_direct_write_when_the_caller_opts_out(studio: StudioRun) -> None:
    result = comment_add(studio.project, env={"PODCAST_NO_STUDIO_HANDOFF": "1"})
    assert result.returncode == 0, result.stderr
    assert studio.commands == []


def test_direct_write_when_studio_serves_another_project(studio: StudioRun, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    assert podcast("episode", "init", "--dir", str(other), "--name", "other").returncode == 0
    announcement = studio_host_path(other)
    announcement.parent.mkdir(parents=True, exist_ok=True)
    announcement.write_text(studio_host_path(studio.project).read_text(encoding="utf-8"))
    result = comment_add(other / "episode.sharecut")
    assert result.returncode == 0, result.stderr
    assert studio.commands == []
    assert comment_bodies(other / "episode.sharecut") == ["hello"]


def test_direct_write_when_the_announcing_studio_is_gone(minimal_project: Path) -> None:
    announcement = studio_host_path(minimal_project)
    announcement.parent.mkdir(parents=True, exist_ok=True)
    announcement.write_text(
        json.dumps(
            {
                "instance": "deadbeef",
                "pid": 2**22,
                "host": "127.0.0.1",
                "port": 9,
                "token": "stale",
                "version": "0",
            }
        )
    )
    result = comment_add(minimal_project)
    assert result.returncode == 0, result.stderr
    assert comment_bodies(minimal_project) == ["hello"]


def test_settings_that_differ_from_studios_run_directly_and_say_so(studio: StudioRun) -> None:
    result = comment_add(studio.project, env={"PODCAST_BATCH": "1"})
    assert result.returncode == 0, result.stderr
    assert studio.commands == []
    assert "PODCAST_BATCH" in result.stderr
    assert "Writing directly instead" in result.stderr


def test_cli_refuses_a_same_file_alias_without_suggesting_a_direct_write(studio: StudioRun) -> None:
    alias = studio.project.with_name("project-alias.json")
    alias.hardlink_to(studio.project)
    before = studio.project.read_bytes()

    result = podcast("info", "--project", str(alias))

    assert result.returncode == 1, result.stderr
    assert str(studio.project) in result.stderr
    assert "Nothing was run" in result.stderr
    assert "PODCAST_NO_STUDIO_HANDOFF" not in result.stderr
    assert "may have" not in result.stderr
    assert studio.commands == []
    assert alias.samefile(studio.project)
    assert alias.read_bytes() == studio.project.read_bytes() == before


def test_cli_reads_a_hardlink_in_another_folder_without_handoff(
    studio: StudioRun, tmp_path: Path
) -> None:
    other = tmp_path / "other-folder"
    other.mkdir()
    alias = other / studio.project.name
    alias.hardlink_to(studio.project)
    before = studio.project.read_bytes()

    result = podcast("info", "--project", str(alias))

    assert result.returncode == 0, result.stderr
    assert studio.commands == []
    assert alias.samefile(studio.project)
    assert alias.read_bytes() == studio.project.read_bytes() == before


@pytest.mark.parametrize("form", ["separate", "inline", "repeated", "env_differs"])
def test_cli_alias_write_is_not_executed_or_replayed(studio: StudioRun, form: str) -> None:
    alias = studio.project.with_name("project-alias.json")
    alias.hardlink_to(studio.project)
    before = studio.project.read_bytes()
    history = studio.project.parent / "history"
    history_before = {
        p.relative_to(history): p.read_bytes() for p in history.rglob("*") if p.is_file()
    }
    project_args = ["--project", str(alias)]
    if form == "inline":
        project_args = [f"--project={alias}"]
    elif form == "repeated":
        project_args = ["--project", str(studio.project), f"--project={alias}"]
    env = {"PODCAST_BATCH": "1"} if form == "env_differs" else None

    result = podcast(
        "comment", "add", *project_args, "--body", "must not land", "--author", "agent",
        "--start", "1", env=env,
    )  # fmt: skip

    assert result.returncode == 1, result.stderr
    assert "Nothing was run" in result.stderr
    assert "Writing directly instead" not in result.stderr
    assert studio.commands == []
    assert alias.samefile(studio.project)
    assert alias.read_bytes() == studio.project.read_bytes() == before
    assert {
        p.relative_to(history): p.read_bytes() for p in history.rglob("*") if p.is_file()
    } == history_before


@pytest.mark.parametrize("alias_kind", ["served", "symlink"])
def test_a_write_through_the_served_filename_still_lands(
    studio: StudioRun, alias_kind: str
) -> None:
    target = studio.project
    if alias_kind == "symlink":
        target = studio.project.with_name("project-symlink.json")
        target.symlink_to(studio.project)

    result = comment_add(target)

    assert result.returncode == 0, result.stderr
    assert studio.commands
    assert comment_bodies(studio.project) == ["hello"]


@pytest.mark.parametrize("alias_in", ["body", "argv"])
@pytest.mark.parametrize("fallback", ["protocol", "env_differs"])
def test_alias_run_refusal_precedes_local_replay_conditions(
    studio: StudioRun, alias_in: str, fallback: str
) -> None:
    host = read_studio_host(studio.project)
    assert host is not None
    alias = studio.project.with_name("project-alias.json")
    alias.hardlink_to(studio.project)
    before = studio.project.read_bytes()
    project = str(alias if alias_in == "body" else studio.project)
    argv_project = str(alias if alias_in == "argv" else studio.project)
    body = json.dumps(
        {
            "protocol": 999 if fallback == "protocol" else HANDOFF_PROTOCOL,
            "argv": ["info", "--project", argv_project],
            "project": project,
            "cwd": str(studio.project.parent),
            "actor": "host",
            "env": {"PODCAST_BATCH": "1"} if fallback == "env_differs" else {},
        }
    ).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{studio.port}/api/handoff/run",
        data=body,
        headers={HANDOFF_TOKEN_HEADER: host.token, "Content-Type": "application/json"},
    )

    with pytest.raises(urllib.error.HTTPError) as denied:
        urllib.request.urlopen(request, timeout=5)

    assert denied.value.code == 409
    assert json.load(denied.value)["code"] == "project_alias"
    assert studio.commands == []
    assert alias.samefile(studio.project)
    assert alias.read_bytes() == studio.project.read_bytes() == before


@pytest.mark.parametrize("alias_in", ["body", "argv"])
def test_an_admitted_alias_stays_terminal_after_studio_replaces_its_file(
    studio: StudioRun, monkeypatch: pytest.MonkeyPatch, alias_in: str
) -> None:
    host = read_studio_host(studio.project)
    assert host is not None
    alias = studio.project.with_name("project-alias.json")
    alias.hardlink_to(studio.project)
    before = alias.read_bytes()
    saved = json.loads(before)
    saved["name"] = "Studio saved concurrently"
    replacement = studio.project.with_name("next.sharecut")
    replacement.write_text(json.dumps(saved), encoding="utf-8")
    replacement.chmod(0o600)
    saved_bytes = replacement.read_bytes()
    stat_file = Path.stat
    resolve_path = Path.resolve
    is_directory = Path.is_dir
    alias_identity: os.stat_result | None = None
    replaced = False

    def stat_then_publish(path: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        nonlocal alias_identity, replaced
        observed = stat_file(path, *args, **kwargs)
        if path == alias:
            alias_identity = observed
        elif path == studio.project and alias_identity is not None and not replaced:
            assert os.path.samestat(alias_identity, observed)
            replacement.replace(studio.project)
            replaced = True
        return observed

    def resolve_project_file(path: Path, *args: Any, **kwargs: Any) -> Path:
        if path in {alias, studio.project}:
            return path
        return resolve_path(path, *args, **kwargs)

    def is_project_directory(path: Path, *args: Any, **kwargs: Any) -> bool:
        if path in {alias, studio.project}:
            return False
        return is_directory(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve_project_file)
    monkeypatch.setattr(Path, "is_dir", is_project_directory)
    monkeypatch.setattr(Path, "stat", stat_then_publish)
    body = json.dumps(
        {
            "protocol": HANDOFF_PROTOCOL,
            "argv": [
                "comment",
                "add",
                "--project",
                str(alias),
                "--body",
                "must not land",
                "--author",
                "agent",
                "--start",
                "1",
            ],
            "project": str(alias if alias_in == "body" else studio.project),
            "cwd": str(studio.project.parent),
            "actor": "host",
        }
    ).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{studio.port}/api/handoff/run",
        data=body,
        headers={HANDOFF_TOKEN_HEADER: host.token, "Content-Type": "application/json"},
    )

    try:
        response = urllib.request.urlopen(request, timeout=5)
    except urllib.error.HTTPError as denied:
        response = denied
    with response:
        status = response.status
        reply_body = response.read()

    assert replaced
    assert status == 409
    assert json.loads(reply_body)["code"] == "project_alias"
    assert studio.commands == []
    assert alias.read_bytes() == before
    assert studio.project.read_bytes() == saved_bytes


@pytest.mark.parametrize(
    ("case", "ping_serves", "refusal"),
    [
        ("alias_body", True, "project_alias"),
        ("alias_argv", True, "project_alias"),
        ("workspace", True, None),
        ("different", False, "not_served"),
        ("missing", False, "not_served"),
        ("served_missing", False, "not_served"),
        ("both_missing", False, "not_served"),
        ("unserved", False, "not_served"),
        ("invalid", False, "not_served"),
        ("argv_other", True, "not_eligible"),
    ],
)
def test_handoff_checks_existing_project_identity(
    studio: StudioRun, case: str, ping_serves: bool, refusal: str | None
) -> None:
    host = read_studio_host(studio.project)
    assert host is not None
    project = argv_project = str(studio.project)
    if case.startswith("alias_"):
        alias = studio.project.with_name("project-alias.json")
        alias.hardlink_to(studio.project)
        if case == "alias_body":
            project = str(alias)
        else:
            argv_project = str(alias)
    elif case == "workspace":
        project = argv_project = str(studio.project.parent)
    elif case in {"different", "argv_other"}:
        other = studio.project.with_name("other.project.json")
        other.write_bytes(studio.project.read_bytes())
        assert not other.samefile(studio.project)
        if case == "different":
            project = str(other)
        else:
            argv_project = str(other)
    elif case == "missing":
        project = str(studio.project.with_name("missing.json"))
    elif case in {"served_missing", "both_missing"}:
        studio.project.unlink()
        if case == "served_missing":
            other = studio.project.with_name("other.json")
            other.write_text("{}")
            project = str(other)
    elif case == "unserved":
        handoff_route.set_served_project(studio.app, None)
    elif case == "invalid":
        project = "\0"

    query = urllib.parse.urlencode({"project": project})
    headers = {HANDOFF_TOKEN_HEADER: host.token, "Content-Type": "application/json"}
    ping = urllib.request.Request(
        f"http://127.0.0.1:{studio.port}/api/handoff/ping?{query}", headers=headers
    )
    with urllib.request.urlopen(ping, timeout=5) as response:
        assert json.load(response)["serves"] is ping_serves

    argv = ["info", "--project", argv_project]
    body = json.dumps(
        {
            "protocol": HANDOFF_PROTOCOL,
            "argv": argv,
            "project": project,
            "cwd": str(studio.project.parent),
            "actor": "host",
        }
    ).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{studio.port}/api/handoff/run", data=body, headers=headers
    )
    if refusal is not None:
        with pytest.raises(urllib.error.HTTPError) as denied:
            urllib.request.urlopen(request, timeout=5)
        assert denied.value.code == 409
        assert json.load(denied.value)["code"] == refusal
        assert studio.commands == []
    else:
        with urllib.request.urlopen(request, timeout=30) as response:
            events = [json.loads(line) for line in response]
        assert events[-1] == {"t": "exit", "code": 0}
        assert studio.commands == [argv]


@pytest.mark.parametrize("route", ["ping", "run"])
@pytest.mark.parametrize("token", [None, "wrong"])
def test_the_run_and_ping_routes_need_the_announced_token(
    studio: StudioRun, route: str, token: str | None
) -> None:
    url = f"http://127.0.0.1:{studio.port}/api/handoff/ping?project={studio.project}"
    headers = {} if token is None else {HANDOFF_TOKEN_HEADER: token}
    data = None
    if route == "run":
        url = f"http://127.0.0.1:{studio.port}/api/handoff/run"
        headers["Content-Type"] = "application/json"
        data = json.dumps(
            {
                "protocol": HANDOFF_PROTOCOL,
                "argv": ["info", "--project", str(studio.project)],
                "project": str(studio.project),
                "cwd": str(studio.project.parent),
                "actor": "host",
            }
        ).encode()
    with pytest.raises(urllib.error.HTTPError) as denied:
        urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=5)
    assert denied.value.code == 401
    assert json.load(denied.value)["code"] == "bad_token"
    assert studio.commands == []
    host = read_studio_host(studio.project)
    assert host is not None
    request = urllib.request.Request(
        f"http://127.0.0.1:{studio.port}/api/handoff/ping?project={studio.project}",
        headers={HANDOFF_TOKEN_HEADER: host.token},
    )
    with urllib.request.urlopen(request, timeout=5) as ok:
        assert json.load(ok)["serves"] is True


def test_a_command_that_never_runs_in_studio_is_refused_by_studio(studio: StudioRun) -> None:
    host = read_studio_host(studio.project)
    assert host is not None
    body = json.dumps(
        {
            "protocol": HANDOFF_PROTOCOL,
            "argv": ["gui", "--project", str(studio.project)],
            "project": str(studio.project),
            "cwd": str(studio.project.parent),
            "actor": "host",
        }
    ).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{studio.port}/api/handoff/run",
        data=body,
        headers={HANDOFF_TOKEN_HEADER: host.token, "Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(request, timeout=5)
    assert refused.value.code == 409
    assert json.load(refused.value)["code"] == "not_eligible"


@pytest.mark.parametrize("actor", ["system", "share:abc", "root", ""])
def test_studio_refuses_a_handoff_that_names_no_known_actor(studio: StudioRun, actor: str) -> None:
    host = read_studio_host(studio.project)
    assert host is not None
    body = json.dumps(
        {
            "protocol": HANDOFF_PROTOCOL,
            "argv": [
                "comment",
                "add",
                "--project",
                str(studio.project),
                "--body",
                "b",
                "--author",
                "a",
                "--start",
                "1",
            ],
            "project": str(studio.project),
            "cwd": str(studio.project.parent),
            "actor": actor,
        }
    ).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{studio.port}/api/handoff/run",
        data=body,
        headers={HANDOFF_TOKEN_HEADER: host.token, "Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(request, timeout=5)
    assert refused.value.code == 409
    assert json.load(refused.value)["code"] == "actor_unknown"
    assert studio.commands == []
    assert comment_bodies(studio.project) == []


def test_the_cli_reports_an_unknown_actor_as_a_refusal_not_a_lost_command(
    studio: StudioRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = read_studio_host(studio.project)
    assert host is not None
    monkeypatch.setattr(studio_host_module, "author_of", lambda actor: "root")
    out, err = io.StringIO(), io.StringIO()
    with pytest.raises(HandoffRefused) as refused:
        hand_off(
            host,
            argv=["comment", "add", "--project", str(studio.project), "--body", "b",
                  "--author", "a", "--start", "1"],
            project=str(studio.project),
            cwd=str(studio.project.parent),
            actor=HostPerson("cli", "cli"),
            out=out,
            err=err,
        )  # fmt: skip
    assert refused.value.code == "actor_unknown"
    assert "may have changed the project" not in refused.value.detail
    assert studio.commands == []


def test_cancel_stops_a_running_command(studio: StudioRun) -> None:
    started = threading.Event()
    slow = typer.Typer()

    @slow.command("slow-test")
    def _slow(project: Path = typer.Option(..., "--project")) -> None:
        typer.echo("started")
        started.set()
        check = current_cancel_check()
        assert check is not None
        _wait_until(check, "the command was never cancelled", timeout=30)
        raise typer.Exit(130)

    cli_app.command("slow-test")(_slow)
    handoff_route._click_root.cache_clear()
    try:
        host = read_studio_host(studio.project)
        assert host is not None
        headers = {HANDOFF_TOKEN_HEADER: host.token, "Content-Type": "application/json"}
        body = json.dumps(
            {
                "protocol": HANDOFF_PROTOCOL,
                "argv": ["slow-test", "--project", str(studio.project)],
                "project": str(studio.project),
                "cwd": str(studio.project.parent),
                "actor": "host",
            }
        ).encode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{studio.port}/api/handoff/run", data=body, headers=headers
        )
        with urllib.request.urlopen(request, timeout=30) as stream:
            run_id = json.loads(stream.readline())["run"]
            assert json.loads(stream.readline()) == {"t": "out", "s": "started\n"}
            cancel = urllib.request.Request(
                f"http://127.0.0.1:{studio.port}/api/handoff/cancel?run={run_id}",
                method="POST",
                headers=headers,
            )
            urllib.request.urlopen(cancel, timeout=5).close()
            events = [json.loads(line) for line in stream]
        assert events[-1] == {"t": "exit", "code": 130}
    finally:
        cli_app.registered_commands[:] = [
            c for c in cli_app.registered_commands if c.name != "slow-test"
        ]
        handoff_route._click_root.cache_clear()


def test_no_project_command_reads_its_paths_in_a_way_the_planner_cannot_follow() -> None:
    """Every path option of a handed-off command takes one value; arguments are positional."""
    root = typer.main.get_command(cli_app)
    unsupported: list[str] = []

    def walk(command: Any, trail: tuple[str, ...]) -> None:
        if is_group(command):
            for name, child in command.commands.items():
                walk(child, (*trail, name))
            return
        if trail[0] in NOT_HANDED_OFF or not any(
            "--project" in p.opts for p in command.params if is_option(p)
        ):
            return
        for param in command.params:
            if is_option(param) and param.nargs != 1 and not param.is_flag and not param.count:
                unsupported.append(" ".join(trail) + f" {param.name}")
            if takes_path(param) and is_option(param) and param.nargs != 1:
                unsupported.append(" ".join(trail) + f" {param.name}")

    walk(root, ())
    assert unsupported == []


@pytest.mark.parametrize(
    ("param", "expected"),
    [
        (SimpleNamespace(type=SimpleNamespace(name="path")), True),
        (SimpleNamespace(type=SimpleNamespace(name="filename")), True),
        (SimpleNamespace(type=SimpleNamespace(name="text")), False),
        (SimpleNamespace(type_descriptor=SimpleNamespace(is_path=True, is_file=False)), True),
        (SimpleNamespace(type_descriptor=SimpleNamespace(is_path=False, is_file=True)), True),
        (SimpleNamespace(type_descriptor=SimpleNamespace(is_path=False, is_file=False)), False),
    ],
    ids=["old-path", "old-filename", "old-text", "new-path", "new-file", "new-text"],
)
def test_takes_path_reads_either_typer_parameter_shape(param: Any, expected: bool) -> None:
    assert takes_path(param) is expected


def test_takes_path_rejects_a_parameter_with_neither_shape() -> None:
    with pytest.raises(TypeError, match=r"cannot classify parameter 'odd'.*typer"):
        takes_path(SimpleNamespace(name="odd"))


def test_takes_path_classifies_real_project_option_and_path_argument() -> None:
    root = typer.main.get_command(cli_app)
    project_options: list[Any] = []
    path_arguments: list[Any] = []

    def walk(command: Any) -> None:
        if is_group(command):
            for child in command.commands.values():
                walk(child)
            return
        for param in command.params:
            if is_option(param) and "--project" in param.opts:
                project_options.append(param)
            if not is_option(param) and takes_path(param):
                path_arguments.append(param)

    walk(root)
    assert project_options
    assert all(takes_path(param) for param in project_options)
    assert path_arguments


def test_plan_makes_paths_absolute_and_keeps_everything_else(tmp_path: Path) -> None:
    tmp_path = tmp_path.resolve()
    root = typer.main.get_command(cli_app)
    plan = plan_handoff(
        root,
        ["--no-progress", "comment", "add", "--project", "ep/episode.sharecut", "--body=x",
         "--author", "a", "--start", "-1.5"],
        tmp_path,
    )  # fmt: skip
    assert plan is not None
    assert plan.project == tmp_path / "ep" / "episode.sharecut"
    assert plan.argv[:5] == ["--no-progress", "comment", "add", "--project", str(plan.project)]
    assert plan.argv[5:] == ["--body=x", "--author", "a", "--start", "-1.5"]


def test_plan_makes_an_at_file_absolute_and_leaves_other_text(tmp_path: Path) -> None:
    tmp_path = tmp_path.resolve()
    root = typer.main.get_command(cli_app)
    doc = ["doc", "submit", "SetX", "--project", "/p.sharecut"]
    for given, planned in (
        (["--payload", "@p.json"], ["--payload", f"@{tmp_path / 'p.json'}"]),
        (["--payload=@p.json"], [f"--payload=@{tmp_path / 'p.json'}"]),
        (["--payload", "{}"], ["--payload", "{}"]),
    ):
        plan = plan_handoff(root, [*doc, *given], tmp_path)
        assert plan is not None
        assert plan.argv[5:] == planned
        again = plan_handoff(root, plan.argv, Path("/"))
        assert again is not None and again.argv == plan.argv
    body = ["--body", "@maya says hi", "--author", "a", "--start", "1"]
    plan = plan_handoff(root, ["comment", "add", "--project", "/p.sharecut", *body], tmp_path)
    assert plan is not None
    assert plan.argv[4:] == body


@pytest.mark.parametrize(
    "tail",
    [
        ["set-active", "--id", "v1"],
        ["share", "--pin", "--role", "viewer"],
        ["revoke-share", "--token", "t"],
    ],
)
def test_review_commands_that_name_a_project_are_handed_off(
    tail: list[str], tmp_path: Path
) -> None:
    tmp_path = tmp_path.resolve()
    root = typer.main.get_command(cli_app)
    plan = plan_handoff(root, ["review", tail[0], "--project", "ep/p.json", *tail[1:]], tmp_path)
    assert plan is not None
    assert plan.project == tmp_path / "ep" / "p.json"
    assert plan.argv == ["review", tail[0], "--project", str(plan.project), *tail[1:]]


def test_a_review_share_version_option_is_handed_off(tmp_path: Path) -> None:
    tmp_path = tmp_path.resolve()
    root = typer.main.get_command(cli_app)
    plan = plan_handoff(
        root, ["review", "share", "--project", "ep/p.json", "--version", "v1"], tmp_path
    )
    assert plan is not None
    assert plan.argv == ["review", "share", "--project", str(plan.project), "--version", "v1"]


def test_no_input_is_forwarded_to_studio(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from podcast_mcp.cli.handoff import _root_flags

    flags = _root_flags(SimpleNamespace(params={"progress": True, "no_input": True}))
    assert flags == ["--no-input"]
    plan = plan_handoff(
        typer.main.get_command(cli_app),
        [*flags, "comment", "add", "--project", "ep/episode.sharecut", "--body=x"],
        tmp_path.resolve(),
    )
    assert plan is not None
    assert plan.argv[0] == "--no-input"


def test_plan_resolves_symlinks_before_dotdot(tmp_path: Path) -> None:
    tmp_path = tmp_path.resolve()
    (tmp_path / "real").mkdir()
    (tmp_path / "here").mkdir()
    (tmp_path / "here" / "link").symlink_to(tmp_path / "real")
    root = typer.main.get_command(cli_app)
    plan = plan_handoff(root, ["comment", "list", "--project", "link/../p.json"], tmp_path / "here")
    assert plan is not None
    assert plan.project == tmp_path / "p.json"


@pytest.mark.parametrize(
    "argv",
    [
        ["gui", "--project", "p.json"],
        ["play", "range", "--project", "p.json"],
        ["comment", "add", "--help"],
        ["comment", "list"],
        ["pipeline", "list"],
        ["relay", "bucket-setup", "--config", "relay.yaml"],
        ["--version"],
        ["review", "backup-registry"],
        ["review", "backup-registry", "--dest", "backup.db"],
        ["comment", "list", "--unknown", "1", "--project", "p.json"],
        ["not-a-command", "--project", "p.json"],
    ],
)
def test_plan_leaves_commands_that_are_not_project_edits_alone(
    argv: list[str], tmp_path: Path
) -> None:
    root = typer.main.get_command(cli_app)
    assert plan_handoff(root, argv, tmp_path) is None


def test_a_studio_that_stays_silent_stops_the_command_instead_of_writing_directly(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from podcast_mcp.services.app import studio_host as studio_host_module

    monkeypatch.setattr(studio_host_module, "PING_TIMEOUT_SEC", 0.2)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(8)
    try:
        announce_studio_host(
            minimal_project,
            StudioHost("silent", os.getpid(), "127.0.0.1", sock.getsockname()[1], "tok", "0"),
        )
        result = CliRunner().invoke(
            cli_app,
            [
                "comment", "add", "--project", str(minimal_project), "--body", "x",
                "--author", "a", "--start", "1",
            ],
        )  # fmt: skip
    finally:
        sock.close()
    assert result.exit_code == 1
    assert "did not answer in time" in result.output
    assert comment_bodies(minimal_project) == []


def test_a_studio_answering_the_ping_with_an_empty_list_stops_the_command_with_a_message(
    minimal_project: Path,
) -> None:
    from typer.testing import CliRunner

    with ping_answering(200, b"[]") as port:
        announce_studio_host(
            minimal_project, StudioHost("x", os.getpid(), "127.0.0.1", port, "tok", "0")
        )
        result = CliRunner().invoke(
            cli_app,
            [
                "comment", "add", "--project", str(minimal_project), "--body", "x",
                "--author", "a", "--start", "1",
            ],
        )  # fmt: skip
    assert result.exit_code == 1
    assert "not a Studio reply" in result.output
    assert "Traceback" not in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert comment_bodies(minimal_project) == []


@pytest.mark.parametrize("status", [404, 503])
def test_a_live_studio_http_error_stops_the_command_without_a_direct_write(
    minimal_project: Path, status: int
) -> None:
    from typer.testing import CliRunner

    with ping_answering(status, b"service unavailable") as port:
        announce_studio_host(
            minimal_project, StudioHost("x", os.getpid(), "127.0.0.1", port, "tok", "0")
        )
        result = CliRunner().invoke(
            cli_app,
            [
                "comment", "add", "--project", str(minimal_project), "--body", "x",
                "--author", "a", "--start", "1",
            ],
        )  # fmt: skip
    assert result.exit_code == 1
    assert "not a Studio reply" in result.output
    assert "Traceback" not in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert comment_bodies(minimal_project) == []


@pytest.mark.parametrize(
    ("bind_host", "listen_host", "address"),
    [
        ("", None, "127.0.0.1"),
        ("localhost", None, "127.0.0.1"),
        ("localhost", "::1", "127.0.0.1"),
        ("127.0.0.1", None, "127.0.0.1"),
        ("127.0.0.1", "127.0.0.1", "127.0.0.1"),
        ("::1", None, "::1"),
        ("::1", "::1", "::1"),
        ("0.0.0.0", None, "127.0.0.1"),
        ("0.0.0.0", "0.0.0.0", "127.0.0.1"),
        ("::", None, "::1"),
        ("::", "::", "::1"),
        ("127.0.0.2", None, "127.0.0.2"),
        ("127.0.0.2", "127.0.0.2", "127.0.0.2"),
        ("192.0.2.2", None, "192.0.2.2"),
        ("192.0.2.2", "192.0.2.2", "192.0.2.2"),
        ("fe80::1%eth0", "fe80::1%eth0", "fe80::1%eth0"),
        ("myhost.local", "192.0.2.2", "192.0.2.2"),
        ("myhost.local", None, None),
        ("garbage", None, None),
    ],
)
def test_a_studio_announces_the_address_it_really_listens_on(
    bind_host: str, listen_host: str | None, address: str | None
) -> None:
    state = handoff_route.StudioHostState(bind_host)
    state.listen_host = listen_host
    assert state.address == address


def _announcing_app(project: Path, bind_host: str) -> Any:
    return create_app(served_project=project, bind_host=bind_host)


def test_a_studio_on_a_lan_address_announces_it_privately_and_withdraws_on_exit(
    minimal_project: Path,
) -> None:
    run_app = _announcing_app(minimal_project, "192.0.2.2")
    handoff_route.listening(run_app, port=8123, host="192.0.2.2")
    host = read_studio_host(minimal_project)
    assert host is not None
    assert (host.host, host.port, host.pid) == ("192.0.2.2", 8123, os.getpid())
    assert host.hostname == socket.gethostname()
    if os.name != "nt":
        assert stat.S_IMODE(studio_host_path(minimal_project).stat().st_mode) == 0o600
    handoff_route.stopped(run_app)
    assert read_studio_host(minimal_project) is None


def test_a_studio_bound_to_a_name_announces_the_address_it_resolved_to(
    minimal_project: Path,
) -> None:
    run_app = _announcing_app(minimal_project, "myhost.local")
    handoff_route.listening(run_app, port=8123, host="192.0.2.2")
    host = read_studio_host(minimal_project)
    assert host is not None
    assert host.host == "192.0.2.2"
    handoff_route.stopped(run_app)


def test_a_studio_bound_to_a_name_with_no_resolved_address_announces_nothing(
    minimal_project: Path,
) -> None:
    run_app = _announcing_app(minimal_project, "myhost.local")
    handoff_route.listening(run_app, port=8123)
    assert not studio_host_path(minimal_project).exists()
    handoff_route.stopped(run_app)


def test_a_studio_that_is_not_listening_yet_announces_nothing(minimal_project: Path) -> None:
    run_app = _announcing_app(minimal_project, "192.0.2.2")
    assert not studio_host_path(minimal_project).exists()
    handoff_route.stopped(run_app)


def test_a_wildcard_studio_still_announces_loopback_with_no_machine_name(
    minimal_project: Path,
) -> None:
    run_app = _announcing_app(minimal_project, "0.0.0.0")
    handoff_route.listening(run_app, port=8123, host="0.0.0.0")
    raw = json.loads(studio_host_path(minimal_project).read_text(encoding="utf-8"))
    assert raw["host"] == "127.0.0.1"
    assert "hostname" not in raw
    handoff_route.stopped(run_app)


def _loopback_studio(project: Path, port: int) -> Any:
    run_app = _announcing_app(project, "127.0.0.1")
    handoff_route.listening(run_app, port=port, host="127.0.0.1")
    return run_app


def _ended_pid() -> int:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


def test_a_studio_takes_the_announcement_back_when_the_other_studio_on_its_project_withdraws(
    minimal_project: Path,
) -> None:
    """Two Studios on one project share one announcement; the one left serving keeps it (#2534)."""
    first = _loopback_studio(minimal_project, 8123)
    second = _loopback_studio(minimal_project, 8124)
    try:
        handoff_route.keep_announced(first)
        host = read_studio_host(minimal_project)
        assert host is not None
        # A live Studio's announcement is left alone, so the two never take turns writing it.
        assert (host.instance, host.port) == (second.state.studio_host.instance, 8124)

        handoff_route.stopped(second)
        assert read_studio_host(minimal_project) is None
        handoff_route.keep_announced(first)
        host = read_studio_host(minimal_project)
        assert host is not None
        assert (host.instance, host.port) == (first.state.studio_host.instance, 8123)
    finally:
        handoff_route.stopped(second)
        handoff_route.stopped(first)
    assert read_studio_host(minimal_project) is None


def _announce_ended_studio(project: Path, instance: str = "crashed") -> None:
    announce_studio_host(
        project,
        StudioHost(
            instance=instance,
            pid=_ended_pid(),
            host="127.0.0.1",
            port=8124,
            token="t",
            version="0",
        ),
    )


def test_a_studio_takes_back_an_announcement_naming_an_ended_process(
    minimal_project: Path,
) -> None:
    run_app = _loopback_studio(minimal_project, 8123)
    try:
        _announce_ended_studio(minimal_project)
        handoff_route.keep_announced(run_app)
        host = read_studio_host(minimal_project)
        assert host is not None
        assert (host.instance, host.port) == (run_app.state.studio_host.instance, 8123)
    finally:
        handoff_route.stopped(run_app)


def test_a_replaced_studio_that_writes_the_file_again_is_left_alone(
    minimal_project: Path,
) -> None:
    """A Studio this one replaced as ended, writing again, lives where its pid cannot be seen
    (another computer sharing the folder, another container): the two must not take turns."""
    run_app = _loopback_studio(minimal_project, 8123)
    try:
        _announce_ended_studio(minimal_project, "elsewhere")
        handoff_route.keep_announced(run_app)
        _announce_ended_studio(minimal_project, "elsewhere")
        handoff_route.keep_announced(run_app)
        host = read_studio_host(minimal_project)
        assert host is not None and host.instance == "elsewhere"
    finally:
        handoff_route.stopped(run_app)


def test_an_announcement_the_studio_cannot_read_is_left_alone(minimal_project: Path) -> None:
    """A folder that cannot keep the file private makes every announcement unreadable, a
    Studio's own included; rewriting it every check would only make two Studios take turns."""
    run_app = _loopback_studio(minimal_project, 8123)
    try:
        studio_host_path(minimal_project).write_text("{", encoding="utf-8")
        handoff_route.keep_announced(run_app)
        assert studio_host_path(minimal_project).read_text(encoding="utf-8") == "{"
    finally:
        handoff_route.stopped(run_app)


@pytest.mark.parametrize("left_behind", ["withdrawn", "ended"])
def test_an_announcement_that_failed_to_write_is_tried_again(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch, left_behind: str
) -> None:
    run_app = _loopback_studio(minimal_project, 8123)
    real = handoff_route.announce_studio_host
    failures = [OSError("disk full")]

    def flaky(project: Path, host: StudioHost) -> None:
        if failures:
            raise failures.pop()
        real(project, host)

    try:
        handoff_route.stopped(_loopback_studio(minimal_project, 8124))
        if left_behind == "ended":
            _announce_ended_studio(minimal_project)
        monkeypatch.setattr(handoff_route, "announce_studio_host", flaky)
        handoff_route.keep_announced(run_app)
        host = read_studio_host(minimal_project)
        assert (host and host.instance) == (None if left_behind == "withdrawn" else "crashed")
        handoff_route.keep_announced(run_app)
        host = read_studio_host(minimal_project)
        assert host is not None
        assert (host.instance, host.port) == (run_app.state.studio_host.instance, 8123)
    finally:
        handoff_route.stopped(run_app)


def test_a_project_whose_file_is_gone_gets_no_new_announcement(minimal_project: Path) -> None:
    run_app = _loopback_studio(minimal_project, 8123)
    try:
        handoff_route.stopped(_loopback_studio(minimal_project, 8124))
        minimal_project.unlink()
        handoff_route.keep_announced(run_app)
        assert not studio_host_path(minimal_project).exists()
    finally:
        handoff_route.stopped(run_app)


@pytest.mark.parametrize("how", ["stopped", "serves_nothing", "serves_another"])
def test_a_studio_that_no_longer_serves_the_project_leaves_it_unannounced(
    minimal_project: Path, tmp_path: Path, how: str
) -> None:
    run_app = _loopback_studio(minimal_project, 8123)
    try:
        if how == "stopped":
            handoff_route.stopped(run_app)
        elif how == "serves_nothing":
            handoff_route.set_served_project(run_app, None)
        else:
            other = EpisodeProject.create("other_episode", str(tmp_path / "other"))
            other.ensure_dirs()
            handoff_route.set_served_project(run_app, save_project(other))
        assert read_studio_host(minimal_project) is None
        handoff_route.keep_announced(run_app)
        assert read_studio_host(minimal_project) is None
    finally:
        handoff_route.stopped(run_app)


def test_a_command_goes_to_the_studio_still_open_after_the_other_one_closes(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end (#2534): two real Studios on one project, the last to open closes, and the CLI
    hands its command to the one still open instead of writing behind its back."""
    monkeypatch.setattr(handoff_route, "ANNOUNCE_CHECK_SEC", 0.05)
    first, stop_first = _start_studio(minimal_project, monkeypatch)
    try:
        second, stop_second = _start_studio(minimal_project, monkeypatch)
        try:
            host = read_studio_host(minimal_project)
            assert host is not None and host.port == second.port
        finally:
            stop_second()

        def announced_port() -> int | None:
            host = read_studio_host(minimal_project)
            return None if host is None else host.port

        _wait_until(lambda: announced_port() == first.port, "the open Studio did not announce")
        result = comment_add(minimal_project, "to the open studio")
    finally:
        stop_first()

    assert result.returncode == 0, result.stderr
    assert comment_bodies(minimal_project) == ["to the open studio"]
    assert [argv[:2] for argv in first.commands] == [["comment", "add"]]


def test_commands_for_a_studio_on_127_0_0_2_are_refused_and_nothing_is_written(
    alias_studio: StudioRun,
) -> None:
    before = alias_studio.project.read_bytes()
    for result in (
        comment_add(alias_studio.project),
        podcast("history-status", "--project", str(alias_studio.project)),
    ):
        assert result.returncode == 1
        for needed in (
            f"pid {os.getpid()}",
            "127.0.0.2",
            "--host 127.0.0.1",
            "PODCAST_NO_STUDIO_HANDOFF=1",
            str(studio_host_path(alias_studio.project)),
        ):
            assert needed in result.stderr
    assert alias_studio.commands == []
    assert alias_studio.project.read_bytes() == before
    assert comment_bodies(alias_studio.project) == []


def test_a_studio_on_127_0_0_2_is_bypassed_when_the_caller_opts_out(
    alias_studio: StudioRun,
) -> None:
    result = comment_add(alias_studio.project, env={"PODCAST_NO_STUDIO_HANDOFF": "1"})
    assert result.returncode == 0, result.stderr
    assert alias_studio.commands == []
    assert comment_bodies(alias_studio.project) == ["hello"]


def test_waiting_command_from_an_agent_never_reaches_an_older_studio(studio: StudioRun) -> None:
    args = ("align", "waive", "--project", str(studio.project), "--reason", "x")
    held = podcast(*args, env={"CLAUDECODE": "1"})
    assert held.returncode == 0 and held.stdout.startswith("Held for host review: "), held.stderr
    assert studio.commands == []
    off = podcast("episode", "set-agent-review", "--project", str(studio.project), "--mode", "off")
    assert off.returncode == 0, off.stderr
    ran = podcast(*args, env={"CLAUDECODE": "1"})
    assert ran.returncode == 0 and json.loads(ran.stdout)["status"] == "waived", ran.stderr
    assert ["align", "waive"] not in [argv[:2] for argv in studio.commands]


def test_an_agents_export_over_a_file_is_refused_without_reaching_studio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = build_fixture_project(tmp_path / "episode")
    export = ("transcript", "export", "--project", str(project), "--format", "md")
    run, stop = _start_studio(project, monkeypatch)
    try:
        first = podcast(*export)
        assert first.returncode == 0, first.stderr
        run.commands.clear()
        refused = podcast(*export, env={"CLAUDECODE": "1"})
        assert refused.returncode == 1 and "export_transcript" in refused.stderr, refused.stderr
        assert run.commands == []
    finally:
        stop()


@pytest.mark.parametrize(
    "args",
    [("ingest", "verify"), ("video", "captions", "--file", "srt"), ("feed", "copy", "propose")],
    ids=["verify", "file", "copy"],
)
def test_an_agents_command_an_older_studio_would_misjudge_never_reaches_it(
    studio: StudioRun, args: tuple[str, ...]
) -> None:
    podcast(*args, "--project", str(studio.project), env={"CLAUDECODE": "1"})
    assert studio.commands == []
