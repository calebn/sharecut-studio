"""Domain errors print as one CLI line, not a raw traceback; PODCAST_DEBUG=1 escapes
that and shows the original traceback instead (#773). Merged into the root
BusyErrorGroup choke point (cli/busy.py) alongside the busy-lock handling (#488)."""

from __future__ import annotations

import errno
import io
import os
import subprocess
import sys

import pytest
import typer
from typer.testing import CliRunner

from podcast_mcp.cli.busy import BusyErrorGroup, _debug_enabled, _write_utf8
from podcast_mcp.cli.main import app

runner = CliRunner()


def _build_app() -> typer.Typer:
    demo = typer.Typer(cls=BusyErrorGroup)

    @demo.command("boom-value")
    def _boom_value() -> None:
        raise ValueError("bad input")

    @demo.command("boom-runtime")
    def _boom_runtime() -> None:
        raise RuntimeError("not ready yet")

    @demo.command("boom-bug")
    def _boom_bug() -> None:
        raise TypeError("programming error, not a domain condition")

    @demo.command("boom-not-implemented")
    def _boom_not_implemented() -> None:
        raise NotImplementedError("todo")

    @demo.command("boom-recursion")
    def _boom_recursion() -> None:
        raise RecursionError("maximum recursion depth exceeded")

    return demo


def test_handled_domain_error_does_not_pin_traceback_locals_on_exit():
    import weakref

    class _Resource:
        pass

    demo = _build_app()
    refs: list[weakref.ref[_Resource]] = []

    @demo.command("boom-with-resource")
    def _boom_with_resource() -> None:
        resource = _Resource()
        refs.append(weakref.ref(resource))
        raise ValueError(f"failed while holding {id(resource)}")

    result = runner.invoke(demo, ["boom-with-resource"])
    assert result.exit_code == 1
    assert refs[0]() is None


def test_value_error_prints_one_line_and_exits_1():
    result = runner.invoke(_build_app(), ["boom-value"])
    assert result.exit_code == 1
    assert result.stderr.strip() == "Error: bad input (set PODCAST_DEBUG=1 for the traceback)"


def test_runtime_error_prints_one_line_and_exits_1():
    result = runner.invoke(_build_app(), ["boom-runtime"])
    assert result.exit_code == 1
    assert result.stderr.strip() == "Error: not ready yet (set PODCAST_DEBUG=1 for the traceback)"


def test_unrelated_exception_types_are_not_swallowed():
    """A bug (TypeError, etc.) still propagates with its traceback, not a clean exit."""
    result = runner.invoke(_build_app(), ["boom-bug"])
    assert result.exit_code != 0
    assert isinstance(result.exception, TypeError)


def test_podcast_debug_env_var_reraises_instead_of_printing_one_line(monkeypatch):
    """PODCAST_DEBUG=1 is the escape hatch the one-line message points at."""
    monkeypatch.setenv("PODCAST_DEBUG", "1")
    result = runner.invoke(_build_app(), ["boom-value"])
    assert result.exit_code != 0
    assert isinstance(result.exception, ValueError)
    assert not (result.stderr or "").strip()


def test_podcast_debug_env_var_off_values_still_print_clean_error(monkeypatch):
    monkeypatch.setenv("PODCAST_DEBUG", "0")
    result = runner.invoke(_build_app(), ["boom-value"])
    assert result.exit_code == 1
    assert result.stderr.strip() == "Error: bad input (set PODCAST_DEBUG=1 for the traceback)"


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "True", "yes", "YES", "on", "ON"])
def test_debug_enabled_accepts_true_values(monkeypatch, value):
    monkeypatch.setenv("PODCAST_DEBUG", value)
    assert _debug_enabled() is True


@pytest.mark.parametrize(
    "value", ["0", "false", "False", "no", "NO", "off", "OFF", "nope", "2", ""]
)
def test_debug_enabled_rejects_everything_else(monkeypatch, value):
    """no/off/nope/etc. must stay off, not fall through to "anything but 0/false" (#773)."""
    monkeypatch.setenv("PODCAST_DEBUG", value)
    assert _debug_enabled() is False


