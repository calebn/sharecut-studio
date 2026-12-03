"""Command selection and failure reporting for the desktop package smoke."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from script_loader import load_script

smoke = load_script("desktop/smoke_packaged_cli")


@pytest.mark.parametrize("kind", ["app", "nsis"])
@pytest.mark.parametrize("status", [0, 17])
def test_runs_native_launcher_in_scratch_and_propagates_its_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, status: int
) -> None:
    fixture = tmp_path / "episode.sharecut"
    fixture.write_text("fixture", encoding="utf-8")
    bundle_dir = tmp_path / "bundles"
    app_launcher = bundle_dir / "macos/Sharecut Studio Dev.app/Contents/MacOS/sharecut-sidecar"
    installer = bundle_dir / "nsis/SharecutStudioDev-setup.exe"
    artifact = app_launcher if kind == "app" else installer
    artifact.parent.mkdir(parents=True)
    artifact.touch()
    run_child = subprocess.run
    invocations = []

    def run(command, **options):
        invocations.append(command)
        if command[0] == "7z":
            output = Path(command[3][2:])
            assert command == ["7z", "x", "-y", f"-o{output}", str(installer)]
            output.mkdir()
            (output / "podcast.exe").touch()
            return
        project = Path(command[-1])
        scratch = project.parent
        launcher = app_launcher if kind == "app" else scratch / "payload/podcast.exe"
        mode = ["--cli"] if kind == "app" else []
        assert command == [str(launcher), *mode, "info", "--project", str(project)]
        assert launcher.is_file()
        assert project != fixture
        assert project.read_text(encoding="utf-8") == "fixture"
        assert options["cwd"] == scratch
        assert options["env"]["PODCAST_CONFIG_DIR"] == str(scratch / "config")
        run_child([sys.executable, "-c", f"raise SystemExit({status})"], **options)

    monkeypatch.setattr(smoke.subprocess, "run", run)
    if status:
        with pytest.raises(subprocess.CalledProcessError) as raised:
            smoke.smoke(kind, bundle_dir, fixture)
        assert raised.value.returncode == status
    else:
        smoke.smoke(kind, bundle_dir, fixture)
    assert len(invocations) == (1 if kind == "app" else 2)
    assert not Path(invocations[-1][-1]).exists()
    assert fixture.read_text(encoding="utf-8") == "fixture"
