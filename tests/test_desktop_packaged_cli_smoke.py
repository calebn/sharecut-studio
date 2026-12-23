"""Command selection and failure reporting for the desktop package smoke."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from script_loader import load_script

smoke = load_script("desktop/smoke_packaged_cli")


SOURCE_CLI = [sys.executable, "-m", "podcast_mcp.cli.main"]


@pytest.mark.parametrize("kind", ["app", "nsis"])
@pytest.mark.parametrize("status", [0, 17])
def test_runs_native_launcher_in_scratch_and_propagates_its_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, status: int
) -> None:
    bundle_dir = tmp_path / "bundles"
    installer = bundle_dir / (
        "Sharecut Studio Dev.dmg" if kind == "app" else "SharecutDev-setup.exe"
    )
    installer.parent.mkdir()
    installer.touch()
    run_child = subprocess.run
    invocations = []

    def run(command, **options):
        invocations.append(command)
        assert options["check"] is True
        if command[0] == "hdiutil":
            if command[1] == "attach":
                mount = Path(command[-2])
                assert command[2:] == [
                    "-readonly",
                    "-nobrowse",
                    "-mountpoint",
                    str(mount),
                    str(installer),
                ]
                assert mount.is_dir()
                launcher = mount / "Sharecut Studio Dev.app/Contents/MacOS/sharecut-sidecar"
                launcher.parent.mkdir(parents=True)
                launcher.touch()
            else:
                assert command == ["hdiutil", "detach", invocations[0][-2]]
            return
        if command[0] == "7z":
            output = Path(command[3][2:])
            assert command == ["7z", "x", "-y", f"-o{output}", str(installer)]
            output.mkdir()
            (output / "podcast.exe").touch()
            return
        scratch = options["cwd"]
        launcher = (
            scratch / "dmg/Sharecut Studio Dev.app/Contents/MacOS/sharecut-sidecar"
            if kind == "app"
            else scratch / "payload/podcast.exe"
        )
        mode = ["--cli"] if kind == "app" else []
        assert command[: 1 + len(mode)] == [str(launcher), *mode]
        assert launcher.is_file()
        assert options["env"]["PODCAST_CONFIG_DIR"] == str(scratch / "config")
        if status:
            return run_child([sys.executable, "-c", f"raise SystemExit({status})"], **options)
        return run_child([*SOURCE_CLI, *command[1 + len(mode) :]], **options)

    monkeypatch.setattr(smoke.subprocess, "run", run)
    if status:
        with pytest.raises(subprocess.CalledProcessError) as raised:
            smoke.smoke(kind, bundle_dir)
        assert raised.value.returncode == status
    else:
        smoke.smoke(kind, bundle_dir)
    cli_calls = 1 if status else 3
    assert len(invocations) == cli_calls + (2 if kind == "app" else 1)
    assert not Path(invocations[1][-1]).exists()


@pytest.fixture
def source_launcher(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the smoke flow against the source CLI instead of an unpacked installer."""

    @contextmanager
    def launcher(bundle_kind: str, bundle_dir: Path, scratch: Path) -> Iterator[list[str]]:
        yield SOURCE_CLI

    monkeypatch.setattr(smoke, "packaged_launcher", launcher)


def test_smoke_flow_fails_when_the_words_are_not_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source_launcher: None
) -> None:
    run_child = subprocess.run

    def run(command, **options):
        result = run_child(command, **options)
        if "info" in command:
            info = json.loads(result.stdout)
            info["transcript_data"]["per_track"] = []
            result.stdout = json.dumps(info)
        return result

    monkeypatch.setattr(smoke.subprocess, "run", run)
    with pytest.raises(ValueError, match="did not keep its words"):
        smoke.smoke("app", tmp_path)


def test_release_workflow_command_line_still_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []
    monkeypatch.setattr(smoke, "smoke", lambda *args: calls.append(args))
    monkeypatch.setattr(sys, "argv", ["smoke", "nsis", str(tmp_path), "harness/episode.sharecut"])
    smoke.main()
    assert calls == [("nsis", tmp_path)]