def test_debug_enabled_defaults_to_false_when_unset(monkeypatch):
    monkeypatch.delenv("PODCAST_DEBUG", raising=False)
    assert _debug_enabled() is False


def test_not_implemented_error_is_never_swallowed(monkeypatch):
    """Nothing in src/podcast_mcp raises NotImplementedError as a domain guard, so it
    always tracebacks, debug flag or not."""
    monkeypatch.delenv("PODCAST_DEBUG", raising=False)
    result = runner.invoke(_build_app(), ["boom-not-implemented"])
    assert result.exit_code != 0
    assert isinstance(result.exception, NotImplementedError)


def test_recursion_error_is_never_swallowed(monkeypatch):
    monkeypatch.delenv("PODCAST_DEBUG", raising=False)
    result = runner.invoke(_build_app(), ["boom-recursion"])
    assert result.exit_code != 0
    assert isinstance(result.exception, RecursionError)


def test_suggest_handoff_cut_without_dialogue_prints_clean_error(tmp_path):
    ws = tmp_path / "ep"
    runner.invoke(app, ["episode", "init", "--dir", str(ws)])
    project = ws / "episode.sharecut"
    result = runner.invoke(
        app,
        [
            "edit",
            "suggest-handoff-cut",
            "--project",
            str(project),
            "--keep-left-end",
            "1.0",
            "--keep-right-start",
            "3.0",
        ],
    )
    assert result.exit_code == 1
    assert (
        result.stderr.strip()
        == "Error: at least one dialogue track is required (code track_ids_empty) (set PODCAST_DEBUG=1 for the traceback)"
    )
    assert "Traceback" not in result.output


def test_suggest_handoff_cut_debug_env_var_shows_original_exception(tmp_path, monkeypatch):
    monkeypatch.setenv("PODCAST_DEBUG", "1")
    ws = tmp_path / "ep"
    runner.invoke(app, ["episode", "init", "--dir", str(ws)])
    project = ws / "episode.sharecut"
    result = runner.invoke(
        app,
        [
            "edit",
            "suggest-handoff-cut",
            "--project",
            str(project),
            "--keep-left-end",
            "1.0",
            "--keep-right-start",
            "3.0",
        ],
    )
    assert result.exit_code != 0
    assert isinstance(result.exception, ValueError)
    assert str(result.exception) == "at least one dialogue track is required"


def test_review_group_help_says_review_links():
    result = runner.invoke(app, ["review", "--help"])
    assert result.exit_code == 0
    assert "public review links" in result.output
    assert "share link" not in result.output.lower()


@pytest.mark.parametrize("kind", ["CodedValueError", "CodedKeyError", "CodedFileNotFoundError"])
def test_coded_error_prints_its_code_and_exits_1(kind):
    from podcast_mcp.util import coded_error

    demo = _build_app()

    @demo.command("boom-coded")
    def _boom_coded() -> None:
        raise getattr(coded_error, kind)("nothing to publish", code="no_mix")

    result = runner.invoke(demo, ["boom-coded"])
    assert result.exit_code == 1
    assert result.stderr.strip() == (
        "Error: nothing to publish (code no_mix) (set PODCAST_DEBUG=1 for the traceback)"
    )


def test_publish_version_without_a_mix_prints_the_no_mix_code(minimal_project):
    result = runner.invoke(
        app,
        ["review", "publish-version", "--project", str(minimal_project), "--label", "v1"],
    )
    assert result.exit_code == 1
    assert "no mix yet" in result.stderr
    assert result.stderr.strip().endswith("(code no_mix)")


def test_publish_version_with_a_stale_mix_prints_the_stale_mix_code(minimal_project, monkeypatch):
    from podcast_mcp.services.collaboration.review import ReviewService
    from podcast_mcp.services.collaboration.review_versions import StaleMixError

    def _stale(self, **kwargs):
        raise StaleMixError("premix.wav is out of date; Refresh", code="stale_mix")

    monkeypatch.setattr(ReviewService, "publish", _stale)
    result = runner.invoke(
        app,
        ["review", "publish-version", "--project", str(minimal_project), "--label", "v1"],
    )
    assert result.exit_code == 1
    assert result.stderr.strip() == "premix.wav is out of date; Refresh (code stale_mix)"


def test_describe_error_leaves_an_uncoded_error_unchanged():
    from podcast_mcp.util.coded_error import CodedKeyError, describe_error

    assert describe_error(ValueError("bad input")) == "bad input"
    assert describe_error(KeyError("missing token")) == "missing token"
    assert describe_error(CodedKeyError("missing token", code="share_not_found")) == (
        "missing token (code share_not_found)"
    )


def test_busy_project_without_holder_details_explains_how_to_retry():
    from podcast_mcp.util.project_state import ProjectBusyError

    demo = _build_app()

    @demo.command("boom-busy")
    def _boom_busy() -> None:
        raise ProjectBusyError("/private/workspace/episode.sharecut.lock")

    result = runner.invoke(demo, ["boom-busy"])
    assert result.exit_code == 1
    assert "Holder unknown" in result.stderr
    assert "Wait for the other command or Studio job to finish, then retry" in result.stderr
    assert "/private/workspace" not in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("kind", ["project", "render"])
@pytest.mark.parametrize("holder_pid", [None, 4242])
def test_busy_cli_reports_observed_wait_and_honest_holder_limits(kind, holder_pid):
    from podcast_mcp.util.project_state import LockContention, ProjectBusyError, RenderBusyError

    demo = _build_app()
    error = RenderBusyError if kind == "render" else ProjectBusyError

    @demo.command("boom-busy")
    def _boom_busy() -> None:
        raise error("/private/lock", contention=LockContention(30.25, holder_pid))

    result = runner.invoke(demo, ["boom-busy"])
    assert result.exit_code == 1
    assert f"Waited 30.2s for the {'render' if kind == 'render' else 'project commit'} lock" in (
        result.stderr
    )
    assert "Activity, lock hold duration, and remaining time are unknown" in result.stderr
    assert "retry the same command" in result.stderr
    if holder_pid is None:
        assert "Holder unknown" in result.stderr
    else:
        assert "Kernel-observed holder PID 4242 at timeout; the holder may change" in result.stderr
    assert "/private" not in result.stderr


def test_local_cli_catches_use_describe_error_without_keyerror_quotes(minimal_project, monkeypatch):
    from podcast_mcp.services.collaboration import ShareService
    from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError

    review_missing = runner.invoke(
        app, ["review", "set-active", "--project", str(minimal_project), "--id", "v-missing"]
    )
    assert review_missing.exit_code == 1
    assert not review_missing.stderr.strip().startswith("'")
    assert not review_missing.stderr.strip().endswith("'")

    comment_missing = runner.invoke(
        app, ["comment", "get", "--project", str(minimal_project), "--id", "c-missing"]
    )
    assert comment_missing.exit_code == 1
    assert comment_missing.stderr.strip() == "comment not found: c-missing (code comment_not_found)"

    def _boom_pause(self, *_args, **_kwargs):
        raise CodedValueError("Only live review links can be paused.", code="share_pause_not_live")

    monkeypatch.setattr(ShareService, "set_paused", _boom_pause)
    paused_err = runner.invoke(
        app, ["review", "pause-share", "--project", str(minimal_project), "--token", "tok"]
    )
    assert paused_err.exit_code == 1
    assert paused_err.stderr.strip() == (
        "Only live review links can be paused. (code share_pause_not_live)"
    )

    def _boom_refuse(*_args, **_kwargs):
        raise CodedKeyError("unknown participant p1", code="participant_not_found")

    monkeypatch.setattr("podcast_mcp.cli.record.refuse_removed_audio", _boom_refuse)
    rec_err = runner.invoke(
        app,
        [
            "record",
            "refuse-removed-audio",
            "--project",
            str(minimal_project),
            "--session-id",
            "s1",
            "--participant-id",
            "p1",
        ],
    )
    assert rec_err.exit_code == 1
    assert rec_err.stderr.strip() == "unknown participant p1 (code participant_not_found)"


def _fails_with(exc: BaseException) -> typer.testing.Result:
    demo = _build_app()

    @demo.command("boom")
    def _boom() -> None:
        raise exc

    return runner.invoke(demo, ["boom"])


_NO_FFMPEG_ROOM = subprocess.CalledProcessError(1, ["ffmpeg"], stderr="No space left on device")


@pytest.mark.parametrize(
    "exc", [OSError(errno.ENOSPC, "No space left on device"), _NO_FFMPEG_ROOM], ids=["ours", "ff"]
)
def test_a_full_disk_is_told_in_plain_words(exc):
    result = _fails_with(exc)
    assert result.exit_code == 1
    assert result.stderr.startswith("Error: The disk is full, so the project could not be written.")


def test_a_read_only_project_folder_is_told_and_another_path_is_named(minimal_project, tmp_path):
    inside = str(minimal_project.parent / "artifacts" / "x.json")
    told = _fails_with(OSError(errno.EROFS, "Read-only file system", inside))
    assert "Studio could not write to the project folder." in told.stderr
    outside = str(tmp_path / "out.json")
    told = _fails_with(PermissionError(errno.EACCES, "Permission denied", outside))
    assert told.stderr.startswith(f"Error: Permission denied: {outside} (set PODCAST_DEBUG=1")


def test_a_refused_port_is_not_called_a_read_only_folder():
    said = "error while attempting to bind on address ('127.0.0.1', 80): permission denied"
    told = _fails_with(PermissionError(errno.EACCES, said))
    assert told.stderr.startswith(f"Error: {said} (set PODCAST_DEBUG=1")


def test_a_missing_file_is_named(tmp_path):
    path = tmp_path / "nope.yaml"
    args = ["ingest", "report", "--audio-dir", str(tmp_path), "--manifest", str(path)]
    result = runner.invoke(app, args)
    assert result.exit_code == 1
    assert result.stderr.startswith(f"Error: No such file or directory: {path}")


@pytest.mark.parametrize(
    "exc",
    [subprocess.CalledProcessError(1, ["ffmpeg"], stderr="bad filter"), ConnectionResetError()],
    ids=["ffmpeg", "network"],
)
def test_a_failure_that_may_be_a_bug_keeps_its_traceback(exc):
    assert _fails_with(exc).exception is exc


def test_a_file_that_is_no_audio_is_refused_by_name(minimal_project, tmp_path):
    folder = tmp_path / "rec"
    folder.mkdir()
    (folder / "notes.wav").write_text("hello")
    (folder / "ingest.yaml").write_text(
        "speakers:\n  - name: Ann\n    sources: [notes.wav]\n", encoding="utf-8"
    )
    project = ["--project", str(minimal_project)]
    add = ["episode", "add-track", *project, "--id", "x", "--file", str(folder / "notes.wav")]
    files = ["--audio-dir", str(folder), "--manifest", str(folder / "ingest.yaml")]
    for args in (add, ["ingest", "consolidate", *project, *files]):
        result = runner.invoke(app, args)
        assert result.exit_code == 1
        said = "Error: notes.wav is not a playable audio file. (code invalid_audio)"
        assert result.stderr.strip().splitlines()[-1].startswith(said)


@pytest.mark.parametrize("encoding", ["cp1252", "ascii"])
def test_output_in_any_language_reaches_a_pipe_with_a_small_encoding(encoding):
    env = {**os.environ, "PYTHONIOENCODING": encoding, "PYTHONUTF8": "0"}
    code = (
        "import typer; from podcast_mcp.cli.busy import BusyErrorGroup\n"
        "app = typer.Typer(cls=BusyErrorGroup)\n"
        "@app.command('x')\ndef x(): typer.echo('Undo \\u2192 \\u0418\\u0432\\u0430\\u043d')\n"
        "@app.command('y')\ndef y(): typer.echo('\\u2192 \\udcff', err=True)\n"
        "app()\n"
    )
    for command, stream, text in (("x", "stdout", "Undo → Иван"), ("y", "stderr", "→ \\udcff")):
        done = subprocess.run(
            [sys.executable, "-c", code, command], env=env, capture_output=True, timeout=60
        )
        assert done.returncode == 0, done.stderr
        assert getattr(done, stream).decode("utf-8").strip() == text


def test_a_stream_that_cannot_change_its_encoding_is_left_alone(monkeypatch):
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(sys, "stderr", None)
    _write_utf8()
